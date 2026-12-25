#!/usr/bin/env python3
"""CI report core (Phase 7a) — JUnit -> summary + repair-candidate marking.

Parses the raw pytest ``junit.xml`` (and optionally the AI-028 evidence
JUnit), computes pass/fail/skip counts, marks LocatorNotFound-class failures
as **repair candidates** (spec §8/7a: marking only, no adaptation execution —
that lands in 7b), and writes ``report.json`` + ``report.md`` + ``report.html``.

j-0452 (parity CI surface): the CI run now goes through the product's
``PipelineRunService``, so the package's own ``report_local.json`` / sidecars /
``report.html`` carry the full product facts (run id, criterion, verdict, skip
and failure reasons). This module reads those facts when the package is
available and emits the same S facts in the CI report files:
``report.json`` / ``report.md`` / ``report.html`` carry every test's status,
duration, reason, criterion, verdict and the run id; the HTML is the product
package's own refreshed report when it matches this run, otherwise rendered
from the same per-test rows. CI-only additions (PR-comment header, repair
candidate / artwork) stay in ``report.md`` and are recorded in ``docs/parity.md``.

Usage::

    python action/report.py --mode run-existing --junit junit.xml --output <dir>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

SCHEMA_VERSION = "1.0"

# Locator-class failure signatures — mechanical, often environment churn in
# shared environments; exactly the class the 7b verified-adaptation engine
# is allowed to patch (spec §9.6: assertion failures always surface).
_REPAIR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"strict mode violation", re.IGNORECASE),
    re.compile(r"locator.*\bnot found\b", re.IGNORECASE),
    re.compile(r"waiting for locator", re.IGNORECASE),
    re.compile(r"timeout\s+\d+\s*ms exceeded", re.IGNORECASE),
    re.compile(r"unable to (find|locate|resolve)", re.IGNORECASE),
)


class JunitStats(TypedDict):
    """Parsed pytest junit.xml — counts, cases and failure records."""

    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    duration_s: float
    failed_tests: list[dict[str, Any]]
    repair_candidates: list[dict[str, Any]]
    cases: list[dict[str, Any]]


def is_repair_candidate(message: str) -> bool:
    """Public repair-candidate classifier — shared with the adapt engine (7b)."""
    return any(p.search(message) for p in _REPAIR_PATTERNS)


# Backwards-compatible alias (7a callers).
_is_repair_candidate = is_repair_candidate


def _parse_junit(path: Path) -> JunitStats:
    """Extract suite counts + every testcase from a pytest junit.xml."""
    tree = ET.parse(path)
    root = tree.getroot()

    suites: list[ET.Element]
    if root.tag == "testsuites":
        suites = list(root)
    else:
        suites = [root]

    total = failures = errors = skipped = 0
    duration_s = 0.0
    failed_tests: list[dict[str, Any]] = []
    repair_candidates: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []

    for suite in suites:
        total += int(suite.get("tests", 0) or 0)
        failures += int(suite.get("failures", 0) or 0)
        errors += int(suite.get("errors", 0) or 0)
        skipped += int(suite.get("skipped", 0) or 0)
        try:
            duration_s += float(suite.get("time", 0.0) or 0.0)
        except ValueError:
            pass
        for case in suite.iter("testcase"):
            name = case.get("name", "unknown")
            classname = case.get("classname", "")
            try:
                case_duration = float(case.get("time", 0.0) or 0.0)
            except ValueError:
                case_duration = 0.0
            failure = case.find("failure")
            error = case.find("error")
            skipped_elem = case.find("skipped")
            if failure is not None:
                message = failure.get("message", "") or (failure.text or "").strip()
                status = "failed"
                reason = message
                record = {"test": name, "classname": classname, "message": message}
                failed_tests.append(record)
                if is_repair_candidate(message):
                    repair_candidates.append(record)
            elif error is not None:
                message = error.get("message", "") or (error.text or "").strip()
                status = "error"
                reason = message
            elif skipped_elem is not None:
                message = skipped_elem.get("message", "") or (skipped_elem.text or "").strip()
                status = "skipped"
                reason = message
            else:
                status = "passed"
                reason = ""
            cases.append(
                {
                    "test": name,
                    "name": name,
                    "classname": classname,
                    "status": status,
                    "duration": round(case_duration, 3),
                    "reason": reason,
                }
            )

    passed = total - failures - errors - skipped
    return JunitStats(
        total=total,
        passed=max(passed, 0),
        failed=failures,
        errors=errors,
        skipped=skipped,
        duration_s=round(duration_s, 2),
        failed_tests=failed_tests,
        repair_candidates=repair_candidates,
        cases=cases,
    )


# ---------------------------------------------------------------------------
# Product facts (package report + sidecars), read when the package is present
# ---------------------------------------------------------------------------


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _ensure_repo_on_path() -> None:
    root = str(_repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)


def _package_dir(raw: str) -> Path | None:
    if not raw:
        return None
    path = Path(raw)
    if path.is_file():
        path = path.parent
    try:
        path = path.resolve()
    except OSError:
        pass
    return path if path.is_dir() else None


def _normalise_name(value: str) -> str:
    return str(value or "").split("[", 1)[0]


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _load_product_facts(package_dir: Path | None) -> dict[str, Any]:
    """Load the refreshed product report, sidecars and run id for *package_dir*."""
    facts: dict[str, Any] = {
        "payload": {},
        "rows": [],
        "sidecars": {},
        "run_id": "",
        "summary": {},
        "html_path": None,
    }
    if package_dir is None:
        return facts

    payload = _load_json(package_dir / "report_local.json")
    facts["payload"] = payload
    rows = payload.get("coverage") or payload.get("results") or []
    facts["rows"] = [row for row in rows if isinstance(row, dict)]
    summary = payload.get("summary")
    facts["summary"] = summary if isinstance(summary, dict) else {}
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        run_file = package_dir.parent / "run.json"
        if run_file.is_file():
            run_id = str(_load_json(run_file).get("run_id") or "")
    if not run_id:
        try:
            _ensure_repo_on_path()
            from src.paths import run_id_for_package

            run_id = run_id_for_package(package_dir) or ""
        except Exception:
            run_id = ""
    facts["run_id"] = run_id

    html_path = package_dir / "report.html"
    if html_path.is_file():
        facts["html_path"] = html_path

    evidence_dir = package_dir / "evidence"
    try:
        _ensure_repo_on_path()
        from src.paths import evidence_dir_for_package

        evidence_dir = evidence_dir_for_package(package_dir)
    except Exception:
        if not evidence_dir.is_dir() and (package_dir.parent / "evidence").is_dir():
            evidence_dir = package_dir.parent / "evidence"
    if evidence_dir.is_dir():
        sidecars: dict[str, dict[str, Any]] = {}
        for path in sorted(evidence_dir.glob("*.evidence.json")):
            data = _load_json(path)
            raw_test = data.get("test")
            test: dict[str, Any] = raw_test if isinstance(raw_test, dict) else {}
            name = str(test.get("name") or path.name.replace(".evidence.json", ""))
            sidecars[_normalise_name(name)] = data
        facts["sidecars"] = sidecars
    return facts


def _verdict_text(value: Any, status: str) -> str:
    if isinstance(value, dict):
        return str(value.get("label") or value.get("status") or status)
    if value:
        return str(value)
    return status


def _build_results(stats: JunitStats, product: dict[str, Any]) -> list[dict[str, Any]]:
    """One canonical row per executed test: JUnit outcome + product facts."""
    product_rows: dict[str, dict[str, Any]] = {}
    for row in product.get("rows", []) or []:
        for key in ("test_id", "test", "name", "test_name", "tc_id"):
            raw = row.get(key)
            if raw:
                product_rows.setdefault(str(raw), row)
                product_rows.setdefault(_normalise_name(str(raw)), row)
    sidecars: dict[str, dict[str, Any]] = product.get("sidecars", {}) or {}

    results: list[dict[str, Any]] = []
    for case in stats.get("cases", []) or []:
        name = str(case.get("name") or case.get("test") or "unknown")
        base = _normalise_name(name)
        row = product_rows.get(name) or product_rows.get(base) or {}
        sidecar = sidecars.get(base) or sidecars.get(name) or {}
        raw_test_block = sidecar.get("test")
        test_block: dict[str, Any] = raw_test_block if isinstance(raw_test_block, dict) else {}
        raw_page_block = sidecar.get("page")
        page_block: dict[str, Any] = raw_page_block if isinstance(raw_page_block, dict) else {}
        status = str(case.get("status") or "unknown")
        failure_reason = ""
        skip_reason = ""
        if status == "skipped":
            skip_reason = str(
                row.get("skip_reason")
                or case.get("reason")
                or test_block.get("skip_reason")
                or row.get("run_result")
                or (row.get("verification") or {}).get("reason", "")
                or ""
            )
        elif status in ("failed", "error"):
            failure_reason = str(
                row.get("reason")
                or row.get("failure_reason")
                or row.get("failure_note")
                or row.get("error_message")
                or row.get("run_result")
                or case.get("reason")
                or (test_block.get("verdict") or {}).get("reason", "")
                or (test_block.get("verification") or {}).get("reason", "")
                or ""
            )
        reason = skip_reason if status == "skipped" else failure_reason
        verdict_raw = row.get("verdict")
        if verdict_raw is None:
            verdict_raw = test_block.get("verdict")
        if status in ("failed", "error") and str(_verdict_text(verdict_raw, status)).startswith("verified"):
            verdict_raw = "failed - not verified"
        verdict_text = _verdict_text(verdict_raw, status)
        raw_verification = row.get("verification")
        verification: dict[str, Any] = dict(raw_verification) if isinstance(raw_verification, dict) else {}
        if not verification:
            verification = {
                "status": status,
                "label": verdict_text,
                "checked": "",
                "reason": reason,
            }
        criterion = str(row.get("criterion") or test_block.get("criterion") or row.get("test_name") or "")
        duration = row.get("duration")
        if duration is None:
            duration = case.get("duration", 0.0)
        try:
            duration_value = round(float(duration), 3)
        except TypeError, ValueError:
            duration_value = round(float(case.get("duration", 0.0) or 0.0), 3)
        results.append(
            {
                "test": name,
                "name": name,
                "test_name": str(
                    row.get("test_name")
                    or row.get("tc_id")
                    or row.get("condition_ref")
                    or test_block.get("test_name")
                    or ""
                ),
                "test_id": str(row.get("test_id") or name),
                "test_file": str(row.get("test_file") or ""),
                "condition_ref": str(
                    row.get("condition_ref") or row.get("tc_id") or test_block.get("condition_ref") or ""
                ),
                "criterion": criterion,
                "story_ref": str(row.get("story_ref") or test_block.get("story_ref") or ""),
                "status": status,
                "duration": duration_value,
                "reason": reason,
                "failure_reason": failure_reason,
                "skip_reason": skip_reason,
                "verdict": verdict_text,
                "verification": verification,
                "page_url": str(row.get("page_url") or page_block.get("url") or ""),
            }
        )
    return results


def _enrich_failed_records(stats: JunitStats, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_base = {_normalise_name(r["test"]): r for r in results}
    enriched: list[dict[str, Any]] = []
    for record in stats.get("failed_tests", []) or []:
        entry = dict(record)
        row = by_base.get(_normalise_name(str(entry.get("test", ""))))
        if row is not None:
            entry.setdefault("status", row["status"])
            entry.setdefault("reason", row["reason"])
            entry.setdefault("criterion", row["criterion"])
            entry.setdefault("verdict", row["verdict"])
            entry.setdefault("condition_ref", row["condition_ref"])
            entry.setdefault("story_ref", row["story_ref"])
            entry.setdefault("page_url", row["page_url"])
        enriched.append(entry)
    return enriched


def _enrich_repair_records(stats: JunitStats, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_base = {_normalise_name(r["test"]): r for r in results}
    enriched: list[dict[str, Any]] = []
    for record in stats.get("repair_candidates", []) or []:
        entry = dict(record)
        row = by_base.get(_normalise_name(str(entry.get("test", ""))))
        if row is not None:
            entry.setdefault("status", row["status"])
            entry.setdefault("reason", row["reason"])
            entry.setdefault("criterion", row["criterion"])
            entry.setdefault("verdict", row["verdict"])
            entry.setdefault("condition_ref", row["condition_ref"])
            entry.setdefault("story_ref", row["story_ref"])
        enriched.append(entry)
    return enriched


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def _render_markdown(report: dict[str, object]) -> str:
    tests: dict[str, object] = report["tests"]  # type: ignore[assignment]
    failed = tests["failed"]
    errors = tests["errors"]
    skipped = tests["skipped"]
    candidates: list[dict[str, Any]] = report["repair_candidates"]  # type: ignore[assignment]
    failed_tests: list[dict[str, Any]] = report["failed_tests"]  # type: ignore[assignment]
    results: list[dict[str, Any]] = report.get("results") or []  # type: ignore[assignment]

    site = report.get("url") or "—"
    model = report.get("model") or "—"
    partial_pass = int(str(tests.get("partial_pass") or 0))
    partial_segment = f" \u00b7 {partial_pass} partial pass" if partial_pass else ""
    lines = [
        "## 🤖 AI Test Generator — results",
        "",
        f"**Mode:** {report['mode']} · **Site:** {site} · **Model:** {model}",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Tests | {tests['total']} ({tests['passed']} passed · {failed} failed · "
        f"{errors} errors{partial_segment} \u00b7 {skipped} skipped) |",
        f"| Duration | {tests['duration_s']}s |",
        "",
    ]
    if report.get("run_id"):
        lines.append(f"**Run:** `{report['run_id']}`")
        lines.append("")
    if report.get("conditions"):
        lines.append(f"| Conditions | {report['conditions']} |")
    if report.get("resolved_placeholders"):
        lines.append(f"| Resolved placeholders | {report['resolved_placeholders']} |")
    if report.get("conditions") or report.get("resolved_placeholders"):
        lines.append("")
    flaky_block = str(report.get("flaky") or "")
    if flaky_block:
        lines.append(flaky_block)
        lines.append("")
    if results:
        lines.append("**Per-test results:**")
        for row in results:
            parts = [f"`{row.get('test', 'unknown')}` — {row.get('status', 'unknown')}"]
            try:
                duration_value = float(row.get("duration") or 0.0)
            except TypeError, ValueError:
                duration_value = 0.0
            parts.append(f"duration: {duration_value:.3f}s")
            test_id = str(row.get("test_id") or row.get("test") or "").strip()
            if test_id:
                parts.append(f"test id: {test_id}")
            test_file = str(row.get("test_file") or "").strip()
            if test_file:
                parts.append(f"test file: {test_file}")
            condition_ref = str(row.get("condition_ref") or "").strip()
            if condition_ref:
                parts.append(f"condition ref: {condition_ref}")
            story_ref = str(row.get("story_ref") or "").strip()
            if story_ref:
                parts.append(f"story ref: {story_ref}")
            if row.get("criterion"):
                parts.append(f"criterion: {row['criterion']}")
            if row.get("verdict"):
                parts.append(f"verdict: {row['verdict']}")
            if row.get("skip_reason"):
                parts.append(f"skip reason: {row['skip_reason']}")
            if row.get("failure_reason"):
                parts.append(f"reason: {row['failure_reason']}")
            lines.append("- " + " · ".join(parts))
        lines.append("")
    if failed_tests:
        lines.append("**Failed tests:**")
        for ft in failed_tests[:10]:
            lines.append(f"- `{ft['test']}` — {ft['message']}")
        lines.append("")
    if candidates:
        lines.append(
            "**Repair candidates** (offered, never auto-applied): "
            f"{len(candidates)} failure(s) are locator-class — mechanical, often environment "
            "churn in shared environments. Interactive repair is available in the tool. "
            "One line to act: reply `/adapt` (verified re-run) or `/ignore` (render the exact "
            ".ai-test-ignore.yml entry, reason required, for you to commit). An ignore is a "
            "record for review, not a mute: matching against failures is not implemented, so "
            "the failure still fails this run."
        )
        for ft in candidates[:10]:
            lines.append(f"- `{ft['test']}` — {ft['message']}")
        lines.append("")
    else:
        lines.append("**Repair candidates:** none.")
        lines.append("")
    return "\n".join(lines)


def _coverage_rows_for_html(report: dict[str, object]) -> list[dict[str, Any]]:
    """Every test as a coverage row for the product's HTML writer (all statuses)."""
    rows: list[dict[str, Any]] = []
    results = report.get("results") or []
    if isinstance(results, list) and results:
        for row in results:
            if not isinstance(row, dict):
                continue
            status = str(row.get("status") or "unknown")
            verification = row.get("verification")
            if not isinstance(verification, dict) or not verification:
                verification = {
                    "status": status,
                    "label": str(row.get("verdict") or status),
                    "checked": "",
                    "reason": str(row.get("failure_reason") or row.get("skip_reason") or row.get("reason") or ""),
                }
            rows.append(
                {
                    "test_name": str(
                        row.get("test_name")
                        or row.get("tc_id")
                        or row.get("condition_ref")
                        or row.get("test")
                        or row.get("name")
                        or "unknown"
                    ),
                    "test_id": str(row.get("test_id") or row.get("name") or row.get("test") or ""),
                    "test_file": str(row.get("test_file") or ""),
                    "condition_ref": str(row.get("condition_ref") or ""),
                    "story_ref": str(row.get("story_ref") or ""),
                    "status": status,
                    "duration": float(row.get("duration") or 0.0),
                    "screenshots": [],
                    "error_message": str(row.get("failure_reason") or row.get("reason") or ""),
                    "skip_reason": str(row.get("skip_reason") or ""),
                    "page_url": str(row.get("page_url") or ""),
                    "criterion": str(row.get("criterion") or ""),
                    "verification": verification,
                }
            )
        return rows
    raw_failures = report.get("failed_tests")
    failures: list[dict[str, Any]] = (
        [row for row in raw_failures if isinstance(row, dict)] if isinstance(raw_failures, list) else []
    )
    for failure in failures:
        rows.append(
            {
                "test_name": str(failure.get("test") or "unknown"),
                "status": "failed",
                "duration": 0.0,
                "screenshots": [],
                "error_message": str(failure.get("message") or ""),
            }
        )
    return rows


def _report_totals(report: dict[str, object]) -> tuple[int, int, int, int, int, int, int]:
    """(passed, failed, errors, partial_pass, pending, skipped, unknown) for HTML."""
    raw_tests = report.get("tests") or {}
    tests: dict[str, object] = raw_tests if isinstance(raw_tests, dict) else {}
    raw_summary = report.get("summary") or {}
    summary: dict[str, object] = raw_summary if isinstance(raw_summary, dict) else {}
    passed = int(tests.get("passed") or 0)  # type: ignore[call-overload]
    failed = int(tests.get("failed") or 0)  # type: ignore[call-overload]
    errors = int(tests.get("errors") or 0)  # type: ignore[call-overload]
    partial_pass = int(tests.get("partial_pass") or 0)  # type: ignore[call-overload]
    pending = int(summary.get("pending") or 0)  # type: ignore[call-overload]
    skipped = int(tests.get("skipped") or 0)  # type: ignore[call-overload]
    unknown = int(summary.get("unknown") or 0)  # type: ignore[call-overload]
    return passed, failed, errors, partial_pass, pending, skipped, unknown


def _report_title(report: dict[str, object]) -> str:
    """A display title for the HTML report - never an absolute filesystem path."""
    raw_package = str(report.get("package") or "").strip()
    if raw_package:
        try:
            name = Path(raw_package).name
        except OSError, ValueError:
            name = ""
        if name and name not in (".", ".."):
            return name
    story = str(report.get("story") or "").strip()
    if story:
        return story.splitlines()[0][:120]
    return str(report.get("mode") or "CI run")


def render_report_html(report: dict[str, object]) -> str:
    """Render the report as self-contained HTML with the product's own writer."""
    _ensure_repo_on_path()
    from src.report_formatters import generate_html_report

    title = _report_title(report)
    run_id = str(report.get("run_id") or "").strip()
    return generate_html_report(
        _coverage_rows_for_html(report),
        title=title,
        totals=_report_totals(report),
        run_id=run_id,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report",
        description="JUnit -> summary + repair-candidate marking (Phase 7a report core).",
    )
    parser.add_argument("--mode", required=True, help="Action mode (generate-only | run-existing)")
    parser.add_argument("--junit", required=True, help="Raw pytest junit.xml path")
    parser.add_argument("--evidence-junit", default="", help="AI-028 evidence junit.xml path (optional)")
    parser.add_argument("--package", default="", help="Package path as given by the caller")
    parser.add_argument("--workspace", default="", help="AI-029 workspace name")
    parser.add_argument("--url", default="", help="Target site URL (context only)")
    parser.add_argument("--story", default="", help="Story ref (context only)")
    parser.add_argument("--model", default="", help="Model name (comment context)")
    parser.add_argument("--provider", default="", help="LLM provider (comment context)")
    parser.add_argument("--run-id", default="", help="Run id (falls back to the package report/run.json)")
    parser.add_argument(
        "--flaky",
        default="",
        help="Flaky marker block text (7b; empty = none) or path to a file containing it",
    )
    parser.add_argument("--output", required=True, help="Output directory (report.json + report.md)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    junit_path = Path(args.junit)
    if not junit_path.exists():
        print(f"ERROR: junit file not found: {junit_path}", file=sys.stderr)
        return 2

    stats = _parse_junit(junit_path)
    package_dir = _package_dir(args.package)
    product = _load_product_facts(package_dir)
    results = _build_results(stats, product)
    run_id = str(args.run_id or product.get("run_id") or "")
    flaky_block = ""
    if args.flaky:
        flaky_path = Path(args.flaky)
        flaky_block = flaky_path.read_text(encoding="utf-8") if flaky_path.exists() else args.flaky

    # One duration convention with the product: when the package's refreshed
    # product report is present, use its pytest wall-clock summary value (the
    # same number in report_local.json/md); the JUnit suite time is only the
    # fallback when there is no product package to read.
    duration_s = stats["duration_s"]
    product_summary = product.get("summary") or {}
    product_payload = product.get("payload") or {}
    product_duration = product_summary.get("duration_s") if isinstance(product_summary, dict) else None
    if not isinstance(product_duration, (int, float)) and isinstance(product_payload, dict):
        product_duration = product_payload.get("duration_s")
    if isinstance(product_duration, (int, float)):
        duration_s = round(float(product_duration), 3)
    partial_pass_count = sum(1 for row in results if row.get("status") == "partial_pass")
    counts = {
        "total": stats["total"],
        "passed": stats["passed"],
        "failed": stats["failed"],
        "errors": stats["errors"],
        "partial_pass": partial_pass_count,
        "skipped": stats["skipped"],
        "duration_s": duration_s,
    }
    summary = {
        **counts,
        "pending": 0,
        "unknown": sum(
            1 for row in results if row.get("status") not in ("passed", "failed", "skipped", "error", "partial_pass")
        ),
    }
    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": args.mode,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "package": args.package,
        "workspace": args.workspace,
        "url": args.url,
        "story": args.story,
        "model": args.model,
        "provider": args.provider,
        "flaky": flaky_block.strip(),
        "junit": str(junit_path.resolve()),
        "evidence_junit": str(Path(args.evidence_junit).resolve()) if args.evidence_junit else "",
        "tests": counts,
        "summary": summary,
        "results": results,
        "skipped_tests": [row for row in results if row.get("status") == "skipped"],
        "failed_tests": _enrich_failed_records(stats, results),
        "repair_candidates": _enrich_repair_records(stats, results),
    }

    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(_render_markdown(report), encoding="utf-8")
    # j-0452: one story. When the package's own refreshed report.html matches
    # this run (same total), CI emits that same product report; otherwise the
    # HTML is rendered from the same canonical per-test rows.
    product_html = product.get("html_path")
    product_rows = product.get("rows") or []
    product_total = len(product_rows)
    if (
        product_html is not None
        and Path(product_html).is_file()
        and (product_total == 0 or product_total == stats["total"])
    ):
        (out_dir / "report.html").write_text(Path(product_html).read_text(encoding="utf-8"), encoding="utf-8")
    else:
        (out_dir / "report.html").write_text(render_report_html(report), encoding="utf-8")
    print(
        f"report: {stats['total']} tests, {stats['failed']} failed, {stats['skipped']} skipped, "
        f"{len(stats['repair_candidates'])} repair candidate(s) -> {out_dir}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
