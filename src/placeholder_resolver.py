"""Resolve placeholder descriptions against scraped page elements.

Orchestrates semantic matching (SemanticMatcher) and intent filtering
(IntentMatcher) to produce ranked candidate lists for the live pipeline
(PlaceholderOrchestrator → rank_candidates → SemanticCandidateRanker).
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from src.content_scoping import is_image_criterion, is_image_element
from src.intent_matcher import IntentMatcher
from src.page_identity import same_page
from src.placeholder_scorers import PlaceholderScorer
from src.semantic_matcher import SemanticMatcher

logger = logging.getLogger(__name__)

# A result/status page is reached by an action, not usually by a nav link.
# When the description names one, a link must name it too before the link can
# win; otherwise the parent page's "Transfer" link would beat the success page.
_RESULT_WORDS = frozenset(
    {"success", "successful", "confirmation", "confirmed", "error", "failure", "failed", "receipt", "message", "thank"}
)


def _css_escape_id(value: str) -> str:
    r"""Escape a raw ID value for safe use in a CSS #id selector.

    CSS selectors require certain characters to be escaped with backslashes.
    For example, an ID like ``add-to-cart-test.allthethings()-t-shirt-(red)``
    must become ``\(add-to-cart-test\.allthethings\(\)-t-shirt-\(red\)``
    to be parsed correctly by Playwright's CSS selector engine.

    Handles CSS special characters: space, tab, linefeed, #, ", ', \, ,, !, $,
    %, &, *, (, ), +, :, ;, <, =, >, ?, @, [, ], ^, `, {, |, }, ~ and control chars.
    """
    if not value:
        return value
    escape_chars = r'"\'' + r"""#&*,/><:=?@[\]^`{|}~!$%();+""" + "\t\n\r\x0c"
    result = []
    for char in value:
        if char in escape_chars:
            result.append(f"\\{char}")
        else:
            result.append(char)
    return "".join(result)


def _default_min_confidence() -> float:
    """Return the minimum confidence threshold from environment or default."""
    try:
        return float(os.environ.get("PLACEHOLDER_MIN_CONFIDENCE", "0.3"))
    except ValueError, TypeError:
        return 0.3


class PlaceholderResolver:
    """Match placeholder descriptions to real scraped locators."""

    def __init__(
        self,
        match_threshold: int = 1,
        min_confidence: float | None = None,
    ) -> None:
        self.match_threshold = match_threshold
        self.min_confidence = min_confidence if min_confidence is not None else _default_min_confidence()

    def _build_element_haystack(self, element: dict[str, Any]) -> str:
        """Return a single string containing all searchable metadata for an element.

        All delimiters (hyphens, underscores) are normalized to spaces to ensure
        that 'login button' matches 'login-button'.
        """
        parts = [
            str(element.get("selector", "")),
            str(element.get("text", "")),
            str(element.get("role", "")),
            str(element.get("href", "")),
            str(element.get("title", "")),
            str(element.get("aria_label", "")),
            str(element.get("name", "")),
            str(element.get("id", "")),
            str(element.get("classes", "")),
            str(element.get("value", "")),
            str(element.get("placeholder", "")),
            str(element.get("icon_classes", "")),
            str(element.get("icon_unicode", "")),
            str(element.get("visual_description", "")),
            str(element.get("parent_text", "")),
            str(element.get("aria_icon_label", "")),
            str(element.get("accessible_name", "")),
            str(element.get("data_test", "")),
        ]
        raw_haystack = " ".join(part for part in parts if part).lower()
        return re.sub(r"[_-]+", " ", raw_haystack)

    @staticmethod
    def _identity_kind(element: dict[str, Any]) -> int:
        """Return how strongly an element names itself (0 = a bare tag).

        Used by the CLICK tie-break in ``rank_candidates`` (t-0998): a wrapper
        and its own heading can tie the real target on score, and only the
        element with an id / data-test / class / name is the control.
        """
        if str(element.get("id", "")).strip() or str(element.get("data_test", "")).strip():
            return 2
        if str(element.get("classes", "")).strip() or str(element.get("name", "")).strip():
            return 1
        return 0

    @staticmethod
    def _is_embedded_text(text: str, container: str) -> bool:
        """True when *text* sits inside *container* as whole words (t-1011).

        The CLICK tie-break reads one candidate's text inside another's as DOM
        nesting: a wrapper's text is the merged text of its children, so it
        holds a child's text verbatim. Whole words matter, because a word form
        is not nesting - the banking nav link "Pay Bills" contains the string
        "Pay Bill", but it does not contain the submit control of that name,
        and demoting the nav link there silently replaced the pre-t-0572 tie
        that ``tests/test_submit_preference.py`` pins.
        """
        if not text or not container or text == container:
            return False
        return re.search(rf"(?<!\w){re.escape(text)}(?!\w)", container) is not None

    @staticmethod
    def _is_assertion_candidate(element: dict[str, Any]) -> bool:
        """Return True when the scraped element is plausible for visibility assertions."""
        role = str(element.get("role", "")).strip().lower()
        href = str(element.get("href", "")).strip()
        text = str(element.get("text", "")).strip()

        if role in {"region", "list", "listitem", "article", "heading", "paragraph", "text", "div", "span"}:
            return True
        if not href and text:
            return True
        return False

    ACTION_CONTEXT_WORDS = {
        "a",
        "an",
        "and",
        "appears",
        "click",
        "correctly",
        "dialog",
        "enter",
        "field",
        "fill",
        "for",
        "hover",
        "input",
        "in",
        "into",
        "loads",
        "modal",
        "next",
        "on",
        "or",
        "popup",
        "press",
        "select",
        "successfully",
        "tap",
        "the",
        "text",
        "to",
        "type",
        "visible",
        "with",
    }

    ACTION_VERBS = {
        "add",
        "buy",
        "remove",
        "delete",
        "submit",
        "register",
        "sign",
        "login",
        "logout",
        "place",
        "proceed",
        "continue",
        "close",
        "dismiss",
        "cancel",
        "click",
    }

    NAVIGATION_WORDS = {
        "link",
        "icon",
        "button",
        "go",
        "open",
        "navigate",
        "header",
        "menu",
        "tab",
    }

    # B-016: Negation words that signal the absence or emptiness of content.
    # Universal — not domain-specific. When the element text contains these but
    # the description signals positive content, the match is rejected.
    _NEGATION_WORDS: frozenset[str] = frozenset(
        {
            "empty",
            "none",
            "no items",
            "no results",
            "not found",
            "nothing",
            "no data",
            "not available",
            "unavailable",
            "out of stock",
            "sold out",
            "deleted",
            "removed",
        }
    )

    # B-016: Positive-content indicators — presence signals in the description
    # that contradict a negation word in the element text.
    _POSITIVE_INDICATORS: frozenset[str] = frozenset(
        {
            "with items",
            "selected",
            "loaded",
            "present",
            "available",
            "in cart",
            "in basket",
            "content",
            "results",
            "found",
            "displayed",
            "shown",
            "visible",
            "non-empty",
            "has",
            "contains",
        }
    )

    @staticmethod
    def _is_negated(element_text: str, action_description: str) -> bool:
        """Return True when element text signals absence but description signals presence.

        E.g. element says "Your cart is empty!" but description says "cart content with items".
        This is a domain-agnostic heuristic — negation vs. presence contradiction.
        """
        has_negation = any(neg in element_text for neg in PlaceholderResolver._NEGATION_WORDS)
        has_positive = any(pos in action_description for pos in PlaceholderResolver._POSITIVE_INDICATORS)
        return has_negation and has_positive

    @staticmethod
    def text_matches_description(element_text: str, action_description: str) -> bool:
        """Check if element's visible text plausibly matches the action description.

        Strategy (fast-to-slow):
        1. Negation gate (B-016) — reject absence-vs-presence contradictions.
        2. Direct containment — substring match after normalisation.
        3. Key phrase extraction (R-001) — match short element text against
           key phrases from verbose descriptions.
        4. Word-overlap — keyword intersection minus context words.
        5. Action-verb check — shared action verbs signal intent match.
        6. Semantic similarity (B-016) — delegate to SemanticMatcher for
           synonym-aware Jaccard scoring. Threshold 0.25 catches "Login"≈"Sign in"
           without false-positive noise.
        """
        if not action_description:
            return False

        norm_desc = re.sub(r"['\"']", "", action_description)
        norm_desc = re.sub(r"[_\s]+", " ", norm_desc).strip().lower()
        action_part = re.split(r"\s+(?:for|next\s+to|beside|on|with|by|above|below)\s+", norm_desc)[0]

        if not element_text:
            return False

        norm_text = re.sub(r"[_\s]+", " ", element_text).strip().lower()

        # B-016: Negation gate — reject when element signals absence but description
        # signals positive content (e.g. "cart is empty" ≠ "cart with items").
        if PlaceholderResolver._is_negated(norm_text, norm_desc):
            return False

        # --- Original matching logic (unchanged) ---
        if norm_text in norm_desc or norm_desc in norm_text:
            return True
        if norm_text in action_part or action_part in norm_text:
            return True

        # R-001: Key phrase extraction for verbose descriptions.
        # Descriptions like "Dress category link in the left sidebar" should match
        # element text "Dress". Extract quoted substrings and noun phrases.
        key_phrases: list[str] = []
        quoted = re.findall(r'["\']([^"\']+)["\']', norm_desc)
        key_phrases.extend(quoted)

        # Extract noun phrase before context words
        context_words = {
            "link",
            "button",
            "in",
            "on",
            "at",
            "next",
            "to",
            "beside",
            "section",
            "list",
            "menu",
            "header",
            "page",
            "sidebar",
            "navigation",
            "the",
            "a",
            "an",
        }
        words = norm_desc.split()
        noun_words: list[str] = []
        for w in words:
            if w in context_words:
                break
            if len(w) > 1 and w not in PlaceholderResolver.ACTION_CONTEXT_WORDS:
                noun_words.append(w)
        if len(noun_words) >= 1:
            key_phrases.append(" ".join(noun_words))

        # Also try the last meaningful phrase (e.g., "Blue Top" from "Add to cart button next to Blue Top")
        # by splitting on common prepositions
        preposition_split = re.split(
            r"\s+(?:next\s+to|beside|before|after|above|below|under|near|around)\s+", norm_desc
        )
        if len(preposition_split) > 1:
            last_phrase = preposition_split[-1].strip()
            if last_phrase:
                key_phrases.append(last_phrase)

        for phrase in key_phrases:
            phrase_words = len(phrase.split())
            text_word_count = len(norm_text.split())
            if phrase_words > 0:
                word_ratio = max(text_word_count, phrase_words) / min(text_word_count, phrase_words)
                # Accept if word ratio <= 3 to avoid "cart" matching "Add to cart"
                # while still allowing "Backpack" ≈ "Sauce Labs Backpack"
                if word_ratio < 3 and (norm_text == phrase or phrase in norm_text or norm_text in phrase):
                    return True

        # t-0468: a shared action verb is intent, not identity. When the
        # description names an identity token (a non-verb, non-role word) and
        # the element text contains none of them, it is a different control -
        # do not let a shared verb or a half-word overlap stand as evidence.
        # Expanded tokens are used so a real synonym in TOKEN_EXPANSIONS still
        # counts as the same identity.
        identity_tokens = (
            SemanticMatcher.get_words(action_part, expand_aliases=True)
            - PlaceholderResolver.ACTION_VERBS
            - PlaceholderResolver.ACTION_CONTEXT_WORDS
            - PlaceholderResolver.NAVIGATION_WORDS
        )
        element_tokens = SemanticMatcher.get_words(norm_text, expand_aliases=True)
        if identity_tokens and not identity_tokens.intersection(element_tokens):
            return False

        desc_words = set(action_part.split()) - PlaceholderResolver.ACTION_CONTEXT_WORDS
        text_words = set(norm_text.split())
        if desc_words and text_words:
            overlap = len(desc_words & text_words)
            if overlap >= max(1, len(desc_words) // 2):
                return True

        action_words = set(action_part.split()) & PlaceholderResolver.ACTION_VERBS
        if action_words and action_words & text_words:
            return True

        # B-016: Synonym-aware fallback — catches "Login" vs "Sign in" via
        # SemanticMatcher.TOKEN_EXPANSIONS (the single source of synonym truth).
        #
        # Uses two metrics to avoid the false-positive / false-negative trade-off:
        # 1. Recall (desc_tokens ⊆ text_tokens): if every meaningful word from
        #    the description is covered by the element's expanded token set, match.
        #    This handles "Create account" ⊆ expanded("Sign Up") even when Jaccard
        #    is diluted by one-sided expansions.
        # 2. Jaccard (intersection / union): catches symmetric overlaps like
        #    "Login" / "Sign in" where both sides have comparable expansion sizes.
        #    Threshold 0.25 is conservative — the containment and word-overlap gates
        #    above already handled easy cases, so this fires only on borderline matches.
        syn_desc_tokens = SemanticMatcher.get_words(action_part, expand_aliases=True)
        syn_text_tokens = SemanticMatcher.get_words(norm_text, expand_aliases=True)
        if syn_desc_tokens and syn_text_tokens:
            # Recall: description fully covered by element tokens?
            if syn_desc_tokens.issubset(syn_text_tokens):
                return True
            # Jaccard: symmetric overlap
            syn_union = syn_desc_tokens | syn_text_tokens
            syn_intersection = syn_desc_tokens & syn_text_tokens
            if syn_union:
                jaccard = len(syn_intersection) / len(syn_union)
                if jaccard >= 0.25:
                    return True

        return False

    def rank_candidates(
        self,
        action: str,
        description: str,
        page_elements: list[dict[str, Any]],
        golden_patterns: list | None = None,
        site_hash: str | None = None,
        criterion: str = "",
    ) -> list[tuple[int, dict[str, Any]]]:
        """Return scored candidate elements in descending match order.

        Args:
            golden_patterns: Optional list of RetrievedPattern from RAG
                retriever for golden-pattern scoring bonus.
            site_hash: Current site's one-way domain hash — enables the
                same-site learned-pattern bonus (AI-035 Phase 2).
            criterion: t-1908 — the criterion sentence and its expected text. The
                selector choice must see the object and the claim, not only the
                compressed placeholder phrase. An element that shares a content
                word with the criterion earns a bounded bonus and counts as text
                evidence, so an ambiguous phrase is decided by the claim. This
                boost applies to ASSERT only: for CLICK/FILL the criterion is
                the whole test (one sentence can cover a whole form), so it
                must not outrank the specific field or target the step names.
        """
        desc_words = SemanticMatcher.get_words(description)
        # t-1908 was written for an ASSERT phrase ("success message") that must
        # be judged by the claim ("product added to cart"). A CLICK/FILL has
        # its own specific target; applying the whole-test criterion there let
        # "Fill in the checkout form (... card details)" outrank CVC (#cvv) and
        # made the top candidate Cardholder Name, which failed validation.
        use_criterion = action == "ASSERT" and bool(criterion)
        criterion_words = SemanticMatcher.get_words(criterion) if use_criterion else set()
        if not desc_words:
            return []

        normalized_description = description.replace("_", " ").lower().strip()
        ranked: list[tuple[int, dict[str, Any]]] = []

        for element in page_elements:
            selector = str(element.get("selector", "")).strip()
            if not selector:
                continue

            role = str(element.get("role", "")).strip().lower()
            if role == "hidden":
                continue

            if element.get("is_visible") is False and action != "ASSERT":
                # B-054/B-055: a hard drop removes later-step SPA fields — on a
                # multi-step form the later steps are display:none at scrape
                # time, so the real target never enters the pool and the
                # resolver falls back to a visible step-1 field.
                #
                # Keep the hidden element ONLY when the description is
                # literally present in its own text: decisive evidence that
                # this is the intended target. A generic hidden overlay control
                # (a "Confirm" button behind a modal) has no such text match and
                # stays excluded, which is the contract test_placeholder_resolver
                # pins for CLICK.
                hidden_haystack = self._build_element_haystack(element).lower()
                if not hidden_haystack or normalized_description not in hidden_haystack:
                    logger.debug(
                        "Skipping hidden element '%s' (is_visible=False, no text match) for '%s' (action=%s)",
                        selector,
                        description,
                        action,
                    )
                    continue
                logger.debug(
                    "Keeping hidden element '%s' (is_visible=False, decisive text match) for '%s' (action=%s)",
                    selector,
                    description,
                    action,
                )

            if action == "FILL" and not IntentMatcher._is_fillable(element):
                continue

            if not IntentMatcher.matches(action, description, element):
                continue

            # ASSERT gate: haystack matches must be assertion candidates
            haystack = self._build_element_haystack(element).lower()
            if haystack and normalized_description in haystack:
                if action == "ASSERT" and not self._is_assertion_candidate(element):
                    continue

            # Delegate scoring to PlaceholderScorer
            score = PlaceholderScorer.compute_element_score(
                action,
                description,
                element,
                selector,
                self.match_threshold,
                golden_patterns=golden_patterns,
                site_hash=site_hash,
            )
            if use_criterion:
                # t-1908: the criterion is the claim; the placeholder phrase is the
                # model's compression of it. Score the element against the claim
                # too, weighted above the phrase, so an ambiguous phrase ("success
                # message") cannot outvote the object the criterion names ("product
                # added to cart"). A criterion with no match leaves the phrase score
                # exactly as it was. ASSERT only, per the gate above.
                criterion_score = PlaceholderScorer.compute_element_score(
                    action,
                    criterion,
                    element,
                    selector,
                    self.match_threshold,
                )
                if score is None:
                    score = criterion_score
                elif criterion_score is not None:
                    score += criterion_score * 3
            if score is not None:
                ranked.append((score, element))

        # t-1004: text evidence outranks every bonus. A candidate that shares
        # no word with the step can only have scored on the bonuses a kind or a
        # role earns - a button earns +10 role and +15 commit on a description
        # that merely names a submit verb - so it must never sit above a
        # candidate whose own haystack names the step. eval-005 lost CLICK
        # "Pay in Full" to a visible "Back" button (31) while the hidden,
        # exactly-named #paymentFull scored 30 (100 for the text, -30 hidden,
        # -40 container).
        #
        # The tier uses the words the scorer already scored, so it adds no third
        # vocabulary: 1 when the description is a literal part of the element's
        # haystack (the scorer's fast path) or shares a word with it (its slow
        # path), else 0. It only orders the candidates that are already in this
        # page's list: it never adds one back and never compares across pages.
        def _text_tier(element: dict[str, Any]) -> int:
            haystack = self._build_element_haystack(element).lower()
            if normalized_description and normalized_description in haystack:
                return 1
            words = SemanticMatcher.get_words(haystack, expand_aliases=False)
            if desc_words & words:
                return 1
            # t-1908: a candidate that names the criterion is text evidence too,
            # for ASSERT only (criterion_words is empty for CLICK/FILL).
            return int(bool(criterion_words & words))

        textual = {id(element): _text_tier(element) for _score, element in ranked}

        # Sort globally: 1) text evidence, 2) score desc, 3) the CLICK tie-break
        # below, 4) text length desc, 5) selector specificity desc.
        #
        # t-0998: a CLICK target is the element that names itself, not its wrapper
        # and not its label. A page-section wrapper's haystack is the merged text
        # of its children, so it ties a real target inside it and then wins on
        # text length (eval-005: the product card ``#productCar`` lost a 3-way tie
        # to the ``#page-product`` section wrapper). A bare ``h4``/``span`` label
        # inside an identified control ties for the same reason and must not win
        # either - clicking a bare tag selector is not clicking the control.
        # Only CLICK is reordered: an ASSERT legitimately targets a section
        # container (``#cart_contents_container``), so the same demotion there
        # would drop correct answers.
        click_text = (
            {id(element): " ".join(str(element.get("text", "")).lower().split()) for _score, element in ranked}
            if action == "CLICK"
            else {}
        )

        def _loses_to_tied_neighbour(score: int, element: dict[str, Any]) -> bool:
            """True when a tied candidate with a stronger identity owns this text."""
            own = click_text.get(id(element), "")
            if not own:
                return False
            kind = PlaceholderResolver._identity_kind(element)
            for other_score, other in ranked:
                if other is element or other_score != score:
                    continue
                other_text = click_text.get(id(other), "")
                if not other_text or other_text == own:
                    continue
                other_kind = PlaceholderResolver._identity_kind(other)
                if PlaceholderResolver._is_embedded_text(other_text, own):
                    # Another tied candidate's whole text sits inside mine: I am
                    # the wrapper that matched on aggregate text.
                    if other_kind >= kind:
                        return True
                elif PlaceholderResolver._is_embedded_text(own, other_text) and kind == 0 and other_kind >= 1:
                    # A bare label inside an identified target: not the target.
                    return True
            return False

        # Compute the demotion BEFORE sorting: ``list.sort`` empties the list
        # while it runs, so a key function that reads ``ranked`` would see no
        # neighbours and never demote anything.
        demoted = {
            id(element): _loses_to_tied_neighbour(score, element) for score, element in ranked if action == "CLICK"
        }

        # d-0111 / d-0112 (t-1238): the ASSERT path used to choose an element the
        # walk RECORDED as not visible (a hidden heading whose text matched still
        # won on text evidence), and an element that sat inside a consent banner or
        # promo overlay. Both only fail when the test runs. The bucket puts the
        # candidate we can stand behind first: an assert that asks to SEE something
        # never prefers a recorded-hidden or in-overlay element while a content
        # element qualifies. A "gone/closed/removed" criterion is the opposite ask
        # and is left alone, and an image criterion keeps the B-092 exemption.
        stand_behind = {
            id(element): PlaceholderResolver._assert_stand_behind(action, description, element)
            for _score, element in ranked
        }

        ranked.sort(
            key=lambda item: (
                # Negated: ``reverse=True`` below, and a bucket of 1 must sort
                # LAST, not first.
                -stand_behind.get(id(item[1]), 0),
                textual.get(id(item[1]), 0),
                item[0],
                not demoted.get(id(item[1]), False),
                len(str(item[1].get("text", "")).strip()),
                len(str(item[1].get("selector", "")).strip()),
            ),
            reverse=True,
        )

        # Enforce global slice cap across all available pool items
        return ranked[:20]

    @staticmethod
    def _assert_stand_behind(action: str, description: str, element: dict[str, Any]) -> int:
        """Rank of an ASSERT candidate by what the walk actually recorded (d-0111).

        ``0`` - an element a visibility assert can honestly point at: the page
        showed it, and it is not part of a banner or modal overlay.
        ``1`` - the look recorded it hidden, or inside an overlay container, or
        could not say whether it is (``in_overlay`` is None). It is demoted below
        every candidate that scored ``0``, never dropped: an ASSERT that only has
        such elements still resolves to the best of them, and the caller can see
        which kind it got.

        t-1255: an UNKNOWN marker is demoted too. The old test was
        ``is True``, so ``None`` - the probe's "could not be evaluated" - scored 0
        and could win a visibility assert on nothing but a failed question. Unknown
        is not evidence of content. An element with no ``in_overlay`` key at all
        was never asked the question (a pool the probe did not see) and stays at
        ``0``.

        Three cases stay at ``0`` on purpose:

        - an ABSENCE criterion ("popup closed", "item removed") asks for the
          element to be GONE, so a hidden target is the correct answer;
        - an image criterion keeps its B-092 exemption (an ``<img>`` often becomes
          visible only after the click the assert follows);
        - anything that is not an ASSERT - CLICK and FILL have their own rules and
          this one must not touch them.

        Only this method decides "is this element good enough to assert on". The
        owner's rule q-0364 will make the hidden-only case fail loudly; that change
        belongs here, not spread through the ranking.
        """
        if action != "ASSERT":
            return 0
        recorded_hidden = element.get("is_visible") is False
        # Asked and answered "yes": True. Asked and unanswered: None, and that
        # is not evidence of content either. Never asked (no key): not our
        # question - the class-list answer is the default, and it is 0 here.
        overlay_marker = element.get("in_overlay")
        answered_no = "in_overlay" in element and overlay_marker is False
        in_overlay = not answered_no and "in_overlay" in element
        if not (recorded_hidden or in_overlay):
            return 0
        # Import here: the absence vocabulary has one home, in the ASSERT
        # polarity helper, and importing it at module level would cycle.
        from src.placeholder_orchestrator import polarity_assertion_type

        if polarity_assertion_type(description) is not None:
            return 0
        if is_image_criterion(description) and is_image_element(element):
            return 0
        return 1

    @staticmethod
    def _discover_urls_from_elements(pages_data: dict[str, list[dict[str, Any]]]) -> set[str]:
        """Extract navigable URLs from anchor hrefs in already-scraped elements.

        Links like ``<a href="./cart.html">`` on inventory.html are captured
        by the scraper as element ``href`` fields but never surfaced as known
        URLs.  This method collects them so ``GOTO:cart`` can resolve even
        when the destination has never been visited.
        """
        from urllib.parse import urljoin, urlparse

        discovered: set[str] = set()
        for page_url, elements in pages_data.items():
            for element in elements:
                href = str(element.get("href", "")).strip()
                if not href:
                    continue
                # Skip fragment-only, javascript, mailto, tel links
                if href.startswith(("#", "javascript:", "mailto:", "tel:")):
                    continue
                # Resolve relative href against the page URL
                try:
                    absolute = urljoin(page_url, href)
                except ValueError:
                    continue
                # Only keep same-origin URLs (avoid external links)
                if urlparse(absolute).netloc != urlparse(page_url).netloc:
                    continue
                discovered.add(absolute)
        return discovered

    @staticmethod
    def _link_text(element: dict[str, Any]) -> str:
        """Return the words a human sees on a link."""
        return " ".join(
            str(element.get(key, "")) for key in ("text", "aria_label", "accessible_name", "name", "title")
        ).strip()

    def _links_on_page(
        self,
        current_url: str | None,
        pages_data: dict[str, list[dict[str, Any]]],
    ) -> list[tuple[str, str]]:
        """Return (absolute URL, link text) for the links on the current page.

        Only links the browser could click from ``current_url`` are returned:
        anchors with an href, same origin, fragment removed. A page's other
        elements are not page addresses.
        """
        if not current_url:
            return []
        elements = pages_data.get(current_url)
        if elements is None:
            for url, candidate_elements in pages_data.items():
                if same_page(current_url, url):
                    elements = candidate_elements
                    break
        if not elements:
            return []

        origin = urlparse(current_url).netloc
        by_url: dict[str, list[str]] = {}
        for element in elements:
            href = str(element.get("href") or element.get("raw_href") or "").strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            try:
                absolute = urljoin(current_url, href)
            except ValueError:
                continue
            parsed = urlparse(absolute)
            if not parsed.netloc or parsed.netloc != origin:
                continue
            clean = urlunparse(parsed._replace(fragment=""))
            by_url.setdefault(clean, []).append(self._link_text(element))
        return [(url, " ".join(texts).strip()) for url, texts in by_url.items()]

    def resolve_url_from_links(
        self,
        description: str,
        current_url: str | None,
        pages_data: dict[str, list[dict[str, Any]]],
        trail_url: str | None = None,
    ) -> str | None:
        """Pick a page address from the current page's links, then the trail.

        This is the only page picker used by the production GOTO and page-state
        ASSERT paths. The order is deliberate (owner's design, 2026-10-26):

        1. a link on the page the browser is on before the step;
        2. the trail's recorded landing for the step;
        3. None, which the caller turns into an honest skip.

        There is NO fallback to the full scraped page list. The old full-list
        scoring is what named the dashboard for a transfer step. Path words rank
        link candidates only: they break a tie when visible text matches, and
        they can name an icon link whose target path is the only signal. They
        never reach across pages.
        """
        from src.url_resolver import normalize_url

        desc_words = set(SemanticMatcher.get_words(description))
        root_words = desc_words & {"home", "start", "landing", "store"}
        desc_result_words = desc_words & _RESULT_WORDS

        text_best_url: str | None = None
        text_best_key: tuple[int, int, int, int, str] | None = None
        path_best_url: str | None = None
        path_best_key: tuple[int, int, int, str] | None = None
        for url, text in self._links_on_page(current_url, pages_data):
            parsed = urlparse(url)
            path = (parsed.path or "/").strip("/")
            # Known limit (t-0982): rsplit('.') treats a dotted directory with
            # no extension as a file. /api.v1.2/transfer loses "transfer".
            clean_path = path.rsplit(".", 1)[0]
            path_words = set(SemanticMatcher.get_words(clean_path.replace("/", " "), expand_aliases=False))
            text_words = set(SemanticMatcher.get_words(text, expand_aliases=False))

            # A result/status step is not the parent page's nav link.
            if desc_result_words and not (desc_result_words & text_words):
                continue

            text_matches = len(desc_words & text_words)
            if not text_matches and root_words and not clean_path:
                text_matches = 1
            path_matches = len(desc_words & path_words)

            if text_matches:
                # Visible text wins; path words only rank links that match.
                key = (-text_matches, -path_matches, len(path_words), len(clean_path), url)
                if text_best_key is None or key < text_best_key:
                    text_best_key = key
                    text_best_url = url
            elif path_matches:
                # An icon link with no accessible text still carries its target
                # path (the cart icon's /cart.html). Path words rank only these
                # link candidates; they never reach across pages.
                path_key = (-path_matches, len(path_words), len(clean_path), url)
                if path_best_key is None or path_key < path_best_key:
                    path_best_key = path_key
                    path_best_url = url

        if text_best_url is not None:
            return normalize_url(text_best_url)
        if path_best_url is not None:
            return normalize_url(path_best_url)
        if trail_url:
            return normalize_url(trail_url)
        return None

    def resolve_url(
        self,
        description: str,
        pages_data: dict[str, list[dict[str, Any]]],
        known_urls: list[str] | None = None,
    ) -> str | None:
        """Resolve against an explicit URL list or page map.

        This is the legacy resolver, kept for callers that pass only the
        human's URLs (``pages_data={}`` plus ``known_urls``). The production
        GOTO and page-state ASSERT paths use :meth:`resolve_url_from_links` so
        they cannot reach across the full scraped page list.

        First checks if description is a URL, then checks known_urls,
        then matches against already scraped pages.

        t-0877 (owner's rule, 2026-10-23): there is NO last-resort fallback.
        When nothing matches, this returns ``None`` — an honest unresolved. The
        old "return whichever page is first" branch (and the ``strict`` flag
        that switched it off) is gone: a page nobody named and the browser
        never reached is not a destination a real user would have, so choosing
        one is a guess dressed as a resolution.
        """
        from src.url_resolver import normalize_url

        # 1. Direct URL match - validate it exists in scraped data OR is one of
        #    the human-provided known URLs. A GOTO naming the entry URL (e.g.
        #    {{GOTO:https://automationexercise.com}}) is a navigation, not an
        #    instruction to click the page's own home link (d-0368).
        if description.startswith("http") or (description.startswith("/") and len(description) > 1):
            if pages_data:
                if description in pages_data:
                    return description
                target_norm = normalize_url(description)
                for url in pages_data:
                    if normalize_url(url) == target_norm:
                        return url
            if known_urls:
                target_norm = normalize_url(description)
                for url in known_urls:
                    if normalize_url(url) == target_norm:
                        return url
            # URL not in scraped data or the human's input - fall through to
            # keyword matching. It stays unresolved unless the page names it.
            logger.debug(
                "URL '%s' not found in scraped data or the human's URLs, falling back to keyword matching",
                description,
            )

        desc_norm = description.lower().strip()
        desc_tokens = set(desc_norm.split())

        # Host-only description: "the-internet.herokuapp.com" names the SITE,
        # not one page on it. Keyword scoring then matched whichever deep page
        # shared the host words in its elements, and a GOTO to the site landed
        # on /javascript_error (t-2173, d-0373). Prefer the root page of that
        # host - from the human's URLs first, then the scraped pages - and
        # never a deeper page just because its href repeats the host.
        host_only = _host_only_description(desc_norm)
        if host_only:
            candidates = list(known_urls or []) + list(pages_data)
            same_host = [url for url in candidates if _host_matches(urlparse(url).netloc.lower(), host_only)]
            if same_host:
                return normalize_url(
                    min(
                        same_host,
                        key=lambda url: (
                            len((urlparse(url).path or "/").strip("/")),
                            (urlparse(url).path or "/"),
                            url,
                        ),
                    )
                )

        # Root-path guard: ``(parsed.path or "/").replace("/", " ")`` for a
        # bare root URL normalizes to a single space, which would
        # substring-match ANY multi-word description ("cart page loaded"
        # would resolve to the home URL when the base URL comes first in
        # known_urls). Only home/start/landing-style descriptions match root.
        def _matches_root() -> bool:
            return bool(desc_tokens & {"home", "start", "landing", "store"})

        # 2. Match against known URLs by PATH WORD, before element text.
        # A page's own URL is stronger evidence than a word on another page:
        # the banking dashboard links to "Transfer" and "Bill Payments", and
        # the sign-in page says "transfer money, and pay bills". Scoring those
        # page bodies first named the dashboard/index for a transfer or
        # payments arrival. Prefer the most path words, then the shorter path,
        # so ``transfer`` beats ``transfer_success`` on a bare transfer step.
        desc_words = set(SemanticMatcher.get_words(description))
        if known_urls:
            path_best_url: str | None = None
            path_best_key: tuple[int, int, int, str] | None = None
            for url in known_urls:
                parsed = urlparse(url)
                path = (parsed.path or "/").strip("/")
                clean_path = path.rsplit(".", 1)[0]
                if not clean_path:
                    if _matches_root():
                        return url
                    continue
                path_words = set(SemanticMatcher.get_words(clean_path.replace("/", " "), expand_aliases=False))
                if not path_words:
                    continue
                matched = len(path_words & desc_words)
                if matched == 0:
                    continue
                key = (-matched, len(path_words), len(clean_path), url)
                if path_best_key is None or key < path_best_key:
                    path_best_key = key
                    path_best_url = url
            if path_best_url is not None:
                return path_best_url

        # 3. Discover URLs from anchor hrefs in already-scraped pages.
        #    Links like <a href="./cart.html"> on inventory.html are
        #    captured by the scraper but never surfaced as known URLs.
        #    Without this, GOTO:cart can never resolve unless the cart
        #    page was already visited by the journey.
        discovered_urls = self._discover_urls_from_elements(pages_data)
        if discovered_urls:
            for url in sorted(discovered_urls):
                parsed = urlparse(url)
                path_norm = (parsed.path or "/").lower().replace("/", " ")
                if not path_norm.strip():
                    if _matches_root():
                        return url
                    continue
                if desc_norm in path_norm or path_norm in desc_norm:
                    return url

        if not pages_data:
            return None

        if not desc_words:
            return None

        best_score = -1
        best_url: str | None = None

        for url, elements in pages_data.items():
            parsed = urlparse(url)
            path_words = SemanticMatcher.get_words((parsed.path or "/").replace("/", " "), expand_aliases=False)
            page_words = set(path_words)
            for element in elements[:25]:
                page_words.update(
                    SemanticMatcher.get_words(self._build_element_haystack(element), expand_aliases=False)
                )

            score = len(desc_words.intersection(page_words))
            if parsed.path in {"", "/"} and {"home", "start", "landing", "store"}.intersection(desc_words):
                score += 4
            if "product" in desc_words and {"product", "products", "shop", "inventory"}.intersection(path_words):
                score += 4
            if "cart" in desc_words and {"cart", "view", "basket"}.intersection(path_words):
                score += 4
            if {"checkout", "order", "payment"}.intersection(desc_words) and "checkout" in path_words:
                score += 4

            if score > best_score:
                best_score = score
                best_url = url

        if best_score > 0:
            return best_url

        return None


def _host_only_description(description: str) -> str:
    """The host a description names on its own ("example.com"), or "".

    A description with words beyond the host ("cart page on example.com") is
    not host-only: its other words are the intent, and the normal keyword
    matching must decide.
    """
    import re as _re

    text = description.strip().lower()
    if not text or " " in text or "/" in text:
        return ""
    match = _re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?", text)
    return match.group(0) if match else ""


def _host_matches(candidate: str, wanted: str) -> bool:
    """True when two hosts name the same site (www. and a port are ignored)."""

    def _bare(value: str) -> str:
        host = value.split(":", 1)[0].lower()
        return host[4:] if host.startswith("www.") else host

    return bool(candidate) and _bare(candidate) == _bare(wanted)
