"""Standard report format renderers.

Each function takes a list[dict] (produced by ``build_report_dicts``) and returns
a string in the corresponding format (local markdown, Jira markdown, or HTML).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from src.evidence_image import EMBED_PREVIEW_MAX_WIDTH, embed_preview_data_uri
from src.evidence_loader import effective_test_status
from src.evidence_report import generate_annotated_screenshot, overlay_counts
from src.heatmap_utils import generate_suite_heatmap, list_evidence_urls
from src.paths import evidence_dir_for_package
from src.report_builder import _status_icon, escape_html, status_counts


def _effective_row_status(test: dict[str, Any]) -> str:
    """Return the honest status for one report row (d-0304/d-0371).

    A row built from a legacy sidecar can say ``skipped`` while its journey
    holds failed steps (or its own ``steps`` list records one). Route the row
    through the shared helper so summary counts, badges and diagnostics agree.
    """
    raw = str(test.get("status") or test.get("run_status") or "unknown")
    steps: list[Any] = []
    own_steps = test.get("steps")
    if isinstance(own_steps, list):
        steps = list(own_steps)
    if not steps:
        journey = test.get("journey")
        if isinstance(journey, dict):
            failed = journey.get("failed_steps") or []
            if isinstance(failed, list) and failed:
                steps = [{"result": {"status": "failed"}} for _ in failed]
    if not steps and raw in ("skipped", "passed") and test.get("failure_note"):
        # A legacy sidecar without a journey block still carried a failed-step note.
        steps = [{"result": {"status": "failed"}}]
    return effective_test_status({"status": raw}, steps)


def _effective_status_counts(coverage: list[dict[str, Any]]) -> dict[str, int]:
    """Disjoint summary counts over the honest status of every row."""
    effective_rows = [
        {**test, "status": _effective_row_status(test)} if isinstance(test, dict) else test for test in coverage
    ]
    return status_counts(effective_rows)


def _effective_status_summary(coverage: list[dict[str, Any]]) -> tuple[int, int, int, int, int]:
    """Legacy 5-tuple over honest row statuses (errors/partials fold into failed)."""
    counts = _effective_status_counts(coverage)
    return (
        counts["passed"],
        counts["failed"] + counts["errors"] + counts["partial_pass"],
        counts["pending"],
        counts["skipped"],
        counts["unknown"],
    )


def _index_sidecars(
    evidence_dir: Path | None,
    allowed_bases: set[str] | None = None,
) -> dict[str, Path]:
    """Map every evidence sidecar of a package to its path, keyed by test name.

    t-2158: ``allowed_bases`` scopes a partial refresh to the current run's test
    names so a stale sidecar from another execution is not shown as its evidence.
    """
    if evidence_dir is None or not evidence_dir.is_dir():
        return {}
    found = {path.stem.replace(".evidence", ""): path for path in sorted(evidence_dir.glob("*.evidence.json"))}
    if allowed_bases is None:
        return found
    return {key: path for key, path in found.items() if key.split("[", 1)[0] in allowed_bases}


def _match_sidecar(row: dict[str, Any], sidecar_index: dict[str, Path]) -> Path | None:
    """Return the evidence sidecar that belongs to one report row.

    A row names its tests in ``expected_locators``; the sidecars are keyed by
    the test name, with the pytest parameterisation suffix (``[chromium]``)
    on one side or the other.
    """
    names: list[str] = []
    test_id = str(row.get("test_id") or "")
    if test_id:
        names.append(test_id)
    expected = row.get("expected_locators") or []
    if isinstance(expected, str):
        names.append(expected)
    else:
        names.extend(str(value) for value in expected)
    for raw in names:
        name = str(raw)
        base = name.split("[", 1)[0]
        if name in sidecar_index:
            return sidecar_index[name]
        if base in sidecar_index:
            return sidecar_index[base]
        for key, path in sidecar_index.items():
            if key.split("[", 1)[0] == base or key.startswith(base):
                return path
    return None


def _overlay_block(row: dict[str, Any], sidecar_index: dict[str, Path]) -> str:
    """Return the annotated evidence overlay for one report row.

    Empty when the row has no evidence sidecar. The block is a disclosure:
    open for a failed test (that is where the reader needs the picture) and
    closed otherwise, so the report stays a document rather than a gallery.
    """
    sidecar_path = _match_sidecar(row, sidecar_index)
    if sidecar_path is None:
        return ""
    try:
        html = generate_annotated_screenshot(
            sidecar_path=sidecar_path,
            title=str(row.get("test_name", "")),
            max_width=EMBED_PREVIEW_MAX_WIDTH,
        )
        frames, markers = overlay_counts(sidecar_path)
    except Exception:
        return ""
    if markers:
        summary = f"Annotated overlay - {markers} step(s) marked on {frames} frame(s)"
    else:
        summary = "Annotated overlay - no element positions were recorded for this test"
    open_attr = " open" if _effective_row_status(row) == "failed" else ""
    return (
        f"                <details{open_attr} style='margin:15px 0;border:1px solid #e0e0e0;border-radius:8px;padding:8px 12px;background:#fff;'>"
        f"                    <summary style='cursor:pointer;font-weight:600;color:#333;'>{escape_html(summary)}</summary>"
        f"                    <div style='margin-top:10px;'>{html}</div>"
        "                </details>"
    )


def _suite_heatmap_lines(
    evidence_dir: Path | None,
    urls: list[str],
    sidecar_paths: list[Path] | None = None,
) -> list[str]:
    """Return the HTML lines for the per-URL suite heatmap section."""
    if evidence_dir is None or not evidence_dir.is_dir() or not urls:
        return []
    lines = [
        "        <h2>Suite Heatmap - Steps on Each Page</h2>",
        "        <p class='timestamp'>This section shows where test steps ran on each page. "
        "It is not a page coverage map. A circle marks an element that a test clicked, filled, or checked. "
        "The number in a circle is how many different tests used that element; its colour is the result. "
        "A page can be reached without a circle. The page block gives the counts of tests that reached it "
        "and direct page opens. Steps that ran after an earlier failure are marked After failure in amber "
        "and are not counted as passed. Every marker sits on the screenshot it was measured on.</p>",
    ]
    for idx, url in enumerate(urls):
        try:
            html = generate_suite_heatmap(
                evidence_dir=evidence_dir,
                page_url=url,
                max_width=EMBED_PREVIEW_MAX_WIDTH,
                sidecar_paths=sidecar_paths,
            )
        except Exception:
            continue
        open_attr = " open" if idx == 0 else ""
        lines.extend(
            [
                f"        <details{open_attr} style='margin:10px 0;border:1px solid #e0e0e0;border-radius:8px;padding:8px 12px;background:#fff;'>",
                f"            <summary style='cursor:pointer;font-weight:600;'>{escape_html(url)}</summary>",
                "            <div style='margin-top:10px;'>",
                html,
                "            </div>",
                "        </details>",
            ]
        )
    return lines


def journey_lines(test: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return the t-1063 journey summary as (step, expected, reached) rows.

    One row per failed step, plus the off-course note as a final row whose
    ``step`` is "Later steps". Empty for a clean test and for an older package
    that carries no journey block, so nothing is invented.
    """
    journey = test.get("journey") or {}
    if not isinstance(journey, dict) or not journey:
        return []
    rows: list[tuple[str, str, str]] = []
    for failure in journey.get("failed_steps") or []:
        if not isinstance(failure, dict):
            continue
        page = failure.get("page") or {}
        expected = str(page.get("expected") or "") if isinstance(page, dict) else ""
        reached = str(page.get("actual") or "") if isinstance(page, dict) else ""
        detail = str(failure.get("error") or "")
        if not expected and detail:
            expected = detail
        rows.append((f"Step {failure.get('step')}", expected, reached))
    stop_text = str(journey.get("stop_text") or "")
    if stop_text:
        detail = str((journey.get("stop") or {}).get("detail") or "") if isinstance(journey.get("stop"), dict) else ""
        rows.append(("Stopped", stop_text, detail))
    later = int(journey.get("later_steps") or 0)
    passed = int(journey.get("later_passed_off_course") or 0)
    off_course = journey.get("off_course") or {}
    if later:
        reached = str(off_course.get("actual") or "") if isinstance(off_course, dict) else ""
        note = f"{later} ran, {passed} passed"
        if reached:
            note += f" on '{reached}'; none of those passes is clean"
        else:
            note += " after the failure; none of those passes is clean"
        rows.append(("Later steps", "", note))
    return rows


def verification_line(test: dict[str, Any]) -> str:
    """Return the B-100 one-line verification summary for a report row.

    Uses the emitted verdict's own label, so the wording stays in one place:
    ``verified by element (<selector>)``, ``verified by page arrival (<url
    assertion>)``, or ``unverified - <reason>``. Empty when the row has no
    verdict (an older package).
    """
    verification = test.get("verification") or {}
    if not isinstance(verification, dict) or not verification:
        return ""
    label = str(verification.get("label") or verification.get("status") or "unverified")
    reason = str(verification.get("reason") or "")
    checked = str(verification.get("checked") or "")
    if label == "unverified":
        return f"unverified - {reason}" if reason else "unverified"
    if checked:
        return f"{label} ({checked})"
    return label


def _intended_check_kind(verification: dict[str, Any]) -> str:
    """The kind of check a failed row meant to run, from its generation status.

    package_report.refresh_package_after_run rewrites ``verification.label`` to
    ``failed - not verified`` for a failed test (d-0326), so the generation label
    is not always there. ``generation_status`` (``verified_by_element`` /
    ``verified_by_page_arrival``) keeps the kind; a direct row without it still
    reads the original label.
    """
    for key in ("generation_kind", "generation_status", "generation_label", "label", "status"):
        raw = str(verification.get(key) or "").strip().lower().replace("_", " ")
        if not raw:
            continue
        if "element" in raw:
            return "element check"
        if "page" in raw:
            return "page-arrival check"
        if raw in ("failed not verified", "failed - not verified", "failed", "skipped", "passed", "unverified"):
            continue
        cleaned = raw.replace("verified by ", "").strip()
        if cleaned:
            return f"{cleaned} check"
    return ""


def intended_check_line(test: dict[str, Any]) -> str:
    """What a failed/skipped row was meant to check, without calling it verified.

    A failed test did not earn its emit-time ``verified by element`` verdict.
    The row still tells the reader what the check targeted and that the run
    ended ``failed - not verified``, never as a pass. The check kind comes from
    the preserved generation status, so an overwritten label cannot mangle it.
    """
    verification = test.get("verification") or {}
    if not isinstance(verification, dict) or not verification:
        return ""
    label = str(verification.get("label") or verification.get("status") or "unverified")
    generation_status = str(verification.get("generation_status") or "")
    reason = str(verification.get("reason") or "")
    checked = str(verification.get("checked") or "")
    if label == "unverified" or generation_status == "unverified":
        if _effective_row_status(test) != "failed" and not checked:
            return f"unverified - {reason}" if reason else "unverified"
    if str(verification.get("status") or "") == "unverified" and _effective_row_status(test) != "failed":
        return f"unverified - {reason}" if reason else "unverified"
    kind = _intended_check_kind(verification)
    target = f" ({checked})" if checked else ""
    status = _effective_row_status(test)
    if not status or status == "unknown":
        status = str(verification.get("status") or "")
    if status == "failed" or str(verification.get("status") or "") == "failed":
        outcome = "failed - not verified"
    elif status == "skipped":
        outcome = "skipped - not verified"
    else:
        outcome = "not verified"
    prefix = f"intended {kind}" if kind else "the intended check"
    return f"{prefix}{target} - {outcome}: the run failed, so this check was not proven"


def _verification_render_pair(test: dict[str, Any]) -> tuple[str, str]:
    """Label and wording for a row's verdict: earned only where the run earned it."""
    value = verification_line(test)
    status = _effective_row_status(test)
    if not value:
        return "", ""
    if status == "failed" or (status == "skipped" and value.startswith("verified by ")):
        return "Intended check:", intended_check_line(test)
    return "Verification:", value


def _local_screenshot_label(
    screenshot_path: str,
    package_dir: Path | None,
    evidence_dir: Path | None,
) -> str:
    """A screenshot path written in report_local.md that resolves from package_dir."""
    raw = Path(screenshot_path)
    if raw.is_absolute():
        return raw.name
    if package_dir is None:
        return screenshot_path
    package_resolved = Path(package_dir).resolve()
    posix = str(screenshot_path).replace("\\", "/")
    candidate: Path | None = None
    if evidence_dir is not None:
        ev = Path(evidence_dir).resolve()
        candidate = (ev.parent / raw) if posix.startswith("evidence/") else (ev / raw)
    if candidate is None or not candidate.exists():
        candidate = (package_resolved / raw).resolve()
    if not candidate.exists():
        return screenshot_path
    try:
        return candidate.relative_to(package_resolved).as_posix()
    except ValueError:
        import os

        return Path(os.path.relpath(candidate, package_resolved)).as_posix()


def generate_local_report(
    coverage: list[dict[str, Any]],
    *,
    package_dir: Path | None = None,
    evidence_dir: Path | None = None,
    total_duration: float | None = None,
    run_meta: dict[str, Any] | None = None,
) -> str:
    """Generate markdown report with relative screenshot paths.

    Args:
        coverage: List of test coverage dictionaries with test_name, status, screenshots, duration
        package_dir: Package directory the report is written beside (for resolving evidence paths)
        evidence_dir: The evidence folder, through src.paths when the caller has it

    Returns:
        Markdown formatted report string
    """
    lines = [
        "# Test Coverage Report",
        "",
        f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]
    if run_meta:
        for key, label in (
            ("run_id", "Run"),
            ("story", "Story"),
            ("url", "URL"),
            ("provider", "Provider"),
            ("model", "Model"),
        ):
            value = str(run_meta.get(key) or "").strip()
            if value:
                lines.append(f"- **{label}:** {value}")
        lines.append("")
    lines.extend(["## Summary", ""])

    counts = _effective_status_counts(coverage)

    lines.append(f"- **Total Tests:** {len(coverage)}")
    lines.append(f"- **Passed:** {counts['passed']}")
    lines.append(f"- **Failed:** {counts['failed']}")
    if counts["errors"]:
        lines.append(f"- **Errors:** {counts['errors']}")
    if counts["partial_pass"]:
        lines.append(f"- **Partial pass:** {counts['partial_pass']}")
    lines.append(f"- **Skipped:** {counts['skipped']}")
    lines.append(f"- **Pending:** {counts['pending']}")
    lines.append(f"- **Unknown:** {counts['unknown']}")
    lines.append("")

    if coverage:
        duration_total = (
            float(total_duration) if total_duration is not None else sum(float(t.get("duration", 0)) for t in coverage)
        )
        lines.append(f"- **Total Duration:** {duration_total:.2f}s")
        lines.append("")

    lines.extend(["## Details", ""])

    for idx, test in enumerate(coverage, 1):
        test_name = test.get("test_name", "Unknown Test")
        raw_status = str(test.get("status") or "unknown")
        status = _effective_row_status(test)
        duration = float(test.get("duration", 0))
        screenshots = test.get("screenshots", [])
        error_message = test.get("error_message", "")

        # Failure diagnostics (new)
        failure_note = test.get("failure_note")
        suggested_locators = test.get("suggested_locators", [])
        available_elements = test.get("available_elements", [])
        screenshot_paths = test.get("screenshot_paths", [])
        page_url = test.get("page_url", "")
        page_title = test.get("page_title", "")

        status_icon = _status_icon(status)
        lines.append(f"### {idx}. {test_name} {status_icon}")
        lines.append("")
        lines.append(f"- **Status:** {status}")
        lines.append(f"- **Duration:** {duration:.2f}s")
        criterion = str(test.get("criterion") or "").strip()
        if criterion:
            lines.append(f"- **Criterion:** {criterion}")
        test_id = str(test.get("test_id") or "")
        test_file = str(test.get("test_file") or "")
        if test_id:
            where = f" in {test_file}" if test_file else ""
            lines.append(f"- **Test:** `{test_id}`{where}")
        if test_file:
            lines.append(f"- **Test file:** {test_file}")
        condition_ref = str(test.get("condition_ref") or "")
        if condition_ref:
            lines.append(f"- **Condition ref:** {condition_ref}")
        story_ref = str(test.get("story_ref") or "")
        if story_ref:
            lines.append(f"- **Story ref:** {story_ref}")

        verification_label, verification = _verification_render_pair(test)
        if verification:
            lines.append(f"- **{verification_label}** {verification}")
        skip_reason = str(test.get("skip_reason") or "")
        if status == "skipped" and skip_reason:
            lines.append(f"- **Skip reason:** {skip_reason}")
        elif status == "failed" and raw_status == "skipped" and skip_reason:
            lines.append(f"- **Skip reason:** {skip_reason} (a step failed before the skip)")

        if error_message:
            lines.append(f"- **Error:** {error_message[:200]}")

        # Failure diagnostics section (only for failed tests with diagnostic data)
        if status == "failed" and (failure_note or suggested_locators or page_url or test.get("journey")):
            lines.append("")
            lines.append("#### Failure Diagnostics")
            if page_url:
                lines.append(f"- **Page URL:** {page_url}")
            if page_title:
                lines.append(f"- **Page Title:** {page_title}")
            if failure_note:
                # Truncate very long failure notes for readability
                fn = failure_note if len(failure_note) < 600 else failure_note[:597] + "..."
                lines.append(f"- **Failure Note:** {fn}")
            if suggested_locators:
                lines.append("- **Suggested Alternatives:** " + ", ".join(f"`{s}`" for s in suggested_locators[:5]))
            journey_rows = journey_lines(test)
            if journey_rows:
                lines.append("")
                lines.append("#### Journey")
                for step, expected, reached in journey_rows:
                    parts = [f"**{step}**"]
                    if expected:
                        parts.append(f"expected {expected}")
                    if reached:
                        parts.append(f"reached {reached}")
                    lines.append("- " + " - ".join(parts))
            if available_elements:
                # Summarize by role/tag
                roles: dict[str, int] = {}
                for elem in available_elements[:20]:
                    role = elem.get("role", elem.get("tag", "unknown"))
                    roles[role] = roles.get(role, 0) + 1
                summary = ", ".join(f"[{r}]×{c}" for r, c in sorted(roles.items()))
                lines.append(f"- **Available Elements:** {summary}")
            if screenshot_paths:
                lines.append("")
                lines.append("**Failure Screenshots:**")
                for sp in screenshot_paths:
                    rel = _local_screenshot_label(sp, package_dir, evidence_dir)
                    lines.append(f"- `{rel}`")

        if screenshots:
            lines.append("")
            lines.append("**Screenshots:**")
            for screenshot in screenshots:
                path = screenshot.get("path", "")
                description = screenshot.get("description", "No description")
                rel_path = _local_screenshot_label(str(path), package_dir, evidence_dir)
                lines.append(f"- `{rel_path}` - {description}")

        lines.append("")

    return "\n".join(lines)


def _steps_after_failure_count(test: dict[str, Any]) -> int:
    """Count steps that ran after an earlier failure for one report row."""
    journey = test.get("journey")
    if isinstance(journey, dict):
        later = journey.get("later_steps")
        if isinstance(later, (int, float)) and not isinstance(later, bool):
            return int(later)
    steps = test.get("steps")
    if isinstance(steps, list):
        count = 0
        for step in steps:
            result = step.get("result") if isinstance(step, dict) else None
            if isinstance(result, dict) and result.get("off_course"):
                count += 1
        return count
    return 0


def generate_jira_report(
    coverage: list[dict[str, Any]],
    test_execution_date: str = "",
    project_key: str = "",
) -> str:
    """Generate Jira-ready Markdown for pasting or attaching into a Jira issue.

    This is not a Jira import file: Jira Cloud does not import JUnit or this
    Markdown automatically. The text is written to be pasted or attached into
    an issue; relative screenshot paths still need the image files attached.

    Args:
        coverage: List of test coverage dictionaries with test_name, status, screenshots, duration
        test_execution_date: Optional ISO date string (e.g., "2026-03-12")
        project_key: Optional project key (B-036 Phase 4 — export-time
            field). When non-empty, a ``Project:`` line is included in the
            header so the report shows which Jira project it belongs to.

    Returns:
        Jira-ready Markdown report string
    """
    # Use provided date or current time
    if test_execution_date:
        exec_line = f"Test Execution Date: {test_execution_date}"
    else:
        exec_line = f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

    lines = [
        "# Test Coverage Report",
        "",
        "Jira-ready Markdown - paste or attach this report into a Jira issue. "
        "Jira Cloud does not import this file automatically.",
        "",
        exec_line,
        "",
    ]
    if project_key.strip():
        lines.extend([f"Project: {project_key.strip().upper()}", ""])
    lines.extend(["## Summary", ""])

    counts = _effective_status_counts(coverage)
    summary_parts = [
        f"Total Tests: {len(coverage)}",
        f"Passed: {counts['passed']}",
        f"Failed: {counts['failed']}",
    ]
    if counts["errors"]:
        summary_parts.append(f"Errors: {counts['errors']}")
    if counts["partial_pass"]:
        summary_parts.append(f"Partial pass: {counts['partial_pass']}")
    summary_parts.extend(
        [
            f"Skipped: {counts['skipped']}",
            f"Pending: {counts['pending']}",
            f"Unknown: {counts['unknown']}",
        ]
    )
    lines.append(" | ".join(summary_parts))
    later_steps = sum(_steps_after_failure_count(test) for test in coverage if isinstance(test, dict))
    if later_steps:
        lines.append(f"Steps after a failure: {later_steps} ran, not counted as passes.")
    lines.append("")

    if coverage:
        total_duration = sum(float(t.get("duration", 0)) for t in coverage)
        lines.append(f"Total Duration: {total_duration:.2f}s")
        lines.append("")

    lines.extend(["## Test Details", ""])

    for idx, test in enumerate(coverage, 1):
        test_name = test.get("test_name", "Unknown Test")
        raw_status = str(test.get("status") or "unknown")
        status = _effective_row_status(test)
        duration = float(test.get("duration", 0))
        screenshots = test.get("screenshots", [])
        error_message = test.get("error_message", "")

        # Failure diagnostics (new)
        failure_note = test.get("failure_note")
        suggested_locators = test.get("suggested_locators", [])
        available_elements = test.get("available_elements", [])
        screenshot_paths = test.get("screenshot_paths", [])
        page_url = test.get("page_url", "")
        page_title = test.get("page_title", "")

        status_emoji = _status_icon(status)
        lines.append(f"=== {idx}. {test_name} {status_emoji} ===")
        lines.append("")
        criterion = str(test.get("criterion") or test_name)
        if criterion:
            lines.append(f"*Criterion:* {criterion}")
        test_id = str(test.get("test_id") or "")
        if test_id:
            lines.append(f"*Test:* `{test_id}`")
        test_file = str(test.get("test_file") or "")
        if test_file:
            lines.append(f"*Test file:* {test_file}")
        condition_ref = str(test.get("condition_ref") or "")
        if condition_ref:
            lines.append(f"*Condition ref:* {condition_ref}")
        story_ref = str(test.get("story_ref") or "")
        if story_ref:
            lines.append(f"*Story ref:* {story_ref}")
        lines.append(f"*Status:* {status}")
        lines.append(f"*Duration:* {duration:.2f}s")

        verification_label, verification = _verification_render_pair(test)
        if verification:
            lines.append(f"*{verification_label}* {verification}")
        skip_reason = str(test.get("skip_reason") or "")
        if status == "skipped" and skip_reason:
            lines.append(f"*Skip reason:* {skip_reason}")
        elif status == "failed" and raw_status == "skipped" and skip_reason:
            lines.append(f"*Skip reason:* {skip_reason} (a step failed before the skip)")

        if error_message:
            lines.append(f"*Error:* {error_message[:200]}")

        # Failure diagnostics section
        if status == "failed" and (failure_note or suggested_locators or page_url or test.get("journey")):
            lines.append("")
            lines.append("*-- Failure Diagnostics --*")
            if page_url:
                lines.append(f"*Page URL:* {page_url}")
            if page_title:
                lines.append(f"*Page Title:* {page_title}")
            if failure_note:
                fn = failure_note if len(failure_note) < 600 else failure_note[:597] + "..."
                lines.append(f"*Failure Note:* {fn}")
            if suggested_locators:
                lines.append("*Suggested Alternatives:* " + ", ".join(f"`{s}`" for s in suggested_locators[:5]))
            if available_elements:
                roles: dict[str, int] = {}
                for elem in available_elements[:20]:
                    role = elem.get("role", elem.get("tag", "unknown"))
                    roles[role] = roles.get(role, 0) + 1
                summary = ", ".join(f"[{r}]x{c}" for r, c in sorted(roles.items()))
                lines.append(f"*Available Elements:* {summary}")
            if screenshot_paths:
                lines.append("")
                lines.append("*Failure Screenshots:*")
                for sp in screenshot_paths:
                    fn = Path(sp).name if Path(sp).is_absolute() else sp
                    lines.append(f"!{fn}|thumbnail!")

        if screenshots:
            lines.append("")
            lines.append("*Screenshots:*")
            for screenshot in screenshots:
                path = screenshot.get("path", "")
                description = screenshot.get("description", "No description")
                filename = Path(path).name if Path(path).is_absolute() else path
                # Jira thumbnail syntax
                lines.append(f"!{filename}|thumbnail! - {description}")

        lines.append("")

    return "\n".join(lines)


def generate_html_report(
    coverage: list[dict[str, Any]],
    screenshots_dir: Path | None = None,
    title: str = "",
    totals: tuple[int, ...] | None = None,
    evidence_dir: Path | None = None,
    run_id: str = "",
    sidecar_bases: set[str] | None = None,
) -> str:
    """Generate self-contained HTML report with base64 embedded screenshots.

    The report carries the evidence overlay (B-105): the annotated per-test
    viewer, whose markers sit on the frame each step was measured in, and the
    per-URL suite heatmap. Both are the artifacts this product sells, so they
    belong in the file the customer keeps.

    Every embedded image is a **preview** scaled to
    ``EMBED_PREVIEW_MAX_WIDTH`` pixels wide. Evidence frames are full-page
    captures (~8,000-9,000 px tall, ~2.5 MB each); embedding them whole made
    the report unsendable. The full-resolution lossless captures stay in the
    run's ``evidence/`` folder and every preview names its source file.

    Args:
        coverage: List of test coverage dictionaries with test_name, status, screenshots, duration
        screenshots_dir: Directory containing screenshot files (optional, used for embedding)
        title: Optional package/story name shown under the heading so a report
            saved on its own says which run it belongs to.
        totals: Optional counts for the summary cards. A 4-tuple is read as
            (passed, failed, pending, unknown); a 5-tuple as (passed, failed,
            pending, skipped, unknown); a 7-tuple as (passed, failed, errors,
            partial_pass, pending, skipped, unknown). A caller whose rows are
            not one-per-test - the CI report names only the failures - must
            pass the real counts here, or the summary would count rows and
            contradict its own report (j-0296).
        evidence_dir: The evidence folder, resolved through src.paths when not
            supplied (sibling of package/ for a run, package/evidence/ day one).
        run_id: Optional product run id; rendered as the report's ``Run:`` line
            so the saved HTML says which run it belongs to even on its own.
        sidecar_bases: Optional test-name bases whose sidecars belong to this
            refresh (t-2158); None keeps every sidecar (legacy callers).

    Returns:
        HTML formatted report string as a complete standalone document
    """
    if totals is not None:
        # j-0296: the caller's rows may name only the failures, so the summary
        # must use the caller's real counts - a total counted from rows would
        # contradict the report this file was built from.
        if len(totals) == 4:
            passed_count, failed_count, pending_count, unknown_count = totals
            skipped_count = errors_count = partial_count = 0
        elif len(totals) == 5:
            passed_count, failed_count, pending_count, skipped_count, unknown_count = totals
            errors_count = partial_count = 0
        elif len(totals) >= 7:
            passed_count, failed_count, errors_count, partial_count, pending_count, skipped_count, unknown_count = (
                totals[:7]
            )
        else:
            raise ValueError(f"HTML summary totals must have 4, 5 or 7 values, got {len(totals)}")
        total_tests = (
            passed_count + failed_count + errors_count + partial_count + pending_count + skipped_count + unknown_count
        )
    else:
        counts = _effective_status_counts(coverage)
        passed_count = counts["passed"]
        failed_count = counts["failed"]
        errors_count = counts["errors"]
        partial_count = counts["partial_pass"]
        skipped_count = counts["skipped"]
        pending_count = counts["pending"]
        unknown_count = counts["unknown"]
        total_tests = len(coverage)

    resolved_evidence: Path | None = None
    if evidence_dir is not None:
        resolved_evidence = Path(evidence_dir)
    elif screenshots_dir is not None:
        candidate = evidence_dir_for_package(screenshots_dir)
        resolved_evidence = candidate if candidate.is_dir() else None
    sidecar_index = _index_sidecars(resolved_evidence, sidecar_bases)
    # t-2165: URL list and heatmaps use the same filtered sidecar set as the
    # overlay, so a stale sidecar's URL or points cannot appear in the report.
    scoped_sidecars = sorted(sidecar_index.values())
    evidence_urls = (
        list_evidence_urls(resolved_evidence, sidecar_paths=scoped_sidecars) if resolved_evidence is not None else []
    )

    def embed_screenshot(screenshot_path: str) -> tuple[str, str]:
        """Embed screenshot as base64 data URI or return placeholder.

        Evidence screenshots are full-page captures (~8,000-9,000 px tall).
        Inlined at full width they made the report page ~17,000 px tall and
        impossible to scan, so each image sits in a fixed-height scroll box:
        full reading width, scroll inside, report layout stays compact.

        The embed is a downscaled preview (the embed-size policy): the
        lossless capture stays in ``evidence/``.

        Returns:
            Tuple of (image_html, alt_text)
        """
        if (not screenshots_dir or not Path(screenshots_dir).exists()) and (
            resolved_evidence is None or not resolved_evidence.exists()
        ):
            # No directory provided, use placeholder
            return (
                '<div style="background:#f0f0f0;padding:20px;text-align:center;color:#666;">⚠️ Screenshot unavailable</div>',
                "Screenshot unavailable",
            )

        raw = Path(screenshot_path)
        if raw.is_absolute():
            candidates = [raw]
        else:
            candidates = []
            posix = str(screenshot_path).replace("\\", "/")
            if resolved_evidence is not None:
                if posix.startswith("evidence/"):
                    candidates.append(resolved_evidence.parent / raw)
                else:
                    candidates.append(resolved_evidence / raw)
            if screenshots_dir is not None:
                candidates.append(Path(screenshots_dir) / raw)
        full_path = next((path for path in candidates if path.exists()), candidates[0] if candidates else raw)
        if not full_path.exists():
            return (
                '<div style="background:#f0f0f0;padding:20px;text-align:center;color:#666;">⚠️ File not found</div>',
                "File not found",
            )

        try:
            data_uri = embed_preview_data_uri(full_path)
            if not data_uri:
                raise OSError("preview failed")

            return (
                '<div style="max-height:640px;overflow:auto;border:1px solid #ddd;border-radius:4px;padding:4px;background:#fafafa;">'
                f'<img src="{data_uri}" style="display:block;width:100%;max-width:{EMBED_PREVIEW_MAX_WIDTH}px;height:auto;" alt="screenshot">'
                "</div>",
                screenshot_path,
            )
        except Exception:
            return (
                '<div style="background:#f0f0f0;padding:20px;text-align:center;color:#666;">⚠️ Error loading image</div>',
                "Error loading image",
            )

    lines = [
        "<!DOCTYPE html>",
        "<html lang='en'>",
        "<head>",
        "    <meta charset='UTF-8'>",
        "    <meta name='viewport' content='width=device-width, initial-scale=1.0'>",
        "    <title>Test Coverage Report</title>",
        "    <style>",
        "        body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; margin: 40px; background: #f5f5f5; }",
        "        .container { max-width: 1200px; margin: auto; background: white; padding: 30px; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }",
        "        h1 { color: #333; border-bottom: 2px solid #007bff; padding-bottom: 10px; }",
        "        h2 { color: #555; margin-top: 30px; }",
        "        .summary { display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin: 20px 0; }",
        "        .stat { text-align: center; padding: 20px; border-radius: 8px; }",
        "        .stat.total { background: #e3f2fd; }",
        "        .stat.passed { background: #e8f5e9; }",
        "        .stat.failed { background: #ffebee; }",
        "        .stat.errors { background: #fde2e1; }",
        "        .stat.partial_pass { background: #fff3e0; }",
        "        .stat.skipped { background: #ede7f6; }",
        "        .stat.pending { background: #fff8e1; }",
        "        .stat.unknown { background: #eceff1; }",
        "        .stat-value { font-size: 36px; font-weight: bold; }",
        "        .stat-label { color: #666; margin-top: 5px; }",
        "        .test-item { border: 1px solid #ddd; border-radius: 8px; margin: 15px 0; overflow: hidden; }",
        "        .test-header { padding: 15px 20px; display: flex; justify-content: space-between; align-items: center; background: #f9f9f9; }",
        "        .test-name { font-weight: bold; font-size: 18px; }",
        "        .status-badge { padding: 5px 12px; border-radius: 4px; font-size: 14px; font-weight: 500; }",
        "        .status-passed { background: #4caf50; color: white; }",
        "        .status-failed { background: #f44336; color: white; }",
        "        .status-error { background: #b71c1c; color: white; }",
        "        .status-skipped { background: #607d8b; color: white; }",
        "        .status-pending { background: #f9a825; color: white; }",
        "        .status-partial_pass { background: #fb8c00; color: white; }",
        "        .status-unknown { background: #9e9e9e; color: white; }",
        "        .test-nav { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 20px; }",
        "        .test-nav a { display: inline-flex; align-items: center; gap: 4px; padding: 4px 10px; border: 1px solid #ddd; border-radius: 16px; font-size: 12px; color: #333; text-decoration: none; background: #f9f9f9; }",
        "        .test-nav a:hover { background: #e3f2fd; border-color: #90caf9; }",
        "        .test-nav a.nav-failed { border-color: #f44336; color: #c62828; }",
        "        .test-nav a.nav-partial_pass { border-color: #fb8c00; color: #e65100; }",
        "        .test-body { padding: 20px; }",
        "        .detail-row { display: flex; margin: 10px 0; }",
        "        .detail-label { font-weight: bold; width: 120px; color: #555; }",
        "        .screenshot-container { margin-top: 15px; padding: 10px; background: #fafafa; border-radius: 4px; }",
        "        .timestamp { color: #888; font-size: 12px; margin-top: 30px; padding-top: 15px; border-top: 1px solid #eee; }",
        "        @media (max-width: 900px) { .summary { grid-template-columns: repeat(3, 1fr); } }",
        "        @media (max-width: 600px) { .summary { grid-template-columns: repeat(2, 1fr); } }",
        "    </style>",
        "</head>",
        "<body>",
        "    <div class='container'>",
        "        <h1>🧪 Test Coverage Report</h1>",
        f"        <p class='timestamp'>Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        + (f" &middot; Package: <code>{escape_html(title)}</code>" if title else "")
        + (f" &middot; Run: <code>{escape_html(run_id)}</code>" if run_id else "")
        + "</p>",
        "",  # test-nav inserted below (needs the rows first)
        "        <div class='summary'>",
        f"            <div class='stat total'><div class='stat-value'>{total_tests}</div><div class='stat-label'>Total Tests</div></div>",
        f"            <div class='stat passed'><div class='stat-value'>{passed_count}</div><div class='stat-label'>Passed</div></div>",
        f"            <div class='stat failed'><div class='stat-value'>{failed_count}</div><div class='stat-label'>Failed</div></div>",
        f"            <div class='stat errors'><div class='stat-value'>{errors_count}</div><div class='stat-label'>Errors</div></div>",
        f"            <div class='stat partial_pass'><div class='stat-value'>{partial_count}</div><div class='stat-label'>Partial pass</div></div>",
        f"            <div class='stat skipped'><div class='stat-value'>{skipped_count}</div><div class='stat-label'>Skipped</div></div>",
        f"            <div class='stat pending'><div class='stat-value'>{pending_count}</div><div class='stat-label'>Pending</div></div>",
        f"            <div class='stat unknown'><div class='stat-value'>{unknown_count}</div><div class='stat-label'>Unknown</div></div>",
        "        </div>",
        "",
        "        <p class='timestamp'>Every image in this report is a preview scaled to "
        f"{EMBED_PREVIEW_MAX_WIDTH}px wide, so the file stays small enough to send. The full-resolution "
        "lossless captures are the files in the run's <code>evidence/</code> folder, named under each image. "
        "Each test below carries an annotated overlay: every step's marker sits on the frame that step was "
        "measured in.</p>",
        "",
    ]

    lines.extend(_suite_heatmap_lines(resolved_evidence, evidence_urls, scoped_sidecars))
    if evidence_urls:
        lines.append("")

    if coverage:
        nav_links = []
        for idx, test in enumerate(coverage, 1):
            status = _effective_row_status(test)
            short = escape_html(str(test.get("test_name", ""))[:40])
            cls = (
                " class='nav-failed'"
                if status in ("failed", "error")
                else (" class='nav-partial_pass'" if status == "partial_pass" else "")
            )
            nav_links.append(f"<a href='#test-{idx}'{cls} title='{short}'>{_status_icon(status)} {idx}</a>")
        lines.append("        <div class='test-nav'>" + "".join(nav_links) + "</div>")

    lines.append("        <h2>Test Details</h2>")

    for idx, test in enumerate(coverage, 1):
        test_name = test.get("test_name", "Unknown Test")
        raw_status = str(test.get("status") or "unknown")
        status = _effective_row_status(test)
        duration = float(test.get("duration", 0))
        screenshots = test.get("screenshots", [])
        error_message = test.get("error_message", "")

        status_class = (
            f"status-{status}"
            if status in ["passed", "failed", "error", "skipped", "pending", "partial_pass"]
            else "status-unknown"
        )
        status_icon = _status_icon(status)

        lines.extend(
            [
                f"        <div class='test-item' id='test-{idx}'>",
                "            <div class='test-header'>",
                f"                <span class='test-name'>{idx}. {escape_html(test_name)} {status_icon}</span>",
                f"                <span class='status-badge {status_class}'>{status.upper()}</span>",
                "            </div>",
                "            <div class='test-body'>",
                f"                <div class='detail-row'><span class='detail-label'>Duration:</span><span>{duration:.2f}s</span></div>",
            ]
        )

        criterion = str(test.get("criterion", "") or "").strip()
        if criterion:
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Criterion:</span><span>"
                f"{escape_html(criterion)}</span></div>"
            )

        # t-1804 (A15): name the generated test behind this item, so a buyer can open it and
        # see why it passed. A reference under the criterion heading, not a new headline: the
        # criterion stays the first thing a reader sees, and the node id is in code type.
        test_id = str(test.get("test_id", "") or "")
        test_file = str(test.get("test_file", "") or "")
        if test_id:
            where = f" in {escape_html(test_file)}" if test_file else ""
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Test:</span><span>"
                f"<code>{escape_html(test_id)}</code>{where}</span></div>"
            )
        if test_file:
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Test file:</span><span>"
                f"{escape_html(test_file)}</span></div>"
            )
        condition_ref = str(test.get("condition_ref", "") or "")
        if condition_ref:
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Condition ref:</span><span>"
                f"{escape_html(condition_ref)}</span></div>"
            )
        story_ref = str(test.get("story_ref", "") or "")
        if story_ref:
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Story ref:</span><span>"
                f"{escape_html(story_ref)}</span></div>"
            )

        verification_label, verification = _verification_render_pair(test)
        if verification:
            # On a failed test the emit-time verdict reads like a pass
            # ("verified by element"). Show what the test was meant to check
            # without calling it verified, so a red row cannot be skimmed green.
            lines.append(
                f"                <div class='detail-row'><span class='detail-label'>{verification_label}</span>"
                f"<span>{escape_html(verification)}</span></div>"
            )

        skip_reason = str(test.get("skip_reason") or "")
        if status == "skipped" and skip_reason:
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Skip reason:</span>"
                f"<span>{escape_html(skip_reason)}</span></div>"
            )
        elif status == "failed" and raw_status == "skipped" and skip_reason:
            lines.append(
                "                <div class='detail-row'><span class='detail-label'>Skip reason:</span>"
                f"<span>{escape_html(skip_reason)} (a step failed before the skip)</span></div>"
            )

        if error_message:
            lines.extend(
                [
                    f"                <div class='detail-row'><span class='detail-label'>Error:</span><span style='color:#d32f2f;'>{escape_html(error_message[:200])}</span></div>",
                ]
            )

        # Failure diagnostics section for failed tests
        failure_note = test.get("failure_note")
        suggested_locators = test.get("suggested_locators", [])
        available_elements = test.get("available_elements", [])
        screenshot_paths = test.get("screenshot_paths", [])
        page_url = test.get("page_url", "")
        page_title = test.get("page_title", "")

        if status == "failed" and (failure_note or suggested_locators or page_url or test.get("journey")):
            diag_border = "border-left:4px solid #f44336;padding-left:15px;margin:15px 0;background:#fff5f5;padding:10px;border-radius:4px;"
            lines.append(f"                <div style='{diag_border}'>")
            lines.append("                    <strong style='color:#c62828;'>Failure Diagnostics</strong>")
            lines.append('                    <div style="margin-top:10px;">')
            if page_url:
                lines.append(
                    f"                    <div class='detail-row'><span class='detail-label'>Page URL:</span><span>{escape_html(page_url)}</span></div>"
                )
            if page_title:
                lines.append(
                    f"                    <div class='detail-row'><span class='detail-label'>Page Title:</span><span>{escape_html(page_title)}</span></div>"
                )
            if failure_note:
                fn = failure_note if len(failure_note) < 600 else failure_note[:597] + "..."
                lines.append(
                    f"                    <div class='detail-row'><span class='detail-label'>Failure Note:</span><span style='white-space:pre-wrap;'>{escape_html(fn)}</span></div>"
                )
            for step, expected, reached in journey_lines(test):
                detail = " - ".join(part for part in (expected, reached) if part)
                lines.append(
                    f"                    <div class='detail-row'><span class='detail-label'>{escape_html(step)}:</span><span>{escape_html(detail)}</span></div>"
                )
            if suggested_locators:
                loc_html = ", ".join(f"<code>{escape_html(s)}</code>" for s in suggested_locators[:5])
                lines.append(
                    f"                    <div class='detail-row'><span class='detail-label'>Suggested Alternatives:</span><span>{loc_html}</span></div>"
                )
            if available_elements:
                roles: dict[str, int] = {}
                for elem in available_elements[:20]:
                    role = elem.get("role", elem.get("tag", "unknown"))
                    roles[role] = roles.get(role, 0) + 1
                summary = ", ".join(f"[{r}]x{c}" for r, c in sorted(roles.items()))
                lines.append(
                    f"                    <div class='detail-row'><span class='detail-label'>Available Elements:</span><span>{escape_html(summary)}</span></div>"
                )
            if screenshot_paths:
                lines.append("                    <strong>Failure Screenshots:</strong>")
                for sp in screenshot_paths:
                    img_html, _ = embed_screenshot(sp)
                    lines.append(f"                    <div style='margin:5px 0;'>{img_html}</div>")
            lines.append("                    </div>")
            lines.append("                </div>")

        if screenshots:
            screenshot_html_parts = []
            for screenshot in screenshots:
                path = screenshot.get("path", "")
                description = screenshot.get("description", "No description")
                img_html, _ = embed_screenshot(str(path))
                screenshot_html_parts.append(
                    f'<div style="margin-bottom:10px;">{img_html}<p style="margin:5px 0 0;padding:5px 0;color:#666;font-size:12px;">{escape_html(description)}</p></div>'
                )

            if screenshot_html_parts:
                lines.extend(
                    [
                        "                <div class='detail-row'><span class='detail-label'>Screenshots:</span></div>",
                        "                <div class='screenshot-container'>",
                    ]
                    + screenshot_html_parts
                    + ["                </div>"]
                )

        overlay_block = _overlay_block(test, sidecar_index)
        if overlay_block:
            lines.append(overlay_block)

        lines.extend(
            [
                "            </div>",
                "        </div>",
            ]
        )

    lines.extend(
        [
            "    </div>",
            "    <p class='timestamp'>Report generated by TanCat</p>",
            "</body>",
            "</html>",
        ]
    )

    return "\n".join(lines)
