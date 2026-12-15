"""t-1915: the generated walk survives the real page.

Three faults from the fifteen-December nine-story run:

- d-0305: the walk never observed the page a check needed, yet generation wrote
  the check and the test skipped itself at runtime. Chosen fix: generation emits
  no check for a page the walk never observed; the observed steps still run and
  the criterion is reported unverified with the reason (no whole-test skip).
- d-0308: hidden/disabled controls: wait (bounded) for the control to appear and
  become enabled, then click; if it never does, fail that step alone and stop the
  journey instead of firing the next fifteen steps at a stuck page.
- d-0309: an ad/overlay that takes the page over: dismiss the known overlay
  first; if the ad page still has the URL, stop the step with that reason.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, sync_playwright

import src.evidence_tracker as evidence_tracker_module
from scripts.mock_server import MockServer
from src.evidence_tracker import EvidenceTracker, JourneyStopped
from src.journey_models import ObservedStep, ObservedTrail
from src.pipeline_models import (
    PageRequirement,
    PlaceholderUse,
    TestJourney,
    TestStep,
    VerificationStatus,
)
from src.placeholder_orchestrator import PlaceholderOrchestrator

CHECKOUT = "http://localhost:8781/checkout.html"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# d-0305 - no check emitted for a page the walk never observed
# ---------------------------------------------------------------------------


class _ClickMatcher:
    async def find_best_element_for_current_page(self, *args: Any, **kwargs: Any) -> dict[str, str]:
        return {"selector": "a[href='/view_cart']", "tag": "a", "text": "Cart", "role": "link"}

    async def find_best_elements_batch(self, *args: Any, **kwargs: Any) -> list[dict[str, str] | None]:
        return [None]


def test_a_check_for_a_page_the_walk_never_observed_is_not_emitted() -> None:
    def ph(action: str, desc: str, line: int) -> PlaceholderUse:
        token = f"{{{{{action}:{desc}}}}}"
        return PlaceholderUse(token=token, action=action, description=desc, line_number=line, raw_line=token)

    journey = TestJourney(
        test_name="test_cart_contents",
        start_line=1,
        end_line=3,
        steps=[
            TestStep(line_number=2, raw_line="{{CLICK:Cart}}", placeholders=[ph("CLICK", "Cart", 2)]),
            TestStep(
                line_number=3, raw_line="{{ASSERT:cart contents}}", placeholders=[ph("ASSERT", "cart contents", 3)]
            ),
        ],
    )
    # The trail has a click whose description is not the placeholder's ("Cart
    # link" != "Cart"), so the assert after it has no observed landing.
    trail = ObservedTrail(
        steps=[
            ObservedStep(
                0,
                "click",
                description="Cart link",
                from_url=CHECKOUT,
                to_url="",
                navigated=False,
                landing_checked=False,
            )
        ]
    )
    scraped = {
        CHECKOUT: [
            {"selector": "a[href='/view_cart']", "tag": "a", "text": "Cart", "role": "link"},
        ]
    }
    orchestrator = PlaceholderOrchestrator(starting_url=CHECKOUT)
    orchestrator._element_matcher = _ClickMatcher()  # type: ignore[assignment]  # noqa: SLF001

    emitted = asyncio.run(
        orchestrator._replace_placeholders_sequentially(  # noqa: SLF001 - the unit under test
            skeleton_code=("def test_cart_contents(page):\n    {{CLICK:Cart}}\n    {{ASSERT:cart contents}}\n"),
            journeys=[journey],
            page_requirements=[PageRequirement(keyword="checkout")],
            seed_urls=[CHECKOUT],
            scraped_data=scraped,
            scraped_errors={},
            observed_trails={"test_cart_contents": trail},
        )
    )

    assert 'pytest.skip("check not run' not in emitted, emitted
    assert "evidence_tracker.assert_visible" not in emitted, emitted
    assert "cart contents" not in emitted, emitted
    assert "evidence_tracker.click(" in emitted, "the observed step still runs"
    verdict = orchestrator.test_verification_verdicts[0]
    assert verdict.status == VerificationStatus.UNVERIFIED
    assert verdict.reason.startswith("check not emitted: "), verdict.reason
    assert "the walk never recorded a page after 'Cart'" in verdict.reason


# ---------------------------------------------------------------------------
# d-0308 / d-0309 - real browser fixture pages
# ---------------------------------------------------------------------------


@pytest.fixture
def browser_page() -> Iterator[Page]:
    """One Chromium page; the browser is closed after the test."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        try:
            yield page
        finally:
            browser.close()


@pytest.fixture
def site(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A temp folder served over localhost for the fixture pages."""
    port = _free_port()
    with MockServer.start(port=port, directory=tmp_path):
        yield f"http://localhost:{port}", tmp_path


def _tracker(page: Page, tmp_path: Path) -> EvidenceTracker:
    tracker = EvidenceTracker(page, "test_walk", "TC01.01", "S01", test_package_dir=tmp_path / "pkg")
    tracker.journey_hooked = True
    return tracker


def test_a_hidden_submit_that_appears_after_a_wait_is_clicked(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path
) -> None:
    base, folder = site
    _write(
        folder / "hidden_submit.html",
        """<!doctype html><html><body>
        <button id="quoteSubmit" style="display:none" onclick="window.__clicked='quote'">Submit</button>
        <script>setTimeout(function(){ document.getElementById('quoteSubmit').style.display='inline-block'; }, 250);</script>
        </body></html>""",
    )
    browser_page.goto(f"{base}/hidden_submit.html")
    tracker = _tracker(browser_page, tmp_path)

    tracker.click("#quoteSubmit", label="Submit", expected_page=f"{base}/hidden_submit.html")

    assert tracker.steps[-1]["result"]["status"] == "passed", tracker.steps[-1]
    assert browser_page.evaluate("window.__clicked") == "quote"
    assert tracker.stop is None


def test_a_disabled_submit_that_becomes_enabled_is_clicked(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path
) -> None:
    base, folder = site
    _write(
        folder / "disabled_submit.html",
        """<!doctype html><html><body>
        <button id="quoteSubmit" disabled onclick="window.__clicked='quote'">Submit</button>
        <script>setTimeout(function(){ document.getElementById('quoteSubmit').disabled = false; }, 250);</script>
        </body></html>""",
    )
    browser_page.goto(f"{base}/disabled_submit.html")
    tracker = _tracker(browser_page, tmp_path)

    tracker.click("#quoteSubmit", label="Submit", expected_page=f"{base}/disabled_submit.html")

    assert tracker.steps[-1]["result"]["status"] == "passed", tracker.steps[-1]
    assert browser_page.evaluate("window.__clicked") == "quote"


def test_a_control_that_stays_hidden_fails_once_and_stops_the_journey(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence_tracker_module, "CONTROL_READY_TIMEOUT_MS", 300)
    base, folder = site
    _write(
        folder / "never_hidden.html",
        """<!doctype html><html><body>
        <button id="quoteSubmit" style="display:none" onclick="window.__clicked='quote'">Submit</button>
        <button id="after" onclick="window.__after=true">After</button>
        </body></html>""",
    )
    browser_page.goto(f"{base}/never_hidden.html")
    tracker = _tracker(browser_page, tmp_path)

    with pytest.raises(JourneyStopped):
        tracker.click("#quoteSubmit", label="Submit", expected_page=f"{base}/never_hidden.html")

    assert len(tracker.steps) == 1, "one step failed; no cascade onto the later steps"
    result = tracker.steps[0]["result"]
    assert result["status"] == "failed"
    assert "is hidden on current page" in result["error"]
    assert "after waiting" in result["error"]
    assert tracker.stop is not None
    assert tracker.stop["reason"] == "control_blocked"
    assert "hidden or disabled" in tracker.journey_summary()
    assert evidence_tracker_module.STOP_CONTROL_BLOCKED in tracker.journey_summary()


def test_a_control_that_stays_disabled_fails_once_and_stops_the_journey(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evidence_tracker_module, "CONTROL_READY_TIMEOUT_MS", 300)
    base, folder = site
    _write(
        folder / "never_enabled.html",
        """<!doctype html><html><body>
        <button id="quoteSubmit" disabled onclick="window.__clicked='quote'">Submit</button>
        </body></html>""",
    )
    browser_page.goto(f"{base}/never_enabled.html")
    tracker = _tracker(browser_page, tmp_path)

    with pytest.raises(JourneyStopped):
        tracker.click("#quoteSubmit", label="Submit", expected_page=f"{base}/never_enabled.html")

    assert len(tracker.steps) == 1
    result = tracker.steps[0]["result"]
    assert result["status"] == "failed"
    assert "is disabled on current page" in result["error"]
    assert tracker.stop is not None and tracker.stop["reason"] == "control_blocked"


def test_an_ad_overlay_is_dismissed_and_the_click_lands(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path
) -> None:
    base, folder = site
    _write(
        folder / "overlay_page.html",
        """<!doctype html><html><body>
        <div id="google_vignette" style="position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:9999">Ad</div>
        <button id="go" onclick="window.__clicked=true">Go</button>
        </body></html>""",
    )
    browser_page.goto(f"{base}/overlay_page.html")
    tracker = _tracker(browser_page, tmp_path)

    tracker.click("#go", label="Go", expected_page=f"{base}/overlay_page.html")

    assert tracker.steps[-1]["result"]["status"] == "passed", tracker.steps[-1]
    assert browser_page.evaluate("window.__clicked") is True
    assert browser_page.locator("#google_vignette").count() == 0


def test_an_ad_that_takes_over_the_page_stops_the_step_with_that_reason(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path
) -> None:
    base, folder = site
    _write(
        folder / "takeover_home.html",
        """<!doctype html><html><body>
        <button id="add" onclick="location.href='ad_page.html#google_vignette'">Add to cart</button>
        </body></html>""",
    )
    _write(
        folder / "ad_page.html",
        """<!doctype html><html><body>
        <div id="google_vignette" style="position:fixed;inset:0;z-index:9999">Ad</div><p>ad</p>
        </body></html>""",
    )
    browser_page.goto(f"{base}/takeover_home.html")
    tracker = _tracker(browser_page, tmp_path)

    with pytest.raises(JourneyStopped):
        tracker.click("#add", label="Add to cart", expected_page=f"{base}/takeover_home.html")

    assert len(tracker.steps) == 1, "the step stopped with its own reason; later steps did not run"
    result = tracker.steps[0]["result"]
    assert result["status"] == "failed"
    assert "ad overlay took over the page" in str(result["error"]) or "ad overlay took over the page" in str(
        result["failure_note"]
    )
    assert tracker.stop is not None
    assert tracker.stop["reason"] == "page_takeover"
    assert evidence_tracker_module.STOP_PAGE_TAKEOVER in tracker.journey_summary()


def test_a_takeover_before_the_step_is_noticed_before_the_locator_runs(
    browser_page: Page, site: tuple[str, Path], tmp_path: Path
) -> None:
    base, folder = site
    _write(
        folder / "pre_takeover.html",
        """<!doctype html><html><body>
        <button id="go" onclick="window.__clicked=true">Go</button>
        <script>setTimeout(function(){ location.href='ad_page.html#google_vignette'; }, 150);</script>
        </body></html>""",
    )
    _write(
        folder / "ad_page.html",
        """<!doctype html><html><body>
        <div id="google_vignette" style="position:fixed;inset:0;z-index:9999">Ad</div>
        </body></html>""",
    )
    browser_page.goto(f"{base}/pre_takeover.html")
    browser_page.wait_for_url("**/ad_page.html#google_vignette", timeout=3000)
    tracker = _tracker(browser_page, tmp_path)

    with pytest.raises(JourneyStopped):
        tracker.click("#go", label="Go", expected_page=f"{base}/pre_takeover.html")

    assert len(tracker.steps) == 1
    result = tracker.steps[0]["result"]
    assert result["status"] == "failed"
    assert "ad overlay took over the page" in str(result["error"])
    assert tracker.stop is not None and tracker.stop["reason"] == "page_takeover"
    assert browser_page.evaluate("window.__clicked || null") is None
