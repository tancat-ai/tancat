"""Run generated pipeline test packages and parse their pytest results."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from src.pytest_output_parser import (
    RunResult,
    TestResult,
    format_pytest_output_for_display,
    parse_pytest_junit_xml,
    parse_pytest_output,
)
from src.run_result_persistence import persist_run_result, record_execution
from src.run_utils import build_pytest_run_command, get_failed_nodeids

#: Hard-ceiling floor for a generated suite, in seconds.
_TEST_TIMEOUT_FLOOR = 600

#: Seconds allowed per generated test on top of the floor. A generated test
#: re-navigates and records evidence per step, and each evidence step captures a
#: full-page screenshot plus a lossless WebP re-encode — ~5s per step, ~2.5 steps
#: per test, so ~17s per test measured on a long local page. A flat 600s ceiling
#: killed a healthy 48-test suite; scaling keeps big stories runnable while still
#: bounding a genuinely stuck run.
_TEST_TIMEOUT_PER_TEST = 25


def count_generated_tests(test_path: str | Path) -> int:
    """Count ``def test_...`` functions in a generated test file or package dir."""
    path = Path(test_path)
    files = sorted(path.glob("test_*.py")) if path.is_dir() else [path]
    total = 0
    for file in files:
        try:
            total += len(re.findall(r"^\s*def test_\w+", file.read_text(encoding="utf-8"), re.M))
        except OSError:
            continue
    return total


def resolve_test_timeout(test_path: str | Path) -> int:
    """Hard pytest timeout for a generated suite, in seconds.

    ``PIPELINE_TEST_TIMEOUT`` wins when set (unchanged back-compat). Otherwise
    the ceiling scales with the number of tests: a flat 600s was fine for the 9
    tests it was chosen for, but a 48-test story needs ~15 minutes of evidence
    capture alone and was being killed mid-run.
    """
    override = os.environ.get("PIPELINE_TEST_TIMEOUT", "").strip()
    if override:
        return int(override)
    return max(_TEST_TIMEOUT_FLOOR, _TEST_TIMEOUT_PER_TEST * count_generated_tests(test_path))


def merge_rerun_results(previous: RunResult, rerun: RunResult) -> RunResult:
    """Merge a failed-only rerun into the previous full run result.

    A "Re-run Failed Only" run only exercises the previously-failed tests, so
    its result alone would drop the passing tests from the table. Merge it
    back into the previous run: non-re-run tests keep their prior result and
    re-run tests take the new outcome, preserving order.
    """
    rerun_map = {r.name: r for r in rerun.results}
    merged_results: list[TestResult] = []
    seen: set[str] = set()
    for r in previous.results:
        merged_results.append(rerun_map.get(r.name, r))
        seen.add(r.name)
    for r in rerun.results:
        if r.name not in seen:
            merged_results.append(r)
    return RunResult(
        results=merged_results,
        total=len(merged_results),
        passed=sum(1 for r in merged_results if r.status == "passed"),
        failed=sum(1 for r in merged_results if r.status == "failed"),
        skipped=sum(1 for r in merged_results if r.status == "skipped"),
        errors=sum(1 for r in merged_results if r.status == "error"),
        partial_pass=sum(1 for r in merged_results if r.status == "partial_pass"),
        duration=rerun.duration,
        raw_output=rerun.raw_output,
    )


@dataclass(frozen=True)
class PipelineExecutionResult:
    """Structured result for one generated-package pytest execution."""

    command: list[str]
    run_result: RunResult
    display_output: str
    return_code: int


#: Generated conftest checks this and skips its package refresh while a partial
#: run is exploring a subset (t-2158). Older conftests ignore it, so the service
#: also snapshots/restores the package files around the subprocess.
_PARTIAL_REFRESH_ENV = "AITEST_SKIP_PACKAGE_REFRESH"

_PACKAGE_SNAPSHOT_FILES = (
    "package_manifest.json",
    "report.html",
    "report_local.md",
    "report_local.json",
    "verification_strength.json",
    "coverage_summary.json",
)


@dataclass
class _PackageSnapshot:
    """Files that a conftest refresh or test run can rewrite, saved before a partial run."""

    files: dict[Path, bytes | None]
    evidence_dir: Path | None
    evidence_bytes: dict[Path, bytes | None]
    evidence_dirs: set[Path]
    evidence_existed: bool = False


def _read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _write_optional(path: Path, data: bytes | None) -> None:
    try:
        if data is None:
            if path.exists():
                path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    except OSError:
        pass


def _capture_package_snapshot(package_path: Path, *, include_evidence: bool = False) -> _PackageSnapshot:
    """Remember the package's latest snapshot files before a pytest subprocess."""
    from src.paths import evidence_dir_for_package, run_paths_for_package

    package = Path(package_path).resolve()
    paths = [package / name for name in _PACKAGE_SNAPSHOT_FILES]
    run_paths = run_paths_for_package(package)
    if run_paths is not None:
        paths.extend([run_paths.run_json, run_paths.junit_path, run_paths.log_file])
    files = {path.resolve(): _read_optional(path) for path in paths}
    evidence_bytes: dict[Path, bytes | None] = {}
    evidence_dirs: set[Path] = set()
    evidence_dir: Path | None = None
    evidence_existed = False
    if include_evidence:
        evidence_dir = evidence_dir_for_package(package)
        if evidence_dir.is_dir():
            evidence_existed = True
            evidence_dirs.add(evidence_dir.resolve())
            for path in sorted(evidence_dir.rglob("*")):
                resolved = path.resolve()
                if path.is_dir():
                    evidence_dirs.add(resolved)
                elif path.is_file():
                    # t-2165: every evidence file's exact bytes, not just sidecars;
                    # a subset run can overwrite a deterministic screenshot name.
                    evidence_bytes[resolved] = _read_optional(path)
    return _PackageSnapshot(files, evidence_dir, evidence_bytes, evidence_dirs, evidence_existed)


def _restore_package_snapshot(snapshot: _PackageSnapshot, *, restore_evidence: bool = False) -> None:
    """Restore the latest snapshot files; optionally restore the evidence dir too."""
    for path, data in snapshot.files.items():
        _write_optional(path, data)
    if not restore_evidence or snapshot.evidence_dir is None:
        return
    evidence_dir = snapshot.evidence_dir
    if not evidence_dir.is_dir():
        return
    # Remove files created by the partial run, then restore every original file
    # byte-for-byte (screenshots included) so the directory is identical again.
    for path in list(evidence_dir.rglob("*")):
        if path.is_file() and path.resolve() not in snapshot.evidence_bytes:
            try:
                path.unlink()
            except OSError:
                pass
    for path in sorted((p for p in evidence_dir.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        if path.resolve() not in snapshot.evidence_dirs:
            try:
                path.rmdir()
            except OSError:
                pass
    if not snapshot.evidence_existed:
        try:
            evidence_dir.rmdir()
        except OSError:
            pass
        return
    for path, data in snapshot.evidence_bytes.items():
        _write_optional(path, data)


def _records_for_run_result(run_result: RunResult) -> list[dict[str, object]]:
    """The record shape ``refresh_package_after_run`` takes."""
    return [
        {
            "name": item.name,
            "status": item.status,
            "duration": item.duration,
            "error_message": "" if item.status == "skipped" else item.error_message,
            "file_path": item.file_path,
            "skip_reason": item.error_message if item.status == "skipped" else "",
        }
        for item in run_result.results
    ]


def _sync_manifest_run_count(package_path: Path) -> None:
    """Keep package_manifest.json aligned with the SQLite execution ledger."""
    try:
        from src.pipeline_artifact_manager import sync_manifest_run_stats

        sync_manifest_run_stats(package_path)
    except Exception:
        pass


def _learn_suite_flows(package_dir: str) -> None:
    """Best-effort suite-level flow learning after a recorded run (AI-042-F3)."""
    try:
        from src.flow_memory import FlowMemoryStore
        from src.paths import evidence_dir_for_package

        # t-1965: runs/<id>/evidence for a run package, <package>/evidence otherwise.
        FlowMemoryStore().learn_suite_flows(evidence_dir_for_package(package_dir))
    except Exception:
        pass


def _enrich_errors_from_evidence(run_result: RunResult, package_path: Path) -> None:
    """Fill missing error_message from sidecars, and make a failed step beat a skip (d-0304)."""
    import json

    from src.evidence_loader import effective_test_status, is_failed_step
    from src.paths import evidence_dir_for_package

    evidence_dir = evidence_dir_for_package(package_path)
    if not evidence_dir.is_dir():
        return
    by_base: dict[str, dict] = {}
    for sidecar_path in evidence_dir.glob("*.evidence.json"):
        try:
            by_base[sidecar_path.name.replace(".evidence.json", "").split("[", 1)[0]] = json.loads(
                sidecar_path.read_text(encoding="utf-8")
            )
        except OSError, ValueError:
            continue
    changed = False
    for result in run_result.results:
        sidecar = by_base.get(result.name.split("[", 1)[0])
        test = (sidecar.get("test", {}) if sidecar else None) or {}
        steps = (sidecar.get("steps", []) if sidecar else None) or []
        promoted = False
        if sidecar and effective_test_status(test, steps) == "failed" and result.status not in ("failed", "error"):
            # d-0304: a skipped/passed pytest outcome cannot hide a failed step.
            result.status = "failed"
            result.error_message = ""
            promoted = True
            changed = True
        if result.error_message:
            continue
        if not sidecar:
            continue
        if result.status == "skipped":
            verdict = test.get("verdict") or {}
            reason = (
                test.get("skip_reason")
                or (verdict.get("reason") if isinstance(verdict, dict) else "")
                or (test.get("verification") or {}).get("reason", "")
            )
            if reason:
                result.error_message = str(reason)
        elif result.status in ("failed", "error"):
            reason = ""
            if promoted:
                for step in steps:
                    if isinstance(step, dict) and is_failed_step(step):
                        step_result = step.get("result") or {}
                        reason = step_result.get("error") or step_result.get("failure_note") or ""
                        if reason:
                            break
            verdict = test.get("verdict") or {}
            if not reason:
                reason = verdict.get("reason") if isinstance(verdict, dict) else ""
            if not reason:
                for step in steps:
                    if isinstance(step, dict) and is_failed_step(step):
                        step_result = step.get("result") or {}
                        reason = step_result.get("error") or step_result.get("failure_note") or ""
                        if reason:
                            break
            if reason:
                result.error_message = str(reason)[:2000]
    if changed:
        run_result.passed = sum(1 for r in run_result.results if r.status == "passed")
        run_result.failed = sum(1 for r in run_result.results if r.status == "failed")
        run_result.skipped = sum(1 for r in run_result.results if r.status == "skipped")
        run_result.errors = sum(1 for r in run_result.results if r.status == "error")


class PipelineRunService:
    """Execute saved generated tests via pytest and parse the output."""

    def run_saved_test(
        self,
        saved_path: str,
        *,
        rerun_failed_only: bool = False,
        previous_run: RunResult | None = None,
        cwd: str | None = None,
        persist: bool = True,
        match: str = "",
        junit_path: str | Path | None = None,
        extra_args: Sequence[str] | None = None,
        pythonpath: str | Path | None = None,
    ) -> PipelineExecutionResult:
        """Run a saved generated test file and return parsed results.

        **This is the one place a run is decided and counted** (t-1783). Every surface
        goes through it - the UI's Run button, the saved-package page, the interactive
        menu, the eval harness's package runs and the headless ``tancat run-tests`` - so
        the free-tier acceptance rule and the counter cannot drift apart, and a run is
        recorded exactly once however it was started.

        The gate speaks for itself: ``assert_run_allowed`` raises the meter's own
        sentence, and it is re-raised unchanged so both surfaces show the buyer the same
        words (a wrapper here would have made the CLI's refusal a different message from
        the UI's).
        """
        # Phase 6e - free-tier run gate: a free deployment is capped at
        # AITEST_FREE_TIER_RUNS runs per 30 days; paid tiers are unlimited.
        from src.usage_meter import UsageMeter

        UsageMeter().assert_run_allowed()
        failed_nodeids = get_failed_nodeids(previous_run.results) if rerun_failed_only and previous_run else []
        match_filter = match.strip()
        subset_only = bool(match_filter)
        failed_only = bool(rerun_failed_only and previous_run is not None and failed_nodeids) and not subset_only
        partial = subset_only or failed_only
        pytest_command = build_pytest_run_command(
            saved_path,
            failed_nodeids=failed_nodeids or None,
            match=match,
            junit_path=junit_path,
            extra_args=extra_args,
            pythonpath=pythonpath,
        )
        command = [sys.executable, "-m", *pytest_command]

        project_root = str(Path(__file__).resolve().parent.parent)
        # saved_path may be a test FILE (UI/CLI always pass files) or a package
        # DIRECTORY (e.g. the learning-loop E2E). A directory's own .parent is
        # the wrong evidence scope — it would land in generated_tests/evidence/
        # and chain stale sidecars into flow memory. Resolve the package dir
        # explicitly so both target shapes point at the package's own evidence/.
        saved = Path(saved_path)
        package_path = saved if saved.is_dir() else saved.parent
        package_dir = str(package_path.absolute())

        env = os.environ.copy()
        # Add both project root and package directory to PYTHONPATH
        env["PYTHONPATH"] = os.pathsep.join([project_root, package_dir, env.get("PYTHONPATH", "")])
        # t-2158: a partial run must not let the conftest rewrite the package's
        # full snapshot/report/manifest/run.json. Full runs (and persisted full
        # outcomes) refresh normally.
        if partial:
            env[_PARTIAL_REFRESH_ENV] = "1"
        else:
            env.pop(_PARTIAL_REFRESH_ENV, None)
        snapshot = _capture_package_snapshot(package_path, include_evidence=subset_only)

        # Enforce a hard timeout so the CLI never hangs forever on stuck tests.
        # Scales with the suite (see ``resolve_test_timeout``); configurable via
        # PIPELINE_TEST_TIMEOUT, which overrides the scaling.
        timeout_secs = resolve_test_timeout(saved_path)

        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            # pytest output is UTF-8. On Windows the default ``text=True`` codec
            # is the locale (cp1252), and a byte outside it (0x81 in a failure
            # traceback) raised UnicodeDecodeError in the reader thread, so
            # Run & Fix returned a run result of 0 tests. Decode explicitly and
            # replace un-decodable bytes instead of crashing a live run.
            encoding="utf-8",
            errors="replace",
            cwd=cwd or project_root,
            env=env,
            check=False,
            timeout=timeout_secs,
        )

        raw_output = "\n".join(part for part in [completed.stdout, completed.stderr] if part).strip()
        output_result = parse_pytest_output(raw_output)

        # One guide for every run artefact: the run's logs/ folder gets the pytest output.
        from src.paths import run_paths_for_package

        run_paths = run_paths_for_package(package_path)
        junit_source: Path | None = None
        if junit_path is not None:
            junit_source = Path(junit_path)
        elif run_paths is not None:
            junit_source = run_paths.junit_path
        run_result = output_result
        if junit_source is not None and junit_source.is_file():
            junit_result = parse_pytest_junit_xml(junit_source)
            # Quiet pytest args (-q, the CI action default) suppress the verbose
            # per-test lines the console parser needs. Pytest's own JUnit XML is
            # structured and independent of verbosity, so prefer it whenever the
            # console result is missing or incomplete.
            if (
                junit_result is not None
                and junit_result.results
                and (not output_result.results or len(output_result.results) < len(junit_result.results))
            ):
                junit_result.raw_output = raw_output
                run_result = junit_result
        if run_paths is not None:
            try:
                run_paths.logs_dir.mkdir(parents=True, exist_ok=True)
                run_paths.log_file.write_text(raw_output, encoding="utf-8")
            except OSError:
                pass
            # docs/parity.md promises a run-layout package keeps pytest's own
            # JUnit at <run>/report/junit.xml. An explicit --junitxml target
            # (the CI action's $RESULT_DIR/junit.xml) moves pytest's output, so
            # copy it into the run folder as well: both promised files exist.
            if junit_path is not None:
                try:
                    source = Path(junit_path)
                    target = run_paths.junit_path
                    if source.is_file() and source.resolve() != target.resolve():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(source.read_bytes())
                except OSError:
                    pass

        # Pytest's own parse can miss the failure text, and a skip has no
        # error_message; fill them from the run's evidence sidecars so the
        # history DB answers "why did it fail/skip".
        _enrich_errors_from_evidence(run_result, package_path)

        # A run that collected/executed nothing (pytest code 5 / no tests) is
        # refused as a package snapshot change: restore whatever files pytest or
        # an old conftest touched and record nothing (t-2158).
        if not run_result.results and run_result.total == 0:
            _restore_package_snapshot(snapshot, restore_evidence=False)
            return PipelineExecutionResult(
                command=command,
                run_result=run_result,
                display_output=format_pytest_output_for_display(raw_output),
                return_code=completed.returncode,
            )

        if failed_only:
            # R3: merge the rerun subset into the previous full result, then
            # persist/report the complete suite, not the subset. Restore only
            # the package snapshot files (evidence sidecars from the rerun tests
            # stay; other tests keep their earlier sidecars).
            _restore_package_snapshot(snapshot, restore_evidence=False)
            merged = merge_rerun_results(previous_run, run_result)  # type: ignore[arg-type]
            try:
                from src.package_report import refresh_package_after_run

                refresh_package_after_run(
                    package_path,
                    _records_for_run_result(merged),
                    wall_duration_s=merged.duration,
                    count_run=True,
                )
            except Exception:
                pass
            if persist:
                persist_run_result(merged, test_package=package_dir)
                _sync_manifest_run_count(package_path)
                _learn_suite_flows(package_dir)
            try:
                from src.package_report import write_package_junit

                write_package_junit(package_path, merged, extra_path=junit_path)
            except Exception:
                pass
            return PipelineExecutionResult(
                command=command,
                run_result=merged,
                display_output=format_pytest_output_for_display(raw_output),
                return_code=completed.returncode,
            )

        if subset_only:
            # R2/R4: a filtered run belongs to the execution ledger only; the
            # package's full snapshot, report, manifest, run.json and evidence
            # are restored exactly (t-2158).
            _restore_package_snapshot(snapshot, restore_evidence=True)
            if persist:
                record_execution(run_result, test_package=package_dir)
                _sync_manifest_run_count(package_path)
            return PipelineExecutionResult(
                command=command,
                run_result=run_result,
                display_output=format_pytest_output_for_display(raw_output),
                return_code=completed.returncode,
            )

        # Full run: the parent knows pytest's summary duration; use that one
        # convention in the report, manifest and sidecars too (the conftest
        # refresh runs first).
        if run_paths is not None and (package_path / "package_manifest.json").is_file():
            try:
                from src.package_report import refresh_package_after_run

                refresh_package_after_run(
                    package_path,
                    _records_for_run_result(run_result),
                    wall_duration_s=run_result.duration,
                    count_run=False,
                )
            except Exception:
                pass

        # Persist run result to disk: this updates the package's latest snapshot and
        # appends the execution ledger row (t-2150). The usage meter counts executions
        # (``count_runs_this_month``), which is why recording happens here and nowhere
        # else (t-1783).
        if persist:
            persist_run_result(run_result, test_package=package_dir)
            _sync_manifest_run_count(package_path)
            _learn_suite_flows(package_dir)
        try:
            from src.package_report import write_package_junit

            write_package_junit(package_path, run_result, extra_path=junit_path)
        except Exception:
            pass

        return PipelineExecutionResult(
            command=command,
            run_result=run_result,
            display_output=format_pytest_output_for_display(raw_output),
            return_code=completed.returncode,
        )

    @staticmethod
    def _package_path(saved_path: str | Path) -> Path:
        saved = Path(saved_path)
        return (saved if saved.is_dir() else saved.parent).resolve()

    def record_package_execution(self, saved_path: str | Path, run_result: RunResult) -> None:
        """Append one execution without replacing the package's latest snapshot."""
        package_path = self._package_path(saved_path)
        record_execution(run_result, test_package=str(package_path))
        _sync_manifest_run_count(package_path)

    def save_package_result(
        self,
        saved_path: str | Path,
        run_result: RunResult,
        *,
        count_manifest_run: bool = True,
    ) -> None:
        """Refresh the package report/manifest and persist one merged run result.

        The one service entry point for a caller that already has a complete
        result (self-heal's merged final suite, t-2158).
        """
        package_path = self._package_path(saved_path)
        if (package_path / "package_manifest.json").is_file():
            try:
                from src.package_report import refresh_package_after_run

                refresh_package_after_run(
                    package_path,
                    _records_for_run_result(run_result),
                    wall_duration_s=run_result.duration,
                    count_run=count_manifest_run,
                )
            except Exception:
                pass
        persist_run_result(run_result, test_package=str(package_path))
        _sync_manifest_run_count(package_path)
        try:
            from src.package_report import write_package_junit

            write_package_junit(package_path, run_result)
        except Exception:
            pass
        _learn_suite_flows(str(package_path))


@dataclass(frozen=True)
class ProjectRunResult:
    """Aggregate result of running every package in one project."""

    package_dirs: list[str]
    run_result: RunResult
    return_code: int

    @property
    def package_count(self) -> int:
        return len(self.package_dirs)


def discover_project_packages(base_dir: str | Path) -> list[Path]:
    """Return every saved package directory under *base_dir* (newest first).

    Reuses the package discovery the sidebar already uses, so a project is
    exactly the set of packages in its workspace.
    """
    from src.pipeline_artifact_manager import find_existing_packages

    base = Path(base_dir)
    return [base / manifest.package_name for manifest in find_existing_packages(base)]


def run_project_packages(
    package_dirs: Sequence[str | Path],
    *,
    run_service: PipelineRunService | None = None,
) -> ProjectRunResult:
    """Run every package in the project, aggregating the results.

    Each package runs through the same :meth:`PipelineRunService.run_saved_test`
    as a single-package "Run Tests", so the project run history stays
    per-package and nothing new is learned.
    """
    service = run_service or PipelineRunService()
    dirs = [str(Path(d)) for d in package_dirs]
    results: list[TestResult] = []
    raw_parts: list[str] = []
    return_code = 0
    duration = 0.0
    for package_dir in dirs:
        execution = service.run_saved_test(package_dir, persist=True)
        results.extend(execution.run_result.results)
        raw_parts.append(execution.display_output)
        duration += execution.run_result.duration
        return_code = max(return_code, execution.return_code)

    aggregate = RunResult(
        results=results,
        total=len(results),
        passed=sum(1 for r in results if r.status == "passed"),
        failed=sum(1 for r in results if r.status == "failed"),
        skipped=sum(1 for r in results if r.status == "skipped"),
        errors=sum(1 for r in results if r.status == "error"),
        partial_pass=sum(1 for r in results if r.status == "partial_pass"),
        duration=duration,
        raw_output="\n".join(raw_parts),
    )
    return ProjectRunResult(package_dirs=dirs, run_result=aggregate, return_code=return_code)
