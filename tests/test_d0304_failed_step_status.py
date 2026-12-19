"""d-0304: a failed step must surface as failed over a skipped test's status.

The reported cases: test_tc01_02, tc01_05, tc01_06, tc01_07 and tc01_12 had a
top-level ``skipped`` test status while step 3's click had failed (locator not
found), so the failure hid behind the skip. These tests exercise every reader
of a sidecar plus the tracker/run-service/package-report write paths.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.evidence_loader import effective_test_status
from src.evidence_report import (
    _effective_test_status,
    generate_annotated_journey,
    list_evidence_from_package,
)
from src.evidence_tracker import EvidenceTracker
from src.heatmap_utils import _extract_step_points_by_url, build_story_confidence, generate_suite_heatmap
from src.pipeline_run_service import _enrich_errors_from_evidence
from src.pytest_output_parser import RunResult, TestResult
from src.sqlite_persistence import SQLitePersistence

REPORTED_CASES = [
    ("test_tc01_02_select_car_insurance_product", "TC01.02"),
    ("test_tc01_05_add_vehicle_via_registration_lookup", "TC01.05"),
    ("test_tc01_06_select_usage_type", "TC01.06"),
    ("test_tc01_07_set_no_claims_discount_and_parking", "TC01.07"),
    ("test_tc01_12_quote_confirmation_reference", "TC01.12"),
]

_URL = "http://localhost:8781/generated_tests/mock_insurance_site.html"


def _sidecar(
    name: str,
    condition_ref: str,
    *,
    status: str = "skipped",
    failed_step: bool = True,
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = [
        {
            "step": 1,
            "type": "navigate",
            "label": "Navigate to the LV quote page",
            "value": _URL,
            "screenshot": "evidence/shot.png",
            "element": {},
            "url": _URL,
            "frame_url": _URL,
            "frame_doc_width": 1280,
            "frame_doc_height": 900,
            "result": {"status": "passed", "run_count": 1},
        }
    ]
    if failed_step:
        steps.extend(
            [
                {
                    "step": 2,
                    "type": "fill",
                    "label": "Enter email",
                    "locator": "#email",
                    "screenshot": "evidence/shot.png",
                    "element": {},
                    "url": _URL,
                    "frame_url": _URL,
                    "frame_doc_width": 1280,
                    "frame_doc_height": 900,
                    "result": {"status": "passed", "run_count": 1},
                },
                {
                    "step": 3,
                    "type": "click",
                    "label": "Click Car Insurance",
                    "locator": "#accountNext",
                    "screenshot": "evidence/shot.png",
                    "element": {},
                    "url": _URL,
                    "frame_url": _URL,
                    "frame_doc_width": 1280,
                    "frame_doc_height": 900,
                    "result": {
                        "status": "failed",
                        "run_count": 1,
                        "error": "Locator.click: Timeout 5000ms exceeded waiting for #accountNext",
                        "failure_note": "locator not found: #accountNext",
                    },
                },
            ]
        )
    return {
        "schema_version": "1.0",
        "test": {
            "name": name,
            "condition_ref": condition_ref,
            "story_ref": "S01",
            "status": status,
            "skip_reason": "action not emitted: click on 'Car Insurance' targets hidden #accountNext",
        },
        "page": {"url": _URL},
        "steps": steps,
    }


def _write_sidecar(evidence_dir: Path, name: str, payload: dict[str, Any]) -> Path:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / f"{name}[chromium].evidence.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


@pytest.mark.parametrize(("name", "condition_ref"), REPORTED_CASES)
def test_reported_cases_read_failed_not_skipped(tmp_path: Path, name: str, condition_ref: str) -> None:
    payload = _sidecar(name, condition_ref)
    sidecar_path = _write_sidecar(tmp_path / "package" / "evidence", name, payload)

    assert effective_test_status(payload["test"], payload["steps"]) == "failed"
    assert _effective_test_status(payload["test"], payload["steps"]) == "failed"

    html = generate_annotated_journey(sidecar_path=sidecar_path, title=name)
    assert ">FAILED</span>" in html
    assert ">SKIPPED</span>" not in html
    assert "Test skipped" not in html
    assert "A step failed before the test skipped" in html
    assert "action not emitted" in html
    assert "#accountNext" in html
    assert "All steps passed" not in html

    text = generate_annotated_journey(sidecar_path=sidecar_path, bug_report_mode=True)
    assert "BUG REPORT" in text
    assert "Status:        failed" in text
    assert "Skip reason:" in text
    assert "action not emitted" in text
    assert "Step 3: [CLICK] Click Car Insurance" in text


def test_genuine_skip_with_only_passed_steps_stays_skipped(tmp_path: Path) -> None:
    payload = _sidecar("test_tc01_02_skip_only", "TC01.02", failed_step=False)
    sidecar_path = _write_sidecar(tmp_path / "package" / "evidence", "test_tc01_02_skip_only", payload)

    assert effective_test_status(payload["test"], payload["steps"]) == "skipped"
    html = generate_annotated_journey(sidecar_path=sidecar_path, title="skip")
    assert ">SKIPPED</span>" in html
    assert ">FAILED</span>" not in html
    assert "Test skipped" in html
    assert "action not emitted" in html
    text = generate_annotated_journey(sidecar_path=sidecar_path, bug_report_mode=True)
    assert "Status:        skipped" in text


def test_package_list_story_confidence_and_heatmap_read_failed(tmp_path: Path) -> None:
    package = tmp_path / "package"
    evidence_dir = package / "evidence"
    payload = _sidecar(*REPORTED_CASES[0])
    _write_sidecar(evidence_dir, REPORTED_CASES[0][0], payload)

    listed = list_evidence_from_package(package)
    assert listed is not None
    assert listed.failed == 1 and listed.skipped == 0
    assert listed.tests[0].status == "failed"
    assert listed.tests[0].has_failure is True

    stories = build_story_confidence(evidence_dir)
    assert len(stories) == 1
    assert stories[0].failed_conditions == 1
    assert stories[0].skipped_conditions == 0
    assert stories[0].level == "gap_open_question"

    points_by_url, _frames = _extract_step_points_by_url(payload)
    points = [point for url_points in points_by_url.values() for point in url_points]
    assert points
    assert all(point.get("test_status") == "failed" for point in points)

    html = generate_suite_heatmap(evidence_dir=evidence_dir, page_url=_URL)
    assert "Failed: 1" in html
    assert "Skipped: 0" in html


def test_evidence_index_and_exports_carry_failed_status(tmp_path: Path) -> None:
    base = tmp_path / "generated_tests"
    package = base / "test_pkg"
    payload = _sidecar(*REPORTED_CASES[0])
    _write_sidecar(package / "evidence", REPORTED_CASES[0][0], payload)

    db = SQLitePersistence(db_path=tmp_path / "index.sqlite")
    index = EvidenceIndex(db=db)
    assert index.build_or_refresh(base_dir=base) == 1
    results = index.search()
    assert len(results) == 1
    assert results[0].status == "failed"

    csv_text = export_evidence(index, "csv", charge_meter=False, enforce_cap=False)
    assert "failed" in csv_text
    assert "skipped" not in csv_text.splitlines()[1].split(",")[3]
    assert "failed - not verified" in csv_text

    ndjson = [
        json.loads(line)
        for line in export_evidence(index, "ndjson", charge_meter=False, enforce_cap=False).splitlines()
    ]
    assert ndjson[0]["test"]["status"] == "failed"

    junit = export_evidence(index, "junit", charge_meter=False, enforce_cap=False)
    assert 'failures="1"' in junit
    assert 'skipped="0"' in junit
    assert "<failure" in junit


def test_tracker_write_skipped_after_failed_step_records_failed(tmp_path: Path) -> None:
    page = MagicMock()
    page.url = _URL
    tracker = EvidenceTracker(page, "test_tc01_02", test_package_dir=tmp_path)
    tracker.journey_hooked = True
    tracker.steps.append(
        {
            "step": 1,
            "type": "click",
            "label": "Click Car Insurance",
            "locator": "#accountNext",
            "result": {"status": "failed", "error": "locator not found: #accountNext"},
        }
    )
    tracker.write("skipped", skip_reason="action not emitted")

    payload = json.loads(tracker.sidecar_path.read_text(encoding="utf-8"))
    assert payload["test"]["status"] == "failed"
    assert payload["test"]["outcome"] == "failed"
    assert payload["test"]["verdict"]["status"] == "failed"
    assert tracker.run_history["failed_runs"] == 1
    assert tracker.run_history.get("skipped_runs", 0) == 0


def test_run_service_status_reconciles_failed_step_over_skip(tmp_path: Path) -> None:
    package = tmp_path / "package"
    payload = _sidecar(*REPORTED_CASES[0])
    _write_sidecar(package / "evidence", REPORTED_CASES[0][0], payload)
    result = TestResult(
        name="test_tc01_02_select_car_insurance_product[chromium]",
        status="skipped",
        duration=1.0,
        error_message="",
        file_path="test.py",
    )
    run_result = RunResult(results=[result], total=1, passed=0, failed=0, skipped=1, errors=0)

    _enrich_errors_from_evidence(run_result, package)

    assert result.status == "failed"
    assert (run_result.total, run_result.passed, run_result.failed, run_result.skipped) == (1, 0, 1, 0)
    assert "#accountNext" in result.error_message
