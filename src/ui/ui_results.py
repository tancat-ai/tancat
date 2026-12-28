"""Results display panel, run handlers and the Run & Fix suite identity."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import streamlit as st

from src.storage import get_storage

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_TEST_FUNCTION = re.compile(r"^\s*(?:async\s+)?def\s+test_[A-Za-z0-9_]*\s*\(", re.MULTILINE)
_RUN_ID_STAMP = re.compile(r"^(\d{8})-(\d{6})")


def _human_date(value: datetime) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]} {value.year}"


def _format_suite_date(raw: str, run_id: str) -> str:
    """Format an ISO date or a run-id timestamp as ``23 Dec 2026``."""
    text = str(raw or "").strip()
    if text:
        try:
            return _human_date(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            pass
        match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
        if match:
            try:
                return _human_date(datetime(int(match.group(1)), int(match.group(2)), int(match.group(3))))
            except ValueError:
                pass
    match = _RUN_ID_STAMP.match(run_id)
    if match:
        try:
            return _human_date(datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S"))
        except ValueError:
            pass
    return ""


def _resolve_suite_dir(saved_path: str) -> Path:
    path = Path(saved_path)
    root = path.parent if (path.is_file() or path.suffix == ".py") else path
    if not (root / "package_manifest.json").is_file():
        candidate = root / "package"
        if (candidate / "package_manifest.json").is_file() or any(candidate.glob("test_*.py")):
            return candidate
    return root


def _read_json_object(path: Path) -> dict[str, object]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _count_suite_tests(suite_dir: Path, manifest: dict[str, object]) -> int:
    raw_files = manifest.get("generated_test_files")
    declared = [Path(str(name)).name for name in raw_files if str(name).strip()] if isinstance(raw_files, list) else []
    paths = [suite_dir / name for name in declared] if declared else sorted(suite_dir.glob("test_*.py"))
    found = 0
    for path in paths:
        try:
            found += len(_TEST_FUNCTION.findall(path.read_text(encoding="utf-8")))
        except OSError:
            continue
    if found:
        return found
    if declared:
        return len(declared)
    return len(paths)


def _short_suite_path(suite_dir: Path) -> str:
    try:
        resolved = suite_dir.resolve()
    except OSError:
        resolved = suite_dir.absolute()
    try:
        workspace = get_storage().workspace_dir().resolve()
        relative = resolved.relative_to(workspace)
        if str(relative) not in ("", "."):
            return str(relative)
    except OSError, RuntimeError, ValueError:
        pass
    parts = resolved.parts
    if len(parts) > 3:
        return os.path.join("...", *parts[-3:])
    return str(resolved)


@dataclass(frozen=True)
class SuiteIdentity:
    """What the Run & Fix page says about the suite it is about to run."""

    package_name: str
    run_id: str
    date_text: str
    test_count: int
    short_path: str
    full_path: str


def build_suite_identity(saved_path: str) -> SuiteIdentity | None:
    """Read the current suite's identity from its manifest and run record."""
    if not str(saved_path or "").strip():
        return None
    suite_dir = _resolve_suite_dir(str(saved_path))
    manifest = _read_json_object(suite_dir / "package_manifest.json")
    run_record: dict[str, object] = {}
    for candidate in (suite_dir / "run.json", suite_dir.parent / "run.json"):
        if candidate.is_file():
            run_record = _read_json_object(candidate)
            if run_record:
                break

    run_id = str(manifest.get("run_id") or run_record.get("run_id") or "").strip()
    if not run_id and suite_dir.name == "package" and suite_dir.parent.name:
        run_id = suite_dir.parent.name
    package_name = str(manifest.get("package_name") or "").strip()
    if not package_name:
        package_name = run_id if suite_dir.name == "package" and run_id else suite_dir.name

    created = str(
        run_record.get("created_at")
        or manifest.get("created_at")
        or manifest.get("last_run_at")
        or run_record.get("started_at")
        or ""
    )
    return SuiteIdentity(
        package_name=package_name or suite_dir.name,
        run_id=run_id,
        date_text=_format_suite_date(created, run_id),
        test_count=_count_suite_tests(suite_dir, manifest),
        short_path=_short_suite_path(suite_dir),
        full_path=str(suite_dir.resolve()),
    )


def render_suite_identity(saved_path: str) -> None:
    """Render one compact suite line with the full path and change pointer in an expander."""
    identity = build_suite_identity(saved_path)
    if identity is None:
        return
    run_part = f"Run `{identity.run_id}`" if identity.run_id else "Run id not recorded"
    if identity.date_text:
        run_part += f" ({identity.date_text})"
    test_word = "test" if identity.test_count == 1 else "tests"
    st.caption(
        f"Current suite: **{identity.package_name}** | {run_part} | {identity.test_count} {test_word} "
        f"| Path: `{identity.short_path}`"
    )
    with st.expander("Suite details", icon=":material/info:", expanded=False):
        st.caption("Full path")
        st.code(identity.full_path, language=None)
        st.caption("Change the suite in **Saved Packages** above, or generate a new suite on **Test Generator**.")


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

        if saved_path:
            from src.ui.shared import runs_for_package

            run_count = len(runs_for_package(saved_path))
            run_word = "run" if run_count == 1 else "runs"
            st.caption(
                f"Run history: {run_count} {run_word} recorded for this suite. "
                "Open **Evidence & Reports** to review past runs."
            )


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
    from src.ui.shared import refresh_run_history_state
    from src.ui.shared import store_run_report as _shared_store

    _shared_store(
        criteria_text=st.session_state.pipeline_criteria,
        generated_code=st.session_state.pipeline_results,
        run_result=st.session_state.pipeline_run_result,
        saved_path=st.session_state.pipeline_saved_path,
    )
    refresh_run_history_state(st.session_state.pipeline_saved_path)
