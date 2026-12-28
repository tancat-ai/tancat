"""Shared UI constants and helpers."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.pytest_output_parser import RunResult
    from src.ui_pipeline import PipelineSessionState

# Whitelist of session state keys the pipeline is allowed to overwrite.
# Avoids Streamlit crash: "st.session_state.<key> cannot be modified after
# the widget with key <key> is instantiated".
PIPELINE_KEYS: set[str] = {
    "pipeline_results",
    "pipeline_skeleton",
    "pipeline_saved_path",
    "pipeline_manifest_path",
    "pipeline_error",
    "pipeline_unresolved",
    "pipeline_selector_reuses",
    "pipeline_scraped_pages",
    "pipeline_urls",
    "pipeline_criteria",
    "pipeline_conditions",
    "pipeline_verification_verdicts",
    "pipeline_run_result",
    "pipeline_run_output",
    "pipeline_run_command",
    "pipeline_run_return_code",
    "pipeline_local_report",
    "pipeline_jira_report",
    "pipeline_jira_blocked",
    "pipeline_html_report",
    "pipeline_local_report_path",
    "pipeline_jira_report_path",
    "pipeline_html_report_path",
    "pipeline_scraper_warnings",
    "pipeline_scraper_errors",
    "pipeline_journey_captured_count",
}


def sync_pipeline_keys(session: PipelineSessionState) -> None:
    """Sync pipeline-managed keys from a session wrapper back to st.session_state.

    Uses PIPELINE_KEYS whitelist to avoid overwriting widget-owned keys.
    """
    import streamlit as st

    for key in PIPELINE_KEYS:
        value = session.get(key)
        if value is not None:
            st.session_state[key] = value


def package_root_for_saved_path(saved_path: str | Path) -> Path:
    """Return the package directory for a saved suite path (file or directory)."""
    path = Path(saved_path)
    if path.is_file() or path.suffix == ".py":
        path = path.parent
    return path


def runs_for_package(package_root: str | Path) -> list[Any]:
    """Every recorded execution belonging to *package_root*, oldest first.

    ``load_all_executions`` returns the whole workspace ledger; the Run & Fix
    pageneeds only this suite's runs so its history count cannot read 0 or
    count another package's runs.
    """
    from src.run_result_persistence import load_all_executions

    root = package_root_for_saved_path(package_root)
    try:
        target = root.resolve()
    except OSError:
        target = root.absolute()
    matched: list[Any] = []
    for run in load_all_executions():
        test_package = str(getattr(run, "test_package", "") or "").strip()
        if not test_package:
            continue
        candidate = Path(test_package)
        try:
            candidate = candidate.resolve()
        except OSError:
            candidate = candidate.absolute()
        if candidate == target:
            matched.append(run)
    return matched


def refresh_run_history_state(saved_path: str | Path | None = None) -> None:
    """Reload the suite's run history after a run so counts update without a reload.

    Run & Fix renders the suite identity and the Saved Packages summary from
    state; after ``run_saved_test`` persists an execution, these keys still held
    the pre-run values until a manual refresh.
    """
    import streamlit as st

    from src.run_result_persistence import compute_run_history, get_flaky_tests

    raw = str(
        saved_path or st.session_state.get("pipeline_saved_path") or st.session_state.get("loaded_package_root") or ""
    )
    if not raw:
        return
    root = package_root_for_saved_path(raw)
    runs = runs_for_package(root)
    loaded_root = str(st.session_state.get("loaded_package_root") or "")
    matches_loaded = not loaded_root or package_root_for_saved_path(loaded_root) == root
    if not matches_loaded:
        return
    st.session_state.loaded_package_runs = [asdict(run) for run in runs]
    if runs:
        history = compute_run_history(runs)
        st.session_state.loaded_package_history = asdict(history)
        flaky = get_flaky_tests(runs)
        st.session_state.loaded_package_flaky = [{"name": name, "counts": counts} for name, counts in flaky]
    else:
        st.session_state.loaded_package_history = None
        st.session_state.loaded_package_flaky = []
    manifest_path = root / "package_manifest.json"
    if loaded_root and manifest_path.is_file():
        try:
            updated = json.loads(manifest_path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            updated = None
        if isinstance(updated, dict):
            st.session_state.loaded_package_manifest = updated


def store_run_report_in_session(
    session: PipelineSessionState,
    *,
    criteria_text: str,
    generated_code: str,
    run_result: RunResult,
    saved_path: str,
) -> None:
    """Build the report bundle for a finished run and store it in *session*.

    This is the service steps behind the UI's ``_store_run_report`` without
    Streamlit: the pipeline parity gate's Streamlit leg calls it on a
    ``PipelineSessionState`` (t-1973).
    """
    from src.ui_pipeline import build_report_bundle, store_report_bundle

    bundle = build_report_bundle(
        criteria_text=criteria_text,
        generated_code=generated_code,
        run_result=run_result,
        saved_path=saved_path,
    )
    store_report_bundle(bundle, session)
    sync_pipeline_keys(session)


def store_run_report(
    *,
    criteria_text: str,
    generated_code: str,
    run_result: RunResult,
    saved_path: str,
) -> None:
    """Build and store the report bundle after a test run."""
    import streamlit as st

    from src.ui_pipeline import PipelineSessionState

    # t-1783: the run is persisted by ``PipelineRunService.run_saved_test``, which is the
    # one place that decides and counts a run. Persisting here as well counted every UI
    # run twice, so the free-tier cap arrived in half the runs it promises.
    session = PipelineSessionState({str(k): v for k, v in st.session_state.items()})
    store_run_report_in_session(
        session,
        criteria_text=criteria_text,
        generated_code=generated_code,
        run_result=run_result,
        saved_path=saved_path,
    )
