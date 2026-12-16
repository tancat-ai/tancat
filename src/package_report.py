"""Refresh a package's report and manifest after a run (j-0439, d-0303, d-0304).

A generated package used to keep its generation-time report for ever: a run of 3 failed / 9
skipped still showed ``12 Total Tests / 0 Passed / 0 Failed / 12 Unknown`` with every row
``Duration 0.00s`` and ``covered``, and its manifest still said ``run_results_count 0`` and
``last_run_at ""``. A bare ``pytest`` wrote no report and never touched the manifest.

:func:`refresh_package_after_run` is called from the generated conftest's
``pytest_sessionfinish``, so it runs for every package run wherever it starts. It takes the
run's own per-test results, rebuilds the report rows from them (the same builder the generation
report uses, so the formats cannot drift), writes ``report.html``, ``report_local.md`` and
``report_local.json`` beside the package, and updates ``package_manifest.json``:
``evidence_paths``, ``run_results_count``, ``last_run_at`` and ``reports``.

Honesty rules (d-0304):

- any step recorded as failed makes the test ``failed`` in the report, even when pytest said
  ``skipped`` (or the skip came after the failed step) - the row carries a note saying so;
- a row whose evidence says the check was ``unverified`` still prints the verification line the
  generation report gave it; the run's pass does not launder the badge.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.evidence_loader import load_evidence_from_dir, match_evidence_to_test
from src.pipeline_artifact_manager import (
    PackageManifest,
    add_report_to_manifest,
    load_package_manifest,
    save_package_manifest,
    update_last_run_at,
)
from src.pytest_output_parser import RunResult, TestResult
from src.report_builder import build_report_dicts
from src.report_formatters import generate_html_report, generate_local_report

_TEST_DEF_RE = re.compile(r"^def\s+(test_[A-Za-z0-9_]+)\s*\(", re.MULTILINE)
_EVIDENCE_MARKER_RE = re.compile(
    r"@pytest\.mark\.evidence\((?P<args>[^)]*)\)\s*\n\s*def\s+(?P<name>test_[A-Za-z0-9_]+)",
    re.MULTILINE,
)


def _evidence_dir_for(package_dir: Path) -> Path:
    """Where this package's evidence lives, through the one run-path resolver."""
    from src.paths import evidence_dir_for_package

    return evidence_dir_for_package(package_dir)


def _test_functions(package_dir: Path) -> list[tuple[str, str, str]]:
    """(test name, condition_ref, story_ref) for every test function in the package."""
    found: list[tuple[str, str, str]] = []
    for path in sorted(package_dir.glob("test_*.py")):
        code = path.read_text(encoding="utf-8")
        refs: dict[str, tuple[str, str]] = {}
        for match in _EVIDENCE_MARKER_RE.finditer(code):
            args = match.group("args")
            cond_match = re.search(r'condition_ref\s*=\s*["\']([^"\']+)["\']', args)
            story_match = re.search(r'story_ref\s*=\s*["\']([^"\']+)["\']', args)
            cond_ref = cond_match.group(1) if cond_match else ""
            story_ref = story_match.group(1) if story_match else ""
            refs[match.group("name")] = (cond_ref, story_ref)
        for name in _TEST_DEF_RE.findall(code):
            cond_ref, story_ref = refs.get(name, ("", ""))
            found.append((name, cond_ref, story_ref))
    return found


def _failed_step_evidence(evidence: dict[str, Any] | None) -> bool:
    """True when the sidecar records any step whose result is failed."""
    if not evidence:
        return False
    for step in evidence.get("steps", []) or []:
        result = step.get("result") if isinstance(step, dict) else None
        if isinstance(result, dict) and result.get("status") == "failed":
            return True
    return False


def refresh_package_after_run(
    package_dir: str | Path,
    results: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Rewrite report.html / report_local.* and update package_manifest.json from a run.

    *results* is one record per test: ``{"name", "status", "duration", "error_message",
    "file_path"}`` (status from pytest: passed / failed / skipped / error). Returns what it
    wrote. Raises nothing for a directory without a package manifest - it simply returns
    ``{"written": False, ...}`` so a plain test folder is left alone.
    """
    package = Path(package_dir).resolve()
    manifest_path = package / "package_manifest.json"
    if not manifest_path.is_file():
        return {"written": False, "reason": "no package_manifest.json in the directory"}

    test_results: list[TestResult] = []
    skip_reasons: dict[str, str] = {}
    for record in results:
        name = str(record.get("name", ""))
        skip_reason = str(record.get("skip_reason") or "").strip()
        if skip_reason:
            skip_reasons[name.split("[", 1)[0]] = skip_reason
        test_results.append(
            TestResult(
                name=name,
                status=str(record.get("status", "unknown")),
                duration=float(record.get("duration") or 0.0),
                error_message=str(record.get("error_message") or ""),
                file_path=str(record.get("file_path") or ""),
            )
        )
    run_result = RunResult(
        results=test_results,
        total=len(test_results),
        passed=sum(1 for r in test_results if r.status == "passed"),
        failed=sum(1 for r in test_results if r.status == "failed"),
        skipped=sum(1 for r in test_results if r.status == "skipped"),
        errors=sum(1 for r in test_results if r.status == "error"),
        duration=sum(r.duration for r in test_results),
    )

    evidence_dir = _evidence_dir_for(package)
    evidence_map = load_evidence_from_dir(evidence_dir)

    # One requirement row per test function: the criterion reference from the evidence marker
    # when there is one, the test function's own words otherwise.
    requirements: list[dict[str, Any]] = []
    functions = _test_functions(package)
    if not functions:
        functions = [(r.name, "", "") for r in test_results]
    for name, cond, story in functions:
        description = cond or name.replace("_", " ")
        requirements.append(
            {
                "id": cond or name,
                "description": description,
                "status": "covered",
                "linked_tests": [name],
                "story_ref": story,
            }
        )

    rows = build_report_dicts(
        {"requirements": requirements},
        run_result,
        package_dir=str(package),
        evidence_dir=str(evidence_dir),
    )

    # d-0304: a failed step inside a skipped (or passing) test must not read as a clean row.
    for row in rows:
        evidence = None
        test_id = str(row.get("test_id") or "")
        if evidence_map and test_id:
            evidence = match_evidence_to_test(evidence_map, test_id)
        if _failed_step_evidence(evidence) and row.get("run_status") != "failed":
            was = row.get("run_status")
            row["run_status"] = "failed"
            row["status"] = "failed"
            note = "a step failed inside this test"
            if was == "skipped":
                note = "skipped by the test, but a step had failed before the skip"
            row["failure_note"] = note if not row.get("failure_note") else f"{note}: {row['failure_note']}"

    # The run's own skip reason travels with the row (a skipped row shows why).
    for row in rows:
        if row.get("run_status") == "skipped" or row.get("status") == "skipped":
            base_name = str(row.get("test_id") or "").split("[", 1)[0]
            reason = skip_reasons.get(base_name, "")
            if not reason:
                verification = row.get("verification") or {}
                reason = str(verification.get("reason") or "") if isinstance(verification, dict) else ""
            row["skip_reason"] = reason

    # Write the report files beside the package (same names the generation report uses).
    html = generate_html_report(
        rows,
        screenshots_dir=package,
        evidence_dir=evidence_dir,
        title=package.name,
    )
    markdown = generate_local_report(rows, package_dir=package, evidence_dir=evidence_dir)
    payload = {"generated_at": datetime.now(UTC).isoformat(), "coverage": rows}
    (package / "report.html").write_text(html, encoding="utf-8")
    (package / "report_local.md").write_text(markdown, encoding="utf-8")
    (package / "report_local.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    # Manifest: the run's evidence, count, time, reports.
    manifest: PackageManifest = load_package_manifest(package) or PackageManifest(package_name=package.name)
    sidecars = sorted(str(p) for p in evidence_dir.glob("*.evidence.json")) if evidence_dir.is_dir() else []
    manifest.evidence_paths = sidecars
    update_last_run_at(manifest)
    written_reports = [("html", "report.html"), ("local", "report_local.md"), ("json", "report_local.json")]
    keep = [r for r in manifest.reports if r.get("format") not in {"html", "local", "json"}]
    manifest.reports = keep
    for fmt, name in written_reports:
        add_report_to_manifest(manifest, fmt, str((package / name).absolute()))
    save_package_manifest(package_root=package, manifest=manifest)

    return {
        "written": True,
        "package": str(package),
        "report_html": str(package / "report.html"),
        "passed": run_result.passed,
        "failed": run_result.failed,
        "skipped": run_result.skipped,
        "evidence_paths": len(sidecars),
        "run_results_count": manifest.run_results_count,
    }
