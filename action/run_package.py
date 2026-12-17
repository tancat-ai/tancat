#!/usr/bin/env python3
"""Run a generated test package through the product's PipelineRunService for CI.

The CI action used to call raw ``python -m pytest``: no run row in the
workspace ``run_results.sqlite``, no free-tier gate, a different pytest command
than the UI/menu/headless surfaces. This thin entry point is the action's run
seam - it calls :class:`src.pipeline_run_service.PipelineRunService` (the one
place a run is allowed, executed and recorded) with the CI result directory's
JUnit path and the caller's pytest arguments, and prints pytest's raw output for
the entrypoint log.

Exit code is pytest's (0 pass, non-zero fail); 3 when the free-tier gate refuses
and 2 for a configuration/run error - the same contract as ``tancat run-tests``.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_package",
        description="Run a generated package through the product PipelineRunService (CI action).",
    )
    parser.add_argument("--tests", required=True, help="Package directory or test file(s)")
    parser.add_argument("--result-dir", required=True, help="CI results directory (junit.xml/pytest.out)")
    parser.add_argument("--workspace-root", required=True, help="Storage root (GITHUB_WORKSPACE)")
    parser.add_argument("--workspace", default="ai-test-workspace", help="Workspace name")
    parser.add_argument("--junit", default="", help="JUnit output path (default: <result-dir>/junit.xml)")
    parser.add_argument("--match", default="", help="Narrow the run with pytest -k (slash-command referee)")
    parser.add_argument("--pytest-args", default="", help="Extra whitespace-separated pytest args")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from src.pipeline_run_service import PipelineRunService
    from src.storage import init_storage
    from src.usage_meter import FreeTierLimitError

    workspace_root = Path(args.workspace_root).resolve()
    result_dir = Path(args.result_dir).resolve()
    result_dir.mkdir(parents=True, exist_ok=True)
    tests_path = Path(args.tests)
    if not tests_path.is_absolute():
        tests_path = (workspace_root / tests_path).resolve()
    else:
        tests_path = tests_path.resolve()
    junit_path = Path(args.junit).resolve() if args.junit else (result_dir / "junit.xml")
    extra_args = shlex.split(args.pytest_args or "")

    try:
        init_storage(root=workspace_root, workspace=args.workspace)
        execution = PipelineRunService().run_saved_test(
            str(tests_path),
            match=args.match,
            junit_path=junit_path,
            extra_args=extra_args,
            pythonpath=workspace_root,
            cwd=str(workspace_root),
        )
    except FreeTierLimitError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except Exception as exc:
        print(f"ERROR: run failed: {exc}", file=sys.stderr)
        return 2

    output = execution.run_result.raw_output or execution.display_output
    if output:
        print(output)
    return execution.return_code


if __name__ == "__main__":
    raise SystemExit(main())
