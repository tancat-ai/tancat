"""Shared UI constants and helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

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
