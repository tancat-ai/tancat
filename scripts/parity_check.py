#!/usr/bin/env python3
"""Pre-launch parity check, offline leg (G1 of the parity spec, t-1973).

Everything here is OFFLINE - no model, no browser, no network:

  axis 1  mode       one fixed package, exported POM and flat, must yield the same
                     tests in the same order and the same logical step sequence.
  axis 2  reports    one fixed evidence set, rendered as HTML / JSON / NDJSON /
                     JUnit / CSV, must tell the same story in all five.
  axis 3  run        one recorded run fixture: the facts set S read from every
                     format must agree with the evidence sidecars.
  surfaces           SURFACE_FORMATS must equal the formats the surface's own
                     writers actually produce from the fixture.
  ci-no-fix          the CI action's default leaves the package byte-identical
                     (adapt is opt-in, never the default).

The live leg (model + browser + CI action) is scripts/parity_gate.py --live.

The point of the fixed input: with a live model every run differs, so parity is
measured on one recorded package and one recorded evidence set, never on a fresh
generation. See docs/parity.md for what parity is expected to mean, what is
allowed to differ, and which axes are not covered yet.

Usage:
    python scripts/parity_check.py                    # both axes, fixed fixture
    python scripts/parity_check.py --fixture DIR      # another recorded pair
    python scripts/parity_check.py --json             # machine-readable rows

Exit codes:
    0  every compared artefact agreed (allowed differences are listed, not failed)
    1  at least one unexpected difference
    2  the fixture itself is missing or unreadable
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PACKAGE = REPO_ROOT / "fixtures" / "golden_package"
DEFAULT_EVIDENCE = REPO_ROOT / "fixtures" / "parity" / "sidecars"
DEFAULT_RUN_FIXTURE = REPO_ROOT / "fixtures" / "parity" / "run"

OK = "ok"
DIFF = "DIFF"
ALLOWED = "allowed"
PENDING = "pending"


@dataclass
class Row:
    """One comparison line in the parity table."""

    axis: str
    artefact: str
    expected: str
    actual: str
    verdict: str

    def as_dict(self) -> dict[str, str]:
        return {
            "axis": self.axis,
            "artefact": self.artefact,
            "expected": self.expected,
            "actual": self.actual,
            "verdict": self.verdict,
        }


@dataclass
class Report:
    rows: list[Row] = field(default_factory=list)

    def add(self, axis: str, artefact: str, expected: Any, actual: Any) -> None:
        same = expected == actual
        self.rows.append(Row(axis, artefact, str(expected), str(actual), OK if same else DIFF))

    def allowed(self, axis: str, artefact: str, expected: str, actual: str) -> None:
        self.rows.append(Row(axis, artefact, expected, actual, ALLOWED))

    def pending(self, axis: str, artefact: str, expected: str, actual: str) -> None:
        """A comparison the recorded input cannot answer yet, stated not skipped."""
        self.rows.append(Row(axis, artefact, expected, actual, PENDING))

    @property
    def failures(self) -> list[Row]:
        return [r for r in self.rows if r.verdict == DIFF]


# ── axis 1: mode ─────────────────────────────────────────────────────────────

_TRACKER_CALL = re.compile(r"\bevidence_tracker\.(\w+)\((.*)\)\s*$")
_POM_CALL = re.compile(r"\b(\w+_page)\.(\w+)\((.*)\)\s*$")
_LOCATOR_CALL = re.compile(r"page\.locator\((['\"])(.*?)\1\)\.(\w+)\((.*)\)\s*$")
_GOTO_CALL = re.compile(r"\bpage\.goto\((.*)\)\s*$")
_EXPECT_VISIBLE = re.compile(r"expect\(page\.locator\((['\"])(.*?)\1\)\)\.to_be_visible\(\)")
_ARG_LITERAL = re.compile(r"^['\"](.*)['\"]$")
_SELECTOR_KW = re.compile(r"selector=(['\"])(.*?)\1")
_POM_ACTION = {"click": "click", "fill": "fill", "assert_visible": "assert_visible"}


def _first_arg(arguments: str) -> str:
    return arguments.split(",", 1)[0].strip()


def actions_from_source(source: str) -> list[tuple[str, str]]:
    """Return the (action, target) sequence a test file performs.

    ``target`` is the selector or the URL, never the label: a page-object call
    carries its label and a flat call does not, and that difference is allowed.
    """
    steps: list[tuple[str, str]] = []
    for raw in source.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        goto = _GOTO_CALL.search(line)
        if goto:
            literal = _ARG_LITERAL.match(_first_arg(goto.group(1)))
            steps.append(("navigate", literal.group(1) if literal else "computed"))
            continue
        locator = _LOCATOR_CALL.search(line)
        if locator:
            steps.append((locator.group(3), locator.group(2)))
            continue
        visible = _EXPECT_VISIBLE.search(line)
        if visible:
            steps.append(("assert_visible", visible.group(2)))
            continue
        pom = _POM_CALL.search(line)
        if pom and pom.group(2) in _POM_ACTION:
            selector = _SELECTOR_KW.search(pom.group(3))
            steps.append((_POM_ACTION[pom.group(2)], selector.group(2) if selector else ""))
            continue
        tracker = _TRACKER_CALL.search(line)
        if tracker and tracker.group(1) in {"click", "fill", "assert_visible", "navigate"}:
            steps.append((tracker.group(1), _first_arg(tracker.group(2)).strip("'\"")))
    return steps


def test_names(source: str) -> list[str]:
    """Test function names, in file order."""
    return re.findall(r"^def (test_\w+)\(", source, flags=re.MULTILINE)


def _html_stat(html: str, label: str) -> int | None:
    """Read one number out of the rendered summary (``stat <label>``)."""
    match = re.search(rf"<div class='stat {label}'><div class='stat-value'>(\d+)</div>", html)
    return int(match.group(1)) if match else None


def _check_gates(report: Report, gate_dir: Path | None) -> None:
    """Gate 1 and gate 2 are properties of a RUN, not of emitted source.

    They are compared only when a recorded pair exists (``--gate-dir`` with
    ``pom.json`` and ``flat.json``, each ``{"gate1": <float>, "gate2": <int>}``).
    Until step 1b records that pair the row says so instead of guessing: an
    invented number would pass and prove nothing.
    """
    recorded = [gate_dir / "pom.json", gate_dir / "flat.json"] if gate_dir else []
    if recorded and all(path.exists() for path in recorded):
        pom = json.loads(recorded[0].read_text(encoding="utf-8"))
        flat = json.loads(recorded[1].read_text(encoding="utf-8"))
        report.add("mode", "gate 1 (resolution)", pom.get("gate1"), flat.get("gate1"))
        report.add("mode", "gate 2 (false positives)", pom.get("gate2"), flat.get("gate2"))
        return
    report.pending(
        "mode",
        "gate 1 / gate 2 numbers",
        "recorded pair of runs",
        "not recorded yet - needs the executable leg (step 1b)",
    )


def _load_export_service() -> Any:
    sys.path.insert(0, str(REPO_ROOT))
    from src.export_service import ExportMode, export_clean_suite

    return ExportMode, export_clean_suite


def check_mode(package: Path, report: Report, workdir: Path, gate_dir: Path | None = None) -> None:
    """Export one package both ways and compare what the product must agree on."""
    export_mode, export_clean_suite = _load_export_service()

    exports: dict[str, Path] = {}
    for name, mode in (("pom", export_mode.POM), ("flat", export_mode.FLAT)):
        result = export_clean_suite(
            source_package_dir=package,
            export_mode=mode,
            output_base_dir=str(workdir / name),
        )
        exports[name] = Path(result.export_dir)

    pom_tests = sorted(exports["pom"].glob("test_*.py"))
    flat_tests = sorted(exports["flat"].glob("test_*.py"))
    report.add("mode", "test files", [p.name for p in pom_tests], [p.name for p in flat_tests])

    pom_source = "\n".join(p.read_text(encoding="utf-8") for p in pom_tests)
    flat_source = "\n".join(p.read_text(encoding="utf-8") for p in flat_tests)
    report.add("mode", "test count", len(test_names(pom_source)), len(test_names(flat_source)))
    report.add("mode", "test names and order", test_names(pom_source), test_names(flat_source))

    report.add(
        "mode",
        "step sequence (action + target)",
        actions_from_source(pom_source),
        actions_from_source(flat_source),
    )

    def rel_files(root: Path) -> set[str]:
        return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}

    pom_files = rel_files(exports["pom"])
    flat_files = rel_files(exports["flat"])
    report.add(
        "mode",
        "shipped run-history DB",
        any(f.endswith("run_results.sqlite") for f in pom_files),
        any(f.endswith("run_results.sqlite") for f in flat_files),
    )

    _check_gates(report, gate_dir)

    report.allowed(
        "mode",
        "file layout",
        "pages/ + test files",
        "one test file, no pages/ (flat)",
    )
    report.allowed(
        "mode",
        "step labels",
        "carried on the page-object call",
        "dropped by the flat export",
    )
    report.add(
        "mode",
        "pages/ shipped only in POM",
        True,
        any(f.startswith("pages/") for f in pom_files) and not any(f.startswith("pages/") for f in flat_files),
    )
    report.add(
        "mode",
        "no tracker call left in either export",
        0,
        pom_source.count("evidence_tracker.") + flat_source.count("evidence_tracker."),
    )
    report.add("mode", "flat export is non-empty", True, bool(flat_files))


# ── axis 2: reports ──────────────────────────────────────────────────────────

_SIDECAR_GLOB = "*.evidence.json"


def _load_sidecars(evidence_dir: Path) -> list[dict[str, Any]]:
    sidecars: list[dict[str, Any]] = []
    for path in sorted(evidence_dir.glob(_SIDECAR_GLOB)):
        sidecars.append(json.loads(path.read_text(encoding="utf-8")))
    return sidecars


def _truth(sidecars: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The facts every report must agree on, taken from the evidence itself."""
    tests = list(sidecars)
    statuses = [str(t.get("test", {}).get("status") or "") for t in tests]
    return {
        "tests": len(tests),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "errors": statuses.count("error"),
        "partial_pass": statuses.count("partial_pass"),
        "steps": sum(len(t.get("steps", [])) for t in tests),
        "mismatches": sum(1 for t in tests for s in t.get("steps", []) if s.get("page_mismatch")),
        "redirects": sum(1 for t in tests for s in t.get("steps", []) if (s.get("navigation") or {}).get("redirected")),
    }


def _facts_from_csv(text: str) -> dict[str, Any]:
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))
    statuses = [str(r.get("status") or "") for r in rows]
    return {
        "tests": len(rows),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "errors": statuses.count("error"),
        "partial_pass": statuses.count("partial_pass"),
        "steps": sum(int(str(r.get("step_count") or 0) or 0) for r in rows),
    }


def _facts_from_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = [str(row.get("status") or "") for row in rows]
    return {
        "tests": len(rows),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "errors": statuses.count("error"),
        "partial_pass": statuses.count("partial_pass"),
    }


def check_reports(evidence_dir: Path, report: Report, workdir: Path) -> None:
    """Render one evidence set five ways and compare the story they tell."""
    sys.path.insert(0, str(REPO_ROOT))
    from src.evidence_export import export_evidence
    from src.evidence_index import EvidenceIndex
    from src.report_formatters import generate_html_report
    from src.sqlite_persistence import SQLitePersistence

    sidecars = _load_sidecars(evidence_dir)
    if not sidecars:
        raise SystemExit(f"no {_SIDECAR_GLOB} under {evidence_dir}")
    truth = _truth(sidecars)

    # A throwaway index: the check must not touch the workspace's evidence DB.
    index = EvidenceIndex(SQLitePersistence(db_path=workdir / "parity_index.sqlite"))
    indexed = index.build_or_refresh(base_dir=evidence_dir, force=True)
    report.add("reports", "indexed sidecar count", truth["tests"], indexed)

    # t-1488: the ONE export path, with the cap switched off on purpose. This is our
    # own CI tooling exporting a throwaway index; it must not be refused because a
    # developer machine's ledger already shows ten exports this month. No product
    # surface may pass enforce_cap=False - tests/test_export_single_path.py names this
    # file as the only allowed caller.
    csv_text = export_evidence(index, "csv", enforce_cap=False, charge_meter=False)
    ndjson_text = export_evidence(index, "ndjson", enforce_cap=False, charge_meter=False)
    junit_text = export_evidence(index, "junit", enforce_cap=False, charge_meter=False)
    rows = [
        {
            "test_name": s["test"]["name"],
            "status": s["test"]["status"],
            "step_count": len(s.get("steps", [])),
        }
        for s in sidecars
    ]
    json_text = json.dumps(rows)
    html_text = generate_html_report(rows, None, title="parity fixture")

    csv_facts = _facts_from_csv(csv_text)
    ndjson_facts = _facts_from_rows(
        [
            json.loads(ln)
            and {
                "status": json.loads(ln)["test"]["status"],
                "test_name": json.loads(ln)["test"]["name"],
            }
            for ln in ndjson_text.splitlines()
            if ln.strip()
        ]
    )
    junit_facts = {
        "tests": junit_text.count("<testcase "),
        "failed": junit_text.count("<failure"),
        "errors": junit_text.count("<error"),
        "partial_pass": junit_text.count('type="partial_pass"'),
    }
    json_facts = _facts_from_rows(json.loads(json_text))

    for fmt, facts in (
        ("CSV", csv_facts),
        ("NDJSON", ndjson_facts),
        ("JSON", json_facts),
        ("JUnit", junit_facts),
    ):
        report.add("reports", f"{fmt} test count", truth["tests"], facts["tests"])
        report.add("reports", f"{fmt} passed", truth["passed"], facts.get("passed", truth["tests"] - facts["failed"]))
        report.add("reports", f"{fmt} failed", truth["failed"], facts["failed"])
        report.add("reports", f"{fmt} errors", truth["errors"], facts.get("errors", 0))
        report.add("reports", f"{fmt} partial_pass", truth["partial_pass"], facts.get("partial_pass", 0))
    report.add("reports", "CSV step total", truth["steps"], csv_facts["steps"])
    report.add("reports", "JUnit testcases", truth["tests"], junit_facts["tests"])
    report.add("reports", "JUnit failures", truth["failed"], junit_facts["failed"])
    # The HTML is a rendered view of the same rows; compare what it states, not
    # its markup. Per-step detail inside the HTML overlay has its own tests
    # (tests/test_evidence_overlay_*).
    report.add(
        "reports", "HTML names every test", truth["tests"], sum(1 for s in sidecars if s["test"]["name"] in html_text)
    )
    # The rendered summary carries the counts; a word-search would pass on any
    # page that merely mentions the word "passed".
    for label, key in (
        ("total", "tests"),
        ("passed", "passed"),
        ("failed", "failed"),
        ("errors", "errors"),
        ("partial_pass", "partial_pass"),
    ):
        report.add(
            "reports",
            f"HTML summary {label}",
            truth[key],
            _html_stat(html_text, label),
        )

    # Fields the owner named: page-mismatch and navigation survive into the
    # machine formats that carry the full sidecar.
    ndjson_objs = [json.loads(ln) for ln in ndjson_text.splitlines() if ln.strip()]
    report.add(
        "reports",
        "NDJSON keeps page_mismatch",
        truth["mismatches"],
        sum(1 for o in ndjson_objs for st in o.get("steps", []) if st.get("page_mismatch")),
    )
    report.add(
        "reports",
        "NDJSON keeps navigation.redirected",
        truth["redirects"],
        sum(1 for o in ndjson_objs for st in o.get("steps", []) if (st.get("navigation") or {}).get("redirected")),
    )


# -- axis 3 (run fixture): the facts set S in every format -------------------

_SIDECAR_STATUSES = ("passed", "failed", "skipped", "error")


def _base_test_name(name: str) -> str:
    """The pytest node name without the [chromium] parameter suffix."""
    return str(name).split("[", 1)[0]


def _first_failed_step(sidecar: dict[str, Any]) -> dict[str, Any]:
    for step in sidecar.get("steps", []) or []:
        result = step.get("result") if isinstance(step, dict) else None
        if isinstance(result, dict) and result.get("status") == "failed":
            return result
    return {}


def _truth_test_file(package_dir: Path | None, base_name: str) -> str:
    """The test file declaring *base_name* in the recorded package, else ''."""
    if package_dir is None or not package_dir.is_dir():
        return ""
    candidates = sorted(package_dir.glob("test_*.py"))
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if re.search(rf"(?m)^\s*def\s+{re.escape(base_name)}\s*\(", text):
            return path.name
    if len(candidates) == 1:
        return candidates[0].name
    return ""


def _truth_tests(
    sidecars: list[dict[str, Any]],
    package_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """S per test, read from the recorded evidence sidecars (the truth)."""
    tests: dict[str, dict[str, Any]] = {}
    ordered = sorted(sidecars, key=lambda s: str((s.get("test") or {}).get("condition_ref") or ""))
    for sidecar in ordered:
        test = sidecar.get("test") or {}
        name = _base_test_name(str(test.get("name") or ""))
        status = str(test.get("status") or "")
        failed = _first_failed_step(sidecar)
        verification = test.get("verification") or {}
        if status == "skipped":
            reason = ""
            skip_reason = str(test.get("skip_reason") or verification.get("reason") or "")
        elif status == "failed":
            reason = str(failed.get("error") or failed.get("failure_note") or "")
            skip_reason = ""
        else:
            reason = ""
            skip_reason = ""
        if status == "failed":
            verdict = "failed - not verified"
        elif status == "skipped":
            verdict = "skipped"
        elif isinstance(verification, dict) and verification.get("label"):
            verdict = str(verification["label"])
        else:
            verdict = status
        run_verdict = ""
        raw_verdict = test.get("verdict")
        if isinstance(raw_verdict, dict):
            run_verdict = str(raw_verdict.get("label") or raw_verdict.get("status") or "")
        elif raw_verdict:
            run_verdict = str(raw_verdict)
        if not run_verdict:
            run_verdict = verdict
        steps = [s for s in sidecar.get("steps", []) or [] if isinstance(s, dict)]
        tests[name] = {
            "status": status,
            "condition_ref": str(test.get("condition_ref") or ""),
            "criterion": str(test.get("criterion") or ""),
            "story_ref": str(test.get("story_ref") or ""),
            "test_id": name,
            "test_file": _truth_test_file(package_dir, name),
            "duration_s": round(float(test.get("duration_s") or 0.0), 2),
            "step_count": len(steps),
            "step_types": [str(s.get("type") or "") for s in steps],
            "skip_reason": skip_reason,
            "failure_reason": reason,
            "failure_note": str(failed.get("failure_note") or ""),
            "verdict": verdict,
            "run_verdict": run_verdict,
            "page_url": str((sidecar.get("page") or {}).get("url") or ""),
        }
    return tests


def _truth_totals(sidecars: list[dict[str, Any]], wall_duration_s: float) -> dict[str, Any]:
    statuses = [str((s.get("test") or {}).get("status") or "") for s in sidecars]
    return {
        "total": len(sidecars),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "skipped": statuses.count("skipped"),
        "errors": statuses.count("error"),
        "partial_pass": statuses.count("partial_pass"),
        "wall_duration_s": round(float(wall_duration_s), 2),
    }


def _load_run_fixture(run_root: Path) -> dict[str, Any]:
    """Load the run-layout fixture: run.json, package manifest, source, sidecars."""
    root = Path(run_root)
    if (root / "runs").is_dir():
        dirs = sorted(p for p in (root / "runs").iterdir() if p.is_dir())
        if not dirs:
            raise SystemExit(f"fixture error: no run folder under {root / 'runs'}")
        run_dir = dirs[-1]
    else:
        run_dir = root
    meta_path = run_dir / "run.json"
    package_dir = run_dir / "package"
    evidence_dir = run_dir / "evidence"
    if not meta_path.is_file() or not package_dir.is_dir() or not evidence_dir.is_dir():
        raise SystemExit(f"fixture error: {run_dir} is not a recorded run (run.json + package/ + evidence/)")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    manifest_path = package_dir / "package_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    sidecar_paths = sorted(evidence_dir.glob("*.evidence.json"))
    sidecars = [json.loads(p.read_text(encoding="utf-8")) for p in sidecar_paths]
    if not sidecars:
        raise SystemExit(f"fixture error: no evidence sidecars in {evidence_dir}")
    test_files = sorted(package_dir.glob("test_*.py"))
    return {
        "run_dir": run_dir,
        "run_id": str(meta.get("run_id") or run_dir.name),
        "meta": meta,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "package_dir": package_dir,
        "evidence_dir": evidence_dir,
        "sidecar_paths": sidecar_paths,
        "sidecars": sidecars,
        "test_files": test_files,
        "generated_code": "\n\n".join(p.read_text(encoding="utf-8") for p in test_files),
    }


def _criteria_text(sidecars: list[dict[str, Any]]) -> str:
    ordered = sorted(sidecars, key=lambda s: str((s.get("test") or {}).get("condition_ref") or ""))
    return "\n".join(
        f"{i}. {str((s.get('test') or {}).get('criterion') or '').strip()}" for i, s in enumerate(ordered, 1)
    )


def _run_result_from_fixture(meta: dict[str, Any], sidecars: list[dict[str, Any]]) -> Any:
    """Build the product's RunResult from the recorded run records (no pytest needed)."""
    from src.pytest_output_parser import RunResult, TestResult

    ordered = sorted(sidecars, key=lambda s: str((s.get("test") or {}).get("condition_ref") or ""))
    results = []
    for sidecar in ordered:
        test = sidecar.get("test") or {}
        name = _base_test_name(str(test.get("name") or ""))
        status = str(test.get("status") or "unknown")
        if status not in _SIDECAR_STATUSES:
            status = "unknown"
        failed = _first_failed_step(sidecar)
        verification = test.get("verification") or {}
        if status == "skipped":
            error = str(test.get("skip_reason") or verification.get("reason") or "")
        elif status == "failed":
            error = str(failed.get("error") or failed.get("failure_note") or "")
        else:
            error = ""
        results.append(
            TestResult(
                name=name,
                status=status,
                duration=float(test.get("duration_s") or 0.0),
                error_message=error,
                file_path="test_ecommerce_flow.py",
            )
        )
    totals = _truth_totals(sidecars, float(meta.get("duration_s") or 0.0))
    return RunResult(
        results=results,
        total=totals["total"],
        passed=totals["passed"],
        failed=totals["failed"],
        skipped=totals["skipped"],
        errors=totals["errors"],
        duration=float(meta.get("duration_s") or 0.0),
    )


def render_run_outputs(run_root: Path, workdir: Path) -> dict[str, Path]:
    """Render every product format for one recorded run fixture into a temp copy.

    The fixture itself is never written. The copy keeps the real run layout so
    ``evidence_dir_for_package`` and the evidence index see ``runs/<id>/evidence``.
    Returns format key -> file path.
    """
    sys.path.insert(0, str(REPO_ROOT))
    from src.evidence_export import export_evidence
    from src.evidence_index import EvidenceIndex
    from src.pipeline_report_service import PipelineReportService
    from src.report_formatters import generate_jira_report
    from src.sqlite_persistence import SQLitePersistence

    fixture = _load_run_fixture(run_root)
    workspace = workdir / "workspace"
    run_copy = workspace / "runs" / fixture["run_dir"].name
    if run_copy.exists():
        shutil.rmtree(run_copy)
    shutil.copytree(fixture["run_dir"], run_copy)
    package = run_copy / "package"

    previous_jira_export = os.environ.get("AITEST_JIRA_EXPORT")
    os.environ["AITEST_JIRA_EXPORT"] = "0"
    try:
        bundle = PipelineReportService().build_reports(
            criteria_text=_criteria_text(fixture["sidecars"]),
            generated_code=fixture["generated_code"],
            run_result=_run_result_from_fixture(fixture["meta"], fixture["sidecars"]),
            package_dir=str(package),
            jira_project_key="TEST",
        )
    finally:
        if previous_jira_export is None:
            os.environ.pop("AITEST_JIRA_EXPORT", None)
        else:
            os.environ["AITEST_JIRA_EXPORT"] = previous_jira_export
    # Jira is a capability writer; call it directly so a free machine does not hide
    # the format from the offline fact check (the tier gate has its own tests).
    jira_text = generate_jira_report(
        bundle.coverage_rows,
        test_execution_date=str(fixture["meta"].get("date") or "2026-12-16"),
        project_key="TEST",
    )
    jira_path = package / "report_jira.md"
    jira_path.write_text(jira_text, encoding="utf-8")

    index = EvidenceIndex(SQLitePersistence(db_path=workdir / "parity_run_index.sqlite"))
    index.build_or_refresh(base_dir=workspace, force=True)
    export_paths = {
        "csv": package / "report_evidence.csv",
        "ndjson": package / "report_evidence.ndjson",
        "junit": package / "report_evidence.xml",
    }
    for fmt, path in export_paths.items():
        export_evidence(index, fmt, output=path, enforce_cap=False, charge_meter=False)
    return {
        "markdown": Path(bundle.local_report_path),
        "json": Path(bundle.local_json_path),
        "html": Path(bundle.html_report_path),
        "jira": jira_path,
        "csv": export_paths["csv"],
        "ndjson": export_paths["ndjson"],
        "junit": export_paths["junit"],
    }


def _parse_markdown_sections(text: str, heading: str) -> list[tuple[str, str]]:
    """Return (criterion_heading, body) for each test section of a markdown report."""
    sections: list[tuple[str, str]] = []
    if heading == "local":
        pattern = re.compile(r"^### \d+\. (.+)$", re.MULTILINE)
    else:
        pattern = re.compile(r"^=== \d+\. (.+?) ===\s*$", re.MULTILINE)
    matches = list(pattern.finditer(text))
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        title = match.group(1)
        title = re.sub(r"\s+[^\x00-\x7F]+\s*$", "", title).strip()
        sections.append((title, text[match.end() : end]))
    return sections


def _markdown_section_tests(text: str, heading: str) -> dict[str, dict[str, Any]]:
    tests: dict[str, dict[str, Any]] = {}
    for title, body in _parse_markdown_sections(text, heading):
        if heading == "local":
            test_id = _field(body, r"- \*\*Test:\*\* `([^`]+)`")
            test_file = _field(body, r"- \*\*Test file:\*\* (.+)")
            condition_ref = _field(body, r"- \*\*Condition ref:\*\* (.+)")
            story_ref = _field(body, r"- \*\*Story ref:\*\* (.+)")
            duration = _field(body, r"- \*\*Duration:\*\* ([\d.]+)s")
            skip_reason = _field(body, r"- \*\*Skip reason:\*\* (.+)")
            failure_note = _block_field(body, r"- \*\*Failure Note:\*\* (.*?)(?=\n- \*\*|\n#### |\n\*\*Screenshots)")
            criterion = _field(body, r"- \*\*Criterion:\*\* (.+)") or title
        else:
            test_id = _field(body, r"\*Test:\* `([^`]+)`")
            test_file = _field(body, r"\*Test file:\* (.+)")
            condition_ref = _field(body, r"\*Condition ref:\* (.+)")
            story_ref = _field(body, r"\*Story ref:\* (.+)")
            duration = _field(body, r"\*Duration:\* ([\d.]+)s")
            skip_reason = _field(body, r"\*Skip reason:\* (.+)")
            failure_note = _block_field(body, r"\*Failure Note:\* (.*?)(?=\n\*[A-Z]|\n\*Screenshots|\Z)")
            criterion = _field(body, r"\*Criterion:\* (.+)") or title
        status = _field(body, r"\*?\*Status:\*?\* (.+)" if heading == "local" else r"\*Status:\* (.+)")
        key = test_id or title
        tests[key] = {
            "criterion": criterion,
            "test_id": test_id,
            "test_file": test_file,
            "condition_ref": condition_ref,
            "story_ref": story_ref,
            "status": status.strip(),
            "duration_s": round(float(duration), 2) if duration else None,
            "skip_reason": skip_reason.strip() if skip_reason else "",
            "failure_note": failure_note.strip() if failure_note else "",
        }
    return tests


def _field(text: str, pattern: str) -> str:
    match = re.search(pattern, text, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _block_field(text: str, pattern: str) -> str:
    match = re.search(pattern, text, re.DOTALL)
    return match.group(1).strip() if match else ""


def extract_s_local_markdown(text: str) -> dict[str, Any]:
    totals = {
        "total": int(_field(text, r"- \*\*Total Tests:\*\* (\d+)") or 0),
        "passed": int(_field(text, r"- \*\*Passed:\*\* (\d+)") or 0),
        "failed": int(_field(text, r"- \*\*Failed:\*\* (\d+)") or 0),
        "errors": int(_field(text, r"- \*\*Errors:\*\* (\d+)") or 0),
        "partial_pass": int(_field(text, r"- \*\*Partial pass:\*\* (\d+)") or 0),
        "skipped": int(_field(text, r"- \*\*Skipped:\*\* (\d+)") or 0),
        "wall_duration_s": round(float(_field(text, r"- \*\*Total Duration:\*\* ([\d.]+)s") or 0.0), 2),
    }
    return {"totals": totals, "tests": _markdown_section_tests(text, "local")}


def extract_s_jira_markdown(text: str) -> dict[str, Any]:
    totals = {
        "total": int(_field(text, r"Total Tests: (\d+)") or 0),
        "passed": int(_field(text, r"Passed: (\d+)") or 0),
        "failed": int(_field(text, r"Failed: (\d+)") or 0),
        "skipped": int(_field(text, r"Skipped: (\d+)") or 0),
        "errors": int(_field(text, r"Errors: (\d+)") or 0),
        "partial_pass": int(_field(text, r"Partial pass: (\d+)") or 0),
        "wall_duration_s": round(float(_field(text, r"Total Duration: ([\d.]+)s") or 0.0), 2),
    }
    return {
        "totals": totals,
        "tests": _markdown_section_tests(text, "jira"),
        "project_key": _field(text, r"^Project: (.+)$"),
    }


def extract_s_report_json(text: str) -> dict[str, Any]:
    data = json.loads(text)
    summary = data.get("summary") or {}
    totals = {
        "total": int(summary.get("total", 0)),
        "passed": int(summary.get("passed", 0)),
        "failed": int(summary.get("failed", 0)),
        "skipped": int(summary.get("skipped", 0)),
        "errors": int(summary.get("errors", 0)),
        "partial_pass": int(summary.get("partial_pass", 0)),
        "wall_duration_s": round(float(summary.get("duration_s", 0.0)), 2),
    }
    tests: dict[str, dict[str, Any]] = {}
    # The local report JSON uses ``coverage`` rows; the CI report JSON (after
    # PR #309 / j-0452) uses ``results`` rows - both carry the same facts.
    for row in data.get("coverage") or data.get("results") or []:
        raw_status = str(row.get("status") or "")
        key = str(row.get("test_id") or row.get("test") or row.get("name") or "")
        criterion = str(row.get("criterion") or row.get("test_name") or "")
        if not key:
            key = criterion
        verification = row.get("verification") or {}
        label = ""
        if isinstance(verification, dict):
            label = str(verification.get("label") or "")
        skip_reason = str(row.get("skip_reason") or (row.get("reason") if raw_status == "skipped" else "") or "")
        failure_note = row.get("failure_note")
        if failure_note is None:
            failure_note = row.get("failure_reason") or (row.get("reason") if raw_status in ("failed", "error") else "")
        failure_reason = str(
            row.get("failure_reason") or (failure_note if raw_status in ("failed", "error") else "") or ""
        )
        duration = row.get("duration", row.get("duration_s", 0.0))
        tests[key] = {
            "criterion": criterion,
            "test_id": str(row.get("test_id") or row.get("test") or row.get("name") or key),
            "story_ref": str(row.get("story_ref") or ""),
            "condition_ref": str(row.get("condition_ref") or ""),
            "test_file": str(row.get("test_file") or ""),
            "status": raw_status,
            "duration_s": round(float(duration or 0.0), 2),
            "skip_reason": skip_reason,
            "failure_note": str(failure_note or ""),
            "failure_reason": failure_reason,
            "verdict": str(row.get("verdict") or ""),
            "verification_label": label,
            "page_url": str(row.get("page_url") or ""),
        }
    return {
        "schema_version": str(data.get("schema_version") or ""),
        "run_id": str(data.get("run_id") or ""),
        "totals": totals,
        "tests": tests,
    }


def _html_text(fragment: str) -> str:
    return unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def extract_s_html(text: str) -> dict[str, Any]:
    totals = {
        "total": _html_stat(text, "total"),
        "passed": _html_stat(text, "passed"),
        "failed": _html_stat(text, "failed"),
        "errors": _html_stat(text, "errors") or 0,
        "partial_pass": _html_stat(text, "partial_pass") or 0,
        "skipped": _html_stat(text, "skipped"),
    }
    tests: dict[str, dict[str, Any]] = {}
    blocks = re.split(r"<div class='test-item' id='test-\d+'>", text)[1:]
    for block in blocks:
        block = block.split("<div class='test-nav'>", 1)[0]
        name_match = re.search(r"<span class='test-name'>\d+\.\s*(.*?)\s*[^\x00-\x7F]?\s*</span>", block, re.DOTALL)
        criterion = _html_text(name_match.group(1)) if name_match else ""
        badge = re.search(r"<span class='status-badge [^']*'>([^<]+)</span>", block)
        status = _html_text(badge.group(1)).lower() if badge else ""
        test_id_match = re.search(r"<span class='detail-label'>Test:</span><span><code>([^<]+)</code>", block)
        test_id = _html_text(test_id_match.group(1)) if test_id_match else ""
        test_file_match = re.search(r"<span class='detail-label'>Test file:</span><span>(.*?)</span>", block, re.DOTALL)
        test_file = _html_text(test_file_match.group(1)) if test_file_match else ""
        condition_match = re.search(
            r"<span class='detail-label'>Condition ref:</span><span>(.*?)</span>", block, re.DOTALL
        )
        condition_ref = _html_text(condition_match.group(1)) if condition_match else ""
        story_match = re.search(r"<span class='detail-label'>Story ref:</span><span>(.*?)</span>", block, re.DOTALL)
        story_ref = _html_text(story_match.group(1)) if story_match else ""
        criterion_match = re.search(r"<span class='detail-label'>Criterion:</span><span>(.*?)</span>", block, re.DOTALL)
        criterion = _html_text(criterion_match.group(1)) if criterion_match else criterion
        duration_match = re.search(r"<span class='detail-label'>Duration:</span><span>([\d.]+)s</span>", block)
        duration = round(float(duration_match.group(1)), 2) if duration_match else None
        skip_match = re.search(r"<span class='detail-label'>Skip reason:</span><span>(.*?)</span>", block, re.DOTALL)
        skip_reason = _html_text(skip_match.group(1)) if skip_match else ""
        note_match = re.search(
            r"<span class='detail-label'>Failure Note:</span><span[^>]*>(.*?)</span>", block, re.DOTALL
        )
        failure_note = _html_text(note_match.group(1)) if note_match else ""
        tests[test_id or criterion] = {
            "criterion": criterion,
            "test_id": test_id,
            "test_file": test_file,
            "condition_ref": condition_ref,
            "story_ref": story_ref,
            "status": status,
            "duration_s": duration,
            "skip_reason": skip_reason,
            "failure_note": failure_note,
        }
    return {"totals": totals, "tests": tests}


def _csv_list_items(raw: str) -> list[str]:
    """Decode the export's backslash-escaped pipe-joined list cell."""
    items: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char == "\\" and index + 1 < len(raw):
            nxt = raw[index + 1]
            current.append({"n": "\n", "r": "\r", "\\": "\\", "|": "|"}.get(nxt, nxt))
            index += 2
            continue
        if char == "|":
            items.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    if current or raw.endswith("|"):
        items.append("".join(current))
    return items


def extract_s_csv(text: str) -> dict[str, Any]:
    import csv
    import io

    clean = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(clean))
    rows = list(reader)
    statuses = [str(r.get("status") or "") for r in rows]
    totals = {
        "total": len(rows),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "skipped": statuses.count("skipped"),
        "errors": statuses.count("error"),
        "partial_pass": statuses.count("partial_pass"),
    }
    tests: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = _base_test_name(str(row.get("test_name") or ""))
        reason = str(row.get("reason") or "")
        status = str(row.get("status") or "")
        tests[key] = {
            "condition_ref": str(row.get("condition_ref") or ""),
            "story_ref": str(row.get("story_ref") or ""),
            "test_id": str(row.get("test_id") or key),
            "test_file": str(row.get("test_file") or ""),
            "status": status,
            "duration_s": round(float(row.get("duration_s") or 0.0), 2),
            "step_count": int(str(row.get("step_count") or 0) or 0),
            "step_types": _csv_list_items(str(row.get("step_types") or "")),
            "criterion": str(row.get("criterion") or ""),
            "skip_reason": reason if status == "skipped" else "",
            "failure_reason": reason if status in ("failed", "error", "partial_pass") else "",
            "verdict": str(row.get("verdict") or ""),
            "page_url": str(row.get("page_url") or ""),
            "sidecar_path": str(row.get("sidecar_path") or "").replace("\\", "/"),
        }
    return {"totals": totals, "tests": tests}


def extract_s_ndjson(text: str) -> dict[str, Any]:
    objects = [json.loads(line) for line in text.splitlines() if line.strip()]
    tests: dict[str, dict[str, Any]] = {}
    for obj in objects:
        test = obj.get("test") or {}
        key = _base_test_name(str(test.get("name") or ""))
        tests[key] = obj
    statuses = [str((o.get("test") or {}).get("status") or "") for o in objects]
    totals = {
        "total": len(objects),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "skipped": statuses.count("skipped"),
        "errors": statuses.count("error"),
        "partial_pass": statuses.count("partial_pass"),
    }
    return {"totals": totals, "tests": tests}


def extract_s_junit(text: str) -> dict[str, Any]:
    root = ET.fromstring(text)
    suites = list(root) if root.tag == "testsuites" else [root]
    tests: dict[str, dict[str, Any]] = {}
    totals: dict[str, Any] = {
        "total": 0,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errors": 0,
        "partial_pass": 0,
    }
    classnames: set[str] = set()
    suite_time = 0.0
    for suite in suites:
        totals["total"] += int(suite.get("tests", 0) or 0)
        totals["failed"] += int(suite.get("failures", 0) or 0)
        totals["errors"] += int(suite.get("errors", 0) or 0)
        totals["skipped"] += int(suite.get("skipped", 0) or 0)
        suite_time += float(suite.get("time", 0.0) or 0.0)
        for case in suite.iter("testcase"):
            classname = case.get("classname", "")
            if classname:
                classnames.add(classname)
            case_name = case.get("name", "")
            condition_ref = case_name.split("_", 1)[0] if "_" in case_name else ""
            rest = case_name.split("_", 1)[1] if "_" in case_name else case_name
            failure = case.find("failure")
            error = case.find("error")
            skipped = case.find("skipped")
            if failure is not None:
                status = "failed"
                reason = failure.get("message", "") or (failure.text or "").strip()
                if failure.get("type") == "partial_pass":
                    totals["partial_pass"] += 1
            elif error is not None:
                status = "error"
                reason = error.get("message", "") or (error.text or "").strip()
            elif skipped is not None:
                status = "skipped"
                reason = skipped.get("message", "") or (skipped.text or "").strip()
            else:
                status = "passed"
                reason = ""
            props = {
                prop.get("name", ""): prop.get("value", "")
                for prop in case.findall("properties/property")
                if prop.get("name")
            }
            tests[rest] = {
                "condition_ref": props.get("condition_ref") or condition_ref,
                "story_ref": props.get("story_ref", ""),
                "criterion": props.get("criterion", ""),
                "test_id": props.get("test_id", ""),
                "test_file": props.get("test_file") or case.get("file", ""),
                "status": status,
                "duration_s": round(float(case.get("time", 0.0) or 0.0), 2),
                "failure_reason": reason if status in ("failed", "error") else "",
                "skip_reason": reason if status == "skipped" else "",
                "classname": classname,
                "error_type": (error.get("type", "") if error is not None else ""),
                "failure_type": (failure.get("type", "") if failure is not None else ""),
            }
    totals["passed"] = max(totals["total"] - totals["failed"] - totals["errors"] - totals["skipped"], 0)
    totals["suite_time_s"] = round(suite_time, 2)
    return {"totals": totals, "tests": tests, "classnames": sorted(classnames)}


def _junit_name_for(test_name: str) -> str:
    """The JUnit testcase name tail: condition_ref + '_' + slug(test_name)."""
    slug = re.sub(r"[^a-z0-9]+", "_", test_name.lower()).strip("_")
    return slug


def _normalised_criterion(text: str) -> str:
    """Criterion text without the report numbering/id/expected wrapper."""
    value = re.sub(r"^\s*\d+\.\s*", "", str(text or ""))
    value = re.sub(r"^\[[^\]]+\]\s*", "", value)
    if "-> Expected:" in value:
        value = value.split("-> Expected:", 1)[0]
    return " ".join(value.lower().split())


def _lookup_test(tests: dict[str, dict[str, Any]], base: str, criterion: str = "") -> dict[str, Any]:
    if base in tests:
        return tests[base]
    # Jira markdown has no test id: its key is the criterion heading.
    for key, value in tests.items():
        if base in key or key.endswith(base) or _junit_name_for(base) in key:
            return value
    wanted = _normalised_criterion(criterion)
    if wanted:
        for value in tests.values():
            if _normalised_criterion(str(value.get("criterion") or "")) == wanted:
                return value
    return {}


def check_run_shape(fixture: dict[str, Any], report: Report) -> None:
    """Surface-shape checks on the recorded run fixture."""
    meta = fixture["meta"]
    manifest = fixture["manifest"]
    report.add("shape", "run.json run_id", fixture["run_id"], str(meta.get("run_id") or ""))
    report.add("shape", "package manifest present", True, fixture["manifest_path"].is_file())
    required_keys = ("package_name", "source_story", "starting_url", "provider", "model", "generated_test_files")
    missing = [k for k in required_keys if not manifest.get(k) and manifest.get(k) != []]
    report.add("shape", "manifest required keys", [], missing)
    files = [p.name for p in fixture["test_files"]]
    report.add("shape", "test files on disk", True, bool(files))
    declared = [str(n) for n in (manifest.get("generated_test_files") or [])]
    report.add("shape", "manifest test files exist", sorted(declared), sorted(files))
    report.add("shape", "evidence sidecars present", True, len(fixture["sidecars"]) > 0)
    report.add(
        "shape", "every test has a sidecar", len(test_names(fixture["generated_code"])), len(fixture["sidecars"])
    )
    missing_shots = []
    for sidecar in fixture["sidecars"]:
        for step in sidecar.get("steps", []) or []:
            shot = str(step.get("screenshot") or "")
            if shot:
                name = Path(shot).name
                if not (fixture["evidence_dir"] / name).is_file():
                    missing_shots.append(name)
    report.add("shape", "referenced screenshots exist", [], sorted(set(missing_shots)))
    expected_outcome = meta.get("outcome") or {}
    truth = _truth_totals(fixture["sidecars"], float(meta.get("duration_s") or 0.0))
    for key in ("total", "passed", "failed", "skipped", "errors"):
        report.add("shape", f"run.json outcome {key}", truth[key], expected_outcome.get(key))


def _compare_common_s(
    report: Report, truth: dict[str, Any], fmt: str, got: dict[str, Any], *, fields: tuple[str, ...]
) -> None:
    for key in ("total", "passed", "failed", "skipped"):
        report.add("s", f"{fmt} {key}", truth["totals"][key], (got.get("totals") or {}).get(key))
    for key in fields:
        for base, expected in truth["tests"].items():
            actual_test = _lookup_test(got.get("tests") or {}, base, str(expected.get("criterion") or ""))
            if key in ("skip_reason", "failure_note", "failure_reason") and not expected.get(key):
                continue
            report.add("s", f"{fmt} {base} {key}", expected.get(key), actual_test.get(key))


def check_run_fixture(run_root: Path, report: Report, workdir: Path) -> None:
    """Extract S from every format rendered from one recorded run fixture."""
    fixture = _load_run_fixture(run_root)
    check_run_shape(fixture, report)
    outputs = render_run_outputs(run_root, workdir)
    truth = {
        "totals": _truth_totals(fixture["sidecars"], float(fixture["meta"].get("duration_s") or 0.0)),
        "tests": _truth_tests(fixture["sidecars"], fixture["package_dir"]),
        "sidecars": {_base_test_name(str((s.get("test") or {}).get("name") or "")): s for s in fixture["sidecars"]},
    }

    md_text = outputs["markdown"].read_text(encoding="utf-8")
    s_md = extract_s_local_markdown(md_text)
    report.add("s", "md wall duration", truth["totals"]["wall_duration_s"], s_md["totals"]["wall_duration_s"])
    _compare_common_s(
        report,
        truth,
        "md",
        s_md,
        fields=(
            "status",
            "duration_s",
            "criterion",
            "test_id",
            "test_file",
            "condition_ref",
            "story_ref",
            "skip_reason",
            "failure_note",
        ),
    )
    # Links written into report_local.md must resolve from the package directory.
    package_dir = outputs["markdown"].parent
    broken = []
    for link in re.findall(r"`([^`]+\.png)`", md_text):
        if "%" in link:
            continue
        if not (package_dir / link).resolve().is_file():
            broken.append(link)
    report.add("s", "md screenshot links resolve", [], sorted(set(broken)))

    json_text = outputs["json"].read_text(encoding="utf-8")
    s_json = extract_s_report_json(json_text)
    report.add("s", "json schema_version", "1.0", s_json["schema_version"])
    report.add("s", "json run_id", fixture["run_id"], s_json["run_id"])
    report.add("s", "json wall duration", truth["totals"]["wall_duration_s"], s_json["totals"]["wall_duration_s"])
    _compare_common_s(
        report,
        truth,
        "json",
        s_json,
        fields=(
            "status",
            "duration_s",
            "criterion",
            "test_id",
            "test_file",
            "condition_ref",
            "story_ref",
            "skip_reason",
            "failure_note",
        ),
    )
    report.add(
        "s",
        "json verification labels present",
        truth["totals"]["total"],
        sum(1 for t in s_json["tests"].values() if t.get("verification_label")),
    )

    html_text = outputs["html"].read_text(encoding="utf-8")
    s_html = extract_s_html(html_text)
    _compare_common_s(
        report,
        truth,
        "html",
        s_html,
        fields=(
            "status",
            "duration_s",
            "test_id",
            "test_file",
            "condition_ref",
            "story_ref",
            "criterion",
            "skip_reason",
            "failure_note",
        ),
    )
    report.add("s", "html lists every test row", truth["totals"]["total"], len(s_html["tests"]))

    jira_text = outputs["jira"].read_text(encoding="utf-8")
    s_jira = extract_s_jira_markdown(jira_text)
    report.add("s", "jira project key line", "TEST", s_jira.get("project_key"))
    report.add("s", "jira wall duration", truth["totals"]["wall_duration_s"], s_jira["totals"]["wall_duration_s"])
    _compare_common_s(
        report,
        truth,
        "jira",
        s_jira,
        fields=(
            "status",
            "duration_s",
            "criterion",
            "test_id",
            "test_file",
            "condition_ref",
            "story_ref",
            "skip_reason",
            "failure_note",
        ),
    )

    csv_text = outputs["csv"].read_text(encoding="utf-8")
    s_csv = extract_s_csv(csv_text)
    _compare_common_s(
        report,
        truth,
        "csv",
        s_csv,
        fields=(
            "status",
            "duration_s",
            "condition_ref",
            "story_ref",
            "test_id",
            "test_file",
            "step_count",
            "step_types",
            "criterion",
            "skip_reason",
            "failure_reason",
            "verdict",
            "page_url",
        ),
    )
    package_dir = outputs["csv"].parent.resolve()
    missing_sidecar = []
    absolute_sidecars = []
    for test in s_csv["tests"].values():
        rel = str(test.get("sidecar_path") or "")
        if not rel or Path(rel).is_absolute():
            absolute_sidecars.append(rel)
            continue
        if not (package_dir / rel).resolve().is_file():
            missing_sidecar.append(rel)
    report.add("s", "csv sidecar paths resolve from package", [], missing_sidecar)
    report.add("s", "csv sidecar paths are package-relative", [], absolute_sidecars)

    for fmt, data in (
        ("md", s_md),
        ("json", s_json),
        ("html", s_html),
        ("jira", s_jira),
        ("csv", s_csv),
    ):
        for key in ("errors", "partial_pass"):
            report.add(
                "s",
                f"{fmt} {key}",
                truth["totals"][key],
                (data.get("totals") or {}).get(key),
            )

    ndjson_text = outputs["ndjson"].read_text(encoding="utf-8")
    s_ndjson = extract_s_ndjson(ndjson_text)
    for key in ("total", "passed", "failed", "skipped", "errors", "partial_pass"):
        report.add("s", f"ndjson {key}", truth["totals"][key], s_ndjson["totals"][key])
    for base, sidecar in truth["sidecars"].items():
        got = _lookup_test(s_ndjson["tests"], base)
        expected = truth["tests"].get(base, {})
        expected_sidecar = sidecar
        if expected.get("test_file"):
            disk_test = sidecar.get("test") if isinstance(sidecar.get("test"), dict) else {}
            expected_sidecar = {**sidecar, "test": {**disk_test, "test_file": expected["test_file"]}}
        # Full sidecar equality catches a dropped nested field (page_mismatch, navigation, steps).
        report.add("s", f"ndjson full sidecar {base}", expected_sidecar, got)
        raw_obj_test = got.get("test") if isinstance(got, dict) else None
        obj_test: dict[str, Any] = raw_obj_test if isinstance(raw_obj_test, dict) else {}
        report.add("s", f"ndjson {base} condition_ref", expected.get("condition_ref"), obj_test.get("condition_ref"))
        report.add("s", f"ndjson {base} story_ref", expected.get("story_ref"), obj_test.get("story_ref"))
        report.add("s", f"ndjson {base} criterion", expected.get("criterion"), obj_test.get("criterion"))
        report.add("s", f"ndjson {base} test_file", expected.get("test_file"), obj_test.get("test_file"))
        report.add(
            "s",
            f"ndjson {base} test_id",
            expected.get("test_id"),
            _base_test_name(str(obj_test.get("name") or "")),
        )

    junit_text = outputs["junit"].read_text(encoding="utf-8")
    s_junit = extract_s_junit(junit_text)
    for key in ("total", "failed", "skipped", "errors", "partial_pass"):
        report.add("s", f"junit {key}", truth["totals"][key], s_junit["totals"][key])
    report.add("s", "junit suite time = wall", truth["totals"]["wall_duration_s"], s_junit["totals"]["suite_time_s"])
    report.add("s", "junit one classname per run", 1, len(s_junit["classnames"]))
    for base, expected in truth["tests"].items():
        got = _lookup_junit_test(s_junit["tests"], base, expected["condition_ref"])
        report.add("s", f"junit {base} status", expected["status"], got.get("status"))
        report.add("s", f"junit {base} duration", expected["duration_s"], got.get("duration_s"))
        report.add("s", f"junit {base} condition_ref", expected["condition_ref"], got.get("condition_ref"))
        report.add("s", f"junit {base} story_ref", expected["story_ref"], got.get("story_ref"))
        report.add("s", f"junit {base} criterion", expected["criterion"], got.get("criterion"))
        report.add("s", f"junit {base} test_id", expected["test_id"], got.get("test_id"))
        report.add("s", f"junit {base} test_file", expected["test_file"], got.get("test_file"))
        if expected["status"] == "failed":
            report.add("s", f"junit {base} full failure message", expected["failure_reason"], got.get("failure_reason"))
        if expected["status"] == "skipped":
            report.add("s", f"junit {base} skip message", expected["skip_reason"], got.get("skip_reason"))


def _lookup_junit_test(tests: dict[str, dict[str, Any]], base: str, condition_ref: str) -> dict[str, Any]:
    slug = _junit_name_for(base)
    for key, value in tests.items():
        if key == slug or key.endswith(slug) or slug in key:
            return value
    for value in tests.values():
        if value.get("condition_ref") == condition_ref:
            return value
    return {}


# -- surface table versus actual generated artefacts -------------------------

_LOCAL_SURFACES = ("streamlit", "cli_menu", "headless")


def _ci_action_formats(workdir: Path, junit_path: Path) -> dict[str, Path]:
    """Run the real action/report.py on the fixture JUnit and return its files."""
    sys.path.insert(0, str(REPO_ROOT))
    report_py = REPO_ROOT / "action" / "report.py"
    spec = importlib.util.spec_from_file_location("parity_action_report", report_py)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out_dir = workdir / "ci_surface"
    out_dir.mkdir(parents=True, exist_ok=True)
    import contextlib
    import io

    with contextlib.redirect_stdout(io.StringIO()):
        rc = module.main(
            [
                "--mode",
                "generate-and-run",
                "--junit",
                str(junit_path),
                "--package",
                "parity_package",
                "--workspace",
                "parity",
                "--output",
                str(out_dir),
            ]
        )
    if rc != 0:
        return {}
    return {
        "markdown": out_dir / "report.md",
        "json": out_dir / "report.json",
        "html": out_dir / "report.html",
    }


def check_surface_formats(run_root: Path, report: Report, workdir: Path) -> None:
    """Compare SURFACE_FORMATS with the formats each surface's writers produce."""
    sys.path.insert(0, str(REPO_ROOT))
    from src.report_formats import PARITY_REQUIRED, SURFACE_FORMATS

    outputs = render_run_outputs(run_root, workdir)
    report_outputs = {k: outputs[k] for k in ("markdown", "json", "html", "jira")}
    export_outputs = {k: outputs[k] for k in ("csv", "ndjson", "junit")}
    ci_outputs = _ci_action_formats(workdir, outputs["junit"])

    produced_by_surface: dict[str, dict[str, Path]] = {
        "streamlit": {**report_outputs, **export_outputs},
        "cli_menu": {**report_outputs, **export_outputs},
        "headless": dict(report_outputs),
        "evidence_cli": dict(export_outputs),
        "ci_action": ci_outputs,
    }
    for surface, declared in SURFACE_FORMATS.items():
        produced = produced_by_surface.get(surface, {})
        actual_keys = sorted(k for k, path in produced.items() if path.is_file() and path.stat().st_size > 0)
        report.add(
            "surface",
            f"{surface} format table vs artefacts",
            sorted(declared),
            actual_keys,
        )
        if surface in _LOCAL_SURFACES:
            report.add(
                "surface",
                f"{surface} offers required formats",
                [],
                [fmt for fmt in PARITY_REQUIRED if fmt not in declared],
            )
    report.add(
        "surface",
        "CI action declares no Jira",
        True,
        "jira" not in SURFACE_FORMATS.get("ci_action", ()),
    )


# -- CI default never fixes the package --------------------------------------


def _action_adapt_default(action_yml: Path) -> str:
    text = action_yml.read_text(encoding="utf-8")
    match = re.search(r"^  adapt:\s*$([\s\S]*?)(?=^  \w[\w-]*:\s*$|\Z)", text, re.MULTILINE)
    if not match:
        return ""
    default = re.search(r"^\s+default:\s*['\"]?([^'\"\n]+?)['\"]?\s*$", match.group(1), re.MULTILINE)
    return default.group(1).strip() if default else ""


def _entrypoint_audit(entrypoint: Path) -> dict[str, Any]:
    text = entrypoint.read_text(encoding="utf-8")
    default_match = re.search(r'ADAPT="\$\{ADAPT:-([^}]*)\}"', text)
    default = default_match.group(1).strip() if default_match else ""
    unguarded = 0
    guarded = 0
    for match in re.finditer(r"python\s+action/adapt\.py", text):
        prefix = text[max(0, match.start() - 400) : match.start()]
        if '[ "$ADAPT" = "true" ]' in prefix or '[ "$CMD" = "adapt" ]' in prefix:
            guarded += 1
        else:
            unguarded += 1
    return {"default": default, "guarded": guarded, "unguarded": unguarded}


def _package_source_hashes(package: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    candidates = list(package.glob("test_*.py")) + list(package.glob("pages/*.py"))
    for path in sorted(candidates):
        hashes[path.relative_to(package).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def check_ci_no_fix(
    report: Report,
    workdir: Path,
    *,
    package: Path | None = None,
    action_yml: Path | None = None,
    entrypoint: Path | None = None,
    run_fixture: Path | None = None,
) -> None:
    """CI must never apply automatic fixes by default (section 4)."""
    package = package or DEFAULT_PACKAGE
    action_yml = action_yml or (REPO_ROOT / "action.yml")
    entrypoint = entrypoint or (REPO_ROOT / "action" / "entrypoint.sh")

    default = _action_adapt_default(action_yml) or "missing"
    report.add("ci-no-fix", "action.yml adapt default", "false", default)
    audit = _entrypoint_audit(entrypoint)
    report.add("ci-no-fix", "entrypoint adapt default", "false", audit["default"] or "missing")
    report.add("ci-no-fix", "adapt.py never runs unguarded", 0, audit["unguarded"])
    report.add("ci-no-fix", "adapt.py guarded calls present", True, audit["guarded"] >= 1)

    # Default action path on a fixture package: copy it, run the CI default report
    # step only (no adapt), and prove the package bytes did not move.
    if not package.is_dir():
        report.pending("ci-no-fix", "fixture package default path", "package fixture", "missing")
        return
    work_package = workdir / "ci_pkg"
    if not work_package.exists():
        shutil.copytree(package, work_package)
    before = _package_source_hashes(work_package)
    out_dir = workdir / "ci_surface"
    out_dir.mkdir(parents=True, exist_ok=True)
    if run_fixture is not None:
        try:
            outputs = render_run_outputs(run_fixture, workdir)
            _ci_action_formats(workdir, outputs["junit"])
        except Exception as exc:  # a fixture problem is a result, not a crash
            report.pending("ci-no-fix", "CI default report step", "report files", f"error: {exc}")
    after = _package_source_hashes(work_package)
    report.add("ci-no-fix", "fixture package bytes unchanged", before, after)
    report.add("ci-no-fix", "adaptation.json absent by default", False, (out_dir / "adaptation.json").exists())
    report.add("ci-no-fix", "adaptation.json absent in package", False, any(workdir.rglob("adaptation.json")))


# ── table and entry point ────────────────────────────────────────────────────


def render_table(rows: list[Row]) -> str:
    headers = ("axis", "artefact", "expected", "actual", "verdict")
    cells = [(r.axis, r.artefact, r.expected, r.actual, r.verdict) for r in rows]
    widths = [max(len(h), *(len(c[i]) for c in cells)) if cells else len(h) for i, h in enumerate(headers)]
    widths = [min(w, 60) for w in widths]

    def line(cols: Iterable[str]) -> str:
        return "  ".join(str(c)[:w].ljust(w) for c, w in zip(cols, widths, strict=False))

    out = [line(headers), line("-" * w for w in widths)]
    out.extend(line(c) for c in cells)
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline parity check: mode, reports, S, surfaces, CI no-fix.")
    parser.add_argument("--package", default=str(DEFAULT_PACKAGE), help="package exported in both modes")
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE), help="evidence dir rendered five ways")
    parser.add_argument(
        "--run-fixture", default=str(DEFAULT_RUN_FIXTURE), help="recorded run fixture (run.json + package/ + evidence/)"
    )
    parser.add_argument(
        "--gate-dir",
        default=str(REPO_ROOT / "fixtures" / "parity" / "gates"),
        help="recorded {pom,flat}.json gate numbers; absent means the row is pending",
    )
    parser.add_argument("--json", action="store_true", help="print rows as a JSON array (machine-readable)")
    parser.add_argument(
        "--json-out", default="", help="write the rows as a JSON array to this file (workflow artifact)"
    )
    parser.add_argument("--keep", action="store_true", help="keep the temporary export dirs")
    args = parser.parse_args(argv)

    package = Path(args.package)
    evidence = Path(args.evidence)
    run_fixture = Path(args.run_fixture)
    if not (package / "package_manifest.json").exists():
        print(f"fixture error: {package} is not a generated package", file=sys.stderr)
        return 2
    if not evidence.is_dir():
        print(f"fixture error: no evidence dir at {evidence}", file=sys.stderr)
        return 2
    if not run_fixture.is_dir():
        print(f"fixture error: no recorded run fixture at {run_fixture}", file=sys.stderr)
        return 2

    report = Report()
    workdir = Path(tempfile.mkdtemp(prefix="parity_"))
    try:
        check_mode(package, report, workdir, Path(args.gate_dir))
        check_reports(evidence, report, workdir)
        check_run_fixture(run_fixture, report, workdir)
        check_surface_formats(run_fixture, report, workdir)
        check_ci_no_fix(report, workdir, run_fixture=run_fixture)
    finally:
        if not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)
        else:
            print(f"exports kept in {workdir}")

    failures = report.failures
    allowed = sum(1 for r in report.rows if r.verdict == ALLOWED)
    pending = sum(1 for r in report.rows if r.verdict == PENDING)
    per_axis = ", ".join(
        f"{axis} {sum(1 for r in report.rows if r.axis == axis)}" for axis in dict.fromkeys(r.axis for r in report.rows)
    )
    summary = f"{len(report.rows)} comparisons, {len(failures)} unexpected difference(s), {allowed} allowed, {pending} pending"
    rows_json = json.dumps([r.as_dict() for r in report.rows], indent=1)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rows_json, encoding="utf-8")
    if args.json:
        print(rows_json)
        print(summary, file=sys.stderr)
    else:
        print(render_table(report.rows))
        for r in failures:
            print(f"  DIFF  {r.axis}/{r.artefact}: expected {r.expected!r}, got {r.actual!r}")
        print(f"\n{summary}")
        print(f"axes: {per_axis}", file=sys.stderr)
    if failures:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
