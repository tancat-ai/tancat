"""Saved package loader — sidebar and main panel (AI-026)."""

from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import streamlit as st

from src.pipeline_artifact_manager import PackageManifest
from src.pytest_output_parser import RunResult
from src.storage import get_storage
from src.ui.shared import store_run_report


def _fmt_dt(dt: datetime) -> str:
    """Format a datetime as e.g. 'Aug 5, 18:13' (portable, no %-d)."""
    return f"{dt.strftime('%b')} {dt.day}, {dt.strftime('%H:%M')}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


_TEST_FUNCTION_RE = re.compile(r"^\s*(?:async\s+)?def\s+test_[A-Za-z0-9_]*\s*\(", re.MULTILINE)


def _count_package_tests(pkg: PackageManifest, package_root: Path | None) -> int:
    """Count test functions in the package (falling back to declared test files)."""
    if package_root is not None:
        declared = [Path(str(name)).name for name in pkg.generated_test_files if str(name).strip()]
        files = [package_root / name for name in declared] if declared else sorted(package_root.glob("test_*.py"))
        found = 0
        for path in files:
            try:
                found += len(_TEST_FUNCTION_RE.findall(path.read_text(encoding="utf-8")))
            except OSError:
                continue
        if found:
            return found
    if pkg.total:
        return int(pkg.total)
    return len(pkg.generated_test_files)


def _format_package_label(pkg: PackageManifest, package_root: Path | None = None) -> str:
    """Build a human-readable dropdown label from a package manifest.

    The bare package name (``test_YYYYMMDD_HHMMSS_<story-slug>``) is
    ambiguous — many packages share the same slug and differ only by
    timestamp. Surface the manifest fields users actually need to pick
    the right package: readable date, site, story snippet, run count.
    """
    # Readable date from created_at (ISO-8601), falling back to the name
    created = ""
    if pkg.created_at:
        try:
            created = _fmt_dt(datetime.fromisoformat(pkg.created_at.replace("Z", "+00:00")))
        except ValueError:
            created = ""
    if not created:
        m = re.search(r"_(\d{8})_(\d{6})", pkg.package_name)
        if m:
            try:
                created = _fmt_dt(datetime.strptime(f"{m.group(1)}_{m.group(2)}", "%Y%m%d_%H%M%S"))
            except ValueError:
                created = ""

    # Site host from starting_url
    site = ""
    if pkg.starting_url:
        try:
            netloc = urlparse(pkg.starting_url).netloc
            site = netloc.split("@")[-1]  # strip any userinfo
        except ValueError:
            site = ""

    # Story snippet
    story = (pkg.source_story or "").strip()
    if story:
        story = story[:64] + ("…" if len(story) > 64 else "")

    # Last run info (when persisted)
    last_run = ""
    if pkg.last_run_at:
        try:
            last_run = f" · last run {_fmt_dt(datetime.fromisoformat(pkg.last_run_at.replace('Z', '+00:00')))}"
        except ValueError:
            last_run = f" · last run {pkg.last_run_at}"

    header = f"{created or pkg.package_name}"
    if site:
        header += f" | {site}"
    line2 = f"   {story}" if story else ""
    tests = _count_package_tests(pkg, package_root)
    runs = pkg.run_results_count
    line3 = f"   (1 package, {_plural(tests, 'test')} · {_plural(runs, 'run')}){last_run}"
    return "\n".join(part for part in (header, line2, line3) if part)


class SavedPackagePanel:
    """Renders the 'Load Saved Package' section in the sidebar."""

    def __init__(self) -> None:
        self._generated_tests_dir = get_storage().generated_tests_dir()

    def _discover_packages(self) -> list[tuple[PackageManifest, Path]]:
        """Return every saved package as ``(manifest, package_root)``.

        Reads both layouts: ``generated_tests/<name>/`` (day one) and
        ``runs/<run-id>/package/`` (fresh runs, j-0430). Each entry keeps its
        own root so loading a run package points at the real directory even
        when two runs both call their package directory ``package``.
        """
        from src.pipeline_artifact_manager import find_existing_packages, find_existing_run_packages

        found: list[tuple[PackageManifest, Path]] = [
            (manifest, self._generated_tests_dir / manifest.package_name)
            for manifest in find_existing_packages(self._generated_tests_dir)
        ]
        found.extend(find_existing_run_packages(self._generated_tests_dir.parent))
        found.sort(key=lambda item: item[0].created_at, reverse=True)
        return found

    def render_sidebar(self) -> None:
        from src.run_result_persistence import compute_run_history, get_flaky_tests
        from src.ui.shared import runs_for_package

        st.sidebar.divider()
        packages = self._discover_packages()
        with st.sidebar.expander(
            "Saved Packages",
            expanded=bool(st.session_state.get("loaded_package_manifest")),
        ) as box:
            if not packages:
                box.info(
                    "No saved packages yet. Generate tests first to create one.",
                    icon=":material/info:",
                )
                return

            box.caption(
                "Run a saved package again, or open it to review its evidence on Run & Fix and Evidence & Reports."
            )

            # t-0510: one action runs every package in the project.
            if box.button(
                "Run All Saved Tests",
                icon=":material/play_arrow:",
                key="run_project_button",
                help="Run every saved package in this project.",
            ):
                self._handle_run_project(container=box)

            project_summary = st.session_state.get("project_run_summary")
            if project_summary:
                box.caption(
                    f"Project run: {_plural(int(project_summary['packages']), 'package')} | "
                    f"{project_summary['passed']} passed | {project_summary['failed']} failed | "
                    f"{project_summary['skipped']} skipped"
                    + (f" | {project_summary['partial_pass']} partial" if project_summary.get("partial_pass") else "")
                )

            labels = [_format_package_label(pkg, root) for pkg, root in packages]

            selected_index = box.selectbox(
                "Choose a saved package",
                options=range(len(labels)),
                format_func=lambda i: labels[i],
                key="saved_package_selector",
            )

            if box.button("Load Saved Package", icon=":material/folder_open:", key="load_package_button"):
                chosen, package_root = packages[selected_index]
                st.session_state.loaded_package_manifest = chosen.to_dict()
                st.session_state.loaded_package_root = str(package_root)
                # Persist so a fresh session auto-restores this package on Run & Fix.
                from src.settings_store import save_setting
                from src.ui.ui_sidebar import SETTING_LAST_PACKAGE

                save_setting(SETTING_LAST_PACKAGE, chosen.run_id or chosen.package_name)

                all_runs = runs_for_package(package_root)
                st.session_state.loaded_package_runs = [asdict(run_item) for run_item in all_runs]

                if all_runs:
                    history = compute_run_history(all_runs)
                    st.session_state.loaded_package_history = asdict(history)  # type: ignore[arg-type]
                    flaky = get_flaky_tests(all_runs)
                    st.session_state.loaded_package_flaky = [{"name": name, "counts": counts} for name, counts in flaky]
                else:
                    st.session_state.loaded_package_history = None
                    st.session_state.loaded_package_flaky = []

                st.rerun()

            loaded = st.session_state.get("loaded_package_manifest")
            if loaded:
                self._render_loaded_summary(container=box)

    def render_loader(self, container: Any = None, *, key_prefix: str = "run_fix_packages") -> None:
        """Render the package loader on Run & Fix (moved out of the sidebar)."""
        from src.run_result_persistence import compute_run_history, get_flaky_tests
        from src.ui.shared import runs_for_package

        box = container if container is not None else st
        packages = self._discover_packages()
        if not packages:
            box.info(
                "No saved packages yet. Generate tests first to create one.",
                icon=":material/info:",
            )
            return

        box.caption("Run a saved package again, or load it to review its evidence on Evidence & Reports.")
        if box.button(
            "Run All Saved Tests",
            icon=":material/play_arrow:",
            key=f"{key_prefix}_run_project",
            help="Run every saved package in this project.",
        ):
            self._handle_run_project(container=box)

        project_summary = st.session_state.get("project_run_summary")
        if project_summary:
            box.caption(
                f"Project run: {_plural(int(project_summary['packages']), 'package')} | "
                f"{project_summary['passed']} passed | {project_summary['failed']} failed | "
                f"{project_summary['skipped']} skipped"
                + (f" | {project_summary['partial_pass']} partial" if project_summary.get("partial_pass") else "")
            )

        labels = [_format_package_label(pkg, root) for pkg, root in packages]
        selected_index = box.selectbox(
            "Choose a saved package",
            options=range(len(labels)),
            format_func=lambda i: labels[i],
            key=f"{key_prefix}_selector",
        )
        if box.button(
            "Load Saved Package",
            icon=":material/folder_open:",
            key=f"{key_prefix}_load",
        ):
            chosen, package_root = packages[selected_index]
            st.session_state.loaded_package_manifest = chosen.to_dict()
            st.session_state.loaded_package_root = str(package_root)
            from src.settings_store import save_setting
            from src.ui.ui_sidebar import SETTING_LAST_PACKAGE

            save_setting(SETTING_LAST_PACKAGE, chosen.run_id or chosen.package_name)

            all_runs = runs_for_package(package_root)
            st.session_state.loaded_package_runs = [asdict(run_item) for run_item in all_runs]
            if all_runs:
                history = compute_run_history(all_runs)
                st.session_state.loaded_package_history = asdict(history)  # type: ignore[arg-type]
                flaky = get_flaky_tests(all_runs)
                st.session_state.loaded_package_flaky = [{"name": name, "counts": counts} for name, counts in flaky]
            else:
                st.session_state.loaded_package_history = None
                st.session_state.loaded_package_flaky = []
            st.rerun()

        if st.session_state.get("loaded_package_manifest"):
            self._render_loaded_summary(container=box)

    def _handle_run_project(self, container: Any = None) -> None:
        """Run every package in the project and show the aggregate (t-0510)."""
        from src.pipeline_run_service import discover_project_packages, run_project_packages

        box = container if container is not None else st.sidebar
        package_dirs = discover_project_packages(self._generated_tests_dir)
        if not package_dirs:
            box.warning("No packages to run in this project.")
            return
        with box.spinner(f"Running {_plural(len(package_dirs), 'package')}..."):
            outcome = run_project_packages(package_dirs)
        aggregate = outcome.run_result
        st.session_state.project_run_summary = {
            "packages": outcome.package_count,
            "total": aggregate.total,
            "passed": aggregate.passed,
            "failed": aggregate.failed,
            "skipped": aggregate.skipped,
            "errors": aggregate.errors,
            "partial_pass": aggregate.partial_pass,
            "duration": aggregate.duration,
        }
        box.success(
            f"Ran {_plural(outcome.package_count, 'package')}: {aggregate.passed} passed, {aggregate.failed} failed."
        )

    def _render_loaded_summary(self, container: Any = None) -> None:
        box = container if container is not None else st.sidebar
        loaded = st.session_state.get("loaded_package_manifest")
        if not loaded:
            return

        box.success(f"Loaded: {loaded['package_name']}")
        box.caption(f"Created: {loaded.get('created_at', 'unknown')}")

        source_story = loaded.get("source_story", "N/A")
        if source_story and source_story != "unknown":
            box.caption(f"Story: {source_story[:80]}...")

        starting_url = loaded.get("starting_url", "N/A")
        if starting_url and starting_url != "unknown":
            box.caption(f"URL: {starting_url}")

        history = st.session_state.get("loaded_package_history")
        if history:
            box.caption(
                f"Run history: {_plural(int(history.get('total_runs', 0)), 'run')} | "
                f"{history.get('total_passed', 0)} passed | {history.get('total_failed', 0)} failed. "
                "Open Evidence & Reports to review past runs."
            )

        flaky = st.session_state.get("loaded_package_flaky", [])
        if flaky:
            box.warning(
                f"{len(flaky)} flaky test(s) - their result changed between runs.",
                icon=":material/warning:",
            )

        package_root = st.session_state.get("loaded_package_root", "")
        if package_root and Path(package_root).exists():
            if box.button("Re-run Saved Package", icon=":material/play_arrow:", key="rerun_saved_package"):
                _rerun_loaded_package(Path(package_root))

    def render_main_panel(self) -> bool:
        """Render detailed package info in the main column when a package is loaded."""
        loaded = st.session_state.get("loaded_package_manifest")
        if not loaded:
            return False

        st.divider()
        st.subheader(f"Package: {loaded['package_name']}", icon=":material/inventory_2:")

        meta_col1, meta_col2 = st.columns(2)
        with meta_col1:
            st.caption(f"Created: {loaded.get('created_at', 'unknown')}")
            st.caption(f"Provider: {loaded.get('provider', 'unknown')}")
            st.caption(f"Model: {loaded.get('model', 'unknown')}")
        with meta_col2:
            st.caption(f"URL: {loaded.get('starting_url', 'unknown')}")
            test_files = loaded.get("generated_test_files", [])
            page_files = loaded.get("page_object_files", [])
            st.caption(f"Test files: {len(test_files)}")
            st.caption(f"Page objects: {len(page_files)}")

        source_story = loaded.get("source_story", "")
        if source_story and source_story != "unknown":
            with st.expander("User story", icon=":material/description:"):
                st.markdown(source_story)

        with st.expander(f"Test files ({len(test_files)})", icon=":material/code:", expanded=False):
            for tf in test_files:
                st.code(tf, language="python")

        if page_files:
            with st.expander(f"Page objects ({len(page_files)})", icon=":material/code:", expanded=False):
                for pf in page_files:
                    st.code(pf, language="python")

        additional_urls = loaded.get("additional_urls", [])
        if additional_urls:
            with st.expander("Additional URLs", icon=":material/link:"):
                for url in additional_urls:
                    st.write(f"- `{url}`")

        runs_data = st.session_state.get("loaded_package_runs", [])
        if runs_data:
            self._render_run_history(runs_data)

        flaky = st.session_state.get("loaded_package_flaky", [])
        if flaky:
            self._render_flaky_tests(flaky)

        reports = loaded.get("reports", [])
        if reports:
            with st.expander("Report paths", icon=":material/description:"):
                for report_path in reports:
                    st.write(f"- `{report_path}`")

        evidence_paths = loaded.get("evidence_paths", [])
        if evidence_paths:
            with st.expander("Evidence paths", icon=":material/photo_library:"):
                for ev_path in evidence_paths:
                    st.write(f"- `{ev_path}`")

        st.divider()
        package_root = st.session_state.get("loaded_package_root", "")
        if package_root and Path(package_root).exists():
            run_col, rerun_col = st.columns(2)
            with run_col:
                if st.button(
                    "Run Saved Suite",
                    key="main_rerun_saved",
                    type="primary",
                    icon=":material/play_arrow:",
                ):
                    self._handle_rerun_saved_suite(package_root)
            with rerun_col:
                previous_run = self._load_previous_run(package_root)
                if st.button(
                    "Re-run Failed Only",
                    key="main_rerun_failed_only",
                    icon=":material/refresh:",
                    disabled=previous_run is None,
                ):
                    self._handle_rerun_failed_only(package_root, previous_run)

        return True

    # -- private helpers --

    def _render_run_history(self, runs_data: list[dict]) -> None:
        with st.expander(f"Run history ({len(runs_data)})", icon=":material/history:", expanded=len(runs_data) <= 5):
            rows = []
            for run in runs_data:
                rows.append(
                    {
                        "Run": run.get("run_id", "N/A"),
                        "Total": run.get("total", 0),
                        "Passed": run.get("passed", 0),
                        "Failed": run.get("failed", 0),
                        "Skipped": run.get("skipped", 0),
                        "Duration": f"{run.get('duration', 0):.1f}s",
                    }
                )
            st.dataframe(rows, width="stretch")

    def _render_flaky_tests(self, flaky: list[dict]) -> None:
        with st.expander(f"Flaky tests ({len(flaky)})", icon=":material/warning:", expanded=True):
            st.warning("These tests changed result between runs:", icon=":material/warning:")
            for item in flaky:
                name = item.get("name", "unknown")
                counts = item.get("counts", {})
                bar = (
                    f"{counts.get('passed', 0)} passed, "
                    f"{counts.get('failed', 0)} failed, "
                    f"{counts.get('skipped', 0)} skipped"
                )
                st.write(f"- **{name}** - {bar}")

    def _handle_rerun_saved_suite(self, package_root: str) -> None:
        from src.pipeline_run_service import PipelineRunService

        st.session_state.pipeline_saved_path = package_root
        try:
            with st.spinner("Running saved test suite..."):
                execution_result = PipelineRunService().run_saved_test(package_root)
                st.session_state.pipeline_run_result = execution_result.run_result
                st.session_state.pipeline_run_output = execution_result.display_output
                st.session_state.pipeline_run_command = " ".join(execution_result.command)
                st.session_state.pipeline_run_return_code = execution_result.return_code
                self._store_run_report()
        except Exception as exc:
            st.session_state.pipeline_error = f"Failed to run saved suite: {exc}"
            st.rerun()

    def _handle_rerun_failed_only(self, package_root: str, previous_run: Any | None) -> None:
        from src.pipeline_run_service import PipelineRunService, merge_rerun_results

        st.session_state.pipeline_saved_path = package_root
        previous = None
        if previous_run and hasattr(previous_run, "to_run_result"):
            previous = previous_run.to_run_result()

        try:
            with st.spinner("Re-running failed tests..."):
                execution_result = PipelineRunService().run_saved_test(
                    package_root,
                    rerun_failed_only=True,
                    previous_run=previous,
                )
                # Merge so the table keeps passing tests (a failed-only run
                # alone would drop them from the view).
                if previous is not None and execution_result.run_result.results:
                    st.session_state.pipeline_run_result = merge_rerun_results(previous, execution_result.run_result)
                else:
                    st.session_state.pipeline_run_result = execution_result.run_result
                st.session_state.pipeline_run_output = execution_result.display_output
                st.session_state.pipeline_run_command = " ".join(execution_result.command)
                st.session_state.pipeline_run_return_code = execution_result.return_code
                self._store_run_report()
        except Exception as exc:
            st.session_state.pipeline_error = f"Failed to rerun failed tests: {exc}"
            st.rerun()

    def _load_previous_run(self, package_root: str) -> Any | None:
        from src.ui.shared import runs_for_package

        runs = runs_for_package(Path(package_root))
        return runs[-1] if runs else None

    def _store_run_report(self) -> None:
        from src.ui.shared import refresh_run_history_state

        store_run_report(
            criteria_text=st.session_state.get("pipeline_criteria", ""),
            generated_code=st.session_state.get("pipeline_results", ""),
            run_result=st.session_state.get("pipeline_run_result") or RunResult(),
            saved_path=st.session_state.get("pipeline_saved_path", ""),
        )
        refresh_run_history_state(st.session_state.get("pipeline_saved_path", ""))


def _rerun_loaded_package(package_root: Path) -> None:
    """Actually re-run the loaded saved package (B-041).

    The old sidebar handler only set ``pipeline_saved_path`` and reran the app —
    nothing consumed it, so clicking the button appeared to do nothing. Resolve
    the package's test file, surface its code (the results section is gated on
    ``pipeline_results``), then delegate to the proven ``_handle_run_tests``
    flow so the run table + evidence render.
    """
    from src.ui.ui_results import _handle_run_tests

    manifest = st.session_state.get("loaded_package_manifest") or {}
    test_files = list(manifest.get("generated_test_files") or [])
    if not test_files and package_root.exists():
        test_files = [p.name for p in package_root.glob("test_*.py")]
    if not test_files:
        st.session_state.run_tests_error = f"No test files found in package: {package_root}"
        return

    test_file = package_root / test_files[0]
    st.session_state.pipeline_saved_path = str(test_file)
    st.session_state.pipeline_manifest_path = str(package_root / "package_manifest.json")
    try:
        st.session_state.pipeline_results = test_file.read_text(encoding="utf-8")
    except OSError:
        pass
    st.session_state.pipeline_criteria = str(st.session_state.get("pipeline_criteria") or "")
    st.session_state.run_tests_error = ""
    _handle_run_tests()
