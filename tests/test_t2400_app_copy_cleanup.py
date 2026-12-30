"""t-2400: customer-facing app copy cleanup and skipped-test repair hydration."""

from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from src.licensing.activation import FILE_MESSAGES, UNVERIFIED
from src.licensing.license import LicenseResult, LicenseStatus
from src.model_probe import ProbeResult
from src.ui import ui_run_results
from src.ui.ui_sidebar import SidebarConfig
from src.usage_meter import JIRA_REQUIRES_PRO_MESSAGE, POM_REQUIRES_PRO_MESSAGE, free_tier_line
from tests.apptest_support import APPTEST_TIMEOUT
from tests.streamlit_app_test_helpers import build_sidebar_app

ROOT = Path(__file__).resolve().parents[1]


class _StopRerun(RuntimeError):
    pass


class _FakeSession(dict[str, Any]):
    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        self[name] = value


class _FakeSt:
    def __init__(self, state: dict[str, Any] | None = None) -> None:
        self.session_state = _FakeSession(state or {})

    @staticmethod
    def rerun() -> None:
        raise _StopRerun()


def test_streamlit_config_hides_the_deploy_toolbar() -> None:
    config = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["client"]["toolbarMode"] == "minimal"


def test_model_probe_messages_are_plain_and_hide_the_internal_budget() -> None:
    running = ProbeResult(models=[], finished=False, budget=0.8)
    assert running.message("http://localhost:8080") == (
        "No answer from the model server at http://localhost:8080 yet. "
        "Start your model server or change Model address in the sidebar."
    )
    failed = ProbeResult(models=[], finished=True, budget=0.8, error="ConnectionError: refused")
    assert failed.message("http://localhost:8080") == (
        "No model server answered at http://localhost:8080. "
        "Start your model server or change Model address in the sidebar."
    )
    no_models = ProbeResult(models=[], finished=True, budget=0.8)
    assert no_models.message("http://localhost:8080") == (
        "No model was listed at http://localhost:8080. Load a model there or change Model address in the sidebar."
    )
    for text in (running.message("x"), failed.message("x"), no_models.message("x")):
        assert "0.8" not in text
        assert "s)" not in text


def _render_health_error() -> None:  # pragma: no cover - executed by AppTest
    from src.model_probe import ProbeResult
    from src.ui.streamlit_app import render_llm_status_sidebar

    probe = ProbeResult(models=[], finished=True, elapsed=0.8, budget=0.8)
    render_llm_status_sidebar(
        provider="openai-local",
        base_url="http://localhost:8080",
        model="llama",
        probe_result=probe,
        available_models=[],
    )


def test_check_my_llm_failure_is_plain_and_keeps_raw_details_collapsed() -> None:
    at = AppTest.from_function(_render_health_error, default_timeout=APPTEST_TIMEOUT)
    at.session_state["llm_health_report"] = "LLM UNREACHABLE\nprovider : openai-local\nbase_url : http://localhost:8080"
    at.session_state["llm_health_ok"] = False
    at.session_state["llm_health_key"] = ("openai-local", "http://localhost:8080", "llama")
    at.run(timeout=APPTEST_TIMEOUT)

    assert not at.exception, at.exception
    errors = [row.value for row in at.sidebar.error]
    assert errors == [
        "Could not connect to the model server at http://localhost:8080. "
        "Start your model server, or change the Model address in the sidebar."
    ]
    assert at.sidebar.expander[0].label == "Details"
    assert at.sidebar.expander[0].proto.expanded is False


def test_home_sidebar_and_forms_use_plain_labels() -> None:
    at = build_sidebar_app()
    assert not at.exception, at.exception
    assert [box.label for box in at.sidebar.selectbox] == ["Model connection"]
    assert [box.label for box in at.sidebar.text_input] == ["Model address", "Model", "Project name"]
    sidebar_captions = [cap.value for cap in at.sidebar.caption]
    assert any(text == "Project folder: default" for text in sidebar_captions), sidebar_captions
    assert any(
        text == "Usage: 0/5 runs in the last 30 days | 0/3 evidence exports in the last 30 days"
        for text in sidebar_captions
    ), sidebar_captions
    assert "Pages to test" in [row.value for row in at.subheader]
    assert "Cookie banners" in [box.label for box in at.selectbox]
    assert [box.label for box in at.expander] == ["Sign-in details (optional)"]
    assert "Generate tests" in [button.label for button in at.button]
    assert "Run Intelligent Pipeline" not in [button.label for button in at.button]


def test_journey_builder_uses_plain_labels() -> None:
    def _render() -> None:  # pragma: no cover - executed by AppTest
        from src.ui.ui_journey import render_journey_builder

        render_journey_builder(["https://example.test/"])

    at = AppTest.from_function(_render, default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)

    assert not at.exception, at.exception
    labels = [box.label for box in at.expander]
    assert labels == ["Extra steps before reading the page (optional)"]
    assert "Use the extra URLs" in [button.label for button in at.button]
    assert "Use extra steps" in [toggle.label for toggle in at.toggle]
    captions = [cap.value for cap in at.caption]
    assert any(
        "Add the clicks or fields the browser should follow before it reads the page. "
        'Use "Read page" where you want a page recorded.' in text
        for text in captions
    ), captions


def test_usage_window_and_licence_messages_use_plain_truthful_words() -> None:
    from src.usage_meter import UsageMeter, UsageSummary

    now = datetime(2027, 1, 1, tzinfo=UTC)
    summary = UsageSummary(
        tier="free",
        license_status="none",
        windows_start=(now - timedelta(days=30)).isoformat(),
        windows_end=now.isoformat(),
        runs_used=2,
        runs_limit=5,
        exports_used=1,
        exports_limit=3,
        storage_bytes=0,
        next_run_free_at=(now + timedelta(days=11)).isoformat(),
        next_export_free_at=(now + timedelta(days=13)).isoformat(),
    )
    line = free_tier_line(summary)
    assert line == (
        "Free tier: 3 of 5 runs left in the last 30 days; 2 of 3 evidence exports left. "
        "Next free run slot returns on 12 January. Next free export slot returns on 14 January."
    )
    assert "this month" not in line
    assert "resets" not in line

    unverified = LicenseResult(LicenseStatus.INVALID, reason=FILE_MESSAGES[UNVERIFIED])
    assert unverified.headline == (
        "This licence file could not be verified, so TanCat is running on the Free tier. "
        "Activate the key from your order email again to replace it."
    )
    assert "signed one" not in unverified.headline
    assert POM_REQUIRES_PRO_MESSAGE == (
        "Page Object Model mode is a Pro feature. Buy a licence at tancat.dev, then run "
        "'tancat licence activate <KEY>'."
    )
    assert JIRA_REQUIRES_PRO_MESSAGE == (
        "The Jira-ready Markdown report is a Pro feature. Buy a licence at tancat.dev to use it."
    )
    # Keep the imported class used for API assertions above.
    assert UsageMeter is not None
    assert SidebarConfig is not None


def test_repair_and_skip_copy_helpers_are_plain() -> None:
    reason, unresolved, resolved = ui_run_results._skip_display_copy(
        "Skipping: unresolved placeholders for: 'Confirm modal is shown'. 1 of 2 placeholders resolved"
    )
    assert reason == 'TanCat could not match 1 of 2 steps: "Confirm modal is shown".'
    assert unresolved == "Unresolved step: Confirm modal is shown"
    assert resolved == "Steps resolved: 1 of 2."
    assert (
        ui_run_results._plain_repair_error(
            "TimeoutError: TimeoutError: Locator.click: Timeout 30000ms exceeded.\\nE Call log: waiting"
        )
        == "Timed out after 30 seconds waiting for the missing element."
    )
    assert ui_run_results._plain_repair_error("ValueError: bad field") == "bad field"
    assert ui_run_results._plain_repair_error("E Failed: locator missing") == "Failed: locator missing"
    assert ui_run_results._plural_tests(1) == "1 test"
    assert ui_run_results._plural_tests(3) == "3 tests"


def test_skip_info_shows_plain_copy_and_hydrates_url_from_loaded_suite(tmp_path: Path) -> None:
    test_file = tmp_path / "test_audit_flow.py"
    test_file.write_text(
        "import pytest\n\n"
        "def test_confirm_modal(page):\n"
        "    pytest.skip(\"Skipping: unresolved placeholders for: 'Confirm modal is shown'. 2 of 3 placeholders resolved\")\n",
        encoding="utf-8",
    )
    package = tmp_path / "package"
    package.mkdir()
    (package / "package_manifest.json").write_text(
        json.dumps({"package_name": "audit-flow", "starting_url": "http://127.0.0.1:8800/order.html"}),
        encoding="utf-8",
    )

    def _render(test_path: str) -> None:  # pragma: no cover - executed by AppTest
        import streamlit as st

        from src.pytest_output_parser import TestResult as SkipResult
        from src.ui import ui_run_results

        ui_run_results._render_skipped_tests_info(
            [
                SkipResult(
                    name="test_confirm_modal",
                    status="skipped",
                    duration=0.5,
                    error_message="",
                    file_path=test_path,
                )
            ]
        )
        st.session_state["rendered_skip"] = True

    at = AppTest.from_function(_render, args=(str(test_file),), default_timeout=APPTEST_TIMEOUT)
    at.session_state["pipeline_saved_path"] = str(test_file)
    at.session_state["loaded_package_root"] = str(package)
    at.session_state["loaded_package_manifest"] = {
        "package_name": "audit-flow",
        "starting_url": "http://127.0.0.1:8800/order.html",
    }
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception

    text = " | ".join(
        [row.value for row in at.markdown] + [row.value for row in at.caption] + [row.value for row in at.info]
    )
    assert "1 test skipped. Open it to see why and record the missing element." in text
    assert "Reason:" in text
    assert 'TanCat could not match 2 of 3 steps: "Confirm modal is shown".' in text
    assert "Steps resolved: 2 of 3." in text
    assert "Unresolved step: Confirm modal is shown" in text
    assert "Unresolved step to record" not in text
    assert "Reason: Skipping" not in text
    assert "Check the site loads correctly at the Starting URL" in text
    assert "Try again with a more specific description for the unresolved step" in text
    assert "base URL" not in text
    assert "Re-run the pipeline" not in text

    button = next(button for button in at.button if button.label == "Record the missing element")
    button.click()
    at.run(timeout=APPTEST_TIMEOUT)
    assert at.session_state["skip_repair_url"] == "http://127.0.0.1:8800/order.html"
    assert at.session_state["skip_repair_test_name"] == "test_confirm_modal"


def test_skip_capture_without_any_url_shows_plain_guidance(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    test_file = tmp_path / "test_audit_flow.py"
    test_file.write_text("def test_it():\n    pytest.skip('x')\n", encoding="utf-8")
    fake = _FakeSt(
        {
            "skip_repair_test_name": "test_it",
            "skip_repair_file": str(test_file),
            "skip_repair_line": 2,
            "skip_repair_url": "",
            "starting_url": "",
            "last_starting_url": "",
            "skip_repair_steps": [],
        }
    )
    monkeypatch.setattr(ui_run_results, "st", fake)

    with pytest.raises(_StopRerun):
        ui_run_results._render_skip_repair_capture()

    assert fake.session_state["skip_repair_status"] == "error"
    assert fake.session_state["skip_repair_message"] == (
        "No page URL is recorded for this test yet. Open the suite from Test Generator or add its "
        "starting URL, then try again."
    )
    assert "Missing target URL" not in fake.session_state["skip_repair_message"]


def test_suite_identity_keeps_the_run_id_and_path_in_details_only(tmp_path: Path) -> None:
    package = tmp_path / "double.package"
    package.mkdir()
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "double.package",
                "run_id": "20261223-140200-generate",
                "created_at": "2026-12-23T14:02:00",
                "generated_test_files": ["test_demo.py"],
            }
        ),
        encoding="utf-8",
    )
    (package / "test_demo.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")

    def _render() -> None:  # pragma: no cover - executed by AppTest
        import streamlit as st

        from src.ui.ui_results import render_suite_identity

        render_suite_identity(st.session_state["test_suite_path"])

    at = AppTest.from_function(_render, default_timeout=APPTEST_TIMEOUT)
    at.session_state["test_suite_path"] = str(package)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    line = next(cap.value for cap in at.caption if cap.value.startswith("Current suite:"))
    assert line == "Current suite: **double.package** | 23 Dec 2026 | 1 test"
    assert "20261223-140200-generate" not in line
    assert "Path:" not in line
    assert [code.value for code in at.code] == ["20261223-140200-generate", str(package.resolve())]
    assert at.expander[0].label == "Suite details"
    assert at.expander[0].proto.expanded is False
