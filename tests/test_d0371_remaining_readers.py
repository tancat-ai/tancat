"""d-0371: remaining readers use the honest status; error outcomes count as failures.

Follow-up to d-0304: Gantt, the Streamlit run-evidence expander and the report
formatters must not show a skipped sidecar/row as skipped when a step failed (or
errored); failure diagnostics and promoted error reasons must collect ``error``
steps too, not only status ``failed``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.evidence_loader import effective_test_status, get_failure_diagnostics, get_screenshot_paths
from src.gantt_utils import build_durations_csv, build_gantt_summary_sentences, load_gantt_entries
from src.pipeline_run_service import _enrich_errors_from_evidence
from src.pytest_output_parser import RunResult, TestResult
from src.report_formatters import generate_html_report, generate_jira_report, generate_local_report


def _step(
    index: int,
    *,
    status: str = "passed",
    step_type: str = "click",
    label: str = "Click Car Insurance",
    error: str | None = None,
    failure_note: str | None = None,
    screenshot: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status, "run_count": 1}
    if error is not None:
        result["error"] = error
    if failure_note is not None:
        result["failure_note"] = failure_note
    return {
        "step": index,
        "type": step_type,
        "label": label,
        "locator": "#accountNext",
        "screenshot": screenshot,
        "element": {},
        "url": "http://localhost:8781/page.html",
        "frame_url": "http://localhost:8781/page.html",
        "result": result,
    }


def _sidecar(
    status: str = "skipped",
    *,
    failed_status: str = "failed",
    with_failure: bool = True,
    duration_s: float = 2.0,
) -> dict[str, Any]:
    steps = [_step(1, step_type="navigate", label="Open page", screenshot="evidence/s1.png")]
    if with_failure:
        steps.append(
            _step(
                2,
                status=failed_status,
                error="Timeout 5000ms exceeded waiting for #accountNext",
                failure_note="locator not found: #accountNext",
                screenshot="evidence/s2.png",
            )
        )
    return {
        "schema_version": "1.0",
        "test": {
            "name": "test_tc01_02_select_car_insurance_product[chromium]",
            "condition_ref": "TC01.02",
            "story_ref": "S01",
            "status": status,
            "duration_s": duration_s,
            "skip_reason": "action not emitted: hidden control",
        },
        "page": {"url": "http://localhost:8781/page.html"},
        "steps": steps,
    }


def _write(evidence_dir: Path, name: str, payload: dict[str, Any]) -> Path:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / f"{name}.evidence.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.mark.parametrize("failed_status", ["failed", "error"])
def test_gantt_reads_effective_status_and_keeps_failed_out_of_skipped(tmp_path: Path, failed_status: str) -> None:
    evidence_dir = tmp_path / "evidence"
    fast = _sidecar("passed", with_failure=False, duration_s=1.0)
    fast["test"].update({"name": "test_tc01_01_fast", "status": "passed"})
    _write(evidence_dir, "test_tc01_01_fast", fast)
    _write(
        evidence_dir,
        "test_tc01_02_failed_step",
        _sidecar("skipped", failed_status=failed_status, with_failure=True, duration_s=10.0),
    )
    genuine = _sidecar("skipped", with_failure=False, duration_s=20.0)
    genuine["test"].update({"name": "test_tc01_03_genuine_skip", "status": "skipped"})
    _write(evidence_dir, "test_tc01_03_genuine_skip", genuine)
    entries = {entry.test_name: entry for entry in load_gantt_entries(evidence_dir)}
    assert entries["test_tc01_02_select_car_insurance_product[chromium]"].status == "failed"
    assert entries["test_tc01_01_fast"].status == "passed"
    assert entries["test_tc01_03_genuine_skip"].status == "skipped"
    # The failed-over-skip entry is executed (10s) and slowest; the genuine skip
    # (20s) stays out of the fastest/slowest pick.
    fastest, slowest, _coverage = build_gantt_summary_sentences(list(entries.values()), total_expected=3)
    assert "TC01.02" in slowest
    assert "TC01.03" not in slowest
    csv = build_durations_csv(list(entries.values()))
    assert "test_tc01_02_select_car_insurance_product,failed,10.00" in csv
    assert "test_tc01_03_genuine_skip,skipped,20.00" in csv


@pytest.mark.parametrize("failed_status", ["failed", "error"])
def test_streamlit_run_evidence_expander_shows_failed_over_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_status: str
) -> None:
    from src.ui import streamlit_app

    package = tmp_path / "package"
    _write(package / "evidence", "test_tc01_02[chromium]", _sidecar("skipped", failed_status=failed_status))

    expanders: list[tuple[str, Any]] = []
    captions: list[str] = []

    class _Expander:
        def __enter__(self) -> _Expander:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    def fake_expander(label: str, icon: Any = None, expanded: bool = False) -> _Expander:
        expanders.append((label, icon))
        return _Expander()

    monkeypatch.setattr(streamlit_app.st, "divider", lambda: None)
    monkeypatch.setattr(streamlit_app.st, "expander", fake_expander)
    monkeypatch.setattr(streamlit_app.st, "caption", lambda text: captions.append(str(text)))
    monkeypatch.setattr(streamlit_app.st, "write", lambda *a, **k: None)
    monkeypatch.setattr(streamlit_app.st, "image", lambda *a, **k: None)

    streamlit_app._render_run_evidence(str(package))

    labels = dict(expanders)
    assert "test_tc01_02_select_car_insurance_product[chromium]" in labels
    assert labels["test_tc01_02_select_car_insurance_product[chromium]"] == ":material/error:"
    assert any(c.startswith("Failed ") for c in captions), captions
    assert not any(c.startswith("Skipped ") for c in captions), captions


@pytest.mark.parametrize("failed_status", ["failed", "error"])
def test_report_formatters_show_failed_for_skipped_row_with_failed_step(
    failed_status: str,
) -> None:
    row = {
        "test_name": "test_tc01_02_select_car_insurance_product",
        "status": "skipped",
        "skip_reason": "action not emitted: hidden control",
        "duration": 2.0,
        "error_message": "",
        "failure_note": "locator not found: #accountNext",
        "page_url": "http://localhost:8781/page.html",
        "journey": {
            "failed_steps": [
                {
                    "step": 2,
                    "type": "click",
                    "label": "Click Car Insurance",
                    "error": "Timeout 5000ms exceeded waiting for #accountNext",
                }
            ]
        },
    }

    local = generate_local_report([row])
    assert "- **Failed:** 1" in local
    assert "- **Skipped:** 0" in local
    assert "- **Status:** failed" in local
    assert "#### Failure Diagnostics" in local
    assert "**Step 2**" in local
    assert "action not emitted: hidden control (a step failed before the skip)" in local

    jira = generate_jira_report([row])
    assert "Failed: 1" in jira
    assert "Skipped: 0" in jira
    assert "*Status:* failed" in jira
    assert "*-- Failure Diagnostics --*" in jira

    html = generate_html_report([row])
    assert "status-badge status-failed'>FAILED</span>" in html
    assert "nav-failed" in html
    assert "Failure Diagnostics" in html
    assert "Step 2" in html


def test_report_formatters_use_own_steps_and_failure_note_for_legacy_rows() -> None:
    row_with_steps = {
        "test_name": "legacy_steps",
        "status": "skipped",
        "steps": [_step(1, status="error", error="boom")],
        "duration": 1.0,
    }
    assert generate_local_report([row_with_steps]).count("- **Status:** failed") == 1
    row_with_note = {
        "test_name": "legacy_note",
        "status": "skipped",
        "failure_note": "a step failed before the skip",
        "duration": 1.0,
    }
    html = generate_html_report([row_with_note])
    assert "status-badge status-failed'>FAILED</span>" in html


@pytest.mark.parametrize("failed_status", ["failed", "error"])
def test_failure_diagnostics_and_screenshots_include_error_outcomes(failed_status: str) -> None:
    evidence = _sidecar("skipped", failed_status=failed_status)
    assert effective_test_status(evidence["test"], evidence["steps"]) == "failed"
    diag = get_failure_diagnostics(evidence)
    assert diag["test_status"] == "failed"
    assert len(diag["failed_steps"]) == 1
    assert diag["failed_steps"][0]["step_number"] == 2
    assert "Timeout" in diag["failed_steps"][0]["error_summary"]
    assert diag["failed_steps"][0]["failure_note"] == "locator not found: #accountNext"
    paths = get_screenshot_paths(evidence)
    assert "evidence/s2.png" in paths


@pytest.mark.parametrize("failed_status", ["failed", "error"])
def test_tracker_journey_off_course_and_verdict_include_error_steps(tmp_path: Path, failed_status: str) -> None:
    from src.evidence_tracker import EvidenceTracker

    page = MagicMock()
    page.url = "http://localhost:8781/page.html"
    tracker = EvidenceTracker(page, "test_tc01_02", test_package_dir=tmp_path)
    tracker.journey_hooked = True
    tracker.steps.append(_step(1, status="passed"))
    tracker.steps.append(
        _step(
            2,
            status=failed_status,
            error="Timeout 5000ms exceeded waiting for #accountNext",
            failure_note="locator not found: #accountNext",
        )
    )
    tracker.steps.append(_step(3, status="passed"))

    failures = tracker.journey_failures()
    assert [failure["step"] for failure in failures] == [2]
    assert "Timeout 5000ms" in failures[0]["error"]
    assert tracker._mark_off_course_steps() == {"failed_step": 2}
    assert tracker.steps[2]["result"]["off_course"] == {"failed_step": 2}

    tracker.write("skipped", skip_reason="action not emitted")
    payload = json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))
    assert payload["test"]["status"] == "failed"
    assert payload["test"]["verdict"]["status"] == "failed"
    assert "Timeout 5000ms" in payload["test"]["verdict"]["reason"]
    assert payload["journey"]["failed_steps"][0]["step"] == 2


@pytest.mark.parametrize("failed_status", ["failed", "error"])
def test_run_service_promoted_reason_includes_error_step(tmp_path: Path, failed_status: str) -> None:
    package = tmp_path / "package"
    sidecar_name = "test_tc01_02_select_car_insurance_product[chromium]"
    _write(package / "evidence", sidecar_name, _sidecar("skipped", failed_status=failed_status))
    result = TestResult(
        name=sidecar_name,
        status="skipped",
        duration=1.0,
        error_message="",
        file_path="test.py",
    )
    run_result = RunResult(results=[result], total=1, passed=0, failed=0, skipped=1, errors=0)

    _enrich_errors_from_evidence(run_result, package)

    assert result.status == "failed"
    assert (run_result.total, run_result.passed, run_result.failed, run_result.skipped) == (1, 0, 1, 0)
    assert "Timeout 5000ms" in result.error_message
