"""Report download buttons."""

from __future__ import annotations

import streamlit as st


class RenderDownloads:
    """Render report download buttons."""

    @staticmethod
    def render() -> None:
        download_cols = st.columns(4)
        from src.ui_pipeline import safe_read_text

        download_cols[0].download_button(
            label="Download Manifest",
            data=safe_read_text(st.session_state.get("pipeline_manifest_path", "")),
            file_name="scrape_manifest.json",
            mime="application/json",
            icon=":material/download:",
            disabled=not bool(st.session_state.get("pipeline_manifest_path")),
        )
        download_cols[1].download_button(
            label="Download Local Report",
            data=st.session_state.get("pipeline_local_report", ""),
            file_name="report_local.md",
            mime="text/markdown",
            icon=":material/download:",
            disabled=not bool(st.session_state.get("pipeline_local_report")),
        )
        download_cols[2].download_button(
            label="Download Jira-ready Markdown",
            data=st.session_state.get("pipeline_jira_report", ""),
            file_name="report_jira.md",
            mime="text/markdown",
            icon=":material/download:",
            disabled=not bool(st.session_state.get("pipeline_jira_report")),
        )
        download_cols[3].download_button(
            label="Download HTML Report",
            data=st.session_state.get("pipeline_html_report", ""),
            file_name="report.html",
            mime="text/html",
            icon=":material/download:",
            disabled=not bool(st.session_state.get("pipeline_html_report")),
        )

        # Report paths
        blocked = str(st.session_state.get("pipeline_jira_blocked", "") or "")
        if blocked:
            # t-1970: a refusal is always said in a sentence on screen, not only
            # a dead download button (the menu prints the same sentence).
            st.warning(f"Jira-ready Markdown: not produced - {blocked}")
        path_rows = [
            ("Local report", st.session_state.get("pipeline_local_report_path", "")),
            ("Jira-ready Markdown", st.session_state.get("pipeline_jira_report_path", "")),
            ("HTML report", st.session_state.get("pipeline_html_report_path", "")),
        ]
        if any(path for _label, path in path_rows):
            with st.expander("Report file locations", icon=":material/folder_open:", expanded=False):
                for label, path in path_rows:
                    if path:
                        st.caption(f"{label}: {path}")
