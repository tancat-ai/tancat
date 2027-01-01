"""j-0439 (d-0303, d-0304): after a run, the report and the manifest tell the truth.

A generated package used to keep its generation-time report for ever: a run of 3 failed / 9
skipped still showed ``12 Total Tests / 0 Passed / 0 Failed / 12 Unknown`` with every row
``COVERED`` and ``Duration 0.00s``, and its manifest still said ``run_results_count 0`` and
``last_run_at ""``. A bare pytest run wrote no report and never touched the manifest.

What is held here:

* running a fixture package (1 pass, 1 fail, 1 skip) rewrites report.html / report_local.* and
  package_manifest.json with that run's numbers - not the generation-time ones;
* durations and last_run_at are filled, evidence_paths and reports are recorded;
* a skipped test whose evidence records a failed step does not read as a clean skip (d-0304);
* the status helper says failed whenever any step failed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from src.generated_conftest import _test_status, install_into

REPO_ROOT = Path(__file__).resolve().parents[1]

TEST_FILE = '''"""Fixture package: one pass, one fail, one skip."""
import time

import pytest


@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")
def test_tc01_01_passes():
    time.sleep(0.03)  # a duration a reader can see in the report (0.03s, not 0.00s)
    assert 1 + 1 == 2


@pytest.mark.evidence(condition_ref="TC01.02", story_ref="S02")
def test_tc01_02_fails():
    assert "expected" == "actual"


@pytest.mark.evidence(condition_ref="TC01.03", story_ref="S03")
def test_tc01_03_skipped():
    pytest.skip("check not run: nothing recorded a page")
'''

STALE_REPORT = """<html><body>
<h1>Test Coverage Report</h1>
<p>12 Total Tests / 0 Passed / 0 Failed / 12 Unknown</p>
<p>COVERED</p>
<p>Duration 0.00s</p>
</body></html>
"""


def _make_package(tmp_path: Path) -> Path:
    package = tmp_path / "package"
    membership = package / "evidence"
    membership.mkdir(parents=True)
    (package / "test_tc01.py").write_text(TEST_FILE, encoding="utf-8")
    (package / "report.html").write_text(STALE_REPORT, encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "created_at": "2026-12-15T10:00:00",
                "source_story": "a story",
                "starting_url": "https://example.test",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "m",
                "generated_test_files": ["test_tc01.py"],
                "page_object_files": [],
                "scrape_manifest_path": "scrape_manifest.json",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    # Day-one sidecars: the skipped test's own evidence records a failed step inside it (d-0304).
    (package / "evidence" / "test_tc01_03_skipped[chromium].evidence.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "test": {"name": "test_tc01_03_skipped[chromium]", "status": "skipped"},
                "condition_ref": "TC01.03",
                "steps": [
                    {"index": 1, "type": "navigate", "label": "home", "result": {"status": "passed"}},
                    {
                        "index": 2,
                        "type": "click",
                        "label": "Add to cart",
                        "result": {"status": "failed", "failure_note": "element not found"},
                    },
                ],
                "verification": {"status": "unverified", "reason": "1 of 4 placeholders unresolved"},
            }
        ),
        encoding="utf-8",
    )
    install_into(package)
    return package


def _run_package(tmp_path: Path, package: Path) -> subprocess.CompletedProcess[str]:
    ini = tmp_path / "pytest.ini"
    ini.write_text("[pytest]\n", encoding="utf-8")
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    env.setdefault("AI059_DISABLE_AUTO_LEARN", "1")
    env.setdefault("RAG_ENABLED", "0")
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(package), "-c", str(ini), "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_a_run_refreshes_the_report_and_the_manifest(tmp_path: Path) -> None:
    package = _make_package(tmp_path)

    result = _run_package(tmp_path, package)
    assert result.returncode == 1, result.stdout + result.stderr  # one test fails on purpose

    # --- the report now carries this run's numbers, not the generation-time ones ---
    html = (package / "report.html").read_text(encoding="utf-8")
    assert "12 Unknown" not in html, "the stale generation-time report is still standing"
    assert "0 Failed" not in html
    payload = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    assert payload["summary"]["failed"] == 2
    assert payload["summary"]["skipped"] == 0
    assert payload["failed"] == 2
    assert payload["skipped"] == 0
    rows = payload["coverage"]
    by_name = {row["test_id"].split("[")[0]: row for row in rows}
    assert by_name["test_tc01_01_passes"]["run_status"] == "passed"
    assert by_name["test_tc01_02_fails"]["run_status"] == "failed"
    # d-0304: a skipped test with a failed step inside must not read as a clean skip.
    skipped_row = by_name["test_tc01_03_skipped"]
    assert skipped_row["run_status"] == "failed", skipped_row
    assert "skipped by the test" in (skipped_row.get("failure_note") or "").lower()
    sidecar = json.loads(
        (package / "evidence" / "test_tc01_03_skipped[chromium].evidence.json").read_text(encoding="utf-8")
    )
    assert sidecar["test"]["status"] == "failed"
    assert sidecar["test"]["outcome"] == "failed"
    assert sidecar["test"]["verdict"]["status"] == "failed"
    assert float(by_name["test_tc01_01_passes"]["duration"]) >= 0.02, "the run's duration is not recorded"
    markdown = (package / "report_local.md").read_text(encoding="utf-8")
    # the passing test slept 30 ms: its row prints a real duration, not the old 0.00s
    assert re.search(r"- \*\*Duration:\*\* 0\.0[1-9]", markdown), markdown

    # --- the manifest now records the run ---
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_results_count"] == 1
    assert (manifest["total"], manifest["passed"], manifest["failed"], manifest["skipped"]) == (3, 1, 2, 0)
    assert manifest["last_run_at"], "last_run_at is still empty after a run"
    assert manifest["evidence_paths"], "evidence_paths is still empty after a run"
    assert any(p.endswith(".evidence.json") for p in manifest["evidence_paths"])
    formats = {r["format"] for r in manifest["reports"]}
    assert {"html", "markdown", "json"} <= formats


def test_the_status_helper_says_failed_whenever_a_step_failed() -> None:
    class _Tracker:
        def __init__(self, failures: list[Any]) -> None:
            self._failures = failures

        def journey_failures(self) -> list[Any]:
            return self._failures

    class _Rep:
        def __init__(self, *, skipped: bool = False, passed: bool = False) -> None:
            self.skipped = skipped
            self.passed = passed

    assert _test_status(_Tracker([{1: "x"}]), _Rep(skipped=True)) == "failed"
    assert _test_status(_Tracker([{1: "x"}]), _Rep(passed=True)) == "failed"
    assert _test_status(_Tracker([]), _Rep(skipped=True)) == "skipped"
    assert _test_status(_Tracker([]), _Rep(passed=True)) == "passed"


# ---------------------------------------------------------------------------
# j-0445: a run package keeps evidence in <run>/evidence (sibling of package/),
# so the refreshed report must find it through the run-path resolver.
# ---------------------------------------------------------------------------

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x1dIEND\xaeB`\x82"
)


def _run_layout_package(tmp_path: Path) -> tuple[Path, Path]:
    """A generated package under <root>/ws/runs/run-001/package with a sibling evidence dir."""
    workspace = tmp_path / "storage" / "ws"
    run_dir = workspace / "runs" / "run-001"
    package = run_dir / "package"
    package = run_dir / "package"
    evidence = run_dir / "evidence"
    package.mkdir(parents=True)
    evidence.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"run_id": "run-001", "kind": "generate"}), encoding="utf-8")
    (package / "test_tc01.py").write_text(TEST_FILE, encoding="utf-8")
    (package / "report.html").write_text(STALE_REPORT, encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "run_id": "run-001",
                "created_at": "2026-12-16T10:00:00",
                "source_story": "a story",
                "starting_url": "https://example.test",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "m",
                "generated_test_files": ["test_tc01.py"],
                "page_object_files": [],
                "scrape_manifest_path": "scrape_manifest.json",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    for filename, data in (
        ("test_tc01_01_passes.evidence.json", _sidecar_for("test_tc01_01_passes", "passed", verified=True)),
        (
            "test_tc01_02_fails.evidence.json",
            _sidecar_for("test_tc01_02_fails", "failed", verified=True, fail_step=True),
        ),
        ("test_tc01_03_skipped.evidence.json", _sidecar_for("test_tc01_03_skipped", "skipped", verified=False)),
    ):
        (evidence / filename).write_text(json.dumps(data), encoding="utf-8")
    (evidence / "pass.png").write_bytes(_PNG)
    (evidence / "fail.png").write_bytes(_PNG)
    install_into(package)
    return package, evidence


def _sidecar_for(name: str, status: str, *, verified: bool, fail_step: bool = False) -> dict[str, Any]:
    step_type = "assertion" if fail_step else "click"
    screenshot = "evidence/fail.png" if fail_step else "evidence/pass.png"
    result = {"status": "failed" if fail_step else "passed", "run_count": 1}
    if fail_step:
        result["error"] = 'expected "actual" == "expected"'
        result["failure_note"] = "the check failed in the browser"
    verification = (
        {
            "test_name": name,
            "status": "verified_by_element",
            "label": "verified by element",
            "checked": "'#buy'",
            "page_url": "https://example.test/",
            "reason": "",
        }
        if verified
        else {
            "test_name": name,
            "status": "unverified",
            "label": "unverified",
            "checked": "",
            "page_url": "",
            "reason": "1 of 4 placeholders unresolved: 'cart badge'",
        }
    )
    return {
        "schema_version": "1.0",
        "test": {
            "name": name,
            "condition_ref": "TC01.01",
            "story_ref": "S01",
            "status": status,
            "duration_s": 1.0,
            "verification": verification,
        },
        "page": {"url": "https://example.test/", "title": "Example"},
        "run_history": {"total_runs": 1, "passed_runs": 1 if status == "passed" else 0, "failed_runs": 0},
        "steps": [
            {
                "step": 1,
                "type": "navigate",
                "label": "Navigate to https://example.test/",
                "value": "https://example.test/",
                "screenshot": screenshot,
                "element": {},
                "url": "https://example.test/",
                "frame_url": "https://example.test/",
                "frame_doc_width": 1280,
                "frame_doc_height": 900,
                "result": {"status": "passed", "run_count": 1},
            },
            {
                "step": 2,
                "type": step_type,
                "label": "Buy item",
                "locator": "#buy",
                "screenshot": screenshot,
                "element": {
                    "viewport_pct": {"x": 40.0, "y": 60.0},
                    "doc_width": 1280,
                    "doc_height": 900,
                },
                "url": "https://example.test/",
                "frame_url": "https://example.test/",
                "frame_doc_width": 1280,
                "frame_doc_height": 900,
                "result": result,
            },
        ],
    }


def _html_stat(html: str, label: str) -> int:
    marker = f"<div class='stat-label'>{label}</div>"
    head = html[: html.index(marker)]
    value = head[head.rindex("<div class='stat-value'>") + len("<div class='stat-value'>") :]
    return int(value.split("<", 1)[0])


def test_a_run_package_report_finds_sibling_evidence_overlays_heatmap_and_truthful_badges(tmp_path: Path) -> None:
    package, evidence = _run_layout_package(tmp_path)

    result = _run_package(tmp_path, package)
    assert result.returncode == 1, result.stdout + result.stderr  # one test fails on purpose

    html = (package / "report.html").read_text(encoding="utf-8")
    # Evidence found: screenshots embed, failure diagnostics do not say File not found.
    assert "File not found" not in html
    assert "Screenshot unavailable" not in html
    assert "data:image/webp;base64" in html
    assert "Failure Screenshots" in html
    # Overlays and the suite heatmap are back.
    assert "Annotated overlay" in html
    assert "const markers =" in html
    assert "Suite Heatmap" in html
    assert 'class="suite-heatmap"' in html
    # Skipped is its own card and carries the run's skip reason.
    assert _html_stat(html, "Total Tests") == 3
    assert _html_stat(html, "Passed") == 1
    assert _html_stat(html, "Failed") == 1
    assert _html_stat(html, "Skipped") == 1
    assert _html_stat(html, "Pending") == 0
    assert _html_stat(html, "Unknown") == 0
    assert "Skip reason:" in html
    assert "check not run: nothing recorded a page" in html
    # The failed row does not read "verified"; the passed row keeps its verdict.
    assert "id='test-2'" in html and "id='test-3'" in html
    failed_block = html.split("id='test-2'", 1)[1].split("id='test-3'", 1)[0]
    passed_block = html.split("id='test-1'", 1)[1].split("id='test-2'", 1)[0]
    assert "verified by element" not in failed_block
    assert "Intended check:" in failed_block
    assert "was not proven" in failed_block
    assert "verified by element" in passed_block
    assert "&#x27;#buy&#x27;" in passed_block
    # Local report has the same facts.
    markdown = (package / "report_local.md").read_text(encoding="utf-8")
    assert "**Skipped:** 1" in markdown
    assert "**Skip reason:** check not run: nothing recorded a page" in markdown
    assert "verified by element" not in markdown.split("### 2.", 1)[1].split("### 3.", 1)[0]
    assert "`../evidence/fail.png`" in markdown
    assert (package / "../evidence/fail.png").exists()
    # Manifest still records all three sidecars from the sibling evidence dir.
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["evidence_paths"]) == 3
    assert manifest["run_results_count"] == 1
    assert all((package / path).resolve().parent == evidence.resolve() for path in manifest["evidence_paths"])
    assert all(not Path(path).is_absolute() for path in manifest["evidence_paths"])
    assert all(not Path(r["path"]).is_absolute() for r in manifest["reports"])


def test_nested_workspace_refresh_writes_resolvable_manifest_evidence_paths(tmp_path: Path) -> None:
    """Nested action workspace: evidence_paths resolve from package to sibling evidence (j-0619)."""
    from src.generated_conftest import install_into
    from src.package_report import refresh_package_after_run
    from src.paths import run_paths

    workspace = ".ai-test-workspace/parity-gate-20270101T230242Z"
    paths = run_paths(
        run_id="20270101-230912-generate",
        kind="generate",
        root=tmp_path / "storage",
        workspace=workspace,
        create=True,
    )
    paths.record(kind="generate")
    package = paths.package_dir
    (package / "test_tc01.py").write_text(
        '@pytest.mark.evidence(condition_ref="TC-01", story_ref="S01")\ndef test_tc01_01_passes():\n    pass\n',
        encoding="utf-8",
    )
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "run_id": paths.run_id,
                "created_at": "2027-01-01T23:09:12",
                "source_story": "a story",
                "starting_url": "https://example.test",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "m",
                "generated_test_files": ["test_tc01.py"],
                "page_object_files": [],
                "scrape_manifest_path": "scrape_manifest.json",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    install_into(package)
    sidecar_path = paths.evidence_dir / "test_tc01_01_passes.evidence.json"
    sidecar_path.write_text(json.dumps(_sidecar_for("test_tc01_01_passes", "passed", verified=True)), encoding="utf-8")

    refresh_package_after_run(
        package,
        [
            {
                "name": "test_tc01_01_passes",
                "status": "passed",
                "duration": 1.0,
                "error_message": "",
                "file_path": "test_tc01.py",
            }
        ],
        wall_duration_s=1.0,
        count_run=False,
    )

    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert manifest["evidence_paths"], "no evidence_paths written"
    for rel in manifest["evidence_paths"]:
        resolved = (package / rel).resolve()
        assert resolved.parent == paths.evidence_dir.resolve(), (rel, resolved, paths.evidence_dir)
        assert resolved.is_file(), rel
    assert all(not Path(rel).is_absolute() for rel in manifest["evidence_paths"])


def _refresh_results() -> list[dict[str, Any]]:
    return [
        {
            "name": "test_tc01_01_passes",
            "status": "passed",
            "duration": 0.03,
            "error_message": "",
            "file_path": "test_tc01.py",
        },
        {
            "name": "test_tc01_02_fails",
            "status": "failed",
            "duration": 0.01,
            "error_message": "assert 'expected' == 'actual'",
            "file_path": "test_tc01.py",
        },
        {
            "name": "test_tc01_03_skipped",
            "status": "skipped",
            "duration": 0.0,
            "error_message": "check not run: nothing recorded a page",
            "file_path": "test_tc01.py",
            "skip_reason": "check not run: nothing recorded a page",
        },
    ]


def test_refresh_rewrites_an_existing_stale_jira_ready_markdown_report(tmp_path: Path) -> None:
    """A direct run-tests refresh must not leave report_jira.md on the old run."""
    from src.package_report import refresh_package_after_run

    package = _make_package(tmp_path)
    jira = package / "report_jira.md"
    jira.write_text(
        "# Test Coverage Report\n\nGenerated: 2020-01-01 00:00:00\n\nProject: PAY\n\nstale old report\n",
        encoding="utf-8",
    )

    written = refresh_package_after_run(package, _refresh_results(), wall_duration_s=2.0, count_run=False)

    assert written["written"] is True
    assert written["report_jira"] == str(jira)
    text = jira.read_text(encoding="utf-8")
    assert "2020-01-01" not in text and "stale old report" not in text
    assert "Jira-ready Markdown" in text
    assert "Project: PAY" in text
    assert "Total Tests: 3" in text
    assert "Passed: 1" in text and "Failed: 2" in text
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    jira_entries = [r for r in manifest["reports"] if r["format"] == "jira"]
    assert len(jira_entries) == 1
    assert jira_entries[0]["path"] == "report_jira.md"


def test_refresh_does_not_create_a_jira_report_when_none_exists(tmp_path: Path) -> None:
    """A package with no Jira-ready Markdown stays without one on a run refresh."""
    from src.package_report import refresh_package_after_run

    package = _make_package(tmp_path)
    assert not (package / "report_jira.md").exists()

    refresh_package_after_run(package, _refresh_results(), wall_duration_s=2.0, count_run=False)

    assert not (package / "report_jira.md").exists()
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert "jira" not in {r["format"] for r in manifest["reports"]}


def test_refresh_and_report_service_share_the_source_criterion_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both report paths resolve the same criterion when the sidecar criterion is empty (j-0617)."""
    from src.package_report import refresh_package_after_run
    from src.pipeline_report_service import PipelineReportService
    from src.pytest_output_parser import RunResult, TestResult

    monkeypatch.setenv("AITEST_JIRA_EXPORT", "0")
    package = tmp_path / "package"
    evidence = package / "evidence"
    evidence.mkdir(parents=True)
    criterion = "Open the Products page and verify the product list shows Blue Top."
    test_code = (
        "import pytest\n\n"
        f"EVIDENCE_CRITERIA = {{'TC-01': {{'criterion': {criterion!r}, "
        "'expected': 'Meets acceptance criteria.'}}\n\n"
        '@pytest.mark.evidence(condition_ref="TC-01", story_ref="S01")\n'
        "def test_01_products(page):\n"
        "    pass\n"
    )
    (package / "test_01_products.py").write_text(test_code, encoding="utf-8")
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "created_at": "2027-01-01T10:00:00",
                "source_story": "a story",
                "starting_url": "https://example.test",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "m",
                "generated_test_files": ["test_01_products.py"],
                "page_object_files": [],
                "scrape_manifest_path": "scrape_manifest.json",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            }
        ),
        encoding="utf-8",
    )
    (evidence / "test_01_products.evidence.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "test": {
                    "name": "test_01_products[chromium]",
                    "condition_ref": "TC-01",
                    "story_ref": "S01",
                    "status": "passed",
                    "duration_s": 0.1,
                    "criterion": "",
                    "verification": {"status": "verified_by_element", "label": "verified by element"},
                },
                "steps": [],
            }
        ),
        encoding="utf-8",
    )
    results = [{"name": "test_01_products", "status": "passed", "duration": 0.1, "file_path": "test_01_products.py"}]
    refresh_package_after_run(package, results, wall_duration_s=2.0, count_run=False)
    refreshed = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    assert refreshed["coverage"][0]["criterion"] == criterion

    run_result = RunResult(
        results=[
            TestResult(
                name="test_01_products",
                status="passed",
                duration=0.1,
                error_message="",
                file_path="test_01_products.py",
            )
        ],
        total=1,
        passed=1,
        failed=0,
        duration=2.0,
    )
    PipelineReportService().build_reports(
        criteria_text=f"1. {criterion}",
        generated_code=test_code,
        run_result=run_result,
        package_dir=str(package),
    )
    rebuilt = json.loads((package / "report_local.json").read_text(encoding="utf-8"))
    assert rebuilt["coverage"][0]["criterion"] == criterion
