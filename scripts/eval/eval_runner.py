"""eval_runner.py — Orchestrates eval harness runs.

Handles three stages:
  1. Static validation: parse generated code, compare against golden keys
  2. Test execution: run generated tests via pytest (optional, --full mode)
  3. Persistence: write results to SQLite eval_runs table

Pure orchestration — delegates to eval_metrics.py and golden_validator.py.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import subprocess
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eval_metrics import HarnessReport, StoryResult, count_false_greens
from golden_validator import load_golden_key, load_verdict_map, validate_dataset

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# SQLite eval_runs table
# ---------------------------------------------------------------------------

_EVAL_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS eval_runs (
    run_id      TEXT PRIMARY KEY,
    story_id    TEXT NOT NULL,
    site        TEXT NOT NULL,
    placeholders_total   INTEGER NOT NULL DEFAULT 0,
    placeholders_correct INTEGER NOT NULL DEFAULT 0,
    resolution_accuracy  REAL NOT NULL DEFAULT 0.0,
    test_pass_rate       REAL NOT NULL DEFAULT 0.0,
    false_positive_rate  REAL NOT NULL DEFAULT 0.0,
    skeleton_completeness REAL NOT NULL DEFAULT 0.0,
    generation_duration  REAL NOT NULL DEFAULT 0.0,
    mode         TEXT NOT NULL DEFAULT 'static',
    raw_report   TEXT,
    created_at   TEXT NOT NULL,
    pipeline     TEXT NOT NULL DEFAULT 'linear',
    generation_mode TEXT NOT NULL DEFAULT 'captured',
    rag_enabled  INTEGER NOT NULL DEFAULT 0,
    pom_mode     INTEGER NOT NULL DEFAULT 0,
    provider     TEXT NOT NULL DEFAULT '',
    model        TEXT NOT NULL DEFAULT '',
    git_commit   TEXT NOT NULL DEFAULT '',
    temperature_sent REAL,
    server_defaults  TEXT,
    thinking         TEXT,
    verified_by_element INTEGER NOT NULL DEFAULT 0,
    verified_by_page    INTEGER NOT NULL DEFAULT 0,
    unverified          INTEGER NOT NULL DEFAULT 0,
    -- j-0273: one place for every run, with its leg identity and its settings.
    -- All nullable on purpose: NULL means "this run did not record it" and must
    -- never be read as a measured empty value.
    run_group    TEXT,
    -- d-0137: dataset_key covers the sorted story ids AND the golden content
    -- (each placeholder's action, description, expected locator and tolerance
    -- selectors). An edited golden file therefore yields a NEW key, so a leg
    -- scored before the edit refuses to compare with one scored after it. A
    -- key built from story ids alone is prefixed "ids:" and never matches.
    dataset_key  TEXT,
    -- Placeholders the dataset held (read from the golden files), never the
    -- run's own numerator: a run that missed a story must not look smaller.
    dataset_size INTEGER,
    rag_store    TEXT,
    run_settings TEXT,
    -- e2e (j-0480): buyer product-path columns; NULL/0 on older modes.
    conditions_total INTEGER,
    conditions_covered INTEGER,
    tests_generated INTEGER,
    tests_failed INTEGER,
    tests_errors INTEGER,
    execution_duration_s REAL
)
"""


def _story_test_filename(story_id: str) -> str:
    """B-094: one emitted test file per STORY, never per site.

    Two golden stories can share a site (eval-007 and eval-008 both target
    banking_mock). Naming the file ``test_<site>.py`` made the later story
    overwrite the earlier one, and the executor then ran one story's tests
    under both labels. Slugify the story id instead so each story owns a file.
    """
    slug = re.sub(r"[^a-z0-9]+", "_", story_id.lower()).strip("_")
    return f"test_{slug}.py"


_EVAL_INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_eval_runs_story ON eval_runs(story_id)"
# j-0273: the leg is the unit the owner compares, so it needs to be cheap to
# select. Without this index a group lookup scans the whole table.
_EVAL_GROUP_INDEX_SQL = "CREATE INDEX IF NOT EXISTS idx_eval_runs_group ON eval_runs(run_group)"


def persist_policy_error(mode: str, no_persist: bool, run_group: str | None) -> str | None:
    """Return why this run may not be started as asked, or ``None`` if it may.

    The owner wants one place for every run (j-0273). ``--no-persist`` was built
    to keep the cheap static CI check from filling ``eval_runs`` with model-less
    rows, and that is still its only honest use. A run that spends a model and a
    live site is a measurement someone will quote later, so it must be stored:

    * ``--no-persist`` is refused for ``full`` and ``resolver``. ``static`` keeps
      it, because that is what ``scripts/gate_full.py`` gate 3 needs.
    * A persisting ``full``/``resolver`` run must name its leg (``--run-group``).
      Without a group a leg is nine unrelated rows, which is exactly what the
      four 2026-11-04 legs became when they ran with ``--no-persist``.

    Returns one sentence naming the rule and the fix, so the CLI prints it as-is.
    """
    model_bearing = mode in ("full", "resolver", "e2e")
    if no_persist and model_bearing:
        return (
            f"--no-persist is not allowed with --mode {mode}: a model-bearing run is a "
            "measurement someone will quote, so it must land in eval_runs. Run it without "
            "--no-persist and name the leg with --run-group <id>."
        )
    if model_bearing and not no_persist and not (run_group or "").strip():
        return (
            f"--mode {mode} must carry --run-group <id> (e.g. --run-group 2026-11-04-leg1). "
            "Without a group the leg's rows cannot be selected or compared."
        )
    return None


def _golden_fingerprint(data: dict[str, Any]) -> str:
    """The golden content a dataset key must cover (d-0137, d-0149).

    Story ids alone cannot see an edit to an expected locator, so a pair that
    should be refused compared as the same sample. This is one line per
    criterion plus one line per placeholder: what the run was asked to hit.
    Order is the file's own, so a reordered file is a different key too.

    d-0149: the page fields are part of "what it was asked to hit". Two datasets
    that differ only in which page a target sits on are different samples - the
    same locator on another page is a different claim - so ``target_page`` and
    ``outcome_page`` are hashed per placeholder alongside the action, the
    description, the locator and the tolerances. Consequence: every key computed
    before this line existed is stale, including the eight legs already in the
    store; they are refused until they are re-keyed from their kept evidence.
    """
    parts: list[str] = []
    resolutions = data.get("golden_resolutions")
    for criterion in resolutions if isinstance(resolutions, list) else []:
        if not isinstance(criterion, dict):
            continue
        parts.append(f"c{criterion.get('criterion_index') or 0}")
        placeholders = criterion.get("placeholders")
        for placeholder in placeholders if isinstance(placeholders, list) else []:
            if not isinstance(placeholder, dict):
                continue
            tolerance = placeholder.get("tolerance_selectors")
            parts.append(
                "|".join(
                    (
                        str(placeholder.get("action", "")),
                        str(placeholder.get("description", "")),
                        str(placeholder.get("expected_locator", "")),
                        ",".join(str(item) for item in tolerance) if isinstance(tolerance, list) else "",
                        str(placeholder.get("target_page", "")),
                        str(placeholder.get("outcome_page", "")),
                    )
                )
            )
    return "\n".join(parts)


def dataset_key(dataset_dir: Path) -> str | None:
    """A stable identity for the SAMPLE a run was scored on (d-0137).

    Two runs whose golden files differ are scores on different samples and must
    not be compared - and "differ" includes an edited expected locator, not only
    a changed story set. The key therefore hashes the sorted story ids AND
    their golden content (see :func:`_golden_fingerprint`). Adding, removing or
    renaming a story changes it; so does any change to what a placeholder is
    expected to hit. A long key is fine; a silently comparable pair is not.

    Story ids, not filenames: a run rebuilt from kept evidence re-scores against
    a dataset directory, so both sides read the same content.
    """
    entries: list[str] = []
    try:
        for path in sorted(dataset_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            story_id = str(data.get("id") or path.stem)
            entries.append(f"{story_id}\n{_golden_fingerprint(data)}")
    except OSError, ValueError:
        return None
    if not entries:
        return None
    digest = hashlib.sha256("\n\n".join(entries).encode("utf-8")).hexdigest()[:12]
    return f"{len(entries)}:{digest}"


def dataset_key_from_story_ids(story_ids: list[str] | tuple[str, ...]) -> str | None:
    """A story-ids-only key, for the one case where the golden files are gone.

    d-0137: ids alone cannot see an edited expected locator, so this key is
    prefixed ``ids:`` and can never equal a golden-content key. That makes a
    comparison against a normally-keyed leg a refusal instead of a false match.
    """
    ids = sorted({str(sid) for sid in story_ids if str(sid).strip()})
    if not ids:
        return None
    digest = hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()[:12]
    return f"ids:{len(ids)}:{digest}"


def describe_model(provider: str | None, model: str | None) -> str:
    """Render the model a run used, or say it is unknown.

    The ``model`` column is NOT NULL DEFAULT '' (it predates this change), so an
    unrecorded model is an empty string in the row. It must never print as an
    empty string - a reader would take that for a model named "".
    """
    name = (model or "").strip()
    endpoint = (provider or "").strip()
    if name and endpoint:
        return f"{name} ({endpoint})"
    if name:
        return name
    if endpoint:
        return f"unknown model ({endpoint})"
    return "unknown"


def _dataset_size(dataset_dir: Path) -> int | None:
    """Placeholders the dataset holds right now, or ``None`` when unreadable.

    Read from the golden files, never from the run's own numerator: a run that
    missed a story must not look like a smaller dataset.
    """
    try:
        from gate_record import dataset_placeholder_count
    except ImportError:  # importing eval_runner without scripts/eval on sys.path
        return None
    return dataset_placeholder_count(dataset_dir) or None


def _get_git_commit() -> str:
    """Return the current git HEAD commit hash, or empty string on failure."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def _ensure_eval_table(conn: sqlite3.Connection) -> None:
    """Create eval_runs table and index if they don't exist.

    Newer columns (temperature_sent, server_defaults, thinking) are added to
    pre-existing databases via ALTER TABLE so historical rows keep NULL
    (accurate: the delivered sampling config was unknown for those runs).
    """
    conn.execute(_EVAL_SCHEMA_SQL)
    conn.execute(_EVAL_INDEX_SQL)
    for column_decl in (
        "temperature_sent REAL",
        "server_defaults TEXT",
        "thinking TEXT",
        # B-093: the verification split, queryable without parsing raw_report.
        "verified_by_element INTEGER NOT NULL DEFAULT 0",
        "verified_by_page INTEGER NOT NULL DEFAULT 0",
        "unverified INTEGER NOT NULL DEFAULT 0",
        # j-0273: leg identity + the settings a leg ran at. No default: an
        # existing row honestly has no group, and the readers say so instead of
        # inventing one.
        "run_group TEXT",
        # d-0137: ids + golden content; see the CREATE TABLE comment above.
        "dataset_key TEXT",
        # Placeholders the dataset held, never the run's numerator.
        "dataset_size INTEGER",
        "rag_store TEXT",
        "run_settings TEXT",
        # e2e: buyer product-path metrics (j-0480).
        "conditions_total INTEGER",
        "conditions_covered INTEGER",
        "tests_generated INTEGER",
        "tests_failed INTEGER",
        "tests_errors INTEGER",
        "execution_duration_s REAL",
    ):
        try:
            conn.execute(f"ALTER TABLE eval_runs ADD COLUMN {column_decl}")
        except sqlite3.OperationalError:
            pass  # column already exists (fresh table or previously migrated)
    conn.execute(_EVAL_GROUP_INDEX_SQL)
    # B-093: per-criterion rows live in the SAME database, beside eval_runs.
    from eval_criteria import ensure_criteria_table

    ensure_criteria_table(conn)
    conn.commit()


# ---------------------------------------------------------------------------
# Static validation
# ---------------------------------------------------------------------------


def run_static_validation(
    dataset_dir: Path,
    code_map: dict[str, str],
    durations: dict[str, float] | None = None,
    verdict_map: dict[str, list[dict[str, Any]]] | None = None,
) -> list[StoryResult]:
    """Run static validation against golden keys (no browser needed).

    Args:
        dataset_dir: Path to scripts/eval/dataset/
        code_map: Dict mapping story_id to generated Python code string.
        durations: Optional dict mapping story_id to generation duration in seconds.
        verdict_map: Optional story_id -> per-criterion verification verdicts
            (B-100). A story without one reports unverified with a reason.

    Returns:
        List of StoryResult, one per story.
    """
    return validate_dataset(dataset_dir, code_map, durations or {}, verdict_map or {})


# ---------------------------------------------------------------------------
# Test execution (--full mode)
# ---------------------------------------------------------------------------

# B-061: exact marker returned when the pytest subprocess is killed by its
# timeout. Callers compare against this (never against a re-typed literal) so
# "run killed by timeout" can be reported distinctly from "zero tests ran".
PYTEST_TIMEOUT_MARKER = "pytest execution timed out"


# Plain (non-xdist) shape: ``path::test_01_login[chromium] PASSED [ 16%]``.
_PYTEST_TEST_LINE_RE = re.compile(
    r"^(?:\S+::)?(test_\d+_\w+)(?:\[[^\]]*\])?\s+(PASSED|FAILED|SKIPPED|ERROR)\b",
    re.MULTILINE,
)
# xdist shape — the outcome prints BEFORE the node id:
# ``[gw0] [ 33%] PASSED path::test_01_login[chromium]``. pytest.ini enables
# ``-n 4``, so this is the shape the harness normally sees.
_PYTEST_XDIST_LINE_RE = re.compile(
    r"\[gw\d+\].*?\b(PASSED|FAILED|SKIPPED|ERROR)\b\s+\S*::(test_\d+_\w+)(?:\[[^\]]*\])?",
    re.MULTILINE,
)


def _parse_per_test_results(output: str) -> dict[str, str]:
    """Map test function name -> pytest outcome from -v console output.

    Handles both the plain and the xdist line shapes. This is the FALLBACK:
    ``_parse_junit_xml`` is preferred, because under xdist the outcome and
    the node id are on different lines and console scraping is fragile — a
    silent miss here made every false green read as zero (B-093).
    """
    results: dict[str, str] = {}
    for name, outcome in _PYTEST_TEST_LINE_RE.findall(output):
        results[name] = outcome
    for outcome, name in _PYTEST_XDIST_LINE_RE.findall(output):
        results[name] = outcome
    return results


def _parse_junit_xml(xml_path: Path) -> dict[str, str]:
    """Map test function name -> outcome from a pytest JUnit XML report.

    Machine-readable and independent of the console format, so it is the
    primary source for per-test outcomes. Returns an empty map on any parse
    failure — callers must treat "empty" as "unknown", never as "all clear".
    """
    import xml.etree.ElementTree as ET

    results: dict[str, str] = {}
    try:
        tree = ET.parse(xml_path)
    except OSError, ET.ParseError:
        return results
    for case in tree.iter("testcase"):
        name = re.sub(r"\[[^\]]*\]$", "", case.get("name") or "").strip()
        if not name:
            continue
        if case.find("skipped") is not None:
            results[name] = "SKIPPED"
        elif case.find("failure") is not None or case.find("error") is not None:
            results[name] = "FAILED"
        else:
            results[name] = "PASSED"
    return results


# pytest's own final summary line, e.g.
#   "======= 4 passed, 2 failed in 131.00s (0:02:11) ======="
# Anchored on purpose (d-0050): a test that prints its own journey summary
# ("...: 1 ran, 0 passed.") must never satisfy this, and the LAST match wins
# because pytest's summary is the last line of the run.
_PYTEST_SUMMARY_RE = re.compile(r"^=+\s*(?P<body>\S.*?)\s+in\s+[\d.]+s[^=]*=+\s*$")
_COUNT_RE = {
    "passed": re.compile(r"(\d+)\s+passed"),
    "failed": re.compile(r"(\d+)\s+failed"),
    "skipped": re.compile(r"(\d+)\s+skipped"),
}


def _counts_from_junit(xml_path: Path) -> tuple[int, int, int, int] | None:
    """(total, passed, failed, skipped) from the JUnit XML, or None if unusable.

    The primary source (d-0050): one <testcase> per executed test, and the
    outcome is an element, so no console text can confuse it.
    """
    import xml.etree.ElementTree as ET

    try:
        cases = list(ET.parse(xml_path).iter("testcase"))
    except OSError, ET.ParseError:
        return None
    if not cases:
        return None
    failed = sum(1 for c in cases if c.find("failure") is not None or c.find("error") is not None)
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    total = len(cases)
    return (total, total - failed - skipped, failed, skipped)


def _counts_from_log(output: str) -> tuple[int, int, int, int, float]:
    """Counts from pytest's FINAL summary line only; (0, 0, 0, 0, 0.0) if absent.

    The fallback (d-0050). It reads the last anchored summary line, not the
    first line containing "N passed": a generated test can print its own
    journey summary, and one did - eval-002 reported 0 tests while its JUnit
    held 6.
    """
    for line in reversed(output.splitlines()):
        match = _PYTEST_SUMMARY_RE.match(line.strip())
        if match is None:
            continue
        body = match.group("body")
        passed = int(m.group(1)) if (m := _COUNT_RE["passed"].search(body)) else 0
        failed = int(m.group(1)) if (m := _COUNT_RE["failed"].search(body)) else 0
        skipped = int(m.group(1)) if (m := _COUNT_RE["skipped"].search(body)) else 0
        duration_m = re.search(r"in\s+([\d.]+)s", line)
        duration = float(duration_m.group(1)) if duration_m else 0.0
        return (passed + failed + skipped, passed, failed, skipped, duration)
    return (0, 0, 0, 0, 0.0)


def _test_counts(xml_path: Path, output: str) -> tuple[int, int, int, int, float, str]:
    """(total, passed, failed, skipped, duration, source) for one pytest run.

    Source is "junit" when the XML answered, "log" when only the console did,
    and "none" when neither did - the run record says which, so a zero can be
    told apart from a parse miss (B-093 / d-0050).
    """
    log_counts = _counts_from_log(output)
    duration = log_counts[4]
    junit_counts = _counts_from_junit(xml_path)
    if junit_counts is not None:
        total, passed, failed, skipped = junit_counts
        return (total, passed, failed, skipped, duration, "junit")
    if log_counts[0]:
        return (*log_counts, "log")
    return (0, 0, 0, 0, duration, "none")


def _counts_from_outcomes(per_test: dict[str, str]) -> tuple[int, int, int, int]:
    """(total, passed, failed, skipped) from per-test outcomes alone.

    Used on the killed path (d-0084), where there is no finished JUnit file to
    count: the outcomes pytest had already reported are the only truth there is,
    and they must be counted rather than discarded.
    """
    total = len(per_test)
    failed = sum(1 for outcome in per_test.values() if outcome in ("FAILED", "ERROR"))
    skipped = sum(1 for outcome in per_test.values() if outcome == "SKIPPED")
    return total, total - failed - skipped, failed, skipped


#: ``def test_...`` - how many tests a file carries, for the "not run" count.
#: The emitted tests are one function per test (checked against the committed
#: 2026-10-31 evidence: eval-005 carries 10 functions and 10 skeletons), so this
#: is exact for them. A parametrised file would undercount: the field is named
#: ``tests_collected`` and the note says how it was taken.
_COLLECTED_TEST_RE = re.compile(r"^def (test_\w+)\s*\(", re.MULTILINE)


def _collected_tests(test_file: Path) -> int | None:
    """How many test functions the file defines; None when it cannot be read.

    None, not 0: an unreadable file means the count is unknown, and "0 not run"
    would be a clean-looking invention (t-1163).
    """
    try:
        return len(_COLLECTED_TEST_RE.findall(test_file.read_text(encoding="utf-8", errors="replace")))
    except OSError:
        return None


def _partial_output(exc: subprocess.TimeoutExpired) -> str:
    """Whatever the killed process had written to stdout/stderr before the kill."""
    parts: list[str] = []
    for stream in (exc.stdout, exc.stderr):
        if stream is None:
            continue
        parts.append(stream.decode("utf-8", "replace") if isinstance(stream, bytes) else str(stream))
    return "".join(parts)


def _write_partial_junit(path: Path, per_test: dict[str, str], *, limit_s: float) -> None:
    """Write a JUnit XML for the tests a killed run managed to report (d-0084).

    pytest writes its XML at the end of the session, so a run killed by the
    per-file clock leaves none - and the record then said zero tests ran. The
    console has already said which tests passed or failed before the kill, so
    this turns that into the same evidence shape a clean run keeps: a re-score
    on the kept ``junit/`` sees those outcomes instead of nothing.

    Only the tests that reported get an entry. The ones that never ran are
    absent here and counted as ``tests_not_run`` on the story - never as zero
    tests executed.
    """
    import xml.etree.ElementTree as ET

    root = ET.Element("testsuites")
    failures = sum(1 for outcome in per_test.values() if outcome in ("FAILED", "ERROR"))
    suite = ET.SubElement(
        root,
        "testsuite",
        name="pytest",
        tests=str(len(per_test)),
        failures=str(failures),
        errors="0",
    )
    for name, outcome in sorted(per_test.items()):
        case = ET.SubElement(suite, "testcase", classname="pytest", name=name)
        if outcome in ("FAILED", "ERROR"):
            failure = ET.SubElement(
                case,
                "failure",
                message=f"killed at the per-file clock ({limit_s:g}s) after this test reported",
            )
            failure.text = "the run was killed at the per-file clock; this is the outcome pytest had already reported"
        elif outcome == "SKIPPED":
            ET.SubElement(case, "skipped", message="reported before the run was killed")
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def run_generated_tests(
    test_file: Path,
    pytest_timeout: float = 120.0,
    *,
    junit_dir: Path | None = None,
    log_dir: Path | None = None,
    count_source_out: dict[str, str] | None = None,
    timeout_out: dict[str, Any] | None = None,
) -> tuple[int, int, int, int, float, str, dict[str, str]]:
    """Execute a single test file via pytest and parse results.

    Args:
        test_file: The emitted test file to execute.
        pytest_timeout: Per-file timeout in seconds.
        junit_dir: When given, keep the JUnit XML here (B-093: the per-test
            outcomes are the evidence a re-score needs; the tempdir is deleted).
        log_dir: When given, keep the raw pytest output here.

    Returns:
        (total, passed, failed, skipped, duration, raw_output, per_test)
        where ``per_test`` maps test function name -> PASSED/FAILED/SKIPPED.
    """
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        xml_path = Path(tmpdir) / "results.xml"
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            str(test_file),
            "-v",
            "--tb=short",
            f"--junitxml={xml_path}",
            "--override-ini=log_cli_level=ERROR",
        ]
        started = time.monotonic()
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=pytest_timeout + 30,
            )
        except subprocess.TimeoutExpired as exc:
            # B-061: the marker, not a zero count, carries the truth here.
            # d-0084: but a killed run is evidence, not absence. Keep what the
            # tests that DID run reported - their console output, their JUnit
            # entries, their outcomes - and let the caller count the rest as
            # "not run" rather than as "zero executed".
            limit_s = pytest_timeout + 30
            elapsed_s = round(time.monotonic() - started, 1)
            partial = _partial_output(exc)
            per_test = _parse_per_test_results(partial)
            total, passed, failed, skipped = _counts_from_outcomes(per_test)
            if junit_dir is not None:
                _write_partial_junit(junit_dir / f"{test_file.stem}.xml", per_test, limit_s=limit_s)
            if log_dir is not None:
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / f"{test_file.stem}.log").write_text(partial, encoding="utf-8")
            if count_source_out is not None:
                count_source_out["source"] = "log" if per_test else "none"
            if timeout_out is not None:
                timeout_out.update(
                    {
                        "killed": True,
                        "clock": "per-file",
                        "limit_s": limit_s,
                        "elapsed_s": elapsed_s,
                        "tests_collected": _collected_tests(test_file),
                        "tests_run": total,
                    }
                )
            return (total, passed, failed, skipped, elapsed_s, PYTEST_TIMEOUT_MARKER, per_test)
        output = result.stdout + result.stderr
        # JUnit XML is the primary source; console parsing is the fallback.
        per_test = _parse_junit_xml(xml_path)
        if junit_dir is not None:
            junit_dir.mkdir(parents=True, exist_ok=True)
            (junit_dir / f"{test_file.stem}.xml").write_text(xml_path.read_text(encoding="utf-8"), encoding="utf-8")
        # d-0131: read the counts while the XML still exists. ``xml_path`` is inside
        # the tempdir, so calling this after the ``with`` block let every live run
        # fall through to the console and record source "log" - the "junit" branch
        # could never appear.
        total, passed, failed, skipped, duration, count_source = _test_counts(xml_path, output)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"{test_file.stem}.log").write_text(output, encoding="utf-8")

    if count_source_out is not None:
        count_source_out["source"] = count_source

    if not per_test:
        per_test = _parse_per_test_results(output)

    return (total, passed, failed, skipped, duration, output, per_test)


def run_full_validation(
    dataset_dir: Path,
    code_map: dict[str, str],
    durations: dict[str, float] | None = None,
    test_files: dict[str, Path] | None = None,
    pytest_timeout: float = 120.0,
    on_story: Callable[[str], None] | None = None,
    verdict_map: dict[str, list[dict[str, Any]]] | None = None,
    evidence_dir: Path | None = None,
    outcomes_out: dict[str, dict[str, str]] | None = None,
) -> list[StoryResult]:
    """Run full validation: static + test execution.

    Args:
        dataset_dir: Path to scripts/eval/dataset/
        code_map: Dict mapping story_id to generated Python code string.
        durations: Optional dict mapping story_id to generation duration.
        test_files: Optional dict mapping story_id to Path of generated test file.
            If provided, tests are executed via pytest.
        pytest_timeout: Timeout for each pytest run in seconds.
        on_story: Optional per-story hook called with ``story_id`` before its
            tests execute (used to serve the correct localhost-mock root).
        verdict_map: Optional story_id -> per-criterion verification verdicts
            (B-100). Missing stories report unverified with a reason.
        evidence_dir: When given, keep the per-test outcomes (``junit/``) and the
            raw pytest output (``pytest/``) here, so a re-score needs no run.
        outcomes_out: When given, filled with story_id -> per-test outcomes, so
            the caller can give each criterion row its own test's outcome (B-093).

    Returns:
        List of StoryResult with both resolution and test metrics populated.
    """
    # Stage 1: Static validation
    results = validate_dataset(dataset_dir, code_map, durations or {}, verdict_map or {})

    # Stage 2: Test execution (if files provided)
    if test_files is None:
        return results

    for story in results:
        test_file = test_files.get(story.story_id)
        if test_file is None or not test_file.exists():
            logger.info("No test file for %s — static validation only (no execution)", story.story_id)
            continue

        if on_story is not None:
            on_story(story.story_id)

        logger.info("Executing tests for %s: %s", story.story_id, test_file)
        # Keep the JUnit XML and raw output only when an evidence dir is set, so
        # the call is unchanged for every existing caller and test double.
        keep: dict[str, Path] = {}
        if evidence_dir is not None:
            keep = {"junit_dir": evidence_dir / "junit", "log_dir": evidence_dir / "pytest"}
        count_source: dict[str, str] = {}
        timeout_info: dict[str, Any] = {}
        total, passed, failed, skipped, duration, raw_output, per_test = run_generated_tests(
            test_file,
            pytest_timeout=pytest_timeout,
            count_source_out=count_source,
            timeout_out=timeout_info,
            **keep,
        )

        # B-061: a timeout is its own state — the report must say so instead of
        # printing "Tests executed: 0" (identical to the missing-conftest trap).
        # d-0084: and it must say what the killed run managed to do. "Killed"
        # alone still reads as "nothing ran"; the three counts below are what
        # make "killed after 4 of 10" sayable, with the tests that DID run kept.
        killed = raw_output.strip() == PYTEST_TIMEOUT_MARKER
        story.tests_timed_out = killed
        story.tests_executed = total
        story.tests_passed = passed
        story.tests_failed = failed
        story.tests_skipped = skipped  # t-1240: computed, and no longer dropped
        story.tests_count_source = count_source.get("source", "")
        if killed:
            collected = timeout_info.get("tests_collected")
            story.tests_collected = collected if isinstance(collected, int) else None
            story.tests_not_run = max(collected - total, 0) if isinstance(collected, int) else None
            story.tests_kill_clock = str(timeout_info.get("clock") or "")
            story.tests_kill_limit_s = timeout_info.get("limit_s")
            story.tests_kill_elapsed_s = timeout_info.get("elapsed_s")
        else:
            story.tests_not_run = 0
        if outcomes_out is not None:
            outcomes_out[story.story_id] = per_test

        # Gate 2 (B-093): a false green is a criterion whose golden ASSERT the
        # generated code does not satisfy AND whose own test function PASSED.
        # The rule lives in eval_metrics.count_false_greens so a re-score on the
        # kept outcomes applies exactly the same rule (see eval_evidence.py).
        if test_file is not None:
            code = code_map.get(story.story_id, "")
            # A missing per-test map must never read as "nothing to report" —
            # that silently certifies a run as clean. count_false_greens falls
            # back to the conservative story-level rule, so say so loudly.
            if not per_test and total > 0:
                logger.warning(
                    "No per-test outcomes parsed for %s — falling back to story-level "
                    "false-green attribution (may over-count)",
                    story.story_id,
                )
            story.tests_false_positive = count_false_greens(story, code, per_test, passed)
        else:
            story.tests_false_positive = 0

    return results


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def persist_results(
    db_path: Path,
    stories: list[StoryResult],
    mode: str = "static",
    *,
    pipeline: str = "linear",
    generation_mode: str = "captured",
    rag_enabled: bool | None = None,
    pom_mode: bool = False,
    provider: str = "",
    model: str = "",
    git_commit: str = "",
    temperature_sent: float | None = None,
    server_defaults: str = "",
    # None = "not reported by the server" (the linear pipeline leaves it
    # None); the SQLite TEXT column stores it as NULL. Same pattern as
    # temperature_sent above — do not collapse to "" (that erases the
    # "unknown" state).
    thinking: str | None = "",
    code_map: dict[str, str] | None = None,
    outcomes: dict[str, dict[str, str]] | None = None,
    run_group: str | None = None,
    dataset_key: str | None = None,
    dataset_size: int | None = None,
    rag_store: str | None = None,
    run_settings: str | None = None,
    created_at: str | None = None,
) -> list[str]:
    """Write eval results to SQLite eval_runs table.

    Args:
        db_path: Path to SQLite database file.
        stories: List of StoryResult to persist.
        mode: "static", "resolver", "full", or "semantic".
        pipeline: "linear" or "graph" — which skeleton pipeline was used.
        generation_mode: "regenerated" or "captured".
        rag_enabled: Whether RAG-enhanced scoring was active.
        pom_mode: Whether POM-mode output was enabled.
        provider: LLM provider name (e.g. "openai-local").
        model: LLM model path or identifier.
        git_commit: Git commit hash for the code that produced these results.
        code_map: Optional story_id -> emitted code. When given, one
            ``eval_criteria`` row is written per resolution (B-093).
        outcomes: Optional story_id -> per-test outcomes. Gives each criterion
            row the outcome of its own test function.
        run_group: The leg this row belongs to (j-0273). ``None`` means the
            caller did not name one; the row then reads as ungrouped.
        dataset_key: Identity of the story files scored (see
            :func:`dataset_key`). ``None`` = not recorded.
        dataset_size: Placeholders the dataset held, when the caller knows it.
        rag_store: What the RAG store held (e.g. "bundled:113 golden + 35 docs",
            "empty:0"). ``rag_enabled`` alone cannot tell those two legs apart.
        run_settings: JSON of the settings the leg ran at. ``None`` = the run
            recorded none.
        created_at: When the run happened. ``None`` = now. A backfill passes the
            run's own timestamp, so the history does not read as if every leg had
            been run on the day it was recovered.

    Returns:
        List of run_ids inserted.
    """
    import sqlite3

    from eval_criteria import persist_criteria, verification_split

    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    try:
        _ensure_eval_table(conn)
        run_ids: list[str] = []
        timestamp = created_at or datetime.now(UTC).isoformat()

        for story in stories:
            report = HarnessReport(stories=[story])
            run_id = f"eval-{uuid.uuid4().hex[:8]}"
            split = verification_split(story)

            conn.execute(
                """
                INSERT INTO eval_runs
                    (run_id, story_id, site, placeholders_total, placeholders_correct,
                     resolution_accuracy, test_pass_rate, false_positive_rate,
                     skeleton_completeness, generation_duration, mode, raw_report, created_at,
                     pipeline, generation_mode, rag_enabled, pom_mode, provider, model, git_commit,
                     temperature_sent, server_defaults, thinking,
                     verified_by_element, verified_by_page, unverified,
                     run_group, dataset_key, dataset_size, rag_store, run_settings,
                     conditions_total, conditions_covered, tests_generated, tests_failed,
                     tests_errors, execution_duration_s)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    story.story_id,
                    story.site,
                    report.total_placeholders,
                    report.correct_resolutions,
                    report.resolution_accuracy(),
                    report.test_pass_rate(),
                    report.false_positive_rate(),
                    report.skeleton_completeness(),
                    story.generation_duration_s,
                    mode,
                    json.dumps(report.to_dict()),
                    timestamp,
                    pipeline,
                    generation_mode,
                    1 if rag_enabled else 0,
                    1 if pom_mode else 0,
                    provider,
                    model,
                    git_commit,
                    temperature_sent,
                    server_defaults,
                    thinking,
                    # B-093: golden + element = the harness "verified_by_element".
                    split["golden"] + split["element"],
                    split["page"],
                    split["unverified"],
                    # j-0273: the leg and what it ran at. Stored as given; an
                    # undeclared value stays NULL rather than becoming a fact.
                    run_group,
                    dataset_key,
                    dataset_size,
                    rag_store,
                    run_settings,
                    int(getattr(story, "conditions_total", 0) or 0),
                    int(getattr(story, "conditions_covered", 0) or 0),
                    int(getattr(story, "tests_generated", 0) or 0),
                    story.tests_failed,
                    int(getattr(story, "tests_errors", 0) or 0),
                    float(getattr(story, "execution_duration_s", 0.0) or 0.0),
                ),
            )
            run_ids.append(run_id)

            # B-093: per-criterion rows, so a question is a query.
            if code_map is not None:
                persist_criteria(
                    conn,
                    run_id,
                    story,
                    code_map.get(story.story_id, ""),
                    (outcomes or {}).get(story.story_id, {}),
                )

        conn.commit()
        return run_ids
    finally:
        conn.close()


def load_eval_history(
    db_path: Path,
    story_id: str | None = None,
) -> list[dict[str, Any]]:
    """Load eval history from SQLite.

    Args:
        db_path: Path to SQLite database file.
        story_id: Optional filter by story_id.

    Returns:
        List of dicts with eval_run data, oldest first.
    """
    import sqlite3

    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        _ensure_eval_table(conn)
        if story_id is not None:
            rows = conn.execute(
                "SELECT * FROM eval_runs WHERE story_id = ? ORDER BY created_at",
                (story_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM eval_runs ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _resolve_dataset_dir(recorded: Any, dataset_dir: Path | None) -> Path:
    """Which golden keys a rebuild scores against, or a refusal naming why.

    The manifest records the dataset as the path the run was started with - often
    relative (``..\\..\\scripts\\eval\\dataset``), so resolving it against the
    current working directory silently scores the wrong sample. Only an absolute
    recorded path that exists is used; otherwise the caller's ``--dataset``, then
    the dataset beside this script.
    """
    if dataset_dir is not None:
        if not dataset_dir.is_dir():
            raise ValueError(f"dataset directory not found: {dataset_dir}")
        return dataset_dir
    if recorded:
        candidate = Path(str(recorded))
        if candidate.is_absolute() and candidate.is_dir():
            return candidate
    default_dataset = Path(__file__).resolve().parent / "dataset"
    if default_dataset.is_dir():
        return default_dataset
    raise ValueError(
        f"no dataset to score against: the manifest records {recorded!r} and the default "
        f"{default_dataset} does not exist. Pass --dataset."
    )


def _dataset_schema_problems(dataset: Path) -> list[str]:
    """Page-schema problems in a golden set, named per file and row (d-0156).

    Empty list = the set carries the two page fields and can be scored. A set
    that predates the split returns a message per row naming the retired field,
    which is what a rebuild refuses on.
    """
    from golden_validator import check_page_schema

    problems: list[str] = []
    for path in sorted(dataset.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{path.name}: cannot be read ({exc})")
            continue
        if not isinstance(data, dict):
            continue
        problems.extend(f"{path.name}: {problem}" for problem in check_page_schema(data))
    return problems


def rebuild_run_from_evidence(
    evidence_dir: str | Path,
    db_path: str | Path,
    dataset_dir: Path | None = None,
    *,
    run_group: str | None = None,
    rag_enabled: bool | None = None,
    rag_store: str | None = None,
    dataset_size: int | None = None,
    provider: str | None = None,
    model: str | None = None,
    temperature_sent: float | None = None,
    thinking: str | None = None,
    settings_declared: dict[str, Any] | None = None,
) -> list[str]:
    """Rebuild an eval_runs row + its criteria from a run's kept evidence (B-093).

    The evidence was written by ``eval_harness run --evidence-dir`` (see
    eval_evidence.py). No model call, no browser: the kept emitted code is
    re-validated against the golden keys and the kept per-test outcomes give
    each criterion the outcome of its own test. This is how a row lost from the
    database is recovered without re-running the held-out set.

    What the manifest holds is read from it (mode, generation_mode, pipeline,
    git_commit, the run's own created_at, and the placeholder count it scored).
    Everything else - the leg name, the model, the RAG store, the temperature -
    is only knowable from the operator who ran it, so it is a keyword argument
    and, when absent, it stays unknown. Nothing here invents a value: a parameter
    left as ``None`` is recorded in ``run_settings`` as not recorded, so a reader
    can tell "no model" from "nobody wrote down the model".
    """
    import rescore as _rescore
    from eval_evidence import read_run_evidence

    evidence = read_run_evidence(evidence_dir)
    manifest = evidence.manifest
    dataset = _resolve_dataset_dir(manifest.get("dataset"), dataset_dir)
    # d-0156: refuse a dataset that predates the target/outcome split. The re-score
    # reads `outcome_page`; handed goldens that only have `expected_page`, it sees
    # an empty page and falls back to the URL-in-locator rule, which reports two
    # element-keyed page ASSERTs as unverified. That silently moved gate 2 by +2
    # on the 2026-10-31 legs (t-1320). Refuse by name instead of storing a changed
    # number, so a stale sample can never be measured as if it were the sample.
    schema_problems = _dataset_schema_problems(dataset)
    if schema_problems:
        shown = "; ".join(schema_problems[:3])
        more = f" (+{len(schema_problems) - 3} more)" if len(schema_problems) > 3 else ""
        raise ValueError(
            f"refusing to re-score against {dataset}: its goldens predate the target_page/outcome_page "
            f"split - {shown}{more}. The re-score reads outcome_page and would score every page as "
            "unrecorded, changing gate 2. Build the sample from the current goldens instead "
            "(see fixtures/heldout_runs/README.md)."
        )
    report = _rescore.rescore(Path(evidence_dir), dataset)
    outcomes = {story_id: evidence.per_test(story_id) for story_id in evidence.code_map}

    # The run's own count, when it recorded one; today's dataset recount only as
    # a fallback, and never a guessed number.
    recorded_size = manifest.get("gate1_placeholders_total")
    if dataset_size is not None:
        size: int | None = dataset_size
    elif recorded_size is not None and str(recorded_size).strip().isdigit():
        size = int(str(recorded_size).strip())
    else:
        size = None

    # d-0136: the declared size describes a sample, and the number just written
    # came from fielding the resolved dataset - which may be today's, not the
    # run's. Storing both without a comparison is how a leg ends up saying size
    # 113 while scoring out of 114, so refuse and name both numbers.
    actual_size = _dataset_size(dataset)
    if size is not None and actual_size is not None and size != actual_size:
        raise ValueError(
            f"this run declares {size} placeholders but the dataset it was re-scored against "
            f"({dataset}) holds {actual_size}. Refusing to store a leg whose declared size and "
            f"scored sample disagree: pass --dataset-size {actual_size} if {actual_size} is the "
            f"sample this run really used, or pass --dataset pointing at the golden keys it was "
            "actually scored on."
        )

    declared: dict[str, Any] = dict(settings_declared or {})
    for name, value in (
        ("rag_enabled", rag_enabled),
        ("rag_store", rag_store),
        ("provider", provider),
        ("model", model),
        ("temperature_sent", temperature_sent),
        ("thinking", thinking),
        ("dataset_size", size),
    ):
        if value is not None:
            declared[name] = value
    unknown = [
        name
        for name, value in (
            ("rag_enabled", rag_enabled),
            ("rag_store", rag_store),
            ("provider", provider),
            ("model", model),
            ("temperature_sent", temperature_sent),
            ("thinking", thinking),
            ("server_defaults", None),
            ("dataset_size", size),
        )
        if value is None
    ]
    settings = {
        "source": "rebuild from kept evidence",
        "evidence_dir": str(evidence_dir),
        "dataset_dir": str(dataset),
        "declared": declared,
        "unknown": unknown,
    }
    return persist_results(
        Path(db_path),
        report.stories,
        mode=str(manifest.get("mode", "static")),
        generation_mode=str(manifest.get("generation_mode", "regenerated")),
        pipeline=str(manifest.get("pipeline", "linear")),
        git_commit=str(manifest.get("git_commit", "")),
        provider=provider or "",
        model=model or "",
        temperature_sent=temperature_sent,
        thinking=thinking,
        rag_enabled=rag_enabled,
        rag_store=rag_store,
        run_group=run_group,
        # d-0137: the key of the dataset this rebuild actually scored against,
        # content included, so it can only equal a live run on the same sample.
        # Ids alone (the old key) cannot see an edited expected locator.
        dataset_key=dataset_key(dataset) or dataset_key_from_story_ids(list(evidence.code_map)),
        dataset_size=size,
        run_settings=json.dumps(settings),
        created_at=(str(manifest["created_at"]) if manifest.get("created_at") else None),
        code_map=evidence.code_map,
        outcomes=outcomes,
    )


def eval_rollup(db_path: str | Path, story_id: str | None = None) -> str:
    """One rollup over eval_runs + eval_criteria (B-093), answering the owner.

    Reuses ``load_eval_history`` (the history) and ``compare_criteria`` (the
    compare) - it is a view, not a parallel pipeline. Answers, in order:
    which criteria failed and with which locators; whether this run's failures
    are the same, new or fixed; for every pass, what it verified against; and
    how many were judged by the golden locator vs the test's own outcome.
    """
    from eval_criteria import MISS_FIX_HINT, compare_criteria, criterion_outcome, load_criteria

    history = load_eval_history(Path(db_path), story_id)
    if not history:
        return "No eval_runs rows yet. Run the harness with persistence on first."

    lines = ["EVAL ROLLUP (eval_runs + eval_criteria)", "=" * 70, ""]
    by_story: dict[str, list[dict[str, Any]]] = {}
    for row in history:
        by_story.setdefault(str(row["story_id"]), []).append(row)

    for sid, rows in sorted(by_story.items()):
        rows.sort(key=lambda r: str(r["created_at"]))
        latest = rows[-1]
        lines.append(f"{sid} ({latest['site']}) - {len(rows)} run(s), latest {latest['created_at'][:19]}")
        for r in rows[-5:]:
            lines.append(
                f"  {str(r['created_at'])[:19]}  {r['placeholders_correct']}/{r['placeholders_total']}"
                f" = {float(r['resolution_accuracy']):.1f}%  verified_by_element={r.get('verified_by_element')}"
                f" page={r.get('verified_by_page')} unverified={r.get('unverified')}  model={r.get('model', '')}"
            )

        if len(rows) >= 2:
            comparison = compare_criteria(db_path, [str(rows[-2]["run_id"])], [str(latest["run_id"])])
            lines.append("  " + comparison.to_text().replace("\n", "\n  "))

        criteria = load_criteria(db_path, run_id=str(latest["run_id"]))
        misses = [c for c in criteria if criterion_outcome(c) == "failed"]
        classes: dict[str, int] = {}
        for c in misses:
            key = str(c["miss_class"] or "unknown")
            classes[key] = classes.get(key, 0) + 1
        lines.append(f"  FAILED CRITERIA: {len(misses)}; classes: {classes}")
        for c in misses:
            # t-1179: a miss has no resolved locator. Say so, instead of printing
            # the matcher's nearest candidate under the word "resolved".
            resolved = c["resolved_locator"] or "(unresolved)"
            lines.append(
                f"    [{c['miss_class']}] {c['placeholder']} | page {c['page'] or '-'}"
                f" | golden {c['golden_locator']} | resolved {resolved}"
            )

        basis: dict[str, int] = {}
        for c in criteria:
            if c["action"] != "ASSERT" or criterion_outcome(c) != "passed":
                continue
            key = str(c["verification"] or "unverified")
            basis[key] = basis.get(key, 0) + 1
        lines.append(f"  PASSES BY BASIS (ASSERT): {basis}")
        lines.append("")

    lines.append("MISS CLASS -> WHAT A FIX WOULD CHANGE")
    for key, hint in MISS_FIX_HINT.items():
        lines.append(f"  {key}: {hint}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The leg view: `runs` and `diff-runs` (j-0273)
# ---------------------------------------------------------------------------

#: Exit code for a comparison the tool refuses to draw (j-0273). Distinct from
#: 2 (bad usage) so a script can tell "these two legs are not comparable" from
#: "you named a leg that is not in the store".
NOT_COMPARABLE_EXIT = 6


def _row_gate2(row: dict[str, Any]) -> int | None:
    """Gate 2 for one story row: the false greens the run recorded, or None.

    Gate 2 (hollow passes) is a count, not a rate, and it lives in the row's
    ``raw_report``. A row that did not measure it must read as unknown, never 0 -
    zero is the good outcome and a parse miss must not be mistaken for it.
    """
    raw = row.get("raw_report")
    if not raw:
        return None
    try:
        payload = json.loads(str(raw))
        stories = payload.get("stories") or []
        return int(stories[0].get("tests_false_positive"))
    except ValueError, TypeError, KeyError, IndexError:
        return None


def _declared_unknown(rows: list[dict[str, Any]]) -> set[str]:
    """Fields the run itself said it did not record, from ``run_settings``."""
    for row in rows:
        raw = row.get("run_settings")
        if not raw:
            continue
        try:
            payload = json.loads(str(raw))
        except ValueError:
            continue
        unknown = payload.get("unknown")
        if isinstance(unknown, list):
            return {str(name) for name in unknown}
    return set()


def _rag_text(rows: list[dict[str, Any]]) -> str:
    """RAG state for a leg: the gate AND the store it pointed at.

    ``rag_enabled`` alone cannot tell a leg against the bundled pack from one
    against an empty store - both say 1. The store is the switch that matters.
    """
    unknown = _declared_unknown(rows)
    flag = rows[0].get("rag_enabled")
    if "rag_enabled" in unknown or flag is None:
        gate = "unknown"
    else:
        gate = "on" if int(flag) else "off"
    store = rows[0].get("rag_store")
    if "rag_store" in unknown or not store:
        return f"rag {gate}, store unknown"
    return f"rag {gate}, store {store}"


def _server_facts(rows: list[dict[str, Any]]) -> str:
    """The endpoint launch facts the run saw, for the leg header."""
    raw = rows[0].get("server_defaults")
    if not raw:
        return "endpoint defaults unknown"
    try:
        payload = json.loads(str(raw))
    except ValueError:
        return "endpoint defaults unknown"
    parts = []
    if payload.get("build_info"):
        parts.append(f"build {payload['build_info']}")
    if payload.get("n_ctx"):
        parts.append(f"n_ctx {payload['n_ctx']}")
    return "  ".join(parts) or "endpoint defaults unknown"


def load_run_groups(db_path: str | Path) -> dict[str | None, list[dict[str, Any]]]:
    """Every stored run, grouped by leg. ``None`` holds the rows that predate it."""
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for row in load_eval_history(Path(db_path)):
        key = row.get("run_group")
        groups.setdefault(str(key) if key else None, []).append(row)
    return groups


def _render_group(name: str | None, rows: list[dict[str, Any]]) -> list[str]:
    """One leg, with the settings it ran at above its numbers."""
    rows = sorted(rows, key=lambda row: str(row.get("story_id")))
    first = rows[0]
    dates = sorted(str(row.get("created_at") or "") for row in rows)
    total = sum(int(row.get("placeholders_total") or 0) for row in rows)
    correct = sum(int(row.get("placeholders_correct") or 0) for row in rows)
    gate2 = [_row_gate2(row) for row in rows]
    recorded_gate2 = [value for value in gate2 if value is not None]
    accuracy = f"{correct}/{total} = {correct / total * 100:.1f}%" if total else f"{correct}/{total} = not measured"
    size = first.get("dataset_size")
    unknown = _declared_unknown(rows)
    temp = first.get("temperature_sent")
    temp_text = "unknown" if temp is None else str(temp)
    thinking = first.get("thinking") or ("unknown" if "thinking" in unknown else "")

    lines = [
        f"{name or '(ungrouped rows from before run_group)'}",
        f"  {len(rows)} stories   ran {dates[0][:16]} .. {dates[-1][:16]}   git {(first.get('git_commit') or 'unknown')[:7]}",
        f"  mode {first.get('mode')}  pipeline {first.get('pipeline')}  generation {first.get('generation_mode')}",
        f"  model {describe_model(first.get('provider'), first.get('model'))}",
        f"  {_rag_text(rows)}",
        f"  dataset {first.get('dataset_key') or 'unknown'}  size {size if size is not None else 'unknown'}",
        f"  temp {temp_text}  thinking {thinking or 'unknown'}  {_server_facts(rows)}",
        f"  gate1 {accuracy}  gate2 {sum(recorded_gate2) if recorded_gate2 else 'not recorded'}",
    ]
    story_cells = [
        f"{row.get('story_id')} {row.get('placeholders_correct')}/{row.get('placeholders_total')}" for row in rows
    ]
    if len(story_cells) > 20:
        # A group this wide is history, not a leg (the rows that predate
        # run_group are 1284 of them). One line of 1284 cells is unreadable, so
        # say the shape and point at the per-story view instead.
        ids: dict[str, int] = {}
        for row in rows:
            ids[str(row.get("story_id"))] = ids.get(str(row.get("story_id")), 0) + 1
        lines.append(
            f"  {len(rows)} rows over {len(ids)} story ids "
            f"({', '.join(f'{sid} x{count}' for sid, count in sorted(ids.items()))})"
            "  - per-story history: eval_harness.py report --story <id>"
        )
    else:
        lines.append("  per story: " + " | ".join(story_cells))
    return lines


def render_runs(db_path: str | Path) -> str:
    """The owner's list: every leg in the store, with its settings above its numbers."""
    groups = load_run_groups(db_path)
    if not groups:
        return "No runs in the store yet. A run writes here unless it is --mode static."
    lines = ["RUNS IN THE STORE (eval_runs)", "=" * 70, ""]
    named = sorted((key for key in groups if key), key=str, reverse=True)
    for name in named:
        lines.extend(_render_group(name, groups[name]))
        lines.append("")
    ungrouped = groups.get(None)
    if ungrouped:
        lines.extend(_render_group(None, ungrouped))
        lines.append("  (a leg with no name cannot be compared; run with --run-group)")
        lines.append("")
    lines.append("Compare two legs: eval_harness.py diff-runs <leg-a> <leg-b>")
    return "\n".join(lines).rstrip()


def compare_run_groups(db_path: str | Path, leg_a: str, leg_b: str) -> dict[str, Any]:
    """Compare two legs, and refuse when they are not the same sample.

    Refused when the dataset key or the dataset size differs, or when either is
    not recorded: two numbers from different samples are not a delta, and a
    missing size is not a match. The refusal names both sides, so the reader is
    told what to fix instead of being handed a misleading delta.

    Returns ``{"comparable": bool, "why": str, "text": str}``.
    """
    groups = load_run_groups(db_path)
    missing = [name for name in (leg_a, leg_b) if name not in groups]
    if missing:
        available = ", ".join(sorted(key for key in groups if key)) or "none"
        return {
            "comparable": False,
            "why": f"no such leg: {', '.join(missing)}",
            "text": f"NOT COMPARABLE: no such leg: {', '.join(missing)}. Legs in the store: {available}",
            "exit": 2,
        }

    rows_a, rows_b = groups[leg_a], groups[leg_b]
    first_a = sorted(rows_a, key=lambda row: str(row.get("created_at")))[0]
    first_b = sorted(rows_b, key=lambda row: str(row.get("created_at")))[0]
    key_a, key_b = first_a.get("dataset_key"), first_b.get("dataset_key")
    size_a, size_b = first_a.get("dataset_size"), first_b.get("dataset_size")

    lines = ["LEG COMPARISON", "=" * 70, ""]
    lines.extend(_render_group(leg_a, rows_a))
    lines.append("")
    lines.extend(_render_group(leg_b, rows_b))
    lines.append("")

    why = ""
    if key_a is None or key_b is None:
        why = (
            f"the dataset is not recorded for "
            f"{leg_a if key_a is None else leg_b}, so we cannot show these are the same sample"
        )
    elif str(key_a) != str(key_b):
        why = f"{leg_a} scored dataset {key_a} and {leg_b} scored {key_b}"
    elif size_a is None or size_b is None:
        why = f"the dataset size is not recorded for {leg_a if size_a is None else leg_b}, so a delta cannot be sized"
    elif int(size_a) != int(size_b):
        why = f"{leg_a} scored {size_a} placeholders and {leg_b} scored {size_b}"

    if why:
        # d-0138(4): the reason already says why, so the label states it once.
        lines.append(f"NOT COMPARABLE: {why}")
        lines.append("  (same story files, same placeholder count - or a re-run - before a delta means anything)")
        return {"comparable": False, "why": why, "text": "\n".join(lines), "exit": NOT_COMPARABLE_EXIT}

    by_story_a = {str(row.get("story_id")): row for row in rows_a}
    by_story_b = {str(row.get("story_id")): row for row in rows_b}
    stories = sorted(set(by_story_a) | set(by_story_b))
    lines.append(f"{'story':<10} {'gate1 A':>9} {'gate1 B':>9} {'delta':>6}  {'gate2 A':>7} {'gate2 B':>7}")
    total_delta = 0
    for story in stories:
        row_a = by_story_a.get(story, {})
        row_b = by_story_b.get(story, {})
        correct_a = int(row_a.get("placeholders_correct") or 0)
        correct_b = int(row_b.get("placeholders_correct") or 0)
        delta = correct_b - correct_a
        total_delta += delta
        gate2_a = _row_gate2(row_a) if row_a else None
        gate2_b = _row_gate2(row_b) if row_b else None
        lines.append(
            f"{story:<10} {correct_a:>4}/{int(row_a.get('placeholders_total') or 0):<4} "
            f"{correct_b:>4}/{int(row_b.get('placeholders_total') or 0):<4} {delta:>+6}  "
            f"{('-' if gate2_a is None else gate2_a):>7} {('-' if gate2_b is None else gate2_b):>7}"
        )
    lines.append(f"{'TOTAL':<10} delta {total_delta:+d} placeholder(s) from {leg_a} to {leg_b}")
    lines.append("")
    lines.append(f"COMPARABLE: same dataset {key_a} of {size_a} placeholders")
    return {"comparable": True, "why": "", "text": "\n".join(lines), "exit": 0}


# ---------------------------------------------------------------------------
# Runner (unified entry point)
# ---------------------------------------------------------------------------


def rag_enabled_by_config() -> bool:
    """Deprecated local mirror — kept for import compatibility.

    The single source of truth now lives in
    ``src.orchestrator.rag_enabled_by_config`` (B-036 semantics: missing
    ``RAG_ENABLED`` means enabled; only ``=0`` opts out).
    """
    from src.orchestrator import rag_enabled_by_config as _pipeline_gate

    return _pipeline_gate()


class EvalRunner:
    """Unified eval harness runner.

    Parameters
    ----------
    dataset_dir :
        Path to the golden keys directory (scripts/eval/dataset/).
    code_dir :
        Path to the captures directory (scripts/eval/captures/).
    db_path :
        Path to the SQLite database for persistence.
    test_output_dir :
        Optional path to directory containing generated test files
        (for --full mode execution).
    """

    def __init__(
        self,
        dataset_dir: Path,
        code_dir: Path,
        db_path: Path,
        test_output_dir: Path | None = None,
        regenerate: bool = False,
        use_graph: bool = False,
        evidence_dir: Path | None = None,
        run_group: str | None = None,
        rag_store: str | None = None,
        settings_declared: dict[str, Any] | None = None,
        e2e_repeats: int | None = None,
        e2e_repeat_group: str | None = None,
        e2e_story_filter: str = "",
        e2e_model_url: str = "",
        e2e_model_name: str = "",
        e2e_provider: str = "",
        e2e_work_root: Path | None = None,
    ) -> None:
        self.dataset_dir = dataset_dir
        self.code_dir = code_dir
        self.db_path = db_path
        self.test_output_dir = test_output_dir
        self.regenerate = regenerate
        self.use_graph = use_graph
        # j-0273: the leg identity, what the RAG store held, and any setting the
        # operator declares for this run (a launch config the pipeline cannot
        # see, e.g. the llama-server args). None = not recorded.
        self.run_group = run_group
        self.rag_store = rag_store
        self.settings_declared = dict(settings_declared or {})
        # B-093: when set, every run keeps its evidence here (emitted tests,
        # per-test outcomes, raw pytest output, per-placeholder result) so the
        # score can be recomputed with no model and no live run. See
        # eval_evidence.py.
        self.evidence_dir = evidence_dir
        # j-0480: product-path e2e settings. None repeats means the e2e module's
        # default (3); a plain run without them keeps the historical modes.
        self.e2e_repeats = e2e_repeats
        self.e2e_repeat_group = e2e_repeat_group
        self.e2e_story_filter = e2e_story_filter or ""
        self.e2e_model_url = e2e_model_url or ""
        self.e2e_model_name = e2e_model_name or ""
        self.e2e_provider = e2e_provider or ""
        self.e2e_work_root = e2e_work_root
        self.e2e_runner: Any = None
        # Phase 6 6a follow-up (eval fix): per-story mock serving. ``story_id``
        # -> served directory for localhost-mock datasets; the single mock
        # server on :8781 is (re)started per story so each mock family is
        # served at root (golden keys reference root-relative URLs).
        self._story_mock_dirs: dict[str, str] = {}
        self._mock_server: Any | None = None
        self._mock_serving_dir: str | None = None
        # Gate-2 measurement integrity (B-093): story ids whose regeneration
        # raised (e.g. an LLM generation timeout). A run with any of these is
        # PARTIAL — its metrics must not be read as a gate score.
        self._regeneration_failures: list[str] = []
        # B-100: story_id -> the pipeline's per-criterion verification verdicts.
        self._verdict_map: dict[str, list[dict[str, Any]]] = {}

    @property
    def regeneration_failures(self) -> tuple[str, ...]:
        """Story ids whose code regeneration failed in the last run."""
        return tuple(self._regeneration_failures)

    def _load_code_map(self) -> dict[str, str]:
        """Load all captured code files into a map keyed by story_id."""
        code_map: dict[str, str] = {}
        for golden_file in sorted(self.dataset_dir.glob("*.json")):
            golden = load_golden_key(golden_file)
            story_id = golden["id"]

            # Try to find matching capture file
            capture_name = f"{story_id.split('_')[1]}_code.py" if "_" in story_id else None
            if capture_name is not None:
                capture_file = self.code_dir / capture_name
                if capture_file.exists():
                    code_map[story_id] = capture_file.read_text(encoding="utf-8")

        # Also scan captures dir for any code files
        for code_file in self.code_dir.glob("*_code.py"):
            # Try to match by filename pattern: saucedemo_code.py -> eval-001
            site_name = code_file.stem.replace("_code", "")
            for golden_file in self.dataset_dir.glob("*.json"):
                golden = load_golden_key(golden_file)
                if golden["site"] == site_name and golden["id"] not in code_map:
                    code_map[golden["id"]] = code_file.read_text(encoding="utf-8")
                    break

        return code_map

    def _collect_verdicts(self, story_id: str, orchestrator: Any) -> None:
        """Record the pipeline's verification verdicts for one story (B-100).

        The orchestrator decides these at emit time; the harness reads them
        instead of re-deriving strength from the emitted code. A failed or
        missing run stores an empty list, which reads as unverified.
        """
        result = getattr(orchestrator, "last_result", None)
        verdicts = getattr(result, "test_verification_verdicts", None) or []
        self._verdict_map[story_id] = [
            verdict.to_dict() if hasattr(verdict, "to_dict") else dict(verdict) for verdict in verdicts
        ]

    def _persist_verdicts(self) -> None:
        """Write the run's verdicts beside the persisted tests (B-100).

        One file for the whole run, keyed by story id, so a story's test names
        cannot collide with another story's. Written whenever regeneration
        produced verdicts, in both static and full mode.
        """
        if self.test_output_dir is None:
            return
        self.test_output_dir.mkdir(parents=True, exist_ok=True)
        path = self.test_output_dir / "verification_strength.json"
        path.write_text(
            json.dumps(
                {
                    "generated_at": datetime.now(UTC).isoformat(),
                    "stories": self._verdict_map,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        logger.info("Persisted verification verdicts for %d stories -> %s", len(self._verdict_map), path)

    def _load_verdict_map(self) -> dict[str, list[dict[str, Any]]]:
        """Load the verdict file beside the tests; {} when absent (B-100)."""
        if self.test_output_dir is None:
            return {}
        return load_verdict_map(self.test_output_dir / "verification_strength.json")

    def _persist_regenerated_tests(self, code_map: dict[str, str]) -> None:
        """Write regenerated code to ``test_output_dir`` for the execution phase.

        One deterministic file per STORY (``test_<story_id>.py``, B-094) so full
        mode executes the JUST-regenerated tests and reports a pass rate instead
        of "Tests executed: 0". Per site was the old scheme; it made two stories
        on one site (eval-007 / eval-008 on banking_mock) overwrite each other.
        """
        if self.test_output_dir is None:
            return
        self.test_output_dir.mkdir(parents=True, exist_ok=True)
        for golden_file in sorted(self.dataset_dir.glob("*.json")):
            golden = load_golden_key(golden_file)
            story_id = golden["id"]
            code = code_map.get(story_id, "")
            if not code.strip():
                logger.warning("No regenerated code for %s — skipping test persistence", story_id)
                continue
            out_path = self.test_output_dir / _story_test_filename(story_id)
            out_path.write_text(code, encoding="utf-8")
            logger.info("Persisted regenerated tests for %s → %s", story_id, out_path)
        self._ensure_conftest()

    def _ensure_conftest(self) -> None:
        """Write the shipped conftest into the test output dir, unless one is there.

        B-061 (a): every generated test needs the ``evidence_tracker`` fixture.
        With a custom ``--test-output`` dir the fixture was missing, so every test
        errored at setup and the report printed ``Tests executed: 0``. Never
        overwrite a conftest the caller placed there deliberately.

        t-1769: the template is ``src/generated_conftest.py`` - shipped inside the
        wheel - not ``generated_tests/conftest.py``, which exists only in a
        repository checkout. An installed product had no file at that path, so a
        buyer's custom output dir got no conftest at all.
        """
        if self.test_output_dir is None:
            return
        from src.generated_conftest import install_into

        installed = install_into(self.test_output_dir)
        if installed == "failed":
            logger.warning(
                "Could not write conftest.py into %s - generated tests will error at "
                "setup (missing evidence_tracker fixture)",
                self.test_output_dir,
            )
        if installed == "written":
            logger.info(
                "Wrote conftest.py into %s (evidence_tracker fixture for generated tests)",
                self.test_output_dir,
            )
        elif installed == "kept":
            logger.info("Kept the conftest.py already in %s", self.test_output_dir)

    def _load_test_files(self) -> dict[str, Path]:
        """Map each story_id to ITS OWN generated test file (B-094).

        Exact per-story filename (``test_<story_id>.py``) rather than a
        site-substring glob: two stories on one site must never resolve to the
        same file, or one story's tests are run and reported under both labels.
        """
        test_files: dict[str, Path] = {}
        if self.test_output_dir is None:
            return test_files

        for golden_file in sorted(self.dataset_dir.glob("*.json")):
            golden = load_golden_key(golden_file)
            story_id = golden["id"]
            test_file = self.test_output_dir / _story_test_filename(story_id)
            if test_file.exists():
                test_files[story_id] = test_file

        return test_files

    def run(
        self,
        mode: str = "static",
        pytest_timeout: float = 700.0,
        persist: bool = True,
    ) -> HarnessReport:
        """Execute the eval harness.

        Args:
            mode: "static" (resolution only) or "full" (resolution + test execution).
            pytest_timeout: Timeout for individual pytest runs (seconds).
            persist: Whether to write results to SQLite.

        Returns:
            HarnessReport with all metrics computed.

        Raises:
            ValueError: when the persist rule refuses this run (d-0138).
                ``--no-persist`` on a model-bearing mode, or a model-bearing
                mode with no leg name, is refused HERE, because this is the
                method every caller reaches - the CLI check only saves a caller
                the cost of a run it would refuse anyway.
        """
        # d-0138: the store's rule belongs at the chokepoint, not in one caller.
        # ci_summary's direct EvalRunner(...).run(mode="full", persist=False)
        # used to produce a full leg that wrote nothing, which is the fault the
        # CLI check was protecting against for the CLI only.
        refusal = persist_policy_error(mode, no_persist=not persist, run_group=self.run_group)
        if refusal is not None:
            raise ValueError(refusal)

        if mode == "e2e":
            # j-0480: the buyer product path is its own driver (eval_e2e.py); it
            # still persists into the same eval_runs + eval_criteria tables.
            from eval_e2e import run_e2e_for_runner

            if self.regenerate:
                raise ValueError("--regenerate is implicit in --mode e2e and cannot be combined with it")
            return run_e2e_for_runner(self, persist=persist, pytest_timeout=pytest_timeout)

        # Auto-manage mock serving (Phase 6 6a follow-up): the :8781 server is
        # (re)started per story so each mock family is served at root (golden
        # keys reference root-relative URLs). No server starts until a mock
        # story actually processes.
        self._story_mock_dirs = self._build_mock_dirs()
        if self.regenerate:
            code_map, durations = self._regenerate_code()
            # Phase 1d: When regenerating via graph, save captures for future CI gates
            if self.use_graph and code_map:
                self._save_captures(code_map)
            # Full mode: persist regenerated code so the test-execution phase
            # can actually run it — without this the executor finds no test
            # files and "Tests executed: 0" is reported every run.
            if mode == "full" and self.test_output_dir is not None:
                self._persist_regenerated_tests(code_map)
            # B-100: write the verdicts beside the tests for this and later runs.
            if self.test_output_dir is not None:
                self._persist_verdicts()
                # Read the file back: it is the single source the reports read too.
                verdict_map = self._load_verdict_map()
            else:
                # No output dir (static mode): the in-memory map is the source.
                verdict_map = dict(self._verdict_map)
        else:
            code_map = self._load_code_map()
            durations = {}
            # Captured code carries no fresh verdicts, and a stale file from an
            # earlier run must not be trusted — absent means unverified.
            verdict_map = {}

        if mode == "full":
            test_files = self._load_test_files()
            outcomes: dict[str, dict[str, str]] = {}
            results = run_full_validation(
                self.dataset_dir,
                code_map,
                durations=durations,
                test_files=test_files,
                pytest_timeout=pytest_timeout,
                on_story=self._on_story_mock_swap,
                verdict_map=verdict_map,
                evidence_dir=self.evidence_dir,
                outcomes_out=outcomes,
            )
        else:
            outcomes = {}
            results = run_static_validation(self.dataset_dir, code_map, durations, verdict_map=verdict_map)

        if persist:
            # B-036 Phase 4: LANGGRAPH_ENABLED env gate removed — --use-graph
            # is the only supported selector for graph pipeline runs.
            pipeline_type = "graph" if self.use_graph else "linear"
            gen_mode = "regenerated" if self.regenerate else "captured"
            # Record the pipeline's ACTUAL RAG gate (B-036: default-on),
            # not raw env presence — see rag_enabled_by_config().
            rag_enabled = rag_enabled_by_config()
            git_commit = _get_git_commit()
            provider, model = self._loaded_model_identity()
            temperature_sent, server_defaults, thinking = self._sampling_identity(self.use_graph)
            # j-0273: the leg identity and the settings this leg actually ran at.
            # dataset_size is the DATASET's placeholder count, not the run's
            # numerator, so "113 vs 114" cannot be read as a score difference.
            settings: dict[str, Any] = {
                "mode": mode,
                "regenerate": self.regenerate,
                "use_graph": self.use_graph,
                "pytest_timeout": pytest_timeout,
                "temperature_sent": temperature_sent,
                "thinking": thinking,
                "rag_store": self.rag_store,
            }
            if self.settings_declared:
                settings["declared"] = self.settings_declared
            run_ids = persist_results(
                self.db_path,
                results,
                mode,
                pipeline=pipeline_type,
                generation_mode=gen_mode,
                rag_enabled=rag_enabled,
                git_commit=git_commit,
                provider=provider,
                model=model,
                temperature_sent=temperature_sent,
                server_defaults=server_defaults,
                thinking=thinking,
                # B-093: store the per-criterion verification basis beside the row.
                code_map=code_map,
                outcomes=outcomes,
                run_group=self.run_group,
                dataset_key=dataset_key(self.dataset_dir),
                dataset_size=_dataset_size(self.dataset_dir),
                rag_store=self.rag_store,
                run_settings=json.dumps(settings),
            )
            logger.info("Persisted %d eval results: %s", len(run_ids), run_ids)

        report = HarnessReport(stories=results)

        # B-101 scout t-0316: step/expected-result alignment, a report/warn
        # figure computed from the run's own data (criterion wording + the
        # emitted code). Never a pass/fail gate.
        try:
            from eval_alignment import compute_alignment

            report.alignment = compute_alignment(self.dataset_dir, code_map).to_dict()
        except Exception as exc:  # never let the warn metric break a run
            logger.warning("Alignment metric unavailable: %s", exc)
            report.alignment = None

        # B-093: keep the evidence a re-score needs, in one known place. A run
        # whose evidence is deleted is a run nobody can re-score.
        if self.evidence_dir is not None:
            from eval_evidence import write_run_evidence

            write_run_evidence(
                self.evidence_dir,
                code_map=code_map,
                results=results,
                verdict_map=verdict_map,
                summary=report.to_summary(),
                metadata={
                    "mode": mode,
                    "dataset": str(self.dataset_dir),
                    "pipeline": "graph" if self.use_graph else "linear",
                    "generation_mode": "regenerated" if self.regenerate else "captured",
                    "git_commit": _get_git_commit(),
                },
            )

        return report

    def _build_mock_dirs(self, repo_root: Path | None = None) -> dict[str, str]:
        """Map each localhost-mock story to the directory it must be served from.

        A dataset opts in via ``base_url`` on ``http://localhost:8781`` and an
        optional ``mock_dir`` field (served as the server root). Legacy
        datasets without ``mock_dir`` (eval-005 / lv_insurance) are served
        from the repo root (their ``generated_tests/...`` URLs resolve there).

        Each mock family must be served at root — golden keys reference
        root-relative URLs (``/cart.html`` etc.) — so stories with different
        mock dirs cannot share one server: :meth:`_ensure_mock_serves` swaps
        the server per story.

        Args:
            repo_root: Injectable repo root (tests use a scratch dir);
                defaults to the module's own location
                (``<repo>/scripts/eval/eval_runner.py``).
        """
        repo_root = (repo_root or Path(__file__).resolve().parent.parent.parent).resolve()
        result: dict[str, str] = {}
        for dataset_file in sorted(self.dataset_dir.glob("*.json")):
            try:
                data = json.loads(dataset_file.read_text(encoding="utf-8"))
            except OSError, json.JSONDecodeError:
                continue
            base_url = data.get("base_url", "")
            if "localhost:8781" not in base_url:
                continue
            story_id = str(data.get("id") or dataset_file.stem)
            mock_dir = data.get("mock_dir") or ""
            if mock_dir:
                result[story_id] = str((repo_root / mock_dir).resolve())
            else:
                # Legacy (eval-005): served from the repo root so
                # ``/generated_tests/mock_insurance_site.html`` resolves.
                result[story_id] = str(repo_root)
        return result

    def _ensure_mock_serves(self, mock_dir: str | None) -> None:
        """(Re)start the :8781 mock server when *mock_dir* differs from the current one.

        Stories that don't need the mock (live-site datasets) pass ``None``
        and leave any running server untouched. Restarting is cheap (daemon
        thread + ``allow_reuse_address``) and happens per story in both the
        regeneration and execution phases.
        """
        if mock_dir is None:
            return
        if self._mock_server is not None and self._mock_serving_dir == mock_dir:
            return
        if self._mock_server is not None:
            self._mock_server.stop()
            self._mock_server = None
        from scripts.mock_server import MockServer

        self._mock_server = MockServer.start(port=8781, directory=mock_dir)
        self._mock_serving_dir = mock_dir

    def _on_story_mock_swap(self, story_id: str) -> None:
        """Execution-phase hook: serve the right mock root for *story_id*."""
        self._ensure_mock_serves(self._story_mock_dirs.get(story_id))

    def _loaded_model_identity(self) -> tuple[str, str]:
        """Best-effort (provider, model) of the LLM that produced this run.

        Recorded into ``eval_runs`` so A/B runs across model swaps are
        comparable (the 3.6-vs-3.8 comparison this fix came from was
        hampered by an empty ``model`` column). Returns ``("", "")`` when
        no endpoint is reachable.
        """
        try:
            from src.llm_providers import auto_detect_provider

            provider = auto_detect_provider()
            # B-079: `get_loaded_model` is implemented by the concrete providers
            # (OpenAIProvider/LMStudio) but is not declared on the LLMProvider
            # base, so it must be looked up defensively. Root fix (declare an
            # optional capability on the base) lives in the protected
            # `src/llm_providers/`; this call site must not depend on the
            # attribute existing.
            get_loaded = getattr(provider, "get_loaded_model", None)
            loaded = str(get_loaded(timeout=5) or "") if callable(get_loaded) else ""
            return str(provider.provider_name), loaded
        except Exception:
            return "", ""

    def _sampling_identity(self, use_graph: bool) -> tuple[float | None, str, str | None]:
        """Resolved (temperature_sent, server_defaults, thinking) for a run.

        ``temperature_sent`` is the sampling temperature the pipeline actually
        delivers: graph runs always send 0 (agents pin ``temperature=0``);
        linear runs send ``AITEST_LLM_TEMPERATURE`` or the 0.0 pipeline
        default (``src.llm_client.llm_temperature_default``). ``None`` is
        never produced for new runs — it only existed for legacy rows before
        the pin.

        ``thinking`` records the thinking-mode policy of the run, so a future
        session can never be misled about what a number was measured with
        (the 2026-08-18 root cause: thinking models burning the token budget
        on reasoning and returning empty content). "off" = the structured
        calls (skeleton generation + resolution ranking) send
        ``enable_thinking=False`` explicitly — the linear pipeline default
        since the fix. "model-default" = graph stages currently inherit the
        model/server default (measured opt-in/out per stage is future work).

        ``server_defaults`` is a best-effort JSON snapshot of the endpoint's
        advertised sampling defaults (``/props`` on llama.cpp), so future A/Bs
        can tell model differences from launch-config differences. Falls back
        to ``{}`` when the endpoint isn't reachable.
        """
        thinking = "model-default" if use_graph else None
        if use_graph:
            temperature_sent = 0.0
        else:
            try:
                from src.llm_client import enable_thinking_default, llm_temperature_default

                temperature_sent = llm_temperature_default()
                thinking = "on" if enable_thinking_default() else "off"
            except Exception:
                temperature_sent = None
                thinking = thinking or "off"

        server_defaults: dict[str, float | int | str] = {}
        try:
            import httpx

            from src.llm_providers import auto_detect_provider

            provider = auto_detect_provider()
            base_url = str(provider.base_url)
            if not base_url.startswith("http"):
                base_url = "".join(("http://", base_url))
            # OpenAI-compatible providers use an <origin>/v1 base; /props lives
            # at the origin (llama.cpp's own endpoint).
            base_url = base_url.rstrip("/")
            if base_url.endswith("/v1"):
                base_url = base_url[: -len("/v1")]
            props = {}
            try:
                resp = httpx.get(f"{base_url}/props", timeout=5)
                if resp.status_code == 200:
                    props = resp.json()
            except Exception:
                props = {}
            # Server identity + build (mirrors llm-benchmarks' bench_manifest).
            server_defaults["model_path"] = props.get("model_path", "")
            server_defaults["build_info"] = props.get("build_info", "")
            server_defaults["model_ftype"] = props.get("model_ftype", "")
            # Sampling defaults the server would apply if unset.
            params = props.get("default_generation_settings", {}).get("params", {})
            for key in ("temperature", "top_p", "top_k", "min_p", "seed", "repeat_penalty"):
                if key in params:
                    server_defaults[key] = params[key]
            server_defaults["n_ctx"] = props.get("default_generation_settings", {}).get("n_ctx", 0)
            # Serving reality from /slots (n_ctx + speculative are the fields
            # that ACTUALLY differ between launches — see the 262k-vs-156k and
            # draft-mtp-on/off config drift that confounded the model A/B).
            try:
                slots = httpx.get(f"{base_url}/slots", timeout=5).json()
                if isinstance(slots, list) and slots:
                    s0 = slots[0]
                    server_defaults["slot_n_ctx"] = s0.get("n_ctx", 0)
                    server_defaults["speculative"] = bool(s0.get("speculative", False))
            except Exception:
                pass
        except json.JSONDecodeError:
            pass
        except Exception:
            pass
        return temperature_sent, json.dumps(server_defaults, sort_keys=True), thinking

    def _regenerate_code(self) -> tuple[dict[str, str], dict[str, float]]:
        """Regenerate code for all stories using the live pipeline.

        When ``self.use_graph`` is True, the multi-agent LangGraph pipeline
        is used for skeleton generation instead of the linear path.

        Each story gets a fresh orchestrator to avoid URL resolver state
        contamination across concurrent stories.
        """
        if self.use_graph:
            return self._regenerate_code_via_graph()

        import asyncio

        from src.llm_client import LLMClient
        from src.orchestrator import TestOrchestrator
        from src.semantic_candidate_ranker import DEFAULT_RESOLUTION_TIMEOUT
        from src.test_generator import TestGenerator

        code_map: dict[str, str] = {}
        durations: dict[str, float] = {}

        async def process_story(golden_file: Path) -> None:
            golden = load_golden_key(golden_file)
            story_id = golden["id"]

            try:
                start = datetime.now(UTC).timestamp()
                # Serve the right mock root for this story (localhost-mock
                # stories share the :8781 port; each family must be served at
                # root for golden-key page-scoping to match).
                self._ensure_mock_serves(self._story_mock_dirs.get(story_id))
                # Fresh orchestrator per story — prevents state contamination
                client = LLMClient()
                generator = TestGenerator(client=client)
                # Explicit consumer: eval measures resolution, so the timeout is
                # passed deliberately (default lives in DEFAULT_RESOLUTION_TIMEOUT).
                orchestrator = TestOrchestrator(
                    generator, pom_mode=False, resolution_timeout=DEFAULT_RESOLUTION_TIMEOUT
                )  # flat mode for validator compatibility
                code = await orchestrator.run_pipeline(
                    user_story=golden["user_story"],
                    conditions="\n".join(golden["conditions"]),
                    target_urls=[golden["base_url"]],
                )
                durations[story_id] = datetime.now(UTC).timestamp() - start
                code_map[story_id] = code
                self._collect_verdicts(story_id, orchestrator)
                logger.info("Regenerated %s", story_id)
            except Exception as e:
                logger.error("Failed to regenerate %s: %s", story_id, e)
                self._regeneration_failures.append(story_id)
                code_map[story_id] = ""

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        # Process sequentially to avoid browser/resource conflicts
        async def run_sequential() -> None:
            for f in sorted(self.dataset_dir.glob("*.json")):
                await process_story(f)

        loop.run_until_complete(run_sequential())

        return code_map, durations

    def _regenerate_code_via_graph(self) -> tuple[dict[str, str], dict[str, float]]:
        """Regenerate code using the LangGraph multi-agent pipeline.

        Each story gets a fresh orchestrator to prevent URL resolver
        state contamination. Stories are processed sequentially to
        avoid browser/resource conflicts.
        """
        import asyncio

        from src.llm_client import LLMClient
        from src.orchestrator import TestOrchestrator
        from src.semantic_candidate_ranker import DEFAULT_RESOLUTION_TIMEOUT
        from src.test_generator import TestGenerator

        code_map: dict[str, str] = {}
        durations: dict[str, float] = {}

        logger.info(
            "Regenerating code via graph pipeline for %d stories (sequential)...",
            len(list(self.dataset_dir.glob("*.json"))),
        )

        async def process_story(golden_file: Path) -> None:
            golden = load_golden_key(golden_file)
            story_id = golden["id"]

            try:
                start = datetime.now(UTC).timestamp()

                # Mock-site stories need :8781 served (same contract as the
                # linear path — see ``_regenerate_code``). Without this the graph
                # regeneration scrapes a dead port and mock datasets score ~0x,
                # polluting the graph-vs-linear comparison.
                self._ensure_mock_serves(self._story_mock_dirs.get(story_id))

                # Fresh orchestrator per story
                client = LLMClient()
                generator = TestGenerator(client=client)
                # Explicit consumer: eval measures resolution, so the timeout is
                # passed deliberately (default lives in DEFAULT_RESOLUTION_TIMEOUT).
                orchestrator = TestOrchestrator(
                    generator, pom_mode=False, resolution_timeout=DEFAULT_RESOLUTION_TIMEOUT
                )  # flat mode for validator compatibility

                # Step 1: Generate skeleton via graph
                state = await orchestrator.run_pipeline_via_graph(
                    user_story=golden["user_story"],
                    conditions="\n".join(golden["conditions"]),
                    target_urls=[golden["base_url"]],
                    auto_confirm=True,
                )

                if state is None:
                    logger.warning("Graph pipeline returned None for %s \u2014 using linear fallback", story_id)
                    code = await orchestrator.run_pipeline(
                        user_story=golden["user_story"],
                        conditions="\n".join(golden["conditions"]),
                        target_urls=[golden["base_url"]],
                    )
                elif not state.test_code:
                    logger.warning("Graph produced empty code for %s \u2014 using linear fallback", story_id)
                    code = await orchestrator.run_pipeline(
                        user_story=golden["user_story"],
                        conditions="\n".join(golden["conditions"]),
                        target_urls=[golden["base_url"]],
                    )
                else:
                    # Step 2: Feed graph skeleton into standard pipeline
                    code = await orchestrator.run_pipeline(
                        user_story=golden["user_story"],
                        conditions="\n".join(golden["conditions"]),
                        target_urls=[golden["base_url"]],
                        prebuilt_skeleton=state.test_code,
                    )

                durations[story_id] = datetime.now(UTC).timestamp() - start
                code_map[story_id] = code
                self._collect_verdicts(story_id, orchestrator)
                logger.info("Regenerated %s via graph", story_id)
            except Exception as e:
                logger.error("Failed to regenerate %s via graph: %s", story_id, e)
                self._regeneration_failures.append(story_id)
                code_map[story_id] = ""

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def run_sequential() -> None:
            for f in sorted(self.dataset_dir.glob("*.json")):
                await process_story(f)

        loop.run_until_complete(run_sequential())

        return code_map, durations

    def _save_captures(self, code_map: dict[str, str]) -> None:
        """Save regenerated code as capture files for future static CI comparison."""
        site_map = {
            "eval-001": "saucedemo",
            "eval-002": "automationexercise",
            "eval-003": "demoqa",
            "eval-004": "theinternet",
            "eval-005": "lv_insurance",
            "eval-006": "ecommerce_mock",
        }
        for story_id, code in code_map.items():
            site = site_map.get(story_id, story_id)
            capture_file = self.code_dir / f"{site}_code.py"
            capture_file.write_text(code, encoding="utf-8")
            logger.info("Saved capture: %s (%d chars)", capture_file.name, len(code))

    def run_semantic_comparison(self) -> dict[str, Any]:
        """Locator-level comparison: golden keys vs capture files. Fast, no browser."""
        import re

        results: dict[str, Any] = {"per_story": {}, "total_ph": 0, "total_matched": 0}
        site_map = {
            "eval-001": "saucedemo",
            "eval-002": "automationexercise",
            "eval-003": "demoqa",
            "eval-004": "theinternet",
            "eval-005": "lv_insurance",
            "eval-006": "ecommerce_mock",
        }

        for golden_file in sorted(self.dataset_dir.glob("*.json")):
            golden = load_golden_key(golden_file)
            story_id = golden["id"]
            site = site_map.get(story_id, story_id)
            capture_file = self.code_dir / f"{site}_code.py"

            if not capture_file.exists():
                results["per_story"][story_id] = {"error": "Capture not found"}
                continue

            capture_code = capture_file.read_text(encoding="utf-8")

            # Extract (action, description) → locator from capture
            capture_map: dict[tuple[str, str], str] = {}
            for line in capture_code.splitlines():
                m = re.match(
                    r'\s*evidence_tracker\.(\w+)\(["\']([^"\']+)["\'].*label=["\']([^"\']+)["\']',
                    line,
                )
                if m:
                    action = m.group(1).upper().replace("ASSERT_VISIBLE", "ASSERT").replace("NAVIGATE", "GOTO")
                    capture_map[(action, m.group(3))] = m.group(2)

            # Compare golden key placeholders against capture locators
            story_total = 0
            story_matched = 0
            for crit in golden.get("golden_resolutions", []):
                for ph in crit.get("placeholders", []):
                    story_total += 1
                    ph_action = ph["action"]
                    ph_desc = ph["description"]
                    expected_loc = ph.get("expected_locator", "")
                    tolerance = ph.get("tolerance_selectors", [])

                    for (ca_action, ca_desc), ca_loc in capture_map.items():
                        if ca_action == ph_action:
                            ca_tokens = set(ca_desc.lower().split())
                            ph_tokens = set(ph_desc.lower().split())
                            if ca_tokens & ph_tokens:
                                if ca_loc == expected_loc or ca_loc in tolerance:
                                    story_matched += 1
                                    break

            results["per_story"][story_id] = {
                "total": story_total,
                "matched": story_matched,
                "accuracy": story_matched / story_total * 100 if story_total else 0,
            }
            results["total_ph"] += story_total
            results["total_matched"] += story_matched

        results["accuracy"] = results["total_matched"] / results["total_ph"] * 100 if results["total_ph"] else 0
        return results

    def print_semantic_report(self, results: dict[str, Any]) -> None:
        """Print the semantic comparison report."""
        print("=" * 70)
        print("SEMANTIC COMPARISON (locator-level — no browser)")
        print("=" * 70)
        print(f"\n  Placeholders evaluated: {results['total_ph']}")
        print(f"  Semantic matches:      {results['total_matched']}")
        print(f"  Accuracy:              {results['accuracy']:.1f}%")
        print()
        print("-" * 70)
        for story_id, data in sorted(results["per_story"].items()):
            if "error" in data:
                print(f"  {story_id}: ERROR — {data['error']}")
            else:
                print(f"  {story_id}: {data['matched']}/{data['total']} ({data['accuracy']:.1f}%)")
        print("=" * 70)
