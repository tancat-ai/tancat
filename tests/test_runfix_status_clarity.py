"""j-0578: Run & Fix counts, run history and status copy are clear and truthful.

Covers the pass 1 follow-up findings: package/test count labels, post-run run
history refresh and location, the short suite-change copy, browser Compare Runs
copy, one truthful sidebar LLM status, and a plain coverage-heatmap legend for
small runs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

from src.pipeline_artifact_manager import PackageManifest
from src.run_result_persistence import PersistedRunResult
from src.ui.ui_run_comparison import RunRecord
from src.ui.ui_saved_packages import _format_package_label


def _package_with_three_tests(tmp_path: Path) -> Path:
    package = tmp_path / "package"
    package.mkdir()
    (package / "test_flow.py").write_text(
        "def test_one():\n    pass\n\ndef test_two():\n    pass\n\ndef test_three():\n    pass\n",
        encoding="utf-8",
    )
    return package


# ---------------------------------------------------------------------------
# 1. Counts: 1 package, 3 tests in the chooser; current suite says 3 tests
# ---------------------------------------------------------------------------


def test_saved_package_chooser_label_reads_one_package_three_tests(tmp_path: Path) -> None:
    package = _package_with_three_tests(tmp_path)
    manifest = PackageManifest(
        package_name="package",
        created_at="2026-12-28T10:00:00",
        generated_test_files=["test_flow.py"],
        run_results_count=0,
    )
    label = _format_package_label(manifest, package)
    assert "1 package, 3 tests" in label
    assert "0 runs" in label


# ---------------------------------------------------------------------------
# 2. Run history refreshes after a run and names its location
# ---------------------------------------------------------------------------


def test_runs_for_package_filters_the_workspace_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.ui.shared import runs_for_package

    package = _package_with_three_tests(tmp_path)
    other = tmp_path / "other" / "package"
    other.mkdir(parents=True)
    current = SimpleNamespace(test_package=str(package))
    unrelated = SimpleNamespace(test_package=str(other))
    blank = SimpleNamespace(test_package="")
    monkeypatch.setattr("src.run_result_persistence.load_all_executions", lambda *a, **k: [current, unrelated, blank])
    assert runs_for_package(package) == [current]


def _refresh_history() -> None:  # pragma: no cover - executed by AppTest
    import streamlit as st

    from src.ui.shared import refresh_run_history_state

    refresh_run_history_state(st.session_state["test_package_path"])


def test_refresh_run_history_state_updates_loaded_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = _package_with_three_tests(tmp_path)
    run = PersistedRunResult(run_id="r1", test_package=str(package), total=3, passed=3, skipped=0, failed=0)
    monkeypatch.setattr("src.ui.shared.runs_for_package", lambda path: [run])
    at = AppTest.from_function(_refresh_history, default_timeout=20)
    at.session_state["test_package_path"] = str(package)
    at.session_state["loaded_package_root"] = str(package)
    at.run(timeout=20)
    assert not at.exception, at.exception
    history = at.session_state["loaded_package_history"]
    assert history["total_runs"] == 1
    assert history["total_passed"] == 3
    assert len(at.session_state["loaded_package_runs"]) == 1


def _render_run_section() -> None:  # pragma: no cover - executed by AppTest

    from src.ui.ui_results import ResultsPanel

    ResultsPanel.render_run_section()


def test_run_fix_shows_run_history_count_and_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = _package_with_three_tests(tmp_path)
    run = PersistedRunResult(run_id="r1", test_package=str(package), total=3, passed=3)
    monkeypatch.setattr("src.ui.shared.runs_for_package", lambda path: [run])
    at = AppTest.from_function(_render_run_section, default_timeout=20)
    at.session_state["pipeline_saved_path"] = str(package)
    at.session_state["pipeline_run_result"] = None
    at.run(timeout=20)
    assert not at.exception, at.exception
    captions = " ".join(str(caption.value) for caption in at.caption)
    assert "Run history: 1 run recorded for this suite" in captions
    assert "Evidence & Reports" in captions


# ---------------------------------------------------------------------------
# 3. Short in-place suite change copy
# ---------------------------------------------------------------------------


def test_suite_details_copy_is_short_and_in_place() -> None:
    source = (Path(__file__).resolve().parents[1] / "src" / "ui" / "ui_results.py").read_text(encoding="utf-8")
    assert "open **Saved Packages** on **Run & Fix**" not in source
    assert "Change the suite in **Saved Packages** above" in source


# ---------------------------------------------------------------------------
# 4. Compare Runs uses browser wording
# ---------------------------------------------------------------------------


def _render_compare() -> None:  # pragma: no cover - executed by AppTest
    from src.ui.ui_run_comparison import RunComparison

    RunComparison().render()


def test_compare_runs_empty_state_names_run_and_fix_not_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.ui.ui_run_comparison.list_active_runs", lambda storage=None: ([], tmp_path))
    at = AppTest.from_function(_render_compare, default_timeout=20)
    at.run(timeout=20)
    assert not at.exception, at.exception
    info = " ".join(str(item.value) for item in at.info)
    assert "Run a suite from Run & Fix" in info
    assert "tancat run-tests" not in info


def test_compare_runs_one_run_copy_keeps_browser_instruction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record = RunRecord(
        run_id="r1",
        workspace="default",
        date_text="28 Dec 2026",
        story="Order a loaf",
        site="example.test",
        result="Passed",
        result_kind="passed",
        package_dir=tmp_path / "package",
        run_json_path=tmp_path / "run.json",
        execution=None,
        sort_key=0.0,
    )
    monkeypatch.setattr("src.ui.ui_run_comparison.list_active_runs", lambda storage=None: ([record], tmp_path))
    at = AppTest.from_function(_render_compare, default_timeout=20)
    at.run(timeout=20)
    assert not at.exception, at.exception
    info = " ".join(str(item.value) for item in at.info)
    assert "Need at least two matching runs" in info
    assert "Run the suite from Run & Fix" in info
    assert "tancat run-tests" not in info


def test_compare_runs_missing_execution_state_uses_browser_copy_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = [
        RunRecord(
            run_id=f"r{index}",
            workspace="default",
            date_text=f"{index + 1} Dec 2026",
            story="Order a loaf",
            site="example.test",
            result="Not run yet",
            result_kind="not_run",
            package_dir=tmp_path / f"package-{index}",
            run_json_path=tmp_path / f"run-{index}.json",
            execution=None,
            sort_key=float(index),
        )
        for index in (1, 2)
    ]
    monkeypatch.setattr("src.ui.ui_run_comparison.list_active_runs", lambda storage=None: (records, tmp_path))
    at = AppTest.from_function(_render_compare, default_timeout=20)
    at.run(timeout=20)
    assert not at.exception, at.exception
    info = " ".join(str(item.value) for item in at.info)
    assert "No per-test result is recorded for" in info
    assert "Run the suite from Run & Fix" in info
    assert "tancat run-tests" not in info


# ---------------------------------------------------------------------------
# 5. Sidebar LLM status: one truthful message, stale probe text cleared
# ---------------------------------------------------------------------------


def _render_sidebar_status() -> None:  # pragma: no cover - executed by AppTest
    import streamlit as st

    from src.model_probe import ProbeResult
    from src.ui.streamlit_app import render_llm_status_sidebar

    probe = ProbeResult(
        models=[],
        finished=bool(st.session_state.get("probe_finished", False)),
        elapsed=0.8,
        budget=0.8,
    )
    render_llm_status_sidebar(
        provider=str(st.session_state.get("status_provider", "openai-local")),
        base_url=str(st.session_state.get("status_base_url", "http://localhost:8080/v1")),
        model=str(st.session_state.get("status_model", "llama")),
        probe_result=probe,
        available_models=list(st.session_state.get("status_models", [])),
    )


def _status_text(at: AppTest) -> str:
    parts: list[str] = []
    for group in ("caption", "warning", "error", "success"):
        for item in getattr(at.sidebar, group):
            parts.append(str(item.value))
    return " | ".join(parts)


def test_sidebar_status_is_single_green_after_health_check_replaces_stale_probe() -> None:
    at = AppTest.from_function(_render_sidebar_status, default_timeout=20)
    at.session_state["probe_finished"] = False  # stale checking probe
    at.session_state["llm_health_report"] = "LLM OK - openai-local / llama"
    at.session_state["llm_health_ok"] = True
    at.session_state["llm_health_key"] = ("openai-local", "http://localhost:8080/v1", "llama")
    at.run(timeout=20)
    assert not at.exception, at.exception
    text = _status_text(at)
    assert "LLM connected." in text
    assert "Checking your model server" not in text
    assert "No answer from the model server" not in text
    assert not at.sidebar.warning


def test_sidebar_status_shows_failed_health_check_without_stale_probe() -> None:
    at = AppTest.from_function(_render_sidebar_status, default_timeout=20)
    at.session_state["probe_finished"] = False
    at.session_state["llm_health_report"] = "LLM UNREACHABLE"
    at.session_state["llm_health_ok"] = False
    at.session_state["llm_health_key"] = ("openai-local", "http://localhost:8080/v1", "llama")
    at.run(timeout=20)
    assert not at.exception, at.exception
    text = _status_text(at)
    assert "Could not connect to the model server at http://localhost:8080/v1." in text
    assert "Checking your model server" not in text
    assert "No answer from the model server" not in text
    assert not at.sidebar.success


def test_sidebar_status_hides_stale_health_check_after_key_changes() -> None:
    at = AppTest.from_function(_render_sidebar_status, default_timeout=20)
    at.session_state["probe_finished"] = False
    at.session_state["llm_health_report"] = "LLM OK - old model"
    at.session_state["llm_health_ok"] = True
    at.session_state["llm_health_key"] = ("openai-local", "http://localhost:8080/v1", "old-model")
    at.run(timeout=20)
    assert not at.exception, at.exception
    text = _status_text(at)
    assert "No answer from the model server at http://localhost:8080/v1 yet." in text
    assert "Checking your model server" not in text
    assert "LLM connected" not in text
    assert at.session_state.get("llm_health_report") is None


def test_sidebar_status_keeps_one_probe_message_when_no_check() -> None:
    at = AppTest.from_function(_render_sidebar_status, default_timeout=20)
    at.session_state["probe_finished"] = False
    at.run(timeout=20)
    assert not at.exception, at.exception
    text = _status_text(at)
    assert "No answer from the model server at http://localhost:8080/v1 yet." in text
    assert "Checking your model server" not in text
    assert "No model server answered" not in text

    at2 = AppTest.from_function(_render_sidebar_status, default_timeout=20)
    at2.session_state["probe_finished"] = True
    at2.run(timeout=20)
    assert not at2.exception, at2.exception
    text2 = _status_text(at2)
    assert "No model was listed at http://localhost:8080/v1." in text2
    assert "Checking your model server" not in text2
    assert "No answer from the model server" not in text2


def test_sidebar_status_is_silent_when_models_are_known() -> None:
    at = AppTest.from_function(_render_sidebar_status, default_timeout=20)
    at.session_state["probe_finished"] = True
    at.session_state["status_models"] = ["llama"]
    at.run(timeout=20)
    assert not at.exception, at.exception
    text = _status_text(at)
    assert text == ""


# ---------------------------------------------------------------------------
# 6. Coverage heatmap: small-run note and colour key; empty state stays honest
# ---------------------------------------------------------------------------


def _render_coverage(evidence_path: str) -> None:  # pragma: no cover - executed by AppTest
    from pathlib import Path

    from src.ui.ui_evidence import EvidenceViewer

    EvidenceViewer(Path(evidence_path))._render_coverage_heatmap(Path(evidence_path))


def test_coverage_heatmap_explains_small_run_and_colour_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.heatmap_utils import StoryConfidence
    from src.ui import ui_evidence

    story = StoryConfidence(
        "S01",
        "ai_covered_unreviewed",
        "#9FE1CB",
        3,
        3,
        0,
        0,
        tests=(
            ("TC01.01", "test_one", "passed"),
            ("TC01.02", "test_two", "passed"),
            ("TC01.03", "test_three", "passed"),
        ),
    )
    monkeypatch.setattr(ui_evidence, "build_story_confidence", lambda *a, **k: [story])
    at = AppTest.from_function(_render_coverage, args=(str(tmp_path),), default_timeout=20)
    at.run(timeout=20)
    assert not at.exception, at.exception
    captions = " ".join(str(caption.value) for caption in at.caption)
    markdown = " ".join(str(item.value) for item in at.markdown)
    assert "This run has one story, so the chart has one block." in captions
    assert "Colour key:" in captions
    assert "dark green = tester confirmed" in captions
    assert "Story S01 has 3 tests: 3 passed, 0 failed, 0 skipped." in markdown
    assert "pale green" in markdown


def test_coverage_heatmap_empty_state_keeps_plain_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.ui import ui_evidence

    monkeypatch.setattr(ui_evidence, "build_story_confidence", lambda *a, **k: [])
    at = AppTest.from_function(_render_coverage, args=(str(tmp_path),), default_timeout=20)
    at.run(timeout=20)
    assert not at.exception, at.exception
    info = " ".join(str(item.value) for item in at.info)
    assert "No story results yet" in info
