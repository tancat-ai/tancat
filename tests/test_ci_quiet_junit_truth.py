"""j-0572: quiet pytest args must not make CI results/junit.xml say 0 tests.

The CI action's default ``pytest-args`` is ``-q --tb=short``. Quiet output has no
per-test PASSED/FAILED lines, so the console parser returns no per-test results;
PipelineRunService must read pytest's own JUnit XML instead, and the product
JUnit writer must never replace a real pytest JUnit with an empty one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from unittest.mock import patch

import pytest

from src.package_report import write_package_junit
from src.pipeline_run_service import PipelineRunService
from src.pytest_output_parser import RunResult, parse_pytest_junit_xml, parse_pytest_output

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_free_tier_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests exercise the run service, not the licence meter."""
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "0")


QUIET_OUTPUT = """
============================= test session starts ==============================
platform linux -- Python 3.14.7, pytest-9.2.0, pluggy-1.6.0
rootdir: /github/workspace
collected 8 items

ai-test-workspace/runs/r1/package/test_flow.py . [ 12%]
.s.s...                                                                  [100%]

-- generated xml file: /github/workspace/ai-test-workspace/results/junit.xml ---
============================== 6 passed, 2 skipped in 50.40s ===============================
"""

QUIET_JUNIT_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
  <testsuite name="pytest" errors="0" failures="0" skipped="2" tests="8" time="50.400">
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_01_home[chromium]" time="3.40" />
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_02_menu[chromium]" time="4.61" />
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_03_skip_one[chromium]" time="0.01">
      <skipped type="pytest.skip" message="check not run: no page was recorded">check not run: no page was recorded</skipped>
    </testcase>
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_04_order[chromium]" time="6.33" />
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_05_cart[chromium]" time="3.16" />
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_06_checkout[chromium]" time="7.82" />
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_07_skip_two[chromium]" time="0.01">
      <skipped type="pytest.skip" message="second skip reason">second skip reason</skipped>
    </testcase>
    <testcase classname="ai-test-workspace.runs.r1.package.test_flow" name="test_08_confirm[chromium]" time="9.71" />
  </testsuite>
</testsuites>
"""

REAL_JUNIT_XML = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="2" failures="0" errors="0" skipped="0" time="1.0">
    <testcase classname="pkg.test_a" name="test_one[chromium]" time="0.5" />
    <testcase classname="pkg.test_b" name="test_two[chromium]" time="0.5" />
  </testsuite>
</testsuites>
"""


def test_quiet_python_output_alone_has_no_per_test_results() -> None:
    """Pins the bug: quiet progress dots give summary counts but zero results."""
    parsed = parse_pytest_output(QUIET_OUTPUT)
    assert parsed.results == []
    assert (parsed.total, parsed.passed, parsed.skipped) == (8, 6, 2)


def test_parse_pytest_junit_xml_reads_all_8_quiet_outcomes(tmp_path: Path) -> None:
    path = tmp_path / "junit.xml"
    path.write_text(QUIET_JUNIT_XML, encoding="utf-8")
    parsed = parse_pytest_junit_xml(path)
    assert parsed is not None
    assert (parsed.total, parsed.passed, parsed.failed, parsed.skipped) == (8, 6, 0, 2)
    assert parsed.duration == 50.4
    assert len(parsed.results) == 8
    assert parsed.results[0].name == "test_01_home"
    assert parsed.results[0].file_path == "ai-test-workspace/runs/r1/package/test_flow.py"
    skipped = [result for result in parsed.results if result.status == "skipped"]
    assert len(skipped) == 2
    assert skipped[0].error_message == "check not run: no page was recorded"


def test_parse_pytest_junit_xml_missing_or_bad_returns_none(tmp_path: Path) -> None:
    assert parse_pytest_junit_xml(tmp_path / "missing.xml") is None
    bad = tmp_path / "bad.xml"
    bad.write_text("<not xml", encoding="utf-8")
    assert parse_pytest_junit_xml(bad) is None


def test_run_saved_test_with_quiet_args_reads_junit_and_writes_truthful_junit(tmp_path: Path) -> None:
    package = tmp_path / "runs" / "r1" / "package"
    package.mkdir(parents=True)
    (package.parent / "run.json").write_text(json.dumps({"run_id": "r1", "kind": "generate"}), encoding="utf-8")
    test_file = package / "test_flow.py"
    test_file.write_text("def test_01_home():\n    assert True\n", encoding="utf-8")
    junit = tmp_path / "results" / "junit.xml"

    def fake_run(command: list[str], **kwargs: Any) -> CompletedProcess[str]:
        assert "-q" in command
        junit.parent.mkdir(parents=True, exist_ok=True)
        junit.write_text(QUIET_JUNIT_XML, encoding="utf-8")
        return CompletedProcess(args=command, returncode=0, stdout=QUIET_OUTPUT, stderr="")

    with patch("src.pipeline_run_service.subprocess.run", side_effect=fake_run):
        execution = PipelineRunService().run_saved_test(
            str(test_file),
            junit_path=junit,
            extra_args=["-q", "--tb=short"],
            cwd=str(tmp_path),
            persist=False,
        )

    assert execution.return_code == 0
    assert (execution.run_result.total, execution.run_result.passed, execution.run_result.skipped) == (8, 6, 2)
    assert len(execution.run_result.results) == 8
    assert execution.run_result.raw_output == QUIET_OUTPUT.strip()

    # The product writer replaced the quiet run's JUnit with the full truthful 8.
    root = ET.parse(junit).getroot()
    suite = root.find("testsuite") if root.tag == "testsuites" else root
    assert suite is not None
    assert (suite.get("tests"), suite.get("skipped"), suite.get("failures")) == ("8", "2", "0")
    assert len(suite.findall("testcase")) == 8


def test_write_package_junit_does_not_overwrite_real_junit_with_empty_result(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    result_dir = tmp_path / "results"
    result_dir.mkdir()
    target = result_dir / "junit.xml"
    target.write_text(REAL_JUNIT_XML, encoding="utf-8")
    written = write_package_junit(package, RunResult(), extra_path=target)
    assert written == []
    assert target.read_text(encoding="utf-8") == REAL_JUNIT_XML


def test_action_run_package_with_default_quiet_args_keeps_junit_and_report_truthful(tmp_path: Path) -> None:
    workspace_root = tmp_path / "ws-root"
    package = workspace_root / "ai-test-workspace" / "runs" / "run-quiet" / "package"
    package.mkdir(parents=True)
    (package.parent / "run.json").write_text(json.dumps({"run_id": "run-quiet", "kind": "run"}), encoding="utf-8")
    (package / "test_fixture.py").write_text("def test_01_ok():\n    assert True\n", encoding="utf-8")
    result_dir = workspace_root / "ai-test-workspace" / "results"
    result_dir.mkdir(parents=True)
    env = {
        **os.environ,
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
            "--pytest-args",
            "-q --tb=short",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    root = ET.parse(result_dir / "junit.xml").getroot()
    suite = root.find("testsuite") if root.tag == "testsuites" else root
    assert suite is not None
    assert suite.get("tests") == "1", ET.tostring(root, encoding="unicode")

    report = subprocess.run(
        [
            sys.executable,
            str(ROOT / "action" / "report.py"),
            "--mode",
            "run-existing",
            "--junit",
            str(result_dir / "junit.xml"),
            "--package",
            str(package),
            "--workspace",
            "ai-test-workspace",
            "--output",
            str(result_dir),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert report.returncode == 0, report.stdout + report.stderr
    payload = json.loads((result_dir / "report.json").read_text(encoding="utf-8"))
    assert payload["mode"] == "run-existing"
    assert payload["tests"]["total"] == 1
    assert payload["tests"]["passed"] == 1
