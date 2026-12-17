"""Results display panel and run handlers."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from src.storage import get_storage


class ResultsPanel:
    """Renders the pipeline results section."""

    @staticmethod
    def render_tabs(results: str, skeleton: str, saved_path: str, manifest_path: str) -> None:
        """Render the final code and skeleton tabs."""
        results_tab, skeleton_tab, scrape_tab = st.tabs(["Final Code", "Skeleton", "Scrape Summary"])

        with results_tab:
            st.code(results, language="python")
            if saved_path:
                st.caption(f"Saved package: {saved_path}")
            if manifest_path:
                st.caption(f"Manifest: {manifest_path}")
            st.download_button(
                label="Download Final Test Script",
                data=results,
                file_name="generated_test.py",
                mime="text/x-python",
                icon=":material/download:",
            )

        with skeleton_tab:
            if skeleton.strip():
                st.code(skeleton, language="python")
            else:
                st.caption("No skeleton was saved for this suite.")

        with scrape_tab:
            st.write("Pages scraped:")
            urls = st.session_state.get("pipeline_urls", [])
            scraped_pages = st.session_state.get("pipeline_scraped_pages", {})
            if urls:
                for url in urls:
                    element_count = len(scraped_pages.get(url, []))
                    st.write(f"- {url} ({element_count} elements)")
            else:
                st.write("- No URLs were available to scrape.")

            unresolved = st.session_state.get("pipeline_unresolved", [])
            if unresolved:
                st.warning("Some placeholders were unresolved and were converted into explicit pytest skips.")
                for unresolved_ph in unresolved:
                    st.code(unresolved_ph, language="python")

            # t-1656: one field answering several criteria is stated, not decided.
            reuses = st.session_state.get("pipeline_selector_reuses", [])
            if reuses:
                for reuse_line in reuses:
                    st.info(reuse_line)

    @staticmethod
    def render_run_section() -> None:
        """Render the suite run actions: run, retry failures, or build a bug report."""
        saved_path = st.session_state.get("pipeline_saved_path", "")
        previous_run_result = st.session_state.get("pipeline_run_result")

        from src.pytest_output_parser import is_run_result

        rerun_disabled = not bool(saved_path) or previous_run_result is None
        has_failures = is_run_result(previous_run_result) and any(
            r.status in ("failed", "error") for r in previous_run_result.results
        )

        st.subheader("Run the suite", icon=":material/play_arrow:")
        with st.container(horizontal=True, vertical_alignment="center"):
            if st.button(
                "Run Generated Tests",
                type="primary",
                icon=":material/play_arrow:",
                disabled=not bool(saved_path),
            ):
                _handle_run_tests()
            if st.button(
                "Re-run Failed Only",
                icon=":material/refresh:",
                disabled=rerun_disabled,
            ):
                _handle_rerun_failed()
            if st.button(
                "Generate Bug Report",
                icon=":material/bug_report:",
                disabled=not has_failures,
            ):
                _handle_generate_bug_report()

        # Render run errors inline here — not in the shared pipeline_error slot,
        # which displays up near "Run Intelligent Pipeline" and is off-screen.
        run_tests_error = st.session_state.get("run_tests_error", "")
        if run_tests_error:
            st.error(run_tests_error, icon=":material/error:")


def _handle_generate_bug_report() -> None:
    """Handle the 'Generate Bug Report' button click."""
    from src.cli.evidence_generator import BugEvidenceGenerator
    from src.pytest_output_parser import is_run_result

    run_result = st.session_state.get("pipeline_run_result")
    if not is_run_result(run_result):
        st.error("No test results available. Run tests first.")
        return

    failed = [r for r in run_result.results if r.status in ("failed", "error")]
    if not failed:
        st.success("No failures — nothing to report.")
        return

    try:
        generator = BugEvidenceGenerator()
        generator.process_run_result(run_result)

        output_dir = get_storage().generated_tests_dir()
        output_dir.mkdir(exist_ok=True)
        output_path = str(output_dir / "bug_report.txt")
        report_path = generator.generate_bug_report(output_path)

        st.session_state.pipeline_bug_report = Path(report_path).read_text(encoding="utf-8")
        st.session_state.pipeline_bug_report_path = report_path

        st.success(f"Bug report generated for {len(failed)} failure(s)")
        st.code(st.session_state.pipeline_bug_report, language="text")
        st.download_button(
            label="Download Bug Report",
            data=st.session_state.pipeline_bug_report,
            file_name="bug_report.txt",
            mime="text/plain",
        )
        st.rerun()
    except Exception as exc:
        st.error(f"Bug report generation failed: {exc}")


def _handle_run_tests() -> None:
    """Handle the 'Run Generated Tests' button click."""
    from src.pipeline_run_service import PipelineRunService

    st.session_state.run_tests_error = ""
    try:
        with st.spinner("Running generated tests with pytest. This can take a few minutes..."):
            execution_result = PipelineRunService().run_saved_test(st.session_state.pipeline_saved_path)
            st.session_state.pipeline_run_result = execution_result.run_result
            st.session_state.pipeline_run_output = execution_result.display_output
            st.session_state.pipeline_run_command = " ".join(execution_result.command)
            st.session_state.pipeline_run_return_code = execution_result.return_code
            _store_run_report()
        st.rerun()
    except Exception as exc:
        st.session_state.run_tests_error = f"Failed to run generated tests: {exc}"
        st.rerun()


def _handle_rerun_failed() -> None:
    """Handle the 'Re-run Failed Only' button click."""
    from src.pipeline_run_service import PipelineRunService, merge_rerun_results

    previous_run_result = st.session_state.pipeline_run_result
    st.session_state.run_tests_error = ""
    try:
        with st.spinner("Re-running failed generated tests with pytest..."):
            execution_result = PipelineRunService().run_saved_test(
                st.session_state.pipeline_saved_path,
                rerun_failed_only=True,
                previous_run=previous_run_result,
            )
            # Merge so the table keeps the passing tests and only the re-run
            # tests take their new outcome (a failed-only run alone would drop
            # the passes from the view).
            if previous_run_result is not None and execution_result.run_result.results:
                st.session_state.pipeline_run_result = merge_rerun_results(
                    previous_run_result, execution_result.run_result
                )
            else:
                st.session_state.pipeline_run_result = execution_result.run_result
            st.session_state.pipeline_run_output = execution_result.display_output
            st.session_state.pipeline_run_command = " ".join(execution_result.command)
            st.session_state.pipeline_run_return_code = execution_result.return_code
            _store_run_report()
        st.rerun()
    except Exception as exc:
        st.session_state.run_tests_error = f"Failed to rerun generated tests: {exc}"
        st.rerun()


def _store_run_report() -> None:
    """Build and store the report bundle after a test run."""
    from src.ui.shared import store_run_report as _shared_store

    _shared_store(
        criteria_text=st.session_state.pipeline_criteria,
        generated_code=st.session_state.pipeline_results,
        run_result=st.session_state.pipeline_run_result,
        saved_path=st.session_state.pipeline_saved_path,
    )
