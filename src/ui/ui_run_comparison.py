"""Run comparison view - pick any two runs from the active storage location."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import streamlit as st

from src.paths import RUN_RECORD, list_run_package_dirs
from src.run_result_persistence import PersistedRunResult, load_all_executions
from src.storage import get_storage

_STATUS_WORDS = {
    "passed": "Passed",
    "failed": "Failed",
    "skipped": "Skipped",
    "error": "Error",
    "partial_pass": "Partial pass",
    "missing": "Missing",
}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
#: The result buckets used by both the table text and the Result filter.
#: "Passed" is strictly total > 0 with every test passed; a run with skipped
#: tests has its own bucket, so the filter can never call a partial/skipped run
#: a clean pass. "No tests" is a recorded zero-count execution; "Not run yet"
#: is no recorded counts at all. "Other result" covers inconsistent/unknown
#: totals instead of guessing Passed or Has failures.
_RESULT_ALL = "All results"
_RESULT_PASSED = "Passed"
_RESULT_PASSED_WITH_SKIPS = "Passed with skips"
_RESULT_SKIPPED_ONLY = "Skipped only"
_RESULT_HAS_FAILURES = "Has failures"
_RESULT_NO_TESTS = "No tests"
_RESULT_NOT_RUN = "Not run yet"
_RESULT_OTHER = "Other result"
_RESULT_OPTIONS = (
    _RESULT_ALL,
    _RESULT_PASSED,
    _RESULT_PASSED_WITH_SKIPS,
    _RESULT_SKIPPED_ONLY,
    _RESULT_HAS_FAILURES,
    _RESULT_NO_TESTS,
    _RESULT_NOT_RUN,
    _RESULT_OTHER,
)
_NO_STORY = "(no story recorded)"
_NO_SITE = "(no site recorded)"


def _status_word(status: str) -> str:
    value = str(status or "").strip()
    return _STATUS_WORDS.get(value.lower().replace(" ", "_"), value.replace("_", " ").title())


def _run_short_label(run: PersistedRunResult) -> str:
    """Readable date and time from a run id or recorded timestamp."""
    ts = run.created_at or run.run_id
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})T?[\s_-]?(\d{2}):?(\d{2})", ts)
    if m:
        _y, mo, d, h, mi = m.groups()
        return f"{mo}-{d} {h}:{mi}"
    return ts[:16]


def _run_label(run: PersistedRunResult) -> str:
    """Human-readable run label: date, time, and counts in words."""
    return f"{_run_short_label(run)} - {run.passed} passed, {run.failed} failed, {run.skipped} skipped / {run.total}"


def _delta_label(sa: str, sb: str) -> str:
    if sa == sb:
        return "Same"
    if sb == "passed":
        return "Fixed"
    if sa == "passed":
        return "Regressed"
    return "Changed"


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _parse_when(raw: str, run_id: str) -> datetime | None:
    text = str(raw or "").strip()
    if text:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):?(\d{2})", text)
        if match:
            try:
                return datetime(
                    int(match.group(1)),
                    int(match.group(2)),
                    int(match.group(3)),
                    int(match.group(4)),
                    int(match.group(5)),
                    tzinfo=UTC,
                )
            except ValueError:
                pass
    match = re.match(r"^(\d{8})-(\d{6})", str(run_id or ""))
    if match:
        try:
            return datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        except ValueError:
            pass
    return None


def _date_text(when: datetime | None, raw: str) -> str:
    if when is not None:
        return f"{_MONTHS[when.month - 1]} {when.day:02d}, {when.hour:02d}:{when.minute:02d}"
    text = str(raw or "").strip()
    return text[:16] if text else "Date not recorded"


def _clean_text(value: object) -> str:
    return " ".join(str(value or "").split())


def _short_story(story: str, limit: int = 72) -> str:
    text = _clean_text(story) or _NO_STORY
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _site_label(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    return parsed.netloc or text


def _normalise_counts(raw: dict[str, Any]) -> dict[str, int]:
    passed = int(raw.get("passed", 0) or 0)
    failed = int(raw.get("failed", 0) or 0)
    skipped = int(raw.get("skipped", 0) or 0)
    errors = int(raw.get("errors", 0) or 0)
    total_raw = raw.get("total")
    total = int(total_raw) if total_raw not in (None, "") else passed + failed + skipped + errors
    return {"total": total, "passed": passed, "failed": failed, "skipped": skipped, "errors": errors}


def _counts_from_files(run_data: dict[str, Any], manifest: dict[str, Any]) -> dict[str, int] | None:
    outcome = run_data.get("outcome")
    if isinstance(outcome, dict):
        return _normalise_counts(outcome)
    manifest_counts = _normalise_counts(manifest) if manifest else None
    if manifest_counts is not None and any(
        manifest_counts[key] for key in ("total", "passed", "failed", "skipped", "errors")
    ):
        return manifest_counts
    return None


def _result_kind(counts: dict[str, int] | None) -> str:
    """Classify a run into one truthful Result bucket.

    Buckets, in check order:

    - Has failures: failed > 0 or errors > 0 (any red result; skipped/passed
      may coexist but the run is still not green).
    - No tests: a recorded execution with total == 0 and all counts zero.
    - Passed: total > 0, passed == total, and failed == errors == skipped == 0.
    - Passed with skips: total > 0, passed > 0, skipped > 0, failed == errors
      == 0, and passed + skipped == total.
    - Skipped only: total > 0, passed == 0, skipped == total, failed == errors
      == 0.
    - Not run yet: no recorded counts at all.
    - Other result: inconsistent or unknown totals (for example passed less
      than total with no skipped/failed/error count); never guessed as Passed.
    """
    if counts is None:
        return _RESULT_NOT_RUN
    total = int(counts["total"])
    passed = int(counts["passed"])
    failed = int(counts["failed"])
    skipped = int(counts["skipped"])
    errors = int(counts["errors"])
    if failed > 0 or errors > 0:
        return _RESULT_HAS_FAILURES
    if total == 0 and passed == 0 and skipped == 0 and failed == 0 and errors == 0:
        return _RESULT_NO_TESTS
    if total > 0 and failed == 0 and errors == 0 and skipped == 0 and passed == total:
        return _RESULT_PASSED
    if total > 0 and failed == 0 and errors == 0 and passed > 0 and skipped > 0 and passed + skipped == total:
        return _RESULT_PASSED_WITH_SKIPS
    if total > 0 and failed == 0 and errors == 0 and passed == 0 and skipped == total:
        return _RESULT_SKIPPED_ONLY
    return _RESULT_OTHER


def _result_text(counts: dict[str, int] | None) -> tuple[str, str]:
    """Return (readable result summary, result kind) for the picker and filter."""
    kind = _result_kind(counts)
    if kind == _RESULT_NOT_RUN:
        return "Not run yet", kind
    if kind == _RESULT_NO_TESTS:
        return "No tests ran", kind
    assert counts is not None
    parts = [f"{counts['passed']} passed"]
    if counts["failed"]:
        parts.append(f"{counts['failed']} failed")
    if counts["skipped"]:
        parts.append(f"{counts['skipped']} skipped")
    if counts["errors"]:
        parts.append(f"{counts['errors']} errors")
    return ", ".join(parts), kind


def _path_key(value: str | Path) -> str:
    try:
        resolved = str(Path(value).resolve())
    except OSError:
        resolved = os.path.abspath(str(value))
    return os.path.normcase(resolved)


def _ledger_executions(storage: Any) -> list[PersistedRunResult]:
    db_getter = getattr(storage, "db_path", None)
    try:
        db_path = db_getter() if callable(db_getter) else db_getter
    except Exception:
        db_path = None
    if db_path is not None and not Path(db_path).is_file():
        return []
    try:
        return load_all_executions()
    except Exception:
        return []


def _latest_execution(
    package_dir: Path, run_id: str, executions: list[PersistedRunResult]
) -> PersistedRunResult | None:
    package_key = _path_key(package_dir)
    exact: list[PersistedRunResult] = []
    by_id: list[PersistedRunResult] = []
    for execution in executions:
        if execution.run_id == run_id:
            by_id.append(execution)
        test_package = str(execution.test_package or "").strip()
        if not test_package:
            if execution.run_id == run_id:
                exact.append(execution)
            continue
        key = _path_key(test_package)
        if key == package_key or key.startswith(package_key + os.sep):
            exact.append(execution)
    matches = exact or (by_id if len(by_id) == 1 else [])
    if not matches:
        return None
    return max(matches, key=lambda item: (str(item.created_at or ""), int(item.execution_id or 0)))


@dataclass(frozen=True)
class RunRecord:
    """One run folder with a readable run.json, ready for the Compare Runs picker."""

    run_id: str
    workspace: str
    date_text: str
    story: str
    site: str
    result: str
    result_kind: str
    package_dir: Path
    run_json_path: Path
    execution: PersistedRunResult | None
    sort_key: float


def _workspace_dirs(root: Path) -> list[tuple[str, Path]]:
    workspaces: list[tuple[str, Path]] = [("default", root)]
    if not root.is_dir():
        return workspaces
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError:
        return workspaces
    for child in children:
        if child.is_dir() and child.name != "runs" and not child.name.startswith(".") and (child / "runs").is_dir():
            workspaces.append((child.name, child))
    return workspaces


def list_active_runs(storage: Any | None = None) -> tuple[list[RunRecord], Path]:
    """List runs with a readable run.json under the active storage location.

    The artefacts root comes from the active storage (TANCAT_ARTEFACTS_ROOT,
    TANCAT_STORAGE_ROOT or the configured default). Both the default workspace
    (``<root>/runs``) and named workspaces (``<root>/<workspace>/runs``) are
    checked through :func:`src.paths.list_run_package_dirs`. A run without a
    readable ``package/run.json`` is skipped. Result counts come from the run
    ledger when it has the run, else from the run/package metadata.
    """
    active = storage or get_storage()
    root_getter = getattr(active, "artefacts_root", None)
    if callable(root_getter):
        root = Path(root_getter())
    elif root_getter is not None:
        root = Path(root_getter)
    else:
        legacy = getattr(active, "root", None)
        root = Path(legacy() if callable(legacy) else legacy or ".")
    executions = _ledger_executions(active)
    records: list[RunRecord] = []
    for fallback_workspace, workspace_dir in _workspace_dirs(root):
        for package_dir in list_run_package_dirs(workspace_dir):
            run_dir = package_dir.parent
            run_json_path = run_dir / RUN_RECORD
            if not run_json_path.is_file():
                continue
            try:
                run_data = json.loads(run_json_path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                continue
            if not isinstance(run_data, dict):
                continue
            manifest = _read_json_object(package_dir / "package_manifest.json")
            run_id = str(run_data.get("run_id") or run_dir.name).strip() or run_dir.name
            workspace = str(run_data.get("workspace") or fallback_workspace or "default").strip() or "default"
            story = _clean_text(run_data.get("story") or manifest.get("source_story") or "")
            site = _site_label(str(run_data.get("url") or manifest.get("starting_url") or ""))
            raw_date = str(
                run_data.get("created_at")
                or run_data.get("started_at")
                or run_data.get("finished_at")
                or manifest.get("created_at")
                or manifest.get("last_run_at")
                or ""
            )
            when = _parse_when(raw_date, run_id)
            execution = _latest_execution(package_dir, run_id, executions)
            counts: dict[str, int] | None
            if execution is not None:
                counts = {
                    "total": int(execution.total),
                    "passed": int(execution.passed),
                    "failed": int(execution.failed),
                    "skipped": int(execution.skipped),
                    "errors": int(execution.errors),
                }
            else:
                counts = _counts_from_files(run_data, manifest)
            result_text, result_kind = _result_text(counts)
            records.append(
                RunRecord(
                    run_id=run_id,
                    workspace=workspace,
                    date_text=_date_text(when, raw_date),
                    story=story,
                    site=site,
                    result=result_text,
                    result_kind=result_kind,
                    package_dir=package_dir,
                    run_json_path=run_json_path,
                    execution=execution,
                    sort_key=when.timestamp() if when is not None else 0.0,
                )
            )
    records.sort(key=lambda record: (record.sort_key, record.run_id), reverse=True)
    return records, root


def _story_option(record: RunRecord) -> str:
    return _clean_text(record.story) or _NO_STORY


def _site_option(record: RunRecord) -> str:
    return record.site or _NO_SITE


def _picker_label(record: RunRecord) -> str:
    return f"{record.date_text} | {_short_story(record.story, 36)} | {record.run_id}"


class RunComparison:
    """Compare any two runs from the active storage location, per test."""

    def __init__(self) -> None:
        pass

    def render(self) -> None:
        runs, root = list_active_runs()
        st.divider()
        st.subheader("Compare runs", icon=":material/compare_arrows:")
        st.caption(
            "Pick two runs from this storage location. Each test's status in both runs is shown with what changed."
        )
        if not runs:
            st.info(
                f"No runs found under {root}. A run is created by Test Generator or `tancat run-tests`.",
                icon=":material/info:",
            )
            return

        stories = ["All stories"] + sorted({_story_option(run) for run in runs})
        sites = ["All sites"] + sorted({_site_option(run) for run in runs})
        workspaces = ["All workspaces"] + sorted({run.workspace for run in runs})
        st_filter, site_filter, workspace_filter, result_filter = st.columns(4)
        with st_filter:
            story_value = st.selectbox("Story", stories, key="compare_filter_story")
        with site_filter:
            site_value = st.selectbox("Site", sites, key="compare_filter_site")
        with workspace_filter:
            workspace_value = st.selectbox("Workspace", workspaces, key="compare_filter_workspace")
        with result_filter:
            result_value = st.selectbox("Result", list(_RESULT_OPTIONS), key="compare_filter_result")

        filtered: list[RunRecord] = []
        for run in runs:
            if story_value != "All stories" and _story_option(run) != story_value:
                continue
            if site_value != "All sites" and _site_option(run) != site_value:
                continue
            if workspace_value != "All workspaces" and run.workspace != workspace_value:
                continue
            if result_value != _RESULT_ALL and run.result_kind != result_value:
                continue
            filtered.append(run)

        if not filtered:
            st.info("No runs match these filters.", icon=":material/info:")
            return

        st.dataframe(
            [
                {
                    "Date": run.date_text,
                    "Story": _short_story(run.story),
                    "Site": _site_option(run),
                    "Workspace": run.workspace,
                    "Result": run.result,
                    "Run id": run.run_id,
                }
                for run in filtered
            ],
            width="stretch",
            hide_index=True,
        )

        if len(filtered) < 2:
            st.info(
                f"Need at least two matching runs to compare (found {len(filtered)}). "
                "A run is created by Test Generator or `tancat run-tests`.",
                icon=":material/info:",
            )
            return

        labels = [_picker_label(run) for run in filtered]
        col_a, col_b = st.columns(2)
        with col_a:
            idx_a = st.selectbox(
                "Run A",
                range(len(labels)),
                format_func=lambda i: labels[i],
                index=min(1, len(labels) - 1),
                key="compare_run_a",
            )
        with col_b:
            idx_b = st.selectbox(
                "Run B",
                range(len(labels)),
                format_func=lambda i: labels[i],
                index=0,
                key="compare_run_b",
            )
        if idx_a == idx_b:
            st.warning("Run A and Run B are the same run - pick two different runs.", icon=":material/warning:")
            return
        run_a = filtered[idx_a]
        run_b = filtered[idx_b]
        missing = [run.run_id for run in (run_a, run_b) if run.execution is None or not run.execution.results]
        if missing:
            st.info(
                "No per-test result is recorded for "
                + ", ".join(missing)
                + ". Run the suite from Run & Fix or `tancat run-tests`, then compare.",
                icon=":material/info:",
            )
            return

        assert run_a.execution is not None and run_b.execution is not None
        status_a = {result.name: result.status for result in run_a.execution.results}
        status_b = {result.name: result.status for result in run_b.execution.results}
        all_tests = sorted(set(status_a) | set(status_b))

        rows: list[dict[str, str]] = []
        for name in all_tests:
            sa = status_a.get(name, "missing")
            sb = status_b.get(name, "missing")
            rows.append(
                {
                    "Test": name,
                    f"A - {run_a.date_text}": _status_word(sa),
                    f"B - {run_b.date_text}": _status_word(sb),
                    "Change": _delta_label(sa, sb),
                }
            )
        st.dataframe(rows, width="stretch", hide_index=True)

        changed = [row for row in rows if row["Change"] != "Same"]
        fixed = sum(1 for row in rows if row["Change"] == "Fixed")
        regressed = sum(1 for row in rows if row["Change"] == "Regressed")
        c1, c2, c3 = st.columns(3)
        c1.metric("Changed", len(changed), border=True)
        c2.metric("Fixed", fixed, border=True)
        c3.metric("Regressed", regressed, border=True)


def _status_label(run: PersistedRunResult) -> str:
    return f"{run.passed} passed, {run.failed} failed"
