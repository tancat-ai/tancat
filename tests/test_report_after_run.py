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
    rows = payload["coverage"]
    by_name = {row["test_id"].split("[")[0]: row for row in rows}
    assert by_name["test_tc01_01_passes"]["run_status"] == "passed"
    assert by_name["test_tc01_02_fails"]["run_status"] == "failed"
    # d-0304: a skipped test with a failed step inside must not read as a clean skip.
    skipped_row = by_name["test_tc01_03_skipped"]
    assert skipped_row["run_status"] == "failed", skipped_row
    assert "skipped by the test" in (skipped_row.get("failure_note") or "").lower()
    assert float(by_name["test_tc01_01_passes"]["duration"]) >= 0.02, "the run's duration is not recorded"
    markdown = (package / "report_local.md").read_text(encoding="utf-8")
    # the passing test slept 30 ms: its row prints a real duration, not the old 0.00s
    assert re.search(r"- \*\*Duration:\*\* 0\.0[1-9]", markdown), markdown

    # --- the manifest now records the run ---
    manifest = json.loads((package / "package_manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_results_count"] == 1
    assert manifest["last_run_at"], "last_run_at is still empty after a run"
    assert manifest["evidence_paths"], "evidence_paths is still empty after a run"
    assert any(p.endswith(".evidence.json") for p in manifest["evidence_paths"])
    formats = {r["format"] for r in manifest["reports"]}
    assert {"html", "local", "json"} <= formats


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
