"""t-1917 / j-0440: the section heading now has a producer - the scraper records it.

The correspondence gate reads the nearest heading that introduces the element's container
(ResolvedAssertion.element_heading), but nothing filled the heading in production: the scraper
recorded parent_text only, and only when an HTML snippet was passed. These tests pin the
producer and the refusal the owner's example rests on:

* an element under ``<h2>Newsletter signup</h2>`` gets that heading;
* an element with no heading above it gets none;
* a heading in a sibling card is not borrowed;
* the planted newsletter element under its heading is refused even when its section text is
  empty - the heading alone contradicts "added to cart";
* the scraped dict's heading reaches the verdict through the orchestrator.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

from src.orchestrator import TestOrchestrator  # noqa: F401  (import side-effect: registry)
from src.pipeline_models import PageRequirement, PlaceholderUse, TestJourney, TestStep, VerificationStatus
from src.placeholder_orchestrator import PlaceholderOrchestrator
from src.scraper import PageScraper
from src.spec_analyzer import TestCondition
from src.verification_strength import ResolvedAssertion, criterion_mismatch_reason

ADDED_TO_CART = "Verify a confirmation message appears indicating the product was added to cart"
ADDED_TO_CART_EXPECTED = "Confirmation message visible"

NEWSLETTER_HTML = """<html><body>
<section><h2>Newsletter signup</h2>
  <form><input id="email" type="email"/><button id="subscribe">Subscribe</button></form>
</section>
</body></html>"""

NO_HEADING_HTML = """<html><body>
<div><button id="buy">Buy now</button></div>
</body></html>"""

CARD_HTML = """<html><body>
<section><h2>Cards</h2>
  <div class="card"><h3>Card A</h3><button id="buy-a">Buy A</button></div>
  <div class="card2"><button id="buy-b">Buy B</button></div>
</section>
</body></html>"""


def _elements(html: str) -> dict[str, dict[str, Any]]:
    scraper = PageScraper()
    elements = scraper._extract_elements_from_html(html, base_url="https://example.test/")
    return {str(el.get("selector") or el.get("id")): el for el in elements}


def test_an_element_under_a_heading_gets_that_heading() -> None:
    elements = _elements(NEWSLETTER_HTML)
    button = next(el for key, el in elements.items() if key in ("#subscribe", "button"))
    assert button.get("heading") == "Newsletter signup", button.get("heading")


def test_an_element_with_no_heading_above_it_gets_none() -> None:
    elements = _elements(NO_HEADING_HTML)
    button = next(el for key, el in elements.items() if key in ("#buy", "button"))
    assert button.get("heading") == ""


def test_a_heading_in_a_sibling_card_is_not_borrowed() -> None:
    """buy-a sits in Card A; buy-b sits in a heading-less sibling card -> the section heading."""
    elements = _elements(CARD_HTML)
    buy_a = next(el for key, el in elements.items() if key == "#buy-a")
    buy_b = next(el for key, el in elements.items() if key == "#buy-b")
    assert buy_a.get("heading") == "Card A"
    assert buy_b.get("heading") == "Cards", "borrowed a heading from another card"


def test_the_planted_newsletter_element_is_refused_via_the_heading_alone() -> None:
    """Section text emptied: the heading still contradicts the criterion."""
    reason = criterion_mismatch_reason(
        ResolvedAssertion(
            description="confirmation message",
            resolved_value="'#success-subscribe'",
            criterion=ADDED_TO_CART,
            expected=ADDED_TO_CART_EXPECTED,
            element_text="You have been successfully subscribed!",
            element_id="success-message-subscribe",
            element_label="confirmation message",
            element_tag="div",
            element_section="",  # emptied on purpose
            element_heading="Newsletter signup",
            element_visible=True,
            element_action="CLICK Add to cart",
        )
    )
    assert reason is not None, "the heading did not refuse the newsletter element"
    assert "match the criterion" in reason


def test_the_scraped_heading_reaches_the_verdict_through_the_orchestrator() -> None:
    condition = TestCondition(
        id="TC01.04",
        type="happy_path",
        text=ADDED_TO_CART,
        expected=ADDED_TO_CART_EXPECTED,
        source="Criterion 4",
    )
    scraped_element = {
        "selector": "#success-subscribe",
        "tag": "div",
        "id": "success-message-subscribe",
        "text": "confirmation message",  # a word overlaps the criterion
        "aria_label": "confirmation message",
        "heading": "Newsletter signup",
    }
    skeleton = "def test_tc01_04(page):\n    page.assert_visible('{{ASSERT:confirmation message}}')\n"
    token = "{{ASSERT:confirmation message}}"
    placeholder = PlaceholderUse(
        action="ASSERT", description="confirmation message", token=token, line_number=2, raw_line=token
    )
    journey = TestJourney(
        test_name="test_tc01_04",
        start_line=1,
        end_line=3,
        steps=[TestStep(line_number=2, raw_line=token, placeholders=[placeholder])],
    )
    orch = PlaceholderOrchestrator(starting_url="https://example.com/")
    orch._element_matcher.find_best_elements_batch = AsyncMock(  # type: ignore[method-assign]
        return_value=[scraped_element]
    )

    async def run() -> str:
        return await orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=[journey],
            page_requirements=[PageRequirement(keyword="home")],
            seed_urls=["https://example.com/"],
            scraped_data={"https://example.com/": [scraped_element]},
            scraped_errors={},
            conditions=[condition],
        )

    asyncio.run(run())
    verdict = orch.test_verification_verdicts[0]
    assert verdict.status == VerificationStatus.UNVERIFIED
    assert "may not match the criterion" in verdict.reason
