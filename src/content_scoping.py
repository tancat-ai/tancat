"""Element-kind scoping for content criteria (B-092).

A criterion that names an **image** ("the hero product screenshot", "the Noir
Art image") must resolve to an ``<img>``; a criterion that names a **headline**
must resolve to a heading. Session 7 measured the defect: "hero headline
visible" resolved to a hero paragraph, and "Noir Art image" resolved to the tab
button — the emitted assertion checked the wrong node.

The helpers here keep content-resolution criteria inside the right candidate
set and reject a resolution whose element kind contradicts the criterion, so
the pipeline skips honestly instead of checking the wrong element.
"""

from __future__ import annotations

import re
from typing import Any

from src.price_text import find_price_amount, has_price_amount

#: Page-level scans start with these — they are owned by the count/page-fact
#: classifier, not by element resolution.
_PAGE_LEVEL_PREFIXES: tuple[str, ...] = ("no ", "all ", "every ", "none ")

#: Nouns that name an image asset.
_IMAGE_NOUNS: tuple[str, ...] = (
    "image",
    "images",
    "img",
    "imgs",
    "screenshot",
    "screenshots",
    "artwork",
    "photo",
    "photos",
    "picture",
    "pictures",
    "thumbnail",
    "thumbnails",
    "logo",
    "logos",
)

#: Nouns that name a heading.
_HEADING_NOUNS: tuple[str, ...] = (
    "headline",
    "headlines",
    "heading",
    "headings",
    "title",
    "titles",
)

#: A generic request for product names ("product names", "item names").
_PRODUCT_NAME_RE = re.compile(r"\b(?:product|item)\s+names?\b", re.IGNORECASE)
#: A generic request for product prices ("product prices", "item price").
_PRODUCT_PRICE_RE = re.compile(r"\b(?:product|item)\s+prices?\b", re.IGNORECASE)

#: Page/UI copy that is never a product name candidate.
_GENERIC_NAME_TEXTS: frozenset[str] = frozenset(
    {
        "all products",
        "products",
        "product",
        "home",
        "cart",
        "view cart",
        "add to cart",
        "view product",
        "continue shopping",
        "checkout",
        "login",
        "signup / login",
    }
)
_NON_NAME_PHRASES: tuple[str, ...] = (
    "added to cart",
    "add to cart",
    "view cart",
    "shopping cart",
    "continue shopping",
    "cart is empty",
    "proceed to checkout",
    "online clothing store",
)
#: Ad annotations inserted over a product card are not product names.
_AD_SELECTOR_TERMS: tuple[str, ...] = (
    "google-anno",
    "google_anno",
    "adsbygoogle",
    "ad-slot",
    "advert",
)
_NAME_TAGS: frozenset[str] = frozenset(
    {"p", "span", "div", "li", "h3", "h4", "h5", "h6", "a", "strong", "b", "td", "label"}
)


def _lowered(description: str) -> str:
    return description.replace("_", " ").strip().lower()


def _has_noun(lowered: str, nouns: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(noun)}\b", lowered) for noun in nouns)


def is_image_criterion(description: str) -> bool:
    """Return True when the ASSERT description checks an image.

    "Noir Art image" → True. "hero product screenshot natural width" → True.
    "all images have alt" → False (a page-level scan, owned by the classifier).
    """
    lowered = _lowered(description)
    if not lowered or lowered.startswith(_PAGE_LEVEL_PREFIXES):
        return False
    if "natural width" in lowered or "broken image" in lowered:
        return True
    return _has_noun(lowered, _IMAGE_NOUNS)


def is_heading_criterion(description: str) -> bool:
    """Return True when the ASSERT description checks a heading.

    "hero headline visible" → True. "How It Works section" → False.
    """
    lowered = _lowered(description)
    if not lowered or lowered.startswith(_PAGE_LEVEL_PREFIXES):
        return False
    return _has_noun(lowered, _HEADING_NOUNS)


def is_image_element(element: dict[str, Any] | None) -> bool:
    """Return True when the scraped element is an ``<img>``."""
    if not element:
        return False
    tag = str(element.get("tag", "")).strip().lower()
    if tag == "img":
        return True
    role = str(element.get("role", "")).strip().lower()
    computed_role = str(element.get("computed_role", "")).strip().lower()
    if role == "img" or computed_role == "img":
        return True
    return str(element.get("selector", "")).strip().lower().startswith("img")


def is_heading_element(element: dict[str, Any] | None) -> bool:
    """Return True when the scraped element is a heading (h1–h6)."""
    if not element:
        return False
    tag = str(element.get("tag", "")).strip().lower()
    if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        return True
    role = str(element.get("role", "")).strip().lower()
    computed_role = str(element.get("computed_role", "")).strip().lower()
    return role == "heading" or computed_role == "heading"


def is_product_name_criterion(description: str) -> bool:
    """Return True when the ASSERT asks for product names (not a page heading or a price mix)."""
    lowered = _lowered(description)
    if not lowered or lowered.startswith(_PAGE_LEVEL_PREFIXES):
        return False
    if re.search(r"\bprice", lowered):
        return False
    return bool(_PRODUCT_NAME_RE.search(lowered))


def is_product_price_criterion(description: str) -> bool:
    """Return True when the ASSERT asks for product prices (not a named tier)."""
    lowered = _lowered(description)
    if not lowered or lowered.startswith(_PAGE_LEVEL_PREFIXES):
        return False
    return bool(_PRODUCT_PRICE_RE.search(lowered))


def _element_tag(element: dict[str, Any] | None) -> str:
    """Element tag from the scrape, or inferred from the selector."""
    if not element:
        return ""
    tag = str(element.get("tag", "")).strip().lower()
    if tag:
        return tag
    match = re.match(r"^([a-zA-Z][a-zA-Z0-9]*)", str(element.get("selector", "")).strip())
    return match.group(1).lower() if match else ""


def is_price_element(element: dict[str, Any] | None) -> bool:
    """Return True when an element's own text is essentially a price amount.

    A product card's price is ``<h2>Rs. 500</h2>``. A container whose merged
    text happens to mention a price is not a price element.
    """
    if not element:
        return False
    text = re.sub(r"\s+", " ", str(element.get("text", "") or "")).strip()
    if not text or len(text) > 40:
        return False
    match = find_price_amount(text)
    if not match:
        return False
    return len(match) >= len(text) * 0.5


def is_product_name_element(element: dict[str, Any] | None) -> bool:
    """Return True when an element looks like a product-name label.

    Product names on a listing are short text labels (``<p>Blue Top</p>``,
    ``<h4>Blue Top</h4>``). A page heading ("All Products"), a price, a control
    or a prose message never qualifies.
    """
    if not element:
        return False
    text = re.sub(r"\s+", " ", str(element.get("text", "") or "")).strip()
    if not text or len(text) > 90 or has_price_amount(text):
        return False
    tag = _element_tag(element)
    role = str(element.get("role", "")).strip().lower()
    computed_role = str(element.get("computed_role", "")).strip().lower()
    if tag in {"button", "input", "select", "textarea", "option", "img", "title", "meta", "h1", "h2"}:
        return False
    if role in {"button", "checkbox", "radio", "textbox", "img"} or computed_role in {
        "button",
        "checkbox",
        "radio",
        "textbox",
        "img",
    }:
        return False
    if tag not in _NAME_TAGS:
        return False
    selector = str(element.get("selector", "")).strip().lower()
    if any(term in selector for term in _AD_SELECTOR_TERMS):
        return False
    has_identity = bool(
        str(element.get("id", "")).strip()
        or str(element.get("data_test", "")).strip()
        or str(element.get("classes", "")).strip()
        or str(element.get("name", "")).strip()
    )
    if tag in {"span", "div", "li", "td", "label", "strong", "b"} and not has_identity:
        return False
    lowered = text.lower()
    if lowered in _GENERIC_NAME_TEXTS:
        return False
    if any(phrase in lowered for phrase in _NON_NAME_PHRASES):
        return False
    if len(lowered.split()) > 10:
        return False
    return True


def scope_pages_to_product_names(
    action: str,
    description: str,
    pages_data: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Narrow a "product names" ASSERT to product-name elements.

    Without this, the generic word "product" made the page heading "All
    Products" (.text-center.title) win all three checks (d-0355). When the
    scrape records a price beside a name (the element's ``heading`` is a price),
    that is the strongest product-name signal and only those candidates are
    kept. If no page has a name candidate, the pool is unchanged (honest miss).
    """
    if action != "ASSERT" or not is_product_name_criterion(description):
        return pages_data
    scoped = {
        url: [element for element in elements if is_product_name_element(element)]
        for url, elements in pages_data.items()
    }
    if not any(scoped.values()):
        return pages_data
    strong = {
        url: [element for element in elements if has_price_amount(str(element.get("heading", "") or ""))]
        for url, elements in scoped.items()
    }
    return strong if any(strong.values()) else scoped


def scope_pages_to_product_prices(
    action: str,
    description: str,
    pages_data: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Narrow a "product prices" ASSERT to elements whose text is a price."""
    if action != "ASSERT" or not is_product_price_criterion(description):
        return pages_data
    scoped = {
        url: [element for element in elements if is_price_element(element)] for url, elements in pages_data.items()
    }
    return scoped if any(scoped.values()) else pages_data


def kind_matches(description: str, element: dict[str, Any] | None) -> bool:
    """Return True when the element's kind is compatible with the criterion.

    An image criterion must resolve to an image; a heading criterion to a
    heading; a product-name/price criterion to a name/price element.
    Descriptions that name neither kind always pass.
    """
    if is_image_criterion(description) and not is_image_element(element):
        return False
    if is_heading_criterion(description) and not is_heading_element(element):
        return False
    if is_product_name_criterion(description) and not is_product_name_element(element):
        return False
    if is_product_price_criterion(description) and not is_price_element(element):
        return False
    return True


def scope_pages_to_images(
    action: str,
    description: str,
    pages_data: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Narrow an image criterion's candidate set to ``<img>`` elements.

    Returns ``pages_data`` unchanged when the description is not an image
    criterion or when no page has any image (a hard filter to an empty set
    would hide a genuinely absent image behind the same miss).
    """
    if action != "ASSERT" or not is_image_criterion(description):
        return pages_data
    scoped = {
        url: [element for element in elements if is_image_element(element)] for url, elements in pages_data.items()
    }
    if any(scoped.values()):
        return scoped
    return pages_data


def scope_pages_to_headings(
    action: str,
    description: str,
    pages_data: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Narrow a heading criterion's candidate set to heading elements.

    A "headline" criterion is scoped to ``h1`` specifically (the hero
    headline); a generic "heading" criterion to ``h1``–``h6``.
    """
    if action != "ASSERT" or not is_heading_criterion(description):
        return pages_data
    allowed = {"h1"} if "headline" in _lowered(description) else {"h1", "h2", "h3", "h4", "h5", "h6"}
    scoped = {
        url: [element for element in elements if str(element.get("tag", "")).strip().lower() in allowed]
        for url, elements in pages_data.items()
    }
    if any(scoped.values()):
        return scoped
    return pages_data


__all__ = [
    "is_heading_criterion",
    "is_heading_element",
    "is_image_criterion",
    "is_image_element",
    "is_price_element",
    "is_product_name_criterion",
    "is_product_name_element",
    "is_product_price_criterion",
    "kind_matches",
    "scope_pages_to_headings",
    "scope_pages_to_images",
    "scope_pages_to_product_names",
    "scope_pages_to_product_prices",
]
