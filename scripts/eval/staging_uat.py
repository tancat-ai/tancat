#!/usr/bin/env python3
"""Staging UAT route for the opencode-go staging model leg.

The staging UAT leg runs the buyer-path e2e evaluation against one pinned
cloud model (``opencode-go`` / ``deepseek-v4.1-flash``) instead of the local
27B, with a small story set for trigger runs and all 9 stories for the weekly
or release-candidate run. It runs one repeat, under a wall-clock/cost budget,
and compares the result with a committed baseline so a provider-side model
update is flagged clearly without failing on score variation alone.

Only public mock/eval sites in ``scripts/eval/dataset`` are targeted. The API
key comes only from ``OPENCODE_GO_API_KEY`` (the workflow exports the short-lived
token from its GitHub OIDC exchange); this script never prints it.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_EVAL_DIR = Path(__file__).resolve().parent
for _path in (_EVAL_DIR, _ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

DEFAULT_BASELINE = _ROOT / "fixtures" / "heldout_runs" / "2026-12-24-staging-uat" / "baseline.json"
PROVIDER = "opencode-go"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_MODEL_URL = "https://opencode.ai/inference/go/openai/v1"
SECRET_ENV = "OPENCODE_GO_API_KEY"
MODE_SMOKE = "smoke"
MODE_FULL = "full"
SMALL_STORY_FILTER = "eval-007"
EXPECTED_STORIES = 9
REPEATS = 1
WALL_BUDGET_SECONDS = {MODE_SMOKE: 600, MODE_FULL: 2700}
_MODE_ALIASES = {
    "smoke": MODE_SMOKE,
    "trigger": MODE_SMOKE,
    "full": MODE_FULL,
    "weekly": MODE_FULL,
    "release": MODE_FULL,
    "release-candidate": MODE_FULL,
}
SCORE_METRICS = (
    "resolution_accuracy",
    "conditions_coverage_pct",
    "tests_generated",
    "tests_executed",
    "tests_passed",
    "tests_failed",
    "tests_skipped",
    "tests_errors",
    "false_positives",
    "false_positive_rate",
    "test_pass_rate",
)


class StagingUatError(RuntimeError):
    """A staging UAT input or run artifact could not be read."""


def normalize_mode(mode: str) -> str:
    """Return ``smoke`` or ``full``; accept the older role names as aliases."""
    normalized = _MODE_ALIASES.get(str(mode or "").strip().lower())
    if normalized is None:
        raise ValueError(f"unknown staging UAT mode {mode!r}; choose smoke or full")
    return normalized


def _round(value: float) -> float:
    return round(float(value), 2)


def _story_metrics(story: dict[str, Any]) -> dict[str, Any]:
    resolutions = story.get("resolutions")
    if isinstance(resolutions, list):
        placeholders_total = len(resolutions)
        placeholders_correct = sum(1 for item in resolutions if isinstance(item, dict) and item.get("matched"))
    else:
        placeholders_total = int(story.get("placeholders_total") or 0)
        placeholders_correct = int(story.get("placeholders_correct") or 0)
    tests_executed = int(story.get("tests_executed") or 0)
    tests_passed = int(story.get("tests_passed") or 0)
    tests_failed = int(story.get("tests_failed") or 0)
    tests_skipped = int(story.get("tests_skipped") or 0)
    tests_errors = int(story.get("tests_errors") or 0)
    false_positives = int(story.get("tests_false_positive", story.get("false_positives", 0)) or 0)
    return {
        "placeholders_total": placeholders_total,
        "placeholders_correct": placeholders_correct,
        "resolution_accuracy": _round(placeholders_correct / placeholders_total * 100) if placeholders_total else 0.0,
        "conditions_total": int(story.get("conditions_total") or 0),
        "conditions_covered": int(story.get("conditions_covered") or 0),
        "conditions_coverage_pct": _round(
            int(story.get("conditions_covered") or 0) / int(story.get("conditions_total") or 1) * 100
        )
        if int(story.get("conditions_total") or 0)
        else 0.0,
        "tests_generated": int(story.get("tests_generated") or 0),
        "tests_executed": tests_executed,
        "tests_passed": tests_passed,
        "tests_failed": tests_failed,
        "tests_skipped": tests_skipped,
        "tests_errors": tests_errors,
        "false_positives": false_positives,
        "false_positive_rate": _round(false_positives / tests_executed * 100) if tests_executed else 0.0,
        "test_pass_rate": _round(tests_passed / tests_executed * 100) if tests_executed else 0.0,
        "e2e_status": str(story.get("e2e_status") or ""),
        "e2e_error": str(story.get("e2e_error") or ""),
    }


def _aggregate_story_metrics(stories: dict[str, dict[str, Any]]) -> dict[str, Any]:
    count_keys = (
        "placeholders_total",
        "placeholders_correct",
        "conditions_total",
        "conditions_covered",
        "tests_generated",
        "tests_executed",
        "tests_passed",
        "tests_failed",
        "tests_skipped",
        "tests_errors",
        "false_positives",
    )
    totals: dict[str, Any] = {key: sum(int(story.get(key) or 0) for story in stories.values()) for key in count_keys}
    totals["stories"] = len(stories)
    totals["resolution_accuracy"] = (
        _round(totals["placeholders_correct"] / totals["placeholders_total"] * 100)
        if totals["placeholders_total"]
        else 0.0
    )
    totals["conditions_coverage_pct"] = (
        _round(totals["conditions_covered"] / totals["conditions_total"] * 100) if totals["conditions_total"] else 0.0
    )
    totals["false_positive_rate"] = (
        _round(totals["false_positives"] / totals["tests_executed"] * 100) if totals["tests_executed"] else 0.0
    )
    totals["test_pass_rate"] = (
        _round(totals["tests_passed"] / totals["tests_executed"] * 100) if totals["tests_executed"] else 0.0
    )
    return totals


def summarize_results(
    results: dict[str, Any],
    manifest: dict[str, Any] | None = None,
    *,
    run_dir: str | Path = "",
    mode: str = "",
    model: str = "",
    model_url: str = "",
    provider: str = "",
    git_commit: str = "",
) -> dict[str, Any]:
    """Read a results.json-shaped payload and return one staging summary."""
    raw_stories = results.get("stories") if isinstance(results, dict) else None
    if not isinstance(raw_stories, list):
        raise StagingUatError("results.json has no stories list")
    stories: dict[str, dict[str, Any]] = {}
    for item in raw_stories:
        if not isinstance(item, dict):
            continue
        story_id = str(item.get("story_id") or "")
        if not story_id:
            continue
        stories[story_id] = _story_metrics(item)
    if not stories:
        raise StagingUatError("results.json contains no identifiable stories")
    metadata = manifest if isinstance(manifest, dict) else {}
    summary = {
        "run_dir": str(run_dir),
        "mode": normalize_mode(mode) if mode else str(metadata.get("mode") or ""),
        "provider": provider or str(metadata.get("provider") or ""),
        "model": model or str(metadata.get("model") or ""),
        "model_url": model_url or str(metadata.get("model_url") or ""),
        "git_commit": git_commit or str(metadata.get("git_commit") or ""),
        "dataset_key": str(metadata.get("dataset_key") or ""),
        "dataset_size": metadata.get("dataset_size"),
        "story_ids": sorted(stories),
        "stories": stories,
        "metrics": _aggregate_story_metrics(stories),
    }
    return summary


def load_run_summary(
    run_dir: str | Path,
    *,
    mode: str = "",
    model: str = "",
    model_url: str = "",
    provider: str = "",
    git_commit: str = "",
) -> dict[str, Any]:
    """Load a run's kept ``results.json`` and ``manifest.json``."""
    root = Path(run_dir)
    results_path = root / "results.json"
    manifest_path = root / "manifest.json"
    if not results_path.is_file():
        raise StagingUatError(f"missing run results.json under {root}")
    try:
        results = json.loads(results_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StagingUatError(f"could not read {results_path}: {exc}") from exc
    manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = loaded
        except OSError, ValueError:
            manifest = {}
    return summarize_results(
        results,
        manifest,
        run_dir=root,
        mode=mode,
        model=model,
        model_url=model_url,
        provider=provider,
        git_commit=git_commit,
    )


def _normalise_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    if isinstance(candidate.get("metrics"), dict):
        out = dict(candidate)
        stories = out.get("stories")
        if isinstance(stories, list):
            out = summarize_results({"stories": stories}, out, run_dir=str(out.get("run_dir") or ""))
        elif not isinstance(stories, dict):
            out["stories"] = {}
        out.setdefault("story_ids", sorted(out["stories"]))
        return out
    return summarize_results(candidate)


def _baseline_story_ids(baseline: dict[str, Any]) -> list[str]:
    ids = baseline.get("story_ids")
    if isinstance(ids, list) and ids:
        return sorted(str(item) for item in ids)
    stories = baseline.get("stories")
    if isinstance(stories, dict) and stories:
        return sorted(str(item) for item in stories)
    return []


def _baseline_metrics_for(baseline: dict[str, Any], selected_ids: list[str], mode: str) -> dict[str, Any] | None:
    base_stories = baseline.get("stories")
    if isinstance(base_stories, dict) and base_stories:
        if all(story_id in base_stories for story_id in selected_ids):
            selected = {
                story_id: dict(base_stories[story_id])
                for story_id in selected_ids
                if isinstance(base_stories[story_id], dict)
            }
            if len(selected) == len(selected_ids):
                return _aggregate_story_metrics(selected)
    top = baseline.get("metrics")
    if isinstance(top, dict) and (mode == MODE_FULL or not base_stories):
        return dict(top)
    return None


def _diff_metrics(candidate: dict[str, Any], baseline: dict[str, Any]) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for name in SCORE_METRICS:
        if name not in baseline or name not in candidate:
            continue
        try:
            old = float(baseline[name])
            new = float(candidate[name])
        except TypeError, ValueError:
            continue
        if round(old, 2) == round(new, 2):
            continue
        changes[name] = {
            "baseline": round(old, 2),
            "candidate": round(new, 2),
            "delta": round(new - old, 2),
        }
    return changes


def pre_post_commands() -> list[str]:
    """Commands to compare the same checkout before and after a provider update."""
    return [
        "python scripts/eval/staging_uat.py run --mode full --run-group staging-uat-pre "
        "--repeat-group staging-uat-pre --evidence-dir scratch/staging_uat/pre --db scratch/staging_uat.sqlite",
        "python scripts/eval/staging_uat.py run --mode full --run-group staging-uat-post "
        "--repeat-group staging-uat-post --evidence-dir scratch/staging_uat/post --db scratch/staging_uat.sqlite",
        "python scripts/eval/eval_harness.py e2e-compare staging-uat-pre staging-uat-post "
        "--db scratch/staging_uat.sqlite --expected-repeats 1 --expected-stories 9",
    ]


def _format_changes(changes: dict[str, dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for name in SCORE_METRICS:
        if name not in changes:
            continue
        item = changes[name]
        lines.append(
            f"  {name}: baseline {item['baseline']} -> candidate {item['candidate']} (delta {item['delta']:+})"
        )
    return lines


def classify_drift(
    candidate: dict[str, Any],
    baseline: dict[str, Any],
    *,
    mode: str = MODE_FULL,
) -> dict[str, Any]:
    """Classify a run against the recorded staging UAT baseline.

    Score variation on the same code and model name is a warning (exit 0),
    never a failed build. A crash / incomplete story, missed condition, test
    error increase or false-positive jump is a break (exit 2). A model,
    endpoint or dataset mismatch is not comparable (exit 6).
    """
    norm_mode = normalize_mode(mode)
    cand = _normalise_candidate(candidate) if isinstance(candidate, dict) else {}
    metrics: dict[str, Any] = {}
    raw_metrics = cand.get("metrics")
    if isinstance(raw_metrics, dict):
        metrics = {str(key): value for key, value in raw_metrics.items()}
    stories: dict[str, Any] = {}
    raw_stories = cand.get("stories")
    if isinstance(raw_stories, dict):
        stories = {str(key): value for key, value in raw_stories.items()}
    story_ids = sorted(stories) if stories else list(cand.get("story_ids") or [])
    baseline_status = str(baseline.get("baseline_status") or "").strip().lower()
    if not baseline_status:
        baseline_status = "recorded" if isinstance(baseline.get("metrics"), dict) else "pending"

    hard_reasons: list[str] = []
    if not stories:
        hard_reasons.append("no stories in candidate run")
    for story_id, story in sorted(stories.items()):
        status = str(story.get("e2e_status") or "")
        if status not in ("", "ok") or str(story.get("e2e_error") or "").strip():
            detail = str(story.get("e2e_error") or "").strip()
            hard_reasons.append(
                f"story {story_id} did not finish: {status or 'error'}" + (f" ({detail})" if detail else "")
            )
        total = int(story.get("conditions_total") or 0)
        covered = int(story.get("conditions_covered") or 0)
        if total and covered < total:
            hard_reasons.append(f"story {story_id} missed conditions: {covered}/{total} covered")
    total_conditions = int(metrics.get("conditions_total") or 0)
    covered_conditions = int(metrics.get("conditions_covered") or 0)
    if (
        total_conditions
        and covered_conditions < total_conditions
        and not any("missed conditions" in reason for reason in hard_reasons)
    ):
        hard_reasons.append(f"conditions missed: {covered_conditions}/{total_conditions} covered")

    expected_ids = _baseline_story_ids(baseline)
    if expected_ids:
        if norm_mode == MODE_FULL:
            missing = [story_id for story_id in expected_ids if story_id not in stories]
            if missing:
                hard_reasons.append(f"missing stories: {', '.join(missing)}")
        else:
            unknown = [story_id for story_id in stories if story_id not in expected_ids]
            if unknown:
                hard_reasons.append(f"stories not in baseline dataset: {', '.join(sorted(unknown))}")

    not_comparable: list[str] = []
    base_model = str(baseline.get("model") or "").strip()
    cand_model = str(cand.get("model") or "").strip()
    if base_model and cand_model and base_model != cand_model:
        not_comparable.append(f"model changed: baseline {base_model} -> candidate {cand_model}")
    base_url = str(baseline.get("model_url") or "").strip()
    cand_url = str(cand.get("model_url") or "").strip()
    if base_url and cand_url and base_url != cand_url:
        not_comparable.append(f"endpoint changed: baseline {base_url} -> candidate {cand_url}")
    base_provider = str(baseline.get("provider") or "").strip()
    cand_provider = str(cand.get("provider") or "").strip()
    if base_provider and cand_provider and base_provider != cand_provider:
        not_comparable.append(f"provider changed: baseline {base_provider} -> candidate {cand_provider}")
    base_dataset = str(baseline.get("dataset_key") or "").strip()
    cand_dataset = str(cand.get("dataset_key") or "").strip()
    if base_dataset and cand_dataset and base_dataset != cand_dataset:
        not_comparable.append(f"dataset changed: baseline {base_dataset} -> candidate {cand_dataset}")

    base_metrics: dict[str, Any] | None = None
    if baseline_status == "recorded":
        base_metrics = _baseline_metrics_for(baseline, story_ids, norm_mode)
        if base_metrics is None and not hard_reasons:
            not_comparable.append(f"baseline has no metrics for stories {story_ids}")
    matched_metrics: dict[str, Any] = base_metrics if isinstance(base_metrics, dict) else {}

    base_errors = int(matched_metrics.get("tests_errors") or 0)
    cand_errors = int(metrics.get("tests_errors") or 0)
    if cand_errors > base_errors:
        hard_reasons.append(f"test errors increased: baseline {base_errors} -> candidate {cand_errors}")

    tolerances: dict[str, Any] = {}
    raw_tolerances = baseline.get("tolerances")
    if isinstance(raw_tolerances, dict):
        tolerances = {str(key): value for key, value in raw_tolerances.items()}
    fp_tolerance = int(tolerances.get("false_positive_jump", 1))
    if matched_metrics:
        base_fp = int(matched_metrics.get("false_positives") or 0)
        cand_fp = int(metrics.get("false_positives") or 0)
        if cand_fp > base_fp + fp_tolerance:
            hard_reasons.append(
                f"false-positive jump: baseline {base_fp} -> candidate {cand_fp} (tolerance +{fp_tolerance})"
            )
    changes = _diff_metrics(metrics, matched_metrics) if matched_metrics else {}

    base_commit = str(baseline.get("git_commit") or "").strip()
    cand_commit = str(cand.get("git_commit") or "").strip()
    code_changed = bool(base_commit and cand_commit and base_commit != cand_commit)

    reasons = list(hard_reasons)
    if hard_reasons:
        status = "broken"
        exit_code = 2
        headline = "STAGING UAT BROKEN: " + hard_reasons[0]
        notes = [
            "A crash, missed condition, test error increase or false-positive jump is a hard break.",
            "Review the uploaded evidence; do not record a new baseline from this run.",
        ]
    elif not_comparable:
        status = "not_comparable"
        exit_code = 6
        headline = "STAGING UAT NOT COMPARABLE: " + not_comparable[0]
        notes = [
            "The run or baseline settings changed (model, endpoint, provider or dataset).",
            "Run a fresh full baseline on the new configuration and record it after review.",
        ]
    elif baseline_status != "recorded":
        status = "baseline_pending"
        exit_code = 0
        headline = "STAGING UAT BASELINE PENDING: healthy run, no recorded baseline yet"
        notes = [
            "No paid model result had been recorded for this leg when it was added.",
            "After reviewing this run, record the first baseline (human-reviewed commit):",
            "python scripts/eval/staging_uat.py record-baseline --run-dir <this run directory> "
            "--out fixtures/heldout_runs/2026-12-24-staging-uat/baseline.json",
        ]
    elif code_changed:
        status = "code_changed"
        exit_code = 0
        headline = (
            f"STAGING UAT CODE CHANGED: baseline commit {base_commit} != candidate {cand_commit}; "
            "not a model-only comparison"
        )
        notes = [
            "For a clean model-update check, run the same code commit before and after the provider update.",
            *pre_post_commands(),
        ]
    elif changes:
        status = "possible_model_update"
        exit_code = 0
        headline = (
            f"POSSIBLE MODEL UPDATE: same code and model name ({cand_model or base_model}) "
            "produced different score metrics"
        )
        notes = [
            "Score variation alone is flagged, not failed; the build stays green.",
            "Compare the same checkout with no code changes:",
            *pre_post_commands(),
        ]
    else:
        status = "match"
        exit_code = 0
        headline = f"STAGING UAT MATCH: {len(story_ids)} story(ies) match the recorded baseline"
        notes = []

    result = {
        "status": status,
        "exit": exit_code,
        "headline": headline,
        "reasons": reasons,
        "not_comparable": not_comparable,
        "changes": changes,
        "notes": notes,
        "mode": norm_mode,
        "baseline_status": baseline_status,
        "candidate": {
            "model": cand_model,
            "provider": cand_provider,
            "model_url": cand_url,
            "git_commit": cand_commit,
            "dataset_key": cand_dataset,
            "story_ids": story_ids,
            "metrics": metrics,
        },
        "baseline": {
            "model": base_model,
            "provider": base_provider,
            "model_url": base_url,
            "git_commit": base_commit,
            "dataset_key": base_dataset,
            "metrics": base_metrics,
        },
    }
    result["text"] = render_drift_text(result)
    return result


def render_drift_text(result: dict[str, Any]) -> str:
    cand = result.get("candidate", {})
    base = result.get("baseline", {})
    lines = [
        "STAGING UAT DRIFT CHECK",
        "=" * 70,
        f"status: {result['status']} (exit {result['exit']})",
        f"headline: {result['headline']}",
        f"model: candidate {cand.get('model', '') or 'unknown'} / baseline {base.get('model', '') or 'unknown'}",
        f"provider: candidate {cand.get('provider', '') or 'unknown'} / baseline {base.get('provider', '') or 'unknown'}",
        f"endpoint: candidate {cand.get('model_url', '') or 'unknown'} / baseline {base.get('model_url', '') or 'unknown'}",
        f"dataset: candidate {cand.get('dataset_key', '') or 'unknown'} / baseline {base.get('dataset_key', '') or 'unknown'}",
        f"code commit: candidate {cand.get('git_commit', '') or 'unknown'} / baseline {base.get('git_commit', '') or 'unknown'}",
    ]
    metrics = cand.get("metrics") if isinstance(cand.get("metrics"), dict) else {}
    if metrics:
        lines.extend(
            [
                "candidate metrics:",
                f"  stories={metrics.get('stories', 0)} conditions={metrics.get('conditions_covered', 0)}/"
                f"{metrics.get('conditions_total', 0)} placeholders={metrics.get('placeholders_correct', 0)}/"
                f"{metrics.get('placeholders_total', 0)} ({metrics.get('resolution_accuracy', 0)}%)",
                f"  tests generated={metrics.get('tests_generated', 0)} executed={metrics.get('tests_executed', 0)} "
                f"passed={metrics.get('tests_passed', 0)} failed={metrics.get('tests_failed', 0)} "
                f"skipped={metrics.get('tests_skipped', 0)} errors={metrics.get('tests_errors', 0)}",
                f"  false positives={metrics.get('false_positives', 0)} ({metrics.get('false_positive_rate', 0)}%)",
            ]
        )
    if result.get("reasons"):
        lines.append("hard break reasons:")
        lines.extend(f"  - {reason}" for reason in result["reasons"])
    if result.get("not_comparable"):
        lines.append("not comparable reasons:")
        lines.extend(f"  - {reason}" for reason in result["not_comparable"])
    if result.get("changes"):
        lines.append("score changes:")
        lines.extend(_format_changes(result["changes"]))
    if result.get("notes"):
        lines.append("notes:")
        lines.extend(f"  {note}" for note in result["notes"])
    return "\n".join(lines)


def _write_github_output(path: str | None, values: dict[str, str]) -> None:
    if not path:
        return
    try:
        with Path(path).open("a", encoding="utf-8") as handle:
            for key, value in values.items():
                handle.write(f"{key}={value}\n")
    except OSError:
        pass


def _write_step_summary(lines: list[str]) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    try:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    except OSError:
        pass


def check_secret(github_output: str | None = None) -> int:
    """Report whether OPENCODE_GO_API_KEY is present; never print its value."""
    configured = bool(os.environ.get(SECRET_ENV, "").strip())
    if configured:
        message = "Staging UAT token check: OPENCODE_GO_API_KEY is configured (value not shown)."
    else:
        message = "Staging UAT token check: OPENCODE_GO_API_KEY is not configured (value not shown)."
    print(message)
    _write_github_output(github_output, {"configured": "true" if configured else "false"})
    return 0


def build_eval_command(
    *,
    mode: str,
    run_group: str,
    evidence_dir: str | Path,
    db: str | Path,
    model: str = DEFAULT_MODEL,
    model_url: str = DEFAULT_MODEL_URL,
    provider: str = PROVIDER,
    repeat_group: str = "",
) -> list[str]:
    """Build the product-path e2e eval command for one staging leg."""
    norm = normalize_mode(mode)
    cmd = [
        sys.executable,
        str(_EVAL_DIR / "eval_harness.py"),
        "run",
        "--mode",
        "e2e",
        "--run-group",
        run_group,
        "--repeat-group",
        repeat_group or run_group,
        "--repeats",
        str(REPEATS),
        "--provider",
        provider,
        "--model-url",
        model_url,
        "--model",
        model,
        "--evidence-dir",
        str(evidence_dir),
        "--db",
        str(db),
    ]
    if norm == MODE_SMOKE:
        cmd.extend(["--story-filter", SMALL_STORY_FILTER])
    return cmd


def _load_baseline(path: str | Path) -> dict[str, Any]:
    baseline_path = Path(path)
    if not baseline_path.is_file():
        raise StagingUatError(f"baseline file not found: {baseline_path}")
    try:
        loaded = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StagingUatError(f"could not read baseline {baseline_path}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise StagingUatError(f"baseline is not a JSON object: {baseline_path}")
    return loaded


def run_drift(
    run_dir: str | Path,
    baseline_path: str | Path = DEFAULT_BASELINE,
    *,
    mode: str = MODE_FULL,
    model: str = "",
    model_url: str = "",
    provider: str = "",
    git_commit: str = "",
    report_path: str | Path = "",
) -> dict[str, Any]:
    """Load one run and its baseline and return the drift classification."""
    summary = load_run_summary(
        run_dir,
        mode=mode,
        model=model,
        model_url=model_url,
        provider=provider,
        git_commit=git_commit,
    )
    baseline = _load_baseline(baseline_path)
    result = classify_drift(summary, baseline, mode=mode)
    if report_path:
        try:
            Path(report_path).write_text(result["text"] + "\n", encoding="utf-8")
        except OSError:
            pass
    return result


def record_baseline(
    run_dir: str | Path,
    out_path: str | Path,
    *,
    mode: str = MODE_FULL,
    model: str = "",
    model_url: str = "",
    provider: str = "",
    git_commit: str = "",
) -> dict[str, Any]:
    """Write a recorded baseline fixture from a human-reviewed run."""
    summary = load_run_summary(
        run_dir,
        mode=mode,
        model=model,
        model_url=model_url,
        provider=provider,
        git_commit=git_commit,
    )
    baseline = {
        "schema_version": "1.0",
        "leg": "staging-uat",
        "baseline_status": "recorded",
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "provider": summary.get("provider") or PROVIDER,
        "model": summary.get("model") or model or DEFAULT_MODEL,
        "model_url": summary.get("model_url") or model_url or DEFAULT_MODEL_URL,
        "git_commit": summary.get("git_commit") or git_commit or "",
        "dataset_key": summary.get("dataset_key") or "",
        "dataset_size": summary.get("dataset_size"),
        "story_ids": summary.get("story_ids") or [],
        "metrics": summary.get("metrics") or {},
        "stories": summary.get("stories") or {},
        "tolerances": {"false_positive_jump": 1},
        "notes": "Recorded from a reviewed full staging UAT run; update deliberately.",
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(baseline, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return baseline


def run_staging_uat(args: argparse.Namespace) -> int:
    """Run one staging UAT leg, then compare it with the recorded baseline."""
    if not os.environ.get(SECRET_ENV, "").strip():
        print("Staging UAT error: OPENCODE_GO_API_KEY is not configured (value not shown).")
        return 2
    try:
        mode = normalize_mode(args.mode)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    model = args.model or os.environ.get("STAGING_UAT_MODEL") or DEFAULT_MODEL
    model_url = args.model_url or os.environ.get("STAGING_UAT_MODEL_URL") or DEFAULT_MODEL_URL
    provider = args.provider or PROVIDER
    budget = WALL_BUDGET_SECONDS[mode]
    wall = budget if args.wall_timeout is None else int(args.wall_timeout)
    if wall <= 0 or wall > budget:
        print(f"ERROR: wall timeout must be 1..{budget}s for mode {mode}", file=sys.stderr)
        return 2
    run_group = args.run_group or f"staging-uat-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{mode}"
    evidence_dir = Path(args.evidence_dir or f"scratch/staging_uat/{run_group}")
    db_path = Path(args.db or "scratch/staging_uat/staging_uat.sqlite")
    cmd = build_eval_command(
        mode=mode,
        run_group=run_group,
        repeat_group=args.repeat_group or run_group,
        evidence_dir=evidence_dir,
        db=db_path,
        model=model,
        model_url=model_url,
        provider=provider,
    )
    if args.dry_run:
        print(" ".join(cmd))
        return 0
    env = os.environ.copy()
    env["OPENCODE_GO_BASE_URL"] = model_url
    env["OPENCODE_GO_MODEL"] = model
    env["LLM_PROVIDER"] = provider
    env.setdefault("AITEST_LLM_TEMPERATURE", "0.0")
    env.setdefault("AITEST_ENABLE_THINKING", "0")
    evidence_dir.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    print(
        f"Staging UAT: mode={mode} provider={provider} model={model} endpoint={model_url} "
        f"repeats={REPEATS} wall_cap={wall}s"
    )
    try:
        completed = subprocess.run(cmd, env=env, timeout=wall, check=False)
    except subprocess.TimeoutExpired:
        print(f"Staging UAT timed out after {wall}s wall cap; no baseline recorded.")
        return 124
    elapsed = time.monotonic() - started
    print(f"Staging UAT eval exit={completed.returncode} elapsed={elapsed:.1f}s")
    if not (evidence_dir / "results.json").is_file():
        return completed.returncode or 2
    try:
        result = run_drift(
            evidence_dir,
            args.baseline,
            mode=mode,
            model=model,
            model_url=model_url,
            provider=provider,
            git_commit=args.git_commit,
            report_path=evidence_dir / "staging_uat_report.md",
        )
    except StagingUatError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(result["text"])
    _write_step_summary([result["text"]])
    if completed.returncode != 0 and result["exit"] == 0:
        return completed.returncode
    return int(result["exit"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    secret = sub.add_parser("check-secret", help="Check OPENCODE_GO_API_KEY without printing it")
    secret.add_argument("--github-output", default="", help="Append configured=true|false here")

    run = sub.add_parser("run", help="Run one staging UAT e2e leg and drift check")
    run.add_argument("--mode", default=MODE_SMOKE, help="smoke (trigger) or full (weekly/release)")
    run.add_argument("--provider", default=PROVIDER)
    run.add_argument("--model", default="")
    run.add_argument("--model-url", default="")
    run.add_argument("--run-group", default="")
    run.add_argument("--repeat-group", default="")
    run.add_argument("--evidence-dir", default="")
    run.add_argument("--db", default="")
    run.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    run.add_argument("--wall-timeout", type=int, default=None, help="Wall cap in seconds")
    run.add_argument("--git-commit", default="", help="Override commit recorded by the manifest")
    run.add_argument("--dry-run", action="store_true", help="Print the e2e command and exit")

    drift = sub.add_parser("drift", help="Compare a run evidence directory with the baseline")
    drift.add_argument("--run-dir", required=True)
    drift.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    drift.add_argument("--mode", default=MODE_FULL)
    drift.add_argument("--model", default="")
    drift.add_argument("--model-url", default="")
    drift.add_argument("--provider", default="")
    drift.add_argument("--git-commit", default="")
    drift.add_argument("--report", default="")
    drift.add_argument("--json", action="store_true")

    record = sub.add_parser("record-baseline", help="Record a reviewed run as the new baseline")
    record.add_argument("--run-dir", required=True)
    record.add_argument("--out", default=str(DEFAULT_BASELINE))
    record.add_argument("--mode", default=MODE_FULL)
    record.add_argument("--model", default="")
    record.add_argument("--model-url", default="")
    record.add_argument("--provider", default="")
    record.add_argument("--git-commit", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "check-secret":
        return check_secret(args.github_output)
    if args.command == "run":
        return run_staging_uat(args)
    if args.command == "drift":
        try:
            result = run_drift(
                args.run_dir,
                args.baseline,
                mode=args.mode,
                model=args.model,
                model_url=args.model_url,
                provider=args.provider,
                git_commit=args.git_commit,
                report_path=args.report,
            )
        except StagingUatError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(result["text"])
            _write_step_summary([result["text"]])
        return int(result["exit"])
    if args.command == "record-baseline":
        try:
            baseline = record_baseline(
                args.run_dir,
                args.out,
                mode=args.mode,
                model=args.model,
                model_url=args.model_url,
                provider=args.provider,
                git_commit=args.git_commit,
            )
        except StagingUatError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(
            f"Recorded staging UAT baseline: {args.out} "
            f"({len(baseline.get('story_ids') or [])} story(ies), model {baseline.get('model')}, "
            f"commit {baseline.get('git_commit') or 'unknown'})"
        )
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
