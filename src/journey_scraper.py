"""Journey-aware scraper that follows user interactions step-by-step.

This module scrapes pages by following a user journey (navigate → interact → scrape),
similar to how Playwright's recorder works. It ensures that dynamic elements
(e.g., "Proceed To Checkout" button on a cart page) are visible before scraping.

Key difference from static scraping:
- Static: visits URLs directly, may miss elements that only appear after interaction
- Journey-aware: follows the user's interaction path, ensuring elements are present

Data models (JourneyStep, ScrapedStep, CredentialProfile, JourneyResult) have been
moved to ``src/journey_models.py``. The authenticated journey executor
(``execute_journey``) has been moved to ``src/journey_executor.py``.
CartSeedingScraper has been moved to ``src/cart_seeding_scraper.py``.
Enrichment helpers to ``src/journey_enrichment.py``.
Re-exports are provided below for backward compatibility.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from playwright.sync_api import sync_playwright

from src.accessibility_enricher import AccessibilityEnricher
from src.browser_utils import CONSENT_MODE_AUTO_DISMISS, normalize_consent_mode
from src.form_login_utils import attempt_login
from src.journey_enrichment import (
    capture_a11y_snapshot_sync,
    capture_element_visibility_sync,
)
from src.journey_executor import execute_journey  # noqa: F401
from src.journey_models import (
    CredentialProfile,
    JourneyResult,
    JourneyStep,
    ObservedStep,
    ObservedTrail,
    ScrapedStep,
    substitute_templates,
)
from src.locator_builder import build_robust_locator
from src.placeholder_resolver import PlaceholderResolver
from src.placeholder_scorers import PlaceholderScorer
from src.scraper import PageScraper
from src.semantic_matcher import SemanticMatcher
from src.url_guard import UrlGuard

logger = logging.getLogger(__name__)

# Legacy alias — old test files import _substitute_templates
_substitute_templates = substitute_templates  # noqa: PLW1508

__all__ = [
    "CredentialProfile",
    "JourneyResult",
    "JourneyScraper",
    "JourneyStep",
    "ObservedStep",
    "ObservedTrail",
    "ScrapedStep",
    "execute_journey",
]

# ─── Legacy private aliases (internal callers may reference the old names) ───
_capture_element_visibility_sync = capture_element_visibility_sync  # noqa: PLW1508
_capture_a11y_snapshot_sync = capture_a11y_snapshot_sync  # noqa: PLW1508


class JourneyScraper:
    """Scrape pages by following a user journey step-by-step.

    This scraper simulates a real user's interaction path:
    1. Navigate to a page
    2. Interact with elements (click, fill)
    3. Navigate to the next page
    4. Scrape elements at each stage

    This ensures that dynamic elements (e.g., cart items, checkout buttons)
    are present in the DOM before scraping.

    Example usage:
        scraper = JourneyScraper(starting_url="https://example.com")
        steps = [
            JourneyStep(action="navigate", url="https://example.com/products"),
            JourneyStep(action="click", selector="[data-product-id]:visible", description="select product"),
            JourneyStep(action="click", selector='button:has-text("Add to cart")', description="add to cart"),
            JourneyStep(action="navigate", url="https://example.com/view_cart"),
            JourneyStep(action="scrape"),  # Cart page now has checkout button
        ]
        results = await scraper.scrape_journey(steps)
    """

    def __init__(
        self,
        starting_url: str,
        *,
        timeout_ms: int = 30_000,
        max_retries: int = 2,
        base_backoff_ms: int = 1000,
        headless: bool = True,
        credential_profile: CredentialProfile | None = None,
        consent_mode: str = "auto-dismiss",
    ) -> None:
        self.starting_url = starting_url.strip()
        self.timeout_ms = timeout_ms
        self.max_retries = max_retries
        self.base_backoff_ms = base_backoff_ms
        self.headless = headless
        self._credential_profile = credential_profile
        self._consent_mode = normalize_consent_mode(consent_mode)
        self._html_scraper = PageScraper(timeout_ms=timeout_ms, consent_mode=self._consent_mode)
        self._resolver = PlaceholderResolver()
        # Stores URL → elements mapping after scraping completes.
        # Populated by _scrape_journey_via_subprocess and _scrape_journey_sync.
        self._captured_pages: dict[str, list[dict[str, Any]]] = {}
        # Context log for tracking locator failures and skipped steps.
        self._context_log: list[dict[str, Any]] = []
        # AI-052: typed observed transition trail — factual page.url records,
        # captured by _scrape_journey_sync and read via get_observed_trail().
        self._observed_trail: ObservedTrail = ObservedTrail()

    def _debug(self, message: str) -> None:
        """Print debug message to stderr if logging is enabled."""
        if os.getenv("PIPELINE_DEBUG", "").strip() == "1":
            print(f"[journey_discovery] {message}", flush=True, file=sys.stderr)

    async def scrape_journey(
        self,
        steps: list[JourneyStep],
        *,
        credential_profile: CredentialProfile | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Follow the journey and return scraped elements per URL.

        Uses a subprocess to avoid Windows asyncio nested loop issues
        when running inside Streamlit's threaded context.

        Args:
            steps: The journey steps to follow.

        Returns:
            Dictionary mapping URL → list of scraped elements.
            Elements from later steps may overwrite earlier elements for the same URL.
        """
        cleaned = [s for s in steps if s and s.action in ("navigate", "click", "fill", "wait", "scrape", "capture")]
        if not cleaned:
            # B-055: an empty step list yields no pages and no trail. Never drop
            # that in silence - the caller then resolves against the start page.
            logger.warning(
                "B-055: journey has no scrapeable steps [%s] - no pages or trail captured",
                ", ".join(f"{s.action}:{s.description}" for s in steps) or "empty",
            )
            return {}

        # Use the credential_profile passed at call-site, or fall back to instance-level
        effective_profile = credential_profile or self._credential_profile
        return await asyncio.to_thread(self._scrape_journey_via_subprocess, cleaned, effective_profile)

    #: B-055: a journey scrape that returns nothing silently loses the journey's
    #: pages and its trail. Two attempts, then a loud warning.
    _SCRAPE_ATTEMPTS = 2

    def _scrape_journey_via_subprocess(
        self,
        steps: list[JourneyStep],
        credential_profile: CredentialProfile | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Run the sync Playwright journey in a clean subprocess (avoids Windows nested loop issues)."""
        import subprocess

        # Serialize steps to JSON for subprocess
        steps_data = [
            {
                "action": s.action,
                "url": s.url,
                "selector": s.selector,
                "text": s.text,
                "description": s.description,
                "timeout_ms": s.timeout_ms,
            }
            for s in steps
        ]
        payload = {
            "starting_url": self.starting_url,
            "timeout_ms": self.timeout_ms,
            "max_retries": self.max_retries,
            "base_backoff_ms": self.base_backoff_ms,
            "headless": self.headless,
            "steps": steps_data,
            "credential_profile": asdict(credential_profile) if credential_profile else None,
            "consent_mode": self._consent_mode,
        }
        subprocess_path = str(Path(__file__).resolve())
        # Run the subprocess against THIS checkout. A script under src/ puts
        # src/ (not the repo root) on sys.path[0], so without an explicit
        # PYTHONPATH the child would import `src` from whichever checkout the
        # active venv was installed from (main vs. a branch/worktree).
        checkout_root = str(Path(__file__).resolve().parent.parent)
        child_env = dict(os.environ)
        child_env["PYTHONPATH"] = checkout_root + os.pathsep + child_env.get("PYTHONPATH", "")
        timeout_s = max(120, int(self.timeout_ms / 1000) * max(1, len(steps)))
        step_summary = ", ".join(f"{s.action}:{s.description}" for s in steps)

        # B-055: this subprocess is the ONLY source of the journey's pages and
        # its observed trail. A silent empty return leaves every later step to
        # resolve against the story's start page (the wrong-page bug). Retry
        # once, and warn loudly when the data is still lost.
        data: dict[str, Any] | None = None
        for attempt in range(1, self._SCRAPE_ATTEMPTS + 1):
            completed = subprocess.run(
                [sys.executable, subprocess_path, "--journey-scrape"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                check=False,
                env=child_env,
                timeout=timeout_s,
            )

            # Surface subprocess stderr for real-time debugging
            if completed.stderr:
                print(completed.stderr, flush=True, file=sys.stderr)

            if completed.returncode != 0:
                logger.warning(
                    "B-055: journey scrape subprocess exited %s on attempt %d/%d [%s]; stderr tail: %s",
                    completed.returncode,
                    attempt,
                    self._SCRAPE_ATTEMPTS,
                    step_summary,
                    (completed.stderr or "")[-500:],
                )
                continue

            try:
                parsed = json.loads(completed.stdout or "{}")
            except json.JSONDecodeError:
                logger.warning(
                    "B-055: journey scrape stdout was not JSON on attempt %d/%d [%s]; stdout head: %s",
                    attempt,
                    self._SCRAPE_ATTEMPTS,
                    step_summary,
                    (completed.stdout or "")[:500],
                )
                continue

            if not isinstance(parsed, dict):
                logger.warning(
                    "B-055: journey scrape payload was %s, not a mapping, on attempt %d/%d [%s]",
                    type(parsed).__name__,
                    attempt,
                    self._SCRAPE_ATTEMPTS,
                    step_summary,
                )
                continue

            data = parsed
            break

        if data is None:
            logger.warning(
                "B-055: journey scrape produced no pages or trail after %d attempt(s) [%s] - "
                "steps on this journey may resolve against the wrong page",
                self._SCRAPE_ATTEMPTS,
                step_summary,
            )
            return {}

        output: dict[str, list[dict[str, Any]]] = {}
        trail_steps: list[ObservedStep] = []
        for key, value in data.items():
            if key == "__trail__":
                if isinstance(value, dict):
                    trail_steps = [ObservedStep(**s) for s in value.get("steps", []) if isinstance(s, dict)]
                continue
            output[key] = value if isinstance(value, list) else []
        self._captured_pages = output
        self._observed_trail = ObservedTrail(steps=trail_steps)
        return output

    def _scrape_journey_sync(
        self,
        steps: list[JourneyStep],
        *,
        _observed_trail_out: list[ObservedStep] | None = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Synchronous journey scraping logic (for subprocess entry point).

        AI-052: every step appends a factual :class:`ObservedStep` (from/to
        URLs read from ``page.url``) to the trail. Steps are recorded in
        index order — the first attempt's record is the one kept; later
        retries update the same record in place.
        """
        output: dict[str, list[dict[str, Any]]] = {}
        current_url: str | None = None
        trail_steps: list[ObservedStep] = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=self.headless)
            context = browser.new_context()
            page = context.new_page()
            page.set_default_timeout(self.timeout_ms)

            # SSRF guard: re-check every request (redirects + sub-resources)
            # at request time so a page can never pull the browser onto an
            # internal/metadata address.
            guard = UrlGuard()
            page.on("request", guard.request_handler())

            try:
                # Start at the starting URL to establish session
                if self.starting_url:
                    current_url = self.starting_url
                    # SSRF guard: refuse an internal/metadata starting URL up-front.
                    # (skipped under unit tests — see tests/test_journey_observed_trail.py)
                    if not getattr(self, "_url_guard_patched", False):
                        guard.validate(self.starting_url)
                    self._debug(f"Navigating to starting URL: {self.starting_url}")
                    page.goto(self.starting_url, wait_until="networkidle", timeout=self.timeout_ms)
                    self._dismiss_consent_overlays(page)
                    if self._consent_mode == CONSENT_MODE_AUTO_DISMISS:
                        self._dismiss_modals(page)
                    # Auth-gated sites (saucedemo) redirect to a login page; log in
                    # with the profile so the journey can reach products/cart pages.
                    if self._credential_profile:
                        attempt_login(page, self._credential_profile)
                        page.wait_for_timeout(500)
                    # Scrape the starting page so elements are available for placeholder resolution.
                    elements = self._scrape_current_page(page, current_url, context)
                    output[current_url] = elements

                for step_index, step in enumerate(steps):
                    last_error: Exception | None = None
                    # t-1229: what the click saw right after it ran (None = no look).
                    click_landing: list[dict[str, Any]] | None = None
                    self._debug(f"Step {step_index + 1}/{len(steps)}: {step.action} '{step.description}'")

                    # AI-052: begin recording this step's observed transition.
                    observed = ObservedStep(
                        index=step_index,
                        action=step.action,
                        description=step.description or "",
                        from_url=current_url or "",
                        timestamp=time.time(),
                    )
                    trail_steps.append(observed)

                    for attempt in range(1, self.max_retries + 1):
                        try:
                            if step.action == "navigate" and step.url:
                                current_url = self._navigate_to(page, step.url, step.timeout_ms)

                            elif step.action == "click":
                                self._dismiss_consent_overlays(page)
                                if self._consent_mode == CONSENT_MODE_AUTO_DISMISS:
                                    self._dismiss_modals(page)

                                selector = step.selector
                                if not selector and step.description and step.prefer_link:
                                    # t-0847: a navigation whose URL is not in the
                                    # human's input is performed the way a human
                                    # performs it - by clicking the HYPERLINK that
                                    # names the destination. Only an anchor counts:
                                    # a button with the same words is a different
                                    # action ("add to cart" is not "the cart page").
                                    selector = self._discover_link_selector(page, step.description)
                                    if selector is None:
                                        self._context_log.append(
                                            {
                                                "event": "step_skipped",
                                                "step": step_index,
                                                "reason": "no_link_named_the_destination",
                                                "action": step.action,
                                                "description": step.description,
                                                "page_url": page.url,
                                            }
                                        )
                                        observed.error = "no_link_named_the_destination"
                                elif not selector and step.description:
                                    selector = self._discover_selector(page, step.action, step.description)
                                    if selector is None:
                                        selector = self._discover_selector_relaxed(page, step.action, step.description)
                                        if selector is not None:
                                            self._context_log.append(
                                                {
                                                    "event": "locator_relaxed_fallback",
                                                    "step": step_index,
                                                    "action": step.action,
                                                    "description": step.description,
                                                    "selector": selector,
                                                }
                                            )
                                        else:
                                            self._context_log.append(
                                                {
                                                    "event": "step_skipped",
                                                    "step": step_index,
                                                    "reason": "locator_not_found_even_relaxed",
                                                    "action": step.action,
                                                    "description": step.description,
                                                    "page_url": page.url,
                                                }
                                            )
                                            # AI-052: the trail is the typed record of this
                                            # observed outcome — mark the step as failed so the
                                            # resolver can distinguish "journey did not reach it".
                                            observed.error = "locator_not_found_even_relaxed"
                                            # B-015 / Phase 1d, AI-052 S4: when a CLICK
                                            # description can't find a matching element,
                                            # navigate only to an ALREADY-DISCOVERED page
                                            # whose URL matches the description. No URL
                                            # fabrication, no HEAD probes: if no discovered
                                            # page matches, the step is honestly skipped.
                                            inferred_url = self._match_discovered_url(
                                                step.description, known_urls=list(output.keys())
                                            )
                                            if inferred_url:
                                                self._debug(
                                                    f"Navigating to discovered URL '{inferred_url}' "
                                                    f"for unfound click '{step.description}'"
                                                )
                                                self._context_log.append(
                                                    {
                                                        "event": "url_inference_fallback",
                                                        "step": step_index,
                                                        "description": step.description,
                                                        "inferred_url": inferred_url,
                                                        "page_url": page.url,
                                                    }
                                                )
                                                current_url = self._navigate_to(page, inferred_url, step.timeout_ms)
                                                # Auto-scrape after discovered-URL navigation so the
                                                # destination page's elements are captured for
                                                # subsequent resolution.
                                                if current_url:
                                                    elements = self._scrape_current_page(page, current_url, context)
                                if selector:
                                    observed.selector_used = selector
                                    click_landing = self._click_selector(
                                        page,
                                        selector,
                                        step.timeout_ms,
                                        capture_landing=True,
                                        landing_context=context,
                                    )

                            elif step.action == "fill":
                                selector = step.selector
                                if not selector and step.description:
                                    selector = self._discover_selector(page, step.action, step.description)
                                    if selector is None:
                                        selector = self._discover_selector_relaxed(page, step.action, step.description)
                                        if selector is not None:
                                            self._context_log.append(
                                                {
                                                    "event": "locator_relaxed_fallback",
                                                    "step": step_index,
                                                    "action": step.action,
                                                    "description": step.description,
                                                    "selector": selector,
                                                }
                                            )
                                        else:
                                            self._context_log.append(
                                                {
                                                    "event": "step_skipped",
                                                    "step": step_index,
                                                    "reason": "locator_not_found_even_relaxed",
                                                    "action": step.action,
                                                    "description": step.description,
                                                    "page_url": page.url,
                                                }
                                            )
                                            # B-028: FILL-quantity with no fillable
                                            # input -> click +/- stepper buttons.
                                            if self._try_quantity_stepper_fallback(page, step):
                                                self._context_log.append(
                                                    {
                                                        "event": "quantity_stepper_fallback",
                                                        "step": step_index,
                                                        "description": step.description,
                                                        "value": step.text,
                                                        "page_url": page.url,
                                                    }
                                                )
                                if selector and step.text:
                                    observed.selector_used = selector
                                    self._fill_selector(page, selector, step.text, step.timeout_ms)

                            elif step.action == "wait":
                                wait_time = (
                                    float(step.description)
                                    if step.description and step.description.replace(".", "").isdigit()
                                    else 1.0
                                )
                                page.wait_for_timeout(int(wait_time * 1000))

                            elif step.action == "scrape" and current_url:
                                elements = self._scrape_current_page(page, current_url, context)
                                output[current_url] = elements

                            elif step.action == "capture" and current_url:
                                html = page.content()
                                elements = self._html_scraper._extract_elements_from_html(html, base_url=current_url)  # noqa: SLF001
                                try:
                                    a11y_snapshot = capture_a11y_snapshot_sync(context, page)
                                    if a11y_snapshot is not None:
                                        elements = AccessibilityEnricher.enrich(elements, a11y_snapshot)  # type: ignore[arg-type]
                                except Exception:
                                    pass
                                output[current_url] = elements

                            # Auto-scrape after navigation if no explicit scrape step
                            if step.action == "navigate" and current_url:
                                elements = self._scrape_current_page(page, current_url, context)
                                output[current_url] = elements

                            # Detect URL changes after click actions
                            new_url = page.url
                            if step.action == "click" and new_url != current_url and current_url:
                                self._debug(f"Click caused navigation: {current_url} -> {new_url}")
                                elements = self._scrape_current_page(page, new_url, context)
                                output[new_url] = elements
                            elif (
                                click_landing is not None
                                and step.action == "click"
                                and current_url
                                and new_url == current_url
                            ):
                                # t-1229: a click that did not move the browser can
                                # still change what the page SHOWS (a modal, a cart
                                # drawer, a panel). The look was taken by the click
                                # itself, before the overlay was dismissed; record it
                                # as this step's landing, so the assert written after
                                # the click resolves against what the click produced -
                                # never the DOM captured before it.
                                observed.landing_checked = True
                                observed.landing_dom = click_landing
                                self._debug(
                                    f"Same-address click landing recorded: "
                                    f"{len(observed.landing_dom)} element(s) on {current_url}"
                                )

                            # AI-052: record the observed transition (facts only).
                            # selector_used may have been mutated by retries on this
                            # step; the last attempt's value is the one that ran.
                            observed.to_url = new_url
                            observed.navigated = bool(current_url and new_url != current_url)
                            observed.scraped = bool(new_url and new_url in output)

                            current_url = new_url
                            last_error = None
                            break

                        except Exception as e:
                            last_error = e
                            if attempt < self.max_retries:
                                backoff = self.base_backoff_ms * (2 ** (attempt - 1)) + random.uniform(0, 100)
                                time.sleep(backoff / 1000.0)

                    if last_error is not None:
                        observed.error = str(last_error)
                        if os.getenv("PIPELINE_DEBUG", "").strip() == "1":
                            # B-055: stderr, never stdout - the child embeds its
                            # scraped pages and trail as JSON on stdout, and a
                            # debug line there made json.loads fail, silently
                            # dropping the journey.
                            print(
                                f"[journey_scraper] Step {step_index} ({step.description}): {last_error}",
                                flush=True,
                                file=sys.stderr,
                            )

                # AI-052: hand the typed trail out. The subprocess entry passes a
                # list it embeds in the stdout JSON; direct callers get a
                # reference to the internal trail (same objects).
                if _observed_trail_out is not None:
                    trail_steps_out = _observed_trail_out
                    for i, step_record in enumerate(trail_steps):
                        if i < len(trail_steps_out):
                            trail_steps_out[i] = step_record
                        else:
                            trail_steps_out.append(step_record)
                    if len(trail_steps_out) > len(trail_steps):
                        del trail_steps_out[len(trail_steps) :]
                self._observed_trail = ObservedTrail(steps=trail_steps)

            finally:
                context.close()
                browser.close()

        self._captured_pages = output
        return output

    def get_pages_visited(self) -> list[str]:
        """Return unique URLs visited during the journey."""
        return (
            list(dict.fromkeys(url for url in self._captured_pages if url)) if hasattr(self, "_captured_pages") else []
        )

    def get_observed_trail(self) -> ObservedTrail:
        """Return the observed transition trail captured during the last journey (AI-052).

        Each step is a factual record of where the browser actually was
        (from_url/to_url read from ``page.url``). When the journey ran through
        the subprocess path, this trail is the one embedded in the subprocess
        stdout; when no journey has run yet it is empty.

        Invariant: the order of deduped to_urls matches
        :meth:`get_pages_visited` (both derive from the same scrape order).
        """
        return self._observed_trail

    # ─── Diagnostic methods (spec: journey_scraper_silent_failure) ───

    @staticmethod
    def _match_discovered_url(description: str, known_urls: list[str]) -> str | None:
        """Return an ALREADY-DISCOVERED page URL matching a description (AI-052 S4).

        Evidence-only replacement for the deleted ``_infer_url_from_description``:
        candidates come exclusively from pages the journey has actually scraped.
        No path fabrication, no HEAD probes, no cross-host guesses — if no
        discovered page's URL matches the description keywords, return None and
        let the caller record ``step_skipped``.
        """
        from urllib.parse import urlparse

        desc_lower = description.lower()
        desc_words = set(re.findall(r"[a-z0-9]+", desc_lower))
        best: tuple[int, str] | None = None
        for url in known_urls:
            parsed = urlparse(url)
            path = (parsed.path or "/").strip("/").lower()
            if not path:
                continue
            # Split the discovered path into words. EVERY path word must name
            # the description, not just one: "javascript_error" shares the
            # prefix "javascript" with "JavaScript Alerts" and used to win the
            # inference, sending the journey to the error page (t-2173,
            # d-0373). If part of the path is unaccounted for, it is not the
            # page the step means.
            words = {w for w in path.replace("-", "_").split("_") if len(w) >= 3}
            if not words:
                continue
            if not all(w in desc_lower or w in desc_words for w in words):
                continue
            matched_words = sum(1 for w in words if w in desc_lower)
            if best is None or matched_words > best[0]:
                best = (matched_words, url)
        return best[1] if best else None

    # ─── Diagnostic methods (spec: journey_scraper_silent_failure) ───

    @staticmethod
    def _list_available_elements(page: Any, limit: int = 10) -> list[dict]:
        """List clickable elements on the page for diagnostic purposes."""
        elements: list[dict] = []
        for el in page.query_selector_all("a, button, input, [role=button], [role=link]")[:limit]:
            elements.append(
                {
                    "tag": el.evaluate("el => el.tagName"),
                    "text": (el.evaluate("el => el.textContent?.trim()") or "")[:50],
                    "id": el.evaluate("el => el.id"),
                    "class": (el.evaluate("el => el.className?.split(' ')[0]") or ""),
                }
            )
        return elements

    def _a11y_link_candidates(self, page: Any) -> list[dict[str, Any]]:
        """Return the page's links as the BROWSER names them (t-0855, D1c).

        Playwright's aria snapshot gives each link the accessible name the
        browser computes from the web standard (aria-labelledby, a child
        <img alt>, an SVG <title>, visible text) plus its real ``/url``. The
        HTML scrape can only see what the markup literally says, so a link
        whose visible text is missing or ambiguous - two "Shop" links, an
        icon-only anchor - is named correctly only here.

        Returns an empty list when the snapshot is unavailable; the caller
        then behaves exactly as before.
        """
        try:
            from src.aria_parser import parse_aria_snapshot

            yaml_text = page.aria_snapshot(boxes=True)
            aria_elements = parse_aria_snapshot(yaml_text)
        except Exception:
            self._debug("ARIA snapshot unavailable - link discovery sees markup only")
            return []

        links: list[dict[str, Any]] = []
        for element in aria_elements:
            if str(element.get("role", "")).strip().lower() not in {"link", "a"}:
                continue
            name = str(element.get("accessible_name") or element.get("text") or "").strip()
            if name or element.get("href"):
                links.append(element)
        return links

    @staticmethod
    def _match_link_by_href(
        elements: list[dict[str, Any]],
        href: str,
        current_url: str | None,
    ) -> dict[str, Any] | None:
        """Return the scraped anchor whose real href is *href*.

        The a11y node supplies the identity (its accessible name) and the href;
        the DOM element supplies the selector the journey actually clicks, so
        the emitted locator stays the same shape as every other one.
        """
        if not href:
            return None
        try:
            target = urljoin(current_url or "", href) if not href.startswith(("http://", "https://")) else href
        except ValueError:
            target = href
        target = target.rstrip("/")
        for element in elements:
            element_href = str(element.get("raw_href") or element.get("href") or "").strip()
            if not element_href:
                continue
            try:
                absolute = (
                    element_href
                    if element_href.startswith(("http://", "https://"))
                    else urljoin(current_url or "", element_href)
                )
            except ValueError:
                continue
            if absolute.rstrip("/") == target:
                return element
        return None

    def _discover_link_selector(self, page: Any, description: str) -> str | None:
        """Find the HYPERLINK that names the destination of a navigation step.

        t-0847: a GOTO whose URL is not in the human's input has no URL to
        type. The human reaches the page by clicking a link on the page they
        are on, so the journey does the same and the browser observes where
        the click really lands. Only an anchor counts - a button with the
        same words ("Add to cart") is a different action.

        t-0855 (D1c): the markup is tried first, unchanged. When it names no
        link - the visible text is absent or ambiguous - the browser's own
        accessible names are tried next, and the DOM anchor carrying that
        href supplies the clickable selector.
        """
        from src.navigation_target import find_navigation_anchor

        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass

        html = page.content()
        elements = self._html_scraper._extract_elements_from_html(html, base_url=page.url)  # noqa: SLF001

        try:
            elements = capture_element_visibility_sync(page, elements)
        except Exception:
            pass

        anchor = find_navigation_anchor(description, elements)
        if anchor is None:
            # D1c: the browser-computed accessible name, as a back-up for a
            # page whose own labels do not name the link.
            aria_link = find_navigation_anchor(description, self._a11y_link_candidates(page))
            if aria_link is not None:
                named_by_a11y = str(aria_link.get("accessible_name") or aria_link.get("text") or "").strip()
                dom_anchor = self._match_link_by_href(elements, str(aria_link.get("href") or ""), page.url)
                if dom_anchor is not None:
                    anchor = dom_anchor
                    self._debug(
                        f"Link for '{description}' named by the browser's accessible name "
                        f"'{named_by_a11y}' -> {anchor.get('selector')}"
                    )
                else:
                    anchor = aria_link
                    self._debug(
                        f"Link for '{description}' named by the browser's accessible name "
                        f"'{named_by_a11y}' (no DOM anchor matched its href {aria_link.get('href')!r})"
                    )

        if anchor is None:
            self._debug(f"No hyperlink names the destination '{description}'")
            return None

        robust = build_robust_locator(anchor)
        selector = robust or str(anchor.get("selector", "")).strip()
        if selector:
            self._debug(f"Selected '{selector}' (hyperlink) for navigation '{description}'")
        return selector or None

    def _discover_selector_relaxed(self, page: Any, action: str, description: str) -> str | None:
        """Find a selector using relaxed matching criteria."""
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass

        html = page.content()
        elements = self._html_scraper._extract_elements_from_html(html, base_url=page.url)  # noqa: SLF001
        try:
            elements = capture_element_visibility_sync(page, elements)
        except Exception:
            pass

        description = self._discovery_match_description(action, description)
        norm_desc = re.sub(r"[^\w\s]", " ", description).lower().split()
        if not norm_desc:
            return None

        # t-2173 (d-0373): the best lexical match wins, not the first element
        # that shares one word. Prefix sharing used to send a 'JavaScript
        # Alerts' step to the '/javascript_error' link that came first in DOM
        # order.
        best: tuple[int, int, str] | None = None
        for position, element in enumerate(elements):
            # t-1929: a relaxed match is still a real click/fill - never a
            # control the page hides from a person.
            if action.upper() in ("CLICK", "FILL") and element.get("is_visible") is False:
                continue
            strength = self._description_match_strength(element, description)
            if strength == 0:
                continue
            selector = build_robust_locator(element) or str(element.get("selector", "")).strip()
            if not selector:
                continue
            candidate = (strength, -position, selector)
            if best is None or candidate[:2] > best[:2]:
                best = candidate

        return best[2] if best is not None else None

    # ─── B-028: e-commerce context hints for journey discovery ────────────

    _PRODUCT_INTENT_TERMS = (
        "product",
        "add to cart",
        "add item",
        "add product",
        "item to cart",
        "buy",
        "purchase",
        "browse",
        "view product",
        "click on a product",
        "click on product",
        "select a product",
    )
    _DISMISS_INTENT_TERMS = (
        "dismiss",
        "modal",
        "popup",
        "pop-up",
        "dialog",
        "continue shopping",
    )
    _CLOSE_INTENT_WORDS = {"close", "dismiss", "ok", "cancel"}
    _NAV_CHROME_PATHS = (
        "/view_cart",
        "/login",
        "/signup",
        "/register",
        "/contact",
        "/api",
        "/test_cases",
        "/cart",
        "/checkout",
        "/payment",
    )
    # B-103: select-intent descriptions target a dropdown control, not a
    # product link or a submit button.
    _SELECT_INTENT_TERMS = (
        "select",
        "choose",
        "pick",
        "dropdown",
    )
    # B-054 parity: the FILL role whitelist must accept the same date/time roles
    # as PlaceholderScorer._is_fillable, or a date-of-birth input takes the -50
    # penalty and discovery fills a month-typed text field instead (lv_insurance).
    _FILL_TARGET_ROLES: frozenset[str] = frozenset(
        {
            "text",
            "password",
            "searchbox",
            "textbox",
            "combobox",
            "email",
            "tel",
            "number",
            "select",
            "textarea",
            "url",
            "date",
            "time",
            "spinbutton",
        }
    )

    @staticmethod
    def _discovery_match_description(action: str, description: str) -> str:
        """Return the label part of a FILL step, without its ``:value`` payload."""
        if action.upper() == "FILL" and ":" in description:
            return description.split(":", 1)[0].strip()
        return description

    @staticmethod
    def _required_description_words(description: str) -> set[str]:
        """The step's own content words, without generic action words.

        Generic verbs do not identify a target ("select" in "select item",
        "add" in "add to cart"); when nothing is left, the whole set is used.
        """
        desc_words = SemanticMatcher.get_words(description, expand_aliases=False)
        generic_action_words = PlaceholderResolver.ACTION_VERBS | {
            "click",
            "tap",
            "press",
            "select",
            "choose",
            "pick",
            "fill",
            "enter",
            "type",
            "go",
            "open",
        }
        required = desc_words - generic_action_words
        return required or desc_words

    @staticmethod
    def _word_overlaps(word: str, haystack_words: set[str]) -> bool:
        """True when *word* is present, or shares a compound/stem form with one.

        The two sides are tokenised by the same splitter but do not always agree:
        ``get_words('JavaScript')`` yields 'java', 'script' AND 'javascript',
        while an href gives only 'javascript'; 'alerts' vs 'alert' is the same
        gap. Compare by containment once a word is long enough to mean something
        - never by a raw string prefix of the whole description.
        """
        if word in haystack_words:
            return True
        if len(word) < 3:
            return False
        # Prefix or suffix, never an arbitrary substring: 'java'/'script' sit
        # inside 'javascript' at its ends, while 'car' must not match 'create'.
        return any(
            len(candidate) >= 3
            and (
                candidate.startswith(word)
                or word.startswith(candidate)
                or candidate.endswith(word)
                or word.endswith(candidate)
            )
            for candidate in haystack_words
        )

    @classmethod
    def _description_match_strength(cls, element: dict[str, Any], description: str) -> int:
        """How many of the step's required words the element's identity carries."""
        required = cls._required_description_words(description)
        if not required:
            return 0
        haystack = cls._element_identity_text(element)
        if not haystack.strip():
            return 0
        haystack_words = SemanticMatcher.get_words(haystack, expand_aliases=False)
        return sum(1 for word in required if cls._word_overlaps(word, haystack_words))

    @staticmethod
    def _element_identity_text(element: dict[str, Any]) -> str:
        """The element's own identity fields, joined for lexical matching."""
        fields = (
            "text",
            "aria_label",
            "accessible_name",
            "placeholder",
            "title",
            "alt",
            "name",
            "id",
            "heading",
            "parent_text",
            "visual_description",
            "aria_icon_label",
            "value",
            "href",
            "data_test",
        )
        return SemanticMatcher._split_camel_case(" ".join(str(element.get(key, "") or "") for key in fields))

    @classmethod
    def _element_matches_description(cls, element: dict[str, Any], description: str) -> bool:
        """True when the element's own identity has real lexical overlap with the step.

        ``_discover_selector`` scores every visible button/fillable element, so
        role and commit bonuses alone give an unrelated control a nonzero score
        ("Car Insurance" scored 6 on #accountNext, a Next button on the account
        step). Discovery must not record that as the observed selector: the
        trail then replays the wrong control in the generated test.
        """
        desc_words = SemanticMatcher.get_words(description, expand_aliases=False)
        if not desc_words:
            return True
        # A multi-word description matches only when every remaining content
        # word is present; one word is enough for a single-word description.
        required = cls._required_description_words(description)
        haystack = cls._element_identity_text(element)
        if not haystack.strip():
            return False
        haystack_words = SemanticMatcher.get_words(haystack, expand_aliases=False)
        normalized_desc = " ".join(description.lower().split())
        normalized_haystack = " ".join(haystack.lower().split())
        phrase_match = bool(normalized_desc) and normalized_desc in normalized_haystack
        if phrase_match:
            return True
        if len(required) >= 2:
            return all(cls._word_overlaps(word, haystack_words) for word in required)
        return any(cls._word_overlaps(word, haystack_words) for word in required)

    @staticmethod
    def _has_product_intent(description: str) -> bool:
        """True when a CLICK description targets product browsing / add-to-cart."""
        lowered = f" {description.lower().strip()} "
        if any(term in lowered for term in JourneyScraper._PRODUCT_INTENT_TERMS):
            return True
        words = set(description.lower().split())
        return bool(words & {"product", "products", "item", "items"})

    @staticmethod
    def _has_dismiss_intent(description: str) -> bool:
        """True when a CLICK description asks to dismiss/close a modal or popup."""
        lowered = f" {description.lower().strip()} "
        if any(term in lowered for term in JourneyScraper._DISMISS_INTENT_TERMS):
            return True
        return bool(set(description.lower().split()) & JourneyScraper._CLOSE_INTENT_WORDS)

    @staticmethod
    def _has_select_intent(description: str) -> bool:
        """True when a CLICK description targets a dropdown control (B-103).

        "select item" / "choose an account" describe picking an option from a
        <select>, not clicking a product card or a submit button.
        """
        lowered = f" {description.lower().strip()} "
        return any(term in lowered for term in JourneyScraper._SELECT_INTENT_TERMS)

    @staticmethod
    def _has_browse_intent(description: str) -> bool:
        """True when a product-intent description asks to OPEN/view a product.

        "Add"/"buy" phrasing (add to cart) is excluded so those steps keep
        preferring the add-to-cart button over the product detail link.
        """
        lowered = f" {description.lower().strip()} "
        if any(term in lowered for term in ("add", "buy", "purchase")):
            return False
        return any(
            term in lowered
            for term in (
                "view",
                "open",
                "see",
                "browse",
                "details",
                "click on a product",
                "click on product",
                "select a product",
            )
        )

    @staticmethod
    def _has_category_intent(description: str) -> bool:
        """True when a product-intent description targets a category LISTING.

        "Product Category" / "category link" / "browse category" describe a
        category listing page, NOT a product detail page. Without this hint,
        "Product Category" was resolved to a product-detail link ("View
        Product" outscored the unlabeled category links), the journey visited
        a detail page, and every downstream locator was resolved against the
        wrong page.
        """
        lowered = f" {description.lower().strip()} "
        return any(term in lowered for term in ("category", "categories", "listing", "catalog", "catalogue", "browse"))

    @staticmethod
    def _is_category_listing_link(element: dict[str, Any]) -> bool:
        """True when the element is a category/products listing link."""
        sel = str(element.get("selector", "")).lower()
        href = str(element.get("href", "")).lower()
        text = str(element.get("text", "")).strip().lower()
        return (
            "category_products" in sel
            or "/category_products" in href
            or "/category/" in href
            or "/brand_products" in href
            or "/products" in href
            or "/categories" in href
            or text in ("products", "categories", "all products")
        )

    @staticmethod
    def _is_product_detail_link(element: dict[str, Any]) -> bool:
        """True when the element is a product-detail link (href /product_details/…)."""
        sel = str(element.get("selector", "")).lower()
        href = str(element.get("href", "")).lower()
        return "product_details" in sel or "/product_details" in href or "/product/" in href

    @staticmethod
    def _is_modal_root(element: dict[str, Any]) -> bool:
        """True for elements that are modal structure (root/container) rather than content."""
        sel = str(element.get("selector", "")).lower()
        classes = str(element.get("classes", "")).lower()
        element_id = str(element.get("id", "")).lower()
        return any(
            marker in sel or marker in classes or marker in element_id for marker in ("modal", "dialog", "popup")
        )

    @staticmethod
    def _is_product_card_element(element: dict[str, Any]) -> bool:
        """True when the element is a product-card link/button (not site chrome)."""
        sel = str(element.get("selector", "")).lower()
        classes = str(element.get("classes", "")).lower()
        href = str(element.get("href", "")).lower()
        return (
            "data-product-id" in sel
            or "add-to-cart" in sel
            or "add-to-cart" in classes
            or "product_details" in sel
            or "/product" in href
            or ".product" in sel
        )

    @staticmethod
    def _is_nav_chrome_link(element: dict[str, Any]) -> bool:
        """True when the element is a site-chrome navigation link (cart/login/etc)."""
        href = str(element.get("href", "")).strip().lower()
        if not href:
            return False
        from urllib.parse import urlparse

        path = urlparse(href).path.lower()
        if path in ("", "/"):
            return True
        return any(chrome in path for chrome in JourneyScraper._NAV_CHROME_PATHS)

    @staticmethod
    def _is_dismiss_element(element: dict[str, Any]) -> bool:
        """True when the element is a modal dismissal control (Continue/Close/OK)."""
        sel = str(element.get("selector", "")).lower()
        classes = str(element.get("classes", "")).lower()
        text = str(element.get("text", "")).strip().lower()
        return (
            "close-modal" in sel
            or "close-modal" in classes
            or "dismiss" in sel
            or "dismiss" in classes
            or "continue-shopping" in sel
            or "continue" in classes.split()
            or "close" in classes.split()
            or text in ("continue shopping", "close", "dismiss", "ok", "got it", "cancel", "no thanks")
        )

    @staticmethod
    def _is_select_element(element: dict[str, Any]) -> bool:
        """True when the element is a dropdown control (B-103)."""
        role = str(element.get("role", "")).lower()
        tag = str(element.get("tag", "")).lower()
        return role in ("select", "combobox") or tag == "select"

    def _discover_selector(self, page: Any, action: str, description: str) -> str | None:
        """Find the best selector for a description on the current live page.

        B-015: Unified ranking pipeline — discovery and resolution share scoring logic.
        B-028: Journey steps carry lowercase actions ("click"/"fill") which
        silently disabled every action-specific bonus/gate in PlaceholderScorer
        (it branches on "CLICK"/"FILL"). Discovery scores collapsed to raw word
        overlap, so generic descriptions ("click on a product to view it") lost
        to "View Cart" nav links. Fixes here:
          - normalize the action to uppercase before scoring
          - skip invisible elements for CLICK/FILL (rank_candidates parity)
          - only apply the modal penalty when a modal is actually VISIBLE
            (hidden modals like #cartModal are always in the e-commerce DOM)
          - product-intent hints: prefer product-card elements over nav chrome
          - modal-dismiss hints: prefer dismiss buttons over navigation links
        B-103: dropdowns are legitimate click targets — role `select` /
        `combobox` joined the CLICK whitelist, and select-intent descriptions
        ("select item") get a +10 bonus on the dropdown so the step wins the
        dropdown decisively instead of a tie with the submit button.
        """
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass

        # B-028: scorer branches on uppercase action values.
        action = action.upper()
        display_description = description
        description = self._discovery_match_description(action, description)

        html = page.content()
        elements = self._html_scraper._extract_elements_from_html(html, base_url=page.url)  # noqa: SLF001

        try:
            elements = capture_element_visibility_sync(page, elements)
        except Exception:
            pass

        self._debug(f"Scraped {len(elements)} elements for discovery of '{display_description}'")

        best_element: dict[str, Any] | None = None
        best_score: float = -1

        has_product_intent = action == "CLICK" and self._has_product_intent(description)
        has_browse_intent = has_product_intent and self._has_browse_intent(description)
        has_category_intent = has_product_intent and self._has_category_intent(description)
        has_dismiss_intent = action == "CLICK" and self._has_dismiss_intent(description)
        # B-103: "select item" / "choose an account" target the dropdown.
        has_select_intent = action == "CLICK" and self._has_select_intent(description)

        # B-028: a hidden modal container (e.g. #cartModal) is always present in
        # e-commerce DOMs. Only treat the page as modal-blocked when a modal-
        # structure element is actually visible.
        page_has_visible_modal = any(self._is_modal_root(e) and e.get("is_visible") is not False for e in elements)

        for element in elements:
            selector = element.get("selector", "")
            if not selector:
                continue
            role = str(element.get("role", "")).lower()

            # B-028: hidden elements are not click/fill targets (rank_candidates
            # parity). Without this, the hidden modal's "View Cart" link can win
            # generic descriptions via raw word overlap.
            if action in ("CLICK", "FILL") and element.get("is_visible") is False:
                continue
            if action in ("CLICK", "FILL") and not self._element_matches_description(element, description):
                # Role/commit bonuses give every button a small nonzero score;
                # never let zero-overlap chrome win the observed selector.
                continue

            score = PlaceholderScorer.compute_element_score(
                action=action,
                description=description,
                element=element,
                selector=selector,
                match_threshold=1,
            )
            if score is None:
                continue

            in_modal = element.get("in_modal", False)
            if action == "CLICK" and page_has_visible_modal and not in_modal:
                score -= 30
            if action == "FILL" and role not in self._FILL_TARGET_ROLES:
                score -= 50
            elif action == "CLICK" and role not in (
                "button",
                "submit",
                "link",
                "a",
                "menuitem",
                "tab",
                "checkbox",
                "radio",
                # B-103: dropdowns are legitimate click targets.
                "select",
                "combobox",
            ):
                score -= 20

            # B-028: e-commerce context hints.
            if has_product_intent:
                if self._is_product_card_element(element):
                    if has_browse_intent and self._is_product_detail_link(element):
                        # "click on a product to view it" -> product detail link
                        score += 16
                    elif has_category_intent and self._is_category_listing_link(element):
                        # "Product Category" -> category/products listing page
                        score += 16
                    elif has_category_intent and self._is_product_detail_link(element):
                        # Category intents must NOT visit a single product page.
                        score -= 10
                    else:
                        score += 10
                elif self._is_nav_chrome_link(element):
                    score -= 10
            if has_dismiss_intent:
                if self._is_dismiss_element(element):
                    score += 15
                elif element.get("href"):
                    # Navigation links never dismiss a modal.
                    score -= 10
            if has_select_intent and self._is_select_element(element):
                # B-103: the dropdown itself is the target. The +10 margin
                # keeps "select item" off a raw-score tie with the submit
                # button (tie-breaks went by iteration order).
                score += 10

            if score > best_score:
                best_score = score
                best_element = element

        if best_element is not None:
            # B-028: a modal-dismiss step must only click an actual dismissal
            # control. Generic elements (nav links, product buttons) scoring
            # weakly should be skipped — the modal was already dismissed by
            # _dismiss_modals, so clicking anything else is a wasted/wrong click.
            if has_dismiss_intent and not self._is_dismiss_element(best_element):
                best_element = None
                best_score = -1

        if best_element is not None:
            robust = build_robust_locator(best_element)
            if robust or best_element.get("selector"):
                self._debug(
                    f"Selected '{robust or best_element.get('selector')}' (score={best_score}) for '{display_description}'"
                )
                return robust or best_element.get("selector")

        # B-028: product/dismiss intents with no viable candidate must NOT fall
        # back to rank_candidates — its raw word-overlap ranking picks the
        # hidden modal's "View Cart" link (score=1). Skipping the step is safer
        # than navigating to the wrong page.
        if best_element is None and (has_dismiss_intent or has_product_intent):
            self._context_log.append(
                {
                    "event": "locator_not_found",
                    "action": action,
                    "description": description,
                    "page_url": page.url,
                    "best_candidate_score": 0,
                    "available_elements": self._list_available_elements(page),
                }
            )
            return None

        # The fallback is still a real click/fill: keep the same visibility and
        # lexical-overlap gates as the scored loop above.
        eligible = [
            element
            for element in elements
            if not (
                action in ("CLICK", "FILL")
                and (element.get("is_visible") is False or not self._element_matches_description(element, description))
            )
        ]
        ranked = self._resolver.rank_candidates(action, description, eligible)
        if not ranked:
            self._context_log.append(
                {
                    "event": "locator_not_found",
                    "action": action,
                    "description": display_description,
                    "page_url": page.url,
                    "best_candidate_score": 0,
                    "available_elements": self._list_available_elements(page),
                }
            )
            return None

        _score, element = ranked[0]
        robust = build_robust_locator(element)
        if robust is None and not element.get("selector"):
            self._context_log.append(
                {
                    "event": "locator_not_found",
                    "action": action,
                    "description": description,
                    "page_url": page.url,
                    "best_candidate_score": _score,
                    "available_elements": self._list_available_elements(page),
                }
            )
            return None
        return robust or element.get("selector")

    def _navigate_to(self, page: Any, url: str, timeout_ms: int) -> str:
        """Navigate to a URL and return the final URL."""
        full_url = url
        if url.startswith("/"):
            from urllib.parse import urljoin

            full_url = urljoin(page.url, url)

        # SSRF guard: a journey-inferred URL must satisfy the same rules as
        # the starting URL (the request handler covers redirects/sub-resources).
        # (skipped under unit tests — see tests/test_journey_observed_trail.py)
        if not getattr(self, "_url_guard_patched", False):
            UrlGuard().validate(full_url)

        response = page.goto(full_url, wait_until="networkidle", timeout=timeout_ms)
        if response:
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            page.wait_for_timeout(1000)
            self._dismiss_consent_overlays(page)
            if self._consent_mode == CONSENT_MODE_AUTO_DISMISS:
                self._dismiss_modals(page)
            return page.url
        return full_url

    def _click_selector(
        self,
        page: Any,
        selector: str,
        timeout_ms: int,
        *,
        capture_landing: bool = False,
        landing_context: Any | None = None,
    ) -> list[dict[str, Any]] | None:
        """Click an element by selector, with scroll-into-view and retry.

        t-1229: with ``capture_landing`` the method also takes one look at the page
        right after the click and returns what it saw - but only when the address
        did NOT change, because a click that navigated has its landing page scraped
        by the caller. The look has to happen HERE, before the dismissal below: the
        overlay that would block the next click is often the very confirmation the
        assert is about, and dismissing it first would record nothing. Returns
        ``None`` when no look was taken.
        """
        self._debug(f"Attempting to click selector: {selector}")
        before_url = getattr(page, "url", "")
        locator = page.locator(selector).first
        if locator.count() == 0:
            self._debug(f"Click failed: Locator {selector} not found on page.")
            return None

        try:
            locator.scroll_into_view_if_needed(timeout=min(2000, timeout_ms))
        except Exception as e:
            self._debug(f"Scroll into view failed: {e}")

        try:
            locator.click(timeout=min(5000, timeout_ms))
            self._debug(f"Clicked successfully: {selector}")
        except Exception:
            # t-0881: an open overlay (the "Added to cart" modal) intercepts the
            # pointer, so the click never lands and the page after it is never
            # captured. Dismiss the overlay and retry the SAME click once; the
            # retry keeps full actionability checks (no force click) and a click
            # that still does not land raises as before.
            from src.browser_utils import click_with_overlay_retry

            if self._consent_mode != CONSENT_MODE_AUTO_DISMISS:
                self._debug(f"Click exception: {sys.exc_info()[1]}")
                raise
            try:
                click_with_overlay_retry(page, locator, min(5000, timeout_ms), log=self._debug)
                self._debug(f"Clicked successfully: {selector}")
            except Exception as e:
                self._debug(f"Click exception: {e}")
                raise
        page.wait_for_timeout(500)
        # t-1229: one look, now, while the click's own effect is still on screen.
        landing: list[dict[str, Any]] | None = None
        if capture_landing and page.url == before_url:
            landing = self._scrape_current_page(page, page.url, landing_context)
        self._dismiss_consent_overlays(page)
        if self._consent_mode == CONSENT_MODE_AUTO_DISMISS:
            self._dismiss_modals(page)
        return landing

    def _fill_selector(self, page: Any, selector: str, text: str, timeout_ms: int) -> None:
        """Fill an input element by selector."""
        self._debug(f"Attempting to fill selector: {selector} with text: {text}")
        locator = page.locator(selector).first
        if locator.count() == 0:
            self._debug(f"Fill failed: Locator {selector} not found on page.")
            return

        try:
            locator.fill(text)
            self._debug(f"Filled successfully: {selector}")
        except Exception as e:
            self._debug(f"Fill exception: {e}")
            raise

    def _try_quantity_stepper_fallback(self, page: Any, step: JourneyStep) -> bool:
        """Best-effort quantity setting via +/- stepper buttons.

        B-028: some e-commerce sites expose quantity only as +/- stepper
        buttons with no fillable input. When a FILL-quantity step finds no
        fillable input, click the increment button ``value`` times instead of
        silently skipping the step.
        """
        if not step.text or not str(step.text).replace(".", "").isdigit():
            return False
        lowered = (step.description or "").lower()
        if not any(term in lowered for term in ("quantity", "qty", "amount", "count")):
            return False
        increments = int(float(str(step.text)))
        if increments < 1:
            return False
        candidates = (
            "button.qty-plus, .qty_plus, .qtyplus, .cart_quantity_up, .increment, .plus",
            "button:has-text('+'), a:has-text('+'), .fa-plus, .fa.fa-plus, .fa-plus-square",
            "[data-qty-plus], [aria-label*='increase' i], [aria-label*='increment' i]",
        )
        for group in candidates:
            for raw in group.split(","):
                sel = raw.strip()
                if not sel:
                    continue
                try:
                    locator = page.locator(sel).first
                    if locator.count() and locator.is_visible(timeout=150):
                        # Quantity steppers start at 1 — reaching ``increments``
                        # needs (increments - 1) clicks; always at least one.
                        clicks = max(increments - 1, 1)
                        for _ in range(min(clicks, 20)):
                            locator.click(timeout=1000)
                            page.wait_for_timeout(120)
                        self._debug(f"Quantity stepper fallback: clicked {sel} {clicks}x")
                        return True
                except Exception:
                    continue
        return False

    def _scrape_current_page(self, page: Any, url: str, context: Any | None = None) -> list[dict[str, Any]]:
        """Scrape elements from the current page state.

        t-1929: the record carries the page's TRUE visibility. The walk used to
        force hidden single-page-form sections visible (``_reveal_hidden_sections``)
        before scraping and clicking; every element then read ``is_visible=True``
        and the walk clicked a submit the real page hides (lv_insurance 10/10
        failed on a hidden #quoteSubmit). The walk now sees what a person sees.
        """
        html = page.content()
        elements = self._html_scraper._extract_elements_from_html(html, base_url=url)  # noqa: SLF001

        try:
            enriched = capture_element_visibility_sync(page, elements)
            if context is not None:
                a11y_snapshot = capture_a11y_snapshot_sync(context, page)
                if a11y_snapshot is not None:
                    enriched = AccessibilityEnricher.enrich(enriched, a11y_snapshot)  # type: ignore[arg-type]
            return enriched
        except Exception:
            pass

        return elements

    def _dismiss_consent_overlays(self, page: Any) -> None:
        """Delegate to central consent dismissal utility when auto-dismiss is active."""
        if self._consent_mode != CONSENT_MODE_AUTO_DISMISS:
            return
        from src.browser_utils import dismiss_consent_overlays

        dismiss_consent_overlays(page)  # type: ignore[arg-type]

    @staticmethod
    def _dismiss_modals(page: Any) -> None:
        """Dismiss confirmation modals/popups that block pointer events.

        Delegates to :func:`src.browser_utils.dismiss_blocking_modals`, which
        scopes every dismiss control inside a modal container. The previous
        local version built a comma-joined CSS selector list, so ``.first``
        resolved to the modal ``div`` itself and the dismissal never happened
        (t-0881: the cart link stayed intercepted by ``#cartModal``).
        """
        from src.browser_utils import dismiss_blocking_modals

        dismiss_blocking_modals(page)


# ─── Subprocess entry (delegates to journey_subprocess.py) ───

if __name__ == "__main__":
    from src.journey_subprocess import run_journey_subprocess_entry

    if "--journey-scrape" in sys.argv:
        raise SystemExit(run_journey_subprocess_entry())
