"""j-0466 / d-0354 and d-0355: price forms and product names vs prices.

d-0354: ``assert_section_has_price`` knew only three currency symbols, so a
valid ``Rs. 500`` price failed and the error dumped raw tabs/newlines.

d-0355: the 16 Dec fixture's TC01.01 generated ``assert_visible(.text-center.title)``
for product list, product names and product prices. The heading "All Products"
won all three on the shared word "product". The product-name and product-price
checks must resolve to product-name and price elements instead.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.content_scoping import (
    is_price_element,
    is_product_name_criterion,
    is_product_name_element,
    is_product_price_criterion,
    kind_matches,
    scope_pages_to_product_names,
    scope_pages_to_product_prices,
)
from src.element_matcher import ElementMatcher
from src.evidence_tracker import EvidenceTracker
from src.locator_builder import build_robust_locator
from src.placeholder_resolver import PlaceholderResolver
from src.placeholder_scorers import PlaceholderScorer
from src.price_text import find_price_amount, has_price_amount

ROOT = Path(__file__).resolve().parent.parent
PRODUCTS_FIXTURE = ROOT / "fixtures" / "automationexercise_products_elements.json"
PRODUCTS_URL = "https://automationexercise.com/products"
TC01_01_CRITERION = (
    "Navigate to https://automationexercise.com/products and verify the product "
    "list is displayed with product names and prices"
)


def _fixture_elements() -> list[dict[str, Any]]:
    payload = json.loads(PRODUCTS_FIXTURE.read_text(encoding="utf-8"))
    elements: list[dict[str, Any]] = payload["elements"]
    return elements


# ---------------------------------------------------------------------------
# d-0354 - price forms and readable failure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Rs. 500", "Rs. 500"),
        ("Rs.500", "Rs.500"),
        ("Rs 500", "Rs 500"),
        ("INR 1200", "INR 1200"),
        ("\u20b91,499", "\u20b91,499"),
        ("\u20b9 1,499", "\u20b9 1,499"),
        ("$27.00", "$27.00"),
        ("$0", "$0"),
        ("\u00a3399", "\u00a3399"),
        ("\u20ac9,99", "\u20ac9,99"),
        ("USD 12.50", "USD 12.50"),
        ("500 INR", "500 INR"),
        ("10 EUR", "10 EUR"),
        ("500\u20b9", "500\u20b9"),
    ],
)
def test_common_price_forms_are_recognised(text: str, expected: str) -> None:
    assert has_price_amount(text) is True
    assert find_price_amount(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Blue Top",
        "500",
        "All Products",
        "USDA 10",
        "Quantity 1",
        "price on request",
        "1,299.00",
    ],
)
def test_text_without_a_currency_marker_is_not_a_price(text: str) -> None:
    assert has_price_amount(text) is False
    assert find_price_amount(text) is None


def _price_tracker(tmp_path: Path, text: str) -> EvidenceTracker:
    page = MagicMock()
    page.url = "https://example.com"
    heading = MagicMock()
    container = MagicMock()
    container.count.return_value = 1
    container.first.text_content.return_value = text
    chain = MagicMock()
    chain.filter.return_value = chain
    chain.last = container
    page.locator.side_effect = lambda sel: heading if ":has-text(" in sel else chain
    tracker = EvidenceTracker(page, "test_b092_price", evidence_root=tmp_path)
    tracker.journey_hooked = True
    return tracker


@pytest.mark.parametrize("price_text", ["Rs. 500", "INR 500", "\u20b9500", "500 INR", "$27.00", "\u00a3399"])
def test_assert_section_has_price_accepts_common_currency_forms(tmp_path: Path, price_text: str) -> None:
    tracker = _price_tracker(tmp_path, f"Blue Top {price_text} per item")
    tracker.assert_section_has_price("Blue Top", label="Blue Top price")
    assert tracker.steps[-1]["result"]["status"] == "passed"


def test_assert_section_has_price_failure_names_what_it_looked_for(tmp_path: Path) -> None:
    tracker = _price_tracker(tmp_path, "Blue Top\t\t\nunlimited\n\nruns for free")
    tracker.assert_section_has_price("Blue Top", label="Blue Top price")  # recorded, not raised
    error = str(tracker.steps[-1]["result"]["error"])
    assert "shows no price" in error
    assert "Looked for an amount with a currency symbol or code" in error
    assert "Rs. 500" in error and "INR 10" in error
    # The old message dumped raw text with tabs and newlines.
    assert "\t" not in error and "\n" not in error
    assert 'Section text: "Blue Top unlimited runs for free".' in error


def test_assert_section_has_price_rejects_a_bare_number(tmp_path: Path) -> None:
    tracker = _price_tracker(tmp_path, "Blue Top 500 quantity 1")
    tracker.assert_section_has_price("Blue Top", label="Blue Top price")  # recorded, not raised
    assert "shows no price" in tracker.journey_summary()


# ---------------------------------------------------------------------------
# d-0355 - names and prices resolve to their own elements, not the heading
# ---------------------------------------------------------------------------


def test_fixture_heading_is_not_a_name_or_price_element() -> None:
    elements = _fixture_elements()
    heading = next(e for e in elements if e["text"] == "All Products")
    assert not is_product_name_element(heading)
    assert not is_price_element(heading)
    assert not kind_matches("product names", heading)
    assert not kind_matches("product prices", heading)


def test_fixture_product_names_are_names_not_prices_or_messages() -> None:
    elements = _fixture_elements()
    names = [
        e
        for e in elements
        if e["tag"] == "p" and e["text"] in {"Blue Top", "Men Tshirt", "Cotton Mull Embroidered Dress"}
    ]
    for element in names:
        assert is_product_name_element(element), element
        assert not is_price_element(element), element
    message = next(e for e in elements if e["selector"] == ".text-center")
    assert not is_product_name_element(message), "the add-to-cart message is not a product name"
    ad_span = next(e for e in elements if e["text"] == "T-shirt designs")
    assert not is_product_name_element(ad_span), "an ad label with no identity is not a product name"


def test_fixture_prices_are_price_elements() -> None:
    elements = _fixture_elements()
    prices = [e for e in elements if e["tag"] == "h2" and e["text"].startswith("Rs.")]
    assert prices
    for element in prices:
        assert is_price_element(element), element
        assert not is_product_name_element(element), element


def test_fixture_scoping_sends_names_and_prices_to_their_kinds() -> None:
    elements = _fixture_elements()
    pages = {PRODUCTS_URL: elements}
    assert is_product_name_criterion("product names")
    assert is_product_price_criterion("product prices")
    assert not is_product_name_criterion("product name and price")
    assert not is_product_price_criterion("product name and price")

    name_pages = scope_pages_to_product_names("ASSERT", "product names", pages)
    price_pages = scope_pages_to_product_prices("ASSERT", "product prices", pages)

    name_texts = {e["text"] for e in name_pages[PRODUCTS_URL]}
    price_texts = {e["text"] for e in price_pages[PRODUCTS_URL]}
    assert name_texts == {"Blue Top", "Men Tshirt", "Cotton Mull Embroidered Dress"}
    assert price_texts == {"Rs. 500", "Rs. 400", "Rs. 1190"}
    assert "All Products" not in name_texts and "All Products" not in price_texts


def test_fixture_description_scoring_beats_the_shared_heading_word() -> None:
    elements = _fixture_elements()
    heading = next(e for e in elements if e["text"] == "All Products")
    name = next(e for e in elements if e["text"] == "Blue Top")
    price = next(e for e in elements if e["text"] == "Rs. 500")
    name_score = PlaceholderScorer.compute_element_score("ASSERT", "product names", name, "p", match_threshold=1)
    price_score = PlaceholderScorer.compute_element_score("ASSERT", "product prices", price, "h2", match_threshold=1)
    heading_name_score = PlaceholderScorer.compute_element_score(
        "ASSERT", "product names", heading, heading["selector"], match_threshold=1
    )
    heading_price_score = PlaceholderScorer.compute_element_score(
        "ASSERT", "product prices", heading, heading["selector"], match_threshold=1
    )
    assert name_score is not None and price_score is not None
    assert name_score > (heading_name_score or 0)
    assert price_score > (heading_price_score or 0)


def test_fixture_resolver_selects_a_product_name_and_a_product_price() -> None:
    elements = _fixture_elements()
    matcher = ElementMatcher(PlaceholderResolver())
    expected_names = {"Blue Top", "Men Tshirt", "Cotton Mull Embroidered Dress"}
    expected_prices = {"Rs. 500", "Rs. 400", "Rs. 1190"}

    async def resolve(description: str) -> dict[str, Any] | None:
        return await matcher._find_best_element_for_current_page(
            "ASSERT",
            description,
            PRODUCTS_URL,
            {PRODUCTS_URL: elements},
            criterion=TC01_01_CRITERION,
        )

    name_result = asyncio.run(resolve("product names"))
    price_result = asyncio.run(resolve("product prices"))
    assert name_result is not None, "product names did not resolve in the fixture"
    assert price_result is not None, "product prices did not resolve in the fixture"

    assert name_result["selector"] == "p"
    assert name_result["text"] in expected_names
    assert build_robust_locator(name_result, elements) == f'p:has-text("{name_result["text"]}")'

    assert price_result["selector"] == "h2"
    assert price_result["text"] in expected_prices
    assert build_robust_locator(price_result, elements) == f'h2:has-text("{price_result["text"]}")'

    assert name_result["selector"] != ".title.text-center"
    assert price_result["selector"] != ".title.text-center"
    assert (name_result["selector"], name_result["text"]) != (price_result["selector"], price_result["text"])
    assert "All Products" not in (name_result.get("text"), price_result.get("text"))
