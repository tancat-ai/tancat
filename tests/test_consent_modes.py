"""Consent handling: two real modes, propagated everywhere they matter."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

from src import generated_conftest
from src.browser_utils import CONSENT_MODES, normalize_consent_mode
from src.cli import main as cli_main
from src.cli import menu_renderer
from src.cli.headless import EXIT_CONFIG_ERROR
from src.cli.headless import run as headless_run
from src.cli.session import Session, create_session
from src.code_postprocessor import _inject_consent_helper, normalise_generated_code
from src.evidence_tracker import EvidenceTracker
from src.journey_executor import _click_with_locator, _execute_journey_sync, execute_journey
from src.journey_models import JourneyStep
from src.journey_scraper import JourneyScraper
from src.scraper import PageScraper
from src.stateful_scraper import StatefulPageScraper
from src.ui import ui_run_results
from tests.apptest_support import APPTEST_TIMEOUT
from tests.streamlit_app_test_helpers import APP_PATH


def test_consent_modes_are_only_the_implemented_values() -> None:
    assert CONSENT_MODES == ("auto-dismiss", "leave-as-is")
    assert normalize_consent_mode("auto-dismiss") == "auto-dismiss"
    assert normalize_consent_mode("leave-as-is") == "leave-as-is"
    assert normalize_consent_mode("test-consent-flow") == "auto-dismiss"
    assert normalize_consent_mode(None) == "auto-dismiss"


def test_auto_dismiss_bare_goto_helper_injects_after_plain_page_goto() -> None:
    code = 'def test_01(page: Page):\n    page.goto("https://example.com/")\n'
    fixed = _inject_consent_helper(code)
    assert "from src.browser_utils import dismiss_consent_overlays" in fixed
    assert 'page.goto("https://example.com/")\n    dismiss_consent_overlays(page)' in fixed


def test_auto_dismiss_bare_goto_gets_the_consent_helper() -> None:
    code = (
        'from playwright.sync_api import Page, expect\n\ndef test_01(page: Page):\n    page.goto(wait_until="load")\n'
    )
    fixed = normalise_generated_code(code, consent_mode="auto-dismiss")
    assert "from src.browser_utils import dismiss_consent_overlays" in fixed
    assert "dismiss_consent_overlays(page)" in fixed
    assert 'CONSENT_MODE = "leave-as-is"' not in fixed


def test_leave_as_is_bare_goto_gets_no_consent_helper() -> None:
    code = (
        'from playwright.sync_api import Page, expect\n\ndef test_01(page: Page):\n    page.goto(wait_until="load")\n'
    )
    fixed = normalise_generated_code(code, consent_mode="leave-as-is")
    assert "dismiss_consent_overlays" not in fixed
    assert 'CONSENT_MODE = "leave-as-is"' in fixed
    assert "page.goto(wait_until=" in fixed


def test_leave_as_is_constant_is_module_level_for_class_based_tests() -> None:
    code = (
        "from playwright.sync_api import Page\n"
        "\n"
        "class TestCheckout:\n"
        "    def test_01(self, page: Page, evidence_tracker) -> None:\n"
        '        evidence_tracker.navigate("https://example.com/")\n'
    )
    fixed = normalise_generated_code(code, consent_mode="leave-as-is", target_url="https://example.com/")
    ast.parse(fixed)
    lines = fixed.splitlines()
    assert lines.index('CONSENT_MODE = "leave-as-is"') < next(
        index for index, line in enumerate(lines) if line.startswith("class TestCheckout")
    )


def _nav_page() -> MagicMock:
    page = MagicMock()
    page.url = "https://example.com/start"
    response = MagicMock()
    response.status = 200
    response.request.redirected_from = None

    def fake_goto(url: str, timeout: int | None = None) -> Any:
        page.url = url
        return response

    page.goto.side_effect = fake_goto
    page.screenshot.return_value = b"fake-png"
    page.context.pages = []
    return page


def _tracker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, consent_mode: str
) -> tuple[EvidenceTracker, MagicMock, list[Any]]:
    monkeypatch.setattr(
        "src.evidence_tracker.encode_evidence_image",
        lambda data, image_format=None: (data, "png"),
    )
    calls: list[Any] = []
    monkeypatch.setattr("src.browser_utils.dismiss_consent_overlays", lambda page: calls.append(page))
    page = _nav_page()
    tracker = EvidenceTracker(
        page,
        "test_consent",
        evidence_root=tmp_path,
        consent_mode=consent_mode,
    )
    tracker.journey_hooked = True
    return tracker, page, calls


def test_auto_dismiss_navigate_calls_dismiss_and_records_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker, page, calls = _tracker(tmp_path, monkeypatch, "auto-dismiss")
    tracker.navigate("https://example.com/landing")
    assert calls, "auto-dismiss navigate must call dismiss_consent_overlays"
    assert all(call is page for call in calls)
    assert tracker.steps[-1]["type"] == "navigate"
    assert tracker.steps[-1]["result"]["status"] == "passed"
    tracker.write("passed")
    assert tracker.sidecar_path.is_file()
    assert json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))["steps"]


def test_leave_as_is_navigate_never_calls_dismiss_and_keeps_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker, _page, calls = _tracker(tmp_path, monkeypatch, "leave-as-is")
    tracker.navigate("https://example.com/landing")
    assert calls == [], "leave-as-is navigate must not call dismiss_consent_overlays"
    assert tracker.steps[-1]["type"] == "navigate"
    assert tracker.steps[-1]["result"]["status"] == "passed"
    tracker.write("passed")
    sidecar = json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))
    assert sidecar["steps"][0]["type"] == "navigate"
    assert sidecar["test"]["status"] == "passed"


def test_generated_conftest_reads_consent_mode_from_test_module(monkeypatch: pytest.MonkeyPatch) -> None:
    no_marker = SimpleNamespace(node=SimpleNamespace(get_closest_marker=lambda _name: None))
    request = SimpleNamespace(**vars(no_marker), module=SimpleNamespace(CONSENT_MODE="leave-as-is"))
    assert generated_conftest._get_consent_mode(cast("Any", request)) == "leave-as-is"

    legacy = SimpleNamespace(
        node=SimpleNamespace(get_closest_marker=lambda _name: None),
        module=SimpleNamespace(CONSENT_MODE="test-consent-flow"),
    )
    assert generated_conftest._get_consent_mode(cast("Any", legacy)) == "auto-dismiss"

    marker = SimpleNamespace(kwargs={"consent_mode": "auto-dismiss"})
    marked = SimpleNamespace(
        node=SimpleNamespace(get_closest_marker=lambda _name: marker),
        module=SimpleNamespace(CONSENT_MODE="leave-as-is"),
    )
    assert generated_conftest._get_consent_mode(cast("Any", marked)) == "auto-dismiss"

    monkeypatch.setenv("TANCAT_CONSENT_MODE", "leave-as-is")
    env_request = SimpleNamespace(node=SimpleNamespace(get_closest_marker=lambda _name: None), module=SimpleNamespace())
    assert generated_conftest._get_consent_mode(cast("Any", env_request)) == "leave-as-is"


def test_generated_conftest_fixture_sets_tracker_consent_mode(tmp_path: Path) -> None:
    fixture = generated_conftest.evidence_tracker._get_wrapped_function()
    request = SimpleNamespace(
        node=SimpleNamespace(name="test_demo", get_closest_marker=lambda _name: None),
        path=tmp_path / "test_demo.py",
        module=SimpleNamespace(CONSENT_MODE="leave-as-is"),
    )
    page = MagicMock()
    gen = fixture(page, request)
    tracker = next(gen)
    try:
        assert tracker.consent_mode == "leave-as-is"
    finally:
        gen.close()


def test_cli_menu_offers_only_the_two_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_menu(options: list[str], *args: Any, **kwargs: Any) -> int:
        seen["options"] = list(options)
        return 1

    monkeypatch.setattr(menu_renderer, "print_menu", fake_menu)
    assert menu_renderer.collect_consent_mode() == "leave-as-is"
    assert seen["options"] == ["Close them automatically", "Leave them as they are"]

    monkeypatch.setattr(menu_renderer, "print_menu", lambda *a, **k: -1)
    assert menu_renderer.collect_consent_mode() == ""


def test_cli_consent_choice_persists_in_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: dict[str, str] = {}
    monkeypatch.setattr(cli_main, "collect_consent_mode", lambda: "leave-as-is")
    monkeypatch.setattr(cli_main, "save_setting", lambda key, value: saved.__setitem__(key, value))
    monkeypatch.setattr(cli_main, "push_menu", lambda *_a, **_k: None)
    monkeypatch.setattr(cli_main, "pop_menu", lambda: None)
    monkeypatch.setattr(cli_main, "pause_nav", lambda: None)
    session = Session()
    cli_main._collect_consent_inline(session)
    assert session.consent_mode == "leave-as-is"
    assert saved == {"consent_mode": "leave-as-is"}


def test_cli_session_loads_leave_as_is_and_normalises_legacy_value(monkeypatch: pytest.MonkeyPatch) -> None:
    saved = {"consent_mode": "leave-as-is"}
    monkeypatch.setattr("src.cli.session.load_setting", lambda key, default=None: saved.get(key, default))
    assert create_session().consent_mode == "leave-as-is"
    saved["consent_mode"] = "test-consent-flow"
    assert create_session().consent_mode == "auto-dismiss"


def test_headless_cli_accepts_leave_as_is_and_rejects_dead_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args = cli_main.build_parser().parse_args(
        ["run", "--story", "story", "--url", "http://localhost:8000/", "--consent-mode", "leave-as-is"]
    )
    assert args.consent_mode == "leave-as-is"

    bad = cast("Any", SimpleNamespace(url="http://localhost:8000/", consent_mode="test-consent-flow"))
    assert headless_run(bad) == EXIT_CONFIG_ERROR
    assert "--consent-mode must be one of auto-dismiss, leave-as-is" in capsys.readouterr().err


def test_ui_consent_mode_persists_and_loads_leave_as_is() -> None:
    from streamlit.testing.v1 import AppTest

    store: dict[str, Any] = {}

    def fake_load() -> dict[str, Any]:
        return dict(store)

    def fake_save(data: dict[str, Any]) -> None:
        store.clear()
        store.update(data)

    mock_llm_instance = MagicMock()
    mock_llm_instance.list_models.return_value = []
    mock_llm_class = MagicMock()
    mock_llm_class.return_value = mock_llm_instance
    mock_llm_class.set_session_provider = MagicMock()

    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("src.llm_client.LLMClient", new=mock_llm_class))
        stack.enter_context(patch.object(Path, "exists", lambda _self: False))
        stack.enter_context(patch("src.settings_store._load_settings", side_effect=fake_load))
        stack.enter_context(patch("src.settings_store._save_settings", side_effect=fake_save))
        stack.enter_context(patch("src.licensing.activation.load", return_value=(None, None, "")))
        stack.enter_context(patch("src.pipeline_artifact_manager.find_existing_packages", return_value=[]))
        stack.enter_context(patch("src.pipeline_artifact_manager.find_existing_run_packages", return_value=[]))
        stack.enter_context(patch("src.rag_bundled.store_stats", return_value={}))
        stack.enter_context(patch("src.flow_memory.FlowMemoryStore.stats", return_value={"patterns": 0}))
        stack.enter_context(patch("src.llm_discovery.first_run_suggestion", return_value=None))
        at = AppTest.from_file(APP_PATH, default_timeout=APPTEST_TIMEOUT)
        at.run(timeout=APPTEST_TIMEOUT)
        assert not at.exception, at.exception
        box = next(box for box in at.selectbox if box.label == "Cookie banners")
        assert list(box.options) == ["Close them automatically", "Leave them as they are"]
        box.select("leave-as-is")
        at.run(timeout=APPTEST_TIMEOUT)
        assert not at.exception, at.exception
        assert store.get("consent_mode") == "leave-as-is"
        assert next(box for box in at.selectbox if box.label == "Cookie banners").value == "leave-as-is"
        at.run(timeout=APPTEST_TIMEOUT)
        assert not at.exception, at.exception
        assert next(box for box in at.selectbox if box.label == "Cookie banners").value == "leave-as-is"


def _overlay_click_page(clicks: list[int]) -> Any:
    class _Locator:
        @property
        def first(self) -> _Locator:
            return self

        def count(self) -> int:
            return 1

        def scroll_into_view_if_needed(self, timeout: int | None = None) -> None:
            return None

        def click(self, timeout: int | None = None) -> None:
            clicks.append(int(timeout or 0))
            if len(clicks) == 1:
                raise RuntimeError("element intercepts pointer events")

    class _Page:
        url = "https://example.com/"

        def locator(self, selector: str) -> _Locator:
            return _Locator()

        def wait_for_timeout(self, ms: int) -> None:
            return None

    return _Page()


def test_journey_click_helper_leave_as_is_does_not_dismiss_on_interception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consent: list[Any] = []
    modals: list[Any] = []
    monkeypatch.setattr("src.browser_utils.dismiss_consent_overlays", lambda page: consent.append(page))
    monkeypatch.setattr("src.browser_utils.dismiss_blocking_modals", lambda page: modals.append(page))
    clicks: list[int] = []
    page = _overlay_click_page(clicks)
    with pytest.raises(RuntimeError, match="intercepts pointer events"):
        _click_with_locator(page, "#submit", 3000, consent_mode="leave-as-is")
    assert clicks == [3000]
    assert consent == []
    assert modals == []


def test_journey_click_helper_auto_dismiss_dismisses_and_retries_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consent: list[Any] = []
    modals: list[Any] = []
    monkeypatch.setattr("src.browser_utils.dismiss_consent_overlays", lambda page: consent.append(page))
    monkeypatch.setattr("src.browser_utils.dismiss_blocking_modals", lambda page: modals.append(page))
    clicks: list[int] = []
    page = _overlay_click_page(clicks)
    _click_with_locator(page, "#submit", 3000, consent_mode="auto-dismiss")
    assert clicks == [3000, 3000]
    assert consent == [page]
    assert modals == [page]


@pytest.mark.parametrize("mode", ["auto-dismiss", "leave-as-is"])
def test_journey_executor_passes_consent_mode_into_click_helper(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    from src import journey_executor

    captured: list[tuple[str, int, str]] = []

    def fake_click(page: Any, selector: str, timeout_ms: int, *, consent_mode: str = "auto-dismiss") -> None:
        captured.append((selector, timeout_ms, consent_mode))

    class _FakePage:
        url = "https://example.com/"

        def set_default_timeout(self, timeout: int) -> None:
            return None

        def title(self) -> str:
            return ""

        def content(self) -> str:
            return ""

    class _FakeContext:
        def new_page(self) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            return None

    class _FakeBrowser:
        def new_context(self) -> _FakeContext:
            return _FakeContext()

        def close(self) -> None:
            return None

    class _FakeChromium:
        def launch(self, headless: bool = True) -> _FakeBrowser:
            return _FakeBrowser()

    class _FakePlaywright:
        chromium = _FakeChromium()

        def __enter__(self) -> _FakePlaywright:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(journey_executor, "sync_playwright", lambda: _FakePlaywright())
    monkeypatch.setattr(journey_executor, "_click_with_locator", fake_click)
    result = _execute_journey_sync(
        [JourneyStep(action="click", selector="#submit", timeout_ms=1234)],
        consent_mode=mode,
    )
    assert result.success is True
    assert captured == [("#submit", 1234, mode)]


def test_page_scraper_leave_as_is_keeps_consent_markup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_remove(html: str) -> str:
        calls.append(html)
        return html

    monkeypatch.setattr(PageScraper, "_remove_consent_overlays", staticmethod(fake_remove))
    html = '<div id="consent-root"><button>Accept</button></div><button>Buy</button>'
    PageScraper(consent_mode="leave-as-is")._extract_elements_from_html(html)
    assert calls == []
    PageScraper(consent_mode="auto-dismiss")._extract_elements_from_html(html)
    assert len(calls) == 1


def test_journey_scraper_respects_consent_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr("src.browser_utils.dismiss_consent_overlays", lambda page: calls.append(page))
    page = MagicMock()
    JourneyScraper("https://example.com/", consent_mode="leave-as-is")._dismiss_consent_overlays(page)
    assert calls == []
    JourneyScraper("https://example.com/", consent_mode="auto-dismiss")._dismiss_consent_overlays(page)
    assert calls == [page]


def test_journey_scraper_payload_carries_consent_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["payload"] = json.loads(kwargs["input"])
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    scraper = JourneyScraper("https://example.com/", consent_mode="leave-as-is")
    scraper._scrape_journey_via_subprocess([JourneyStep(action="scrape", description="page")])
    assert seen["payload"]["consent_mode"] == "leave-as-is"


def test_stateful_scraper_payload_carries_consent_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["payload"] = json.loads(kwargs["input"])
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr("src.stateful_scraper.subprocess.run", fake_run)
    scraper = StatefulPageScraper("https://example.com/", consent_mode="leave-as-is")
    asyncio.run(scraper.scrape_urls(["https://example.com/view_cart"]))
    assert seen["payload"]["consent_mode"] == "leave-as-is"


def test_journey_executor_payload_carries_consent_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_subprocess_run(path: str, flag: str, payload: dict[str, Any], timeout_ms: int, step_count: int) -> Any:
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

    monkeypatch.setattr("src.journey_executor.subprocess_run", fake_subprocess_run)
    execute_journey([], consent_mode="leave-as-is")
    assert seen["payload"]["consent_mode"] == "leave-as-is"


def test_skip_repair_setup_script_leave_as_is_skips_banners_and_modals(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen["script"] = Path(cmd[1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = ui_run_results._run_setup_script(
        "https://shop.example.com/",
        "https://shop.example.com/checkout",
        ["dismiss_consent_overlays(page)"],
        consent_mode="leave-as-is",
    )
    script = seen["script"]
    assert result.state_file is None
    assert "return None" in script
    assert "Accept All" not in script
    assert "keyboard.press('Escape')" not in script
    assert "Continue Shopping" not in script
    assert "_dismiss_banners(page)" not in script
    assert "dismiss_consent_overlays" not in script


def test_skip_repair_setup_script_auto_dismiss_still_dismisses(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen["script"] = Path(cmd[1]).read_text(encoding="utf-8")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = ui_run_results._run_setup_script(
        "https://shop.example.com/",
        "https://shop.example.com/checkout",
        ["dismiss_consent_overlays(page)"],
        consent_mode="auto-dismiss",
    )
    script = seen["script"]
    assert result.state_file is None
    assert "Accept All" in script
    assert "keyboard.press('Escape')" in script
    assert "Continue Shopping" in script
    assert "continue_btn" in script
    assert "_dismiss_banners(page)" in script
