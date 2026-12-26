"""Placeholder resolution orchestration extracted from TestOrchestrator.

Element matching (passes 0-3, B-020 semantic ASSERT) delegated to
``element_matcher.ElementMatcher``. POM helpers to ``pom_helpers``.
Skip insertion to ``skip_manager``. Role mapping to ``role_mapper``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

if TYPE_CHECKING:
    from src.rag_retriever import RAGRetriever

from src.browser_utils import normalize_consent_mode
from src.cart_seeding_scraper import CartSeedingScraper
from src.code_postprocessor import (
    count_assertion_from_description,
    document_assertion_from_description,
    hidden_action_reason,
    page_fact_from_description,
    replace_token_in_line,
    section_contains_from_description,
)
from src.element_matcher import ElementMatcher
from src.evidence_tracker import _same_page
from src.journey_models import CredentialProfile, ObservedStep, ObservedTrail
from src.locator_builder import build_robust_locator
from src.navigation_target import start_page_url
from src.page_identity import carries_story_query, story_query_url
from src.page_object_builder import PageObjectBuilder
from src.pipeline_models import (
    GeneratedPageObject,
    PageRequirement,
    ScrapedPage,
    TestJourney,
    TestResolutionCounts,
    TestVerificationVerdict,
)
from src.placeholder_resolver import PlaceholderResolver
from src.pom_helpers import (
    build_page_object_artifacts,
    build_pom_imports,
    build_pom_instantiation,
    build_pom_url_map,
    get_pom_instance_name,
    get_pom_method_call,
)
from src.rag_learn import effective_site_identity, site_hash
from src.role_mapper import (
    get_effective_role,
    is_display_role,
    normalise_element_text,
)
from src.scraper import PageScraper
from src.section_scoper import scope_elements
from src.selector_reuse import SelectorReuse, find_selector_reuses
from src.semantic_candidate_ranker import (
    DEFAULT_RESOLUTION_TIMEOUT,
    AsyncGeneratorLike,
    SemanticCandidateRanker,
)
from src.semantic_matcher import SemanticMatcher
from src.skip_manager import (
    build_test_resolution_counts,
    insert_consolidated_skips,
    remove_old_placeholder_skips,
    remove_raw_placeholder_lines,
)
from src.stateful_scraper import StatefulPageScraper
from src.url_inference import infer_next_page_url
from src.url_resolver import UrlResolver, normalize_url
from src.url_utils import is_stateful_cart_checkout_path
from src.verification_strength import ResolvedAssertion, compute_test_verification_verdicts

logger = logging.getLogger(__name__)

#: t-0847: a page-state assertion shaped "<noun> loaded" - "accounts
#: dashboard loaded" means the page arrived, not that an element is visible.
#: The element-keyword guard in ``_is_page_state_assertion`` runs first, so a
#: real element assertion is never swallowed by this shape.
_NOUN_LOADED_RE = re.compile(r"[a-z0-9][a-z0-9' _\-/]*\s+loaded")


#: Negative-state ASSERT descriptions assert the ABSENCE of an element — the
#: state after a popup closes / an item is removed / something disappears.
#: These resolve to ``toBeHidden`` (Playwright's ``to_be_hidden()`` passes for
#: hidden OR detached nodes). Generic vocabulary, no site-specific lists.
POLARITY_TERMS: tuple[str, ...] = (
    "closed",
    "gone",
    "disappeared",
    "disappears",
    "removed",
    "hidden",
    "dismissed",
    "vanished",
    "no longer",
    "not visible",
    "not shown",
)


#: t-1251: words that ask to SEE something. When one of these appears un-negated
#: the criterion is a presence check, whatever else it says.
POSITIVE_TERMS: tuple[str, ...] = (
    "shown",
    "visible",
    "appears",
    "reappears",
    "present",
    "displayed",
    # t-1253: the two presence verbs the first slice left out. Whole-word, so
    # "reopens" is not "opens", and the denied-positive rule keeps "is not
    # revealed" on the absence side.
    "opens",
    "revealed",
)

#: t-1251: a positive word is not positive when it is denied right before it.
_NEGATIONS_BEFORE_POSITIVE = ("not ", "never ", "no longer ", "isn't ", "aren't ", "is not ", "no ")


def _whole_word_pattern(term: str) -> re.Pattern[str]:
    """Match ``term`` as a whole word, so "closed" never fires inside "disclosed"."""
    return re.compile(rf"(?<![\w-]){re.escape(term)}(?![\w-])")


_POLARITY_PATTERNS = tuple(_whole_word_pattern(t) for t in POLARITY_TERMS)
_POSITIVE_PATTERNS = tuple((t, _whole_word_pattern(t)) for t in POSITIVE_TERMS)


def polarity_assertion_type(description: str) -> str | None:
    """Return ``"toBeHidden"`` for negative-state ASSERT descriptions, else None.

    "popup closed" / "item removed" assert the ABSENCE of the element, so the
    emitted assertion must be ``assert_hidden(...)`` — not ``assert_visible``.

    t-1251: two rules keep this predicate from swallowing presence checks.
    1. Every term match is WHOLE WORD, so "the enclosed receipt" and "details
       disclosed" are not absence checks (the old substring match read "closed"
       inside both), and "the removed item reappears" is not read as "appears".
    2. A POSITIVE term wins when both appear - "the hidden discount is now
       shown", "the dismissed items list is visible" ask to SEE something. A
       positive word that is itself denied ("is not visible", "no longer shown")
       does not win.
    """
    lowered = description.replace("_", " ").lower()
    for _term, pattern in _POSITIVE_PATTERNS:
        for match in pattern.finditer(lowered):
            before = lowered[max(0, match.start() - 14) : match.start()]
            if not any(before.endswith(negation) for negation in _NEGATIONS_BEFORE_POSITIVE):
                return None
    if any(pattern.search(lowered) for pattern in _POLARITY_PATTERNS):
        return "toBeHidden"
    return None


def attribute_assertion_type(description: str) -> str | None:
    """Return structured assertion type for attribute-condition ASSERT descriptions.

    "href does not contain TBD" / "every image has a non-empty alt" / "meta
    description" must read the element's attribute rather than assert
    container visibility (B-069 part b).
    """
    lowered = description.replace("_", " ").lower()
    # B-087: a criterion that names a mailto/email link verifies the href.
    if "mailto" in lowered or ("email" in lowered and "link" in lowered):
        return "toHaveAttribute:href"
    # Attribute names mapped from keywords in description
    if "href" in lowered:
        return "toHaveAttribute:href"
    if "alt" in lowered:
        return "toHaveAttribute:alt"
    if "meta" in lowered or ("description" in lowered and "tag" in lowered):
        return "toHaveAttribute:content"
    if "video" in lowered and "url" in lowered:
        return "toHaveAttribute:href"
    # B-072: "link resolves / does not return 404" criteria verify the href
    # attribute — not visibility, and not a click (target="_blank" links open
    # a new tab, which a post-click URL check on the original page cannot see).
    if "resolv" in lowered:
        return "toHaveAttribute:href"
    if "404" in lowered and ("link" in lowered or "href" in lowered):
        return "toHaveAttribute:href"
    if "title" in lowered and ("og" in lowered or "open graph" in lowered or "meta" in lowered):
        return "toHaveAttribute:content"
    return None


def _is_page_level_assert(action: str, description: str) -> bool:
    """True when the emitter checks this ASSERT without element resolution.

    B-069/B-086/B-088 page-level families (count scans, document/<head> reads,
    section containment) emit their own tracker call at the single emit
    chokepoint. An unresolved resolver result must therefore NOT trigger the
    journey-level consolidated skip — the check still runs. ASSERT-only: a
    CLICK/FILL with a similar description has no page-level emitter.
    """
    if action != "ASSERT":
        return False
    return (
        count_assertion_from_description(description) is not None
        or document_assertion_from_description(description) is not None
        or section_contains_from_description(description) is not None
        or page_fact_from_description(description) is not None
    )


def _preceding_action_text(journey: Any, line_number: int) -> str:
    """The action placeholder that came before *line_number* in the same test (j-0440).

    "CLICK Add to cart" gives the correspondence gate the state the action should have
    changed (a cart count, the cart page, a toast) without asking a model.
    """
    if journey is None:
        return ""
    best_line = -1
    best_text = ""
    for step in getattr(journey, "steps", []) or []:
        for placeholder in getattr(step, "placeholders", []) or []:
            action = str(getattr(placeholder, "action", "") or "").upper()
            if action in ("", "ASSERT"):
                continue
            line = int(getattr(step, "line_number", 0) or 0)
            if line >= int(line_number):
                continue
            if line > best_line:
                best_line = line
                best_text = f"{action} {getattr(placeholder, 'description', '') or ''}".strip()
    return best_text


class PlaceholderOrchestrator:
    """Coordinate placeholder resolution, scraping, and page artifact generation.

    When ``pom_mode`` is enabled, the orchestrator generates tests that import and use
    evidence-aware Page Object Model classes instead of flat ``evidence_tracker`` calls.
    Assertions remain as direct ``evidence_tracker`` calls regardless of POM mode.
    """

    __test__ = False  # type: ignore[assignment]

    def __init__(
        self,
        starting_url: str | None = None,
        credential_profile: CredentialProfile | None = None,
        pom_mode: bool = False,
        generator: AsyncGeneratorLike | None = None,
        rag_retriever: RAGRetriever | None = None,
        flow_store: Any | None = None,
        *,
        resolution_timeout: float = DEFAULT_RESOLUTION_TIMEOUT,
        enable_thinking: bool | None = False,
        consent_mode: str = "auto-dismiss",
    ) -> None:
        """Initialise the placeholder resolution orchestrator.

        Args:
            starting_url: Base URL for session-aware scraping.
            credential_profile: Credentials for stateful scraping.
            pom_mode: When True, generate tests using evidence-aware POM classes
                instead of flat ``evidence_tracker`` calls. Assertions remain direct.
            generator: B-020 LLM generator for semantic candidate ranking.
            rag_retriever: Optional RAG retriever for golden-pattern scoring.
                When ``None``, RAG is disabled (zero overhead).
            flow_store: AI-042 cross-site flow memory store. When ``None``, flow
                resolution is disabled (zero overhead).
            resolution_timeout: Hard limit (seconds) for each resolution LLM call.
            enable_thinking: Thinking-mode switch for the resolution ranker
                (default ``False`` — proven stable for structured pick-from-
                candidates). ``None`` sends nothing (model default). A
                thinking-ON leg passes ``True`` explicitly.
        """
        self._starting_url = starting_url
        self._credential_profile = credential_profile
        self._pom_mode = pom_mode
        self._flow_store = flow_store
        self._consent_mode = normalize_consent_mode(consent_mode)
        self.resolver = PlaceholderResolver()
        self.scraper = PageScraper(consent_mode=self._consent_mode)
        self.url_resolver = UrlResolver()
        self._element_matcher = ElementMatcher(
            self.resolver, generator, resolution_timeout=resolution_timeout, enable_thinking=enable_thinking
        )
        self._generated_page_objects: list[GeneratedPageObject] = []
        self.page_object_builder = PageObjectBuilder()
        self.semantic_ranker = SemanticCandidateRanker(
            generator, timeout=resolution_timeout, enable_thinking=enable_thinking
        )
        self._rag_retriever = rag_retriever
        # t-0847: the URLs the human gave us (the story's own target URLs).
        # A GOTO may only name one of them - or a page the pipeline really
        # scraped. Anything else is a guessed destination.
        self._provided_target_urls: list[str] = []
        # B-097: per-test resolved/unresolved counts for the most recent run.
        self._test_resolution_counts: list[TestResolutionCounts] = []
        # B-100: per-test verification strength for the most recent run.
        self._test_verification_verdicts: list[TestVerificationVerdict] = []
        # t-1656: selectors that ended up answering more than one criterion. A
        # report only - it never changes a resolution, a skip or the outcome.
        self._selector_reuses: list[SelectorReuse] = []

    def set_consent_mode(self, consent_mode: str) -> None:
        """Apply the selected consent mode to this run's scrapers."""
        self._consent_mode = normalize_consent_mode(consent_mode)
        if hasattr(self.scraper, "consent_mode"):
            self.scraper.consent_mode = self._consent_mode

    def _provided_urls(self) -> list[str]:
        """Return the URLs the human gave us - the story's own target URLs.

        t-0847: a GOTO may only name one of these (or a page the pipeline
        really scraped). A destination that comes from nowhere else is a
        guess, and a guess is an unresolved step.
        """
        urls = list(self._provided_target_urls)
        if self._starting_url and self._starting_url not in urls:
            urls.append(self._starting_url)
        return urls

    @property
    def test_resolution_counts(self) -> list[TestResolutionCounts]:
        """Return per-test resolved/unresolved placeholder counts (B-097)."""
        return list(self._test_resolution_counts)

    @property
    def test_verification_verdicts(self) -> list[TestVerificationVerdict]:
        """Return what each generated test provably checked (B-100)."""
        return list(self._test_verification_verdicts)

    @property
    def selector_reuses(self) -> list[SelectorReuse]:
        """Return the selectors that answered more than one criterion (t-1656)."""
        return list(self._selector_reuses)

    @property
    def pom_mode(self) -> bool:
        """Return whether POM-mode output is enabled."""
        return self._pom_mode

    # ═════════════════════════════════════════════════════════════
    # Scraping helpers
    # ═════════════════════════════════════════════════════════════

    @staticmethod
    def _drop_redirect_duplicates(
        scraped_data: dict[str, list[dict[str, Any]]],
        redirects: dict[str, str],
    ) -> dict[str, list[dict[str, Any]]]:
        """Remove pages whose scrape redirected to, and duplicated, another page.

        Some sites answer unknown routes with HTTP 200 and a redirect to the
        home page (automationexercise /inventory.html, /basket). The bogus key
        then holds home content and can win ASSERT/keyword resolution over the
        real page. SPA pages that the stateful upgrade re-scraped with their own
        content are unaffected: their selectors differ from the redirect target.
        """
        for url, target in redirects.items():
            if url not in scraped_data or target not in scraped_data:
                continue
            own_selectors = {str(e.get("selector", "")) for e in scraped_data[url] if e.get("selector")}
            target_selectors = {str(e.get("selector", "")) for e in scraped_data[target] if e.get("selector")}
            if own_selectors and own_selectors <= target_selectors:
                logger.info("Dropping redirect duplicate '%s' → '%s'", url, target)
                del scraped_data[url]
        return scraped_data

    # HTTP error-page markers from stdlib servers (http.server.SimpleHTTPRequestHandler
    # and friends). Real pages never contain these strings; a page whose scraped text
    # is dominated by them is a 404 error page, not a live page. Site-agnostic —
    # covers any mock/live site served by a stdlib or similarly-worded server.
    _ERROR_PAGE_SIGNALS: tuple[str, ...] = (
        "error code: 404",
        "nothing matches the given uri",
        "file not found",
        "error response",
        "404 not found",
    )

    @staticmethod
    def _is_error_page(elements: list[dict[str, Any]]) -> bool:
        """True when scraped elements are an HTTP error page (404/500 body).

        The stateless/stateful scrapers fetch unknown routes before the
        resolver sees them (concept-driven candidate URLs). A stdlib 404 page
        scrapes to ~5 elements — above the dead-page element threshold — so its
        "Error code: 404" text can win keyword/ASSERT matching over the real
        page's content. Detect the error body by its distinctive markers.
        """
        if not elements:
            return False
        texts = " ".join(str(el.get("text", "")) for el in elements).lower()
        if not texts.strip():
            return False
        # Require at least two distinct markers to avoid false positives on a
        # real page that mentions "file not found" once in body copy.
        hits = sum(1 for signal in PlaceholderOrchestrator._ERROR_PAGE_SIGNALS if signal in texts)
        return hits >= 2

    @staticmethod
    def _drop_dead_pages(
        scraped_data: dict[str, list[dict[str, Any]]],
    ) -> dict[str, list[dict[str, Any]]]:
        """Remove pages that scraped to a near-empty shell.

        SPA-hosted sites (saucedemo on GitHub Pages) answer every non-existent
        path with a 2-element 404/app shell; auth-gated redirects render a
        login stub. Such dead pages pollute keyword/navigation resolution —
        e.g. ``/basket`` (2 elements) can out-rank ``/cart.html`` (34 elements)
        in first-match substring logic. Real pages scrape far richer content,
        so a minimal-element threshold is a safe, site-agnostic signal.

        Also drops HTTP error pages (stdlib 404 bodies) whose element count is
        above the threshold but whose content is entirely error text — these
        are concept-candidate URLs that 404ed (B-045 banking-mock surface).
        """
        MIN_LIVE_ELEMENTS = 3
        dead = [url for url, elements in scraped_data.items() if len(elements) < MIN_LIVE_ELEMENTS]
        for url in dead:
            logger.info(
                "Dropping dead page '%s' (%d elements)",
                url,
                len(scraped_data[url]),
            )
            del scraped_data[url]
        # Error-page content drop: catches 404 bodies that pass the element
        # threshold (stdlib error pages scrape to ~5 elements).
        error_pages = [
            url for url, elements in scraped_data.items() if PlaceholderOrchestrator._is_error_page(elements)
        ]
        for url in error_pages:
            logger.info(
                "Dropping error page '%s' (%d elements, HTTP error markers)",
                url,
                len(scraped_data[url]),
            )
            del scraped_data[url]
        return scraped_data

    async def _ensure_scraped(
        self,
        url: str | None,
        scraped_data: dict[str, list[dict[str, str]]],
        scraped_errors: dict[str, str] | None = None,
    ) -> None:
        """Scrape the URL once and cache into scraped_data."""
        if not url or url in scraped_data:
            return

        parsed = urlparse(url)
        is_stateful_target = is_stateful_cart_checkout_path(parsed.path)
        if is_stateful_target and self._starting_url:
            stateful_scraper = StatefulPageScraper(
                self._starting_url,
                credential_profile=self._credential_profile,
                consent_mode=self._consent_mode,
            )
            elements = await stateful_scraper.scrape_url(url)
            scraped_data[url] = elements
            if elements:
                return

        elements, error, _final_url = await self.scraper.scrape_url(url)
        # Skip near-empty SPA 404/login-wall shells — they add noise to
        # keyword and navigation resolution, never resolution value.
        if len(elements) < 3:
            if scraped_errors is not None:
                scraped_errors[url] = error or f"Only {len(elements)} element(s) — dead page shell"
            return
        scraped_data[url] = elements
        if error and scraped_errors is not None:
            scraped_errors[url] = error

    async def _upgrade_stateful_pages(
        self,
        scraped_data: dict[str, list[dict[str, str]]],
    ) -> dict[str, list[dict[str, str]]]:
        """Replace stateless scrapes with session-backed scrapes where needed."""
        if not self._starting_url:
            return scraped_data

        upgraded = dict(scraped_data)

        # Phase 1: Cart/checkout pages
        cart_checkout_targets: list[str] = []
        for url in scraped_data:
            parsed = urlparse(url)
            path = parsed.path.rstrip("/")
            if is_stateful_cart_checkout_path(path):
                cart_checkout_targets.append(url)

        if cart_checkout_targets:
            logger.info(
                "Journey-aware scrape: %d cart/checkout page(s) targeted ",
                len(cart_checkout_targets),
            )

            absolute_targets: list[str] = []
            for url in cart_checkout_targets:
                if url.startswith(("http://", "https://")):
                    absolute_targets.append(url)
                else:
                    absolute_targets.append(urljoin(self._starting_url, url))

            # Try to find a product page URL that has actual product elements
            # (not just category links). Fall back to /products if none found.
            products_url: str | None = None
            for url, _elements in scraped_data.items():
                parsed = urlparse(url)
                path = parsed.path.rstrip("/")
                if any(term in path for term in ("/category_products", "/category/", "/products/", "/inventory")):
                    products_url = url
                    break
            if not products_url:
                # t-0877: no guessed /products. Without a products page the
                # browser really reached, there is nothing to seed a cart from,
                # so the cart-seeding capture is skipped rather than aimed at an
                # address nobody gave us.
                logger.info("Cart seeding skipped: no products page among the scraped pages (no guessed /products)")
                return self._drop_dead_pages(upgraded)

            cart_scraper = CartSeedingScraper(
                self._starting_url,
                products_url=products_url,
                credential_profile=self._credential_profile,
                consent_mode=self._consent_mode,
            )
            cart_map = await cart_scraper.scrape_cart_pages(absolute_targets)

            for captured_url, candidate in cart_map.items():
                if not candidate:
                    continue

                matched_url: str | None = None
                for existing_url in scraped_data:
                    existing_parsed = urlparse(existing_url)
                    candidate_parsed = urlparse(captured_url)
                    if existing_parsed.netloc == candidate_parsed.netloc and existing_parsed.path.rstrip(
                        "/"
                    ) == candidate_parsed.path.rstrip("/"):
                        matched_url = existing_url
                        break

                if matched_url is None and candidate:
                    upgraded[captured_url] = candidate
                    logger.info(
                        "Cart-seeded scrape added new URL '%s': %d elements",
                        captured_url,
                        len(candidate),
                    )
                elif matched_url and candidate:
                    existing = scraped_data.get(matched_url, [])
                    candidate_parsed = urlparse(captured_url)
                    candidate_path = candidate_parsed.path.rstrip("/")
                    if is_stateful_cart_checkout_path(candidate_path):
                        # For cart/checkout pages, ALWAYS prefer cart-seeded data.
                        # An empty cart page may have more elements (promotional content)
                        # than a cart with items, but the seeded data has the correct state
                        # (checkout button, cart table, quantity columns).
                        # Merge: cart-seeded elements take priority; keep unique elements
                        # from the static scrape that don't exist in the seeded data.
                        existing_selectors = {e.get("selector", "") for e in existing}
                        candidate_selectors = {e.get("selector", "") for e in candidate}
                        merged = list(candidate)  # cart-seeded data first
                        for elem in existing:
                            sel = elem.get("selector", "")
                            if sel and sel not in candidate_selectors:
                                merged.append(elem)
                        upgraded[matched_url] = merged
                        logger.info(
                            "Cart-seeded scrape upgraded '%s': %d existing + %d seeded → %d merged",
                            matched_url,
                            len(existing),
                            len(candidate),
                            len(merged),
                        )
                    elif len(candidate) < len(existing):
                        existing_selectors = {e.get("selector", "") for e in existing}
                        merged = list(existing)
                        for elem in candidate:
                            sel = elem.get("selector", "")
                            if sel and sel not in existing_selectors:
                                merged.append(elem)
                                existing_selectors.add(sel)
                        if len(merged) > len(existing):
                            upgraded[matched_url] = merged
                            logger.info(
                                "Cart-seeded scrape merged '%s': %d → %d elements (%d new)",
                                matched_url,
                                len(existing),
                                len(merged),
                                len(merged) - len(existing),
                            )

        # Phase 2: Known session-dependent URL patterns (non-cart)
        stateful_targets: list[str] = []
        for url in scraped_data:
            parsed = urlparse(url)
            path = parsed.path.rstrip("/")
            if is_stateful_cart_checkout_path(path):
                continue
            stateful_targets.append(url)

        # Phase 3: Pages that scraped to 0 elements
        for url, elements in scraped_data.items():
            if len(elements) == 0 and url not in stateful_targets:
                logger.info(
                    "Page '%s' scraped to 0 elements — scheduling stateful re-scrape",
                    url,
                )
                stateful_targets.append(url)

        if stateful_targets:
            logger.info(
                "Stateful re-scrape: %d page(s) targeted",
                len(stateful_targets),
            )

            stateful_scraper = StatefulPageScraper(
                self._starting_url,
                credential_profile=self._credential_profile,
                consent_mode=self._consent_mode,
            )
            stateful_map = await stateful_scraper.scrape_urls(stateful_targets)
            for url in stateful_targets:
                existing = scraped_data.get(url, [])
                candidate = stateful_map.get(url, [])
                if len(candidate) > len(existing):
                    upgraded[url] = candidate
                    logger.info(
                        "Stateful scrape improved '%s': %d → %d elements",
                        url,
                        len(existing),
                        len(candidate),
                    )

        return self._drop_dead_pages(upgraded)

    @staticmethod
    def _build_scraped_page_records(
        pages_to_scrape: list[str],
        scraped_data: dict[str, list[dict[str, str]]],
        scraped_errors: dict[str, str] | None = None,
        redirects: dict[str, str] | None = None,
    ) -> list[ScrapedPage]:
        """Return typed scraped-page records in journey order."""
        scraped_page_records: list[ScrapedPage] = []
        errors = scraped_errors or {}
        redir_map = redirects or {}

        for url in pages_to_scrape:
            elements = scraped_data.get(url, [])
            scraped_page_records.append(
                ScrapedPage(
                    url=redir_map.get(url, url),
                    element_count=len(elements),
                    elements=elements,
                    error=errors.get(url),
                )
            )

        return scraped_page_records

    # ═════════════════════════════════════════════════════════════
    # POM artifact generation (delegates to pom_helpers)
    # ═════════════════════════════════════════════════════════════

    def _build_page_object_artifacts(self, scraped_pages: list[ScrapedPage]) -> list[GeneratedPageObject]:
        generated = build_page_object_artifacts(scraped_pages, pom_mode=self._pom_mode)
        self._generated_page_objects = generated
        return generated

    # ═════════════════════════════════════════════════════════════
    # Main resolution pipeline
    # ═════════════════════════════════════════════════════════════

    async def _replace_placeholders_sequentially(
        self,
        *,
        skeleton_code: str,
        journeys: list[TestJourney],
        page_requirements: list[PageRequirement],
        seed_urls: list[str],
        scraped_data: dict[str, list[dict[str, str]]],
        scraped_errors: dict[str, str] | None = None,
        observed_trails: dict[str, ObservedTrail] | None = None,
        user_story: str = "",
        conditions: list[Any] | None = None,
    ) -> str:
        """Resolve placeholders step by step while tracking the active page for each test.

        ``user_story`` is the human's own text. It is read only by the
        story-named-query rule: a story that names a query pair pins it, so the
        arrival assertion carries the query instead of accepting any page with
        the same scheme + host + path. See ``src/page_identity.py``.

        ``conditions`` (t-1908): the criteria the skeleton was generated from, in
        test order (the Nth condition belongs to the Nth test, as the evidence
        markers already map them). Each criterion's text and expected result travel
        with its ASSERT placeholders into the resolver, so the selector choice sees
        the object and the claim and not only the compressed placeholder phrase.
        """
        # B-097 charge 2: clear at entry so a run that raises mid-way can never
        # leave the PREVIOUS run's counts on the instance.
        self._test_resolution_counts = []
        self._test_verification_verdicts = []
        self._selector_reuses = []
        # t-1908: element facts per resolved ASSERT occurrence, so the verification
        # verdict can compare what was chosen against the criterion it must prove.
        resolved_elements: dict[tuple[int, str], dict[str, Any]] = {}
        # t-1915 (d-0305): checks whose landing page the walk never observed are
        # not emitted at all; the reason is carried into the verification verdict.
        omitted_checks: dict[str, list[str]] = {}
        omitted_keys: set[tuple[int, str]] = set()
        criteria_by_test: dict[str, Any] = {}
        if conditions:
            for idx, journey in enumerate(journeys):
                if idx < len(conditions):
                    criteria_by_test[journey.test_name] = conditions[idx]
        duplicate_selectors = self._get_duplicate_selectors(scraped_data)
        lines = skeleton_code.splitlines()
        line_resolutions: dict[int, list[tuple[str, str, str, str, str, str | None, str | None]]] = {}
        all_placeholder_uses = self._all_placeholder_uses(skeleton_code)
        fallback_url = self._select_fallback_page_url(page_requirements, seed_urls, scraped_data)
        errors = scraped_errors or {}

        observed_trails = observed_trails or {}
        # t-0847: remember the URLs the human gave us - they are the only
        # "typed" destinations a GOTO may use.
        self._provided_target_urls = list(seed_urls or [])
        journey_unresolved: dict[str, list[str]] = {}
        # B-097 charge 1: the placeholder occurrences the consolidated skip will
        # cover. Kept per occurrence (a set of (line, token) keys) so a deferred
        # assert that fails two passes is not counted twice.
        journey_unresolved_keys: dict[str, set[tuple[int, str]]] = {}
        # AI-052: tokens skipped under strict scope must never reach the
        # all-pages batch fallback below — that would resurrect exactly the
        # cross-page locator this fix removes.
        strict_skipped_tokens: set[str] = set()
        # j-0259: the clicks the WALKED TRAIL proved moved the browser, keyed by
        # (line, token) — one token text may appear on several lines. Only a
        # trail entry that says the page changed is recorded; a missing entry
        # stays missing, because "no fact" is not "it stayed put".
        click_must_move: set[tuple[int, str]] = set()

        # 1. Resolve placeholders inside test functions
        for journey in journeys:
            # AI-052 (S2): log the factual trail under PIPELINE_DEBUG (stderr —
            # Python logging is not configured by the Streamlit app).
            # AI-052 (S3): CONSUME it — each step's page is derived from the
            # observation instead of infer_next_page_url's guess.
            trail = observed_trails.get(journey.test_name)
            trail_steps: list[ObservedStep] = trail.steps if trail else []
            if trail_steps:
                trail_urls = " -> ".join(dict.fromkeys(s.to_url for s in trail_steps if s.to_url))
                if os.getenv("PIPELINE_DEBUG", "").strip() == "1":
                    print(f"[resolve] {journey.test_name} observed trail: [{trail_urls}]", flush=True, file=sys.stderr)
            trail_by_occurrence = self._map_trail_to_placeholders(journey, trail_steps)
            # t-1246: the user-provided journey executor records no post-click look.
            # A walk that cannot look has NO evidence for an assert after a
            # same-address click - that is a skip, not the false green.
            trail_records_landings = bool(getattr(trail, "records_landings", True)) if trail else True
            # Canonicaliser: trail URLs come straight from page.url (trailing
            # slashes etc.) while scraped_data keys are normalised — resolve
            # every membership check through this map.
            norm_scraped = {normalize_url(k): k for k in scraped_data}

            def canon(url: str | None, _map: dict[str, str] = norm_scraped) -> str | None:
                """Return the actual scraped_data key for url, else None."""
                if not url:
                    return None
                return _map.get(normalize_url(url))

            def _assert_landing(
                prev: Any,
                diverged_now: bool,
                _trail_steps: list[ObservedStep] = trail_steps,
                _by_occurrence: dict[tuple[int, str], ObservedStep] = trail_by_occurrence,
                _records_landings: bool = trail_records_landings,
            ) -> dict[str, Any]:
                """t-1222/t-1225/t-1229: the page state the CLICK before this ASSERT produced.

                An element ASSERT written after a click answers "is the target
                there on the page the click PRODUCED". Two shapes, one rule:

                - the click changed the address: the trail names the landing page
                  (``ObservedStep.to_url``) and the scraper captured its DOM;
                - the click did NOT change the address: the walk took one more look
                  at the page (t-1229, ``ObservedStep.landing_checked``) and that
                  DOM is the landing - a modal, a drawer, a panel.

                Only a CLICK raises the landing rules (t-1225). A FILL does not
                navigate, so it makes no claim about a landing page - and an ASSERT
                with no click before it is not a landing claim at all. Both keep
                the pre-t-1222 behaviour exactly. A journey with no trail keeps it
                too (d-0109): with no evidence there is nothing to refuse against,
                and refusing would turn every such assert into a skip.

                t-1240: the facts the classifier needs travel with the decision -
                whether the click was seen to stay put, and whether it recorded an
                error. A click that stayed put with no post-click look means the
                pool is still the DOM from BEFORE the click: that is not "no
                evidence", it is the wrong page to check, and the caller must fail.

                Returns a dict with ``previous_interaction``, ``previous_landing``,
                ``previous_landing_url``, ``previous_landing_dom``,
                ``previous_stayed_put`` and ``previous_click_error``.
                """
                off: dict[str, Any] = {
                    "previous_interaction": False,
                    "previous_landing_available": _records_landings,
                    "previous_landing": None,
                    "previous_landing_url": None,
                    "previous_landing_dom": None,
                    "previous_stayed_put": False,
                    "previous_click_error": None,
                }
                if not _trail_steps or prev is None or prev.action != "CLICK":
                    return off
                prev_obs = _by_occurrence.get((prev.line_number, prev.token))
                if prev_obs is None or diverged_now:
                    return {**off, "previous_interaction": True}
                raw = str(prev_obs.to_url or "").strip() or None
                info = {
                    "previous_interaction": True,
                    "previous_landing_available": _records_landings,
                    "previous_landing": canon(raw),
                    "previous_landing_url": raw,
                    "previous_landing_dom": list(prev_obs.landing_dom or []) if prev_obs.landing_checked else None,
                    "previous_stayed_put": not prev_obs.navigated,
                    "previous_click_error": (str(prev_obs.error).strip() or None) if prev_obs.error else None,
                }
                return info

            current_url = self._select_initial_page_url(
                journey,
                page_requirements,
                seed_urls,
                scraped_data,
                lines,
            )
            initial_key = canon(current_url)
            if initial_key:
                current_url = initial_key
            # Anchor for evidenced/unknown steps (AI-052): the last page we have
            # scraped DOM for. Resolution scope never leaves verified pages.
            last_verified_url = initial_key
            # AI-052: set when WE emit a CLICK whose real href targets an
            # unscraped page — the runtime browser will land there, so the next
            # step cannot honestly resolve against the stale verified page.
            pending_evidence: str | None = None
            # AI-052: latches True once OUR emitted path departs from the
            # observed one (href navigation / proven-static override). From
            # then on the trail describes a different journey than the
            # generated test — only our own verified anchor is trustworthy.
            diverged = False
            journey_unresolved[journey.test_name] = []
            criterion = criteria_by_test.get(journey.test_name)
            criterion_text = str(getattr(criterion, "text", "") or "")
            criterion_expected = str(getattr(criterion, "expected", "") or "")

            last_selector: str | None = None
            last_description: str | None = None
            last_placeholder: Any | None = None
            resolved_steps: list[str] = []
            deferred_asserts: list[dict[str, Any]] = []
            # t-0890: the last interaction we emitted in THIS test, kept so a
            # page-state assertion can prove the browser actually left the page
            # that interaction ran on. None before any click/fill.
            last_interaction: dict[str, Any] | None = None

            for step in journey.steps:
                if current_url is None:
                    current_url = self._select_fallback_page_url(page_requirements, seed_urls, scraped_data)

                for placeholder in step.placeholders:
                    # t-1222: the placeholder immediately before this one. An
                    # element ASSERT after a click is a claim about the page that
                    # click LANDED on, so the batch resolver is handed that page -
                    # never left to re-use the DOM captured before the click.
                    previous_placeholder = last_placeholder
                    last_placeholder = placeholder
                    fill_value = ""
                    action = placeholder.action
                    description = placeholder.description
                    if action == "FILL" and ":" in description:
                        parts = description.split(":", 1)
                        description = parts[0]
                        fill_value = parts[1]

                    # ── AI-052 S3: observation over inference ──────────────
                    # Where is this step's page? Ask the trail (a browser
                    # fact), not a guesser.
                    #
                    # t-1208: the map is keyed by the placeholder OCCURRENCE
                    # (line, token), not by the token. A repeated description
                    # shares one token text, so a token-keyed lookup handed BOTH
                    # "Continue" clicks whichever observation was recorded last
                    # - and a click the trail saw stay put was armed with the
                    # other click's move, stopping a good journey.
                    obs = trail_by_occurrence.get((placeholder.line_number, placeholder.token))
                    if trail_steps:
                        if pending_evidence:
                            # We emitted a navigation click to an unscraped page
                            # (real href). The scraper followed a different
                            # element, so the trail cannot vouch for this step:
                            # the runtime browser will be on the href target,
                            # which has no scraped DOM → honest skip below.
                            current_url = pending_evidence
                            pending_evidence = None
                        elif diverged:
                            # The trail no longer describes this test's path —
                            # trust only our own verified anchor.
                            if last_verified_url:
                                current_url = last_verified_url
                        else:
                            scoped = self._trail_step_scope_url(obs, canon, last_verified_url)
                            if scoped:
                                current_url = scoped
                                last_verified_url = scoped

                    if action == "GOTO" and obs is not None and obs.to_url:
                        # The scraper already made this exact navigation — use
                        # where it actually landed instead of re-resolving the
                        # URL from keywords/href guessing.
                        observed_target = normalize_url(obs.to_url)
                        # t-0847: the journey reached the page by CLICKING a
                        # link - the human practice (the URL is not in the
                        # human's input, so there is nothing to type). Replay
                        # that proven click: the cursor follows the browser,
                        # and the emitted step is what the customer does.
                        proven_click = obs.action == "click" and obs.error is None and bool(obs.selector_used)
                        emit_action = "CLICK" if proven_click else action
                        emit_value = repr(obs.selector_used) if proven_click else repr(observed_target)
                        line_resolutions.setdefault(placeholder.line_number, []).append(
                            (
                                placeholder.token,
                                emit_action,
                                emit_value,
                                description,
                                fill_value,
                                current_url,
                                None,
                            )
                        )
                        if proven_click:
                            # t-0890: a proven click is an interaction - the
                            # arrival after it must be observed, not assumed.
                            last_interaction = {
                                "description": description,
                                "page": current_url,
                                "error": obs.error,
                            }
                            # j-0259: the trail says this click moved the browser,
                            # so the emitted click carries the stop for a dead
                            # one. The stop asks only whether the browser moved,
                            # so a click that names no target still gets it.
                            if obs.navigated and not diverged:
                                click_must_move.add((placeholder.line_number, placeholder.token))
                        target_key = canon(obs.to_url)
                        if target_key:
                            current_url = target_key
                            last_verified_url = target_key
                            pending_evidence = None
                        else:
                            pending_evidence = obs.to_url
                        continue

                    # AI-052: replay the scraper's PROVEN selector — see the
                    # divergence-aware block after _resolve_placeholder_for_page.

                    if action == "ASSERT":
                        # B-021: Page-state assertions become URL assertions —
                        # resolve immediately (no element matching or LLM needed).
                        if self._is_page_state_assertion(description):
                            producer = "keyword"
                            resolved_url = self.resolver.resolve_url_from_links(
                                description,
                                current_url,
                                scraped_data,
                                trail_url=obs.to_url if obs is not None and obs.to_url else None,
                            )
                            # Post-login assertions ("logged in", "login
                            # successful") must resolve to the page AFTER auth -
                            # the products/inventory page, not the login page.
                            if resolved_url and any(
                                t in description.lower()
                                for t in ("logged", "login success", "successful login", "authenticated")
                            ):
                                for candidate in ("inventory", "products"):
                                    for url in scraped_data:
                                        if candidate in url.lower():
                                            resolved_url = url
                                            producer = "post_login_override"
                                            break
                                    else:
                                        continue
                                    break
                            # t-0929: AI-051's rewrite of the candidate to the
                            # observed landing is deliberately GONE. The owner's
                            # decision (2026-10-25) is to fail honestly when the
                            # browser and the candidate disagree: rewriting the
                            # expectation hides a capture defect. The arrival rule
                            # below now decides between an honest failure and the
                            # unchanged no-observation skip.
                            if not resolved_url and self._flow_store is not None and current_url:
                                # AI-042: cross-site flow memory - learned navigation
                                # shape can rescue a page-state assert when site
                                # resolution finds nothing. It is still only a
                                # CANDIDATE: the arrival rule below decides whether
                                # it may be asserted.
                                from src.flow_memory import flow_resolved_url

                                flow_url = flow_resolved_url(
                                    self._flow_store,
                                    description=description,
                                    from_url=current_url,
                                    scraped_urls=list(scraped_data.keys()) if isinstance(scraped_data, dict) else [],
                                )
                                if flow_url:
                                    logger.info("Flow memory resolved URL assertion '%s' -> %s", description, flow_url)
                                    resolved_url = flow_url
                                    producer = "flow_memory"
                            if not resolved_url:
                                # t-0970: the link picker had nothing, but the
                                # current page may still hold the element this
                                # page-state ASSERT names. Scope the element
                                # fallback to the current page only; it must not
                                # reach across pages.
                                scoped_box: dict[str, Any] = {}
                                scoped_value, scoped_next, scoped_at = await self._resolve_placeholder_for_page(
                                    action=action,
                                    description=description,
                                    current_url=current_url,
                                    scraped_data=scraped_data,
                                    scraped_errors=errors,
                                    previous_selector=last_selector,
                                    previous_description=last_description,
                                    resolved_steps=resolved_steps,
                                    strict_scope=True,
                                    page_state_element_fallback=True,
                                    criterion=criterion_text,
                                    criterion_expected=criterion_expected,
                                    matched_out=scoped_box,
                                )
                                if scoped_box.get("element"):
                                    resolved_elements[(placeholder.line_number, placeholder.token)] = scoped_box[
                                        "element"
                                    ]
                                if "pytest.skip" not in scoped_value:
                                    line_resolutions.setdefault(placeholder.line_number, []).append(
                                        (
                                            placeholder.token,
                                            action,
                                            scoped_value,
                                            description,
                                            fill_value,
                                            current_url,
                                            scoped_at,
                                        )
                                    )
                                    continue
                                reason = (
                                    f"no link on '{current_url}' and no trail landing for '{description}'"
                                ).replace('"', "'")
                                logger.info("t-0968: page arrival not asserted for '%s' - %s", description, reason)
                                line_resolutions.setdefault(placeholder.line_number, []).append(
                                    (
                                        placeholder.token,
                                        action,
                                        f'pytest.skip("page arrival not asserted: {reason}")',
                                        description,
                                        fill_value,
                                        current_url,
                                        None,
                                    )
                                )
                                strict_skipped_tokens.add(placeholder.token)
                                journey_unresolved[journey.test_name].append(description)
                                journey_unresolved_keys.setdefault(journey.test_name, set()).add(
                                    (placeholder.line_number, placeholder.token)
                                )
                                continue
                            if resolved_url:
                                resolved_url = normalize_url(resolved_url)
                                # t-0890 (t-0903 adds the first-step case): an
                                # ARRIVAL may only name the page the browser was
                                # OBSERVED on for this step. That covers both the
                                # interaction case (the browser never left the
                                # previous page) and the no-interaction case (the
                                # assertion names a page the trail never saw the
                                # browser on at all).
                                # Only a journey the scraper actually walked can
                                # judge an arrival: with no trail there is nothing
                                # to evidence or refute (that mode's own contract
                                # is the runtime page-mismatch record).
                                refusal = (
                                    self._arrival_refusal(description, last_interaction, obs, canon, resolved_url)
                                    if trail_steps
                                    else None
                                )
                                # t-0929 (owner's decision, 2026-10-25): two
                                # shapes, two different results.
                                #   no observation at all -> skip, exactly as
                                #     before (nothing was established);
                                #   an observation that is the WRONG page ->
                                #     a real failing assertion naming both
                                #     pages. A skip would hide the capture
                                #     defect; rewriting the candidate (AI-051)
                                #     would hide it too.
                                observed_page = self._observed_page(obs, canon)
                                if refusal and observed_page is None:
                                    message = refusal.replace('"', "'")
                                    logger.info("t-0890: arrival not asserted for '%s' - %s", description, refusal)
                                    line_resolutions.setdefault(placeholder.line_number, []).append(
                                        (
                                            placeholder.token,
                                            action,
                                            f'pytest.skip("page arrival not asserted: {message}")',
                                            description,
                                            fill_value,
                                            current_url,
                                            None,
                                        )
                                    )
                                    strict_skipped_tokens.add(placeholder.token)
                                    journey_unresolved[journey.test_name].append(description)
                                    journey_unresolved_keys.setdefault(journey.test_name, set()).add(
                                        (placeholder.line_number, placeholder.token)
                                    )
                                    continue
                                if refusal:
                                    logger.info("t-0929: honest arrival failure for '%s' - %s", description, refusal)
                                    resolved_value = self._page_expectation_value(
                                        resolved_url,
                                        obs,
                                        producer,
                                        description,
                                        reason=refusal,
                                        diverged_from_observation=True,
                                    )
                                    line_resolutions.setdefault(placeholder.line_number, []).append(
                                        (
                                            placeholder.token,
                                            action,
                                            resolved_value,
                                            description,
                                            fill_value,
                                            current_url,
                                            "url",
                                        )
                                    )
                                    continue
                                # t-0934: page identity, not the exact string,
                                # decides whether the candidate is the observed
                                # page. When it is, assert the OBSERVED exact
                                # URL: the assertion stays a literal, complete
                                # to_have_url and cannot pass on a different
                                # page, while a query-only difference no longer
                                # fails. (The failure path above still asserts
                                # the candidate and names both pages.)
                                #
                                # Story-named-query exception (t-0937): when the
                                # story names the bit after the '?', the story
                                # owns the assertion. The pipeline's candidate
                                # does not override it: a different pair, or no
                                # query at all, becomes an honest failure that
                                # names the story URL and the page reached.
                                # When the story names no query, identity still
                                # decides. See src/page_identity.py.
                                story_expected = story_query_url(user_story, str(resolved_url or ""))
                                query_rule = "identity"
                                query_reason = "story names no query in an address context; page identity decided"
                                if story_expected is not None:
                                    query_rule = "story-pins-query"
                                    query_reason = f"story names the query in an address context: {story_expected!r}"
                                    observed_url = ""
                                    if obs is not None and str(getattr(obs, "to_url", "") or "").strip():
                                        observed_url = str(obs.to_url).strip()
                                    candidate_ok = carries_story_query(str(resolved_url or ""), story_expected)
                                    observed_ok = not observed_url or carries_story_query(observed_url, story_expected)
                                    if candidate_ok and observed_ok:
                                        assertion_url = normalize_url(observed_url) if observed_url else story_expected
                                        reason = ""
                                        diverged = False
                                    else:
                                        assertion_url = story_expected
                                        reached = observed_url or "(no page recorded)"
                                        reason = (
                                            f"the story pins {story_expected!r} but the candidate is "
                                            f"{resolved_url!r} and the browser reached {reached!r}"
                                        )
                                        diverged = True
                                    resolved_value = self._page_expectation_value(
                                        assertion_url,
                                        obs,
                                        producer,
                                        description,
                                        reason=reason,
                                        diverged_from_observation=diverged,
                                        query_rule=query_rule,
                                        query_reason=query_reason,
                                    )
                                else:
                                    assertion_url = resolved_url
                                    if obs is not None and str(obs.to_url).strip():
                                        assertion_url = normalize_url(str(obs.to_url))
                                    resolved_value = self._page_expectation_value(
                                        assertion_url,
                                        obs,
                                        producer,
                                        description,
                                        query_rule=query_rule,
                                        query_reason=query_reason,
                                    )
                                line_resolutions.setdefault(placeholder.line_number, []).append(
                                    (
                                        placeholder.token,
                                        action,
                                        resolved_value,
                                        description,
                                        fill_value,
                                        current_url,
                                        "url",
                                    )
                                )
                                continue
                        # Defer element-based ASSERT for batch resolution.
                        landing_info = _assert_landing(previous_placeholder, diverged)
                        deferred_asserts.append(
                            {
                                "placeholder": placeholder,
                                "action": action,
                                "description": description,
                                "fill_value": fill_value,
                                "current_url": current_url,
                                "previous_selector": last_selector,
                                "previous_description": last_description,
                                "criterion": criterion_text,
                                "criterion_expected": criterion_expected,
                                **landing_info,
                            }
                        )
                        continue

                    matched_box: dict[str, Any] = {}
                    resolved_value, next_url, assertion_type = await self._resolve_placeholder_for_page(
                        action=action,
                        description=description,
                        current_url=current_url,
                        scraped_data=scraped_data,
                        scraped_errors=errors,
                        previous_selector=last_selector,
                        previous_description=last_description,
                        resolved_steps=resolved_steps,
                        strict_scope=bool(trail_steps),
                        matched_out=matched_box,
                        criterion=criterion_text,
                        criterion_expected=criterion_expected,
                    )
                    if matched_box.get("element"):
                        resolved_elements[(placeholder.line_number, placeholder.token)] = matched_box["element"]

                    # B-055: a trailless journey's current_url is only the default
                    # start page. The page the matched element actually lives on is
                    # a fact — use it as this step's page (expected_page) and as the
                    # cursor for the next step, instead of pinning everything to the
                    # start page. Trail journeys keep the observed page unchanged.
                    step_page = current_url
                    if not trail_steps and matched_box.get("source_page"):
                        step_page = matched_box["source_page"]

                    # ── AI-052: divergence-aware replay ────────────────────
                    # The trail's selector_used was PROVEN (successfully clicked
                    # during discovery, error is None). When the resolver picks
                    # a DIFFERENT element:
                    #   • ours navigates via a real href → keep ours (the href
                    #     is evidence; pending_evidence/anchor handle the move);
                    #   • ours has no href (navigation behaviour unknowable —
                    #     e.g. JS-driven links) → replay the PROVEN selector so
                    #     the generated test re-enacts the observed journey;
                    #   • ours found nothing scoped → fall back to the proven
                    #     selector instead of skipping.
                    if (
                        trail_steps
                        and not diverged
                        and action == "CLICK"
                        and obs is not None
                        and obs.error is None
                        and obs.selector_used
                    ):
                        ours = matched_box.get("element")
                        observed_element = self._find_element_by_selector(obs.selector_used, current_url, scraped_data)
                        if ours is None:
                            if "pytest.skip" in resolved_value:
                                resolved_value = repr(obs.selector_used)
                                next_url = None
                                if observed_element is not None:
                                    matched_box["element"] = observed_element
                                    resolved_elements[(placeholder.line_number, placeholder.token)] = observed_element
                        else:
                            raw_sel = str(ours.get("selector", "")).strip()
                            robust_sel = build_robust_locator(ours) or raw_sel
                            if obs.selector_used not in {raw_sel, robust_sel} and not next_url:
                                # No href on our pick: we cannot know whether it
                                # navigates. The proven element's behaviour is
                                # recorded in the trail - follow it - UNLESS the
                                # resolver's pick actually names this step and
                                # the discovery pick is unrelated chrome. The
                                # trail proves a click worked, not that its
                                # selector meant the same thing (lv_insurance
                                # discovery clicked #accountNext for "Car
                                # Insurance" because the real card was hidden).
                                ours_score = self._element_description_overlap(ours, description)
                                observed_score = (
                                    self._element_description_overlap(observed_element, description)
                                    if observed_element is not None
                                    else 0
                                )
                                keep_ours = (
                                    observed_element is not None
                                    and self._element_text_matches_description(ours, description)
                                    and (
                                        not self._element_text_matches_description(observed_element, description)
                                        or ours_score > observed_score
                                    )
                                )
                                if not keep_ours:
                                    resolved_value = repr(obs.selector_used)
                                    next_url = None
                                    if action != "ASSERT":
                                        assertion_type = None
                                    if observed_element is not None:
                                        matched_box["element"] = observed_element
                                        resolved_elements[(placeholder.line_number, placeholder.token)] = (
                                            observed_element
                                        )

                    # AI-052: the trail PROVES whether the proven click navigated.
                    # A navigation-intent click that provably stayed put (and our
                    # own pick has no href either) is better emitted as a
                    # navigation to a verified page than as a dead click.
                    proven_static = (
                        trail_steps
                        and not diverged
                        and action == "CLICK"
                        and obs is not None
                        and obs.error is None
                        and not obs.navigated
                        and not next_url
                    )

                    if "pytest.skip" in resolved_value or proven_static:
                        # Navigation-intent fallback: SPA sites render cart/basket
                        # icons without accessible names, so element matching can't
                        # resolve "cart icon"/"cart link". Navigate to the verified
                        # page URL instead of skipping — keeps the page context
                        # advancing through cart → checkout.
                        if action in {"CLICK", "GOTO"} and self._is_navigation_description(description):
                            nav_resolved, nav_next, nav_at = await self._resolve_placeholder_for_page(
                                action="GOTO",
                                description=description,
                                current_url=current_url,
                                scraped_data=scraped_data,
                                scraped_errors=errors,
                                previous_selector=last_selector,
                                previous_description=last_description,
                                resolved_steps=resolved_steps,
                                strict_scope=bool(trail_steps),
                            )
                            if "pytest.skip" not in nav_resolved:
                                resolved_value = nav_resolved
                                next_url = nav_next
                                assertion_type = nav_at
                                action = "GOTO"

                    if "pytest.skip" in resolved_value and trail_steps:
                        # AI-052: under strict scope a skip stays a skip.
                        strict_skipped_tokens.add(placeholder.token)
                        if obs is None or not canon(obs.to_url):
                            # Evidenced/unknown page: skip WITH the honest reason,
                            # recorded inline so it survives to the generated test.
                            resolved_value = (
                                f"pytest.skip(\"next page '{description}' not in scrape inventory "
                                f'- journey did not reach it")'
                            )
                            line_resolutions.setdefault(placeholder.line_number, []).append(
                                (
                                    placeholder.token,
                                    action,
                                    resolved_value,
                                    description,
                                    fill_value,
                                    current_url,
                                    assertion_type,
                                )
                            )
                            continue
                    if "pytest.skip" in resolved_value:
                        if _is_page_level_assert(action, description):
                            # B-088: a count/document/section-contains check emits
                            # its own call at the emit chokepoint — keep the token
                            # (with a skip value) so the emitter can override it,
                            # and do NOT add a journey-level skip.
                            line_resolutions.setdefault(placeholder.line_number, []).append(
                                (
                                    placeholder.token,
                                    action,
                                    resolved_value,
                                    description,
                                    fill_value,
                                    current_url,
                                    assertion_type,
                                )
                            )
                        else:
                            journey_unresolved[journey.test_name].append(description)
                            journey_unresolved_keys.setdefault(journey.test_name, set()).add(
                                (placeholder.line_number, placeholder.token)
                            )
                    else:
                        line_resolutions.setdefault(placeholder.line_number, []).append(
                            (
                                placeholder.token,
                                action,
                                resolved_value,
                                description,
                                fill_value,
                                step_page,
                                assertion_type,
                            )
                        )
                        if action in {"CLICK", "FILL"}:
                            last_selector = resolved_value
                            last_description = description
                            selector_short = resolved_value.strip("'\"")
                            resolved_steps.append(f"{action}: {description} -> {selector_short}")
                            # t-0890: remember what this interaction ran on, and
                            # whether the trail recorded a failure for it, so an
                            # arrival assertion after it can be checked (and a
                            # broken click can be NAMED, never hidden).
                            last_interaction = {
                                "description": description,
                                "page": current_url,
                                "error": (obs.error if obs is not None else None),
                            }
                            # j-0259: the trail's own fact about this click. A
                            # click the browser was observed to follow carries the
                            # stop for a dead one; a click with no trail entry
                            # keeps the flag off. `diverged` means our route
                            # already left the observed one, so this click is not
                            # the one the trail measured - never arm on a guess.
                            if (
                                action == "CLICK"
                                and obs is not None
                                and obs.error is None
                                and obs.navigated
                                and not diverged
                            ):
                                click_must_move.add((placeholder.line_number, placeholder.token))

                    if trail_steps:
                        # AI-052: advance the verified anchor on OBSERVED,
                        # scraped landings (fact) — never on inferred URLs.
                        if obs is not None and not diverged:
                            landed = canon(obs.to_url)
                            if landed:
                                last_verified_url = landed
                        if next_url and not canon(next_url):
                            # Real href emitted to an unscraped page — the next
                            # step runs (if at all) on that page.
                            pending_evidence = next_url
                            diverged = True
                        elif next_url:
                            # Navigation to a KNOWN page — a verified fact.
                            landed = canon(next_url)
                            if landed:
                                last_verified_url = landed
                                # B-060: a MISSING observation is not divergence.
                                # The trail legitimately has no entry for an
                                # unmatched GOTO (see _map_trail_to_placeholders:
                                # "unmatched GOTOs → no scraping step produced"),
                                # and latching here pinned every later step to the
                                # start page — banking lost 7 steps to one missing
                                # note. Only a note that actually DISAGREES with
                                # where we landed proves our route differs from
                                # the observed one.
                                if obs is not None and canon(obs.to_url) != landed:
                                    diverged = True
                    elif next_url:
                        current_url = next_url
                    elif not trail_steps and step_page:
                        # B-055: no observed trail and no href on the match — the
                        # element's own page is the only fact. Advance the cursor so
                        # the next step is not resolved against the stale start page.
                        current_url = step_page

            # Batch-resolve deferred ASSERT placeholders for this journey
            if deferred_asserts:
                await self._batch_resolve_deferred_asserts(
                    deferred_asserts=deferred_asserts,
                    resolved_elements=resolved_elements,
                    scraped_data=scraped_data,
                    scraped_errors=errors,
                    fallback_url=fallback_url,
                    line_resolutions=line_resolutions,
                    journey_unresolved=journey_unresolved,
                    journey_unresolved_keys=journey_unresolved_keys,
                    journey_name=journey.test_name,
                    strict_scope=bool(trail_steps),
                    omitted_checks=omitted_checks,
                    omitted_keys=omitted_keys,
                )

        # 2. Resolve remaining placeholders using fallback context (batched Pass 3)
        resolved_tokens = {
            token
            for replacements in line_resolutions.values()
            for token, _action, _resolved_value, _description, _fill, _url, _at in replacements
        }

        # Collect element-based unresolved placeholders for batch resolution
        batch_requests: list[dict[str, str]] = []
        batch_uses: list[Any] = []

        for use in all_placeholder_uses:
            if use.token in resolved_tokens:
                continue
            if use.token in strict_skipped_tokens:
                continue
            if (use.line_number, use.token) in omitted_keys:
                # t-1915 (d-0305): the check was deliberately not emitted for a
                # page the walk never observed; it must not fall into the
                # all-pages fallback and become a skip or an invented match.
                continue
            if use.action in ("GOTO", "URL"):
                # GOTO/URL are URL resolution — handle per-use
                continue
            owner = self._find_journey_for_line(use.line_number, journeys)
            crit = criteria_by_test.get(owner) if owner else None
            batch_requests.append(
                {
                    "action": use.action,
                    "description": use.description,
                    "criterion": str(getattr(crit, "text", "") or ""),
                    "expected": str(getattr(crit, "expected", "") or ""),
                }
            )
            batch_uses.append(use)

        if batch_requests:
            await self._ensure_scraped(fallback_url, scraped_data, scraped_errors)
            # B-028 follow-up: the batch fallback is the LAST chance for leftover
            # placeholders — search ALL scraped pages, not just the fallback URL.
            # Scoping to fallback_url left 'Proceed To Checkout' unresolved even
            # though view_cart was scraped with the checkout button present.
            # (Per-journey resolution stays scoped for precision/speed; the
            # batch pass only runs when placeholders remain unresolved.)
            pages_to_search = scraped_data
            batch_results = await self._element_matcher.find_best_elements_batch(
                requests=batch_requests,
                current_url=fallback_url,
                pages_data=pages_to_search,
            )

            for i, use in enumerate(batch_uses):
                matched = batch_results[i] if i < len(batch_results) else None
                fill_value = ""
                action = use.action
                description = use.description
                if action == "FILL" and ":" in description:
                    parts = description.split(":", 1)
                    description = parts[0]
                    fill_value = parts[1]

                if matched is not None:
                    # t-1929: keep the matched element for every action, so the
                    # emitter sees a recorded hidden/disabled target too.
                    resolved_elements[(use.line_number, use.token)] = matched
                    selector = matched.get("selector", "")
                    at = matched.get("assertion_type")
                    # B-069: fallback-resolved assertions are not trustworthy. Emit an honest skip
                    # instead of a passing assert against a generic container.
                    if matched.get("unverified") is True:
                        resolved_value = self._landing_outcome_value(
                            self.LANDING_NO_EVIDENCE,
                            f"nothing on the page matched '{description}' well enough to check",
                        )
                    else:
                        resolved_value = repr(selector) if selector else f'pytest.skip("No match for: {description}")'
                    line_resolutions.setdefault(use.line_number, []).append(
                        (use.token, action, resolved_value, description, fill_value, fallback_url, at)
                    )
                else:
                    if _is_page_level_assert(action, description):
                        line_resolutions.setdefault(use.line_number, []).append(
                            (
                                use.token,
                                action,
                                'pytest.skip("page-level check")',
                                description,
                                fill_value,
                                fallback_url,
                                None,
                            )
                        )
                        continue
                    journey_name = self._find_journey_for_line(use.line_number, journeys)
                    if journey_name:
                        journey_unresolved.setdefault(journey_name, []).append(description)
                        journey_unresolved_keys.setdefault(journey_name, set()).add((use.line_number, use.token))

        # Handle GOTO/URL placeholders individually
        for use in all_placeholder_uses:
            if use.token in resolved_tokens:
                continue
            if use.action not in ("GOTO", "URL"):
                continue  # already handled in batch above

            fill_value = ""
            action = use.action
            description = use.description
            if action == "FILL" and ":" in description:
                parts = description.split(":", 1)
                description = parts[0]
                fill_value = parts[1]

            resolved_value, _, assertion_type = await self._resolve_placeholder_for_page(
                action=action,
                description=description,
                current_url=fallback_url,
                scraped_data=scraped_data,
                scraped_errors=errors,
            )
            if "pytest.skip" not in resolved_value:
                line_resolutions.setdefault(use.line_number, []).append(
                    (use.token, action, resolved_value, description, fill_value, fallback_url, assertion_type)
                )

        # 3. Apply line-level replacements first.
        omitted_tokens_by_line: dict[int, set[str]] = {}
        for omitted_line, omitted_token in omitted_keys:
            omitted_tokens_by_line.setdefault(omitted_line, set()).add(omitted_token)
        final_lines: list[str] = []
        # t-2175: values typed earlier in the same test, per test and locator.
        # An exact-value check may assert what was entered; a criterion is not a value.
        typed_values: dict[tuple[str, str], list[str]] = {}
        # t-1936: a CLICK/FILL refused because its control was recorded hidden or
        # disabled is a reason for the verdict too, not only an emitted skip line.
        refused_actions: dict[str, list[str]] = {}
        for line_number, line in enumerate(lines, start=1):
            updated_line = line
            owner = self._find_journey_for_line(line_number, journeys)
            line_criterion = criteria_by_test.get(owner) if owner else None
            criterion_text = str(getattr(line_criterion, "text", "") or "") if line_criterion else ""
            for (
                token,
                action,
                resolved_value,
                description,
                fill_value,
                current_url,
                assertion_type,
            ) in line_resolutions.get(line_number, []):
                must_move = (line_number, token) in click_must_move
                element = resolved_elements.get((line_number, token)) or {}
                typed_key = (owner or "", resolved_value)
                filled_for_locator = tuple(typed_values.get(typed_key, ()))
                element_visibility = element.get("is_visible")
                element_disabled = element.get("disabled")
                element_visible = element_visibility if isinstance(element_visibility, bool) else None
                element_is_disabled = bool(element_disabled) if element_disabled is not None else None
                # A hidden later-step element of a multi-step SPA is emitted: its
                # earlier steps reveal it, and refusing it skipped every
                # lv_insurance test (B-054/B-055 target vs t-1929 refusal).
                inactive_step_target = self._inactive_step_control(element)
                effective_visible = True if inactive_step_target else element_visible
                effective_disabled = False if inactive_step_target else element_is_disabled
                refused = action in {"CLICK", "FILL"} and (effective_visible is False or effective_disabled is True)
                if refused and owner:
                    refused_state = "hidden" if effective_visible is False else "disabled"
                    refused_actions.setdefault(owner, []).append(
                        hidden_action_reason(action, description, resolved_value, refused_state)
                    )
                if not refused and action == "FILL" and str(fill_value or "").strip():
                    # Only a fill that was actually emitted is typed into the field.
                    typed_values.setdefault(typed_key, []).append(str(fill_value))
                # t-1936: the refusal applies on EVERY emit path - POM mode must
                # not bypass it and emit the action the flat path refuses.
                if not refused and self._pom_mode and action in {"CLICK", "FILL"}:
                    instance_name = get_pom_instance_name(current_url, self._generated_page_objects)
                    if instance_name:
                        pom_call = get_pom_method_call(
                            action=action,
                            description=description,
                            resolved_selector=resolved_value,
                            pom_instance_name=instance_name,
                            fill_value=fill_value,
                            must_move=must_move,
                        )
                        if pom_call:
                            indent = line[: len(line) - len(line.lstrip())]
                            wrapped_pattern = re.compile(
                                r'(page\.\w+)\s*\(\s*["\']?' + re.escape(token) + r'["\']?\s*\)'
                            )
                            wrapped_match = wrapped_pattern.search(updated_line)
                            if wrapped_match:
                                updated_line = updated_line.replace(wrapped_match.group(0), pom_call)
                            else:
                                updated_line = updated_line.replace(token, pom_call)
                            if updated_line.strip() == pom_call:
                                updated_line = f"{indent}{pom_call}"
                            continue

                updated_line = replace_token_in_line(
                    updated_line,
                    action,
                    token,
                    resolved_value,
                    duplicate_selectors,
                    description,
                    fill_value=fill_value,
                    assertion_type=assertion_type or "toBeVisible",
                    expected_page=current_url or "",
                    must_move=must_move,
                    criterion=criterion_text,
                    expected_value=element.get("expected_value"),
                    element_visible=effective_visible,
                    element_disabled=effective_disabled,
                    filled_values=filled_for_locator,
                )
            omitted_here = omitted_tokens_by_line.get(line_number)
            if omitted_here:
                # t-1915 (d-0305): no check is emitted for a page the walk never
                # observed - drop the placeholder and the empty call/line around it.
                for omitted_token in omitted_here:
                    updated_line = updated_line.replace(omitted_token, "")
                stripped = updated_line.strip()
                if not stripped or re.fullmatch(r"[\w.]+\(\s*['\"]{0,2}\s*['\"]{0,2}\s*\)", stripped):
                    continue
            final_lines.append(updated_line)

        # 5. Insert consolidated pytest.skip() per journey.
        # B-097 charge 1: the count must match the code actually emitted. An
        # occurrence is unresolved when the consolidated skip covers it OR its
        # replacement line is a surviving per-line pytest.skip(...). Page-level
        # asserts keep a skip VALUE but the emitter overrides them into real
        # structural checks, so they are NOT counted here.
        unresolved_occurrences: dict[str, set[tuple[int, str]]] = {
            name: set(keys) for name, keys in journey_unresolved_keys.items()
        }
        for line_number, replacements in line_resolutions.items():
            for token, action, resolved_value, description, _fill, _url, _assertion in replacements:
                if "pytest.skip" in resolved_value and not _is_page_level_assert(action, description):
                    owner = self._find_journey_for_line(line_number, journeys)
                    if owner:
                        unresolved_occurrences.setdefault(owner, set()).add((line_number, token))
        self._test_resolution_counts = build_test_resolution_counts(journeys, unresolved_occurrences)
        counts_by_test = {counts.test_name: counts for counts in self._test_resolution_counts}
        # t-1656: one field answering several criteria is reported, never corrected.
        # Read from the same final resolutions the counts and verdicts read, after
        # every pass has run, so nothing here can change what was emitted.
        self._selector_reuses = find_selector_reuses(
            line_resolutions,
            lambda line_number: self._find_journey_for_line(line_number, journeys),
        )
        # B-100: classify what each test proved from the same resolution facts --
        # the page each ASSERT resolved against and whether the emitted check is
        # an element check or a page arrival. Carried into the evidence bundle.
        assertions_by_test: dict[str, list[ResolvedAssertion]] = {}
        for line_number, replacements in line_resolutions.items():
            owner = self._find_journey_for_line(line_number, journeys)
            if not owner:
                continue
            criterion = criteria_by_test.get(owner)
            crit_text = str(getattr(criterion, "text", "") or "")
            crit_expected = str(getattr(criterion, "expected", "") or "")
            journey_owner = next((j for j in journeys if j.test_name == owner), None)
            for token, action, resolved_value, description, _fill, page_url, assertion_type in replacements:
                if action != "ASSERT":
                    continue
                element = resolved_elements.get((line_number, token)) or {}
                visible = element.get("is_visible") if element else None
                assertions_by_test.setdefault(owner, []).append(
                    ResolvedAssertion(
                        description=description,
                        resolved_value=resolved_value,
                        assertion_type=assertion_type,
                        page_url=page_url,
                        is_page_level=_is_page_level_assert(action, description),
                        criterion=crit_text,
                        expected=crit_expected,
                        element_text=str(element.get("text", "") or ""),
                        element_id=str(element.get("id", "") or ""),
                        element_label=str(element.get("aria_label", "") or ""),
                        element_tag=str(element.get("tag", "") or ""),
                        element_section=str(element.get("parent_text", "") or element.get("section", "") or ""),
                        element_visible=visible if isinstance(visible, bool) else None,
                        element_heading=str(element.get("heading", "") or element.get("section_heading", "") or ""),
                        element_action=_preceding_action_text(journey_owner, line_number),
                    )
                )
        self._test_verification_verdicts = compute_test_verification_verdicts(
            journeys,
            assertions_by_test,
            journey_unresolved,
            counts_by_test,
            omitted_checks=omitted_checks,
            refused_actions=refused_actions,
        )
        final_lines = insert_consolidated_skips(
            final_lines,
            journeys,
            journey_unresolved,
            lines,
            test_counts=counts_by_test,
        )

        # 6. Remove old per-placeholder skip lines.
        final_lines = remove_old_placeholder_skips(final_lines, journeys)

        # 7. Remove any remaining raw placeholder lines within test bodies.
        final_lines = remove_raw_placeholder_lines(final_lines)

        return "\n".join(final_lines)

    async def _batch_resolve_deferred_asserts(
        self,
        deferred_asserts: list[dict[str, Any]],
        scraped_data: dict[str, list[dict[str, str]]],
        scraped_errors: dict[str, str] | None,
        fallback_url: str | None,
        line_resolutions: dict[int, list[tuple[str, str, str, str, str, str | None, str | None]]],
        journey_unresolved: dict[str, list[str]],
        journey_unresolved_keys: dict[str, set[tuple[int, str]]],
        journey_name: str,
        strict_scope: bool = False,
        resolved_elements: dict[tuple[int, str], dict[str, Any]] | None = None,
        omitted_checks: dict[str, list[str]] | None = None,
        omitted_keys: set[tuple[int, str]] | None = None,
    ) -> None:
        """Batch-resolve deferred ASSERT placeholders grouped by page URL.

        ASSERT placeholders are independent — they don't update sequential state
        (last_selector, current_url, resolved_steps). By deferring them and
        batching Pass 3 LLM calls, we avoid N individual LLM calls.
        """
        # Group by current_url
        by_url: dict[str, list[dict[str, Any]]] = {}
        for da in deferred_asserts:
            url = da["current_url"] or fallback_url or ""
            by_url.setdefault(url, []).append(da)

        for url, group in by_url.items():
            # t-0754 Class A: resolve each ASSERT against its own page cursor
            # and its own preceding-selector exclusion. The old batch used one
            # page and one previous_selector for the whole group, so a later
            # ASSERT could re-select an earlier step's control (eval-006 c7 chose
            # #place-order) and never advanced to the page the previous match
            # actually lived on (checkout.html, not checkout_success.html).
            cursor = url
            for da in group:
                placeholder = da["placeholder"]
                action = da["action"]
                description = da["description"]
                fill_value = da["fill_value"]

                await self._ensure_scraped(cursor, scraped_data, scraped_errors)
                pages_data = self._build_scoped_pages(cursor, scraped_data, verified=strict_scope)
                if not pages_data and strict_scope:
                    # AI-052: the cursor page is not in the scrape inventory —
                    # this assert is unverifiable → honest unresolved, never an
                    # all-pages cross-page match.
                    journey_unresolved.setdefault(journey_name, []).append(description)
                    journey_unresolved_keys.setdefault(journey_name, set()).add(
                        (placeholder.line_number, placeholder.token)
                    )
                    continue
                pages_to_search = pages_data if pages_data else scraped_data

                # t-1222: an element ASSERT after a click is a claim about the page
                # that click PRODUCED, not about the DOM captured before it. The
                # trail names that page; when it named none there is nothing to
                # check against, and a nearest-element match would be a green on a
                # step that never happened (eval-006 c7 sat on the Place Order
                # button of the page BEFORE the order was placed).
                expected_page = cursor
                refusal = self._assert_landing_refusal(da, cursor)
                if refusal is None and da.get("previous_interaction"):
                    landing_dom = da.get("previous_landing_dom")
                    landing = da.get("previous_landing")
                    if landing_dom is not None:
                        # t-1229: same-address landing. The click did not move the
                        # browser, so the page pool is what the page SHOWED after
                        # it - the modal/panel the assert is about - not the DOM
                        # captured before it.
                        # t-1251: the look records an overlay container per
                        # element. A DIALOG the click opened holds the very
                        # confirmation the criterion names (the mock's
                        # #cartModal) - it is content, not an obstacle. The page
                        # as it was BEFORE the click decides: a container the
                        # earlier scrape already had was an obstacle; one that
                        # only appears here was opened by the click. A banner is
                        # an obstacle either way.
                        pages_to_search = {
                            cursor: self._mark_landing_overlays(
                                list(landing_dom),
                                scraped_data.get(cursor, []),
                            )
                        }
                        # t-1246: "the page looks unchanged" is NOT evidence of a
                        # blocker. The capture holds only selector, text, role,
                        # classes and visibility - it cannot see a ticked radio, a
                        # focused field, a scroll, an opened native menu or a cart
                        # written to storage alone. That rule failed all of those.
                        # A blocker must be shown by a positive signal: an error
                        # that says so, or the check's own target present before
                        # the click and unreachable after it (below).
                    elif landing and not _same_page(landing, cursor):
                        expected_page = landing
                        pages_to_search = {landing: scraped_data.get(landing, [])}
                if refusal is not None:
                    kind, reason = refusal
                    logger.info("t-1240: %s for '%s' - %s", kind, description, reason)
                    if kind == self.LANDING_NO_EVIDENCE:
                        # t-1915 (d-0305): the walk never observed the page this
                        # check needs. Emit no check at all - the test's observed
                        # steps still run, and the verdict says unverified with
                        # this reason instead of refusing to run the whole test.
                        if omitted_checks is not None:
                            omitted_checks.setdefault(journey_name, []).append(reason)
                        if omitted_keys is not None:
                            omitted_keys.add((placeholder.line_number, placeholder.token))
                        journey_unresolved_keys.setdefault(journey_name, set()).add(
                            (placeholder.line_number, placeholder.token)
                        )
                        continue
                    line_resolutions.setdefault(placeholder.line_number, []).append(
                        (
                            placeholder.token,
                            action,
                            self._landing_outcome_value(kind, reason),
                            description,
                            fill_value,
                            cursor,
                            None,
                        )
                    )
                    continue

                # Each ASSERT excludes the selector of the step immediately
                # before IT, not the group's first step (B-014 applied per assert).
                excluded = self._build_excluded_selectors(
                    action,
                    description,
                    da["previous_selector"],
                    da["previous_description"],
                    pages_to_search,
                )

                batch_results = await self._element_matcher.find_best_elements_batch(
                    requests=[
                        {
                            "action": action,
                            "description": description,
                            "criterion": str(da.get("criterion") or ""),
                            "expected": str(da.get("criterion_expected") or ""),
                        }
                    ],
                    current_url=cursor,
                    pages_data=pages_to_search,
                    excluded_selectors=excluded or None,
                )
                matched = batch_results[0] if batch_results else None

                if matched is not None:
                    landing_was_looked_at = da.get("previous_landing_dom") is not None
                    matched_visibility = matched.get("is_visible", True)
                    if (
                        landing_was_looked_at
                        and str(matched_visibility).lower() in {"false", "0"}
                        and action == "ASSERT"
                        # t-1248: an ABSENCE check wants the element hidden. "The
                        # banner is gone after you close it" records the banner as
                        # hidden, and assert_hidden passes on exactly that. Only a
                        # check that asks to SEE something can be blocked, so a
                        # polarity description is never interference.
                        and polarity_assertion_type(description) is None
                    ):
                        # t-1246: the positive signal tied to the check's own
                        # target - it is on the page after the click but the page
                        # says it cannot be reached. Something is in the way.
                        click_name = str(da.get("previous_description") or "the click")
                        reason = (
                            f"'{description}' was on the page but could not be reached after "
                            f"the click on '{click_name}', so something was in the way"
                        )
                        logger.info("t-1246: interference for '%s' - %s", description, reason)
                        line_resolutions.setdefault(placeholder.line_number, []).append(
                            (
                                placeholder.token,
                                action,
                                self._landing_outcome_value(self.LANDING_INTERFERENCE, reason),
                                description,
                                fill_value,
                                cursor,
                                None,
                            )
                        )
                        continue

                    # B-069: fallback-resolved assertions are unverified. Emit an honest
                    # skip instead of a passing assert against a generic container.
                    if matched.get("unverified") is True:
                        resolved_value = (
                            f"pytest.skip(\"Assertion for '{description}' could not be verified on this page\")"
                        )
                        line_resolutions.setdefault(placeholder.line_number, []).append(
                            (
                                placeholder.token,
                                action,
                                resolved_value,
                                description,
                                fill_value,
                                cursor,
                                None,
                            )
                        )
                        continue

                    source_page = self._verify_page_context(
                        description,
                        matched,
                        expected_page,
                        {**scraped_data, **pages_to_search},
                    )
                    if (
                        da.get("previous_interaction")
                        and source_page is not None
                        and not _same_page(source_page, expected_page)
                    ):
                        # t-1222: the nearest element on another page is the
                        # substitution this slice removes. A check whose target is
                        # not on the page the click produced is not verified - it
                        # is not asserted against whatever element was closest.
                        # t-1225: only a CLICK raises this. With no click before the
                        # assert the match is not a landing claim, so the parent's
                        # behaviour stands byte for byte (cross-page match included).
                        # t-1240 (site #7): the expected page WAS captured and the
                        # target is not on it - that is a wrong answer, not missing
                        # evidence, so it fails and names both pages.
                        reason = (
                            f"the nearest element for '{description}' is on "
                            f"'{normalize_url(source_page)}', not on the page the check "
                            f"expects '{normalize_url(expected_page)}'"
                        )
                        logger.info("t-1240: wrong_answer for '%s' - %s", description, reason)
                        line_resolutions.setdefault(placeholder.line_number, []).append(
                            (
                                placeholder.token,
                                action,
                                self._landing_outcome_value(self.LANDING_WRONG_ANSWER, reason),
                                description,
                                fill_value,
                                cursor,
                                None,
                            )
                        )
                        continue
                    robust_selector = build_robust_locator(
                        matched, page_elements=pages_to_search.get(expected_page, [])
                    )
                    if not robust_selector:
                        robust_selector = str(matched.get("selector", "")).strip()
                    selector = repr(robust_selector)
                    if action == "ASSERT" and resolved_elements is not None:
                        resolved_elements[(placeholder.line_number, placeholder.token)] = matched
                    assertion_type = matched.get("assertion_type")
                    if action == "ASSERT":
                        assertion_type = polarity_assertion_type(description) or assertion_type
                        assertion_type = attribute_assertion_type(description) or assertion_type

                    line_resolutions.setdefault(placeholder.line_number, []).append(
                        (
                            placeholder.token,
                            action,
                            selector,
                            description,
                            fill_value,
                            expected_page,
                            assertion_type,
                        )
                    )
                    # Advance the page cursor to where the matched element
                    # actually lives, so the next ASSERT is not resolved against
                    # a stale page pool.
                    if source_page:
                        cursor = source_page
                else:
                    if _is_page_level_assert(action, description):
                        line_resolutions.setdefault(placeholder.line_number, []).append(
                            (
                                placeholder.token,
                                action,
                                'pytest.skip("page-level check")',
                                description,
                                fill_value,
                                cursor,
                                None,
                            )
                        )
                    else:
                        journey_unresolved.setdefault(journey_name, []).append(description)
                        journey_unresolved_keys.setdefault(journey_name, set()).add(
                            (placeholder.line_number, placeholder.token)
                        )

    # ═════════════════════════════════════════════════════════════
    # Resolution engine
    # ═════════════════════════════════════════════════════════════

    async def _resolve_placeholder_for_page(
        self,
        action: str,
        description: str,
        current_url: str | None,
        scraped_data: dict[str, list[dict[str, str]]],
        scraped_errors: dict[str, str] | None = None,
        previous_selector: str | None = None,
        previous_description: str | None = None,
        resolved_steps: list[str] | None = None,
        strict_scope: bool = False,
        matched_out: dict[str, Any] | None = None,
        arrival_evidenced: bool = False,
        trail_url: str | None = None,
        page_state_element_fallback: bool = False,
        criterion: str = "",
        criterion_expected: str = "",
    ) -> tuple[str, str | None, str | None]:
        """Resolve one placeholder using the active page first, then fall back to known pages.

        Args:
            previous_selector: The selector resolved by the previous interactive step.
            previous_description: The description from the previous interactive step
                (B-014 step-context exclusion).
            resolved_steps: B-020 list of compressed step descriptions for LLM context.
            strict_scope: AI-052 — when True (journeys with an observed trail), NEVER
                fall back to searching all scraped pages. An empty verified scope means
                no evidence for the element → honest skip instead of a cross-page locator.
            matched_out: AI-052 — optional dict; when provided, receives the matched
                element under key ``"element"`` so callers can compare their own
                choice against the trail's proven selector.
            arrival_evidenced: t-0890 — True only when the CALLER has observed
                that the browser reached the page this page-state assertion would
                name. Default False: a page-state arrival is never asserted from
                keyword resolution alone, because naming a page the run never
                established is the same class of claim as a guessed address.
            trail_url: the trail landing for a page-state ASSERT. A GOTO with a
                trail landing is consumed earlier by the observed-target block
                (t-0847), so production GOTO does not need it here.
        """
        await self._ensure_scraped(current_url, scraped_data, scraped_errors)
        if page_state_element_fallback:
            # The flag means "fall back to an element on the CURRENT page".
            # It must never open the all-pages pool if a caller forgets to pass
            # strict_scope as well.
            strict_scope = True
        scoped_pages = self._build_scoped_pages(current_url, scraped_data, verified=strict_scope)

        if action in {"GOTO", "URL"}:
            # t-0847 / t-0970: a navigation is only valid when its destination
            # is KNOWN. The known sources, in order:
            #   1. the URL the human gave us (the entry page they named, or
            #      a URL that is really in the input),
            #   2. a link on the page the browser is on before the step,
            #   3. the trail's landing for the step,
            #   4. the story's keyword map, only when there is no current page
            #      to read links from.
            # With none of them the step is an honest unresolved: a guess
            # would type a URL nobody gave us and leave the cursor on the
            # stale page.
            #
            # t-0855 (D1a): a fourth source - a loosened cross-site
            # transition learned by flow memory from earlier runs - used to
            # fill the gap here. It is gone: a URL the owner's rule does not
            # allow must not be typed just because a previous run saw one.
            # Flow memory still serves the page-state ASSERT branches, which
            # are a separate concern and out of this cut's scope.
            for provided in self._provided_urls():
                entry = start_page_url(description, provided)
                if entry:
                    entry = normalize_url(entry)
                    logger.debug("Provided entry page matched '%s' -> %s", description, entry)
                    return repr(entry), entry, None

            # Step 1: pick a page from the links on the current page, then the
            # trail's landing. Never search the full scraped page list: that
            # full-list guess is what named the dashboard for a transfer step.
            resolved_url = self.resolver.resolve_url_from_links(
                description,
                current_url,
                scraped_data,
                trail_url=trail_url,
            )
            if resolved_url:
                resolved_url = normalize_url(resolved_url)
                return repr(resolved_url), resolved_url, None

            # Step 2: the story's keyword map may answer only when there is no
            # current page to read links from. A page that exists but has no
            # matching link is not licence to take a whole-site mapping.
            has_current_page = bool(current_url and any(_same_page(current_url, url) for url in scraped_data))
            if not has_current_page:
                url_from_resolver = self.url_resolver.resolve(description)
                if url_from_resolver:
                    url_from_resolver = normalize_url(url_from_resolver)
                    logger.debug("UrlResolver matched '%s' -> %s", description, url_from_resolver)
                    return repr(url_from_resolver), url_from_resolver, None

            # Step 2.5 (AI-042) used to sit here: cross-site flow memory, a
            # learned transition from an earlier run, rescuing an
            # otherwise-unresolvable GOTO. Cut in t-0855 (D1a) - see the
            # source list above.

            if current_url:
                error_msg = f"no link on '{current_url}' and no trail landing for '{description}'"
            else:
                error_msg = f"no current page to read links from and no trail landing for '{description}'"
            if current_url and scraped_errors and current_url in scraped_errors:
                error_msg += f" (Note: scraping {current_url} failed with {scraped_errors[current_url]})"
            return f'pytest.skip("{error_msg}")', None, None

        if scoped_pages:
            pages_to_search = scoped_pages
        elif strict_scope:
            # AI-052: collecting candidates from ALL pages is exactly how a
            # cross-page locator wins (the bug). With an observed trail we know
            # which page the browser was on; if the element isn't evidenced
            # there, skip honestly — never emit a locator for another page.
            error_msg = f"Locator for '{description}' not found on '{current_url}' - page not in scrape inventory."
            print(f"[DEBUG] Strict scope miss: '{description}' (current={current_url})")
            return f'pytest.skip("{error_msg}")', None, None
        else:
            pages_to_search = scraped_data

        # 1b: Section-aware scoping — filter elements to the section named
        # in the placeholder description (e.g. "on account page").
        pages_to_search = self._apply_section_scoping(
            action,
            description,
            pages_to_search,
        )

        # B-021: For ASSERT placeholders describing page state ("home page visible",
        # "dress products page"), resolve as URL assertions instead of element matches.
        if action == "ASSERT" and self._is_page_state_assertion(description) and not page_state_element_fallback:
            if not arrival_evidenced:
                # t-0890 / t-0903: the SECOND arrival site (the sequential resolver
                # is the first and the only production one). No production path
                # routes a page-state ASSERT here today, so this guard does not fire
                # in production - it is defence in depth, kept rather than deleted
                # because deleting it would let any future caller name a page
                # nobody observed.
                #
                # The caller that WOULD pass arrival_evidenced=True: the
                # batch/deferred resolver (_batch_resolve_deferred_asserts), if it
                # ever carries the trail's ObservedStep per placeholder - that is
                # what would let it evidence a landing. Until then it stays False,
                # and the skip message names the flag so such a caller is told what
                # to do instead of being trapped.
                reason = (
                    f"page arrival not asserted: no observed landing for '{description}' (arrival_evidenced=False)"
                ).replace('"', "'")
                logger.info("t-0890: %s", reason)
                return f'pytest.skip("{reason}")', None, None
            resolved_url = self.resolver.resolve_url_from_links(
                description,
                current_url,
                scraped_data,
                trail_url=trail_url,
            )
            if resolved_url:
                resolved_url = normalize_url(resolved_url)
                logger.info("URL assertion resolved '%s' → %s", description, resolved_url)
                return f'expect(page).to_have_url("{resolved_url}")', None, "url"
            # AI-042: cross-site flow memory — page-state asserts share GOTO
            # intent; learned navigation shape can rescue the URL when
            # site-specific DOM resolution finds nothing.
            if self._flow_store is not None and current_url:
                from src.flow_memory import flow_resolved_url

                flow_url = flow_resolved_url(
                    self._flow_store,
                    description=description,
                    from_url=current_url,
                    scraped_urls=list(scraped_data.keys()) if isinstance(scraped_data, dict) else [],
                )
                if flow_url:
                    flow_url = normalize_url(flow_url)
                    logger.info("Flow memory resolved URL assertion '%s' → %s", description, flow_url)
                    return f'expect(page).to_have_url("{flow_url}")', None, "url"
            logger.debug("URL assertion failed for '%s' — falling through to element resolution", description)

        excluded = self._build_excluded_selectors(
            action, description, previous_selector, previous_description, pages_to_search
        )

        # RAG retrieval: fetch golden patterns for scoring bonus
        golden_patterns = self._retrieve_golden_patterns(action, description)
        # AI-035 Phase 2: scope the learned-pattern bonus to this site.
        # AI-059 lab hardening: when a lab sentinel is set, use it as the site
        # identity instead of the URL-derived host:port hash. The sentinel is a
        # deterministic hash of a *structured* lab identity (site + input/edit
        # version + story set), so distinct experimental cells stay isolated
        # and reruns of the same cell are comparable. Prefer the identity
        # string (AI059_LAB_SITE_IDENTITY); a raw AI059_LAB_SITE_HASH is also
        # accepted for back-compat.
        # AI-061: an opt-in production scope (TANCAT_RAG_SCOPE) is honored as a
        # fallback before the host:port hash, so two projects on the same port
        # stay isolated. Production runs with neither set preserve the existing
        # host:port scoping (B-047).
        site = None
        identity = os.environ.get("AI059_LAB_SITE_IDENTITY")
        if identity:
            site = site_hash(identity)
        elif os.environ.get("AI059_LAB_SITE_HASH"):
            site = os.environ["AI059_LAB_SITE_HASH"]
        if site is None and current_url:
            identity = effective_site_identity(current_url)
            site = site_hash(identity) if identity else None

        criterion_kwargs: dict[str, Any] = {}
        if criterion or criterion_expected:
            criterion_kwargs = {"criterion": criterion, "expected": criterion_expected}
        matched_element = await self._element_matcher.find_best_element_for_current_page(
            action,
            description,
            current_url,
            pages_to_search,
            excluded_selectors=excluded or None,
            resolved_steps=resolved_steps,
            golden_patterns=golden_patterns or None,
            site_hash=site,
            **criterion_kwargs,
        )

        if matched_element is not None:
            # B-069: fallback-resolved assertions are unverified — never emit a
            # passing assert against a generic container; emit an honest skip.
            if matched_element.get("unverified") is True:
                desc = description or "unknown"
                return (
                    f"pytest.skip(\"Assertion for '{desc}' could not be verified — resolved to generic fallback\")",
                    None,
                    None,
                )

            source_page = self._verify_page_context(description, matched_element, current_url, scraped_data)
            if matched_out is not None:
                matched_out["element"] = matched_element
                matched_out["source_page"] = source_page

            robust_selector = build_robust_locator(
                matched_element, page_elements=pages_to_search.get(current_url or "", [])
            )
            if not robust_selector:
                robust_selector = str(matched_element.get("selector", "")).strip()
            selector = repr(robust_selector)
            # AI-059 Deliverable 2: emit per-retrieved-pattern usage (eligible /
            # matched / bonus) against the winning element's RAW candidate
            # selector — opt-in via AI059_RAG_DIAGNOSTICS_PATH. We match on
            # ``selector`` (the candidate's raw selector), NOT the repr'd robust
            # locator, mirroring how PlaceholderScorer applies the bonus.
            if golden_patterns and self._rag_retriever is not None:
                winner_selector = str(matched_element.get("selector", "") or "").strip()
                usage = self._rag_retriever.pattern_usage(golden_patterns, site or "", winner_selector)
                # AI-059 effect trace: did the RAG bonus actually DECIDE the
                # winner? Resolve the same placeholder with RAG bonuses stripped
                # and compare the chosen selector. ``decisive`` is True when the
                # no-RAG counterfactual would have picked a different element —
                # i.e. the retrieved/learned pattern changed the outcome, not
                # just padded an already-winning element. Only computed when
                # diagnostics are opted in (extra scoring pass is wasted cost
                # otherwise). pages_data is already in memory, so this is a
                # pure re-rank with no extra scraping.
                decisive = None
                counterfactual_selector = None
                if os.environ.get("AI059_RAG_DIAGNOSTICS_PATH", "").strip():
                    cf = await self._element_matcher.find_best_element_for_current_page(
                        action,
                        description,
                        current_url,
                        pages_to_search,
                        excluded_selectors=excluded or None,
                        resolved_steps=resolved_steps,
                        golden_patterns=None,
                        site_hash="",
                        **criterion_kwargs,
                    )
                    counterfactual_selector = str(cf.get("selector", "")).strip() if cf is not None else None
                    decisive = counterfactual_selector is None or counterfactual_selector != winner_selector
                self._write_rag_usage_diagnostic(
                    action,
                    description,
                    usage,
                    decisive=decisive,
                    counterfactual_selector=counterfactual_selector,
                )
            # AI-052: with an observed trail, element scoping must not depend on
            # URL inference at all — the trail drives transitions. The keyword
            # guesser also has a side effect here (_ensure_scraped of a guessed
            # URL), so skip it entirely under strict scope. It remains available
            # as a last-resort hint for non-trail callers until Session 4.
            next_url = None
            if strict_scope:
                # AI-052: evidence only — a real href on the matched element is
                # a fact about where the emitted click navigates. Keyword-based
                # inference stays out of strict scope (deleted in Session 4).
                next_url = self._emitted_navigation_target(matched_element, current_url)
            else:
                next_url = infer_next_page_url(action, description, matched_element, scraped_data, current_url)
                if next_url:
                    await self._ensure_scraped(next_url, scraped_data, scraped_errors)
            assertion_type = matched_element.get("assertion_type") if action == "ASSERT" else None
            # Assertion-state polarity: "popup closed" / "item removed" assert
            # ABSENCE — emit assert_hidden(...) instead of assert_visible(...).
            # B-069 part b: attribute conditions (href, alt, meta) must read
            # the attribute, not assert container visibility.
            if action == "ASSERT":
                assertion_type = (
                    attribute_assertion_type(description) or polarity_assertion_type(description) or assertion_type
                )
            return selector, next_url, assertion_type

        error_msg = f"Locator for '{description}' not found on scraped pages."
        print(
            f"[DEBUG] Failed to find '{description}' (current={current_url}, "
            f"scope={list(pages_to_search.keys())}). Available scraped URLs: {list(scraped_data.keys())}"
        )
        return f'pytest.skip("{error_msg}")', None, None

    def _is_navigation_description(self, description: str) -> bool:
        """True when a description means navigating to a page, not clicking an element.

        SPA sites render cart/basket links as icon elements with no accessible
        name, so text matching can't resolve them. Descriptions like "cart
        icon", "cart link", "go to cart", "shopping cart" signal navigation
        intent and can fall back to a verified page URL. Action-verb
        descriptions ("add to cart", "remove item") are element clicks.
        """
        desc = description.lower()
        if any(verb in desc for verb in ("add", "remove", "delete", "place", "button")):
            return False
        # Cart/basket navigations are the target: "cart icon", "cart link",
        # "shopping cart", "view basket". "Checkout"/"Proceed To Checkout"
        # are button clicks on the cart page — element matching handles them.
        nav_terms = ("link", "icon", "go to", "open", "navigate", "view", "cart", "basket")
        page_targets = ("cart", "basket", "home", "products", "inventory", "login")
        return any(t in desc for t in nav_terms) and any(t in desc for t in page_targets)

    def _retrieve_golden_patterns(
        self,
        action: str,
        description: str,
    ) -> list | None:
        """Retrieve golden patterns from the RAG store for this placeholder.

        Returns ``None`` when RAG is disabled or no patterns match.
        """
        if self._rag_retriever is None:
            return None
        patterns = self._rag_retriever.retrieve(description, action_type=action)
        self._write_rag_diagnostic(action, description, patterns)
        return patterns if patterns else None

    @staticmethod
    def _write_rag_diagnostic(action: str, description: str, patterns: list[Any]) -> None:
        """Optionally append retrieval details for an AI-059 lab run.

        Diagnostics are opt-in and file-backed so production runs retain their
        existing behavior and cost. The lab runner sets the path per leg.
        """
        path_text = os.environ.get("AI059_RAG_DIAGNOSTICS_PATH", "").strip()
        if not path_text:
            return
        payload = {
            "action": action,
            "description": description,
            "results": [
                {
                    "description": str(getattr(pattern, "description", "")),
                    "selector": str(getattr(pattern, "selector", "")),
                    "action_type": str(getattr(pattern, "action_type", "")),
                    "confidence": float(getattr(pattern, "confidence", 0.0)),
                    "source": str(getattr(pattern, "source", "")),
                    "page": str(getattr(pattern, "page", "")),
                    "site_hash": str(getattr(pattern, "site_hash", "")),
                }
                for pattern in patterns
            ],
        }
        try:
            path = Path(path_text)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError, TypeError, ValueError:
            # Diagnostics must never affect resolution.
            return

    @staticmethod
    def _write_rag_usage_diagnostic(
        action: str,
        description: str,
        usage: list[Any],
        decisive: bool | None = None,
        counterfactual_selector: str | None = None,
    ) -> None:
        """Optionally append per-pattern usage records for an AI-059 lab run.

        ``usage`` is the list returned by ``RAGRetriever.pattern_usage`` — one
        record per retrieved pattern answering whether it was ``eligible`` for
        this run's site, whether it ``matched`` the winning element, and the
        ``bonus`` points it contributed. ``decisive`` / ``counterfactual_selector``
        answer the deeper question — did the RAG bonus actually *change* the
        winning element? (True when a no-RAG re-resolution would pick a different
        selector). Correlate with the retrieval line via ``action`` +
        ``description``. Opt-in via AI059_RAG_DIAGNOSTICS_PATH and fully wrapped
        so diagnostics never affect resolution.
        """
        path_text = os.environ.get("AI059_RAG_DIAGNOSTICS_PATH", "").strip()
        if not path_text:
            return
        payload = {
            "action": action,
            "description": description,
            "decisive": decisive,
            "counterfactual_selector": counterfactual_selector,
            "usage": [
                {
                    "description": str(u.get("description", "")),
                    "source": str(u.get("source", "")),
                    "site_hash": str(u.get("site_hash", "")),
                    "eligible": bool(u.get("eligible", False)),
                    "matched": bool(u.get("matched", False)),
                    "bonus": int(u.get("bonus", 0)),
                }
                for u in usage
            ],
        }
        try:
            path = Path(path_text)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError, TypeError, ValueError:
            # Diagnostics must never affect resolution.
            return

    def _is_page_state_assertion(self, description: str) -> bool:
        """Check if an ASSERT description refers to a page state rather than an element.

        B-021: Returns True for descriptions like "home page visible",
        "dress products page", "cart page loaded" — these should be resolved
        as URL assertions (expect(page).to_have_url(...)).

        Only triggers when the description is PURELY about page state — if it
        mentions specific elements (heading, button, link, text, list, table,
        item, name, price, quantity, confirmation), it's an element
        assertion, not a page-state assertion.

        "title" is deliberately NOT an element keyword here: "<page> page
        title" means the title OF that page, which the golden dataset encodes
        as a URL assertion (eval-002 "products page title" / "cart page
        title" → to_have_url). Without this, an LLM-invented
        "{{ASSERT:home page title}}" for a load-style condition falls
        through to element resolution and matches the wrong element.
        "practice form page title" stays an element assertion — it contains
        no page-state term, so the page-state branch below never fires.
        """
        lowered = description.replace("_", " ").lower()

        # Element-level keywords — if present, this is an element assertion,
        # not a page-state assertion, even if page names are also mentioned.
        element_keywords = (
            "heading",
            "button",
            "link",
            "text",
            "list",
            "table",
            "item",
            "name",
            "price",
            "quantity",
            "confirmation",
            "popup",
            "message",
            "badge",
            "icon",
            "field",
            "input",
            "label",
            "image",
            "banner",
            "logo",
            "product card",
            # t-0542: an element that happens to mention a page ("Cart
            # Summary", "Checkout Info form", "cart page summary") must not be
            # downgraded to a URL assertion. The criterion names an element.
            "summary",
            "form",
            "container",
            "section",
            "panel",
        )
        if any(kw in lowered for kw in element_keywords):
            return False

        page_state_terms = (
            "home page",
            "landing page",
            "start page",
            "checkout page",
            "products page",
            "product page",
            "cart page",
            "shopping cart page",
            "thank you page",
            "success page",
            "confirmation page",
            "dress products page",
            "page is loaded",
            "page loaded",
            "page loads",
            "page is visible",
            "page displays",
            "page shows",
            "returned to",
        )
        if any(term in lowered for term in page_state_terms):
            return True
        # t-0847: "<noun> loaded" is a page state too - "accounts dashboard
        # loaded" means the dashboard page arrived, not that some element is
        # visible. The element-keyword guard above has already run, so a real
        # element assertion ("cart summary loaded") is never swallowed here.
        return bool(_NOUN_LOADED_RE.fullmatch(lowered))

    @staticmethod
    def _find_element_by_selector(
        selector: str,
        current_url: str | None,
        scraped_data: dict[str, list[dict[str, str]]],
    ) -> dict[str, str] | None:
        """Return the scraped element with *selector*, current page first."""
        wanted = (selector or "").strip()
        if not wanted:
            return None
        page_pools: list[list[dict[str, str]]] = []
        if current_url and current_url in scraped_data:
            page_pools.append(scraped_data[current_url])
        page_pools.extend(elements for url, elements in scraped_data.items() if url != current_url)
        for elements in page_pools:
            for element in elements:
                if str(element.get("selector", "")).strip() == wanted:
                    return element
        return None

    def _element_text_matches_description(self, element: dict[str, Any] | None, description: str) -> bool:
        """True when the element's visible text plausibly names the step."""
        if not element or not description:
            return False
        text = str(element.get("text", "")).strip()
        if not text:
            return False
        try:
            return bool(self.resolver.text_matches_description(text, description))
        except Exception:
            return False

    @staticmethod
    def _element_description_overlap(element: dict[str, Any] | None, description: str) -> int:
        """Count the description's own content words present in the element."""
        if not element or not description:
            return 0
        haystack = " ".join(
            str(element.get(key, "") or "")
            for key in ("text", "aria_label", "accessible_name", "placeholder", "title", "id", "name")
        )
        desc_words = SemanticMatcher.get_words(description, expand_aliases=False)
        haystack_words = SemanticMatcher.get_words(haystack, expand_aliases=False)
        return len(desc_words & haystack_words)

    @staticmethod
    def _inactive_step_control(element: dict[str, Any]) -> bool:
        """True when a recorded-hidden target is a later step of a multi-step SPA.

        B-054/B-055 keep a hidden SPA later-step field in the candidate pool
        because the earlier steps reveal it. The emit-time hidden refusal
        (t-1929) only knows the scrape's page state, so it refused every such
        target on lv_insurance and skipped all 10 tests. A hidden element that
        carries a content-section heading, is not inside a modal/overlay, and
        is not visible only because its step section is inactive is a real
        later-step target: emit the action so the test reaches its own honest
        outcome. A hidden field with no heading or inside a modal/overlay keeps
        the refusal.
        """
        if element.get("is_visible") is not False:
            return False
        if element.get("in_modal") is not False:
            return False
        if element.get("in_overlay") is not False:
            return False
        return bool(str(element.get("heading", "") or "").strip())

    def _build_scoped_pages(
        self,
        current_url: str | None,
        scraped_data: dict[str, list[dict[str, str]]],
        *,
        verified: bool = True,
    ) -> dict[str, list[dict[str, str]]]:
        """Return a page mapping scoped to the current journey URL when available.

        AI-052 contract: returns ``{}`` when ``current_url`` is not a verified
        (scraped) page — callers decide the fallback. Trail-driven callers
        (``strict_scope=True``) treat ``{}`` as honest-skip, never as licence to
        search every page.

        B-055: ``verified`` is True only for a trail-observed page. When it is
        False ``current_url`` is merely the journey's default starting page, so
        scoping to it pins every later step to the start page. Return ``{}``
        instead and let the caller search the journey's scraped pages.
        """
        if verified and current_url and current_url in scraped_data:
            return {current_url: scraped_data[current_url]}
        return {}

    @staticmethod
    def _emitted_navigation_target(
        matched_element: dict[str, str],
        current_url: str | None,
    ) -> str | None:
        """Return the real-href navigation target of an emitted CLICK (AI-052).

        Evidence only: the element's own ``href``. Returns ``None`` for
        non-navigation elements (plain buttons, fragments, javascript:), and
        for hrefs that resolve back to the current page.
        """
        href = str(matched_element.get("href", "")).strip()
        if not href or href.startswith(("#", "javascript", "mailto", "tel")):
            return None
        if href.startswith(("http://", "https://")):
            target = href
        elif current_url:
            target = urljoin(current_url, href)
        else:
            return None
        if normalize_url(target.rstrip("/#")) == normalize_url((current_url or "").rstrip("/#")):
            return None
        return target

    @staticmethod
    def _trail_step_scope_url(
        obs: ObservedStep | None,
        canon: Any,
        last_verified_url: str | None,
    ) -> str | None:
        """Return the page a placeholder should resolve against (AI-052 three states).

        ``canon`` maps a raw URL to its actual scraped_data key (or None) —
        trail URLs come from page.url and may differ cosmetically (trailing
        slashes) from the normalised scrape keys.

        - **verified** — the observed step ran on a page we have DOM for →
          scope to it. An action runs on its FROM-page, never its landing page.
        - **step 0** — ``from_url`` is "" by construction; use the landing
          (to_url) page instead.
        - **evidenced / unknown** — no scraped DOM for this step's page → stay
          honest on the last verified page (caller skips if unresolvable there).
        """
        if obs is not None:
            if obs.from_url:
                actual = canon(obs.from_url)
                if actual:
                    return actual
            elif obs.to_url:
                # Step 0: no from-page recorded — the landing page is where
                # this action runs.
                actual = canon(obs.to_url)
                if actual:
                    return actual
        return last_verified_url

    @staticmethod
    def _observed_page(obs: Any, canon: Any) -> str | None:
        """Return the page the trail actually observed for this step, if any.

        ``None`` means NOTHING was observed (no trail step, or a step with no
        ``to_url``). That is the only shape that keeps the arrival skip; an
        observed page that differs from the candidate is an honest failure
        (t-0929).
        """
        if obs is None:
            return None
        to_url = str(getattr(obs, "to_url", "") or "").strip()
        if not to_url:
            return None
        return str(canon(to_url) or to_url)

    @staticmethod
    def _trail_step_label(obs: Any) -> str:
        """Serialise the observed trail step the candidate was checked against."""
        return (
            f"index={getattr(obs, 'index', '')}; "
            f"action={getattr(obs, 'action', '')}; "
            f"description={getattr(obs, 'description', '')!r}; "
            f"from_url={getattr(obs, 'from_url', '')!r}; "
            f"to_url={getattr(obs, 'to_url', '')!r}; "
            f"navigated={bool(getattr(obs, 'navigated', False))}; "
            f"timestamp={float(getattr(obs, 'timestamp', 0.0) or 0.0)}"
        )

    def _page_expectation_value(
        self,
        candidate: str,
        obs: Any,
        producer: str,
        description: str,
        *,
        reason: str = "",
        diverged_from_observation: bool = False,
        query_rule: str = "",
        query_reason: str = "",
    ) -> str:
        """Build the emitted page-arrival check.

        t-0929: the assertion itself stays a LITERAL
        ``expect(page).to_have_url("<candidate>")`` line so golden_validator
        gate 1 can read it (``golden_validator.py:58-60``). The observed page is
        named in the comment, the evidence record and the producer/step data,
        and Playwright's own failure message names the expected and received
        pages. The candidate is NEVER rewritten to the observation.
        """
        if obs is None:
            # No trail at all: keep the legacy shape exactly as before.
            return f'expect(page).to_have_url("{candidate}")'
        observed_url = str(getattr(obs, "to_url", "") or "")
        trail_step = self._trail_step_label(obs)
        if diverged_from_observation:
            comment = f"# HONEST FAILURE: expected {candidate!r}, browser observed on {observed_url!r}"
        else:
            comment = f"# Page arrival check: expected {candidate!r}, browser observed on {observed_url!r}"
        record = (
            "evidence_tracker.record_page_expectation("
            f"expected_url={candidate!r}, observed_url={observed_url!r}, "
            f"trail_step={trail_step!r}, producer={producer!r}, "
            f"description={description!r}, reason={reason!r}, "
            f"query_rule={query_rule!r}, query_reason={query_reason!r})"
        )
        return "\n".join([comment, record, f'expect(page).to_have_url("{candidate}")'])

    @staticmethod
    def _arrival_refusal(
        description: str,
        last_interaction: dict[str, Any] | None,
        obs: Any,
        canon: Any,
        resolved_url: str | None = None,
    ) -> str | None:
        """Why a page-state ARRIVAL must not be asserted, or ``None`` if it may.

        t-0890 (owner's rule, 2026-10-24). An arrival assertion answers "the test
        got to this page". It may only be written when the run established that:
        the trail must show the step AFTER the last interaction on a page
        different from the one the interaction ran on. Otherwise the assertion
        would name the page the browser never left - a claim the run never
        established, the same class of error as a guessed address.

        Returns the reason (a short phrase naming exactly what was missing), or
        ``None`` when the arrival is evidenced and may be asserted.

        The reason is not itself the outcome. The caller decides the shape
        (t-0929): a refusal with NO observation keeps the skip; a refusal with
        an observation becomes an honest failing assertion. Either way the
        reason NAMES a failed interaction (``that step failed: ...``) so it
        stays visible instead of being swallowed.

        Scope: TRAIL journeys only (the caller passes ``obs`` from a real trail).
        A journey with no observed trail at all is a different contract - its
        page-state assertions come from keyword resolution and are already
        checked at run time by the page-mismatch record - so this rule leaves it
        alone rather than turning its assertions into skips wholesale.
        """
        # The page the trail observed for THIS step is the only arrival a test may
        # name. It comes from the observation itself (not the scrape inventory):
        # a URL the browser was really on is evidence even if it was never scraped.
        observed: str | None = PlaceholderOrchestrator._observed_page(obs, canon)

        if last_interaction is None:
            # Nothing has interacted yet, so no navigation we emitted and no click
            # can account for the browser being anywhere but the page the trail
            # observed. Naming any other page is still a claim the run never
            # established - the first-step hole (t-0903).
            if observed is None:
                return f"the browser's page was never recorded for '{description}'"
            if resolved_url and not _same_page(resolved_url, observed):
                return (
                    f"'{normalize_url(resolved_url)}' is not the page the browser was observed on "
                    f"('{normalize_url(observed)}'), and nothing has navigated yet in this test"
                )
            return None

        interaction = str(last_interaction.get("description") or "the step")
        page = str(last_interaction.get("page") or "").strip()
        error = str(last_interaction.get("error") or "").strip()

        landing = observed

        if landing is None:
            reason = f"no observed landing after '{interaction}' - the browser's next page was never recorded"
        elif page and _same_page(landing, page):
            reason = f"the browser was not seen leaving '{page}' after '{interaction}'"
        else:
            if resolved_url and not _same_page(resolved_url, landing):
                reason = (
                    f"'{normalize_url(resolved_url)}' is not the page the browser was observed on "
                    f"('{normalize_url(landing)}') after '{interaction}'"
                )
                if error:
                    reason += f" (that step failed: {error})"
                return reason
            return None

        if error:
            # Keep the failure in the reason: a skip that hides a broken click
            # would be worse than the wrong assertion it replaces.
            reason += f" (that step failed: {error})"
        return reason

    #: t-1240: the three outcomes of a check the tool cannot verify, in the
    #: owner's words. Page arrivals already split this way (t-0929).
    LANDING_NO_EVIDENCE = "no_evidence"
    LANDING_INTERFERENCE = "interference"
    LANDING_WRONG_ANSWER = "wrong_answer"

    #: t-1240: the emitted form of each outcome. A skip is counted out loud by
    #: the eval harness; a fail names what went wrong in plain words.
    LANDING_OUTCOMES = {
        LANDING_NO_EVIDENCE: 'pytest.skip("check not run: {reason}")',
        LANDING_INTERFERENCE: 'pytest.fail("check failed: {reason}")',
        LANDING_WRONG_ANSWER: 'pytest.fail("check failed: {reason}")',
    }

    @classmethod
    def _landing_outcome_value(cls, kind: str, reason: str) -> str:
        """Render one landing outcome as the line the generated test carries."""
        return cls.LANDING_OUTCOMES[kind].format(reason=reason.replace('"', "'"))

    @staticmethod
    def _mark_landing_overlays(
        landing_dom: list[dict[str, Any]],
        before_click_dom: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Decide which overlay containers in a landing look are obstacles (t-1251).

        d-0112 marked every element inside ``#cartModal`` / ``.modal`` /
        ``[role='dialog']`` the same as one inside a cookie banner, so the
        confirmation a click had just opened was demoted behind comparable page
        content. What tells them apart is not a class name - it is what the click
        did, and the page before the click can say it:

        - a DIALOG container that the page already had before the click was there
          on its own: an obstacle, and its content stays demoted;
        - a DIALOG container that only the look has was opened by the click: that
          is the confirmation the criterion names, so ``in_overlay`` becomes
          False (content);
        - a BANNER (consent/cookie/promo) is an obstacle either way - a journey
          never opens one on purpose;
        - no evidence either way (no container key, or no before-click DOM to
          compare with, or a marker the probe could not evaluate) leaves the
          class-list verdict standing, which is the conservative answer.

        The trail has already decided that this look IS the landing (the click
        stayed on the address, ``ObservedStep.landing_checked``); the DOM then
        decides which container is new. Nothing here guesses from text.
        """
        before = {
            str(element.get("overlay_container") or "")
            for element in before_click_dom
            if element.get("overlay_container")
        }
        for element in landing_dom:
            if element.get("in_overlay") is not True:
                continue
            if str(element.get("overlay_kind") or "") != "dialog":
                continue  # a banner keeps its demotion
            key = str(element.get("overlay_container") or "")
            if not key or not before_click_dom:
                # No container key to compare, or no earlier page to compare with:
                # the class-list answer stands (conservative).
                continue
            if key not in before:
                element["in_overlay"] = False  # the click opened it
                element["overlay_opened_by_click"] = True
        return landing_dom

    @staticmethod
    def _assert_landing_refusal(da: dict[str, Any], cursor: str) -> tuple[str, str] | None:
        """Why an element ASSERT after a click must be refused, or ``None``.

        t-1222. An ASSERT that follows a click asks whether the target exists on
        the page the click PRODUCED. The observed trail names that page for the
        click (``ObservedStep.to_url``) and the scraper captured its DOM when the
        URL changed. When the trail named no landing - no observation for the
        step, a failed step, or a route we already diverged from - there is no
        page to check against, and the nearest element of the pre-click DOM would
        be a green on a step that never happened. So the caller refuses.

        t-1225: only a CLICK reaches here. A FILL does not navigate, so it makes
        no landing claim, and an ASSERT with no click before it is not a landing
        claim either - both keep the pre-t-1222 behaviour.

        t-1229: a click that did not change the address still produces a landing -
        the page state the walk looked at right after it. An empty look is refused
        plainly: the page showed nothing the click could have produced.

        t-1240: returns ``(kind, reason)`` - the classification BESIDE the reason,
        so the caller decides skip or fail instead of treating every refusal as
        "no evidence":
          - ``no_evidence``: the walk never recorded a page to check against;
          - ``interference``: something on the page blocked the click that should
            have produced it (an overlay that would not close);
          - ``wrong_answer``: the page WAS captured and is not the page the check
            was written for - including the case where the click was seen to stay
            put and the pool is still the DOM from before it, which is the false
            green.
        ``None`` means the assert may be resolved.
        """
        if not da.get("previous_interaction"):
            return None
        step = str(da.get("previous_description") or "the step before it")
        error = str(da.get("previous_click_error") or "").lower()
        # t-1243: the ways a page can get in the way. A pointer interception is
        # the loud one; a visibility timeout, a target outside the viewport, a
        # detached target and pointer-events:none are the quiet ones - they all
        # mean the click could not reach what it aimed at.
        blocked = (
            "intercept",
            "overlay",
            "pop-up",
            "popup",
            "not visible",
            "to be visible",
            "timeout exceeded",
            "outside of the viewport",
            "not in the viewport",
            "detached",
            "not attached",
            "pointer-events",
            "pointer events",
            "element is not stable",
        )
        if error and any(word in error for word in blocked):
            return (
                PlaceholderOrchestrator.LANDING_INTERFERENCE,
                f"something on the page was covering the target when '{step}' ran",
            )
        if da.get("previous_landing_available") is False:
            return (
                PlaceholderOrchestrator.LANDING_NO_EVIDENCE,
                f"the walk that produced this test does not look at the page after a click, "
                f"so there was nothing to check against after '{step}'",
            )
        landing_dom = da.get("previous_landing_dom")
        if landing_dom is not None:
            if landing_dom:
                return None
            return (
                PlaceholderOrchestrator.LANDING_NO_EVIDENCE,
                f"the walk looked at the page after '{step}' and found nothing to check against",
            )
        # t-1243: this must come BEFORE the "landing is a fact" branch. For a click
        # seen to stay put, the landing it names proves is the page it was already
        # on, so that branch returned "resolved" and the false green survived.
        if da.get("previous_stayed_put"):
            return (
                PlaceholderOrchestrator.LANDING_WRONG_ANSWER,
                f"the click on '{step}' never left the page and the walk recorded nothing after it, "
                "so the check would sit on the page from before the click",
            )
        landing = da.get("previous_landing")
        if landing:
            return None
        named = str(da.get("previous_landing_url") or "").strip()
        if named:
            return (
                PlaceholderOrchestrator.LANDING_NO_EVIDENCE,
                f"the page '{step}' went to was never recorded, so there was nothing to check against",
            )
        return (
            PlaceholderOrchestrator.LANDING_NO_EVIDENCE,
            f"the walk never recorded a page after '{step}', so there was nothing to check against",
        )

    @staticmethod
    def _map_trail_to_placeholders(
        journey: TestJourney,
        trail_steps: list[ObservedStep],
    ) -> dict[tuple[int, str], ObservedStep]:
        """Map skeleton placeholder occurrences to their observed trail steps (AI-052 S3).

        The trail was captured from the SAME journey:
        ``_scrape_journeys_statefully`` flattens placeholders in the same order
        (GOTO→"navigate", CLICK/FILL→same, ASSERT→"scrape"). Exact index
        alignment cannot be assumed though — GOTOs that resolved to no URL
        produced no scraping step, and a trailing "final page state" scrape is
        appended — so placeholders are matched to trail steps by
        ``(action, description)`` with a monotonic cursor. Unmatched
        placeholders get no entry → treated as the "unknown" state.

        The key is the OCCURRENCE - ``(placeholder.line_number, token)``, the
        same key the skip counts use - because a token is only
        ``{{ACTION:description}}``: two "Continue" clicks share it, and a
        token-keyed map gave both of them one observation (t-1208). Each
        occurrence now keeps the trail step the cursor matched to it.
        """
        action_map = {"GOTO": "navigate", "ASSERT": "scrape"}
        mapping: dict[tuple[int, str], ObservedStep] = {}
        cursor = 0
        for step in journey.steps:
            for placeholder in step.placeholders:
                occurrence = (placeholder.line_number, placeholder.token)
                expected_action = action_map.get(placeholder.action, placeholder.action.lower())
                for i in range(cursor, len(trail_steps)):
                    candidate = trail_steps[i]
                    if candidate.action == expected_action and candidate.description == placeholder.description:
                        mapping[occurrence] = candidate
                        cursor = i + 1
                        break
                else:
                    # t-0847: a GOTO whose URL is not in the human's input is
                    # performed by the journey as a click on the hyperlink that
                    # names the destination (the human practice). The trail
                    # records it as a click - the observation still belongs to
                    # this placeholder, and the browser's landing page is the
                    # fact the cursor must follow.
                    if placeholder.action == "GOTO":
                        for i in range(cursor, len(trail_steps)):
                            candidate = trail_steps[i]
                            if candidate.action == "click" and candidate.description == placeholder.description:
                                mapping[occurrence] = candidate
                                cursor = i + 1
                                break
                    # t-0978: a page-state ASSERT after a click that really
                    # navigated has a landing even when the scraper recorded no
                    # separate "scrape" step for it. Fill that landing from the
                    # click, so the trail names the page the browser reached
                    # instead of falling to an honest skip. Only a successful
                    # navigation qualifies; a failed or static click must not
                    # become evidence of an arrival.
                    if placeholder.action == "ASSERT":
                        for i in range(cursor - 1, -1, -1):
                            candidate = trail_steps[i]
                            if candidate.action not in {"click", "navigate"}:
                                continue
                            moved = (
                                candidate.action == "navigate" and (candidate.navigated or not candidate.from_url)
                            ) or (candidate.action == "click" and candidate.navigated)
                            if not moved or candidate.error is not None or not candidate.to_url:
                                # The nearest mover did not move (or failed): an
                                # earlier mover is not evidence for this arrival.
                                break
                            mapping[occurrence] = ObservedStep(
                                index=candidate.index,
                                action="scrape",
                                description=placeholder.description,
                                from_url=candidate.to_url,
                                to_url=candidate.to_url,
                                navigated=False,
                                scraped=bool(candidate.scraped),
                                timestamp=candidate.timestamp,
                            )
                            break
        return mapping

    def _apply_section_scoping(
        self,
        action: str,
        description: str,
        pages_data: dict[str, list[dict[str, str]]],
    ) -> dict[str, list[dict[str, str]]]:
        """Filter each page's elements to the section named in the description.

        Falls back to the full element list when no section hint is found.
        This is a no-op for multi-page sites (each URL has one section).
        The benefit is for eval harness and future SPA support.

        When section scoping narrows the list and the action is interactive
        (CLICK/FILL/SELECT), also applies a hidden-element penalty via
        PlaceholderScorer so that visible candidates within the section
        rank above hidden ones.
        """
        result: dict[str, list[dict[str, str]]] = {}
        for url, elements in pages_data.items():
            scoped, section_name = scope_elements(description, elements)
            result[url] = scoped
            if section_name:
                logger.debug(
                    "Section scoping: '%s' → section '%s' (%d elements)",
                    description,
                    section_name,
                    len(scoped),
                )
        return result

    # ═════════════════════════════════════════════════════════════
    # URL / context helpers
    # ═════════════════════════════════════════════════════════════

    @staticmethod
    def _descriptions_reference_same_element(desc_a: str, desc_b: str) -> bool:
        """Return True when two descriptions likely reference the same element."""
        norm_a = re.sub(r"[_\-]", " ", desc_a).strip().lower()
        norm_b = re.sub(r"[_\-]", " ", desc_b).strip().lower()
        if norm_a in norm_b or norm_b in norm_a:
            return True
        return False

    def _build_excluded_selectors(
        self,
        action: str,
        description: str,
        previous_selector: str | None,
        previous_description: str | None,
        pages_data: dict[str, list[dict[str, str]]],
    ) -> set[str]:
        """Build a set of selectors to exclude for this resolution (B-014).

        For ASSERT: excludes the previous step's selector unless descriptions match.
        For CLICK/FILL: returns empty set.
        """
        if action != "ASSERT" or not previous_selector:
            return set()

        if previous_description and self._descriptions_reference_same_element(previous_description, description):
            return set()

        excluded: set[str] = {previous_selector}
        for elements in pages_data.values():
            for element in elements:
                raw_selector = str(element.get("selector", "")).strip()
                robust = build_robust_locator(element)
                if (robust and robust == previous_selector) or raw_selector == previous_selector:
                    if robust:
                        excluded.add(robust)
                    if raw_selector:
                        excluded.add(raw_selector)

        return excluded

    def _verify_page_context(
        self,
        description: str,
        matched_element: dict[str, str],
        current_url: str | None,
        scraped_data: dict[str, list[dict[str, str]]],
    ) -> str | None:
        """Return the page the resolved element actually lives on (B3 / B-055).

        The normal case is ``current_url``. When the element exists on a
        different scraped page, log the cross-page mismatch and return that
        page — the caller can then move the journey cursor to the fact instead
        of leaving every later step pinned to the start page. ``None`` means the
        page is unknown.
        """
        if current_url is None:
            return None

        current_elements = scraped_data.get(current_url, [])
        element_selector = str(matched_element.get("selector", "")).strip()
        if not element_selector:
            return current_url

        for elem in current_elements:
            if str(elem.get("selector", "")).strip() == element_selector:
                return current_url

        source_url: str | None = None
        for url, elements in scraped_data.items():
            for elem in elements:
                if str(elem.get("selector", "")).strip() == element_selector:
                    source_url = url
                    break
            if source_url:
                break

        if source_url is None:
            return current_url

        logger.warning(
            "Cross-page mismatch: placeholder '%s' resolved to '%s' which exists on '%s' "
            "but current page is '%s'. Element may not be visible at runtime.",
            description,
            element_selector,
            source_url or "unknown",
            current_url,
        )
        return source_url

    def _build_candidate_urls(
        self,
        seed_urls: list[str],
        page_requirements: list[PageRequirement],
        journeys: list[TestJourney],
        user_story: str,
        conditions: str,
    ) -> list[str]:
        """Return the URLs to scrape: the human's own, and nothing else.

        t-0877 (owner's rule, 2026-10-23): the scrape list used to be extended
        with a fixed route vocabulary (/cart.html, /view_cart, /basket,
        /inventory.html, ...) derived from the story's concepts. A page invented
        that way is exactly what the owner banned - "if its not something a real
        user would have then its not accurate testing behaviour". Pages beyond
        the seed are discovered the human way: the journey follows real links
        (t-0847) and the link picker can read the browser's accessible name
        (t-0855), and a page that really loads then counts as known because it
        was scraped.

        ``page_requirements``, ``journeys``, ``user_story`` and ``conditions``
        are kept in the signature because the caller passes them and future
        discovery hooks read them; none of them may create a URL here.
        """
        return list(dict.fromkeys(seed_urls))

    # ═════════════════════════════════════════════════════════════
    # Page selection
    # ═════════════════════════════════════════════════════════════

    def _select_initial_page_url(
        self,
        journey: TestJourney,
        page_requirements: list[PageRequirement],
        seed_urls: list[str],
        scraped_data: dict[str, list[dict[str, str]]],
        skeleton_lines: list[str] | None = None,
    ) -> str | None:
        """Choose the starting page for one test journey."""
        journey_start_url = self._extract_journey_start_url(journey, skeleton_lines or [])
        if journey_start_url and journey_start_url in scraped_data:
            return journey_start_url

        if journey.steps:
            first_step = journey.steps[0]
            for placeholder in first_step.placeholders:
                if placeholder.action in {"GOTO", "URL"}:
                    # The first step has no page behind it yet: the page the
                    # browser is on is the human's seed. Read that page's links
                    # first; if the GOTO is not a link there, the normal start
                    # page selection below still names the entry page.
                    seed = seed_urls[0] if seed_urls else None
                    resolved_url = self.resolver.resolve_url_from_links(
                        placeholder.description,
                        seed,
                        scraped_data,
                    )
                    if resolved_url:
                        return resolved_url
                    break

        return self._select_fallback_page_url(page_requirements, seed_urls, scraped_data)

    @staticmethod
    def _extract_journey_start_url(journey: TestJourney, skeleton_lines: list[str]) -> str | None:
        """Return a per-journey starting URL marker inserted during fragment combine."""
        if not skeleton_lines:
            return None

        marker_prefix = "# JOURNEY_START_URL:"
        scan_index = max(0, journey.start_line - 2)

        while scan_index >= 0:
            stripped = skeleton_lines[scan_index].strip()
            if not stripped:
                break
            if stripped.startswith(marker_prefix):
                return stripped.split(":", 1)[1].strip()
            scan_index -= 1

        return None

    def _page_requirements_to_pages(
        self,
        page_requirements: list[PageRequirement],
        scraped_data: dict[str, list[dict[str, str]]],
    ) -> dict[str, list[dict[str, str]]] | None:
        """Return scraped data filtered to pages declared in PAGES_NEEDED keywords."""
        if not page_requirements or not scraped_data:
            return None

        filtered: dict[str, list[dict[str, str]]] = {}
        for requirement in page_requirements:
            resolved_url = self.url_resolver.resolve(requirement.keyword)
            if resolved_url and resolved_url in scraped_data:
                filtered[resolved_url] = scraped_data[resolved_url]

        return filtered if filtered else None

    def _select_fallback_page_url(
        self,
        page_requirements: list[PageRequirement],
        seed_urls: list[str],
        scraped_data: dict[str, list[dict[str, str]]],
    ) -> str | None:
        """Return the default page URL to use when no journey-specific page is known."""
        for seed_url in seed_urls:
            if seed_url in scraped_data:
                return seed_url

        for requirement in page_requirements:
            resolved_url = self.url_resolver.resolve(requirement.keyword)
            if resolved_url and resolved_url in scraped_data:
                return resolved_url

        return next(iter(scraped_data), None)

    # ═════════════════════════════════════════════════════════════
    # Utility
    # ═════════════════════════════════════════════════════════════

    @staticmethod
    def _extract_fill_text(line: str) -> str | None:
        """Extract the second argument from an evidence_tracker.fill() call."""
        match = re.search(r"fill\(.+?,\s*['\"](.+?)['\"]\)", line)
        if match:
            return match.group(1)
        return None

    @staticmethod
    def _all_placeholder_uses(code: str) -> list:
        """Parse all placeholder uses from code (delegate to SkeletonParser)."""
        from src.skeleton_parser import SkeletonParser

        parser = SkeletonParser()
        return parser.parse_placeholder_uses(code)

    @staticmethod
    def _find_journey_for_line(
        line_number: int,
        journeys: list[TestJourney],
    ) -> str | None:
        """Return the test_name of the journey that contains the given line number."""
        for journey in journeys:
            if journey.start_line <= line_number <= journey.end_line:
                return journey.test_name
        return None

    @staticmethod
    def _get_duplicate_selectors(scraped_data: dict[str, list[dict[str, str]]]) -> set[str]:
        """Return selectors that appear more than once across scraped pages."""
        selector_counts: dict[str, int] = {}

        for elements in scraped_data.values():
            for element in elements:
                selector = str(element.get("selector", "")).strip()
                if not selector:
                    continue
                selector_counts[selector] = selector_counts.get(selector, 0) + 1

        return {selector for selector, count in selector_counts.items() if count > 1}

    # ═════════════════════════════════════════════════════════════
    # Backward-compat wrappers (delegate to extracted modules)
    # ═════════════════════════════════════════════════════════════

    # Role mapping wrappers
    def _normalise_element_text(self, element: dict[str, str]) -> str:
        return normalise_element_text(element)

    def _get_effective_role(self, element: dict[str, str]) -> str:
        return get_effective_role(element)

    def _is_display_role(self, element: dict[str, str]) -> bool:
        return is_display_role(element)

    # Element matcher wrappers
    def _pass1_assert_text_match(
        self, action: str, description: str, pages_data: dict[str, list[dict[str, str]]]
    ) -> dict[str, str] | None:
        return self._element_matcher.pass1_assert_text_match(action, description, pages_data)

    def _pass2_structural_match(
        self, action: str, description: str, pages_data: dict[str, list[dict[str, str]]]
    ) -> dict[str, str] | None:
        return self._element_matcher.pass2_structural_match(action, description, pages_data)

    # POM helper wrappers
    def _build_pom_url_map(self, page_objects: list[GeneratedPageObject]) -> dict[str, GeneratedPageObject]:
        return build_pom_url_map(page_objects)

    def _build_pom_imports(self, page_objects: list[GeneratedPageObject]) -> list[str]:
        return build_pom_imports(page_objects)

    def _build_pom_instantiation(
        self, page_objects: list[GeneratedPageObject], *, use_evidence_tracker: bool = True
    ) -> list[str]:
        return build_pom_instantiation(page_objects, use_evidence_tracker=use_evidence_tracker)

    def _get_pom_instance_name(self, url: str | None, page_objects: list[GeneratedPageObject]) -> str | None:
        return get_pom_instance_name(url, page_objects)

    def _get_pom_method_call(
        self,
        action: str,
        description: str,
        resolved_selector: str,
        pom_instance_name: str,
        fill_value: str = "",
        must_move: bool = False,
    ) -> str | None:
        if not self._pom_mode:
            return None
        return get_pom_method_call(
            action,
            description,
            resolved_selector,
            pom_instance_name,
            fill_value,
            must_move=must_move,
        )
