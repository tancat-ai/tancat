"""t-2081 / d-0368: a GOTO entry URL is a navigation, not a home-link click.

The reviewed-conditions product path writes {{GOTO:<entry url>}} for a
"Navigate to the home page" condition. During journey discovery no page has
been scraped yet, so the URL was not in pages_data; resolve_url returned None
and the GOTO fallback replayed the entry URL as a click on the page's own
<a href="/"> link. The emitted test then navigated home and clicked home again
with must_move=True, stopping every test at step 2. A direct URL matching the
human's known URLs must resolve as a navigation; a real CLICK on the home link
from another page must stay a click.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

from src.journey_models import JourneyStep
from src.pipeline_models import PlaceholderUse, TestJourney, TestStep
from src.placeholder_resolver import PlaceholderResolver


def _journey(name: str, placeholders: list[tuple[str, str]]) -> TestJourney:
    steps: list[TestStep] = []
    for index, (action, description) in enumerate(placeholders, start=2):
        token = "{{" + f"{action}:{description}" + "}}"
        raw_line = f"    {token}"
        steps.append(
            TestStep(
                line_number=index,
                raw_line=raw_line,
                placeholders=[
                    PlaceholderUse(
                        token=token,
                        action=action,
                        description=description,
                        line_number=index,
                        raw_line=raw_line,
                    )
                ],
            )
        )
    return TestJourney(test_name=name, start_line=1, end_line=len(steps) + 1, steps=steps)


def _discovery_steps(placeholders: list[tuple[str, str]], starting_url: str) -> list[JourneyStep]:
    from src import orchestrator as orch_mod
    from src.orchestrator import TestOrchestrator

    orch = TestOrchestrator.__new__(TestOrchestrator)
    orch._starting_url = starting_url
    orch._starting_url_list = [starting_url]
    orch._debug = lambda msg: None  # type: ignore[method-assign,assignment]
    orch._placeholder_orchestrator = type(  # type: ignore[assignment]
        "P",
        (),
        {"resolver": PlaceholderResolver()},
    )()
    captured: dict[str, list[JourneyStep]] = {}

    async def fake_scrape_journey(self: Any, steps: list[JourneyStep], **_kw: Any) -> dict[str, list[dict[str, Any]]]:
        captured["steps"] = list(steps)
        return {starting_url: []}

    def fake_get_pages_visited(self: Any) -> list[str]:
        return [starting_url]

    def fake_get_observed_trail(self: Any) -> Any:
        from src.journey_models import ObservedTrail

        return ObservedTrail(steps=[])

    journey = _journey("test_probe", placeholders)
    with (
        patch.object(orch_mod.JourneyScraper, "scrape_journey", fake_scrape_journey),
        patch.object(orch_mod.JourneyScraper, "get_pages_visited", fake_get_pages_visited),
        patch.object(orch_mod.JourneyScraper, "get_observed_trail", fake_get_observed_trail),
    ):
        asyncio.run(orch._scrape_journeys_statefully([journey], starting_url))
    return captured["steps"]


def test_goto_entry_url_resolves_to_itself_when_pages_are_empty() -> None:
    resolver = PlaceholderResolver()
    url = "https://automationexercise.com"
    assert resolver.resolve_url(url, {}, known_urls=[url]) == url
    assert resolver.resolve_url(url + "/", {}, known_urls=[url]) == url
    assert resolver.resolve_url("https://automationexercise.com/unknown", {}, known_urls=[url]) is None


def test_condition_navigate_to_home_is_a_navigate_step_not_a_home_click() -> None:
    steps = _discovery_steps(
        [("GOTO", "https://automationexercise.com"), ("ASSERT", "home page loaded")], "https://automationexercise.com"
    )
    assert steps[0].action == "navigate"
    assert steps[0].url == "https://automationexercise.com"
    assert all(step.action != "click" for step in steps)


def test_a_real_home_click_when_the_test_starts_elsewhere_stays_a_click() -> None:
    steps = _discovery_steps(
        [("CLICK", "Home")],
        "https://automationexercise.com/products",
    )
    assert steps[0].action == "click"
    assert steps[0].description == "Home"
