"""j-0467: Run & Fix is led by run/fix actions, with readable result text.

The page used to open on a full-height code viewer, pushing the run buttons and
the failing tests below the fold. These tests pin the hierarchy rule and the
plain-word status column introduced by the design pass.
"""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

REPO = Path(__file__).resolve().parents[1]


def test_run_fix_leads_with_run_actions_before_generated_suite_files() -> None:
    source = (REPO / "src" / "ui" / "streamlit_app.py").read_text(encoding="utf-8")
    page = source[source.index("def run_fix_page() -> None:") : source.index("# Page: Evidence & Reports")]
    assert page.index("ResultsPanel.render_run_section()") < page.index('st.expander("Generated suite"')
    assert page.index('st.expander("Generated suite"') < page.index("ResultsPanel.render_tabs(")
    assert "No current suite loaded" in page


def _render_results() -> None:  # pragma: no cover - executed by AppTest
    from src.pytest_output_parser import RunResult, TestResult
    from src.ui.ui_run_results import RunResultsDisplay

    result = RunResult(
        results=[
            TestResult(name="test_a", status="passed", duration=1.2, error_message="", file_path="t.py"),
            TestResult(
                name="test_b",
                status="failed",
                duration=0.4,
                error_message="E Failed: locator missing",
                file_path="t.py",
            ),
            TestResult(name="test_c", status="skipped", duration=0.0, error_message="unresolved", file_path="t.py"),
        ],
        total=3,
        passed=1,
        failed=1,
        skipped=1,
        errors=0,
    )
    RunResultsDisplay.render(result)


def test_run_results_use_word_statuses_and_keep_the_command_in_an_expander() -> None:
    at = AppTest.from_function(_render_results, default_timeout=20)
    at.session_state["pipeline_run_command"] = "pytest -q tests"
    at.session_state["pipeline_criteria"] = ""
    at.session_state["pipeline_results"] = ""
    at.session_state["pipeline_saved_path"] = ""
    at.run(timeout=20)

    assert not at.exception, at.exception
    assert [m.label for m in at.metric] == ["Total", "Passed", "Failed", "Skipped", "Errors"]
    assert [s.value for s in at.subheader] == ["Test results", "Failed tests", "Skipped tests"]
    assert "Pytest command" in [e.label for e in at.expander]
    assert len(at.dataframe) == 1
    table = at.dataframe[0].value
    assert list(table["Status"]) == ["Passed", "Failed", "Skipped"]
    assert list(table["Test"]) == ["test_a", "test_b", "test_c"]
    assert [e.value for e in at.error] == ["Failed: locator missing"]
