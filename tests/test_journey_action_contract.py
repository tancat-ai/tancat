"""The shared journey action contract across UI, CLI and journey_executor."""

from __future__ import annotations

import asyncio
import json
import subprocess
from typing import Any

import pytest

from src import journey_executor
from src.cli import main as cli_main
from src.cli import menu_renderer
from src.cli.session import Session
from src.journey_executor import _execute_journey_sync, execute_journey
from src.journey_models import (
    JOURNEY_ACTIONS,
    JourneyStep,
    journey_wait_seconds,
    validate_journey_action,
)
from src.journey_scraper import JourneyScraper
from src.ui.ui_journey import UI_JOURNEY_ACTION_OPTIONS, _dict_to_journey_step

# ---------------------------------------------------------------------------
# Shared contract and serialization
# ---------------------------------------------------------------------------


def test_contract_lists_canonical_actions_and_aliases() -> None:
    assert JOURNEY_ACTIONS == ("navigate", "click", "fill", "wait", "capture")
    for canonical in JOURNEY_ACTIONS:
        assert validate_journey_action(canonical) == canonical
    assert validate_journey_action("goto") == "navigate"
    assert validate_journey_action("scrape") == "capture"
    for offered in (*UI_JOURNEY_ACTION_OPTIONS, *menu_renderer.JOURNEY_STEP_ACTIONS):
        assert validate_journey_action(offered) in JOURNEY_ACTIONS


def test_unknown_journey_action_is_rejected_with_a_clear_message() -> None:
    with pytest.raises(ValueError, match="Unknown journey action 'jump'"):
        validate_journey_action("jump")


def test_journey_step_round_trip_preserves_all_fields_and_canonicalizes_alias() -> None:
    raw = JourneyStep(
        action="goto",
        url="https://example.com/products",
        selector="#go",
        text="hello",
        description="go to products",
        timeout_ms=4321,
        prefer_link=True,
    )
    restored = JourneyStep.from_dict(raw.to_dict())
    assert restored.action == "navigate"
    assert restored.url == raw.url
    assert restored.selector == raw.selector
    assert restored.text == raw.text
    assert restored.description == raw.description
    assert restored.timeout_ms == 4321
    assert restored.prefer_link is True
    assert JourneyStep.from_dict(restored.to_dict()) == restored
    assert restored.to_dict()["action"] == "navigate"


def test_journey_step_from_dict_can_preserve_internal_scrape_label() -> None:
    step = JourneyStep.from_dict({"action": "scrape", "description": "final page"}, canonicalize_action=False)
    assert step.action == "scrape"
    assert validate_journey_action(step.action) == "capture"


def test_journey_step_from_dict_rejects_unknown_action() -> None:
    with pytest.raises(ValueError, match="Unknown journey action 'bogus'"):
        JourneyStep.from_dict({"action": "bogus"})


def test_wait_duration_reads_text_then_description() -> None:
    assert journey_wait_seconds(JourneyStep(action="wait", text="2.5", description="wait")) == 2.5
    assert journey_wait_seconds(JourneyStep(action="wait", description="1.5")) == 1.5
    assert journey_wait_seconds(JourneyStep(action="wait", text="not-a-number")) == 1.0
    assert journey_wait_seconds(JourneyStep(action="wait", text="-3")) == 0.0


# ---------------------------------------------------------------------------
# UI and CLI offered labels -> saved canonical actions
# ---------------------------------------------------------------------------


def test_ui_offered_actions_save_through_contract() -> None:
    offered = set(UI_JOURNEY_ACTION_OPTIONS)
    assert offered == {"goto", "click", "fill", "capture", "wait"}
    navigate = _dict_to_journey_step({"action": "goto", "url": "https://example.com/", "description": "go"})
    assert navigate.action == "navigate"
    capture = _dict_to_journey_step({"action": "capture", "description": "capture page"})
    assert capture.action == "capture"
    wait = _dict_to_journey_step({"action": "wait", "text": "2.5", "description": "wait"})
    assert wait.action == "wait"
    assert journey_wait_seconds(wait) == 2.5
    with pytest.raises(ValueError, match="Unknown journey action 'bogus'"):
        _dict_to_journey_step({"action": "bogus"})


def test_cli_offered_actions_map_into_contract() -> None:
    offered = set(menu_renderer.JOURNEY_STEP_ACTIONS)
    assert offered == {"navigate", "click", "fill", "wait", "scrape"}
    assert {validate_journey_action(label) for label in offered} == set(JOURNEY_ACTIONS)


def test_cli_saves_journey_as_canonical_steps_and_rejects_unknown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = Session()
    raw = [
        {"action": "scrape", "description": "capture page"},
        {"action": "navigate", "url": "https://example.com/", "timeout_ms": "1234"},
    ]
    monkeypatch.setattr(cli_main, "collect_journey_steps", lambda: raw)
    cli_main._collect_journey_inline_inner(session)
    assert [step.action for step in session.journey_steps] == ["capture", "navigate"]
    assert session.journey_steps[1].timeout_ms == 1234

    saved = [step.to_dict() for step in session.journey_steps]
    assert [JourneyStep.from_dict(item) for item in saved] == session.journey_steps

    kept = list(session.journey_steps)
    monkeypatch.setattr(cli_main, "collect_journey_steps", lambda: [{"action": "bogus"}])
    cli_main._collect_journey_inline_inner(session)
    assert session.journey_steps == kept
    assert "Unknown journey action 'bogus'" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Every canonical action is handled by journey_executor
# ---------------------------------------------------------------------------


class _FakeLocator:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    @property
    def first(self) -> _FakeLocator:
        return self

    def count(self) -> int:
        return 1

    def scroll_into_view_if_needed(self, timeout: int | None = None) -> None:
        return None

    def click(self, timeout: int | None = None) -> None:
        self._page.clicks.append(int(timeout or 0))

    def fill(self, text: str) -> None:
        self._page.fills.append(text)


class _FakePage:
    def __init__(self) -> None:
        self.url = "https://example.com/"
        self.gotos: list[str] = []
        self.clicks: list[int] = []
        self.fills: list[str] = []
        self.waits: list[int] = []
        self.selector_waits: list[str] = []

    def set_default_timeout(self, timeout: int) -> None:
        return None

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> None:
        self.url = url
        self.gotos.append(url)

    def title(self) -> str:
        return "Example Page"

    def content(self) -> str:
        return '<html><body><button id="b">Go</button><input id="i"></body></html>'

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self)

    def get_by_text(self, text: str, exact: bool = False) -> _FakeLocator:
        return _FakeLocator(self)

    def wait_for_timeout(self, ms: int) -> None:
        self.waits.append(ms)

    def wait_for_selector(self, selector: str, timeout: int | None = None) -> None:
        self.selector_waits.append(selector)


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    def new_page(self) -> _FakePage:
        return self._page

    def close(self) -> None:
        return None


class _FakeBrowser:
    def __init__(self, page: _FakePage) -> None:
        self._context = _FakeContext(page)

    def new_context(self) -> _FakeContext:
        return self._context

    def close(self) -> None:
        return None


class _FakeChromium:
    def __init__(self, page: _FakePage) -> None:
        self._browser = _FakeBrowser(page)

    def launch(self, headless: bool = True) -> _FakeBrowser:
        return self._browser


class _FakePlaywright:
    def __init__(self, page: _FakePage) -> None:
        self.chromium = _FakeChromium(page)

    def __enter__(self) -> _FakePlaywright:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _run_journey(monkeypatch: pytest.MonkeyPatch, steps: list[JourneyStep]) -> tuple[Any, _FakePage]:
    page = _FakePage()
    monkeypatch.setattr(journey_executor, "sync_playwright", lambda: _FakePlaywright(page))
    result = _execute_journey_sync(steps, consent_mode="leave-as-is")
    return result, page


@pytest.mark.parametrize(
    ("action", "step_kwargs"),
    [
        ("navigate", {"url": "https://example.com/products"}),
        ("click", {"selector": "#b"}),
        ("fill", {"selector": "#i", "text": "hello"}),
        ("wait", {"text": "2.5"}),
        ("capture", {"description": "capture page"}),
    ],
)
def test_executor_handles_every_contract_action(
    monkeypatch: pytest.MonkeyPatch, action: str, step_kwargs: dict[str, Any]
) -> None:
    step = JourneyStep(action=action, **step_kwargs)
    result, page = _run_journey(monkeypatch, [step])
    assert result.success is True, result.failed_steps
    assert result.failed_steps == []
    if action == "navigate":
        assert page.gotos == ["https://example.com/products"]
    elif action == "click":
        assert page.clicks == [5_000]
    elif action == "fill":
        assert page.fills == ["hello"]
    elif action == "wait":
        assert page.waits == [2500]
    elif action == "capture":
        assert "https://example.com/" in result.captured_pages


def test_executor_handles_ui_goto_alias_as_navigate(monkeypatch: pytest.MonkeyPatch) -> None:
    step = JourneyStep(action="goto", url="https://example.com/products")
    result, page = _run_journey(monkeypatch, [step])
    assert result.success is True, result.failed_steps
    assert page.gotos == ["https://example.com/products"]
    assert result.trail is not None
    assert result.trail.steps[0].action == "navigate"


def test_executor_handles_cli_scrape_alias_as_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    step = JourneyStep(action="scrape", description="capture page")
    result, _page = _run_journey(monkeypatch, [step])
    assert result.success is True, result.failed_steps
    assert "https://example.com/" in result.captured_pages
    assert result.trail is not None
    assert result.trail.steps[0].action == "capture"


def test_executor_rejects_unknown_action_instead_of_silent_success(monkeypatch: pytest.MonkeyPatch) -> None:
    step = JourneyStep(action="bogus")
    result, page = _run_journey(monkeypatch, [step])
    assert result.success is False
    assert any("Unknown journey action 'bogus'" in failure for failure in result.failed_steps)
    assert page.gotos == [] and page.clicks == [] and page.fills == []


def test_journey_scraper_rejects_unknown_action() -> None:
    step = JourneyStep(action="bogus")
    with pytest.raises(ValueError, match="Unknown journey action 'bogus'"):
        asyncio.run(JourneyScraper("https://example.com/").scrape_journey([step]))


# ---------------------------------------------------------------------------
# Saved journey round-trips through the executor/scraper payloads
# ---------------------------------------------------------------------------


def test_journey_scraper_payload_round_trips_saved_step(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["payload"] = json.loads(kwargs["input"])
        return subprocess.CompletedProcess(args=args[0] if args else [], returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    step = JourneyStep(
        action="click",
        selector="#b",
        description="click b",
        timeout_ms=1234,
        prefer_link=True,
    )
    JourneyScraper("https://example.com/")._scrape_journey_via_subprocess([step])
    saved = seen["payload"]["steps"][0]
    assert saved["prefer_link"] is True
    assert saved["timeout_ms"] == 1234
    assert JourneyStep.from_dict(saved, canonicalize_action=False) == step


def test_execute_journey_payload_round_trips_saved_step(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(path: str, flag: str, payload: dict[str, Any], timeout_ms: int, step_count: int) -> Any:
        seen["payload"] = payload
        return subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                {
                    "success": True,
                    "captured_pages": {},
                    "failed_steps": [],
                    "redirected_urls": [],
                    "error_message": None,
                }
            ),
            stderr="",
        )

    monkeypatch.setattr("src.journey_executor.subprocess_run", fake_run)
    step = JourneyStep(
        action="capture",
        description="capture page",
        timeout_ms=2345,
        prefer_link=True,
    )
    execute_journey([step])
    saved = seen["payload"]["journey_steps"][0]
    assert saved["prefer_link"] is True
    assert saved["timeout_ms"] == 2345
    assert JourneyStep.from_dict(saved) == step
