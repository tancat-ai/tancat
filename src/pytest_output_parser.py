"""
pytest_output_parser.py — Parse raw pytest stdout into structured data.

Converts verbose pytest -v output into typed RunResult / TestResult objects
that the Streamlit UI can render as a readable results table.

No Streamlit imports — fully unit testable in isolation.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeGuard

# ---------------------------------------------------------------------------
# Regex patterns — matched against raw pytest -v output lines
# ---------------------------------------------------------------------------

# Note: We capture the test name, and optionally skip over the [browser] marker to find the status.
# With --durations=0, pytest emits per-test timing in the test lines:
#   test_file.py::test_name [123ms] PASSED [ 33%]
#   test_file.py::test_name [1.23s] FAILED [ 33%]
_PASSED_RE = re.compile(r"(\S+\.py)::([^\[\s]+)(?:\[[^\]]+\])?(?:\s+\[([\d.]+)(ms|s)\])?\s+PASSED")
_FAILED_RE = re.compile(r"(\S+\.py)::([^\[\s]+)(?:\[[^\]]+\])?(?:\s+\[([\d.]+)(ms|s)\])?\s+FAILED")
_SKIPPED_RE = re.compile(r"(\S+\.py)::([^\[\s]+)(?:\[[^\]]+\])?(?:\s+\[([\d.]+)(ms|s)\])?\s+SKIPPED")
_SUMMARY_LINE_RE = re.compile(r" in ([\d.]+)s")

# --durations=0 produces a "slowest durations" section after the test lines:
#   ============================== slowest durations ==============================
#   0.05s setup    test_file.py::test_one
#   0.12s call     test_file.py::test_one
#   0.00s teardown test_file.py::test_one
_DURATIONS_HEADER_RE = re.compile(r"^=+ slowest durations =+")
_DURATIONS_LINE_RE = re.compile(r"^([\d.]+)s\s+\w+\s+(\S+\.py)::(\S+)")
_PASSED_COUNT_RE = re.compile(r"(\d+) passed")
_FAILED_COUNT_RE = re.compile(r"(\d+) failed")
_SKIPPED_COUNT_RE = re.compile(r"(\d+) skipped")
_ERROR_COUNT_RE = re.compile(r"(\d+) error(?:s)?")
_ERROR_RE = re.compile(r"FAILED .+::(\S+) - (.+)")
_FAILURES_HEADER_RE = re.compile(r"^=+ FAILURES =+")
# Failures-block test header. Must tolerate pytest param suffixes — ALL generated
# tests run as e.g. ``test_04_navigate_to_cart_page[chromium]``; without this the
# E-line error capture below never fires and error_message stays empty.
_FAILURE_NAME_RE = re.compile(r"^_+ (\S+?) _+")
_ASSERTION_RE = re.compile(r"^(AssertionError|Error|Exception|TimeoutError): (.+)")

# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class TestResult:
    """Result for a single test function."""

    __test__ = False

    name: str
    status: str  # "passed" | "failed" | "skipped" | "error"
    duration: float  # seconds; 0.0 when not available
    error_message: str  # empty string when passed
    file_path: str  # relative path, e.g. "generated_tests/test_foo.py"


@dataclass
class RunResult:
    """Aggregated result for a full pytest run."""

    results: list[TestResult] = field(default_factory=list)
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    errors: int = 0
    duration: float = 0.0
    raw_output: str = ""
    #: Tests whose assertion fell back (evidence_tracker ``partial_pass``).
    #: Carried so an aggregate (Run Project) does not lose them silently.
    partial_pass: int = 0


def is_run_result(obj: object) -> TypeGuard[RunResult]:
    """Reload-safe check for :class:`RunResult` instances.

    Streamlit's file watcher can reload this module mid-session (e.g. after a
    code edit), which creates a NEW class object. ``isinstance`` then fails
    for instances created before the reload, silently hiding run results that
    are still valid. Duck-type on the shape instead.
    """
    return type(obj).__name__ == "RunResult" and hasattr(obj, "results") and hasattr(obj, "total")


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _parse_duration(value: str | None, unit: str | None = None) -> float:
    """Parse a duration value with optional unit to seconds.

    Handles formats like "123ms", "1.23s", or returns 0.0 when not available.
    When only `value` is given (no unit), the value is treated as seconds.
    """
    if not value:
        return 0.0
    try:
        num = float(value)
    except ValueError, TypeError:
        return 0.0
    if unit == "ms":
        return num / 1000.0
    return num  # seconds (or unit not provided → treat as seconds)


def parse_pytest_output(raw: str) -> RunResult:
    """Parse raw pytest -v stdout into a structured RunResult.

    Handles these pytest output patterns::

        # PASSED line
        generated_tests/test_foo.py::test_01_login_visible PASSED [ 33%]

        # FAILED line
        generated_tests/test_foo.py::test_02_inventory FAILED [100%]

        # Inline error summary (after FAILURES block header)
        FAILED generated_tests/test_foo.py::test_02_inventory - AssertionError: ...

        # FAILURES block (multi-line, contains assertion details)
        =================================== FAILURES ===================================
        __________________________ test_02_password_field ___________________________
        ...
        AssertionError: assert False == True

        # Duration line (last line of output)
        2 passed, 1 failed in 3.45s
        1 failed, 2 passed in 3.45s
        3 passed in 1.20s

    Args:
        raw: Complete stdout captured from subprocess pytest run.

    Returns:
        Populated RunResult. Never raises — returns empty RunResult on
        unparseable input so callers don't need to guard.
    """
    run = RunResult(raw_output=raw)
    results_by_name: dict[str, TestResult] = {}

    in_failures_block = False
    in_durations_block = False
    current_failed_name: str | None = None
    failure_lines: dict[str, list[str]] = {}

    # Accumulate per-test durations from the --durations section
    durations_accum: dict[str, float] = {}

    for line in raw.splitlines():
        stripped = line.strip()

        # ── Detect entry into the FAILURES block ──────────────────────────
        if _FAILURES_HEADER_RE.search(stripped):
            in_failures_block = True
            in_durations_block = False
            continue

        # ── Detect entry into the durations block ─────────────────────────
        if _DURATIONS_HEADER_RE.match(stripped):
            in_durations_block = True
            in_failures_block = False
            continue

        # ── Inside durations block: accumulate per-test timing ────────────
        if in_durations_block:
            dur_match = _DURATIONS_LINE_RE.match(stripped)
            if dur_match:
                dur_val = float(dur_match.group(1))
                test_name = dur_match.group(3)
                durations_accum[test_name] = durations_accum.get(test_name, 0.0) + dur_val
                continue
            # Skip the hidden-durations info line (e.g. "(15 durations < 0.005s hidden...)")
            if stripped.startswith("(") and "durations" in stripped:
                continue
            # Any non-empty line that doesn't match a duration entry ends the block
            if stripped and not stripped.startswith("="):
                in_durations_block = False

        # ── Inside FAILURES block: grab test name and error message ───────
        if in_failures_block:
            # Exit the failures block when we hit a separator line (=== ... ===)
            # This ensures the final summary line is not swallowed.
            if stripped.startswith("===") and stripped.endswith("==="):
                in_failures_block = False
                # Fall through so this line is processed by the summary handler below
            else:
                name_match = _FAILURE_NAME_RE.match(line)
                if name_match:
                    # Strip pytest param suffix ("[chromium]") so the name
                    # matches the results_by_name key (which drops it too).
                    current_failed_name = name_match.group(1).split("[", 1)[0]
                    continue

                if current_failed_name and current_failed_name in results_by_name:
                    if line.strip():
                        failure_lines.setdefault(current_failed_name, []).append(line.strip())
                    assertion_match = _ASSERTION_RE.match(line)
                    if assertion_match:
                        existing = results_by_name[current_failed_name].error_message
                        if not existing:
                            results_by_name[current_failed_name].error_message = assertion_match.group(2)
                    elif line.startswith("E   "):
                        existing = results_by_name[current_failed_name].error_message
                        if existing:
                            results_by_name[current_failed_name].error_message = existing + "\n" + line.strip()
                        else:
                            results_by_name[current_failed_name].error_message = line.strip()
                continue

        # ── PASSED / FAILED test lines ────────────────────────────────────
        passed_match = _PASSED_RE.search(line)
        if passed_match:
            file_path, name = passed_match.group(1), passed_match.group(2)
            duration = _parse_duration(passed_match.group(3), passed_match.group(4))
            results_by_name[name] = TestResult(
                name=name,
                status="passed",
                duration=duration,
                error_message="",
                file_path=file_path,
            )
            continue

        failed_match = _FAILED_RE.search(line)
        if failed_match:
            file_path, name = failed_match.group(1), failed_match.group(2)
            duration = _parse_duration(failed_match.group(3), failed_match.group(4))
            results_by_name[name] = TestResult(
                name=name,
                status="failed",
                duration=duration,
                error_message="",
                file_path=file_path,
            )
            continue

        skipped_match = _SKIPPED_RE.search(line)
        if skipped_match:
            file_path, name = skipped_match.group(1), skipped_match.group(2)
            duration = _parse_duration(skipped_match.group(3), skipped_match.group(4))
            results_by_name[name] = TestResult(
                name=name,
                status="skipped",
                duration=duration,
                error_message="",
                file_path=file_path,
            )
            continue

        # ── Inline error: "FAILED path::name - ErrorType: detail" ─────────
        error_match = _ERROR_RE.search(line)
        if error_match:
            name, message = error_match.group(1), error_match.group(2)
            name_base = name.split("[")[0]
            if name_base in results_by_name and not results_by_name[name_base].error_message:
                results_by_name[name_base].error_message = message
            continue

        # ── Final summary line ─────────────────────────────────────────────
        if _SUMMARY_LINE_RE.search(line):
            passed_m = _PASSED_COUNT_RE.search(line)
            failed_m = _FAILED_COUNT_RE.search(line)
            skipped_m = _SKIPPED_COUNT_RE.search(line)
            error_m = _ERROR_COUNT_RE.search(line)
            dur_m = re.search(r"in ([\d.]+)s", line)
            if passed_m:
                run.passed = int(passed_m.group(1))
            if failed_m:
                run.failed = int(failed_m.group(1))
            if skipped_m:
                run.skipped = int(skipped_m.group(1))
            if error_m:
                run.errors = int(error_m.group(1))
            if dur_m:
                run.duration = float(dur_m.group(1))

    # Apply accumulated durations from the --durations section (these override
    # inline durations because they are the authoritative per-phase timings).
    for name, dur in durations_accum.items():
        # Strip parametrize markers like [chromium] from the duration line's
        # test name, because results_by_name keys are stored without them.
        base_name = name.split("[")[0]
        if base_name in results_by_name:
            results_by_name[base_name].duration = dur

    # A failed test whose traceback is plain prose (the generated conftest's
    # journey summary, for example) has no AssertionError/E line. Keep its first
    # non-empty failure line instead of losing the reason.
    for failed_name, lines in failure_lines.items():
        result = results_by_name.get(failed_name)
        if result is not None and result.status == "failed" and not result.error_message and lines:
            result.error_message = "\n".join(lines)[:2000]

    run.results = list(results_by_name.values())
    run.partial_pass = sum(1 for r in run.results if r.status == "partial_pass")

    if run.passed + run.failed == 0 and len(run.results) > 0:
        # Summary line wasn't parsed — derive counts from per-test entries
        run.passed = sum(1 for r in run.results if r.status == "passed")
        run.failed = sum(1 for r in run.results if r.status == "failed")
        run.skipped = sum(1 for r in run.results if r.status == "skipped")

    # Always derive total from the authoritative counts so Total == Passed + Failed + Skipped
    run.total = run.passed + run.failed + run.skipped

    return run


def parse_pytest_junit_xml(path: str | Path) -> RunResult | None:
    """Parse pytest's own JUnit XML into the same RunResult shape.

    The structured file is the authoritative per-test source when console output
    was quiet (``-q``, as the CI action's default ``pytest-args`` is) or otherwise
    has no verbose result lines. Parameter suffixes such as ``[chromium]`` are
    stripped from names to match ``parse_pytest_output``. Returns ``None`` when
    the file is missing, unreadable or not valid JUnit XML.
    """
    target = Path(path)
    try:
        root = ET.parse(target).getroot()
    except OSError, ET.ParseError:
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    if root.tag != "testsuite" and not suites:
        return None
    cases = [case for suite in suites for case in suite.findall("testcase")]
    results: list[TestResult] = []
    duration = 0.0
    for suite in suites:
        try:
            duration += float(suite.get("time", 0.0) or 0.0)
        except ValueError:
            pass
    for case in cases:
        raw_name = (case.get("name") or "unknown").strip()
        name = re.sub(r"\[[^\]]*\]$", "", raw_name).strip() or raw_name
        classname = (case.get("classname") or "").strip()
        file_path = classname.replace(".", "/") + ".py" if classname else ""
        try:
            case_duration = float(case.get("time", 0.0) or 0.0)
        except ValueError:
            case_duration = 0.0
        failure = case.find("failure")
        error = case.find("error")
        skipped = case.find("skipped")
        if failure is not None:
            status = "failed"
            message = (failure.get("message") or (failure.text or "").strip())[:2000]
        elif error is not None:
            status = "error"
            message = (error.get("message") or (error.text or "").strip())[:2000]
        elif skipped is not None:
            status = "skipped"
            message = (skipped.get("message") or (skipped.text or "").strip())[:2000]
        else:
            status = "passed"
            message = ""
        results.append(
            TestResult(
                name=name,
                status=status,
                duration=case_duration,
                error_message=message,
                file_path=file_path,
            )
        )
    if duration == 0.0 and cases:
        duration = sum(result.duration for result in results)
    return RunResult(
        results=results,
        total=len(results),
        passed=sum(1 for result in results if result.status == "passed"),
        failed=sum(1 for result in results if result.status == "failed"),
        skipped=sum(1 for result in results if result.status == "skipped"),
        errors=sum(1 for result in results if result.status == "error"),
        duration=duration,
        raw_output="",
        partial_pass=0,
    )


def format_pytest_output_for_display(raw: str, max_lines: int = 80) -> str:
    """Return a concise, high-signal pytest output snippet for UI display."""
    if not raw.strip():
        return ""

    kept_lines: list[str] = []
    seen_lines: set[str] = set()
    interesting_patterns = (
        "::test_",
        "FAILURES",
        "FAILED ",
        "AssertionError",
        "Error:",
        "Exception:",
        "TimeoutError:",
        "NameError:",
        "ERROR collecting",
        "short test summary info",
    )

    for line in raw.splitlines():
        clean_line = line.strip()
        if not clean_line:
            continue
        if clean_line.startswith(("platform ", "rootdir:", "plugins:", "configfile:", "cachedir:")):
            continue
        if clean_line.startswith(("Name ", "TOTAL ", "coverage:")):
            continue
        if clean_line.startswith(
            ("---------- coverage:", "----------- coverage:", "====================================")
        ):
            if "FAILURES" not in clean_line and "short test summary info" not in clean_line:
                continue

        is_interesting = any(pattern in clean_line for pattern in interesting_patterns)
        if not is_interesting and re.search(r"\b\d+\s+(passed|failed|error|errors)\b.*\bin\s+\d+\.\d+s", clean_line):
            is_interesting = True

        if is_interesting and clean_line not in seen_lines:
            kept_lines.append(clean_line)
            seen_lines.add(clean_line)

    if not kept_lines:
        fallback_lines = [line.strip() for line in raw.splitlines() if line.strip()]
        return "\n".join(fallback_lines[-max_lines:])

    return "\n".join(kept_lines[:max_lines])
