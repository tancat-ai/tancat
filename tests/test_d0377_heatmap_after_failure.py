"""j-0534 / d-0377: steps after a failure are a separate heatmap bucket.

Mixed pass/fail/after-failure steps must produce Passed / Failed / After failure
counts with after-failure steps excluded from Passed, while their dots and
table rows stay visible. Test-level outcomes, JUnit and evidence exports stay
unchanged; the Jira Markdown report notes the later steps in prose.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from src.artifact_validation import validate_step_points, validate_suite_heatmap
from src.evidence_export import export_evidence
from src.evidence_index import EvidenceIndex
from src.heatmap_utils import _extract_step_points_by_url, _normalise_url, generate_suite_heatmap
from src.report_formatters import generate_html_report, generate_jira_report
from src.sqlite_persistence import SQLitePersistence

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_EVIDENCE = ROOT / "fixtures" / "evidence_visuals_fresh_run" / "runs" / "20261216-133759-generate" / "evidence"
PRODUCTS = "https://automationexercise.com/products"
CART = "https://automationexercise.com/view_cart"


def _step(
    step_type: str,
    *,
    label: str,
    x: float,
    y: float,
    status: str,
    off_course: dict[str, Any] | None = None,
    locator: str = "",
    has_position: bool = True,
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": status, "run_count": 1}
    if off_course:
        result["off_course"] = off_course
    step: dict[str, Any] = {
        "type": step_type,
        "label": label,
        "locator": locator,
        "screenshot": "evidence/shot.png",
        "url": "https://example.com/page",
        "frame_url": "https://example.com/page",
        "frame_doc_width": 1280,
        "frame_doc_height": 900,
        "element": {"viewport_pct": {"x": x, "y": y}} if has_position else {},
        "result": result,
    }
    return step


def _mixed_sidecar(root: Path) -> tuple[Path, Path]:
    evidence = root / "package" / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "shot.png").write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
    )
    sidecar = {
        "schema_version": "1.0",
        "test": {"name": "test_mixed[chromium]", "condition_ref": "TC01.01", "story_ref": "S01", "status": "failed"},
        "page": {"url": "https://example.com/page"},
        "steps": [
            _step("navigate", label="Open page", x=50, y=50, status="passed"),
            _step("assertion", label="Clean pass", x=10, y=20, status="passed", locator="#ok"),
            _step("assertion", label="First failure", x=30, y=40, status="failed", locator="#bad"),
            _step(
                "assertion",
                label="Later pass",
                x=50,
                y=60,
                status="passed",
                off_course={"failed_step": 3},
                locator="#later",
            ),
            _step(
                "click",
                label="Later click",
                x=70,
                y=80,
                status="passed",
                off_course={"failed_step": 3},
                locator="#later2",
            ),
        ],
    }
    path = evidence / "test_mixed.evidence.json"
    path.write_text(json.dumps(sidecar), encoding="utf-8")
    return evidence, path


def test_mixed_steps_produce_after_failure_bucket_not_passed(tmp_path: Path) -> None:
    evidence, path = _mixed_sidecar(tmp_path)
    sidecar = json.loads(path.read_text(encoding="utf-8"))
    points, _ = _extract_step_points_by_url(sidecar)
    url_points = points[_normalise_url("https://example.com/page")]
    by_label = {p["label"]: p for p in url_points}
    assert by_label["Clean pass"]["status"] == "passed"
    assert by_label["First failure"]["status"] == "failed"
    assert by_label["Later pass"]["status"] == "after_failure"
    assert by_label["Later click"]["status"] == "after_failure"

    html = generate_suite_heatmap(evidence_dir=evidence, page_url="https://example.com/page")
    assert re.search(r"Passed: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
    assert re.search(r"Failed: (\d+)", html).group(1) == "1"  # type: ignore[union-attr]
    assert re.search(r"After failure: (\d+)", html).group(1) == "2"  # type: ignore[union-attr]
    assert "Click, fill and check steps:</strong> 4 (4 shown as circles, 0 with no circle)" in html
    assert 'data-filter="after_failure"' in html
    assert ">After failure</button>" in html
    assert "● After failure" in html
    assert ">After failure</th>" in html

    all_points = json.loads(re.search(r"const allPoints = (.*?);\n", html, re.DOTALL).group(1))  # type: ignore[union-attr]
    assert [p["status"] for p in all_points if p["label"] in ("Later pass", "Later click")] == [
        "after_failure",
        "after_failure",
    ]
    aggregated = json.loads(re.search(r"const aggregated = (.*?);\n", html, re.DOTALL).group(1))  # type: ignore[union-attr]
    assert len(aggregated) == 4
    assert sum(e["after_failure"] for e in aggregated) == 2
    assert sum(e["passed"] for e in aggregated) == 1
    assert any(e["dominant_status"] == "after_failure" for e in aggregated)
    # Test outcome is still failed; per-test status was not changed.
    assert all(p["test_status"] == "failed" for p in all_points)
    assert [i for i in validate_suite_heatmap(evidence, "https://example.com/page") if i.severity == "error"] == []
    assert validate_step_points(points) == []


def test_after_failure_step_without_position_is_listed_not_passed(tmp_path: Path) -> None:
    evidence = tmp_path / "package" / "evidence"
    evidence.mkdir(parents=True)
    sidecar = {
        "schema_version": "1.0",
        "test": {"name": "test_unlocated_later", "status": "failed"},
        "page": {"url": "https://example.com/page"},
        "steps": [
            _step("assertion", label="First failure", x=30, y=40, status="failed", locator="#bad"),
            _step(
                "assertion",
                label="Later unseen",
                x=0,
                y=0,
                status="passed",
                off_course={"failed_step": 1},
                locator="#later",
                has_position=False,
            ),
        ],
    }
    (evidence / "test_test_unlocated_later.evidence.json").write_text(json.dumps(sidecar), encoding="utf-8")
    html = generate_suite_heatmap(evidence_dir=evidence, page_url="https://example.com/page")
    assert "After failure: 1" in html
    assert "Steps with no position on the screenshot (1)" in html
    assert "After failure</span>" in html and "Later unseen" in html
    assert "Passed: 0" in html
    assert [i for i in validate_suite_heatmap(evidence, "https://example.com/page") if i.severity == "error"] == []


def test_fixture_counts_products_and_cart_keep_test_outcomes() -> None:
    products = generate_suite_heatmap(evidence_dir=FIXTURE_EVIDENCE, page_url=PRODUCTS)
    assert "Passed: 5" in products and "After failure: 2" in products
    assert "Failed: 1" in products and "Skipped: 1" in products
    assert "<strong>Click, fill and check steps:</strong> 9 (7 shown as circles, 2 with no circle)" in products
    assert "Tests that reached this page:</strong> 4 (passed 1, failed 2, skipped 1)" in products
    assert validate_suite_heatmap(FIXTURE_EVIDENCE, PRODUCTS) == []

    cart = generate_suite_heatmap(evidence_dir=FIXTURE_EVIDENCE, page_url=CART)
    assert "Passed: 1" in cart and "After failure: 1" in cart and "Failed: 1" in cart
    assert "<strong>Click, fill and check steps:</strong> 3 (2 shown as circles, 1 with no circle)" in cart
    assert "Tests that reached this page:</strong> 1 (passed 0, failed 1, skipped 0)" in cart
    assert validate_suite_heatmap(FIXTURE_EVIDENCE, CART) == []


def test_validator_flags_a_missing_after_failure_count(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.artifact_validation as validation

    real = validation.generate_suite_heatmap

    def tampered(**kwargs: Any) -> str:
        html = real(**kwargs)
        return html.replace("After failure: 2", "After failure: 0", 1)

    monkeypatch.setattr(validation, "generate_suite_heatmap", tampered)
    issues = validate_suite_heatmap(FIXTURE_EVIDENCE, PRODUCTS)
    assert any(i.severity == "error" and "after_failure" in i.message for i in issues), issues


def test_html_report_heatmap_uses_the_after_failure_bucket() -> None:
    html = generate_html_report([], evidence_dir=FIXTURE_EVIDENCE)
    assert "Steps that ran after an earlier failure are marked After failure in amber" in html
    assert "After failure: 2" in html
    assert "Passed: 5" in html


def test_jira_report_names_steps_after_failure_without_new_status() -> None:
    coverage = [
        {
            "test_name": "test_mixed",
            "status": "failed",
            "duration": 1.0,
            "screenshots": [],
            "error_message": "",
            "journey": {"failed_steps": [{"step": 3, "error": "boom"}], "later_steps": 2},
        }
    ]
    report = generate_jira_report(coverage)
    assert "Steps after a failure: 2 ran, not counted as passes." in report
    assert "Total Tests: 1 | Passed: 0 | Failed: 1 | Skipped: 0 | Pending: 0 | Unknown: 0" in report
    clean = generate_jira_report([{"test_name": "clean", "status": "passed", "duration": 1.0, "screenshots": []}])
    assert "Steps after a failure:" not in clean


def test_junit_and_csv_keep_test_level_status_when_steps_are_after_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.usage_meter import UsageMeter

    monkeypatch.setattr(UsageMeter, "_ledger", lambda self: tmp_path / "usage_ledger.json")
    evidence, sidecar = _mixed_sidecar(tmp_path / "generated_tests")
    idx = EvidenceIndex(db=SQLitePersistence(db_path=tmp_path / "index.sqlite"))
    idx.build_or_refresh(base_dir=evidence.parent.parent)

    junit = export_evidence(idx, "junit")
    root = ET.fromstring(junit)
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "1"
    assert suite.get("failures") == "1"
    assert suite.get("errors") == "0"
    assert suite.get("skipped") == "0"
    case = suite.find("testcase")
    assert case is not None and case.find("failure") is not None

    csv_text = export_evidence(idx, "csv")
    header = csv_text.splitlines()[0].lstrip("\ufeff").split(",")
    row = csv_text.splitlines()[1].split(",")
    assert row[header.index("status")] == "failed"
    ndjson = export_evidence(idx, "ndjson").strip()
    parsed = json.loads(ndjson)
    assert parsed["test"]["status"] == "failed"
    assert any((s.get("result") or {}).get("off_course") for s in parsed["steps"])
