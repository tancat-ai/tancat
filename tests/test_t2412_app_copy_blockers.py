"""t-2412: follow-up fixes for the j-0591 app copy/screenshot review.

Covers the six blockers and the skip-panel should-fix from the t-2407 review:
landing/docs control names and provenance, fresh-home no-server status, the
plain failed-test timeout preview, and the skip info wording.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from src.model_probe import ProbeResult
from src.ui.streamlit_app import _consent_option_label
from tests.apptest_support import APPTEST_TIMEOUT
from tests.streamlit_app_test_helpers import build_sidebar_app

ROOT = Path(__file__).resolve().parents[1]


def test_landing_and_docs_use_the_current_control_names_and_truthful_cli_provenance() -> None:
    index = (ROOT / "landing" / "index.html").read_text(encoding="utf-8")
    install = (ROOT / "landing" / "install.html").read_text(encoding="utf-8")
    first_run = (ROOT / "docs" / "user" / "getting-started" / "first-run.md").read_text(encoding="utf-8")
    what_is = (ROOT / "docs" / "user" / "getting-started" / "what-is-tancat.md").read_text(encoding="utf-8")
    cli_guide_raw = (ROOT / "docs" / "user" / "guides" / "cli-and-ci.md").read_text(encoding="utf-8")
    cli_guide = " ".join(cli_guide_raw.split())

    assert "Confirm the test cases, then press **Generate tests**." in first_run
    assert "Press **Run Intelligent Pipeline**" not in first_run
    assert "Model connection, Model address and Model" in what_is
    assert "Pages to test" in what_is
    assert "Requirements to Test, Test Cases and the Generate tests button" in what_is
    assert (
        "Set the model in the sidebar, paste a story, review the requirements and test cases, and press Generate tests."
        in what_is
    )
    assert "Run Intelligent Pipeline" not in what_is
    assert "Pages To Scrape" not in what_is

    assert (
        'confirm the test cases. Press <code class="text-amber-300 font-mono text-xs">Generate tests</code> to write the tests.'
        in index
    )
    assert "Run Intelligent Pipeline" not in index
    assert "Photographed from the interactive CLI" not in index
    assert "Rendered from the text output of the interactive CLI on this machine." in index
    assert "Run & Fix page shows the generated pytest file." in index
    assert "typed after the prompt." in index
    assert "Updates included until: 2027-11-26" in install
    assert "Updates to:   2027-11-26" not in install

    assert "cookie banners and sign-in details" in cli_guide
    assert "consent handling and authentication" not in cli_guide
    assert "generate the tests" in cli_guide
    assert "A terminal frame rendered from the real output" in first_run


def test_fresh_home_with_no_server_settles_to_no_answer_without_a_click() -> None:
    unfinished = ProbeResult(models=[], finished=False, elapsed=0.8, budget=0.8)
    with patch("src.ui.streamlit_app.probe_models", return_value=unfinished):
        at = build_sidebar_app()
    assert not at.exception, at.exception
    captions = [cap.value for cap in at.sidebar.caption]
    assert (
        "No answer from the model server at http://localhost:8080 yet. "
        "Start your model server or change Model address in the sidebar."
    ) in captions, captions
    assert not any("Checking your model server" in text for text in captions), captions


def _render_failed_card() -> None:  # pragma: no cover - executed by AppTest
    from src.pytest_output_parser import RunResult, TestResult
    from src.ui.ui_run_results import _render_failed_tests_repair

    raw = "TimeoutError: TimeoutError: Locator.click: Timeout 30000ms exceeded.\nE Call log: waiting for #missing"
    result = TestResult(
        name="test_02_checkout_button",
        status="failed",
        duration=1.0,
        error_message=raw,
        file_path="checkout_flow/test_checkout_flow.py",
    )
    _render_failed_tests_repair([result], RunResult(results=[result], raw_output=raw))


def test_failed_card_shows_the_plain_timeout_preview_and_keeps_raw_error_under_details() -> None:
    at = AppTest.from_function(_render_failed_card, default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    errors = [row.value for row in at.error]
    assert errors == ["Timed out after 30 seconds waiting for the missing element."]
    assert all("TimeoutError" not in text for text in errors), errors
    assert [box.label for box in at.expander] == ["Full error output"]
    assert any("TimeoutError: TimeoutError: Locator.click" in code.value for code in at.code)


def test_cookie_banner_options_have_plain_display_labels() -> None:
    assert _consent_option_label("auto-dismiss") == "Close them automatically"
    assert _consent_option_label("leave-as-is") == "Leave them as they are"
    assert _consent_option_label("other") == "other"
    at = build_sidebar_app()
    assert not at.exception, at.exception
    box = next(box for box in at.selectbox if box.label == "Cookie banners")
    assert list(box.options) == ["Close them automatically", "Leave them as they are"]
