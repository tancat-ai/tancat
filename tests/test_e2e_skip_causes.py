"""Regression tests for the three E2E skip causes (j-0484).

- eval-006: the whole-test criterion must not outrank a FILL step's own label
  (CVC resolved to Cardholder Name instead of #cvv).
- eval-005: hidden SPA later-step targets were fast-matched on a wrapper,
  duplicated as stripped journey records, and replayed as the discovery walk's
  unrelated #accountNext button; the generated test then skipped as hidden.
- eval-001: the specificity guard treated a cart count badge as one pinned item
  instance instead of an aggregate property.
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.element_matcher import ElementMatcher
from src.journey_models import ObservedStep, ObservedTrail
from src.journey_scraper import JourneyScraper
from src.orchestrator import TestOrchestrator
from src.pipeline_models import PlaceholderUse, TestJourney, TestStep
from src.placeholder_orchestrator import PlaceholderOrchestrator
from src.placeholder_resolver import PlaceholderResolver

URL = "http://localhost:8781/generated_tests/mock_insurance_site.html"


def _build(name: str, placeholders: list[tuple[str, str]]) -> tuple[str, TestJourney]:
    lines = [f"def {name}(page) -> None:"]
    steps: list[TestStep] = []
    for i, (action, description) in enumerate(placeholders, start=2):
        token = "{{" + f"{action}:{description}" + "}}"
        raw_line = f"    act({token})"
        lines.append(raw_line)
        steps.append(
            TestStep(
                line_number=i,
                raw_line=raw_line,
                placeholders=[
                    PlaceholderUse(
                        token=token, action=action, description=description, line_number=i, raw_line=raw_line
                    )
                ],
            )
        )
    skeleton = "\n".join(lines)
    journey = TestJourney(test_name=name, start_line=1, end_line=len(lines), steps=steps)
    return skeleton, journey


def _resolve(
    skeleton: str,
    journeys: list[TestJourney],
    scraped_data: dict[str, list[dict[str, Any]]],
    observed_trails: dict[str, ObservedTrail] | None = None,
) -> str:
    orch = PlaceholderOrchestrator(starting_url=URL)
    return asyncio.run(
        orch._replace_placeholders_sequentially(
            skeleton_code=skeleton,
            journeys=journeys,
            page_requirements=[],
            seed_urls=[URL],
            scraped_data=scraped_data,
            observed_trails=observed_trails,
        )
    )


def _insurance_elements() -> list[dict[str, Any]]:
    return [
        {
            "selector": "#page-product",
            "text": (
                "Select a Product Car Insurance Comprehensive cover for your vehicle "
                "Home Insurance Buildings contents cover Please select a product Back Next"
            ),
            "tag": "div",
            "role": "div",
            "id": "page-product",
            "classes": "page",
            "is_visible": False,
            "in_modal": False,
            "in_overlay": False,
            "heading": "Select a Product",
        },
        {
            "selector": "#productCar",
            "text": "Car Insurance Comprehensive cover for your vehicle",
            "tag": "div",
            "role": "div",
            "id": "productCar",
            "classes": "card-option",
            "is_visible": False,
            "in_modal": False,
            "in_overlay": False,
            "heading": "Select a Product",
        },
        {
            "selector": "h4",
            "text": "Car Insurance",
            "tag": "h4",
            "role": "h4",
            "id": "",
            "classes": "",
            "is_visible": False,
            "in_modal": False,
            "in_overlay": False,
            "heading": "Select a Product",
        },
        {
            "selector": "#accountNext",
            "text": "Next ->",
            "tag": "button",
            "role": "button",
            "id": "accountNext",
            "classes": "",
            "is_visible": True,
            "in_modal": False,
            "in_overlay": False,
            "heading": "Create Your Account",
        },
    ]


# ---------------------------------------------------------------------------
# eval-006 - criterion boost must not override a FILL step's own label
# ---------------------------------------------------------------------------


def test_criterion_boost_does_not_outrank_a_fill_step_label() -> None:
    """CVC must choose #cvv, not Cardholder Name from the criterion's word 'card'."""
    elements: list[dict[str, Any]] = [
        {
            "selector": "#card-name",
            "text": "Cardholder Name",
            "tag": "input",
            "role": "text",
            "id": "card-name",
            "name": "card-name",
            "is_visible": True,
        },
        {
            "selector": "#cvv",
            "text": "CVV",
            "tag": "input",
            "role": "text",
            "id": "cvv",
            "name": "cvv",
            "is_visible": True,
        },
    ]
    criterion = "Fill in the checkout form (name, email, address, city, zip, card details) and place the order"
    matcher = ElementMatcher(PlaceholderResolver(), None)
    result = asyncio.run(
        matcher.find_best_element_for_current_page(
            "FILL",
            "CVC",
            URL,
            {URL: elements},
            criterion=criterion,
            expected=criterion,
        )
    )
    assert result is not None
    assert result["selector"] == "#cvv"


# ---------------------------------------------------------------------------
# eval-005 - hidden SPA target selection, duplicate merge, replay, emission
# ---------------------------------------------------------------------------


def test_click_on_hidden_spa_card_skips_hidden_wrapper_and_unrelated_button() -> None:
    """Pass 1 must not fast-match the hidden #page-product wrapper."""
    matcher = ElementMatcher(PlaceholderResolver(), None)
    result = asyncio.run(
        matcher.find_best_element_for_current_page("CLICK", "Car Insurance", URL, {URL: _insurance_elements()})
    )
    assert result is not None
    assert result["selector"] == "#productCar", result


def test_merge_journey_selectors_marks_existing_records_instead_of_duplicating() -> None:
    existing = [
        {
            "selector": "#productCar",
            "text": "Car Insurance",
            "role": "div",
            "id": "productCar",
            "is_visible": True,
        }
    ]
    synthetic = [
        {
            "selector": "#productCar",
            "text": "Car Insurance",
            "role": "div",
            "is_visible": False,
            "_journey_discovered": "true",
        },
        {
            "selector": "#new-step",
            "text": "New step",
            "role": "button",
            "is_visible": True,
            "_journey_discovered": "true",
        },
    ]
    scraped: dict[str, list[dict[str, Any]]] = {URL: existing}
    TestOrchestrator._merge_journey_selectors(scraped, {URL: synthetic})
    assert len(scraped[URL]) == 2
    assert scraped[URL][0]["selector"] == "#productCar"
    assert scraped[URL][0]["id"] == "productCar"
    assert scraped[URL][0]["_journey_discovered"] == "true"
    assert scraped[URL][1]["selector"] == "#new-step"


def test_replay_keeps_the_card_when_the_trail_picked_unrelated_chrome() -> None:
    trail = ObservedTrail(
        steps=[
            ObservedStep(
                0,
                "click",
                description="Car Insurance",
                from_url=URL,
                to_url=URL,
                navigated=False,
                scraped=True,
                selector_used="#accountNext",
            )
        ]
    )
    skeleton, journey = _build("test_car_insurance", [("CLICK", "Car Insurance")])
    code = _resolve(skeleton, [journey], {URL: _insurance_elements()}, {"test_car_insurance": trail})
    assert "'#productCar'" in code, code
    assert "'#accountNext'" not in code, code
    assert "pytest.skip" not in code, code


def test_hidden_spa_later_step_control_is_emitted_not_refused() -> None:
    skeleton, journey = _build("test_car_insurance", [("CLICK", "Car Insurance")])
    code = _resolve(skeleton, [journey], {URL: _insurance_elements()})
    assert "evidence_tracker.click('#productCar'" in code, code
    assert "pytest.skip" not in code, code


def test_hidden_modal_control_is_still_refused() -> None:
    modal_elements = [
        {
            "selector": "#modal-submit",
            "text": "Submit",
            "tag": "button",
            "role": "button",
            "id": "modal-submit",
            "is_visible": False,
            "in_modal": True,
            "in_overlay": True,
            "heading": "Confirm",
        }
    ]
    skeleton, journey = _build("test_submit", [("CLICK", "Submit")])
    code = _resolve(skeleton, [journey], {URL: modal_elements})
    assert "evidence_tracker.click" not in code, code
    assert "pytest.skip" in code and "hidden" in code, code


def test_hidden_element_without_section_heading_is_still_refused() -> None:
    plain_hidden = [
        {
            "selector": "#quoteSubmit",
            "text": "Submit & Get Quote",
            "tag": "button",
            "role": "button",
            "id": "quoteSubmit",
            "is_visible": False,
        }
    ]
    skeleton, journey = _build("test_submit", [("CLICK", "Submit")])
    code = _resolve(skeleton, [journey], {URL: plain_hidden})
    assert "evidence_tracker.click" not in code, code
    assert "pytest.skip" in code and "hidden" in code, code


def test_select_fill_uses_accessible_label_and_camel_case_id() -> None:
    """Occupation resolves to #mainOccupation from its label/id, not its option text."""
    elements: list[dict[str, Any]] = [
        {
            "selector": "#title",
            "text": "Select... Mr Mrs Ms",
            "tag": "select",
            "role": "select",
            "id": "title",
            "accessible_name": "Title *",
            "is_visible": False,
            "heading": "Create Your Account",
        },
        {
            "selector": "#mainOccupation",
            "text": "Select... Accountant Administrator Engineer",
            "tag": "select",
            "role": "select",
            "id": "mainOccupation",
            "accessible_name": "Occupation *",
            "is_visible": False,
            "heading": "Drivers",
        },
    ]
    matcher = ElementMatcher(PlaceholderResolver(), None)
    result = asyncio.run(matcher.find_best_element_for_current_page("FILL", "Occupation", URL, {URL: elements}))
    assert result is not None
    assert result["selector"] == "#mainOccupation", result


def test_lookup_click_uses_camel_case_id() -> None:
    elements: list[dict[str, Any]] = [
        {
            "selector": "#lookupRegBtn",
            "text": "Look Up",
            "tag": "button",
            "role": "button",
            "id": "lookupRegBtn",
            "is_visible": False,
            "heading": "Vehicles",
        }
    ]
    matcher = ElementMatcher(PlaceholderResolver(), None)
    result = asyncio.run(matcher.find_best_element_for_current_page("CLICK", "Lookup", URL, {URL: elements}))
    assert result is not None
    assert result["selector"] == "#lookupRegBtn", result


def test_discovery_relevance_rejects_unrelated_next_button() -> None:
    next_button = {"text": "Next ->", "heading": "Create Your Account", "id": "accountNext", "role": "button"}
    assert JourneyScraper._element_matches_description(next_button, "Car Insurance") is False
    assert JourneyScraper._element_matches_description(next_button, "Create Account") is True
    tax_note = {"text": "Includes Insurance Premium Tax", "role": "div"}
    assert JourneyScraper._element_matches_description(tax_note, "Car Insurance") is False
    assert JourneyScraper._element_matches_description({"text": "Item", "id": "item"}, "Select item") is True


def test_replay_prefers_full_phrase_over_single_word_overlap() -> None:
    """A tax note shares one word (Insurance); the resolver's card names both."""
    tax_note: dict[str, Any] = {
        "selector": "div:has-text('Includes Insurance Premium Tax')",
        "text": "Includes Insurance Premium Tax",
        "tag": "div",
        "role": "div",
        "is_visible": True,
        "in_modal": False,
        "in_overlay": False,
        "heading": "Your Quote",
    }
    elements = [*_insurance_elements(), tax_note]
    trail = ObservedTrail(
        steps=[
            ObservedStep(
                0,
                "click",
                description="Car Insurance",
                from_url=URL,
                to_url=URL,
                navigated=False,
                scraped=True,
                selector_used=tax_note["selector"],
            )
        ]
    )
    skeleton, journey = _build("test_car_insurance", [("CLICK", "Car Insurance")])
    code = _resolve(skeleton, [journey], {URL: elements}, {"test_car_insurance": trail})
    assert "'#productCar'" in code, code
    assert "Includes Insurance Premium Tax" not in code, code
    assert "pytest.skip" not in code, code


def test_discovery_fill_roles_accept_date_and_time() -> None:
    assert {"date", "time", "spinbutton"} <= JourneyScraper._FILL_TARGET_ROLES


def test_discovery_fill_description_drops_the_value() -> None:
    assert JourneyScraper._discovery_match_description("fill", "Date of Birth:1990-05-15") == "Date of Birth"
    assert JourneyScraper._discovery_match_description("click", "Car Insurance") == "Car Insurance"


# ---------------------------------------------------------------------------
# t-2173 (d-0373) - the two regressions j-0484 introduced
# ---------------------------------------------------------------------------


def test_assert_value_without_a_known_value_falls_back_to_visible() -> None:
    """An exact-value check needs a known value; the criterion is not a value.

    j-0484 made the ASSERT ranker choose toHaveValue for the demoqa name fields.
    With no expected value, the emitter used the criterion sentence, producing
    ``assert_value('#firstName', 'Fill in the first name field with a value')``
    which can never pass. The fallback must be visibility, not a borrowed sentence.
    """
    from src.code_postprocessor import replace_token_in_line

    emitted = replace_token_in_line(
        "    {{ASSERT:First Name field filled}}",
        "ASSERT",
        "{{ASSERT:First Name field filled}}",
        "'#firstName'",
        set(),
        description="First Name field filled",
        assertion_type="toHaveValue",
        criterion="Fill in the first name field with a value",
        # The ranker sent the criterion back as the expected value in the
        # failing run; either source must be refused.
        expected_value="Fill in the first name field with a value",
    )
    assert "assert_value" not in emitted, emitted
    assert "assert_visible('#firstName'" in emitted, emitted
    assert "Fill in the first name field" not in emitted, emitted


def test_discovery_gate_matches_a_link_by_its_href_parts() -> None:
    """The alerts link must match, the error link must not.

    ``get_words('JavaScript Alerts')`` yields 'java', 'script' AND 'alerts',
    while an href yields the compound 'javascript'. Requiring exact set
    membership rejected the real link and let prefix sharing decide.
    """
    alerts_link = {"selector": 'a[href="/javascript_alerts"]', "href": "/javascript_alerts", "text": "Alerts"}
    error_link = {"selector": 'a[href="/javascript_error"]', "href": "/javascript_error", "text": "Error page"}
    assert JourneyScraper._element_matches_description(alerts_link, "JavaScript Alerts") is True
    assert JourneyScraper._element_matches_description(error_link, "JavaScript Alerts") is False


class _LinkPage:
    """Minimal page: two links, the error one first in DOM order."""

    url = "https://the-internet.herokuapp.com/javascript_error"

    def content(self) -> str:
        return (
            "<html><body>"
            '<a href="/javascript_error">This page has a JavaScript error</a>'
            '<a href="/javascript_alerts">Alerts</a>'
            "</body></html>"
        )

    def wait_for_load_state(self, *args: Any, **kwargs: Any) -> None:
        return None


def test_relaxed_discovery_prefers_the_link_that_matches_the_description() -> None:
    """Best lexical match wins, not the first element sharing one word."""
    scraper = JourneyScraper(starting_url="https://the-internet.herokuapp.com/")
    selector = scraper._discover_selector_relaxed(_LinkPage(), "CLICK", "JavaScript Alerts")
    assert selector is not None, "the alerts link was not found"
    assert "javascript_alerts" in selector, selector
    assert "javascript_error" not in selector, selector


def test_url_inference_does_not_share_a_prefix() -> None:
    """'JavaScript Alerts' must never infer the '/javascript_error' page.

    Both paths start with 'javascript'; only the alerts page name carries the
    description's remaining word. A partially matching path is not the page.
    """
    error = "https://the-internet.herokuapp.com/javascript_error"
    alerts = "https://the-internet.herokuapp.com/javascript_alerts"
    assert JourneyScraper._match_discovered_url("JavaScript Alerts", known_urls=[error]) is None
    assert JourneyScraper._match_discovered_url("JavaScript Alerts", known_urls=[error, alerts]) == alerts


def test_a_host_only_description_resolves_to_the_site_root() -> None:
    """A GOTO naming the site must not land on a deep page of that host.

    'the-internet.herokuapp.com' matched /javascript_error through the host
    words in that page's elements, so the journey (and its emitted test)
    started on the error page (t-2173, d-0373).
    """
    from src.placeholder_resolver import PlaceholderResolver

    pages = {
        "https://the-internet.herokuapp.com/javascript_error": [
            {"text": "This page has a JavaScript error", "href": "https://the-internet.herokuapp.com/"}
        ]
    }
    known = ["https://the-internet.herokuapp.com/"]
    resolved = PlaceholderResolver().resolve_url("the-internet.herokuapp.com", pages, known)
    assert resolved == "https://the-internet.herokuapp.com/", resolved
