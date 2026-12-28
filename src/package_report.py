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
import socket
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.evidence_loader import effective_test_status, is_failed_step, load_evidence_from_dir, match_evidence_to_test
from src.pipeline_artifact_manager import (
    PackageManifest,
    add_report_to_manifest,
    load_package_manifest,
    save_package_manifest,
    update_last_run_at,
)
from src.pytest_output_parser import RunResult, TestResult
from src.report_builder import build_report_dicts, status_counts
from src.report_formatters import generate_html_report, generate_jira_report, generate_local_report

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
    return any(is_failed_step(step) for step in evidence.get("steps", []) or [])


def _resolve_screenshot_label(raw: str, package: Path, evidence_dir: Path) -> str:
    """Screenshot path relative to package/ that actually resolves."""
    if not raw:
        return raw
    candidate_path = Path(raw)
    if candidate_path.is_absolute():
        candidate = candidate_path
    else:
        posix = str(raw).replace("\\", "/")
        if posix.startswith("evidence/"):
            candidate = (evidence_dir.parent / candidate_path).resolve()
        elif posix.startswith("../evidence/") or posix.startswith("./evidence/"):
            candidate = (package / candidate_path).resolve()
        else:
            candidate = (evidence_dir / candidate_path).resolve()
        if not candidate.exists():
            fallback = (package / candidate_path).resolve()
            if fallback.exists():
                candidate = fallback
    if not candidate.exists():
        return raw
    return _relative_posix(candidate, package)


def _finalize_run_json(run_paths: Any, run_result: RunResult, manifest: PackageManifest) -> None:
    path = run_paths.run_json
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except OSError, ValueError:
        data = {}
    data.update(
        {
            "finished_at": datetime.now(UTC).isoformat(),
            "outcome": {
                "total": run_result.total,
                "passed": run_result.passed,
                "failed": run_result.failed,
                "skipped": run_result.skipped,
                "errors": run_result.errors,
                "duration_s": round(run_result.duration, 3),
            },
        }
    )
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _base_name(name: str) -> str:
    return str(name or "").split("[", 1)[0]


def _relative_posix(path: Path, base: Path) -> str:
    import os

    return Path(os.path.relpath(path.resolve(), base.resolve())).as_posix()


def _reason_from_record_record(record: dict[str, Any]) -> str:
    return str(record.get("skip_reason") or record.get("error_message") or "").strip()


def _finalize_sidecars(
    evidence_dir: Path,
    results: Sequence[dict[str, Any]],
    run_id: str,
    run_result: RunResult,
) -> None:
    """Stamp each sidecar with run id/timestamps/outcome and the run-level verdict."""
    if not evidence_dir.is_dir():
        return
    by_base = {_base_name(str(r.get("name", ""))): r for r in results}
    now = datetime.now(UTC).isoformat()
    for path in sorted(evidence_dir.glob("*.evidence.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        test = data.setdefault("test", {})
        record = by_base.get(_base_name(str(test.get("name", ""))))
        if record is None:
            continue
        status = str(record.get("status", test.get("status", "unknown")))
        skip_reason = str(record.get("skip_reason") or "").strip()
        error = str(record.get("error_message") or "").strip()
        if run_id and not data.get("run_id"):
            data["run_id"] = run_id
        data.setdefault("started_at", now)
        data.setdefault("finished_at", now)
        data["run_duration_s"] = round(run_result.duration, 3)
        for step in data.get("steps", []) or []:
            if isinstance(step, dict) and isinstance(step.get("screenshot"), str):
                shot = step["screenshot"].replace("\\", "/")
                if shot.startswith("evidence/"):
                    step["screenshot"] = shot.split("/", 1)[1]
        test["status"] = status
        test["outcome"] = status
        test.setdefault("verification_scope", "generation-time")
        if skip_reason:
            test["skip_reason"] = skip_reason
        verdict = test.get("verdict") if isinstance(test.get("verdict"), dict) else {}
        if status == "passed":
            checked = str((test.get("verification") or {}).get("checked") or "")
            test["verdict"] = {"status": "passed", "label": "passed", "checked": checked, "reason": ""}
        elif status == "skipped":
            reason = skip_reason or str((test.get("verification") or {}).get("reason") or "")
            test["skip_reason"] = reason
            test["verdict"] = {"status": "skipped", "label": "skipped", "checked": "", "reason": reason}
        else:
            reason = (
                error or str(verdict.get("reason") or "") or str((test.get("verification") or {}).get("reason") or "")
            )
            test["verdict"] = {
                "status": status,
                "label": "failed - not verified" if status == "failed" else status,
                "checked": "",
                "reason": reason,
            }
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _finalize_verification_strength(package: Path, results: Sequence[dict[str, Any]], run_result: RunResult) -> None:
    """A failed test must never still read verified_by_element in this file."""
    path = package / "verification_strength.json"
    if not path.is_file():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return
    by_base = {_base_name(str(r.get("name", ""))): r for r in results}
    for verdict in payload.get("verdicts", []) or []:
        if not isinstance(verdict, dict):
            continue
        record = by_base.get(_base_name(str(verdict.get("test_name", ""))))
        if record is None:
            continue
        status = str(record.get("status", ""))
        verdict["run_outcome"] = status
        verdict["scope"] = "generation-time"
        if status in ("failed", "error"):
            verdict["status"] = "failed"
            verdict["label"] = "failed - not verified"
            verdict["checked"] = ""
            verdict["reason"] = str(
                record.get("error_message") or verdict.get("reason") or "the test failed at run time"
            )[:2000]
        elif status == "skipped":
            verdict["status"] = "skipped"
            verdict["label"] = "skipped"
            verdict["reason"] = str(record.get("skip_reason") or verdict.get("reason") or "")
    payload["run_id"] = payload.get("run_id") or ""
    payload["run_duration_s"] = round(run_result.duration, 3)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _finalize_coverage_summary(package: Path, run_result: RunResult) -> None:
    """Name unresolved placeholders, not the raw pytest.skip code line."""
    path = package / "coverage_summary.json"
    if not path.is_file():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return
    placeholders: list[str] = []
    for raw in payload.get("unresolved_placeholders", []) or []:
        text = str(raw)
        match = re.search(r"unresolved[^:]*:\s*'([^']+)'", text)
        if not match:
            match = re.search(r"for:\s*'([^']+)'", text)
        placeholder = match.group(1) if match else re.sub(r"^pytest\.skip\(['\"]?|['\"]?\)$", "", text)
        if placeholder:
            placeholders.append(placeholder)
    if "unresolved_placeholders" in payload:
        payload["unresolved_placeholders"] = placeholders
    payload["run_outcome"] = {
        "total": run_result.total,
        "passed": run_result.passed,
        "failed": run_result.failed,
        "skipped": run_result.skipped,
        "errors": run_result.errors,
        "duration_s": round(run_result.duration, 3),
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _existing_jira_project_key(report_path: Path) -> str:
    """Preserve the Project header of an existing Jira-ready Markdown report."""
    try:
        for line in report_path.read_text(encoding="utf-8").splitlines()[:12]:
            if line.strip().lower().startswith("project:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        return ""
    return ""


def _junit_xml_safe(value: object) -> str:
    text = "" if value is None else str(value)
    return "".join(
        ch
        if ch in "\t\n\r" or 0x20 <= ord(ch) <= 0xD7FF or 0xE000 <= ord(ch) <= 0xFFFD or 0x10000 <= ord(ch) <= 0x10FFFF
        else " "
        for ch in text
    )


def _junit_classname(file_path: str) -> str:
    name = Path(str(file_path or "").replace("\\", "/")).stem
    return _junit_xml_safe(name) or "pytest"


def build_run_junit_xml(run_result: RunResult) -> str:
    """Render a pytest-shaped JUnit XML document from one RunResult."""
    results = list(run_result.results)
    errors = sum(1 for result in results if result.status == "error")
    failures = sum(1 for result in results if result.status in ("failed", "partial_pass"))
    skipped = sum(1 for result in results if result.status == "skipped")
    testsuites = ET.Element("testsuites", {"name": "pytest tests"})
    suite = ET.SubElement(
        testsuites,
        "testsuite",
        {
            "name": "pytest",
            "errors": str(errors),
            "failures": str(failures),
            "skipped": str(skipped),
            "tests": str(len(results)),
            "time": f"{float(run_result.duration or 0.0):.3f}",
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S"),
            "hostname": _junit_xml_safe(socket.gethostname().strip() or "localhost"),
        },
    )
    for result in results:
        testcase = ET.SubElement(
            suite,
            "testcase",
            {
                "classname": _junit_classname(result.file_path),
                "name": _junit_xml_safe(result.name),
                "time": f"{float(result.duration or 0.0):.3f}",
            },
        )
        message = _junit_xml_safe(result.error_message or "")
        if result.status in ("failed", "partial_pass"):
            failure = ET.SubElement(
                testcase,
                "failure",
                {
                    "message": message[:2000] or ("partial pass" if result.status == "partial_pass" else "test failed"),
                    "type": "partial_pass" if result.status == "partial_pass" else "AssertionError",
                },
            )
            failure.text = message
        elif result.status == "error":
            error = ET.SubElement(
                testcase,
                "error",
                {"message": message[:2000] or "error", "type": "error"},
            )
            error.text = message
        elif result.status == "skipped":
            ET.SubElement(testcase, "skipped", {"message": message[:2000]})
    ET.indent(testsuites, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(testsuites, encoding="unicode") + "\n"


def write_package_junit(
    package_dir: str | Path,
    run_result: RunResult,
    *,
    extra_path: str | Path | None = None,
) -> list[str]:
    """Refresh the run package's ``report/junit.xml`` from *run_result*.

    Also writes an explicit external ``--junitxml`` destination when one was
    passed, so the package copy and the CI result-dir copy cannot disagree.
    Returns the paths written.
    """
    from src.paths import run_paths_for_package

    package = Path(package_dir).resolve()
    targets: list[Path] = []
    run_paths = run_paths_for_package(package)
    if run_paths is not None:
        targets.append(run_paths.junit_path)
    if extra_path is not None:
        extra = Path(extra_path)
        if all(extra.resolve() != target.resolve() for target in targets):
            targets.append(extra)
    if not targets:
        return []
    if not run_result.results:
        # An empty RunResult must never replace a real pytest JUnit (for example
        # a quiet -q run whose console lines were not parsed). Only create an empty
        # document where no result file exists yet.
        targets = [target for target in targets if not target.exists()]
    text = build_run_junit_xml(run_result)
    written: list[str] = []
    for target in targets:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            written.append(str(target))
        except OSError:
            continue
    return written


def refresh_package_after_run(
    package_dir: str | Path,
    results: Sequence[dict[str, Any]],
    *,
    wall_duration_s: float | None = None,
    count_run: bool = True,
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

    evidence_dir = _evidence_dir_for(package)
    # t-2158 / R4: scope report evidence to the test results in this refresh.
    # A stale sidecar left by a different execution must not be presented as
    # this run's pass/evidence (e.g. a subset refresh).
    result_bases = {_base_name(str(record.get("name", ""))) for record in results}
    loaded_evidence = load_evidence_from_dir(evidence_dir)
    evidence_map = {
        key: value
        for key, value in loaded_evidence.items()
        if _base_name(key.replace(".evidence", "")) in result_bases or _base_name(key) in result_bases
    }

    # d-0304: a failed step inside a skipped (or passed) test must not read as a
    # clean skip/pass. Resolve the honest status before building the run result,
    # so the report summary, sidecars and manifest all agree.
    original_status: dict[str, str] = {}
    effective_results: list[dict[str, Any]] = []
    for record in results:
        rec = dict(record)
        name = str(rec.get("name", ""))
        base = _base_name(name)
        raw_status = str(rec.get("status", "unknown"))
        original_status.setdefault(base, raw_status)
        evidence = match_evidence_to_test(evidence_map, name) if evidence_map else None
        if _failed_step_evidence(evidence):
            evidence_steps = evidence.get("steps", []) if isinstance(evidence, dict) else []
            rec["status"] = effective_test_status({"status": raw_status}, evidence_steps)
        effective_results.append(rec)

    test_results: list[TestResult] = []
    skip_reasons: dict[str, str] = {}
    for record in effective_results:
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
        # One convention everywhere: pytest's wall duration when the caller has it.
        duration=float(wall_duration_s) if wall_duration_s is not None else sum(r.duration for r in test_results),
    )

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
                "condition_ref": cond,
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
        if not _failed_step_evidence(evidence):
            continue
        base = _base_name(test_id)
        was = original_status.get(base, str(row.get("run_status") or row.get("status") or ""))
        row["run_status"] = "failed"
        row["status"] = "failed"
        note = "a step failed inside this test"
        if was == "skipped":
            note = "skipped by the test, but a step had failed before the skip"
        if note.lower() not in str(row.get("failure_note") or "").lower():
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

    # Run-level verdict fields and truthful JSON verification: a failed test
    # never carries "verified_by_element" into report_local.json.
    for row in rows:
        row_status = str(row.get("run_status") or row.get("status") or "unknown")
        row["verdict"] = {
            "status": row_status,
            "label": (
                "failed - not verified"
                if row_status == "failed"
                else ("skipped" if row_status == "skipped" else row_status)
            ),
            "reason": str(row.get("skip_reason") or row.get("run_result") or ""),
        }
        verification = row.get("verification")
        if isinstance(verification, dict) and row_status in ("failed", "skipped"):
            verification = dict(verification)
            verification["generation_status"] = verification.get("status", "")
            verification["status"] = row_status
            verification["label"] = "failed - not verified" if row_status == "failed" else "skipped"
            verification["reason"] = str(
                row.get("skip_reason") or row.get("run_result") or verification.get("reason") or ""
            )
            row["verification"] = verification
        if row_status == "skipped" and not row.get("run_result"):
            row["run_result"] = str(row.get("skip_reason") or "")

    from src.paths import run_paths_for_package

    run_paths = run_paths_for_package(package)
    run_id = run_paths.run_id if run_paths is not None else ""
    manifest: PackageManifest = load_package_manifest(package) or PackageManifest(package_name=package.name)
    manifest.run_id = manifest.run_id or run_id

    # Screenshot paths in the JSON report resolve from package/ like report_local.md.
    for row in rows:
        normalized: list[dict[str, Any]] = []
        for shot in row.get("screenshots", []) or []:
            if isinstance(shot, dict):
                shot = dict(shot)
                shot["path"] = _resolve_screenshot_label(str(shot.get("path") or ""), package, evidence_dir)
            normalized.append(shot)
        row["screenshots"] = normalized
        row["screenshot_paths"] = [
            _resolve_screenshot_label(str(path), package, evidence_dir)
            for path in row.get("screenshot_paths", []) or []
        ]

    # Regenerate an already-present Jira-ready Markdown report with this run's rows.
    # Only an existing report is rewritten: a Free/CI package without one is left
    # without one (the export gate is unchanged); the Project header is preserved.
    jira_report = ""
    jira_path = package / "report_jira.md"
    if jira_path.is_file():
        from src.report_formats import jira_export_enabled, resolve_jira_project_key

        if jira_export_enabled():
            jira_report = generate_jira_report(
                rows,
                project_key=_existing_jira_project_key(jira_path) or resolve_jira_project_key(),
            )

    # Write the report files beside the package (same names the generation report uses).
    html = generate_html_report(
        rows,
        screenshots_dir=package,
        evidence_dir=evidence_dir,
        title=package.name,
        run_id=manifest.run_id,
        sidecar_bases=result_bases,
    )
    markdown = generate_local_report(
        rows,
        package_dir=package,
        evidence_dir=evidence_dir,
        total_duration=run_result.duration,
        run_meta={
            "run_id": manifest.run_id,
            "story": manifest.source_story,
            "url": manifest.starting_url,
            "provider": manifest.provider,
            "model": manifest.model,
        },
    )
    summary = {
        **status_counts(rows),
        "duration_s": round(run_result.duration, 3),
    }
    payload = {
        "schema_version": "1.0",
        "generated_at": datetime.now(UTC).isoformat(),
        "run_id": manifest.run_id,
        "package": str(package.name),
        "story": manifest.source_story,
        "url": manifest.starting_url,
        "provider": manifest.provider,
        "model": manifest.model,
        **summary,
        "summary": summary,
        "coverage": rows,
    }
    (package / "report.html").write_text(html, encoding="utf-8")
    (package / "report_local.md").write_text(markdown, encoding="utf-8")
    (package / "report_local.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if jira_report:
        jira_path.write_text(jira_report, encoding="utf-8")

    # Manifest: relative paths for this execution's sidecars only (t-2158).
    all_sidecars = sorted(evidence_dir.glob("*.evidence.json")) if evidence_dir.is_dir() else []
    sidecars = [path for path in all_sidecars if _base_name(path.name.replace(".evidence.json", "")) in result_bases]
    relative_evidence = [_relative_posix(path, package) for path in sidecars]
    manifest.evidence_paths = relative_evidence
    if count_run:
        from src.pipeline_artifact_manager import db_run_stats_for_package

        db_count, db_last = db_run_stats_for_package(package)
        if db_count > 0:
            manifest.run_results_count = db_count
            if db_last and (not manifest.last_run_at or db_last > manifest.last_run_at):
                manifest.last_run_at = db_last
        else:
            update_last_run_at(manifest)
    elif not manifest.last_run_at:
        manifest.last_run_at = datetime.now(UTC).isoformat()
    manifest.total = run_result.total
    manifest.passed = run_result.passed
    manifest.failed = run_result.failed
    manifest.skipped = run_result.skipped
    manifest.duration_s = round(run_result.duration, 3)
    if package.name == "package" and manifest.run_id:
        manifest.package_name = manifest.run_id
    written_reports = [("html", "report.html"), ("markdown", "report_local.md"), ("json", "report_local.json")]
    if jira_report:
        written_reports.append(("jira", "report_jira.md"))
    keep = [r for r in manifest.reports if r.get("format") not in {"html", "markdown", "local", "json"}]
    if jira_report:
        keep = [r for r in keep if r.get("format") != "jira"]
    manifest.reports = keep
    for fmt, name in written_reports:
        add_report_to_manifest(manifest, fmt, name)
    save_package_manifest(package_root=package, manifest=manifest)

    # Run-level truth in the sibling sidecars, verification and coverage files.
    _finalize_sidecars(evidence_dir, effective_results, manifest.run_id, run_result)
    _finalize_verification_strength(package, effective_results, run_result)
    _finalize_coverage_summary(package, run_result)
    if run_paths is not None:
        _finalize_run_json(run_paths, run_result, manifest)

    return {
        "written": True,
        "package": str(package),
        "report_html": str(package / "report.html"),
        "passed": run_result.passed,
        "failed": run_result.failed,
        "skipped": run_result.skipped,
        "evidence_paths": len(sidecars),
        "run_results_count": manifest.run_results_count,
        "report_jira": str(jira_path) if jira_report else "",
    }
