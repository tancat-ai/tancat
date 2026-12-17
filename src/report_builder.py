"""Data preparation functions for report generation.

This module converts coverage analysis and run results into the list[dict] format
consumed by the renderers in report_formatters. Also contains shared private helpers.

When a ``package_dir`` is provided, evidence JSON files are loaded and merged
into each report row to surface failure diagnostics (failure notes, suggested
alternative locators, available page elements, and screenshot paths).
"""

from __future__ import annotations

import html as _html
import json
import re
from pathlib import Path
from typing import Any

from src.coverage_utils import RequirementCoverage
from src.evidence_loader import (
    get_failure_diagnostics,
    get_screenshot_paths,
    get_verification,
    load_evidence_for_package,
    load_evidence_from_dir,
    match_evidence_to_test,
)
from src.pytest_output_parser import RunResult, TestResult, is_run_result

#: The font family the Evidence page uses (Streamlit theme font = monospace).
#: Generated evidence HTML and Plotly charts use the same family so the page
#: does not switch fonts between panels (d-0340).
EVIDENCE_FONT_FAMILY = "'Source Code Pro', monospace"


def escape_html(text: str) -> str:
    """Escape HTML special characters for safe embedding in HTML documents.

    Args:
        text: Raw text to escape

    Returns:
        HTML-escaped text with &, <, >, ", and ' character escaped
    """
    return _html.escape(text, quote=True)


def json_for_script(value: Any) -> str:
    """Serialize *value* as JSON that is safe inside an inline ``<script>`` block.

    ``json.dumps`` leaves ``<``, ``>`` and ``&`` unescaped, so a sidecar label
    containing ``</script><script>...`` could close the generated script and
    run its own code when the HTML is embedded in the app's iframe. Escaping
    those characters as JSON unicode escapes keeps the data valid JavaScript
    while making ``</script>`` impossible in the rendered document.
    """
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _normalise_test_name(name: str) -> str:
    """Return test name without pytest parameterization suffix."""
    return name.split("[", 1)[0]


def _find_matching_run_result(run_map: dict[str, TestResult], test_name: str) -> TestResult | None:
    """Find run result by exact, prefix, or de-parameterized test name."""
    direct = run_map.get(test_name)
    if direct is not None:
        return direct

    test_name_base = _normalise_test_name(test_name)
    for result_name, result in run_map.items():
        if result_name == test_name:
            return result
        if result_name.startswith(f"{test_name}["):
            return result
        if _normalise_test_name(result_name) == test_name_base:
            return result
    return None


def build_report_dicts(
    coverage_analysis: dict | None,
    run_result: RunResult | None,
    package_dir: str = "",
    evidence_dir: str = "",
) -> list[dict]:
    """Convert RequirementCoverage + RunResult to the dict format used by report_utils.

    Args:
        coverage_analysis: dict with "requirements" key containing RequirementCoverage list
        run_result: RunResult from pytest parser, or None
        package_dir: Optional path to the test package directory. When provided,
            evidence JSON files are loaded and merged into each report row to
            surface failure diagnostics.

    Returns:
        List of dicts with keys: test_name, status, icon, tc_id, story_ref,
        expected_locators, actual_locators, matched_locators, run_status, run_result,
        failure_note, suggested_locators, available_elements, screenshot_paths
    """
    if coverage_analysis is None:
        return []

    requirements = coverage_analysis.get("requirements", [])
    if not isinstance(requirements, list):
        return []

    # Build run result lookup
    run_map: dict[str, TestResult] = {}
    if run_result is not None and is_run_result(run_result):
        for tr in run_result.results:
            if isinstance(tr, TestResult):
                run_map[tr.name] = tr

    # Load evidence data if package_dir is provided
    evidence_map: dict[str, dict[str, Any]] = {}
    if evidence_dir:
        evidence_map = load_evidence_from_dir(Path(evidence_dir))
    elif package_dir:
        evidence_map = load_evidence_for_package(package_dir)

    results: list[dict] = []
    for req in requirements:
        # Handle both RequirementCoverage objects and dicts
        req_story_ref = ""
        if isinstance(req, RequirementCoverage):
            tc_id = req.id
            # The criterion text carries its own enumeration ("6. [T06] …") and
            # every report format prepends its own index ("{idx}. …"), so strip
            # the leading "N. " to avoid "6. 6. [T06] …" duplication.
            description = re.sub(r"^\d+\.\s+", "", req.description)
            cov_status = req.status
            linked_tests = req.linked_tests
            req_story_ref = str(getattr(req, "story_ref", "") or "")
        elif isinstance(req, dict):
            tc_id = str(req.get("id", req.get("tc_id", "")))
            description = re.sub(r"^\d+\.\s+", "", str(req.get("description", req.get("test_name", "unknown"))))
            cov_status = str(req.get("status", "unknown"))
            _lt = req.get("linked_tests", req.get("test_name"))
            linked_tests = list(_lt) if _lt is not None else []  # type: ignore[no-redef]
            if isinstance(linked_tests, str):
                linked_tests = [linked_tests]
            req_story_ref = str(req.get("story_ref", "") or "")
        else:
            continue

        # Pre-run status logic
        run: TestResult | None = None
        if run_result is None:
            if cov_status == "covered":
                status = "pending"
            else:
                status = "unknown"
        else:
            # Post-run: find matching test result by linked test names
            test_names = linked_tests if isinstance(linked_tests, list) else [linked_tests]
            for test_name in test_names:
                run = _find_matching_run_result(run_map, str(test_name))
                if run is not None:
                    status = run.status
                    break
            else:
                status = cov_status

        # Load evidence diagnostics for this test
        failure_note: str | None = None
        suggested_locators: list[str] = []
        available_elements: list[dict] = []
        screenshot_paths: list[str] = []
        page_url: str = ""
        page_title: str = ""
        evidence_duration: float | None = None
        # B-100: the emit-time verdict for this criterion's test, read from its
        # evidence sidecar. Empty when the package predates the field.
        verification: dict[str, Any] = {}
        journey: dict[str, Any] = {}
        screenshots: list[dict[str, Any]] = []
        evidence_story_ref = ""
        evidence_test: dict[str, Any] = {}

        if evidence_map and run is not None:
            evidence = match_evidence_to_test(evidence_map, run.name)
            if evidence:
                evidence_test = evidence.get("test", {}) if isinstance(evidence.get("test"), dict) else {}
                evidence_story_ref = str(evidence_test.get("story_ref", "") or "")
                verification = get_verification(evidence)
                diag = get_failure_diagnostics(evidence)
                failed = diag.get("failed_steps", [])
                page_url = str(diag.get("page_url", "") or page_url)
                page_title = str(diag.get("page_title", "") or page_title)
                # Every step's screenshot belongs to the row, not only a failure's.
                for step in evidence.get("steps", []) or []:
                    if isinstance(step, dict) and step.get("screenshot"):
                        screenshots.append(
                            {
                                "path": str(step["screenshot"]),
                                "description": str(step.get("label") or step.get("type") or "step"),
                            }
                        )

                # Extract real duration from evidence (pytest_output_parser hardcodes 0.0)
                evidence_duration = diag.get("test_duration_s")

                if failed:
                    # Use the first failed step's diagnostics
                    first_failure = failed[0]
                    failure_note = first_failure.get("failure_note")
                    page_url = first_failure.get("page_url_at_failure", diag.get("page_url", ""))
                    page_title = first_failure.get("page_title_at_failure", diag.get("page_title", "")) or ""

                    # Extract suggested locator strings
                    raw_suggestions = first_failure.get("suggested_locators", [])
                    suggested_locators = [s.get("locator", "") for s in raw_suggestions if isinstance(s, dict)]

                    # Extract available element summary
                    raw_elements = first_failure.get("available_elements", [])
                    available_elements = [e for e in raw_elements if isinstance(e, dict)]

                screenshot_paths = get_screenshot_paths(evidence)
                # t-1063: the journey failure summary the user reads.
                journey = diag.get("journey", {}) or {}

        tc_id_display = str(tc_id)
        icon = _status_icon(status)
        # t-1804 (A15): a report row must name the TEST that produced its evidence, not
        # only the criterion. The heading stays the criterion - a reader who does not read
        # code is not asked to start with a node id - and the test is the reference under it.
        # The run's own node name and file win; without a run, the first linked test name.
        linked_list = linked_tests if isinstance(linked_tests, list) else [linked_tests]
        test_id = run.name if run is not None else (str(linked_list[0]) if linked_list and linked_list[0] else "")
        test_file = run.file_path if run is not None else ""

        checked_locator = ""
        if isinstance(verification, dict):
            checked_locator = str(verification.get("checked") or "").strip().strip("'\"")
        if not checked_locator and evidence_test:
            checked_locator = str(evidence_test.get("checked") or "").strip().strip("'\"")
        expected_locators: list[str] = []
        if checked_locator:
            expected_locators.append(checked_locator)
        results.append(
            {
                "test_name": description,
                "criterion": str(evidence_test.get("criterion") or description),
                # t-1804: the generated test itself - a stable pytest node name and its file.
                "test_id": test_id,
                "test_file": test_file,
                "status": status,
                "icon": icon,
                "tc_id": tc_id_display,
                "story_ref": req_story_ref or evidence_story_ref,
                "expected_locators": expected_locators,
                "actual_locators": [],
                "matched_locators": [],
                "run_status": run.status if run is not None else None,
                "run_result": run.error_message if run is not None else None,
                "error_message": run.error_message if run is not None else "",
                "duration": evidence_duration
                if evidence_duration is not None
                else (run.duration if run is not None else 0.0),
                "screenshots": screenshots,
                # Failure diagnostics (new)
                "failure_note": failure_note,
                "suggested_locators": suggested_locators,
                "available_elements": available_elements,
                "screenshot_paths": screenshot_paths,
                "page_url": page_url,
                "page_title": page_title,
                # B-100: what this test proved, straight from its evidence
                # sidecar (label + checked target + reason for unverified).
                "verification": verification,
                # The run's own skip reason (filled by package_report from pytest).
                "skip_reason": run.error_message if run is not None and run.status == "skipped" else "",
                # t-1063: the failed step and what the journey did after it.
                "journey": journey,
            }
        )

    return results


def _status_summary(coverage: list[dict[str, Any]]) -> tuple[int, int, int, int, int]:
    """Return passed, failed, pending, skipped, unknown counts."""
    passed = failed = pending = skipped = unknown = 0
    for row in coverage:
        status = row.get("status", "unknown")
        if status == "passed":
            passed += 1
        elif status == "failed":
            failed += 1
        elif status == "pending":
            pending += 1
        elif status == "skipped":
            skipped += 1
        else:
            unknown += 1
    return passed, failed, pending, skipped, unknown


def _status_icon(status: str) -> str:
    """Return icon for a row status."""
    icons = {
        "passed": "\U00002705",
        "failed": "\U0000274c",
        "pending": "\U000023f3",
        "skipped": "\U000023ed",
        "unknown": "\U00002753",
    }
    return icons.get(status, "\U00002753")
