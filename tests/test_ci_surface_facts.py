"""j-0452 (G3): the CI action keeps the product's run facts.

The CI report files (report.md/json/html) carry the same S facts as the product
package reports: totals including skipped, per-test reason, criterion, verdict
and run id. The CI pytest run is routed through PipelineRunService, so a run
row lands in the workspace results DB, and both report.html files tell the same
story (the package's refreshed report is emitted by CI).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import action.report as ci_report

ROOT = Path(__file__).resolve().parent.parent


def _junit(tmp_path: Path) -> Path:
    path = tmp_path / "junit.xml"
    path.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="3" failures="1" errors="0" skipped="1" time="4.25">
    <testcase name="test_01_pass[chromium]" classname="test_fixture" time="1.0"/>
    <testcase name="test_02_fail[chromium]" classname="test_fixture" time="2.0">
      <failure message="AssertionError: expected 'expected' == 'actual'">AssertionError: expected 'expected' == 'actual'</failure>
    </testcase>
    <testcase name="test_03_skip[chromium]" classname="test_fixture" time="0.25">
      <skipped message="check not run: no page was recorded"/>
    </testcase>
  </testsuite>
</testsuites>
""",
        encoding="utf-8",
    )
    return path


def _run_package(tmp_path: Path) -> tuple[Path, Path]:
    run_dir = tmp_path / "runs" / "run-0452"
    package = run_dir / "package"
    package.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": "run-0452", "kind": "run"}), encoding="utf-8")
    rows = [
        {
            "test_name": "TC01.01",
            "test_id": "test_01_pass[chromium]",
            "test_file": "test_fixture.py",
            "tc_id": "TC01.01",
            "condition_ref": "TC01.01",
            "criterion": "Navigate to the products page and verify the list",
            "story_ref": "S01",
            "status": "passed",
            "duration": 1.0,
            "run_status": "passed",
            "run_result": "",
            "error_message": "",
            "skip_reason": "",
            "page_url": "https://example.test/products",
            "verdict": {"status": "passed", "label": "passed", "reason": ""},
            "verification": {"status": "verified_by_element", "label": "verified by element", "checked": "'#x'"},
        },
        {
            "test_name": "TC01.02",
            "test_id": "test_02_fail[chromium]",
            "test_file": "test_fixture.py",
            "tc_id": "TC01.02",
            "condition_ref": "TC01.02",
            "criterion": "Add the Blue Top product to the cart",
            "story_ref": "S02",
            "status": "failed",
            "duration": 2.0,
            "run_status": "failed",
            "run_result": "AssertionError: expected 'expected' == 'actual'",
            "error_message": "AssertionError: expected 'expected' == 'actual'",
            "failure_note": "AssertionError: expected 'expected' == 'actual'",
            "skip_reason": "",
            "page_url": "https://example.test/products",
            "verdict": {"status": "failed", "label": "failed - not verified", "reason": "assertion failed"},
            "verification": {"status": "failed", "label": "failed - not verified", "checked": ""},
        },
        {
            "test_name": "TC01.03",
            "test_id": "test_03_skip[chromium]",
            "test_file": "test_fixture.py",
            "tc_id": "TC01.03",
            "condition_ref": "TC01.03",
            "criterion": "Verify the cart shows Blue Top",
            "story_ref": "S03",
            "status": "skipped",
            "duration": 0.25,
            "run_status": "skipped",
            "run_result": "check not run: no page was recorded",
            "error_message": "",
            "skip_reason": "check not run: no page was recorded",
            "page_url": "https://example.test/view_cart",
            "verdict": {"status": "skipped", "label": "skipped", "reason": "check not run: no page was recorded"},
            "verification": {"status": "skipped", "label": "skipped", "checked": "", "reason": ""},
        },
    ]
    payload = {
        "schema_version": "1.0",
        "run_id": "run-0452",
        "package": "package",
        "story": "fixture story",
        "url": "https://example.test/",
        "provider": "openai-local",
        "model": "llama",
        "total": 3,
        "passed": 1,
        "failed": 1,
        "skipped": 1,
        "pending": 0,
        "unknown": 0,
        "duration_s": 4.25,
        "summary": {"total": 3, "passed": 1, "failed": 1, "skipped": 1, "pending": 0, "unknown": 0, "duration_s": 4.25},
        "coverage": rows,
    }
    (package / "report_local.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    (package / "report.html").write_text(
        "<!DOCTYPE html><html><body><h1>product report</h1>"
        "<p>test_01_pass[chromium] PASSED</p><p>test_02_fail[chromium] FAILED</p>"
        "<p>test_03_skip[chromium] SKIPPED — check not run: no page was recorded</p></body></html>",
        encoding="utf-8",
    )
    return package, run_dir


def test_ci_report_carries_product_facts_in_json_markdown_and_html(tmp_path: Path) -> None:
    package, _run_dir = _run_package(tmp_path)
    out = tmp_path / "results"
    rc = ci_report.main(
        [
            "--mode",
            "run-existing",
            "--junit",
            str(_junit(tmp_path)),
            "--package",
            str(package),
            "--workspace",
            "ai-test-workspace",
            "--output",
            str(out),
        ]
    )
    assert rc == 0

    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    # Run facts and totals including skipped.
    assert report["schema_version"] == "1.0"
    assert report["run_id"] == "run-0452"
    assert report["tests"]["total"] == 3
    assert report["tests"]["passed"] == 1
    assert report["tests"]["failed"] == 1
    assert report["tests"]["skipped"] == 1
    assert report["summary"]["skipped"] == 1
    # Per-test facts: reasons, criterion, verdict, status.
    by_name = {row["test"]: row for row in report["results"]}
    assert set(by_name) == {"test_01_pass[chromium]", "test_02_fail[chromium]", "test_03_skip[chromium]"}
    assert by_name["test_01_pass[chromium]"]["status"] == "passed"
    assert by_name["test_01_pass[chromium]"]["criterion"] == "Navigate to the products page and verify the list"
    assert by_name["test_01_pass[chromium]"]["verdict"] == "passed"
    failed = by_name["test_02_fail[chromium]"]
    assert failed["status"] == "failed"
    assert "expected" in failed["reason"] and "actual" in failed["reason"]
    assert failed["criterion"] == "Add the Blue Top product to the cart"
    assert "verified_by_element" not in json.dumps(failed["verdict"])
    skipped = by_name["test_03_skip[chromium]"]
    assert skipped["status"] == "skipped"
    assert skipped["skip_reason"] == "check not run: no page was recorded"
    assert skipped["criterion"] == "Verify the cart shows Blue Top"
    assert report["skipped_tests"][0]["skip_reason"] == "check not run: no page was recorded"

    md = (out / "report.md").read_text(encoding="utf-8")
    assert "**Run:** `run-0452`" in md
    assert "3 (1 passed · 1 failed · 0 errors · 1 skipped)" in md
    for expected_bit in (
        "test_01_pass[chromium]",
        "test_02_fail[chromium]",
        "test_03_skip[chromium]",
        "Navigate to the products page and verify the list",
        "Add the Blue Top product to the cart",
        "Verify the cart shows Blue Top",
        "verdict: failed - not verified",
        "skip reason: check not run: no page was recorded",
        "reason: AssertionError: expected 'expected' == 'actual'",
    ):
        assert expected_bit in md, f"report.md missing {expected_bit!r}"

    html = (out / "report.html").read_text(encoding="utf-8")
    product_html = (package / "report.html").read_text(encoding="utf-8")
    assert html == product_html, "CI report.html and the package report.html must tell the same story"


def test_ci_report_without_product_html_renders_all_rows(tmp_path: Path) -> None:
    """The fallback HTML carries passed/skipped/failed rows, not only failures."""
    junit = _junit(tmp_path)
    out = tmp_path / "results"
    assert ci_report.main(["--mode", "run-existing", "--junit", str(junit), "--output", str(out)]) == 0
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "Total Tests" in html
    assert "test_01_pass[chromium]" in html
    assert "test_02_fail[chromium]" in html
    assert "test_03_skip[chromium]" in html
    assert "Skipped" in html
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    statuses = {row["test"]: row["status"] for row in report["results"]}
    assert statuses == {
        "test_01_pass[chromium]": "passed",
        "test_02_fail[chromium]": "failed",
        "test_03_skip[chromium]": "skipped",
    }


def test_ci_run_package_routes_through_pipeline_run_service_and_records_run(tmp_path: Path) -> None:
    """The CI run seam writes a run row, a JUnit and the product reports."""
    workspace_root = tmp_path / "ws-root"
    package = workspace_root / "ai-test-workspace" / "runs" / "run-ci" / "package"
    package.mkdir(parents=True)
    (package / "test_fixture.py").write_text("def test_01_ok():\n    assert True\n", encoding="utf-8")
    (package / "packages.json").write_text("{}", encoding="utf-8")
    result_dir = workspace_root / "ai-test-workspace" / "results"
    result_dir.mkdir(parents=True)

    env = {
        **__import__("os").environ,
        "TANCAT_STORAGE_ROOT": str(workspace_root),
        "TANCAT_WORKSPACE": "ai-test-workspace",
        "AITEST_STORAGE_ROOT": str(workspace_root),
        "AITEST_ENFORCE_FREE_TIER": "0",
        "TANCAT_LICENCE_FILE": str(tmp_path / "no-licence.json"),
    }
    completed = subprocess.run(
        [
            sys.executable,
            str(ROOT / "action" / "run_package.py"),
            "--tests",
            str(package),
            "--result-dir",
            str(result_dir),
            "--workspace-root",
            str(workspace_root),
            "--workspace",
            "ai-test-workspace",
            "--junit",
            str(result_dir / "junit.xml"),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert (result_dir / "junit.xml").is_file()

    import sqlite3

    db = workspace_root / "ai-test-workspace" / "evidence" / "run_results.sqlite"
    assert db.is_file(), f"CI run wrote no run_results.sqlite at {db}"
    conn = sqlite3.connect(db)
    try:
        row = conn.execute("SELECT total, passed, failed, skipped FROM runs").fetchone()
    finally:
        conn.close()
    assert row == (1, 1, 0, 0), row


def test_the_ci_parity_docs_name_the_deliberate_differences() -> None:
    text = (ROOT / "docs" / "parity.md").read_text(encoding="utf-8")
    assert "CI surface - facts and deliberate differences" in text
    assert "PipelineRunService" in text
    assert "never auto-fixes" in text
    assert "No Jira format" in text
