#!/usr/bin/env python
"""eval_harness.py — CLI entry point for the Automated Evaluation Harness.

Four evaluation modes, four purposes:

    static     CI gate — validates captured code against golden keys.
               Deterministic. No LLM, no browser. Use for pre-commit.
    resolver   Resolution-only — tests resolver accuracy against golden keys
               using pre-scraped page data. Supports RAG on/off comparison.
    full       Full validation — captured code validation + pytest execution
               against live sites (requires running servers).
    e2e        Buyer product-path evaluation — ui_pipeline -> package ->
               PipelineRunService -> pytest, with a running local model.
               Manual/pre-release only; never CI.

Also: --regenerate runs the full pipeline from scratch (LLM → scrape → resolve).
Nondeterministic due to LLM variability. Use for E2E pipeline regressions.

Subcommands:
    run         Execute evaluation (mode: static, resolver, full, e2e)
    baseline    Save current results as the reference baseline
    compare     Compare current results against the baseline
    e2e-compare Compare two e2e repeat-groups (baseline vs candidate)
    rebuild     Rebuild eval_runs rows from a run's kept evidence
    report      Rollup over eval_runs + eval_criteria for one story
    runs        List every leg in the store, with the settings it ran at
    diff-runs   Compare two legs; exits 6 when they are not the same dataset
    dataset     Validate golden key files

Usage:
    # CI gate — what pre-commit runs
    python scripts/eval/eval_harness.py run --mode static

    # Resolver benchmark — compare RAG on/off
    python scripts/eval/eval_harness.py run --mode resolver
    RAG_ENABLED=1 python scripts/eval/eval_harness.py run --mode resolver

    # Full E2E
    python scripts/eval/eval_harness.py run --mode full

    # Pipeline regeneration (nondeterministic)
    python scripts/eval/eval_harness.py run --regenerate
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# Resolve project root (scripts/eval is one level deep)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# B-095: run against THIS checkout's `src/`, not an editable install of another
# checkout (e.g. a worktree must not silently measure main's code). sys.path[0]
# is scripts/eval when run as a script, so `import src` would otherwise resolve
# through the site-packages editable install. `eval_runner`/`eval_metrics` are
# script-local and are not shadowed by anything at the project root.
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

_DATASET_DIR = _PROJECT_ROOT / "scripts" / "eval" / "dataset"
_CAPTURES_DIR = _PROJECT_ROOT / "scripts" / "eval" / "captures"
_TEST_OUTPUT_DIR = _PROJECT_ROOT / "generated_tests"
_BASELINE_PATH = _PROJECT_ROOT / "scripts" / "eval" / "baseline.json"


def _resolve_db_path(explicit: str | None = None) -> Path:
    """Resolve the eval database path the same way a run does (d-0348).

    ``src.paths.run_paths`` applies the one storage-root/workspace resolver
    (explicit, initialised storage, TANCAT_STORAGE_ROOT/AITEST_STORAGE_ROOT,
    TANCAT_WORKSPACE, user data folder) - never a hardcoded repo-root path.
    This does not create a run directory; callers mkdir the parent when writing.
    """
    if explicit:
        return Path(explicit)
    from src.paths import run_paths

    return run_paths(kind="eval", slug="eval").results_db


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _load_settings_json(path: str | None) -> dict:
    """Read a declared-settings JSON file; an unreadable one is an error, not silence."""
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Subcommand: run
# ---------------------------------------------------------------------------


def _eval_run_paths(args: argparse.Namespace) -> tuple[Any, Path, Path, Path, Path]:
    """Resolve the one run folder an eval run writes to (j-0430, audit t-1886).

    The default that used to ignore ``--db`` is gone: when ``--db`` names a workspace store
    (``<root>/<workspace>/evidence/run_results.sqlite``), the run's package, evidence and log all
    live under that same workspace's ``runs/<run-id>/``. Without a --db the storage root decides
    (``src/paths.py`` - never cwd).

    Returns (run_paths, db_path, package_dir, evidence_dir, log_path).
    """
    from src.paths import run_paths

    explicit_root = None
    workspace = None
    if args.db is not None:
        db_candidate = Path(args.db).resolve()
        if db_candidate.parent.name == "evidence":
            workspace_dir = db_candidate.parent.parent
            explicit_root = workspace_dir.parent
            workspace = workspace_dir.name
    paths = run_paths(
        kind="eval",
        slug=getattr(args, "run_group", None) or "eval",
        root=explicit_root,
        workspace=workspace,
        create=True,
    )
    db_path = Path(args.db) if args.db is not None else paths.results_db
    package_dir = Path(args.test_output) if args.test_output is not None else paths.package_dir
    evidence_dir = Path(args.evidence_dir) if getattr(args, "evidence_dir", None) else paths.evidence_dir
    log_path = Path(args.log) if getattr(args, "log", None) else paths.log_file
    return paths, db_path, package_dir, evidence_dir, log_path


def _cmd_run(args: argparse.Namespace) -> int:
    """Execute the evaluation harness."""
    from eval_runner import persist_policy_error

    # j-0273: refuse the wrong run BEFORE it costs a model or a live site.
    refusal = persist_policy_error(args.mode, args.no_persist, getattr(args, "run_group", None))
    if refusal is not None:
        print(f"ERROR: {refusal}", file=sys.stderr)
        return 2
    if args.mode == "e2e" and args.regenerate:
        print("ERROR: --regenerate is implicit in --mode e2e and cannot be combined with it", file=sys.stderr)
        return 2

    # t-0515: keep the eval's RAG reads/writes (and the generated-test
    # conftest's learning, which inherits the env) in the eval's own store.
    from eval_resolver import isolate_eval_store

    isolate_eval_store()

    # resolver mode delegates to the resolver-only evaluator
    if args.mode == "semantic" or args.semantic:
        from eval_runner import EvalRunner

        dataset_dir = _DATASET_DIR if args.dataset is None else Path(args.dataset)
        captures_dir = _CAPTURES_DIR if args.captures is None else Path(args.captures)
        runner = EvalRunner(dataset_dir=dataset_dir, code_dir=captures_dir, db_path=Path())
        results = runner.run_semantic_comparison()
        runner.print_semantic_report(results)
        if args.min_accuracy is not None and results.get("accuracy", 0) < args.min_accuracy:
            return 2
        return 0
        import asyncio

        from eval_resolver import _cmd_static as resolver_static

        return asyncio.run(resolver_static())

    from eval_runner import EvalRunner

    dataset_dir = _DATASET_DIR if args.dataset is None else Path(args.dataset)
    captures_dir = _CAPTURES_DIR if args.captures is None else Path(args.captures)
    # j-0430: one run id for the whole eval run - package, evidence, log, DB row (src/paths.py).
    run_paths, db_path, test_output, evidence_dir, log_path = _eval_run_paths(args)
    test_output.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(file_handler)
    run_paths.record(
        mode=args.mode,
        db=str(db_path),
        dataset=str(_DATASET_DIR if args.dataset is None else Path(args.dataset)),
        evidence_dir=str(evidence_dir),
        run_group=getattr(args, "run_group", None),
    )

    if not dataset_dir.exists():
        print(f"ERROR: Dataset directory not found: {dataset_dir}", file=sys.stderr)
        return 1
    if args.mode != "e2e" and not captures_dir.exists():
        print(f"ERROR: Captures directory not found: {captures_dir}", file=sys.stderr)
        return 1

    runner = EvalRunner(
        dataset_dir=dataset_dir,
        code_dir=captures_dir,
        db_path=db_path,
        test_output_dir=test_output if args.mode == "full" else None,
        regenerate=args.regenerate,
        use_graph=args.use_graph,
        evidence_dir=evidence_dir,
        run_group=getattr(args, "run_group", None),
        rag_store=getattr(args, "rag_store", None),
        settings_declared=_load_settings_json(getattr(args, "settings_json", None)),
        e2e_repeats=getattr(args, "repeats", None) if args.mode == "e2e" else None,
        e2e_repeat_group=getattr(args, "repeat_group", None) if args.mode == "e2e" else None,
        e2e_story_filter=getattr(args, "story_filter", "") if args.mode == "e2e" else "",
        e2e_model_url=getattr(args, "model_url", "") if args.mode == "e2e" else "",
        e2e_model_name=getattr(args, "model", "") if args.mode == "e2e" else "",
        e2e_provider=getattr(args, "provider", "") if args.mode == "e2e" else "",
    )

    report = runner.run(
        mode=args.mode,
        pytest_timeout=args.pytest_timeout,
        persist=not args.no_persist,
    )

    print(report.to_summary())
    e2e_runner = getattr(runner, "e2e_runner", None)
    if args.mode == "e2e" and e2e_runner is not None:
        repeat_text = e2e_runner.render_repeat_summary()
        if repeat_text:
            print(repeat_text)
    print(run_paths.where())

    # B-093: a run that did not keep its evidence cannot be re-scored. Say so
    # loudly and exit non-zero (4, distinct from 2 accuracy-fail and 3 partial)
    # instead of letting a deleted evidence directory read as a clean run.
    if evidence_dir is not None:
        from eval_evidence import verify_run_evidence

        evidence_dirs_to_verify = [evidence_dir]
        if e2e_runner is not None and getattr(e2e_runner, "evidence_dirs", None):
            evidence_dirs_to_verify = list(e2e_runner.evidence_dirs)
        problems: list[str] = []
        for kept in evidence_dirs_to_verify:
            problems.extend(f"{kept}: {problem}" for problem in verify_run_evidence(kept))
        if problems:
            print("\n" + "=" * 70, file=sys.stderr)
            print("EVIDENCE INCOMPLETE — this run cannot be re-scored:", file=sys.stderr)
            for problem in problems:
                print(f"  {problem}", file=sys.stderr)
            print("=" * 70, file=sys.stderr)
            return 4
        for kept in evidence_dirs_to_verify:
            print(f"\nEvidence kept in {kept}")
            print(f"Re-score it with: python scripts/eval/rescore.py --run-dir {kept}")

    # Gate-2 measurement integrity (B-093): a run in which any story's
    # regeneration failed is PARTIAL. Its metrics mix real stories with
    # empty-code rows and must not be read as a gate score — say so loudly
    # and exit non-zero (3, distinct from the accuracy-fail code 2).
    failed_stories = list(runner.regeneration_failures)
    if e2e_runner is not None:
        failed_stories.extend(getattr(e2e_runner, "failures", []) or [])
    if failed_stories:
        print("\n" + "=" * 70, file=sys.stderr)
        print("PARTIAL RUN — regeneration FAILED for:", file=sys.stderr)
        for failed_id in failed_stories:
            print(f"  {failed_id}", file=sys.stderr)
        print(
            "The report above contains empty-code rows for these stories. "
            "Re-run them before reading the metrics as a gate score.",
            file=sys.stderr,
        )
        print("=" * 70, file=sys.stderr)
        return 3

    # Exit code based on accuracy threshold
    if args.min_accuracy is not None:
        accuracy = report.resolution_accuracy()
        if accuracy < args.min_accuracy:
            print(f"\nWARNING: Accuracy {accuracy:.1f}% below threshold {args.min_accuracy:.1f}%", file=sys.stderr)
            return 2
    return 0


# ---------------------------------------------------------------------------
# Subcommand: baseline
# ---------------------------------------------------------------------------


def _cmd_baseline(args: argparse.Namespace) -> int:
    """Save or display the reference baseline."""
    if args.save:
        from eval_runner import EvalRunner

        db_path = _resolve_db_path()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        runner = EvalRunner(
            dataset_dir=_DATASET_DIR,
            code_dir=_CAPTURES_DIR,
            db_path=db_path,
        )
        report = runner.run(mode="static", persist=True)
        _BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _BASELINE_PATH.write_text(json.dumps(report.to_dict(), indent=2))
        print(f"Baseline saved to {_BASELINE_PATH}")
        print(report.to_summary())
        return 0

    # Display existing baseline
    if _BASELINE_PATH.exists():
        data = json.loads(_BASELINE_PATH.read_text())
        print(json.dumps(data, indent=2))
    else:
        print("No baseline found. Run with --save to create one.", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------------------
# Subcommand: compare
# ---------------------------------------------------------------------------


def _cmd_compare(args: argparse.Namespace) -> int:
    """Compare current results against the baseline, or two runs' criteria."""
    # d-0348: compare must read/write the same storage-root database as ``run``
    # (src/paths.py resolver), and create its parent when writing.
    db_path = _resolve_db_path(getattr(args, "db", None))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if not db_path.is_file():
        mode = getattr(args, "mode", "static")
        print(
            f"No eval results database found at {db_path} (no run recorded yet). "
            f"Run 'python scripts/eval/eval_harness.py run --mode {mode}' first.",
            file=sys.stderr,
        )
        return 1

    # B-093: --story compares the latest two PERSISTED runs of one story by
    # criterion identity, from the eval DB (no parallel comparison path).
    if getattr(args, "story", None):
        from eval_criteria import compare_criteria
        from eval_runner import load_eval_history

        history = load_eval_history(db_path, args.story)
        if len(history) < 2:
            print(
                f"Need at least 2 persisted runs for {args.story} (found {len(history)}).",
                file=sys.stderr,
            )
            return 1
        comparison = compare_criteria(
            db_path,
            [str(history[-2]["run_id"])],
            [str(history[-1]["run_id"])],
        )
        print(comparison.to_text())
        return 0

    if not _BASELINE_PATH.exists():
        print("No baseline found. Run 'baseline --save' first.", file=sys.stderr)
        return 1

    from eval_metrics import HarnessReport, compute_deltas, deltas_to_report
    from eval_runner import EvalRunner

    baseline_data = json.loads(_BASELINE_PATH.read_text())
    baseline = HarnessReport.from_dict(baseline_data)

    runner = EvalRunner(
        dataset_dir=_DATASET_DIR,
        code_dir=_CAPTURES_DIR,
        db_path=db_path,
    )
    current = runner.run(mode=args.mode, persist=True)

    print("\n" + "=" * 70)
    print("BASELINE COMPARISON")
    print("=" * 70)

    deltas = compute_deltas(baseline, current)
    print(deltas_to_report(deltas))

    return 0


# ---------------------------------------------------------------------------
# Subcommand: report (rollup over eval_runs + eval_criteria)
# ---------------------------------------------------------------------------


def _cmd_report(args: argparse.Namespace) -> int:
    """Print the eval rollup: per story, per site, over time, plus miss classes."""
    from eval_runner import eval_rollup

    db_path = _resolve_db_path(getattr(args, "db", None))
    print(eval_rollup(db_path, getattr(args, "story", None)))
    return 0


def _cmd_rebuild(args: argparse.Namespace) -> int:
    """Rebuild an eval_runs row + criteria from a run's kept evidence (no model)."""
    from eval_runner import rebuild_run_from_evidence

    db_path = _resolve_db_path(getattr(args, "db", None))
    dataset_dir = Path(args.dataset) if getattr(args, "dataset", None) else None
    # j-0273: every value the evidence cannot carry must be declared here, or it
    # stays unknown. `--rag-enabled` is tri-state: omitted means "not recorded".
    rag_enabled: bool | None = None
    if getattr(args, "rag_enabled", None) == "on":
        rag_enabled = True
    elif getattr(args, "rag_enabled", None) == "off":
        rag_enabled = False
    try:
        run_ids = rebuild_run_from_evidence(
            args.evidence_dir,
            db_path,
            dataset_dir,
            run_group=getattr(args, "run_group", None),
            rag_enabled=rag_enabled,
            rag_store=getattr(args, "rag_store", None),
            dataset_size=getattr(args, "dataset_size", None),
            provider=getattr(args, "provider", None),
            model=getattr(args, "model", None),
            temperature_sent=getattr(args, "temperature", None),
            thinking=getattr(args, "thinking", None),
            settings_declared=_load_settings_json(getattr(args, "settings_json", None)),
        )
    except ValueError as exc:
        # d-0136: a declared size and the dataset actually scored are refused
        # here with both numbers, instead of becoming a stored leg nobody can
        # compare. A missing --dataset is refused the same way.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"Rebuilt {len(run_ids)} eval_runs row(s): {', '.join(run_ids)}")
    print("Query them with: python scripts/eval/eval_harness.py runs")
    return 0


def _cmd_runs(args: argparse.Namespace) -> int:
    """List every leg in the store, with the settings each ran at (j-0273)."""
    from eval_runner import render_runs

    db_path = _resolve_db_path(getattr(args, "db", None))
    print(render_runs(db_path))
    return 0


def _cmd_diff_runs(args: argparse.Namespace) -> int:
    """Compare two legs; refuse when they are not the same sample (j-0273)."""
    from eval_runner import compare_run_groups

    db_path = _resolve_db_path(getattr(args, "db", None))
    result = compare_run_groups(db_path, args.leg_a, args.leg_b)
    print(result["text"])
    return int(result["exit"])


# ---------------------------------------------------------------------------
# Subcommand: dataset
# ---------------------------------------------------------------------------


def _cmd_e2e_compare(args: argparse.Namespace) -> int:
    """Compare an e2e repeat-group against a recorded baseline repeat-group."""
    from eval_e2e import compare_e2e_baseline

    db_path = _resolve_db_path(getattr(args, "db", None))
    result = compare_e2e_baseline(
        db_path,
        args.baseline,
        args.candidate,
        expected_repeats=getattr(args, "expected_repeats", 3),
        expected_stories=getattr(args, "expected_stories", None),
    )
    print(result["text"])
    return int(result["exit"])


def _cmd_dataset(args: argparse.Namespace) -> int:
    """Validate golden key files."""
    errors: list[str] = []
    warnings: list[str] = []
    count = 0

    for golden_file in sorted(_DATASET_DIR.glob("*.json")):
        count += 1
        try:
            from golden_validator import accepts_page_arrival, load_golden_key

            golden = load_golden_key(golden_file)

            if args.validate:
                # t-1303: the two-page schema, checked per action. A GOTO has no
                # element, so its outcome must be the URL its locator names; a
                # CLICK/ASSERT selects something, so it needs a target page.
                from golden_validator import check_page_schema

                errors.extend(f"{golden_file.name}: {problem}" for problem in check_page_schema(golden))

                # Check each golden resolution
                for i, crit in enumerate(golden.get("golden_resolutions", [])):
                    for j, ph in enumerate(crit.get("placeholders", [])):
                        if not ph.get("expected_locator"):
                            errors.append(f"{golden_file.name}: placeholder [{i}][{j}] missing expected_locator")
                        if ph.get("action") not in ("GOTO", "FILL", "CLICK", "ASSERT"):
                            errors.append(
                                f"{golden_file.name}: placeholder [{i}][{j}] invalid action '{ph.get('action')}'"
                            )
                        # t-1014: a page criterion is proved by arriving at the
                        # page. A key that names only an element cannot accept
                        # that proof - say so, instead of leaving the key quiet.
                        if (
                            crit.get("criterion_kind") == "page"
                            and ph.get("action") == "ASSERT"
                            and not accepts_page_arrival(ph)
                        ):
                            warnings.append(
                                f"{golden_file.name}: criterion {crit.get('criterion_index')} "
                                f"'{ph.get('description')}' is a page criterion keyed only to an "
                                f"element ({ph.get('expected_locator')}); a page arrival cannot satisfy it"
                            )

        except Exception as exc:
            errors.append(f"{golden_file.name}: {exc}")

    print(f"Dataset validation: {count} files checked")
    if warnings:
        for w in warnings:
            print(f"  WARNING: {w}")
    if errors:
        for error_msg in errors:
            print(f"  ERROR: {error_msg}")
        print(f"\n{len(errors)} error(s) found.", file=sys.stderr)
        return 1

    print(f"  OK: All {count} files valid")
    return 0


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    # Load .env so a bare checkout (worktree, CI) honours the operator's
    # provider/model/timeout config instead of silently auto-detecting.
    # python-dotenv never overrides variables already in the environment.
    load_dotenv()
    parser = argparse.ArgumentParser(
        prog="eval_harness",
        description="Automated Evaluation Harness for tancat-ai/tancat",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # --- run ---
    run_parser = subparsers.add_parser("run", help="Execute evaluation")
    run_parser.add_argument(
        "--regenerate",
        action="store_true",
        help="Regenerate code via the actual pipeline before validating",
    )
    run_parser.add_argument(
        "--use-graph",
        action="store_true",
        help="Use the LangGraph multi-agent pipeline for skeleton generation (Phase 1d)",
    )
    run_parser.add_argument("--dataset", help="Path to dataset directory")
    run_parser.add_argument("--captures", help="Path to captures directory")
    run_parser.add_argument("--db", help="Path to SQLite database")
    run_parser.add_argument("--test-output", help="Path to generated test files")
    run_parser.add_argument(
        "--log",
        help="Write the run's own log here (default: logs/run.log in the run folder)",
    )
    run_parser.add_argument(
        "--evidence-dir",
        help=(
            "Keep this run's evidence here (emitted tests, per-test outcomes, raw pytest "
            "output, per-placeholder result) so scripts/eval/rescore.py can recompute the "
            "score with no model and no live run. A run that fails to keep it exits 4."
        ),
    )
    run_parser.add_argument(
        "--pytest-timeout",
        type=float,
        default=700.0,
        # B-061 (b): 120s killed a healthy 8-test banking suite mid-run and the
        # report printed "Tests executed: 0" — identical to the missing-conftest
        # trap. 700s is the measured worst case (banking full suite, 2026-09-15).
        help="Timeout per pytest run in seconds (default: 700 — measured worst case)",
    )
    run_parser.add_argument(
        "--min-accuracy",
        type=float,
        default=None,
        help="Minimum resolution accuracy threshold (%%). Exit code 2 if below.",
    )
    run_parser.add_argument(
        "--no-persist",
        action="store_true",
        help=(
            "Skip persisting results to SQLite. Allowed with --mode static only: a "
            "model-bearing run must land in eval_runs (j-0273)."
        ),
    )
    run_parser.add_argument(
        "--run-group",
        help=(
            "Name this leg so its rows can be selected and compared, e.g. "
            "2026-11-04-leg1. Required for --mode full and --mode resolver (j-0273)."
        ),
    )
    run_parser.add_argument(
        "--rag-store",
        help=(
            "What the RAG store held for this leg, e.g. 'bundled:113 golden + 35 docs' or "
            "'empty:0'. rag_enabled alone cannot tell those two legs apart (j-0273)."
        ),
    )
    run_parser.add_argument(
        "--settings-json",
        help="JSON file of settings this run cannot see itself (launch config, box notes)",
    )
    # j-0480: product-path e2e flags (manual/pre-release only).
    run_parser.add_argument(
        "--repeats",
        type=int,
        default=3,
        help="E2E: fresh repeats per leg for repeatability (default 3; smoke use 1)",
    )
    run_parser.add_argument(
        "--repeat-group",
        help="E2E: repeat-group name shared by the repeated legs (default: --run-group)",
    )
    run_parser.add_argument(
        "--story-filter",
        default="",
        help="E2E: only run stories whose id/file contains this text (e.g. eval-002)",
    )
    run_parser.add_argument(
        "--model-url",
        default="",
        help="E2E: local model base URL (default http://127.0.0.1:8080)",
    )
    run_parser.add_argument("--model", default="", help="E2E: served model id/name")
    run_parser.add_argument("--provider", default="", help="E2E: LLM provider (default openai-local)")
    run_parser.add_argument(
        "--semantic",
        action="store_true",
        help="Fast semantic comparison: match golden keys against capture locators (Phase 1d)",
    )
    run_parser.add_argument(
        "--mode",
        choices=["static", "resolver", "full", "semantic", "e2e"],
        default="static",
        help="Evaluation mode",
    )

    # --- baseline ---
    baseline_parser = subparsers.add_parser("baseline", help="Manage baseline")
    baseline_parser.add_argument("--save", action="store_true", help="Save current results as baseline")

    # --- compare ---
    compare_parser = subparsers.add_parser("compare", help="Compare against baseline")
    compare_parser.add_argument(
        "--mode",
        choices=["static", "full"],
        default="static",
        help="Evaluation mode (default: static)",
    )
    compare_parser.add_argument(
        "--story",
        help="Compare the latest two persisted runs of this story by criterion identity (B-093)",
    )
    compare_parser.add_argument("--db", help="Path to the SQLite database (with --story)")

    # --- report (rollup) ---
    report_parser = subparsers.add_parser("report", help="Rollup over eval_runs + eval_criteria")
    report_parser.add_argument("--story", help="Limit the rollup to one story")
    report_parser.add_argument("--db", help="Path to the SQLite database")

    # --- rebuild (from kept evidence) ---
    rebuild_parser = subparsers.add_parser("rebuild", help="Rebuild an eval_runs row from kept evidence")
    rebuild_parser.add_argument("--evidence-dir", required=True, help="Run directory kept by --evidence-dir")
    rebuild_parser.add_argument("--db", help="Path to the SQLite database")
    rebuild_parser.add_argument("--dataset", help="Golden keys to re-score against (default: the run's own)")
    rebuild_parser.add_argument("--run-group", help="Name this leg (j-0273)")
    rebuild_parser.add_argument(
        "--rag-enabled",
        choices=["on", "off"],
        default=None,
        help="RAG master for this leg. Omit when the evidence does not record it (stays unknown).",
    )
    rebuild_parser.add_argument("--rag-store", help="What the RAG store held, e.g. 'bundled:113 golden + 35 docs'")
    rebuild_parser.add_argument("--dataset-size", type=int, help="Placeholders the dataset held (e.g. 113)")
    rebuild_parser.add_argument("--provider", help="LLM provider this leg ran against")
    rebuild_parser.add_argument("--model", help="Model this leg ran against")
    rebuild_parser.add_argument("--temperature", type=float, help="Sampling temperature the leg sent")
    rebuild_parser.add_argument("--thinking", help="Thinking mode this leg ran (e.g. off)")
    rebuild_parser.add_argument("--settings-json", help="JSON file of further settings, each with its source")

    # --- runs / diff-runs (j-0273) ---
    runs_parser = subparsers.add_parser("runs", help="List every leg in eval_runs with its settings")
    runs_parser.add_argument("--db", help="Path to the SQLite database")

    diff_parser = subparsers.add_parser(
        "diff-runs",
        help="Compare two legs; exits 6 when they are not the same dataset",
    )
    diff_parser.add_argument("leg_a", help="First leg (a --run-group value)")
    diff_parser.add_argument("leg_b", help="Second leg (a --run-group value)")
    diff_parser.add_argument("--db", help="Path to the SQLite database")

    # --- e2e baseline comparison (j-0480) ---
    e2e_compare_parser = subparsers.add_parser(
        "e2e-compare",
        help="Compare an e2e repeat-group against a recorded e2e baseline repeat-group",
    )
    e2e_compare_parser.add_argument("baseline", help="Baseline repeat-group name")
    e2e_compare_parser.add_argument("candidate", help="Candidate repeat-group name")
    e2e_compare_parser.add_argument("--db", help="Path to the SQLite database")
    e2e_compare_parser.add_argument(
        "--expected-repeats", type=int, default=3, help="Minimum baseline repeats (default 3)"
    )
    e2e_compare_parser.add_argument(
        "--expected-stories", type=int, default=None, help="Expected story count (default: read from dataset key)"
    )

    # --- dataset ---
    dataset_parser = subparsers.add_parser("dataset", help="Validate golden keys")
    dataset_parser.add_argument("--validate", action="store_true", help="Deep-validate all golden key fields")

    args = parser.parse_args(argv)
    _setup_logging(args.verbose)

    if args.command is None:
        parser.print_help()
        return 0

    handlers = {
        "run": _cmd_run,
        "baseline": _cmd_baseline,
        "compare": _cmd_compare,
        "report": _cmd_report,
        "rebuild": _cmd_rebuild,
        "runs": _cmd_runs,
        "diff-runs": _cmd_diff_runs,
        "e2e-compare": _cmd_e2e_compare,
        "dataset": _cmd_dataset,
    }

    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
