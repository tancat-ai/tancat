"""``tancat run-tests`` - execute a generated package, headlessly, and count the run.

Why this exists (t-1783, pre-v1 rows A7/A21): ``UsageMeter().assert_run_allowed()`` had one
call site, and the CLI had no way to execute a saved package at all, so a free install driven
from the command line never touched the run limit and the paid tier's differentiator -
unlimited runs - was bypassed by using the command line. Two must-pass rows could not be run.

This module adds no decision of its own. It resolves a package, calls
:class:`src.pipeline_run_service.PipelineRunService` - the one place a run is allowed, executed
and recorded - and turns the outcome into an exit code:

* ``0`` - pytest passed;
* pytest's own non-zero code - the tests failed (the count still happened: the run executed);
* ``3`` - the free-tier limit refused it, before anything ran, with the meter's own sentence;
* ``2`` - the path given is not a package (nothing was run, nothing was counted).

``--test NAME`` narrows to one test the way ``pytest -k`` does, so a row can run a single case.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

#: The exit code for "the free-tier limit refused this run". Distinct from 1 so a script can
#: tell a red test from a refused run, and from 2 (a configuration error).
EXIT_REFUSED = 3
EXIT_CONFIG_ERROR = 2


def build_parser() -> argparse.ArgumentParser:
    """The ``tancat run-tests`` options, declared once.

    Built with ``add_help=False`` so ``main.py`` can attach it as a subparser's ``parents``:
    that is what keeps the options in one place while ``tancat --help`` still prints the
    command's description and exit codes.
    """
    parser = argparse.ArgumentParser(prog="tancat run-tests", add_help=False)
    parser.add_argument(
        "package",
        help="the package directory the pipeline wrote (e.g. Documents\\TanCat\\runs\\<run-id>\\package)",
    )
    parser.add_argument(
        "--test", default="", metavar="NAME", help="run only tests whose name contains NAME (pytest -k)"
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object instead of the test output")
    return parser


def run(args: argparse.Namespace) -> int:
    """Execute a parsed ``tancat run-tests`` invocation. Returns the exit code."""
    from src.pipeline_run_service import PipelineRunService
    from src.usage_meter import FreeTierLimitError

    package = Path(args.package).expanduser()
    if not package.is_dir():
        print(f"ERROR: not a package directory: {package}", file=sys.stderr)
        print(
            "Pass the package folder the pipeline wrote, for example Documents\\TanCat\\runs\\<run-id>\\package.",
            file=sys.stderr,
        )
        return EXIT_CONFIG_ERROR
    if not any(package.glob("test_*.py")):
        print(f"ERROR: no test_*.py files in {package} - nothing to run", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    service = PipelineRunService()
    try:
        result = service.run_saved_test(str(package), match=args.test)
    except FreeTierLimitError as exc:
        # The meter's sentence, unchanged. The UI shows the same words: one refusal, one wording.
        print(str(exc))
        return EXIT_REFUSED

    from src.paths import run_id_for_package
    from src.sqlite_persistence import default_db_file

    run_id = run_id_for_package(package) or ""
    # t-2165: resolve the configured path without opening/creating the state
    # DB, so a no-match run (nothing persisted) leaves a fresh storage root
    # with no run_results.sqlite at all.
    db_file = default_db_file()
    db_path = str(db_file)
    no_results = not result.run_result.results and result.run_result.total == 0
    if no_results:
        where = "No tests ran; package result unchanged (no results written)."
    elif db_file.exists():
        where = f"Run {run_id} results written to {db_path}" if run_id else f"Results written to {db_path}"
    else:
        where = f"Results written to {db_path}"
    if args.json:
        print(
            json.dumps(
                {
                    "package": str(package),
                    "run_id": run_id,
                    "results_db": db_path,
                    "test": args.test,
                    "return_code": result.return_code,
                    "total": result.run_result.total,
                    "passed": result.run_result.passed,
                    "failed": result.run_result.failed,
                    "skipped": result.run_result.skipped,
                    "errors": result.run_result.errors,
                    "command": " ".join(result.command),
                },
                indent=2,
            )
        )
    else:
        print(result.display_output)
        print(where)
    return result.return_code
