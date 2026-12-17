"""Scoring functions for placeholder resolution.

Extracted from PlaceholderResolver.rank_candidates() to improve testability
and decouple scoring logic from orchestration. Each scoring concern is a
standalone function that can be unit-tested in isolation.

Workflow:
  PlaceholderResolver.rank_candidates() -> compute_element_score() -> score adjustments
"""

import logging
import re
from typing import Any

from src.content_scoping import (
    is_heading_criterion,
    is_heading_element,
    is_image_criterion,
    is_image_element,
    is_price_element,
    is_product_name_criterion,
    is_product_name_element,
    is_product_price_criterion,
)
from src.price_text import has_price_amount
from src.rag_switches import PART_GOLDEN, PART_LEARNED, PART_NEGATIVES, part_enabled
from src.semantic_matcher import SemanticMatcher

logger = logging.getLogger(__name__)

#: Distinct (selector, run-scope) goldens skipped because of a project-scope
#: mismatch. Surfaced by :func:`golden_scope_skips` and logged once each.
_GOLDEN_SCOPE_SKIPS: set[tuple[str, str]] = set()


def golden_scope_skips() -> int:
    """Number of distinct golden patterns skipped for a project-scope mismatch."""
    return len(_GOLDEN_SCOPE_SKIPS)


def _note_golden_scope_skip(selector: str, pattern_site: str, site_hash: str | None) -> None:
    """Say once that a host-keyed golden was skipped under a project scope.

    t-0512: under a project scope the resolve-time identity is
    ``scope:<project>`` while goldens stay host-keyed, so every golden silently
    earns nothing. Make that visible for sites that ship bundled goldens.
    """
    key = (selector, site_hash or "")
    if key in _GOLDEN_SCOPE_SKIPS:
        return
    _GOLDEN_SCOPE_SKIPS.add(key)
    logger.info(
        "golden pattern %r skipped: curated for site %s but this run's scope is %s "
        "- project-scoped runs do not match host-keyed goldens (learned patterns still apply)",
        selector,
        pattern_site,
        site_hash or "<unset>",
    )


class PlaceholderScorer:
    """Stateless scoring utilities for placeholder candidate ranking."""

    # Bonus applied when an element's selector matches a golden pattern
    # retrieved from the RAG vector store.  Sits at the same tier as
    # _vision_enriched_bonus (+20).
    GOLDEN_PATTERN_BONUS: int = 20
    SAME_SITE_LEARNED_BONUS: int = 5  # AI-035/B-036 Phase 3: verified same-site learned patterns
    # AI-058: negative evidence (confirmed-wrong locators) mirrors the positive
    # bonus at equal magnitude, scaled by hit_count and capped so accumulated
    # negatives can never outrank a strong structural match (+80).
    LEARNED_NEGATIVE_BONUS: int = 5
    LEARNED_NEGATIVE_MAX_HITS: int = 8  # |penalty| = 5 * 8 = 40 < 80

    # Penalty applied to hidden elements for non-ASSERT actions when
    # section scoping is active.  In the real pipeline, pages are scraped
    # per-URL so hidden sections aren't in the haystack.  This penalty
    # only applies when all sections are scraped at once (eval / SPA).
    # Applied via the scorer's compute_element_score when the caller
    # passes section_scoped=True.  Default: no penalty (safe default).
    HIDDEN_ELEMENT_PENALTY: int = -30

    # Words that describe the action itself, not the target element.
    # Stripped before text-content overlap calculations.
    ACTION_CONTEXT_WORDS: set[str] = {
        "click",
        "tap",
        "press",
        "fill",
        "type",
        "enter",
        "check",
        "uncheck",
        "select",
        "assert",
        "verify",
        "confirm",
        "navigate",
        "goto",
    }

    # Terms that signal an icon or button-style element.
    ICON_SIGNAL_TERMS: tuple[str, ...] = ("icon", "button", "click", "btn", "arrow", "chevron")

    # Known icon library class prefixes.
    ICON_CLASS_PREFIXES: tuple[str, ...] = (
        "fa-",
        "fas",
        "far",
        "fab",
        "bi-",
        "mdi-",
        "eicon-",
        "octicon-",
    )

    # Words stripped from product-name extraction in "add to cart" scoring.
    PRODUCT_FILTER_WORDS: set[str] = {
        "add",
        "cart",
        "button",
        "item",
        "product",
        "for",
        "to",
        "the",
        "a",
        "an",
    }

    # Terms that signal a message-like assertion target.
    MESSAGE_LIKE_TERMS: tuple[str, ...] = (
        "message",
        "confirmation",
        "success",
        "alert",
        "notification",
        "popup",
    )

    # Text terms that signal confirmation-like content.
    CONFIRMATION_TEXT_TERMS: tuple[str, ...] = (
        "confirm",
        "success",
        "thank",
        "order",
        "complete",
        "done",
        "added",
        "added to cart",
    )

    # t-0754 Class C - a message-like ASSERT must name its outcome. Words that
    # describe the SHAPE of the check (or carry no identity) do not count:
    # "message" / "confirmation" / "visible" are shared by a success message and
    # an error message alike. The remaining tokens are the identity.
    _MESSAGE_STRUCTURE_WORDS: frozenset[str] = frozenset(
        {
            "message",
            "confirmation",
            "confirm",
            "appears",
            "appear",
            "displayed",
            "shown",
            "visible",
            "present",
            "text",
            "content",
            "page",
            "element",
            "section",
            "dialog",
            "popup",
            "notification",
            "alert",
            "successfully",
            "area",
        }
    )
    # Outcome polarity. A success criterion must not accept an error element,
    # and an error criterion must not accept a success element (eval-007 c5:
    # "transfer success message" was answered with #transfer-error).
    _POSITIVE_OUTCOME_TERMS: tuple[str, ...] = (
        "success",
        "successful",
        "confirmed",
        "confirmation",
        "thank",
        "complete",
        "completed",
        "placed",
        "created",
        "saved",
        "sent",
        "approved",
    )
    _NEGATIVE_OUTCOME_TERMS: tuple[str, ...] = (
        "error",
        "fail",
        "failed",
        "failure",
        "invalid",
        "declined",
        "denied",
        "rejected",
        "unable",
        "problem",
        "expired",
        "timeout",
    )
    # An absence check ("no error message", "popup closed") asserts the
    # OPPOSITE polarity on purpose; the polarity floor must not fire for it.
    _ABSENCE_PREFIXES: tuple[str, ...] = ("no ", "not ", "never", "without", "hidden", "absent", "closed", "removed")
    # t-0825: element-text polarity is negation-aware. A positive outcome term
    # inside a negation window ("could not be completed") is NOT a positive
    # signal. The t-0754 floor did a flat substring scan, so "completed" in the
    # #order-error trap text counted as positive and cancelled the error
    # polarity of the id/class (eval-010 c3, 2026-10-13 re-measure).
    _NEGATION_WINDOW: int = 4
    # "no" also opens an order number ("Order no 123 confirmed"), so it only
    # negates the very next token; the other negators take the full window.
    _NEGATORS: frozenset[str] = frozenset(
        {
            "not",
            "no",
            "never",
            "cannot",
            "can't",
            "couldn't",
            "won't",
            "wouldn't",
            "without",
            "failed",
            "unable",
            "avoid",
            "prevent",
        }
    )

    # Terms that signal page-level semantic assertions.
    PAGE_LEVEL_ASSERT_TERMS: tuple[str, ...] = (
        "listed",
        "displayed",
        "appear",
        "appears",
        "visible",
        "shown",
        "present",
        "correct details",
        "summary",
        "confirmation popup",
        "popup appears",
        "order summary",
        "details",
        "item details",
        "cart item",
    )

    @staticmethod
    def compute_element_score(
        action: str,
        description: str,
        element: dict[str, Any],
        selector: str,
        match_threshold: float,
        golden_patterns: list | None = None,
        site_hash: str | None = None,
    ) -> int | None:
        """Compute a composite score for one candidate element.

        Returns the score when the element passes the threshold, or ``None``
        when it should be excluded from the ranked list.

        Args:
            golden_patterns: Optional list of RetrievedPattern from the RAG
                retriever.  When non-empty, GOLDEN_PATTERN_BONUS is added
                for elements matching a golden pattern selector.
            site_hash: Current site's one-way domain hash (AI-035). When set,
                same-site LEARNED patterns earn SAME_SITE_LEARNED_BONUS;
                cross-site learned patterns earn nothing.
        """
        lowered = description.replace("_", " ").lower()
        icon_classes = str(element.get("icon_classes", "")).lower()
        visual_desc = str(element.get("visual_description", "")).lower()
        parent_text = str(element.get("parent_text", "")).lower()

        # --- FILL gate ---
        if action == "FILL" and not PlaceholderScorer._is_fillable(element):
            return None

        # --- t-0754 Class C floor: identity + success-vs-error polarity ---
        if action == "ASSERT" and PlaceholderScorer._assert_message_floor_rejects(description, element):
            return None

        # --- Visibility gate for ASSERT ---
        if action == "ASSERT" and description:
            desc_lower = description.lower()
            if any(
                keyword in desc_lower
                for keyword in ("message", "confirmation", "success", "error", "alert", "notification")
            ):
                if element.get("is_visible") is False:
                    # For assertion tokens seeking a message/confirmation element,
                    # invisible elements are still considered (they may need JS
                    # interaction) but penalised heavily downstream.
                    pass

        # --- ASSERT empty-state gate (B-037) ---
        # An element whose text signals emptiness ("Cart is empty!", "no items")
        # must never satisfy a content-presence assertion ("product name and
        # price"). The B-016 negation gate only runs in pass-1 text matching;
        # the scoring path used to let the empty-state marker win by default.
        if action == "ASSERT" and PlaceholderScorer._assert_empty_state_rejects(description, element):
            return None

        # --- Haystack match (fast path) ---
        haystack = PlaceholderScorer._build_haystack(element).lower()
        normalized_desc = re.sub(r"['\"]", "", description).lower().replace("_", " ")
        desc_words = SemanticMatcher.get_words(description)
        if haystack and normalized_desc in haystack:
            haystack_score = PlaceholderScorer._haystack_score(action, description, element)
            # AI-064: container fast-path penalty. A generic container's
            # haystack is the MERGED text of all descendants, so it matches
            # any description that appears anywhere on the page and ties the
            # specific element at 100 — then wins the tie-break (longest
            # text). A container should NOT win on aggregate text alone; the
            # element the description actually names (exact id/short text)
            # must beat it. Page-level ASSERTs keep their sanctioned path.
            haystack_score += PlaceholderScorer._container_aggregate_penalty(action, description, element)
            # t-0542: a generic text run / global container must not win an
            # element ASSERT on its merged text alone (see the helper below).
            haystack_score += PlaceholderScorer._assert_generic_winner_penalty(action, description, element, selector)
            haystack_score += PlaceholderScorer._assert_content_kind_bonus(action, description, element)
            # CLICK gates that the slow path applies must apply to the fast
            # path too — a short description like "OK" can match a substring
            # inside a hidden input's haystack ("csrfmiddlewareTOKen") and
            # short-circuit at a flat 100 with no penalties applied.
            if action == "CLICK":
                haystack_score += PlaceholderScorer._hidden_element_penalty(action, element)
                haystack_score += PlaceholderScorer._click_text_penalty(action, description, desc_words, element)
                haystack_score += PlaceholderScorer._commit_control_bonus(action, description, element)
            # AI-062: the RAG bonus applies on the fast path too. Previously it
            # was only added on the slow semantic path, so substring-matched
            # resolutions (the common haystack case) never received it —
            # learned/golden patterns were 'applied' in the usage trace but
            # never changed any winner. Safe: both bonus methods are no-ops
            # without RAG patterns / site scope, so RAG-off mode is untouched.
            if golden_patterns:
                haystack_score += PlaceholderScorer._golden_pattern_bonus(element, golden_patterns, site_hash)
            if site_hash:
                haystack_score += PlaceholderScorer._learned_net_evidence(
                    element, golden_patterns, site_hash, action=action, description=description
                )
            return haystack_score if haystack_score >= match_threshold else None

        # --- Semantic score (slow path) ---
        element_words = SemanticMatcher.get_words(haystack, expand_aliases=False)
        score = len(desc_words.intersection(element_words))

        # Structural match bonus
        score = max(score, PlaceholderScorer._structural_bonus(action, description, element))

        # Action-specific adjustments
        score += PlaceholderScorer._href_bonus(action, description, desc_words, element, element_words)
        score += PlaceholderScorer._product_id_bonus(action, description, desc_words, element, element_words)
        score += PlaceholderScorer._assert_cart_penalty(action, description, desc_words, element)
        score += PlaceholderScorer._assertion_candidate_bonus(action, element)
        score += PlaceholderScorer._role_bonus(action, description, element)
        score += PlaceholderScorer._commit_control_bonus(action, description, element)
        score += PlaceholderScorer._journey_discovered_bonus(element)
        score += PlaceholderScorer._click_role_bonus(action, element)
        score += PlaceholderScorer._fill_bonus(action, element)
        score += PlaceholderScorer._assert_visibility_penalty(action, element, description)
        score += PlaceholderScorer._click_text_penalty(action, description, desc_words, element)
        score += PlaceholderScorer._assert_single_class_penalty(action, selector, element)
        score += PlaceholderScorer._assert_generic_winner_penalty(action, description, element, selector)
        score += PlaceholderScorer._visual_enrichment_bonus(
            action, description, element, lowered, icon_classes, visual_desc, parent_text
        )
        score += PlaceholderScorer._assert_action_penalty(action, description, element)
        score += PlaceholderScorer._assert_message_bonus(action, description, element)
        score += PlaceholderScorer._text_content_bonus(description, element)
        score += PlaceholderScorer._page_level_assert_bonus(action, description, element)
        score += PlaceholderScorer._vision_enriched_bonus(action, description, element)
        score += PlaceholderScorer._kind_bonus(action, description, element)
        score += PlaceholderScorer._assert_content_kind_bonus(action, description, element)

        # RAG golden pattern bonus
        if golden_patterns:
            score += PlaceholderScorer._golden_pattern_bonus(element, golden_patterns, site_hash)
        if site_hash:
            score += PlaceholderScorer._learned_net_evidence(
                element, golden_patterns, site_hash, action=action, description=description
            )

        return score if score >= match_threshold else None

    # ------------------------------------------------------------------
    # Internal helpers — all pure functions or static lookups
    # ------------------------------------------------------------------

    @staticmethod
    def _build_haystack(element: dict[str, Any]) -> str:
        """Build the haystack string for an element.

        Includes text attributes, element id, and CDP-accessible name.
        Splits camelCase tokens so ``quoteRef`` matches ``quote reference``.
        """
        parts: list[str] = []
        for key in ("text", "name", "label", "placeholder", "title", "alt", "aria_label", "value", "accessible_name"):
            val = str(element.get(key, "")).strip()
            if val:
                parts.append(val)
        # Include element id as searchable text (camelCase-split)
        element_id = str(element.get("id", "")).strip()
        if element_id:
            parts.append(element_id)
        raw = " ".join(parts)
        # Split camelCase so "usageType" in name → "usage Type" in haystack
        return SemanticMatcher._split_camel_case(raw)

    @staticmethod
    def _assert_content_kind_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        """d-0355: a product-name/price check must prefer a name/price element.

        The old resolver matched the generic word "product" in the heading
        "All Products" for product list, product names and product prices, so
        the names and prices checks asserted the page heading. A price-like
        element (text is a currency amount) or a product-name-like element
        gets a bonus large enough to beat that incidental shared word. Scoping
        in content_scoping also narrows the candidate set before scoring; this
        keeps a direct scorer/ranking call honest too.
        """
        if action != "ASSERT":
            return 0
        if is_product_price_criterion(description) and is_price_element(element):
            return 40
        if is_product_name_criterion(description) and is_product_name_element(element):
            bonus = 35
            if has_price_amount(str(element.get("heading", "") or "")):
                bonus += 10
            text = str(element.get("text", "") or "").strip()
            if text and len(text.split()) <= 4:
                bonus += 3
            return bonus
        return 0

    @staticmethod
    def _kind_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        """B-092: lift a kind-matching candidate above the match threshold.

        An image criterion ("the hero product screenshot loaded") is scoped to
        ``<img>`` elements, but their alt text rarely overlaps the criterion's
        words — without this bonus the whole scoped set scores below the
        threshold and the assertion skips even though the right element exists.
        The bonus is a constant for the matching kind, so it never reorders two
        images relative to each other; the semantic ranker still chooses among
        them using their alt text.
        """
        if action != "ASSERT":
            return 0
        if is_image_criterion(description) and is_image_element(element):
            bonus = 8 + PlaceholderScorer._kind_token_overlap(description, element)
            # A visible content image beats a hidden one (the Noir Art artwork
            # only becomes visible after its tab click), and a logo is never
            # the product screenshot the criterion names.
            if element.get("is_visible") is not False:
                bonus += 2
            if "logo" in str(element.get("alt", "")).lower():
                bonus -= 3
            return bonus
        if is_heading_criterion(description) and is_heading_element(element):
            return 8 + PlaceholderScorer._kind_token_overlap(description, element)
        return 0

    @staticmethod
    def _kind_token_overlap(description: str, element: dict[str, Any]) -> int:
        """Token overlap between the criterion and the element's identity.

        For images the identity lives in ``alt`` (already in the haystack), so
        "Noir Art artwork" ranks the ``Neon-noir illustration`` image above the
        product screenshot. Four points per shared word.
        """
        desc_words = SemanticMatcher.get_words(description)
        haystack = PlaceholderScorer._build_haystack(element).lower()
        element_words = SemanticMatcher.get_words(haystack, expand_aliases=False)
        return 4 * len(desc_words.intersection(element_words))

    @staticmethod
    def _container_aggregate_penalty(action: str, description: str, element: dict[str, Any]) -> int:
        """AI-064: penalize a generic container that matched only via merged text.

        A ``main``/``body``/``div``/``section``/``nav``/``form`` container's
        haystack is the concatenated text of every descendant, so it matches
        ANY description that appears anywhere on the page and ties the actual
        element at 100 — then wins the tie-break on text length. That is the
        "container-element haystack dominance" that made the banking
        ``main:has-text(...)`` failures look unrecoverable (the resolver only
        "saw" the container) and masked real candidates like ``#success-title``.

        For CLICK actions the same fast-path flaw lets a **prose paragraph**
        (``<p>``/``<h1-6>``/``<li>`` with no link/button semantics) win a click
        because its text contains the description — after the container
        penalty pushed ``main`` down, banking "Transfer Money" resolved to
        ``.text-center`` instead of ``#transfer-link``. Non-interactive
        text-runs are penalized for CLICK so a real interactive target
        (link/button/input) wins.

        Penalty design (safe by construction):
        - Containers: penalized for all actions EXCEPT page-level ASSERTs
          ("home page loaded", "order summary displayed" — sanctioned path via
          ``_page_level_assert_bonus``).
        - CLICK: additionally penalize non-interactive prose text-runs, so a
          link/button/input always beats text.
        - Magnitude −40 is large enough that a container's flat 100 drops below
          a specific element's 100+structural/href/role bonuses, but a page with
          NO specific candidate still keeps the container above ``match_threshold``
          (typically 0) as a last resort — honest degrade, not a hard removal.

        t-0556: for ASSERT this last-resort behaviour is superseded by
        ``_assert_generic_winner_penalty``, which demotes a generic container
        (or prose run) off the candidate list entirely — a generic check can
        never prove a criterion. This penalty still governs CLICK.
        """
        tag = str(element.get("tag", "")).strip().lower()
        role = str(element.get("role", "")).strip().lower()
        computed_role = str(element.get("computed_role", "")).strip().lower()
        href = str(element.get("href", "")).strip()
        text = str(element.get("text", "")).strip()
        _generic_container_tags = {"main", "body", "div", "section", "nav", "header", "footer", "article", "form"}
        _generic_container_roles = {
            "main",
            "contentinfo",
            "banner",
            "navigation",
            "region",
            "generic",
            "group",
            "article",
        }
        is_tag_container = tag in _generic_container_tags
        # An EMPTY role/computed_role is NOT a container signal — only an
        # explicitly-computed generic/container role counts, so a real button
        # or link with no computed_role (common in unit fixtures and lean
        # scrapes) is never penalized.
        is_role_container = (role in _generic_container_roles or computed_role in _generic_container_roles) and (
            bool(role) or bool(computed_role)
        )
        penalized = is_tag_container or is_role_container
        if action == "CLICK":
            # A real interactive target (link/button/input/… with href or an
            # interactive role) is never penalized — it has its own channel.
            interactive_roles = {"button", "link", "a", "submit", "radio", "checkbox", "option", "menuitem", "tab"}
            interactive_tags = {"button", "a", "input", "select", "textarea", "option"}
            if href or role in interactive_roles or computed_role in interactive_roles or tag in interactive_tags:
                return 0
            if not text:
                return 0
            # Prose text-run that only matched via its text -> not a click target.
            if tag in {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li"} or role in {"paragraph", "heading"}:
                penalized = True
        if not penalized:
            return 0
        # Page-level ASSERTs keep their sanctioned page-level path.
        if action == "ASSERT":
            lowered = description.replace("_", " ").lower()
            if any(term in lowered for term in PlaceholderScorer.PAGE_LEVEL_ASSERT_TERMS):
                return 0
        return -40

    #: Tags whose text is a prose run rather than a named control. Headings are
    #: excluded: "practice form page title" legitimately resolves to a bare h5.
    _ASSERT_GENERIC_TEXT_RUN_TAGS: frozenset[str] = frozenset({"p", "span", "li"})
    #: App chrome: a footer/header/nav check passes on any page of a broken app,
    #: so it can never prove a content criterion (t-0547: ``#page-footer`` won).
    _ASSERT_GENERIC_CHROME_TAGS: frozenset[str] = frozenset({"footer", "header", "nav", "aside"})
    #: Class names that carry no identity (a bare ``.text`` wrapper).
    _ASSERT_GENERIC_CLASSES: frozenset[str] = frozenset({"text", "content", "container", "wrapper", "row", "col"})

    @staticmethod
    def _effective_tag(element: dict[str, Any], selector: str) -> str:
        """Element tag, inferred from the selector when the scrape omitted it.

        t-0560: the scraper leaves ``tag`` empty for many elements (the tag
        lives in the selector, e.g. ``p`` or ``p:has-text("Blue Top")``), so a
        bare ``<p>`` slipped past the text-run rule and won the ASSERT.
        """
        tag = str(element.get("tag", "")).strip().lower()
        if tag:
            return tag
        match = re.match(r"^([a-zA-Z][a-zA-Z0-9]*)", selector.strip())
        return match.group(1).lower() if match else ""

    @staticmethod
    def _is_generic_assert_target(element: dict[str, Any], selector: str) -> bool:
        """True when a candidate is a generic text run / global page container.

        t-0542: the gate-2 rule (``verification_strength._GLOBAL_CONTAINERS``)
        already says a page-level container can never prove a criterion; the
        same must hold at ASSERT *resolution* time. A bare prose run
        (``<p>Blue Top</p>``, ``.text``) is the sibling shape: it carries no
        identity, so it can only win on merged page text. t-0547 extended the
        net to app chrome (``footer``/``header``/``nav``/``aside`` tags and
        ``#page-footer``-style selectors) and to a single generic class on any
        tag (``div.text``). t-0560 infers the tag from the selector when the
        scrape omitted it, so ``p:has-text("Blue Top")`` is caught.

        A specific class (``p.account_balance``, ``.cart_total_price``) is NOT
        generic: the same class shape is the golden for real criteria (e.g.
        ".cart_total_price" for "product name and price"), so class-based
        exclusion would demote the answers we want.
        """
        from src.verification_strength import is_global_container

        if is_global_container(selector):
            return True
        tag = PlaceholderScorer._effective_tag(element, selector)
        if tag in PlaceholderScorer._ASSERT_GENERIC_CHROME_TAGS:
            return True
        # A single bare wrapper class on any tag (``.text`` on a div).
        stripped = selector.strip().lower()
        if stripped.startswith(".") and stripped.count(".") == 1 and "[" not in stripped and "#" not in stripped:
            if stripped[1:] in PlaceholderScorer._ASSERT_GENERIC_CLASSES:
                return True
        if tag not in PlaceholderScorer._ASSERT_GENERIC_TEXT_RUN_TAGS:
            return False
        if str(element.get("id", "")).strip() or str(element.get("data_test", "")).strip():
            return False
        classes = str(element.get("classes", "")).strip().lower().split()
        return not classes or any(cls in PlaceholderScorer._ASSERT_GENERIC_CLASSES for cls in classes)

    @staticmethod
    def _assert_generic_winner_penalty(action: str, description: str, element: dict[str, Any], selector: str) -> int:
        """Stop a generic text run / global container winning an element ASSERT.

        t-0542: a generic candidate's merged text can contain the criterion
        words (fast path 100) while the element the criterion names scores far
        lower, so the generic wins the ranking (``p:has-text("Blue Top")``,
        ``#content``, ``.text``). The penalty drops the generic below any
        candidate that carries the criterion's distinctive tokens (structural
        match +15 or better). A page with no specific candidate keeps the
        generic above ``match_threshold`` as a last resort (honest degrade, not
        a hard removal). Page-level ASSERTs keep their sanctioned path.
        """
        if action != "ASSERT":
            return 0
        lowered = description.replace("_", " ").lower()
        if any(term in lowered for term in PlaceholderScorer.PAGE_LEVEL_ASSERT_TERMS):
            return 0
        if not PlaceholderScorer._is_generic_assert_target(element, selector):
            return 0
        # A name/price element is the specific target a content-kind criterion
        # asks for - not a generic run to demote (d-0355).
        if PlaceholderScorer._assert_content_kind_bonus(action, description, element) > 0:
            return 0
        # A generic candidate that carries the criterion's tokens in its own
        # id/class/data-test is not generic for THIS description.
        if PlaceholderScorer._structural_bonus(action, description, element) > 0:
            return 0
        return -90

    @staticmethod
    def is_generic_assert_winner(action: str, description: str, element: dict[str, Any], selector: str) -> bool:
        """True when *element* is a generic ASSERT target that must not win.

        Public wrapper for the text-overlap fast pass (t-0560): a generic run
        accepted there on a two-word overlap must be skipped so the specific
        candidate (or the scorer, which demotes it) decides.
        """
        return PlaceholderScorer._assert_generic_winner_penalty(action, description, element, selector) < 0

    @staticmethod
    def _is_fillable(element: dict[str, Any]) -> bool:
        """Check if an element is a fillable input.

        B-028: role set aligned with ``IntentMatcher._is_fillable`` so journey
        discovery accepts the same elements the resolver does (e.g. role="number"
        quantity steppers).
        """
        role = (element.get("role", "") or "").lower()
        tag = (element.get("tag", "") or "").lower()
        type_attr = (element.get("type", "") or "").lower()
        disabled = element.get("disabled", False)
        readonly = element.get("readonly", False)
        if disabled or readonly:
            return False
        fillable_roles = {
            "input",
            "textarea",
            "select",
            "textbox",
            "searchbox",
            "search_box",
            "combobox",
            "email",
            "password",
            "text",
            "tel",
            "number",
            "spinbutton",
            "date",
            "time",
        }
        fillable_tags = {"input", "textarea", "select"}
        input_types = {"text", "search", "email", "password", "tel", "url", "number", "date", "time"}
        if role in fillable_roles:
            return True
        if tag in fillable_tags:
            if tag == "input":
                return type_attr in input_types or type_attr == ""
            return True
        return False

    @staticmethod
    def _haystack_score(action: str, description: str, element: dict[str, Any]) -> int:
        """Compute score for fast-path haystack matches."""
        score = 100
        # Product-ID bonus for add-to-cart clicks
        if action == "CLICK" and {"add", "cart"}.issubset(SemanticMatcher.get_words(description)):
            raw_product_words = (
                SemanticMatcher.get_words(description, expand_aliases=False) - PlaceholderScorer.PRODUCT_FILTER_WORDS
            )
            if raw_product_words:
                element_id_lower = str(element.get("id", "")).lower().replace("-", " ").replace("_", " ")
                product_word_set = set(" ".join(raw_product_words).lower().split())
                if product_word_set and all(pw in element_id_lower for pw in product_word_set):
                    score += 20
        # Journey-discovered bonus
        if element.get("_journey_discovered") == "true":
            score += 5
        return score

    @staticmethod
    def _structural_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        """Structural match bonus when data-test or id contains description keywords."""
        desc_words = SemanticMatcher.get_words(description)
        desc_content_words = desc_words - {"click", "tap", "press"} if action == "CLICK" else desc_words
        raw_id = str(element.get("id", ""))
        raw_dt = str(element.get("data_test", ""))
        raw_classes = str(element.get("classes", ""))
        # Split camelCase BEFORE lowercasing, then normalise delimiters
        id_words = set(SemanticMatcher._split_camel_case(raw_id).replace("_", " ").replace("-", " ").lower().split())
        data_test_words = set(
            SemanticMatcher._split_camel_case(raw_dt).replace("_", " ").replace("-", " ").lower().split()
        )
        class_words = set(raw_classes.replace("_", " ").replace("-", " ").lower().split())
        # Expand common id abbreviations to their full forms
        _id_expansions: dict[str, set[str]] = {"ref": {"reference"}, "ncd": {"claims", "discount", "bonus"}}
        expanded_id: set[str] = set(id_words)
        for word in id_words:
            if word in _id_expansions:
                expanded_id.update(_id_expansions[word])
        id_words = expanded_id
        expanded_dt: set[str] = set(data_test_words)
        for word in data_test_words:
            if word in _id_expansions:
                expanded_dt.update(_id_expansions[word])
        data_test_words = expanded_dt
        # B-037: CSS classes participate in structural matching (cart table
        # cells carry the price/description words that text alone lacks).
        structural_words = data_test_words | id_words | class_words
        structural_content = structural_words & desc_content_words
        match_count = len(structural_content)
        if match_count >= 2:
            return 80 + match_count * 5
        if match_count == 1:
            # Single-word ID/class match — weaker signal, but still meaningful
            # (e.g. id=quoteRef matches "quote" in "quote reference number",
            #  class=cart_total_price matches "price" in "product name and price")
            return 15
        return 0

    @staticmethod
    def _href_bonus(
        action: str, description: str, desc_words: set[str], element: dict[str, Any], element_words: set[str]
    ) -> int:
        bonus = 0
        href = str(element.get("href", "")).strip().lower()
        if action == "CLICK" and "cart" in desc_words and ("cart" in href or "cart" in element_words):
            bonus += 2
        if action == "CLICK" and "checkout" in desc_words and "checkout" in href:
            bonus += 2
        if action == "CLICK" and "checkout" in desc_words and "payment" in href and "payment" not in desc_words:
            bonus -= 3
        return bonus

    @staticmethod
    def _product_id_bonus(
        action: str, description: str, desc_words: set[str], element: dict[str, Any], element_words: set[str]
    ) -> int:
        if action != "CLICK" or not {"add", "cart"}.issubset(desc_words):
            return 0
        raw_product_words = (
            SemanticMatcher.get_words(description, expand_aliases=False) - PlaceholderScorer.PRODUCT_FILTER_WORDS
        )
        product_words = desc_words - PlaceholderScorer.PRODUCT_FILTER_WORDS
        bonus = 0
        if product_words:
            matched_product_words = len(product_words.intersection(element_words))
            bonus += matched_product_words * 4
            element_id_lower = str(element.get("id", "")).lower().replace("-", " ").replace("_", " ")
            product_word_set = set(" ".join(raw_product_words).lower().split())
            if product_word_set and all(pw in element_id_lower for pw in product_word_set):
                bonus += 20
        return bonus

    @staticmethod
    def _assert_cart_penalty(action: str, description: str, desc_words: set[str], element: dict[str, Any]) -> int:
        if (
            action == "ASSERT"
            and {"cart", "product"}.intersection(desc_words)
            and "cart" in str(element.get("href", "")).lower()
        ):
            return -2
        return 0

    @staticmethod
    def _assert_empty_state_rejects(description: str, element: dict[str, Any]) -> bool:
        """True when an empty-state element cannot satisfy a content ASSERT.

        B-037: on the e-commerce mock, ``#empty_cart`` ("Cart is empty! Please
        add some products.") scored as the top ASSERT candidate for "product
        name and price" because nothing else matched and the empty marker
        shares the word "product(s)". Exclude empty-state text when the
        description signals content presence.
        """
        desc_lower = description.lower()
        text_lower = str(element.get("text", "")).lower()
        empty_signals = (
            "is empty",
            "empty!",
            "no items",
            "no products",
            "no results",
            "no data",
            "nothing here",
            "you have no",
            "there are no",
            "0 items",
        )
        content_signals = ("product", "price", "item", "cart", "basket", "content", "total", "quantity")
        if not any(signal in text_lower for signal in empty_signals):
            return False
        # The description must ask for content — an explicit "cart is empty"
        # assertion ("empty" in the description) is legitimately satisfied by
        # the empty-state element.
        if "empty" in desc_lower:
            return False
        return any(signal in desc_lower for signal in content_signals)

    @staticmethod
    def _assertion_candidate_bonus(action: str, element: dict[str, Any]) -> int:
        if action == "ASSERT":
            role = (element.get("role", "") or "").lower()
            tag = (element.get("tag", "") or "").lower()
            text = (element.get("text", "") or "").strip()
            aria_label = (element.get("aria_label", "") or "").strip()
            if role in {"status", "alert", "log", "marquee"} or tag in {"div", "p", "span"} and (text or aria_label):
                return 2
        return 0

    @staticmethod
    def _role_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        role = str(element.get("role", "")).strip().lower()
        bonus = 0
        if "link" in description.lower() and role == "a":
            bonus += 1
        if "button" in description.lower() and role in {"button", "submit"}:
            bonus += 1
        # B-045: submit-intent descriptions ("submit payment", "place order",
        # "pay bill") must favor the role=submit button over a field whose
        # label happens to share a word with the description (a "Payment Date"
        # input won "submit payment" purely on the shared word "payment").
        # The submit verb is the strongest signal that the target is the
        # form's submit control, not a text-bearing field.
        lowered = description.lower()
        if any(verb in lowered for verb in ("submit", "place", "pay", "register", "send", "confirm")) and role in {
            "button",
            "submit",
        }:
            bonus += 10
        return bonus

    #: Commit-verb CLICK descriptions that name the form's submit action.
    COMMIT_VERBS: tuple[str, ...] = ("pay", "place order", "submit", "confirm")

    @staticmethod
    def _commit_control_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        """Prefer the submit control over a nav/back anchor for a commit click (t-0572).

        A commit-verb CLICK ("Pay", "Place Order", "Submit", "Confirm") must
        target the form's submit control, not a navigation anchor whose text
        merely contains the verb. On the banking mock the nav link "Pay Bills"
        (``a[href="/payments.html"]``) tied the submit ``#pay-bill`` at the
        fast-path 100 and won the longest-text tie-break, so the click never
        navigated and the success ASSERT was scoped to the wrong page (t-0567).
        A submit control gets a bonus that breaks that tie; a non-submit
        element is untouched, so a nav link still wins when no submit control
        is on the page.
        """
        if action != "CLICK":
            return 0
        lowered = description.replace("_", " ").lower()
        if not any(verb in lowered for verb in PlaceholderScorer.COMMIT_VERBS):
            return 0
        tag = str(element.get("tag", "")).strip().lower()
        role = str(element.get("role", "")).strip().lower()
        computed_role = str(element.get("computed_role", "")).strip().lower()
        type_attr = str(element.get("type", "")).strip().lower()
        is_submit_control = (
            tag == "button"
            or (tag == "input" and type_attr in {"submit", "button"})
            or role in {"button", "submit"}
            or computed_role in {"button", "submit"}
        )
        return 15 if is_submit_control else 0

    @staticmethod
    def _journey_discovered_bonus(element: dict[str, Any]) -> int:
        if element.get("_journey_discovered") == "true":
            return 5
        return 0

    @staticmethod
    def _click_role_bonus(action: str, element: dict[str, Any]) -> int:
        if action != "CLICK":
            return 0
        role = str(element.get("role", "")).strip().lower()
        computed_role = str(element.get("computed_role", "")).strip().lower()
        href = str(element.get("href", "")).strip()
        text = str(element.get("text", "")).strip()
        selector = str(element.get("selector", "")).strip().lower()
        element_id = str(element.get("id", "")).strip()
        bonus = 0
        if role in {"button", "link", "a", "submit", "radio", "checkbox", "option"}:
            bonus += 3
        if href:
            bonus += 2
        if not text and not href and "data-" in selector:
            bonus -= 4
        # B-045: form inputs (date/time/text/number fields) are not click
        # targets — a submit-intent description ("submit payment") must not
        # resolve to the "Payment Date" input purely because its label shares
        # a word with the description. Penalise fillable elements for CLICK
        # so the role=submit button wins (it already gets the interactive
        # role bonus +3 and the submit-verb bonus).
        if PlaceholderScorer._is_fillable(element):
            bonus -= 12
        # B-025: Headings are display elements, not click targets.
        # When a div.container has an h4 child with matching text,
        # the heading wins scoring because it has the text. Penalise
        # headings for CLICK so that click target containers (divs
        # with ids) get priority.
        _heading_roles = {"h1", "h2", "h3", "h4", "h5", "h6", "heading"}
        is_heading = role in _heading_roles or computed_role in _heading_roles
        if is_heading and not element_id:
            # Heading without ID — almost certainly a child of a clickable parent
            bonus -= 20
        elif is_heading and element_id:
            # Heading with ID — unusual, but still penalise mildly
            bonus -= 8
        # B-025: Bonus for clickable containers — divs/generic elements with
        # an ID that contain interactive children. These are the intended
        # click targets when the heading child matches text.
        # B-030: the bonus must stay BELOW the interactive-element bonus
        # (link/button +3 role +2 href = +5). A wrapper div like
        # `#do_action` (whose only interactive content is a nested anchor)
        # must never outrank the real button — clicking the wrapper silently
        # does nothing. Containers win text-only matches; interactive
        # elements win when both match.
        _container_roles = {"generic", "group", "region", "article", ""}
        is_container = role in _container_roles or computed_role in _container_roles
        if is_container and element_id:
            # AI-037: skip synthetic ids (ARIA-only appended containers) —
            # they have no real DOM id and are not click targets; the bonus
            # must not let them outscore real buttons/radios.
            if not element.get("synthetic_id"):
                # Container with ID — modest bonus, below real interactive
                # elements (B-030: interactive-first ordering).
                bonus += 3
        return bonus

    @staticmethod
    def _fill_bonus(action: str, element: dict[str, Any]) -> int:
        if action == "FILL" and PlaceholderScorer._is_fillable(element):
            return 3
        return 0

    @staticmethod
    def _assert_visibility_penalty(action: str, element: dict[str, Any], description: str = "") -> int:
        if action == "ASSERT" and element.get("is_visible") is False:
            # B-092: an image criterion ("the Noir Art image loads") is scoped
            # to <img> and the target is often hidden until the preceding click
            # reveals it — the visibility penalty would exclude the real image.
            if description and is_image_criterion(description) and is_image_element(element):
                return 0
            return -40
        return 0

    @staticmethod
    def _hidden_element_penalty(action: str, element: dict[str, Any]) -> int:
        """Penalise hidden elements for interactive actions (non-ASSERT).

        In the real pipeline, pages are scraped per-URL so hidden sections
        aren't in the haystack.  This penalty only applies to eval scenarios
        (single-page scrape of all sections) and future SPA support.

        -30 is significant but not exclusionary: a hidden element with a
        perfect ID match (+80 structural bonus) still scores above a visible
        element with only text overlap (~25).
        """
        if action in {"CLICK", "FILL", "SELECT"} and element.get("is_visible") is False:
            return PlaceholderScorer.HIDDEN_ELEMENT_PENALTY
        return 0

    @staticmethod
    def _click_text_penalty(action: str, description: str, desc_words: set[str], element: dict[str, Any]) -> int:
        if action != "CLICK":
            return 0
        element_text = str(element.get("text", "")).strip()
        desc_content_words = desc_words - {"click", "tap", "press"}
        if not element_text and desc_content_words:
            data_test = str(element.get("data_test", "")).lower().replace("-", " ").replace("_", " ")
            element_id = str(element.get("id", "")).lower().replace("-", " ").replace("_", " ")
            structural_haystack = f"{data_test} {element_id}"
            structural_words = set(structural_haystack.split())
            structural_overlap = len(desc_content_words & structural_words)
            if structural_overlap >= 2:
                return -2
            return -10
        return 0

    @staticmethod
    def _assert_single_class_penalty(action: str, selector: str, element: dict[str, Any]) -> int:
        if action != "ASSERT":
            return 0
        selector_lower = selector.lower()
        is_single_class = (
            selector_lower.startswith(".")
            and selector_lower.count(".") == 1
            and "[" not in selector_lower
            and "#" not in selector_lower
        )
        element_text = str(element.get("text", "")).strip()
        if is_single_class and not element_text:
            return -5
        return 0

    @staticmethod
    def _visual_enrichment_bonus(
        action: str,
        description: str,
        element: dict[str, Any],
        lowered: str,
        icon_classes: str,
        visual_desc: str,
        parent_text: str,
    ) -> int:
        if action != "CLICK":
            return 0
        bonus = 0
        is_icon = element.get("is_icon", False)
        is_decorative = element.get("is_decorative", False)
        if is_decorative:
            bonus -= 10
        if is_icon:
            if any(term in lowered for term in PlaceholderScorer.ICON_SIGNAL_TERMS):
                bonus += 3
            if icon_classes and any(term in icon_classes for term in PlaceholderScorer.ICON_CLASS_PREFIXES):
                bonus += 2
            if visual_desc and any(term in visual_desc for term in ("icon", "button", "label", "aria-label")):
                bonus += 1
        # Parent text bonus
        if parent_text and parent_text != lowered:
            parent_words = set(parent_text.split())
            desc_word_set = set(lowered.replace("_", " ").split())
            parent_overlap = len(parent_words.intersection(desc_word_set))
            if parent_overlap > 0:
                bonus += parent_overlap
        # Visual description bonus
        if visual_desc and visual_desc != lowered:
            visual_words = set(visual_desc.replace("_", " ").split())
            desc_word_set = set(lowered.replace("_", " ").split())
            visual_overlap = len(visual_words.intersection(desc_word_set))
            if visual_overlap > 0:
                bonus += visual_overlap
        return bonus

    # ------------------------------------------------------------------
    # AI-027: Vision-enriched field scoring
    # ------------------------------------------------------------------

    @staticmethod
    def _vision_enriched_bonus(
        action: str,
        description: str,
        element: dict[str, Any],
    ) -> int:
        """Score boost for elements enriched by the vision LLM.

        Uses vision-derived fields (product_name, price, visual_label,
        enrichment_note) to match placeholder descriptions that reference
        specific products or visual characteristics.
        """
        if not element.get("_enriched"):
            return 0

        bonus = 0
        desc_lower = description.replace("_", " ").lower()
        desc_words = set(desc_lower.split())

        # product_name: high-value match for e-commerce descriptions
        product_name = str(element.get("product_name", "") or "").lower()
        if product_name:
            product_words = set(product_name.split())
            overlap = len(desc_words.intersection(product_words))
            if overlap >= 2:
                bonus += overlap * 5  # +10 for 2-word match, +15 for 3-word, etc.
            elif product_name in desc_lower:
                bonus += 10

        # price: match if description mentions a price
        price = str(element.get("price", "") or "").lower()
        if price and any(term in desc_lower for term in ("price", "$", "cost")):
            bonus += 3

        # visual_label: moderate match for descriptive labels
        visual_label = str(element.get("visual_label", "") or "").lower()
        if visual_label:
            label_words = set(visual_label.split())
            overlap = len(desc_words.intersection(label_words))
            if overlap > 0:
                bonus += overlap * 2

        # enrichment_note: low-value contextual match
        note = str(element.get("enrichment_note", "") or "").lower()
        if note:
            note_words = set(note.split())
            overlap = len(desc_words.intersection(note_words))
            if overlap > 0:
                bonus += overlap

        # description field from vision
        vision_desc = str(element.get("description", "") or "").lower()
        if vision_desc:
            vision_words = set(vision_desc.split())
            overlap = len(desc_words.intersection(vision_words))
            if overlap > 0:
                bonus += overlap * 2

        return bonus

    @staticmethod
    def _golden_pattern_bonus(
        element: dict[str, Any],
        golden_patterns: list,
        site_hash: str | None = None,
    ) -> int:
        """Apply a bonus when the element's selector matches a golden pattern.

        Full selector match → +GOLDEN_PATTERN_BONUS (20).
        Substring/tolerance match → scaled to 10.

        B-047 residual: once seeded with a ``site_hash``, a golden pattern is
        only trusted for the site it was curated for — cross-site goldens earn
        nothing (mirrors the learned-pattern gate). Legacy entries with an
        empty ``site_hash`` stay site-agnostic so existing stores keep working
        until rebuilt.

        j-0247: inert (0) when the golden part is switched off
        (``RAG_GOLDEN=0``), even if a caller hands patterns in.
        """
        if not golden_patterns:
            return 0
        if not part_enabled(PART_GOLDEN):
            return 0
        element_selector = str(element.get("selector", "")).strip()
        if not element_selector:
            return 0
        for pattern in golden_patterns:
            if not hasattr(pattern, "selector") or not pattern.selector:
                continue
            if not hasattr(pattern, "source") or pattern.source != "golden":
                continue
            pattern_site = getattr(pattern, "site_hash", "")
            if pattern_site and pattern_site != site_hash:
                _note_golden_scope_skip(pattern.selector, pattern_site, site_hash)
                continue
            if pattern.selector == element_selector:
                return int(PlaceholderScorer.GOLDEN_PATTERN_BONUS * pattern.confidence)
            if element_selector in pattern.selector or pattern.selector in element_selector:
                return int(PlaceholderScorer.GOLDEN_PATTERN_BONUS * 0.5 * pattern.confidence)
        return 0

    @staticmethod
    def _learned_pattern_bonus(
        element: dict[str, Any],
        learned_patterns: list | None,
        site_hash: str | None,
    ) -> int:
        """Apply a bonus for same-site learned patterns (AI-035/B-036 Phase 3).

        A learned pattern is only trusted for the site it was verified on:
        full selector match → +SAME_SITE_LEARNED_BONUS (5) scaled by
        confidence; substring/tolerance match → half. Cross-site learned
        patterns get 0 — they could be actively wrong for this site.

        AI-062 experimental: when AI062_LEARNED_BONUS env var is set, it
        overrides the base bonus magnitude for measurement sweeps.

        j-0247: inert (0) when the learned part is switched off
        (``RAG_LEARNED=0``).
        """
        if not site_hash or not learned_patterns:
            return 0
        if not part_enabled(PART_LEARNED):
            return 0
        element_selector = str(element.get("selector", "")).strip()
        if not element_selector:
            return 0
        for pattern in learned_patterns:
            if not hasattr(pattern, "selector") or not pattern.selector:
                continue
            if not hasattr(pattern, "source") or pattern.source != "learned":
                continue
            if getattr(pattern, "site_hash", "") != site_hash:
                continue
            if pattern.selector == element_selector:
                return int(PlaceholderScorer.SAME_SITE_LEARNED_BONUS * pattern.confidence)
            if element_selector in pattern.selector or pattern.selector in element_selector:
                return int(PlaceholderScorer.SAME_SITE_LEARNED_BONUS * 0.5 * pattern.confidence)
        return 0

    @staticmethod
    def _learned_amount_for(element: dict[str, Any], pattern: Any, *, negative: bool) -> int:
        """Contribution of ONE learned / learned_negative pattern to an element.

        Full selector match → base × confidence; substring/tolerance → half.
        Negative contributions scale by ``hit_count`` up to
        ``LEARNED_NEGATIVE_MAX_HITS`` so a few failures matter but accumulated
        negatives stay below the +80 structural tier.
        """
        base = PlaceholderScorer.LEARNED_NEGATIVE_BONUS if negative else PlaceholderScorer.SAME_SITE_LEARNED_BONUS
        conf = float(getattr(pattern, "confidence", 1.0))
        element_selector = str(element.get("selector", "")).strip()
        sel = str(getattr(pattern, "selector", ""))
        if not sel:
            return 0
        if sel == element_selector:
            amount = int(base * conf)
        elif element_selector in sel or sel in element_selector:
            amount = int(base * 0.5 * conf)
        else:
            return 0
        if negative:
            hits = min(int(getattr(pattern, "hit_count", 1) or 1), PlaceholderScorer.LEARNED_NEGATIVE_MAX_HITS)
            amount *= hits
            amount = min(amount, PlaceholderScorer.LEARNED_NEGATIVE_BONUS * PlaceholderScorer.LEARNED_NEGATIVE_MAX_HITS)
        return amount

    @staticmethod
    def _step_scope_matches(pattern: Any, *, action: str, description: str) -> bool:
        """AI-063: does a learned/negative pattern apply to the CURRENT step?

        A pattern is step-scoped by ``(action_type, description)`` — it only
        feeds the score of the step it was recorded on. Previously the matcher
        keyed on ``selector + site_hash`` only, so one locator's learned
        signal bled onto EVERY step sharing that locator: the add-to-cart
        button is the *correct* pick for the "Add to cart" step but the
        *wrong* pick for the "Cart link" step, and a selector-scoped positive
        reinforced exactly that wrong pick (and a negative would have
        penalized the correct one).

        Matching is exact after normalization (strip the stored ``ACTION: ``
        prefix, lowercase) — precision first. A pattern with NO step identity
        (empty action + description, legacy entries) applies everywhere to
        keep pre-AI-063 stores working; a pattern that names another step is
        skipped entirely (safe direction — a miss costs nothing, a mis-scope
        costs a wrong resolution).
        """
        pat_action = str(getattr(pattern, "action_type", "") or "").strip()
        pat_desc = str(getattr(pattern, "description", "") or "").strip()
        if not pat_action and not pat_desc:
            return True  # legacy / unlabeled: selector+site scope only
        if pat_action and pat_action.upper() != str(action or "").strip().upper():
            return False
        if not pat_desc:
            return True
        # Stored description is the query text "CLICK: Add to cart" (action
        # prefix included). Strip it, then compare case-insensitively.
        stripped = re.sub(rf"^{re.escape(pat_action)}\s*:\s*", "", pat_desc, flags=re.I)
        return stripped.strip().lower() == str(description or "").strip().lower()

    @staticmethod
    def _learned_negative_penalty(
        element: dict[str, Any],
        patterns: list | None,
        site_hash: str | None,
        *,
        action: str,
        description: str,
    ) -> int:
        """Raw accumulated negative penalty for a same-site learned_negative.

        AI-058 mirror of ``_learned_pattern_bonus``: full match −5 × conf,
        substring −2 × conf, scaled by ``hit_count`` up to
        ``LEARNED_NEGATIVE_MAX_HITS``. Returns 0 when no negative matches.
        AI-063: a negative only applies on the step it was recorded on
        (``action`` + ``description`` must match the stored step identity).
        """
        if not site_hash or not patterns:
            return 0
        if not part_enabled(PART_NEGATIVES):
            return 0
        element_selector = str(element.get("selector", "")).strip()
        if not element_selector:
            return 0
        total = 0
        for pattern in patterns:
            if getattr(pattern, "source", "") != "learned_negative":
                continue
            if getattr(pattern, "site_hash", "") != site_hash:
                continue
            if not getattr(pattern, "selector", ""):
                continue
            if not PlaceholderScorer._step_scope_matches(pattern, action=action, description=description):
                continue
            total += PlaceholderScorer._learned_amount_for(element, pattern, negative=True)
        return total

    @staticmethod
    def _learned_net_evidence(
        element: dict[str, Any],
        patterns: list | None,
        site_hash: str | None,
        *,
        action: str,
        description: str,
    ) -> int:
        """Net learned-pattern evidence: positives MINUS negatives (AI-058).

        A ``(action, description, selector, site)`` pair resolves to ONE net
        signal (AI-063 step scoping):
          - positives only  → +bonus (unchanged behavior)
          - negatives only  → −penalty
          - BOTH (the same element is in both stores — e.g. it worked before
            the site changed): majority by ``hit_count``; on a tie the MORE
            RECENT (``last_seen``) wins, and a genuinely ambiguous tie biases
            conservative (a wrong pick costs a test failure; a skip is
            recoverable via self-heal).
        Returns 0 when no same-site learned / learned_negative pattern matches
        the current step (``action`` + ``description``).

        j-0247: each half obeys its own switch — with ``RAG_LEARNED=0`` the
        learned positives are dropped before the net is taken and with
        ``RAG_NEGATIVES=0`` the negatives are, so an off part cannot shift the
        net either way.
        """
        if not site_hash or not patterns:
            return 0
        patterns = [
            pattern
            for pattern in patterns
            if (part_enabled(PART_LEARNED) or getattr(pattern, "source", "") != "learned")
            and (part_enabled(PART_NEGATIVES) or getattr(pattern, "source", "") != "learned_negative")
        ]
        if not patterns:
            return 0
        element_selector = str(element.get("selector", "")).strip()
        if not element_selector:
            return 0

        pos_pattern: Any | None = None
        neg_pattern: Any | None = None
        for pattern in patterns:
            if getattr(pattern, "site_hash", "") != site_hash:
                continue
            if not PlaceholderScorer._step_scope_matches(pattern, action=action, description=description):
                continue
            sel = str(getattr(pattern, "selector", ""))
            if not sel:
                continue
            if sel != element_selector and not (element_selector in sel or sel in element_selector):
                continue
            src = str(getattr(pattern, "source", ""))
            if src == "learned" and pos_pattern is None:
                pos_pattern = pattern
            elif src == "learned_negative" and neg_pattern is None:
                neg_pattern = pattern
            if pos_pattern is not None and neg_pattern is not None:
                break

        pos_amt = PlaceholderScorer._learned_amount_for(element, pos_pattern, negative=False) if pos_pattern else 0
        neg_amt = PlaceholderScorer._learned_amount_for(element, neg_pattern, negative=True) if neg_pattern else 0

        if neg_pattern is None:
            return pos_amt
        if pos_pattern is None:
            return -neg_amt
        pos_hits = int(getattr(pos_pattern, "hit_count", 1) or 1)
        neg_hits = int(getattr(neg_pattern, "hit_count", 1) or 1)
        if pos_hits > neg_hits:
            return pos_amt
        if neg_hits > pos_hits:
            return -neg_amt
        pos_seen = float(getattr(pos_pattern, "last_seen", 0.0) or 0.0)
        neg_seen = float(getattr(neg_pattern, "last_seen", 0.0) or 0.0)
        return -neg_amt if neg_seen >= pos_seen else pos_amt

    # ------------------------------------------------------------------
    # B-014: ASSERT intent-aware scoring
    # ------------------------------------------------------------------

    @staticmethod
    def _is_message_like_assertion(description: str) -> bool:
        """Return True if the description signals a message-like assertion target."""
        lowered = description.lower()
        return any(term in lowered for term in PlaceholderScorer.MESSAGE_LIKE_TERMS)

    @staticmethod
    def _identity_tokens(description: str) -> set[str]:
        """Return the tokens that identify WHICH element a criterion names.

        Action verbs, navigation words, context words and message-structure
        words are removed. A success message and an error message share the
        structure words; only an identity token proves the right element.
        """
        from src.placeholder_resolver import PlaceholderResolver

        tokens = SemanticMatcher.get_words(description, expand_aliases=False)
        return {
            token
            for token in tokens
            if len(token) > 1
            and token not in PlaceholderScorer._MESSAGE_STRUCTURE_WORDS
            and token not in PlaceholderResolver.ACTION_VERBS
            and token not in PlaceholderResolver.ACTION_CONTEXT_WORDS
            and token not in PlaceholderResolver.NAVIGATION_WORDS
        }

    @staticmethod
    def _polarity_term_in_text(text: str, terms: tuple[str, ...]) -> bool:
        """True when `text` carries one of `terms` outside any negation window.

        Token scan instead of substring scan: "could not be completed" does not
        count as positive because "completed" sits within ``_NEGATION_WINDOW``
        tokens of "not". The element's own name (id/selector/class) is scanned
        separately and stays flat - a name is not phrased in sentences.
        """
        tokens = re.findall(r"[a-z']+", text.lower())
        others = PlaceholderScorer._NEGATORS - {"no"}
        for index, token in enumerate(tokens):
            for term in terms:
                if term not in token:
                    continue
                negated = False
                for j in range(index - 1, max(-1, index - PlaceholderScorer._NEGATION_WINDOW - 1), -1):
                    word = tokens[j]
                    if (word == "no" and j == index - 1) or word in others:
                        negated = True
                        break
                if not negated:
                    return True
        return False

    @staticmethod
    def _message_outcome_conflict(description: str, element: dict[str, Any]) -> bool:
        """True when a message criterion's outcome opposes the element's (Class C).

        "transfer success message" must not accept ``#transfer-error``; an
        error criterion must not accept a success element. An absence check
        ("no error message", "popup closed") is exempt - it asserts the
        opposite on purpose and is handled by the polarity assertion type.
        """
        lowered = description.lower()
        if any(term in lowered for term in PlaceholderScorer._ABSENCE_PREFIXES):
            return False
        wants_positive = any(term in lowered for term in PlaceholderScorer._POSITIVE_OUTCOME_TERMS)
        wants_negative = any(term in lowered for term in PlaceholderScorer._NEGATIVE_OUTCOME_TERMS)
        if not (wants_positive or wants_negative):
            return False
        text = str(element.get("text", "")).lower()
        structure = " ".join(
            str(element.get(key, ""))
            for key in ("selector", "id", "classes", "aria_label", "accessible_name", "data_test")
        ).lower()
        element_positive = PlaceholderScorer._polarity_term_in_text(
            text, PlaceholderScorer._POSITIVE_OUTCOME_TERMS
        ) or any(term in structure for term in PlaceholderScorer._POSITIVE_OUTCOME_TERMS)
        element_negative = PlaceholderScorer._polarity_term_in_text(
            text, PlaceholderScorer._NEGATIVE_OUTCOME_TERMS
        ) or any(term in structure for term in PlaceholderScorer._NEGATIVE_OUTCOME_TERMS)
        if wants_positive and element_negative and not element_positive:
            return True
        if wants_negative and element_positive and not element_negative:
            return True
        return False

    @staticmethod
    def _assert_message_floor_rejects(description: str, element: dict[str, Any]) -> bool:
        """True when a message-like ASSERT candidate is a guess (t-0754 Class C).

        The candidate must share at least one identity token with the criterion
        and must not carry the opposite outcome. Otherwise the criterion skips
        honestly instead of passing on a wrong element.
        """
        if not PlaceholderScorer._is_message_like_assertion(description):
            return False
        if PlaceholderScorer._message_outcome_conflict(description, element):
            return True
        # The identity floor guards only the generic/weak shapes the generic
        # guard already suspects (a bare wrapper, a merged-text run, app
        # chrome). A specific class or id is a legitimate candidate: the same
        # shape (``.account_balance``, ``.cart_total_price``) is a golden for
        # real criteria, so it is never demoted by class alone.
        selector = str(element.get("selector", "")).strip()
        if not PlaceholderScorer._is_generic_assert_target(element, selector):
            return False
        identity = PlaceholderScorer._identity_tokens(description)
        if not identity:
            return False
        element_tokens = SemanticMatcher.get_words(
            PlaceholderScorer._build_haystack(element).lower(), expand_aliases=False
        )
        return not (identity & element_tokens)

    @staticmethod
    def _assert_action_penalty(action: str, description: str, element: dict[str, Any]) -> int:
        """Penalize interactive elements for ASSERT targeting message-like descriptions.

        ASSERT for "confirmation message" should not resolve to buttons or
        action-oriented links. This penalty ensures display elements are
        preferred over interactive ones for message assertions.
        """
        if action != "ASSERT":
            return 0

        if not PlaceholderScorer._is_message_like_assertion(description):
            return 0

        role = str(element.get("role", "")).strip().lower()
        tag = str(element.get("tag", "")).strip().lower()
        href = str(element.get("href", "")).strip()
        classes = str(element.get("classes", "")).lower()
        selector = str(element.get("selector", "")).lower()
        text = str(element.get("text", "")).lower()

        # Buttons that are part of a modal/dialog are VALID popup assertion targets.
        # They prove the popup exists (e.g., "Continue Shopping" button in cart modal).
        is_modal_element = any(
            term in classes or term in selector for term in ("modal", "dialog", "close-modal", "overlay")
        )
        is_popup_button = any(term in text for term in ("continue", "close", "confirm", "ok"))
        if is_modal_element and is_popup_button:
            return 0  # No penalty for buttons inside modals

        # Buttons are poor assertion targets for messages (unless modal-related)
        if role in {"button", "submit"} or tag == "button":
            return -15

        # Links with action-oriented hrefs are poor targets
        if (role == "link" or tag == "a") and href:
            if any(term in href.lower() for term in ("delete", "remove", "cart", "action")):
                return -10

        return 0

    @staticmethod
    def _assert_message_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        """Reward display elements for ASSERT targeting message-like descriptions.

        Dialog/alert roles and content elements with confirmation-like text
        are ideal targets for ASSERT tokens seeking messages.
        """
        if action != "ASSERT":
            return 0

        if not PlaceholderScorer._is_message_like_assertion(description):
            return 0

        # t-0754 Class C: never reward a message element whose outcome opposes
        # the criterion (an error sibling for a success message).
        if PlaceholderScorer._message_outcome_conflict(description, element):
            return 0

        role = str(element.get("role", "")).strip().lower()
        tag = str(element.get("tag", "")).strip().lower()
        text = str(element.get("text", "")).strip().lower()
        aria_label = str(element.get("aria_label", "")).strip().lower()
        aria_role = str(element.get("aria_role", "")).strip().lower()

        # Dialog/alert roles are ideal for confirmation messages
        if role in {"dialog", "alertdialog", "alert", "status"}:
            return 15

        # ARIA-based alert roles
        if aria_role in {"dialog", "alertdialog", "alert", "status"}:
            return 12

        # Content elements with confirmation-like text
        if tag in {"div", "p", "span"} and text:
            if any(term in text for term in PlaceholderScorer.CONFIRMATION_TEXT_TERMS):
                return 10

        # ARIA label with confirmation-like content
        if aria_label and any(term in aria_label for term in PlaceholderScorer.CONFIRMATION_TEXT_TERMS):
            return 8

        return 0

    @staticmethod
    def _text_content_bonus(description: str, element: dict[str, Any]) -> int:
        """Reward elements whose text content overlaps with the description."""
        element_text = str(element.get("text", "")).strip()
        if not element_text:
            return 0
        # Punctuation-normalise before tokenising ("excess:" should match "excess").
        norm_elem_text = re.sub(r"[^a-zA-Z0-9\s]", " ", element_text).lower()
        norm_elem_text = re.sub(r"\s+", " ", norm_elem_text).strip()
        norm_desc_text = re.sub(r"['\"]", "", description)
        norm_desc_text = re.sub(r"[^a-zA-Z0-9\s]", " ", norm_desc_text).lower()
        norm_desc_text = re.sub(r"\s+", " ", norm_desc_text).strip()
        if norm_elem_text in norm_desc_text or norm_desc_text in norm_elem_text:
            return 10
        # Word overlap fallback
        elem_text_words = set(norm_elem_text.split())
        desc_text_words = set(norm_desc_text.split()) - PlaceholderScorer.ACTION_CONTEXT_WORDS
        if desc_text_words:
            text_overlap = len(elem_text_words & desc_text_words)
            if text_overlap >= max(1, len(desc_text_words) // 2):
                # AI-037: proportional reward — more overlapping tokens means a
                # stronger match. Without this, "compulsory excess information"
                # ties "voluntary excess" (both overlap "excess" once at the
                # +5 floor) and document order breaks the tie wrongly.
                return 5 + 2 * (text_overlap - 1)
        return 0

    @staticmethod
    def _page_level_assert_bonus(action: str, description: str, element: dict[str, Any]) -> int:
        """Bonus for page-level semantic assertions (e.g., 'order summary displayed').

        These assertions don't map to specific element text but describe
        the presence of content on a page. We reward content-bearing elements
        when the description contains page-level semantic terms.
        """
        if action != "ASSERT":
            return 0

        lowered = description.replace("_", " ").lower()
        if not any(term in lowered for term in PlaceholderScorer.PAGE_LEVEL_ASSERT_TERMS):
            return 0

        role = str(element.get("role", "")).strip().lower()
        tag = str(element.get("tag", "")).strip().lower()
        text = str(element.get("text", "")).strip()
        classes = str(element.get("classes", "")).lower()
        selector = str(element.get("selector", "")).lower()

        # ── Structural context bonus ──
        # Reward elements inside tables/lists when the description mentions
        # cart items, order details, or similar table/list concepts.
        table_keywords = ("cart", "item", "order", "listed", "details", "summary", "product")
        has_table_context = any(term in lowered for term in table_keywords)
        if has_table_context:
            # Elements in table structures (selector contains table/tr/td/th)
            if any(term in selector for term in ("table", "tbody", "tr", "td", "th")):
                if role in {"cell", "row", "columnheader", "rowheader"} and text:
                    return 8  # Strong signal: table cell with text for cart/order assertion
            # List items
            if role in {"listitem"} and tag in {"li"} and text:
                return 6

        # Content-bearing elements get a base bonus
        content_roles = {
            "cell",
            "row",
            "columnheader",
            "rowheader",
            "listitem",
            "list",
            "treeitem",
            "region",
            "article",
            "section",
            "heading",
            "paragraph",
            "text",
        }
        content_tags = {
            "td",
            "th",
            "tr",
            "li",
            "ul",
            "ol",
            "table",
            "div",
            "p",
            "span",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
        }

        if (role in content_roles or tag in content_tags) and text:
            return 3

        # Modal/dialog elements for popup assertions
        if any(term in lowered for term in ("popup", "confirmation popup", "appears")):
            if role in {"dialog", "alertdialog", "alert", "status"}:
                return 10
            if any(
                term in classes or term in selector for term in ("modal", "dialog", "popup", "overlay", "close-modal")
            ):
                return 8
            if any(term in text.lower() for term in ("continue", "close", "confirm", "success", "thank")):
                return 6

        return 0
