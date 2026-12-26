"""Playwright-based scraper used by the intelligent pipeline to discover real selectors."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from playwright.sync_api import Page, sync_playwright

from src.accessibility_enricher import AccessibilityEnricher
from src.aria_parser import parse_aria_snapshot
from src.browser_utils import CONSENT_MODE_AUTO_DISMISS, normalize_consent_mode
from src.element_enricher import ElementEnricher
from src.locator_builder import build_dot_classes
from src.url_guard import UrlGuard, UrlGuardError

#: Tags that mean "heading" for the correspondence gate (j-0440 producer).
_HEADING_TAGS: tuple[str, ...] = ("h1", "h2", "h3", "h4", "h5", "h6")
#: Container tags whose own heading introduces the elements inside them.
_CONTAINER_TAGS: frozenset[str] = frozenset(
    {
        "section",
        "article",
        "form",
        "div",
        "li",
        "main",
        "aside",
        "nav",
        "table",
        "tbody",
        "thead",
        "td",
        "tr",
        "ul",
        "ol",
        "dialog",
        "fieldset",
        "figure",
    }
)


def _lowest_common_ancestor(first: Any, second: Any) -> Any:
    """The nearest BeautifulSoup ancestor both nodes share (None when they share only the document)."""
    second_ancestors = {id(node): node for node in second.parents}
    for node in first.parents:
        if id(node) in second_ancestors:
            return node
    return None


def _clean_heading_text(text: str) -> str:
    return " ".join((text or "").split())[:160]


def _nearest_heading(tag: Any) -> str:
    """The nearest heading that introduces the element's container (j-0440).

    Walk up the element's ancestors (stopping before body/html). For each ancestor
    container, the last heading inside it that comes BEFORE the element in document order
    counts only when the heading and the element share that container as their nearest
    common ancestor - so a heading in a sibling card is never borrowed and a heading that
    follows the element is never used. If the container has no such heading, its immediately
    preceding heading SIBLING counts (``<h2>Newsletter</h2><form>...``).

    This is the level a person reads: the caption directly above the block the element sits
    in - not the page's site-wide title, and not a heading buried in another card.
    """
    for parent in tag.parents:
        name = getattr(parent, "name", None)
        if name in (None, "[document]", "body", "html"):
            break
        if name not in _CONTAINER_TAGS:
            continue
        heading_before = None
        for descendant in parent.descendants:
            if descendant is tag:
                break
            if getattr(descendant, "name", None) in _HEADING_TAGS:
                heading_before = descendant
        if heading_before is not None and _lowest_common_ancestor(heading_before, tag) is parent:
            return _clean_heading_text(heading_before.get_text(" ", strip=True))
        find_previous = getattr(parent, "find_previous_sibling", None)
        if callable(find_previous):
            previous = find_previous(list(_HEADING_TAGS))
            if previous is not None:
                return _clean_heading_text(previous.get_text(" ", strip=True))
    return ""


@dataclass
class ScrapeResult:
    """Scraped page data, with optional visual capture metadata."""

    url: str
    elements: list[dict[str, Any]]
    title: str = ""
    html_snippet: str = ""
    error: str | None = None
    final_url: str | None = None
    a11y_snapshot: dict[str, Any] | None = None
    screenshot_bytes: bytes | None = None
    element_boxes: list[dict[str, Any]] | None = None


def _normalise_locator_bbox(bbox: Any) -> dict[str, float] | None:
    """Return a numeric bbox dict when Playwright reports a visible region."""
    if not bbox:
        return None

    width = float(bbox.get("width", 0) or 0)
    height = float(bbox.get("height", 0) or 0)
    if width <= 0 or height <= 0:
        return None

    return {
        "x": float(bbox.get("x", 0) or 0),
        "y": float(bbox.get("y", 0) or 0),
        "width": width,
        "height": height,
    }


def _selector_from_locator(locator: Any, index: int) -> str:
    """Build a best-effort selector for a live Playwright locator."""
    try:
        selector = locator.evaluate(
            """(node) => {
                const BS = String.fromCharCode(92);
                const QUOTE = String.fromCharCode(34);
                const escClass = (c) => {
                    const body = c.replace(/[^a-zA-Z0-9_-]/g, (ch) => BS + ch);
                    const first = c.charCodeAt(0);
                    if (first >= 48 && first <= 57) {
                        return BS + ("0000" + first.toString(16)).slice(-6) + body.slice(1);
                    }
                    return body;
                };
                const tag = node.tagName.toLowerCase();
                if (node.id) return `#${node.id}`;
                for (const attr of ["data-testid", "data-test", "data-qa"]) {
                    const value = node.getAttribute(attr);
                    if (value) return `[${attr}="${value}"]`;
                }
                const productId = node.getAttribute("data-product-id");
                if (productId) {
                    const classes = Array.from(node.classList || []).filter(Boolean).map(escClass).join(".");
                    return classes ? `${tag}.${classes}[data-product-id="${productId}"]` : `${tag}[data-product-id="${productId}"]`;
                }
                if (tag === "a") {
                    // CSS attribute selectors match the LITERAL attribute value,
                    // so emit the raw href as written in the markup — never a
                    // parsed path (B-065: a[href="/x"] never matches
                    // href="https://host/x").
                    const href = node.getAttribute("href");
                    if (
                        href
                        && !href.startsWith("#")
                        && !href.startsWith("javascript:")
                        && !href.startsWith("mailto:")
                        && !href.startsWith("tel:")
                        && !href.includes(QUOTE)
                    ) {
                        return `a[href="${href}"]`;
                    }
                }
                const name = node.getAttribute("name");
                if (name) return `${tag}[name="${name}"]`;
                const classes = Array.from(node.classList || []).filter(Boolean).map(escClass).join(".");
                if (classes) return `.${classes}`;
                return tag;
            }"""
        )
        if selector:
            return str(selector)
    except Exception:
        pass
    return f"interactive[{index}]"


def capture_page_screenshot(
    page: Page,
    url: str,
    full_page: bool = True,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Capture a page screenshot and bounding boxes for interactive elements."""
    screenshot_bytes = page.screenshot(full_page=full_page, type="png")
    interactive_locator = page.locator("button, a, input, select, [onclick], [role=button], [tabindex]")
    element_boxes: list[dict[str, Any]] = []

    try:
        count = interactive_locator.count()
    except Exception:
        return screenshot_bytes, element_boxes

    for index in range(count):
        try:
            locator = interactive_locator.nth(index)
            bbox = _normalise_locator_bbox(locator.bounding_box())
            if bbox is None:
                continue

            selector = _selector_from_locator(locator, index)
            is_visible = True
            try:
                is_visible = bool(locator.is_visible())
            except Exception:
                pass

            element_boxes.append(
                {
                    "selector": selector,
                    "bbox": bbox,
                    "element_index": index,
                    "is_visible": is_visible,
                    "url": url,
                }
            )
        except Exception:
            continue

    return screenshot_bytes, element_boxes


def scrape_with_enrichment(
    scrape_results: list[ScrapeResult],
    provider: str,
    model: str,
    timeout: int = 60,
) -> list[ScrapeResult]:
    """Apply vision enrichment to scrape results that include screenshot data."""
    from src.vision_enricher import VisionEnricher

    if not VisionEnricher.is_vision_capable(provider, model):
        return scrape_results

    enriched_results: list[ScrapeResult] = []
    for result in scrape_results:
        if result.screenshot_bytes and result.element_boxes:
            result.elements = PageScraper._attach_element_boxes(result.elements, result.element_boxes)
            result.elements = VisionEnricher.enrich_elements(
                elements=result.elements,
                screenshot_bytes=result.screenshot_bytes,
                provider=provider,
                model=model,
                timeout=timeout,
            )
        enriched_results.append(result)

    return enriched_results


# ── B-032: Hybrid ARIA+BS4 merge helpers ────────────────────────

# Role equivalence for matching BS4 elements to ARIA elements.
_ROLE_MAP: dict[str, set[str]] = {
    "select": {"combobox", "listbox", "select"},
    "a": {"link"},
    "button": {"button"},
    "input": {"textbox", "searchbox", "spinbutton", "radio", "checkbox"},
    "textarea": {"textbox"},
    "h1": {"heading"},
    "h2": {"heading"},
    "h3": {"heading"},
    "h4": {"heading"},
    "h5": {"heading"},
    "h6": {"heading"},
    "number": {"spinbutton"},
    "email": {"textbox"},
    "password": {"textbox"},
    "date": {"textbox"},
}


def _norm_match_key(text: str) -> str:
    """Normalize text for fuzzy matching between BS4 and ARIA elements."""
    return text.strip().lower()[:60]


def _find_aria_match(
    bs4_text: str,
    bs4_role: str,
    aria_by_text: dict[str, list[tuple[int, dict[str, Any]]]],
    used: set[int],
) -> tuple[int, dict[str, Any]] | None:
    """Find the best ARIA element matching a BS4 element."""
    if not bs4_text:
        return None

    compatible_roles = _ROLE_MAP.get(bs4_role, {bs4_role})

    # Pass 1: exact text match + compatible role
    for idx, ae in aria_by_text.get(bs4_text, []):
        if idx in used:
            continue
        if ae.get("role", "") in compatible_roles:
            return (idx, ae)

    # Pass 2: containment match (one text contains the other)
    for key, aelist in aria_by_text.items():
        for idx, ae in aelist:
            if idx in used:
                continue
            if ae.get("role", "") not in compatible_roles:
                continue
            if bs4_text in key or key in bs4_text:
                return (idx, ae)

    # Pass 3: text-only match (relaxed role requirement)
    for idx, ae in aria_by_text.get(bs4_text, []):
        if idx not in used:
            return (idx, ae)

    return None


def _merge_aria_into_bs4(bs4: dict[str, Any], aria: dict[str, Any]) -> None:
    """Copy ARIA semantics into a BS4 element (never overwrite existing)."""
    # accessible_name: SKIP — CDP AX tree enrichment provides this
    # more accurately (full tree, not just visible elements).
    # ARIA is only used for placeholder and value which CDP doesn't give.

    # computed_role: skip for now — changes Pass 3 scoring behavior
    # aria_role = aria.get("computed_role", "") or aria.get("role", "")
    # if aria_role:
    #     bs4["computed_role"] = aria_role

    # placeholder: only if BS4 doesn't have one
    aria_ph = aria.get("placeholder", "")
    if aria_ph and not bs4.get("placeholder"):
        bs4["placeholder"] = aria_ph

    # value: only if BS4 doesn't have one
    aria_val = aria.get("value", "")
    if aria_val and not bs4.get("value"):
        bs4["value"] = aria_val

    # bounding box from ARIA (more accurate — reflects rendered position)
    aria_bbox = aria.get("_bbox")
    if aria_bbox:
        bs4["_bbox"] = aria_bbox


class PageScraper:
    """Scrape pages using a real browser to ensure JavaScript rendering and correct redirects."""

    def __init__(self, timeout_ms: int = 30000, *, consent_mode: str = "auto-dismiss") -> None:
        self.timeout_ms = timeout_ms
        self.consent_mode = normalize_consent_mode(consent_mode)
        self.last_scrape_results: dict[str, ScrapeResult] = {}

    def _debug(self, message: str) -> None:
        """Print debug message if logging is enabled."""
        if os.getenv("PIPELINE_DEBUG", "").strip() == "1":
            print(f"[scraper] {message}", flush=True, file=sys.stderr)

    async def scrape_url(self, url: str) -> tuple[list[dict[str, Any]], str | None, str]:
        """Scrape a single URL using a headless browser.

        Returns:
        A tuple of (elements_list, error_message_or_none, final_url).
        """
        return self._scrape_url_via_subprocess(url)

    def _scrape_url_via_subprocess(self, url: str) -> tuple[list[dict[str, Any]], str | None, str]:
        """Run the sync Playwright scrape in a clean subprocess (avoids Windows nested loop issues)."""
        try:
            UrlGuard().validate(url)
        except UrlGuardError as exc:
            # SSRF guard refusal — no browser is spawned for a refused target.
            self._debug(f"SSRF guard refused {url}: {exc}")
            return [], str(exc), url
        self._debug(f"Starting browser scrape for {url}...")

        payload = {
            "url": url,
            "timeout_ms": self.timeout_ms,
            "consent_mode": self.consent_mode,
        }
        subprocess_path = str(Path(__file__).resolve())
        try:
            completed = subprocess.run(
                [sys.executable, subprocess_path, "--scrape"],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                check=False,
                timeout=max(60, int(self.timeout_ms / 1000) + 30),
            )
        except subprocess.TimeoutExpired:
            self._debug(f"Subprocess timed out scraping {url}")
            return [], f"Timeout scraping {url}", url

        # Always surface subprocess stderr for debugging
        if completed.stderr:
            print(completed.stderr, flush=True, file=sys.stderr)

        if completed.returncode != 0:
            self._debug(f"Subprocess error scraping {url}: {completed.stderr}")
            return [], completed.stderr or f"Subprocess failed for {url}", url

        try:
            data = json.loads(completed.stdout or "{}")
        except json.JSONDecodeError:
            return [], "Invalid JSON from subprocess", url

        elements = data.get("elements", [])
        a11y_snapshot = data.get("a11y_snapshot") or {}
        error = data.get("error")
        final_url = data.get("final_url", url)
        screenshot_bytes = None
        screenshot_base64 = data.get("screenshot_base64")
        if isinstance(screenshot_base64, str) and screenshot_base64:
            try:
                screenshot_bytes = base64.b64decode(screenshot_base64)
            except ValueError:
                screenshot_bytes = None
        element_boxes = data.get("element_boxes") or []

        # Enrich elements with computed accessibility names (AI-024)
        elements = AccessibilityEnricher.enrich(elements, a11y_snapshot)
        elements = self._attach_element_boxes(elements, element_boxes)
        self.last_scrape_results[url] = ScrapeResult(
            url=url,
            elements=elements,
            title=str(data.get("title", "")),
            html_snippet=str(data.get("html_snippet", "")),
            error=error,
            final_url=final_url,
            a11y_snapshot=a11y_snapshot,
            screenshot_bytes=screenshot_bytes,
            element_boxes=element_boxes,
        )

        return elements, error, final_url

    def _scrape_url_sync_result(self, url: str) -> ScrapeResult:
        """Synchronous scrape result including screenshot bytes and element boxes."""
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                )
                page = context.new_page()

                # SSRF guard: re-check every request (redirects + sub-resources)
                # at request time; refuse the target up-front for a clean error.
                guard = UrlGuard()
                page.on("request", guard.request_handler())
                try:
                    guard.validate(url)
                except UrlGuardError as exc:
                    browser.close()
                    return ScrapeResult(url=url, elements=[], error=str(exc), final_url=url)

                response = page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
                if not response:
                    browser.close()
                    return ScrapeResult(url=url, elements=[], error=f"No response from {url}", final_url=url)

                if response.status >= 400:
                    final_url = page.url
                    # Soft-404 recovery: SPA-hosted sites (e.g. saucedemo on
                    # GitHub Pages, via the spa-github-pages pattern) answer every
                    # path with HTTP 404 from an app shell that immediately
                    # JS-redirects to the real view. The page renders fine — only
                    # the initial response status is 404. A genuine 404 never
                    # navigates, so a changed final URL means the SPA bootstrapped
                    # and the scrape should proceed like the journey scraper does.
                    if not self._is_soft_404(url, final_url):
                        browser.close()
                        return ScrapeResult(url=url, elements=[], error=f"HTTP {response.status}", final_url=final_url)
                    self._debug(f"Soft-404 for {url} — SPA bootstrapped at {final_url}; continuing scrape")

                final_url = page.url

                # Dismiss consent overlays before scraping (auto-dismiss only)
                if self.consent_mode == CONSENT_MODE_AUTO_DISMISS:
                    from src.browser_utils import dismiss_consent_overlays

                    dismiss_consent_overlays(page)

                title = page.title()
                html_content = page.content()

                # B-032: ARIA-based semantic scraping (enabled by default).
                # Set SCRAPER_BACKEND=bs4 to use BeautifulSoup-only mode.
                use_aria = os.environ.get("SCRAPER_BACKEND", "").strip().lower() != "bs4"

                if use_aria:
                    # Hybrid: BS4 for attributes, CDP for accessible_name,
                    # ARIA for placeholder/value/bbox/groups
                    bs4_elements = self._extract_elements_from_html(html_content, base_url=final_url)
                    elements = self._extract_elements_from_aria(page, bs4_elements)
                else:
                    elements = self._extract_elements_from_html(html_content, base_url=final_url)
                elements = self._capture_element_visibility(page, elements)

                a11y_snapshot: dict[str, Any] = {}
                try:
                    cdp = context.new_cdp_session(page)
                    ax_result = cdp.send("Accessibility.getFullAXTree")
                    a11y_snapshot = AccessibilityEnricher._transform_cdp_ax_tree(ax_result.get("nodes", []))
                except Exception as e:
                    self._debug(f"CDP accessibility tree failed: {e} â€” skipping a11y enrichment")

                screenshot_bytes, element_boxes = capture_page_screenshot(page, final_url)
                elements = self._attach_element_boxes(elements, element_boxes)

                browser.close()
                return ScrapeResult(
                    url=url,
                    elements=elements,
                    title=title,
                    html_snippet=html_content[:2000],
                    error=None,
                    final_url=final_url,
                    a11y_snapshot=a11y_snapshot,
                    screenshot_bytes=screenshot_bytes,
                    element_boxes=element_boxes,
                )

        except Exception as e:
            return ScrapeResult(url=url, elements=[], error=str(e), final_url=url)

    @staticmethod
    def _is_soft_404(requested_url: str, final_url: str) -> bool:
        """True when a 4xx response still yielded a usable, rendered page.

        SPA-on-static-host sites (the GitHub Pages ``spa-github-pages`` pattern)
        serve every route as HTTP 404 from an app shell that JS-redirects to the
        real view, so the final URL differs from the requested one. Genuine 404
        pages never navigate, so an unchanged URL means the request really failed.
        """
        return bool(final_url) and final_url.rstrip("/") != requested_url.rstrip("/")

    @staticmethod
    def _attach_element_boxes(
        elements: list[dict[str, Any]],
        element_boxes: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Attach matching bounding boxes to scraped elements by selector."""
        boxes_by_selector: dict[str, dict[str, Any]] = {
            str(box.get("selector", "")): box for box in element_boxes if box.get("selector")
        }
        for index, element in enumerate(elements):
            selector = str(element.get("selector", ""))
            matching_box = boxes_by_selector.get(selector)
            if matching_box:
                element["_bbox"] = matching_box.get("bbox")
                element["_element_box_index"] = matching_box.get("element_index")
            else:
                element["_element_box_index"] = index
        return elements

    def _capture_element_visibility(
        self,
        page: Any,
        elements: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Check runtime visibility of each scraped element using Playwright is_visible().

        This adds an 'is_visible' boolean field to each element dict. Elements that are
        hidden (e.g., behind sliders, in collapsed menus, or display:none) will have
        is_visible=False, allowing the placeholder resolver to prefer visible candidates.

        Note: This runs in the subprocess after networkidle, so JS-rendered state is captured.
        """
        for element in elements:
            selector = str(element.get("selector", "")).strip()
            if not selector:
                element["is_visible"] = True  # No selector — assume visible (safe default)
                continue
            try:
                loc = page.locator(selector).first
                if loc.count() == 0:
                    # Missing selector (e.g. a synthetic ARIA-only container): the old
                    # is_disabled() call waited its default 30 s timeout per element and
                    # marked the element visible in the exception handler; keep that
                    # fallback without the wait (d-0363: 2 missing selectors = 60 s,
                    # past the scraper subprocess bound).
                    element["is_visible"] = True
                    element["disabled"] = False
                    continue
                element["is_visible"] = bool(loc.is_visible())
                try:
                    element["disabled"] = bool(loc.is_disabled(timeout=1000))
                except Exception:
                    element["disabled"] = False
            except Exception:
                # If visibility check fails (e.g., invalid selector), default to True
                # rather than blocking the pipeline. The resolver's scoring still applies.
                element["is_visible"] = True
                element["disabled"] = False
        return elements

    @staticmethod
    def _normalise_href(base_url: str, href: str) -> str:
        """Return an absolute href when the value looks navigable."""
        cleaned_href = href.strip()
        if not cleaned_href or cleaned_href.startswith(("#", "javascript:", "mailto:", "tel:")):
            return ""
        return urljoin(base_url, cleaned_href)

    @staticmethod
    def _join_classes(tag: Any) -> str:
        """Return CSS class names as a single space-delimited string."""
        class_value = tag.get_attribute("class")
        return class_value.strip() if class_value else ""

    @staticmethod
    def _remove_consent_overlays(html: str) -> str:
        """Remove common consent/cookie overlay elements from HTML before extraction.

        This prevents consent frameworks (IAB GVL, cookie banners, etc.) from
        polluting the element list with hundreds of vendor/consent UI elements
        that drown out real page content.
        """
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")

        # Patterns that match consent overlay containers
        consent_selectors = [
            # IAB Global Vendor List overlays
            '[id^="fc-preference"]',
            # OneTrust / IAB consent framework — class-based markup (the DOM keeps
            # the preference center + vendor list hidden but present, so ID-based
            # selectors alone miss hundreds of .fc-* elements).
            '[class*="fc-"]',
            '[id*="onetrust"]',
            '[class*="onetrust"]',
            # Common consent modal patterns (more specific to avoid false positives)
            'div[id*="consent"][role="dialog"]',
            'div[id*="cookie"][role="dialog"]',
            'div[class*="consent"][role="dialog"]',
            'div[class*="cookie"][role="dialog"]',
            'section[class*="consent"]',
            'section[class*="cookie"]',
            # Specific framework classes
            ".cc-window",
            ".cc-banner",
            ".cc-modal",
            # Generic overlay dismiss (only if they have a role or look like a banner)
            "div[aria-label*='Consent']",
            "div[aria-label*='cookie']",
        ]

        for selector in consent_selectors:
            for element in soup.select(selector):
                element.decompose()

        # Also remove script/style elements that are part of consent modals
        for script in soup.find_all("script"):
            text = script.get_text("", strip=True)
            if "fc-preference" in text or "consent" in text.lower():
                script.decompose()

        return str(soup)

    @staticmethod
    def _get_direct_text(tag: Any) -> str:
        """Get only direct text content of a tag, not inherited from children.

        Used for B-019 display elements to avoid container divs inheriting
        all descendant text (e.g. <div class=login_container> containing
        form fields would get all their text via get_text()).
        """
        parts: list[str] = []
        for child in tag.children:
            if hasattr(child, "name") and child.name is None:
                # Text node (not a tag)
                parts.append(str(child))
        return " ".join(parts).strip()

    @staticmethod
    def _build_element_dict(
        tag: Any,
        base_url: str,
        labels: dict[str, str],
        id_to_text: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """Build a scraped element dict from a BeautifulSoup tag.

        Shared between the interactive and display (B-019) extraction passes.
        """

        href = PageScraper._normalise_href(base_url, str(tag.get("href", "")))

        selector = ""

        # 1. ID (most specific)
        if tag.get("id"):
            selector = f"#{tag.get('id')}"

        # 2. Test-oriented data attributes (standalone)
        if not selector:
            for attribute in ("data-testid", "data-test", "data-qa"):
                val = tag.get(attribute)
                if val:
                    selector = f'[{attribute}="{val}"]'
                    break

        # 3. Other data attributes with tag+class context
        if not selector:
            for attribute in ("data-product-id",):
                val = tag.get(attribute)
                if val:
                    class_list = tag.get("class")
                    classes = " ".join(class_list) if isinstance(class_list, list) else str(class_list or "")
                    tag_name = tag.name
                    if classes:
                        class_part = build_dot_classes(classes)
                        selector = f'{tag_name}{class_part}[{attribute}="{val}"]'
                    else:
                        selector = f'{tag_name}[{attribute}="{val}"]'
                    break

        # 4. href for links
        # CSS attribute selectors match the LITERAL attribute value, so use the
        # raw href exactly as written in the markup. Emitting the parsed path
        # (the old behaviour) made absolute links unmatchable — B-065.
        if not selector and tag.name == "a" and href:
            raw_href = str(tag.get("href", "")).strip()
            if raw_href and '"' not in raw_href:
                selector = f'a[href="{raw_href}"]'

        # 5. Name attribute
        if not selector and tag.get("name"):
            selector = f'{tag.name}[name="{tag.get("name")}"]'

        # 6. Class names (each token CSS-escaped so Tailwind variant classes
        # like hover:text-amber-200 stay a single matchable class — B-065)
        if not selector:
            class_list = tag.get("class")
            classes = " ".join(class_list) if isinstance(class_list, list) else str(class_list or "")
            if classes:
                selector = build_dot_classes(classes)

        # 7. Tag name fallback
        if not selector:
            selector = tag.name

        # Try to get text content from various sources
        text_content = tag.get_text(" ", strip=True)

        # B-019: For SVG elements, also check <title> and <desc> children
        if tag.name in ("svg", "title", "desc") and not text_content:
            title_child = tag.find("title")
            if title_child:
                text_content = title_child.get_text(" ", strip=True)
            if not text_content:
                desc_child = tag.find("desc")
                if desc_child:
                    text_content = desc_child.get_text(" ", strip=True)

        # B-019: Check label (from <label> tag with for attribute)
        tag_id = tag.get("id")
        if not text_content and tag_id and tag_id in labels:
            text_content = labels[str(tag_id)]

        # B-019: Resolve aria-labelledby and aria-describedby
        if not text_content and id_to_text is not None:
            aria_labelledby = tag.get("aria-labelledby")
            if aria_labelledby:
                # Split by spaces (aria-labelledby can reference multiple IDs)
                labelledby_ids = str(aria_labelledby).split()
                texts = []
                for ref_id in labelledby_ids:
                    if ref_id in id_to_text:
                        texts.append(id_to_text[ref_id])
                if texts:
                    text_content = " ".join(texts)

            # If still no text, try aria-describedby
            if not text_content:
                aria_describedby = tag.get("aria-describedby")
                if aria_describedby:
                    describedby_ids = str(aria_describedby).split()
                    texts = []
                    for ref_id in describedby_ids:
                        if ref_id in id_to_text:
                            texts.append(id_to_text[ref_id])
                    if texts:
                        text_content = " ".join(texts)

        # B-021: Check if element is inside a modal overlay
        in_modal = False
        parent = tag.parent
        while parent:
            parent_classes = parent.get("class")
            parent_id = parent.get("id", "")
            if isinstance(parent_classes, list) and any("modal" in cls for cls in parent_classes):
                in_modal = True
                break
            if isinstance(parent_id, str) and "modal" in parent_id.lower():
                in_modal = True
                break
            parent = parent.parent

        # B-024: For <select> elements, prefer the <label for="..."> text
        # as accessible_name. Select elements often have generic placeholder
        # option text ("Select...") while the label carries the real name
        # ("Scheme", "Occupation"). The accessibility enricher won't overwrite
        # if this is already set.
        accessible_name = ""
        if tag.name == "select" and tag.get("id") and str(tag.get("id")) in labels:
            accessible_name = labels[str(tag.get("id"))]

        # AI-037: For radio/checkbox inputs wrapped in a <label>, use the
        # label text as accessible_name. Unlike <label for=...>, wrapping
        # labels have no id reference — the input is a child of the label.
        # Radios otherwise capture no accessible name (they carry only
        # name+value), which starves the resolver of the human-readable label
        # (e.g. "Social, Domestic & Pleasure").
        if (
            not accessible_name
            and tag.name == "input"
            and str(tag.get("type", "")).strip().lower() in ("radio", "checkbox")
        ):
            wrapped_label = tag.find_parent("label")
            if wrapped_label is not None:
                label_text = wrapped_label.get_text(" ", strip=True)
                if label_text:
                    accessible_name = label_text

        return {
            "selector": selector,
            "text": text_content,
            "tag": tag.name,
            "role": str(tag.get("role", tag.get("type", tag.name))),
            "href": href,
            "raw_href": str(tag.get("href", "")).strip(),
            "title": str(tag.get("title", "")).strip(),
            "alt": str(tag.get("alt", "")).strip(),
            "aria_label": str(tag.get("aria-label", "")).strip(),
            "data_test": str(tag.get("data-test", "")).strip(),
            "name": str(tag.get("name", "")).strip(),
            "id": str(tag.get("id", "")).strip(),
            "classes": " ".join(_class_attr) if isinstance(_class_attr := tag.get("class"), list) else "",
            "value": str(tag.get("value", "")).strip(),
            "placeholder": str(tag.get("placeholder", "")).strip(),
            "accessible_name": accessible_name,
            "is_visible": True,
            "in_modal": in_modal,
            # j-0440: the nearest heading that introduces the element's container - the
            # section caption the correspondence gate reads (element_heading).
            "heading": _nearest_heading(tag),
        }

    def _extract_elements_from_html(self, html: str, base_url: str = "") -> list[dict[str, Any]]:
        """Extract elements from rendered HTML, removing consent overlays first.

        Consent overlays (IAB GVL, cookie banners) are stripped before element
        extraction so they don't pollute the selector list.
        """
        from bs4 import BeautifulSoup

        # Remove consent overlays before extracting elements in auto-dismiss mode.
        # Leave-as-is keeps the banner in the scraped element list so a test can
        # still see and act on it.
        clean_html = self._remove_consent_overlays(html) if self.consent_mode == CONSENT_MODE_AUTO_DISMISS else html
        soup = BeautifulSoup(clean_html, "html.parser")
        elements: list[dict[str, Any]] = []
        interactive_tags = ["button", "a", "input", "select", "textarea"]

        # B-019: Display elements — headings, text-bearing containers, data-test elements, and SVG.
        # Captured separately so ASSERT placeholders have non-interactive candidates.
        display_tags = [
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "p",
            "span",
            "strong",
            "div",
            "section",
            "main",
            "article",
            "svg",
            "title",
            "desc",
            # B-090/B-092: images carry their identity in the alt attribute;
            # without them an image criterion has no candidate to resolve to.
            "img",
        ]

        labels: dict[str, str] = {}
        for label in soup.find_all("label"):
            for_id = label.get("for")
            if for_id:
                labels[str(for_id)] = label.get_text(" ", strip=True)

        # B-019: Resolve aria-labelledby and aria-describedby references
        # Create a map of element IDs to their text content
        id_to_text: dict[str, str] = {}
        for element in soup.find_all(id=True):
            elem_id = str(element.get("id", ""))
            if elem_id:
                # Try to get meaningful text from the element
                text = element.get_text(" ", strip=True)
                if not text:
                    # If element has no text, check for title/desc children (for SVG)
                    title_child = element.find("title")
                    if title_child:
                        text = title_child.get_text(" ", strip=True)
                    else:
                        desc_child = element.find("desc")
                        if desc_child:
                            text = desc_child.get_text(" ", strip=True)
                if text:
                    id_to_text[elem_id] = text

        for tag in soup.find_all(interactive_tags):
            elem_dict = self._build_element_dict(tag, base_url, labels, id_to_text)
            if elem_dict is not None:
                elements.append(elem_dict)

        # B-019: Second pass — capture display elements (headings, text containers, SVG).
        # These give ASSERT placeholders non-interactive candidates to match.
        # Skip elements already captured (by id + selector) to avoid duplicates.
        captured_ids: set[str] = set()
        for el in elements:
            eid = el.get("id", "")
            if eid:
                captured_ids.add(eid)

        for tag in soup.find_all(display_tags):
            # Skip if already captured as interactive (same id)
            tag_id = tag.get("id")
            if tag_id and tag_id in captured_ids:
                continue

            data_test = str(tag.get("data-test", "")).strip()

            # For <div> without data-test, use direct text only to avoid
            # container divs inheriting all descendant text.
            if tag.name == "div" and not data_test:
                direct_text = self._get_direct_text(tag)
                # Only keep divs that have meaningful direct text
                if len(direct_text) < 3:
                    # AI-037: but keep divs with an explicit id — clickable
                    # container divs (card-option pattern: #productCar,
                    # #paymentFull, #quoteSuccess) carry their semantics in
                    # child headings, and B-025 resolution depends on them.
                    if not tag.get("id"):
                        continue
            else:
                # Headings, spans, SVG, title, desc — use full text (they're leaf elements)
                direct_text = tag.get_text(" ", strip=True)
                # For SVG, also check title/desc
                if not direct_text and tag.name in ("svg", "title", "desc"):
                    title_child = tag.find("title")
                    if title_child:
                        direct_text = title_child.get_text(" ", strip=True)
                    if not direct_text:
                        desc_child = tag.find("desc")
                        if desc_child:
                            direct_text = desc_child.get_text(" ", strip=True)

            # For all elements, use full text for the element dict
            # (needed for matching), but use direct text for filtering
            text_content = tag.get_text(" ", strip=True)
            if not text_content and tag.name in ("svg", "title", "desc"):
                title_child = tag.find("title")
                if title_child:
                    text_content = title_child.get_text(" ", strip=True)
                if not text_content:
                    desc_child = tag.find("desc")
                    if desc_child:
                        text_content = desc_child.get_text(" ", strip=True)

            # AI-037: divs with an explicit id are kept even without direct
            # text (clickable card containers, e.g. #productCar); otherwise
            # require meaningful direct text.
            has_div_id = tag.name == "div" and bool(tag.get("id"))
            is_image = tag.name == "img"
            if len(direct_text) < 3 and not data_test and not has_div_id and not is_image:
                continue

            # Skip text that's too long — likely a container, not a leaf element.
            # An image is a leaf by definition, so its (possibly long) alt is kept.
            if not is_image and len(text_content) > 300:
                continue

            elem_dict = self._build_element_dict(tag, base_url, labels, id_to_text)
            if elem_dict is not None:
                elements.append(elem_dict)

        # Enrich elements with visual and contextual metadata
        elements = ElementEnricher.enrich_batch(elements)

        return elements

    def _extract_elements_from_aria(self, page: Page, bs4_elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Hybrid extraction: merge ARIA semantics into BS4 elements.

        BS4 provides CSS selectors, IDs, data-test, classes — the
        structural attributes the resolver needs.  ARIA provides
        computed accessible_name, role, placeholder, value — the
        semantics BS4 misses.  This method merges both:

        1. Run ARIA snapshot → get semantic elements
        2. For each BS4 element, find best ARIA match by text
        3. Copy accessible_name, computed_role, placeholder, value
        4. Append ARIA-only elements (visible to AX tree but no BS4 match)

        Args:
            page: Playwright Page for aria_snapshot().
            bs4_elements: Elements from _extract_elements_from_html().

        Returns:
            BS4 elements enriched with ARIA semantics.
        """
        try:
            yaml_text = page.aria_snapshot(boxes=True)
            aria_elements = parse_aria_snapshot(yaml_text)
        except Exception as e:
            self._debug(f"ARIA snapshot failed: {e} — keeping BS4 only")
            return bs4_elements

        if not aria_elements:
            return bs4_elements

        # Index ARIA elements by normalized text for O(1) lookup
        aria_by_text: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        for i, ae in enumerate(aria_elements):
            key = _norm_match_key(ae.get("text", "") or ae.get("accessible_name", ""))
            if key:
                aria_by_text.setdefault(key, []).append((i, ae))

        used_aria: set[int] = set()

        # Pass 1: Enrich BS4 elements with ARIA semantics
        for be in bs4_elements:
            bs4_text = _norm_match_key(be.get("text", ""))
            bs4_role = be.get("role", "")

            # Find best ARIA match
            match = _find_aria_match(bs4_text, bs4_role, aria_by_text, used_aria)
            if match is not None:
                idx, ae = match
                # Copy semantics from ARIA → BS4 (never overwrite existing)
                _merge_aria_into_bs4(be, ae)
                used_aria.add(idx)

        # Pass 2: Append ARIA-only container elements that BS4 misses.
        # Only append group/generic/region containers with accessible names —
        # these are clickable card divs, form sections, etc. that BS4 skips
        # because they lack interactive HTML tags or ARIA roles in the source.
        # Appended at end so BS4 elements (with CSS selectors) are tried first.
        _appendable_roles = {"group", "generic", "region"}
        for i, ae in enumerate(aria_elements):
            if i in used_aria:
                continue
            role = ae.get("role", "")
            if role not in _appendable_roles:
                continue
            name = ae.get("accessible_name", "")
            if not name or len(name) < 3:
                continue
            # Add a synthetic id from the accessible name (snake_case)
            synthetic_id = name.lower().replace(" ", "_")[:40]
            ae["id"] = synthetic_id
            ae["selector"] = f"#{synthetic_id}"
            # AI-037: mark as synthetic so scorers can deprioritise these
            # ARIA-only containers vs real DOM elements (they are not real
            # click targets — B-025's container bonus must not apply).
            ae["synthetic_id"] = True
            bs4_elements.append(ae)
        # Note: bs4_elements are already enriched by _extract_elements_from_html.
        # ARIA-only appended elements get their bbox from the ARIA tree directly.
        # No need to call ElementEnricher.enrich_batch() again.

        return bs4_elements

    async def scrape_all(self, urls: list[str]) -> dict[str, tuple[list[dict[str, Any]], str | None, str]]:
        """Scrape multiple URLs using the Playwright browser."""
        results: dict[str, tuple[list[dict[str, Any]], str | None, str]] = {}
        for url in urls:
            results[url] = self._scrape_url_via_subprocess(url)
        return results


def _subprocess_entrypoint() -> None:
    """Entry point when this module is run as a subprocess with --scrape flag.

    Reads a JSON payload from stdin, runs the sync Playwright scrape, and
    writes a JSON result to stdout. This isolates Playwright from any existing
    asyncio event loop (e.g. Streamlit's), avoiding Windows NotImplementedError.
    """
    payload = json.loads(sys.stdin.read())
    url = payload["url"]
    timeout_ms = payload.get("timeout_ms", 30000)
    consent_mode = str(payload.get("consent_mode", "auto-dismiss") or "auto-dismiss")

    scraper = PageScraper(timeout_ms=timeout_ms, consent_mode=consent_mode)
    scrape_result = scraper._scrape_url_sync_result(url)

    result = {
        "elements": scrape_result.elements,
        "a11y_snapshot": scrape_result.a11y_snapshot or {},
        "error": scrape_result.error,
        "final_url": scrape_result.final_url or url,
        "title": scrape_result.title,
        "html_snippet": scrape_result.html_snippet,
        "element_boxes": scrape_result.element_boxes or [],
        "screenshot_base64": base64.b64encode(scrape_result.screenshot_bytes).decode("ascii")
        if scrape_result.screenshot_bytes
        else "",
    }
    print(json.dumps(result))


if __name__ == "__main__":
    if "--scrape" in sys.argv:
        _subprocess_entrypoint()
