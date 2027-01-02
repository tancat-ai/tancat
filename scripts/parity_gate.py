#!/usr/bin/env python3
"""Live parity gate (G1 of the parity spec, t-1973) - model + browser + CI action.

Runs ONE fixed story (three criteria) on ONE hermetic mock site with ONE local
model server at 127.0.0.1:8080, generates ONE skeleton from ONE generation call,
and hands that exact skeleton (plus fixed conditions) to every mode and surface:

  headless flat   tancat run --skeleton-file ... + tancat run-tests
  headless POM    tancat run --pom --skeleton-file ... + tancat run-tests
  streamlit       src.ui_pipeline.run_pipeline + PipelineRunService.run_saved_test
                  + store_run_report_in_session (the service steps behind _store_run_report)
  menu            src.cli.pipeline_runner.run_pipeline (prebuilt skeleton) +
                  run_generated_tests + generate_reports
  ci_action       action/entrypoint.sh generate-and-run with INPUT_* env

This is NOT a per-PR job. It costs roughly 15-25 minutes wall clock and needs
the local model server's ~36 GB VRAM, one server at a time:

    # terminal 1: launch_qwen3.8.ps1 -Rocm  (or the Vulkan build)
    python scripts/parity_gate.py --live
    # optional: --model-url http://127.0.0.1:8080 --model <served-model-id>

It records rows at fixtures/parity/gates/<UTC-date>-live.json, keeps run
artefacts under scratch/parity/<run-id>/, updates the Latest live gate table in
docs/parity.md, and records ONE open summary row in BACKLOG.md for a failing run
(updating any existing live-parity summary row), never one row per DIFF cell.
Exit 0 when there is no unexpected difference, 1 when one or more DIFF rows exist.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.parity_check import (  # noqa: E402
    ALLOWED,
    PENDING,
    Report,
    _action_adapt_default,
    _base_test_name,
    _entrypoint_audit,
    _lookup_junit_test,
    _lookup_test,
    _normalised_criterion,
    _truth_tests,
    _truth_totals,
    extract_s_csv,
    extract_s_html,
    extract_s_jira_markdown,
    extract_s_junit,
    extract_s_local_markdown,
    extract_s_ndjson,
    extract_s_report_json,
    render_table,
    test_names,
)

DEFAULT_MODEL_URL = "http://127.0.0.1:8080"
DEFAULT_PROVIDER = "openai-local"
DEFAULT_MOCK_FIXTURE = REPO_ROOT / "mock_sites" / "ecommerce"
DEFAULT_GATES_DIR = REPO_ROOT / "fixtures" / "parity" / "gates"
DEFAULT_SCRATCH_DIR = REPO_ROOT / "scratch" / "parity"
DEFAULT_BACKLOG = REPO_ROOT / "BACKLOG.md"
DEFAULT_PARITY_DOCS = REPO_ROOT / "docs" / "parity.md"

STORY = (
    "As a shopper on the mock store, I want to view the product list, add Blue Top to the cart and see it in the cart."
)
CRITERIA = [
    "Open the Products page and verify the product list shows Blue Top.",
    "Click Add to cart for Blue Top and verify the cart shows the item.",
    "Open the Cart page and verify the cart total is displayed.",
]

# The declared issue-export / plan-artefact differences (section 4 of the spec).
_ALLOWED_PACKAGE_EXTRAS = ("test_plan.json", "test_table.json")

# Files every generated package carries (spec 3.3 package shape). Report/plan
# artefacts are compared through the format facts and formats-offered rows, not
# as package core files, so menu/UI evidence exports and CI result wrappers do
# not make an unequal file list where the declared coverage already differs.
_PACKAGE_REQUIRED_FILES = (
    "package_manifest.json",
    "scrape_manifest.json",
    "coverage_summary.json",
    "verification_strength.json",
    "conftest.py",
)
_PACKAGE_REPORT_EXTRAS = {
    "test_plan.json",
    "test_table.json",
    "report_local.md",
    "report_local.json",
    "report.html",
    "report_jira.md",
    "report_evidence.csv",
    "report_evidence.ndjson",
    "report_evidence.xml",
    "junit.xml",
    "bug_report.txt",
}
_PACKAGE_RUNTIME_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", "logs"}

# Facts each format must carry (spec 3.2 table; the same set Part A checks).
_FORMAT_FIELDS: dict[str, tuple[str, ...]] = {
    "markdown": (
        "status",
        "duration_s",
        "test_id",
        "condition_ref",
        "story_ref",
        "skip_reason",
        "failure_note",
        "criterion",
    ),
    "json": (
        "status",
        "duration_s",
        "criterion",
        "test_id",
        "condition_ref",
        "story_ref",
        "skip_reason",
        "failure_note",
    ),
    "html": (
        "status",
        "duration_s",
        "test_id",
        "condition_ref",
        "story_ref",
        "criterion",
        "skip_reason",
        "failure_note",
    ),
    "jira": (
        "status",
        "duration_s",
        "criterion",
        "test_id",
        "condition_ref",
        "story_ref",
        "skip_reason",
        "failure_note",
    ),
    "csv": (
        "status",
        "duration_s",
        "condition_ref",
        "story_ref",
        "test_id",
        "step_count",
        "step_types",
        "criterion",
        "skip_reason",
        "failure_reason",
        "verdict",
        "page_url",
    ),
    "junit": (
        "status",
        "duration_s",
        "condition_ref",
        "story_ref",
        "criterion",
        "test_id",
        "failure_reason",
        "skip_reason",
    ),
}


# ---------------------------------------------------------------------------
# Context and result types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LiveContext:
    provider: str
    model_name: str
    model_url: str
    site_url: str
    story_file: Path
    conditions_file: Path
    skeleton_file: Path
    scratch_run: Path
    run_id: str


@dataclass
class LegResult:
    """What one surface leg produced, in terms the comparisons read."""

    name: str
    surface: str
    mode: str
    work_dir: Path
    package_dir: Path
    evidence_dir: Path
    formats: dict[str, Path] = field(default_factory=dict)
    exit_code: int = 0
    note: str = ""


# ---------------------------------------------------------------------------
# Fixed input: model server, mock site, conditions, ONE skeleton
# ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def probe_model_server(model_url: str, *, timeout: float = 5.0) -> dict[str, Any]:
    """Confirm one local model server answers and say which backend it is."""
    base = model_url.rstrip("/")
    models: list[str] = []
    try:
        with urllib.request.urlopen(f"{base}/v1/models", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, list):
            models = [str(item.get("id") or "") for item in data if isinstance(item, dict)]
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise RuntimeError(
            f"No local model server answered at {base} (/v1/models failed: {exc}). "
            "Start llama.cpp at 127.0.0.1:8080 first (launch_qwen3.8.ps1, one server at a time)."
        ) from exc
    backend = "openai-compatible"
    try:
        with urllib.request.urlopen(f"{base}/props", timeout=timeout) as response:
            props = json.loads(response.read().decode("utf-8"))
        if isinstance(props, dict) and (
            "default_generation_settings" in props or "model_path" in props or "total_slots" in props
        ):
            backend = "llama.cpp"
    except OSError, urllib.error.URLError, ValueError:
        pass
    launcher = os.environ.get("PARITY_LLM_LAUNCHER", "").strip() or (
        "launcher_qwen3.8.ps1 -Rocm (documented default; set PARITY_LLM_LAUNCHER to name another)"
    )
    return {"base_url": base, "backend": backend, "models": models, "launcher": launcher}


def fixed_conditions() -> list[Any]:
    """The three fixed conditions - no analyzer call, same facts on every leg."""
    from src.spec_analyzer import TestCondition

    return [
        TestCondition(
            id=f"TC-{i:03d}",
            type="happy_path",
            text=criterion,
            expected="Meets acceptance criteria.",
            source="parity_gate_fixed",
        )
        for i, criterion in enumerate(CRITERIA, start=1)
    ]


def write_fixed_inputs(scratch_run: Path) -> tuple[Path, Path]:
    scratch_run.mkdir(parents=True, exist_ok=True)
    story_file = scratch_run / "story.md"
    story_file.write_text(STORY + "\n\nAcceptance Criteria:\n" + criteria_text(), encoding="utf-8")
    conditions_file = scratch_run / "conditions.json"
    payload = [
        {"id": c.id, "type": c.type, "text": c.text, "expected": c.expected, "source": c.source}
        for c in fixed_conditions()
    ]
    conditions_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return story_file, conditions_file


def criteria_text() -> str:
    return "\n".join(f"{i}. {c}" for i, c in enumerate(CRITERIA, start=1))


async def _generate_skeleton_async(
    *, provider: str, model_name: str, model_url: str, site_url: str, scratch_run: Path
) -> str:
    from src.llm_client import LLMClient
    from src.skeleton_parser import SkeletonParser
    from src.test_generator import TestGenerator

    client = LLMClient(provider=provider, model=model_name, base_url=model_url)
    generator = TestGenerator(client=client, output_dir=str(scratch_run / "skeleton_gen"), model_name=model_name)
    raw = await generator.generate_skeleton(
        STORY,
        criteria_text(),
        target_urls=[site_url],
        expected_count=len(CRITERIA),
    )
    parser = SkeletonParser()
    skeleton = parser.normalise_placeholder_actions(raw)
    error = parser.validate_skeleton(skeleton)
    if error:
        raise RuntimeError(f"The single skeleton generation call returned an unusable skeleton: {error}")
    return skeleton


def generate_fixed_skeleton(*, provider: str, model_name: str, model_url: str, site_url: str, scratch_run: Path) -> str:
    return asyncio.run(
        _generate_skeleton_async(
            provider=provider,
            model_name=model_name,
            model_url=model_url,
            site_url=site_url,
            scratch_run=scratch_run,
        )
    )


# ---------------------------------------------------------------------------
# Leg runners
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _set_leg_env(leg_root: Path, workspace: str = "parity") -> Iterator[None]:
    """Set one leg's storage env and restore the previous env + storage on exit.

    d-0367: the env vars used to leak into later tests in the same pytest worker
    (TANCAT_WORKSPACE='parity'), so run_paths without an explicit workspace wrote
    under <tmp>/parity. Restore every value, including unset ones, and the prior
    storage singleton when the leg is done.
    """
    from src import storage as storage_module
    from src.storage import init_storage

    watched = ("AITEST_ENFORCE_FREE_TIER", "AITEST_STORAGE_ROOT", "TANCAT_WORKSPACE")
    previous_env = {name: os.environ.get(name) for name in watched}
    previous_storage = storage_module._storage
    try:
        os.environ["AITEST_ENFORCE_FREE_TIER"] = "0"
        os.environ["AITEST_STORAGE_ROOT"] = str(leg_root)
        os.environ["TANCAT_WORKSPACE"] = workspace
        init_storage(root=leg_root, workspace=workspace)
        yield
    finally:
        storage_module._storage = previous_storage
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _package_report_formats(package: Path) -> dict[str, Path]:
    names = {
        "markdown": "report_local.md",
        "json": "report_local.json",
        "html": "report.html",
        "jira": "report_jira.md",
    }
    return {key: package / name for key, name in names.items() if (package / name).is_file()}


def export_gate_formats(evidence_dir: Path, out_dir: Path) -> dict[str, Path]:
    """Evidence exports for a leg's S check (throwaway index, cap bypass like parity_check)."""
    from src.evidence_export import export_evidence
    from src.evidence_index import EvidenceIndex
    from src.sqlite_persistence import SQLitePersistence

    out_dir.mkdir(parents=True, exist_ok=True)
    index = EvidenceIndex(SQLitePersistence(db_path=out_dir / "gate_index.sqlite"))
    index.build_or_refresh(base_dir=evidence_dir, force=True)
    paths = {
        "csv": out_dir / "report_evidence.csv",
        "ndjson": out_dir / "report_evidence.ndjson",
        "junit": out_dir / "report_evidence.xml",
    }
    for fmt, path in paths.items():
        export_evidence(index, fmt, output=path, enforce_cap=False, charge_meter=False)
    return paths


def _evidence_dir(package: Path) -> Path:
    """Resolve a leg's evidence folder, preferring the physical run sibling.

    The CI leg copies the action's run folder under the leg as
    ``runs/<id>/package`` plus ``runs/<id>/evidence``, while the copied
    ``run.json`` still records the action's nested workspace. Resolving only
    through ``src.paths`` then reconstructs the nested workspace under the
    leg root and misses the copied sidecars (t-2529). The sibling folder on
    disk is the truth whenever it exists; legacy/day-one layouts still fall
    back to ``src.paths.evidence_dir_for_package``.
    """
    sibling = package.parent / "evidence"
    if sibling.is_dir():
        return sibling
    from src.paths import evidence_dir_for_package

    return evidence_dir_for_package(package)


def run_headless_leg(ctx: LiveContext, *, name: str, pom: bool) -> LegResult:
    """Headless tancat run + tancat run-tests, with the fixed skeleton/conditions."""
    import src.cli.headless as headless
    import src.cli.run_tests as run_tests

    leg_root = ctx.scratch_run / "legs" / name
    leg_root.mkdir(parents=True, exist_ok=True)
    with _set_leg_env(leg_root):
        argv = [
            "--story",
            str(ctx.story_file),
            "--url",
            ctx.site_url,
            "--criteria",
            criteria_text(),
            "--provider",
            ctx.provider,
            "--model",
            ctx.model_name,
            "--llm-base-url",
            ctx.model_url,
            "--storage-root",
            str(leg_root),
            "--workspace",
            "parity",
            "--skeleton-file",
            str(ctx.skeleton_file),
            "--conditions-file",
            str(ctx.conditions_file),
            "--json",
        ]
        if pom:
            argv.append("--pom")
        args = headless.build_parser().parse_args(argv)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            gen_rc = headless.run(args)
        payload: dict[str, Any] = {}
        for line in reversed(buffer.getvalue().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    payload = json.loads(line)
                    break
                except ValueError:
                    continue
        package_file = Path(str(payload.get("package") or ""))
        package_dir = package_file if package_file.is_dir() else package_file.parent
        if gen_rc != 0 or not package_dir.is_dir():
            return LegResult(
                name=name,
                surface="headless",
                mode="pom" if pom else "flat",
                work_dir=leg_root,
                package_dir=package_dir,
                evidence_dir=package_dir / "evidence",
                exit_code=gen_rc,
                note=str(payload.get("error") or "generation failed"),
            )
        run_buffer = io.StringIO()
        with contextlib.redirect_stdout(run_buffer):
            test_rc = run_tests.run(argparse.Namespace(package=str(package_dir), test="", json=True))
        evidence = _evidence_dir(package_dir)
        formats = _package_report_formats(package_dir)
        return LegResult(
            name=name,
            surface="headless",
            mode="pom" if pom else "flat",
            work_dir=leg_root,
            package_dir=package_dir,
            evidence_dir=evidence,
            formats=formats,
            exit_code=test_rc,
        )


def run_streamlit_leg(ctx: LiveContext) -> LegResult:
    """Streamlit service path: run_pipeline + run_saved_test + report store (no browser)."""
    from src.pipeline_run_service import PipelineRunService
    from src.ui.shared import store_run_report_in_session
    from src.ui_pipeline import PipelineSessionState, run_pipeline

    leg_root = ctx.scratch_run / "legs" / "streamlit"
    leg_root.mkdir(parents=True, exist_ok=True)
    with _set_leg_env(leg_root):
        session = PipelineSessionState()
        conditions = fixed_conditions()
        asyncio.run(
            run_pipeline(
                user_story=STORY,
                criteria=criteria_text(),
                provider=ctx.provider,
                provider_base_url=ctx.model_url,
                model_name=ctx.model_name,
                target_urls=[ctx.site_url],
                consent_mode="auto-dismiss",
                reviewed_conditions=conditions,
                session=session,
                pom_mode=False,
                prebuilt_skeleton=ctx.skeleton_file.read_text(encoding="utf-8"),
            )
        )
        saved_path = str(session.get("pipeline_saved_path") or "")
        if not saved_path:
            return LegResult(
                name="streamlit",
                surface="streamlit",
                mode="flat",
                work_dir=leg_root,
                package_dir=leg_root / "missing",
                evidence_dir=leg_root / "missing-evidence",
                exit_code=1,
                note="pipeline produced no saved test file",
            )
        exec_result = PipelineRunService().run_saved_test(saved_path)
        store_run_report_in_session(
            session,
            criteria_text=str(session.get("pipeline_criteria") or criteria_text()),
            generated_code=str(session.get("pipeline_results") or ""),
            run_result=exec_result.run_result,
            saved_path=saved_path,
        )
        package_dir = Path(saved_path).resolve().parent
        evidence = _evidence_dir(package_dir)
        formats = _package_report_formats(package_dir)
        formats.update(export_gate_formats(evidence, leg_root / "downloads"))
        return LegResult(
            name="streamlit",
            surface="streamlit",
            mode="flat",
            work_dir=leg_root,
            package_dir=package_dir,
            evidence_dir=evidence,
            formats=formats,
            exit_code=exec_result.return_code,
        )


def _requirements_block() -> str:
    return f"## User Story\n{STORY}\n\n## Acceptance Criteria\n{criteria_text()}\n"


def run_menu_leg(ctx: LiveContext) -> LegResult:
    """Menu service path: pipeline_runner.run_pipeline + run tests + generate reports."""
    import src.cli.pipeline_runner as pipeline_runner
    from src.cli.session import Session
    from src.test_plan import TestPlan

    leg_root = ctx.scratch_run / "legs" / "menu"
    leg_root.mkdir(parents=True, exist_ok=True)
    with _set_leg_env(leg_root):
        session = Session()
        session.raw_requirements = _requirements_block()
        session.provider = ctx.provider
        session.provider_base_url = ctx.model_url
        session.model_name = ctx.model_name
        session.starting_url = ctx.site_url
        session.additional_urls = ""
        session.consent_mode = "auto-dismiss"
        session.pom_mode = False
        session.jira_project_key = "TEST"
        conditions = fixed_conditions()
        session.pipeline_conditions = conditions
        session.test_plan = TestPlan.from_conditions(story_ref="S01", sprint="parity", conditions=conditions)
        session.plan_confirmed = True
        stdout_buffer = io.StringIO()
        stderr_buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stderr_buffer):
                asyncio.run(
                    pipeline_runner.run_pipeline(
                        session,
                        prebuilt_skeleton=ctx.skeleton_file.read_text(encoding="utf-8"),
                    )
                )
                pipeline_runner.run_generated_tests(session)
                pipeline_runner.generate_reports(session)
        finally:
            # Keep the leg's own output: the gate used to discard it, so a preflight
            # failure left no trace beside the empty leg folder (j-0617).
            (leg_root / "menu.out").write_text(stdout_buffer.getvalue(), encoding="utf-8")
            (leg_root / "menu.err").write_text(stderr_buffer.getvalue(), encoding="utf-8")
        if not session.pipeline_saved_path:
            return LegResult(
                name="menu",
                surface="cli_menu",
                mode="flat",
                work_dir=leg_root,
                package_dir=leg_root / "missing",
                evidence_dir=leg_root / "missing-evidence",
                exit_code=1,
                note=str(session.pipeline_error or "menu pipeline produced no saved test"),
            )
        package_dir = Path(str(session.pipeline_saved_path)).resolve().parent
        evidence = _evidence_dir(package_dir)
        formats = _package_report_formats(package_dir)
        for key, name in (
            ("csv", "report_evidence.csv"),
            ("ndjson", "report_evidence.ndjson"),
            ("junit", "report_evidence.xml"),
        ):
            path = package_dir / name
            if path.is_file():
                formats[key] = path
        rc = session.pipeline_run_return_code if session.pipeline_run_return_code is not None else 0
        return LegResult(
            name="menu",
            surface="cli_menu",
            mode="flat",
            work_dir=leg_root,
            package_dir=package_dir,
            evidence_dir=evidence,
            formats=formats,
            exit_code=int(rc),
            note=str(session.pipeline_error or ""),
        )


def _ci_bash_candidates() -> list[Path]:
    """Git Bash locations on Windows, in preference order."""
    if os.name != "nt":
        return []
    return [
        Path("C:/Program Files/Git/bin/bash.exe"),
        Path("C:/Program Files/Git/usr/bin/bash.exe"),
        Path("C:/Program Files (x86)/Git/bin/bash.exe"),
        Path("C:/Program Files (x86)/Git/usr/bin/bash.exe"),
    ]


def _resolve_ci_bash() -> Path:
    """Find a real Bash for action/entrypoint.sh (never the Windows WSL stub)."""
    override = os.environ.get("PARITY_BASH", "").strip()
    if override:
        candidate = Path(override)
        if not candidate.is_file():
            raise RuntimeError(f"PARITY_BASH does not point to a file: {override}")
        return candidate
    for candidate in _ci_bash_candidates():
        if candidate.is_file():
            return candidate
    found = shutil.which("bash")
    if found:
        found_path = Path(found)
        parts = {part.lower() for part in found_path.parts}
        if os.name != "nt" or not ({"system32", "windowsapps"} & parts):
            return found_path
    raise RuntimeError(
        "Git Bash is required to run action/entrypoint.sh for the CI leg; "
        "install Git for Windows or set PARITY_BASH to its bash.exe"
    )


def _git_usr_bin(bash_path: Path) -> Path | None:
    """The Git installation's usr/bin directory, when *bash_path* lives in one."""
    parent = bash_path.parent
    candidates = [parent]
    if parent.name.lower() == "bin":
        candidates.extend([parent.parent, parent.parent.parent])
    else:
        candidates.extend([parent.parent, parent.parent.parent, parent.parent.parent.parent])
    for base in candidates:
        candidate = base / "usr" / "bin"
        if candidate.is_dir():
            return candidate
    return None


def run_ci_leg(ctx: LiveContext) -> LegResult:
    """CI action: action/entrypoint.sh generate-and-run with INPUT_* env."""
    leg_dir = ctx.scratch_run / "legs" / "ci_action"
    leg_dir.mkdir(parents=True, exist_ok=True)
    ws_name = f".ai-test-workspace/parity-gate-{ctx.run_id}".replace("\\", "/")
    workspace_root = REPO_ROOT
    env = os.environ.copy()
    env.update(
        {
            "GITHUB_WORKSPACE": Path(workspace_root).resolve().as_posix(),
            "INPUT_MODE": "generate-and-run",
            "INPUT_STORY": ctx.story_file.resolve().as_posix(),
            "INPUT_URL": ctx.site_url,
            "INPUT_WORKSPACE": ws_name,
            "INPUT_PROVIDER": ctx.provider,
            "INPUT_MODEL": ctx.model_name,
            "INPUT_LLM-BASE-URL": ctx.model_url,
            "INPUT_POM": "false",
            "INPUT_CACHE": "false",
            "INPUT_COMMENT": "false",
            "INPUT_ADAPT": "false",
            "TANCAT_PARITY_SKELETON_FILE": ctx.skeleton_file.resolve().as_posix(),
            "TANCAT_PARITY_CONDITIONS_FILE": ctx.conditions_file.resolve().as_posix(),
            "AITEST_ENFORCE_FREE_TIER": "0",
        }
    )
    venv_bin = str(Path(sys.executable).resolve().parent)
    shim_dir = leg_dir / "bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim = shim_dir / "tancat"
    shim.write_text(
        f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" -m cli.main "$@"\n',
        encoding="utf-8",
    )
    with contextlib.suppress(OSError):
        os.chmod(shim, 0o755)
    bash_path = _resolve_ci_bash()
    path_parts = [str(shim_dir), venv_bin]
    git_usr_bin = _git_usr_bin(bash_path)
    if git_usr_bin is not None:
        path_parts.append(str(git_usr_bin))
    path_parts.append(env.get("PATH", ""))
    env["PATH"] = os.pathsep.join(part for part in path_parts if part)
    entrypoint = REPO_ROOT / "action" / "entrypoint.sh"
    proc = subprocess.run(
        [str(bash_path), entrypoint.as_posix()],
        cwd=str(workspace_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    (leg_dir / "entrypoint.out").write_text(proc.stdout, encoding="utf-8")
    (leg_dir / "entrypoint.err").write_text(proc.stderr, encoding="utf-8")
    result_dir = workspace_root / ws_name / "results"
    copied_result = leg_dir / "results"
    if result_dir.is_dir():
        shutil.copytree(result_dir, copied_result, dirs_exist_ok=True)
    runs_dir = workspace_root / ws_name / "runs"
    packages = sorted(runs_dir.glob("*/package")) if runs_dir.is_dir() else []
    package_dir = packages[-1] if packages else leg_dir / "missing"
    if package_dir.is_dir():
        # Keep the copied run in the real run layout under the leg:
        # <leg_dir>/runs/<run-id>/package + sibling evidence. The resolver
        # (evidence_dir_for_package -> run_paths_for_package) reads the package's
        # parent chain, so copying to <leg_dir>/run/package made it look for
        # <leg_dir>/runs/<id>/evidence and find no sidecars (d-0362).
        run_id = package_dir.parent.name
        copied_run = leg_dir / "runs" / run_id
        copied_run.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(package_dir.parent, copied_run, dirs_exist_ok=True)
        package_dir = copied_run / "package"
    evidence = _evidence_dir(package_dir) if package_dir.is_dir() else leg_dir / "missing-evidence"
    formats: dict[str, Path] = {}
    for key, name in (("markdown", "report.md"), ("json", "report.json"), ("html", "report.html")):
        path = copied_result / name
        if path.is_file():
            formats[key] = path
    # Clean the ignored scratch workspace so a gate run leaves the repo as it found it.
    shutil.rmtree(workspace_root / ws_name, ignore_errors=True)
    return LegResult(
        name="ci_action",
        surface="ci_action",
        mode="flat",
        work_dir=leg_dir,
        package_dir=package_dir,
        evidence_dir=evidence,
        formats=formats,
        exit_code=proc.returncode,
        note="",
    )


# ---------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------


def _load_leg_sidecars(leg: LegResult) -> list[dict[str, Any]]:
    if not leg.evidence_dir.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(leg.evidence_dir.glob("*.evidence.json"))]


def _leg_test_source(leg: LegResult) -> str:
    if not leg.package_dir.is_dir():
        return ""
    return "\n\n".join(p.read_text(encoding="utf-8") for p in sorted(leg.package_dir.glob("test_*.py")))


def _extract_ci_markdown(text: str) -> dict[str, Any]:
    """CI report.md (PR comment): totals + every per-test results row (j-0452, t-2013).

    The action writes one ``- `test` — status · ...`` line per test, then optional
    extra lines for a multiline failure reason (the reason is last on the line).
    A line-by-line loop that stopped on the first non-``- `` line read only the
    first row when a failure note wrapped. This parser collects the whole
    per-test block, splits rows on the backticked row prefix, keeps continuation
    lines inside the reason, and returns the same field names the local markdown
    extractor returns (including duration_s, test_id and story_ref that
    action/report.py now prints).
    """
    import re

    header_re = re.compile(
        r"\|\s*Tests\s*\|\s*(\d+)\s*\((\d+) passed.*?(\d+) failed.*?(\d+) (?:errors|error).*?(\d+) skipped\)"
    )
    totals: dict[str, Any] = {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    match = header_re.search(text)
    if match:
        totals.update(
            total=int(match.group(1)),
            passed=int(match.group(2)),
            failed=int(match.group(3)),
            errors=int(match.group(4)),
            skipped=int(match.group(5)),
        )
    duration_line = re.search(r"^\|\s*Duration\s*\|\s*([\d.]+)s\s*\|", text, re.MULTILINE)
    totals["wall_duration_s"] = round(float(duration_line.group(1)), 2) if duration_line else None

    lines = text.splitlines()
    block: list[str] = []
    in_block = False
    for line in lines:
        if line.strip().startswith("**Per-test results:**"):
            in_block = True
            continue
        if not in_block:
            continue
        stripped = line.strip()
        if stripped.startswith("**Failed tests:**") or stripped.startswith("**Repair candidates"):
            break
        block.append(line)

    row_start = re.compile(r"^- `([^`]+)`\s*[—-]\s*(.*)$")
    chunks: list[list[str]] = []
    current: list[str] = []
    for line in block:
        if row_start.match(line):
            if current:
                chunks.append(current)
            current = [line]
        elif current:
            current.append(line)
    if current:
        chunks.append(current)

    field_re = re.compile(
        r"(?:^| \u00b7 )(duration(?:_s)?|time|test id|test_id|test file|test_file|story ref|story_ref|condition ref|condition_ref|criterion|verdict|skip reason|skip_reason|reason|failure_note|failure_reason): "
    )
    tests: dict[str, dict[str, Any]] = {}
    for chunk in chunks:
        while chunk and not chunk[-1].strip():
            chunk.pop()
        if not chunk:
            continue
        row_match = row_start.match(chunk[0])
        if not row_match:
            continue
        raw_name = row_match.group(1).split("::")[-1]
        key = _base_test_name(raw_name)
        rest = row_match.group(2)
        matches = list(field_re.finditer(rest))
        status = (rest[: matches[0].start()] if matches else rest).strip()
        fields: dict[str, Any] = {
            "status": status,
            "duration_s": None,
            "test_id": key,
            "test_file": "",
            "condition_ref": "",
            "story_ref": "",
            "criterion": "",
            "verdict": "",
            "skip_reason": "",
            "failure_note": "",
        }
        reason_seen = False
        for idx, field_match in enumerate(matches):
            label = field_match.group(1)
            value_start = field_match.end()
            value_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(rest)
            value = rest[value_start:value_end].strip()
            if label in ("reason", "failure_note", "failure_reason"):
                if chunk[1:]:
                    value = value + "\n" + "\n".join(chunk[1:])
                fields["failure_note"] = value.strip("\n")
                reason_seen = True
            elif label in ("duration", "duration_s", "time"):
                num = re.search(r"([0-9]+(?:\.[0-9]+)?)", value)
                if num:
                    fields["duration_s"] = round(float(num.group(1)), 2)
            elif label in ("test id", "test_id"):
                fields["test_id"] = _base_test_name(value.strip("`"))
            elif label in ("test file", "test_file"):
                fields["test_file"] = value.strip()
            elif label in ("story ref", "story_ref"):
                fields["story_ref"] = value.strip()
            elif label in ("condition ref", "condition_ref"):
                fields["condition_ref"] = value.strip()
            elif label == "criterion":
                fields["criterion"] = value
            elif label == "verdict":
                fields["verdict"] = value
            elif label in ("skip reason", "skip_reason"):
                fields["skip_reason"] = value
        if not reason_seen and chunk[1:]:
            fields["failure_note"] = "\n".join(chunk[1:]).strip("\n")
        tests[key] = fields
    return {"totals": totals, "tests": tests, "_ci_markdown": True}


def _extract_format(fmt: str, path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if fmt == "markdown":
        got = extract_s_local_markdown(text)
        if not got.get("tests"):
            ci = _extract_ci_markdown(text)
            if ci.get("tests") or ci["totals"]["total"]:
                return ci
        return got
    if fmt == "jira":
        return extract_s_jira_markdown(text)
    if fmt == "json":
        return extract_s_report_json(text)
    if fmt == "html":
        return extract_s_html(text)
    if fmt == "csv":
        return extract_s_csv(text)
    if fmt == "ndjson":
        return extract_s_ndjson(text)
    if fmt == "junit":
        return extract_s_junit(text)
    return {}


def _totals_subset(totals: dict[str, Any] | None) -> dict[str, Any]:
    source = totals or {}
    return {key: source.get(key) for key in ("total", "passed", "failed", "skipped")}


def _lookup_format_test(fmt: str, data: dict[str, Any], base: str, expected: dict[str, Any]) -> dict[str, Any]:
    tests = data.get("tests") or {}
    if fmt == "junit":
        return _lookup_junit_test(tests, base, str(expected.get("condition_ref") or ""))
    return _lookup_test(tests, base, str(expected.get("criterion") or ""))


def _normalise_fact(key: str, value: Any) -> Any:
    if key == "criterion":
        return _normalised_criterion(str(value or ""))
    if key == "duration_s":
        try:
            return round(float(value), 2)
        except TypeError, ValueError:
            return None
    if key == "step_count":
        try:
            return int(value or 0)
        except TypeError, ValueError:
            return value
    if key == "step_types":
        return [str(item) for item in (value or [])]
    if value is None:
        return ""
    return value


def _format_fact_dict(fmt: str, test: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    if not test:
        return {"present": False}
    return {key: _normalise_fact(key, test.get(key)) for key in fields}


def _cross_format_view(fmt: str, test: dict[str, Any]) -> dict[str, Any]:
    """Facts that must agree when the same format is compared across legs."""
    if not test:
        return {"present": False}
    if fmt == "ndjson":
        sidecar_test = test.get("test") or {}
        steps = [step for step in (test.get("steps") or []) if isinstance(step, dict)]
        verification = sidecar_test.get("verification") or {}
        return {
            "present": True,
            "status": str(sidecar_test.get("status") or ""),
            "criterion": _normalised_criterion(str(sidecar_test.get("criterion") or "")),
            "condition_ref": str(sidecar_test.get("condition_ref") or ""),
            "story_ref": str(sidecar_test.get("story_ref") or ""),
            "verification_label": str(verification.get("label") or ""),
            "step_count": len(steps),
            "step_types": [str(step.get("type") or "") for step in steps],
            "page_url": str((test.get("page") or {}).get("url") or ""),
        }
    if not test:
        return {"present": False}
    required = set(_FORMAT_FIELDS.get(fmt, ())) - {"duration_s"}
    view: dict[str, Any] = {"present": True}
    if "status" in required:
        view["status"] = str(test.get("status") or "")
    if "criterion" in required:
        view["criterion"] = _normalised_criterion(str(test.get("criterion") or ""))
    for key in (
        "test_id",
        "story_ref",
        "condition_ref",
        "skip_reason",
        "failure_note",
        "failure_reason",
        "step_count",
        "step_types",
        "verdict",
        "page_url",
    ):
        if key not in required:
            continue
        value = test.get(key)
        if value not in (None, "", []):
            view[key] = _normalise_fact(key, value)
    return view


def _leg_run_duration(leg: LegResult) -> float:
    """Recorded pytest wall time for the leg (run.json beside the package)."""
    run_json = leg.package_dir.parent / "run.json"
    if not run_json.is_file():
        return 0.0
    try:
        data = json.loads(run_json.read_text(encoding="utf-8"))
        outcome = data.get("outcome") if isinstance(data, dict) else None
        duration = outcome.get("duration_s") if isinstance(outcome, dict) else None
        if duration is None and isinstance(data, dict):
            duration = data.get("duration_s")
        return float(duration or 0.0)
    except OSError, TypeError, ValueError:
        return 0.0


def check_leg_s_formats(leg: LegResult, report: Report) -> dict[str, dict[str, Any]]:
    """Full facts set S for every format this leg produced (same as Part A)."""
    sidecars = _load_leg_sidecars(leg)
    extracted: dict[str, dict[str, Any]] = {}
    if not sidecars:
        report.add("live", f"{leg.name} evidence sidecars", ">=1", 0)
        return extracted
    truth_tests = _truth_tests(sidecars, leg.package_dir)
    wall_duration = _leg_run_duration(leg)
    truth_totals = _truth_totals(sidecars, wall_duration)
    truth_sidecars: dict[str, dict[str, Any]] = {}
    for sidecar in sidecars:
        test = sidecar.get("test") or {}
        truth_sidecars[_base_test_name(str(test.get("name") or ""))] = sidecar
    for fmt, path in sorted(leg.formats.items()):
        if not path.is_file():
            report.add("live", f"{leg.name} {fmt} file present", True, False)
            continue
        got = _extract_format(fmt, path)
        if not got:
            continue
        extracted[fmt] = got
        report.add(
            "live",
            f"{leg.name} {fmt} totals",
            _totals_subset(truth_totals),
            _totals_subset(got.get("totals")),
        )
        if fmt in ("markdown", "json", "jira"):
            report.allowed(
                "live",
                f"{leg.name} {fmt} wall duration",
                "timing not compared (docs/parity.md Axis 3)",
                f"outcome.duration_s={truth_totals['wall_duration_s']}s, "
                f"report={(got.get('totals') or {}).get('wall_duration_s')}s",
            )
        if fmt == "junit":
            report.allowed(
                "live",
                f"{leg.name} junit suite time",
                "timing not compared (docs/parity.md Axis 3)",
                f"outcome.duration_s={truth_totals['wall_duration_s']}s, "
                f"suite={(got.get('totals') or {}).get('suite_time_s')}s",
            )
        if fmt == "html":
            report.add("live", f"{leg.name} html lists every test", truth_totals["total"], len(got.get("tests") or {}))
        if fmt == "json":
            report.add("live", f"{leg.name} json schema_version", "1.0", got.get("schema_version"))
            report.add("live", f"{leg.name} json run_id present", True, bool(got.get("run_id")))
            report.add(
                "live",
                f"{leg.name} json verification labels present",
                truth_totals["total"],
                sum(1 for t in (got.get("tests") or {}).values() if t.get("verification_label")),
            )
        if fmt == "jira":
            report.add("live", f"{leg.name} jira project key line", True, bool(got.get("project_key")))
        if fmt == "junit":
            report.add("live", f"{leg.name} junit one classname per run", 1, len(got.get("classnames") or []))
        if fmt == "csv":
            missing_refs = []
            package_root = leg.package_dir.resolve()
            for test in (got.get("tests") or {}).values():
                rel = str(test.get("sidecar_path") or "")
                if not rel or Path(rel).is_absolute() or not (package_root / rel).resolve().is_file():
                    missing_refs.append(rel)
            report.add("live", f"{leg.name} csv sidecar refs resolve from package", [], sorted(set(missing_refs)))
        for base, expected in truth_tests.items():
            if fmt == "ndjson":
                actual_sidecar = _lookup_format_test(fmt, got, base, expected)
                base_sidecar_any: Any = truth_sidecars.get(base)
                expected_sidecar: Any = base_sidecar_any
                if isinstance(base_sidecar_any, dict) and expected.get("test_file"):
                    raw_disk_test = base_sidecar_any.get("test")
                    disk_test: dict[str, Any] = raw_disk_test if isinstance(raw_disk_test, dict) else {}
                    expected_sidecar = {
                        **base_sidecar_any,
                        "test": {**disk_test, "test_file": expected["test_file"]},
                    }
                report.add(
                    "live",
                    f"{leg.name} ndjson {base} full sidecar",
                    expected_sidecar,
                    actual_sidecar or None,
                )
                continue
            fields = _FORMAT_FIELDS.get(fmt)
            if not fields:
                continue
            actual_test = _lookup_format_test(fmt, got, base, expected)
            expected_test = expected
            if fmt == "csv":
                # CSV exports the run-level verdict (src/evidence_export.py:_verdict_for),
                # not the generation-time verification strength recorded in sidecar.verification.
                expected_test = {
                    **expected,
                    "verdict": expected.get("run_verdict") or expected.get("verdict"),
                }
            report.add(
                "live",
                f"{leg.name} {fmt} {base} facts",
                _format_fact_dict(fmt, expected_test, fields),
                _format_fact_dict(fmt, actual_test, fields),
            )
    return extracted


def pathlib_name(path_text: str) -> str:
    import ntpath
    import posixpath

    return posixpath.basename(ntpath.basename(path_text))


def _core_package_files(package: Path) -> list[str]:
    """Package files that every generated package owns (spec 3.3 shape list).

    Report/plan artefacts, POM ``pages/`` (checked separately as the allowed
    layout difference) and runtime caches are excluded.
    """
    if not package.is_dir():
        return []
    files: list[str] = []
    for path in package.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(package)
        if any(part in _PACKAGE_RUNTIME_DIRS for part in rel.parts):
            continue
        if rel.parts and rel.parts[0] == "pages":
            continue
        if path.name in _PACKAGE_REPORT_EXTRAS or path.suffix in (".pyc", ".pyo"):
            continue
        files.append(rel.as_posix())
    return sorted(files)


def _package_kinds_missing(package: Path, mode: str) -> list[str]:
    if not package.is_dir():
        return ["package/"]
    missing: list[str] = []
    if not list(package.glob("test_*.py")):
        missing.append("test_*.py")
    for name in _PACKAGE_REQUIRED_FILES:
        if not (package / name).is_file():
            missing.append(name)
    if mode == "pom" and not (package / "pages").is_dir():
        missing.append("pages/")
    return missing


def _package_shape(leg: LegResult) -> dict[str, Any]:
    package = leg.package_dir
    if not package.is_dir():
        return {"files": [], "test_files": [], "manifest_keys": [], "has_pages": False}
    files = sorted(
        p.relative_to(package).as_posix()
        for p in package.rglob("*")
        if p.is_file() and not any(part in _PACKAGE_RUNTIME_DIRS for part in p.relative_to(package).parts)
    )
    manifest: dict[str, Any] = {}
    manifest_path = package / "package_manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {}
    return {
        "files": files,
        "test_files": sorted(p.name for p in package.glob("test_*.py")),
        "manifest_keys": sorted(manifest.keys()),
        "has_pages": (package / "pages").is_dir(),
        "provider": manifest.get("provider", ""),
        "model": manifest.get("model", ""),
    }


def compare_legs(legs: list[LegResult], report: Report) -> None:
    """Cross-leg package shape, outcomes, evidence, formats offered, exit codes."""
    from src.report_formats import SURFACE_FORMATS

    if not legs:
        report.pending("live", "legs", "at least one leg", "none")
        return
    reference = legs[0]
    ref_sidecars = _load_leg_sidecars(reference)
    ref_tests = _truth_tests(ref_sidecars)
    ref_totals = _truth_totals(ref_sidecars, 0.0)
    ref_names = test_names(_leg_test_source(reference))
    ref_shape = _package_shape(reference)
    extracted_by_leg: dict[str, dict[str, dict[str, Any]]] = {}

    for ref_leg, leg in combinations(legs, 2):
        report.add(
            "live",
            f"package file set ({leg.name} vs {ref_leg.name})",
            _core_package_files(ref_leg.package_dir),
            _core_package_files(leg.package_dir),
        )
    for leg in legs:
        shape = _package_shape(leg)
        report.add(
            "live", f"{leg.name} package file kinds missing", [], _package_kinds_missing(leg.package_dir, leg.mode)
        )
        report.add("live", f"{leg.name} test files", ref_shape["test_files"], shape["test_files"])
        report.add("live", f"{leg.name} test names and order", ref_names, test_names(_leg_test_source(leg)))
        required_manifest = {
            "package_name",
            "source_story",
            "starting_url",
            "provider",
            "model",
            "generated_test_files",
        }
        report.add(
            "live",
            f"{leg.name} manifest required keys",
            [],
            sorted(required_manifest - set(shape["manifest_keys"])),
        )
        if leg.mode == "flat":
            report.add("live", f"{leg.name} flat package has no pages/", False, shape["has_pages"])
        else:
            report.allowed(
                "live",
                f"{leg.name} POM package layout",
                "pages/ present in POM only",
                "pages/ present" if shape["has_pages"] else "pages/ missing",
            )
        if leg.surface in ("cli_menu", "streamlit"):
            report.allowed(
                "live",
                f"{leg.name} plan artefact",
                "may carry test_table.json / test_plan.json after a reviewed plan",
                "present" if any(f in shape["files"] for f in _ALLOWED_PACKAGE_EXTRAS) else "absent",
            )
        # Formats offered by the surface match its declared table.
        declared = sorted(SURFACE_FORMATS.get(leg.surface, ()))
        report.add("live", f"{leg.name} formats offered", declared, sorted(leg.formats))

        sidecars = _load_leg_sidecars(leg)
        tests = _truth_tests(sidecars)
        totals = _truth_totals(sidecars, 0.0)
        report.add("live", f"{leg.name} outcome totals", ref_totals, totals)
        for base, expected in ref_tests.items():
            got = tests.get(base, {})
            report.add("live", f"{leg.name} {base} status", expected["status"], got.get("status"))
            report.add("live", f"{leg.name} {base} step count", expected["step_count"], got.get("step_count"))
            report.add("live", f"{leg.name} {base} step types", expected["step_types"], got.get("step_types"))
            report.add("live", f"{leg.name} {base} page url", expected["page_url"], got.get("page_url"))
        # Exit status: zero exactly when no test failed or errored.
        expected_zero = totals["failed"] == 0 and totals["errors"] == 0
        report.add("live", f"{leg.name} exit zero iff green", expected_zero, leg.exit_code == 0)
        extracted_by_leg[leg.name] = check_leg_s_formats(leg, report)

    # Criteria and run verdicts: every pair of legs, test by test.
    truth_by_leg = {leg.name: _truth_tests(_load_leg_sidecars(leg)) for leg in legs}
    for ref_leg, leg in combinations(legs, 2):
        ref_tests = truth_by_leg.get(ref_leg.name, {})
        got_tests = truth_by_leg.get(leg.name, {})
        label_prefix = f"{leg.name} " if ref_leg is reference else f"{leg.name} vs {ref_leg.name} "
        for base, expected in ref_tests.items():
            got = got_tests.get(base, {})
            report.add(
                "live",
                f"{label_prefix}{base} criterion",
                _normalised_criterion(str(expected.get("criterion") or "")),
                _normalised_criterion(str(got.get("criterion") or "")),
            )
            report.add("live", f"{label_prefix}{base} verdict", expected.get("verdict"), got.get("verdict"))

    # Cross-leg report parity: every format offered by more than one surface
    # must tell the same story (facts set S, not only the status table).
    all_formats = sorted({fmt for formats in extracted_by_leg.values() for fmt in formats})
    for fmt in all_formats:
        present = [leg for leg in legs if fmt in extracted_by_leg.get(leg.name, {})]
        if len(present) > 1:
            report.allowed(
                "live",
                f"format {fmt} offered by",
                "every surface that declares it",
                ", ".join(leg.name for leg in present),
            )
            for ref_leg, leg in combinations(present, 2):
                ref_data = extracted_by_leg[ref_leg.name][fmt]
                data = extracted_by_leg[leg.name][fmt]
                ref_truth = _truth_tests(_load_leg_sidecars(ref_leg))
                report.add(
                    "live",
                    f"{fmt} totals report facts ({leg.name} vs {ref_leg.name})",
                    _totals_subset(ref_data.get("totals")),
                    _totals_subset(data.get("totals")),
                )
                for base, expected in ref_truth.items():
                    ref_test = _lookup_format_test(fmt, ref_data, base, expected)
                    got_test = _lookup_format_test(fmt, data, base, expected)
                    report.add(
                        "live",
                        f"{fmt} {base} report facts ({leg.name} vs {ref_leg.name})",
                        _cross_format_view(fmt, ref_test),
                        _cross_format_view(fmt, got_test),
                    )
                if fmt == "jira":
                    report.add(
                        "live",
                        f"jira project key report facts ({leg.name} vs {ref_leg.name})",
                        ref_data.get("project_key", ""),
                        data.get("project_key", ""),
                    )
    # Also report formats that only one leg offers as documented coverage rows.
    for fmt in sorted({fmt for leg in legs for fmt in leg.formats}):
        present = [leg for leg in legs if fmt in leg.formats]
        if len(present) == 1:
            report.allowed(
                "live",
                f"format {fmt} offered by",
                "only the surfaces that declare it",
                present[0].name,
            )


def check_must_not(legs: list[LegResult], report: Report) -> None:
    """Section 4: what must NOT be identical (and CI must not auto-fix)."""
    action_yml = REPO_ROOT / "action.yml"
    entrypoint = REPO_ROOT / "action" / "entrypoint.sh"
    report.add("must-not", "CI adapt default is opt-in false", "false", _action_adapt_default(action_yml) or "missing")
    audit = _entrypoint_audit(entrypoint)
    report.add("must-not", "CI entrypoint adapt default false", "false", audit["default"] or "missing")
    report.add("must-not", "CI adapt.py never runs unguarded", 0, audit["unguarded"])

    ci_legs = [leg for leg in legs if leg.surface == "ci_action"]
    local_legs = [leg for leg in legs if leg.surface in ("streamlit", "cli_menu", "headless")]
    for leg in ci_legs:
        result_dir = leg.work_dir / "results"
        report.add("must-not", "CI default writes no adaptation.json", False, (result_dir / "adaptation.json").exists())
        report.add(
            "must-not",
            "CI default leaves package without adaptation.json",
            False,
            any(leg.package_dir.rglob("adaptation.json")) if leg.package_dir.is_dir() else False,
        )
        report.add("must-not", "CI writes the PR/MR comment report.md", True, (result_dir / "report.md").is_file())
        report.add(
            "must-not",
            "CI package has no incidental report_jira.md",
            False,
            (leg.package_dir / "report_jira.md").is_file(),
        )
    for leg in local_legs:
        report.add("must-not", f"{leg.name} writes no CI report.md", False, (leg.package_dir / "report.md").is_file())
    report.allowed(
        "must-not",
        "issue / comment artefacts",
        "CI: PR/MR comment + issue body",
        "local surfaces: Jira markdown + bug report",
    )
    report.allowed(
        "must-not",
        "plan-review artefacts",
        "menu and Streamlit can carry test_table.json / test_plan.json",
        "headless and CI generate from criteria without a review step",
    )


# ---------------------------------------------------------------------------
# Records, docs, BACKLOG
# ---------------------------------------------------------------------------


def build_live_record(
    *,
    run_id: str,
    date: str,
    base_commit: str,
    model_name: str,
    provider: str,
    model_info: dict[str, Any],
    wall_time_s: float,
    report: Report,
    legs: list[LegResult] | None = None,
) -> dict[str, Any]:
    failures = report.failures
    record: dict[str, Any] = {
        "run_id": run_id,
        "date": date,
        "base_commit": base_commit,
        "model": model_name,
        "provider": provider,
        "model_server": {
            "base_url": model_info.get("base_url", ""),
            "backend": model_info.get("backend", ""),
            "launcher": model_info.get("launcher", ""),
            "models": model_info.get("models", []),
        },
        "story": STORY,
        "criteria": list(CRITERIA),
        "wall_time_s": round(wall_time_s, 1),
        "rows": [row.as_dict() for row in report.rows],
        "summary": {
            "comparisons": len(report.rows),
            "unexpected_differences": len(failures),
            "allowed": sum(1 for r in report.rows if r.verdict == ALLOWED),
            "pending": sum(1 for r in report.rows if r.verdict == PENDING),
        },
    }
    if legs is not None:
        record["legs"] = [
            {
                "name": leg.name,
                "surface": leg.surface,
                "mode": leg.mode,
                "exit_code": leg.exit_code,
                "note": leg.note,
            }
            for leg in legs
        ]
    return record


def latest_gate_table(record: Mapping[str, Any]) -> str:
    """Markdown table for docs/parity.md 'Latest live gate'."""
    lines = [
        "| Field | Value |",
        "|---|---|",
        f"| Date (UTC) | {record.get('date', '')} |",
        f"| Run id | {record.get('run_id', '')} |",
        f"| Base commit | {str(record.get('base_commit', ''))[:12]} |",
        f"| Model / provider | {record.get('model', '')} / {record.get('provider', '')} |",
        f"| Backend / launcher | {record.get('model_server', {}).get('backend', '')} / {record.get('model_server', {}).get('launcher', '')} |",
        f"| Wall time | {record.get('wall_time_s', '')} s |",
        f"| Result | {record.get('summary', {}).get('unexpected_differences', '')} unexpected difference(s) of {record.get('summary', {}).get('comparisons', '')} comparisons |",
        f"| Rows record | `fixtures/parity/gates/{record.get('date', '')}-live.json` |",
    ]
    return "\n".join(lines)


def update_docs_latest_gate(docs_path: Path, record: Mapping[str, Any]) -> None:
    """Replace the block between the LATEST-LIVE-GATE markers, or append it."""
    table = latest_gate_table(record)
    start_marker = "<!-- LIVE-GATE:START -->"
    end_marker = "<!-- LIVE-GATE:END -->"
    text = docs_path.read_text(encoding="utf-8") if docs_path.is_file() else ""
    block = f"{start_marker}\n{table}\n{end_marker}"
    if start_marker in text and end_marker in text:
        before, rest = text.split(start_marker, 1)
        _, after = rest.split(end_marker, 1)
        docs_path.write_text(before + block + after, encoding="utf-8")
    else:
        suffix = "\n\n## Latest live gate\n\n" + block + "\n"
        docs_path.write_text(text.rstrip() + suffix, encoding="utf-8")


_BACKLOG_HEADER = "| ID | State | Area | One-line | Next step / link |\n|---|---|---|---|---|\n"


def _backlog_cell(value: object) -> str:
    """One table cell: collapse whitespace and escape pipes."""
    return " ".join(str(value).split()).replace("|", "\\|")


def _next_backlog_id(backlog_text: str) -> int:
    import re

    found = [int(m.group(1)) for m in re.finditer(r"\bB-(\d+)\b", backlog_text)]
    return (max(found) + 1) if found else 1


_BACKLOG_SUMMARY_PREFIX = "Live parity gate run "
_BACKLOG_SUMMARY_NEXT_STEP = "rerun after the differences are fixed; see docs/parity.md"


def _backlog_summary_row(report: Report, item_id: str, *, record_path: Path, date: str, run_id: str) -> str:
    """One summary row for a failing live-parity run; the DIFF rows stay in the record."""
    unexpected = len(report.failures)
    comparisons = len(report.rows)
    allowed = sum(1 for row in report.rows if row.verdict == ALLOWED)
    pending = sum(1 for row in report.rows if row.verdict == PENDING)
    noun = "difference" if unexpected == 1 else "differences"
    one_line = (
        f"Live parity gate run {run_id} ({date}): {unexpected} unexpected {noun} of "
        f"{comparisons} comparisons, {allowed} allowed, {pending} pending; full DIFF rows in "
        f"{record_path.as_posix()}"
    )
    return f"| {item_id} | open | parity | {_backlog_cell(one_line)} | {_backlog_cell(_BACKLOG_SUMMARY_NEXT_STEP)} |\n"


def _backlog_summary_indexes(lines: list[str]) -> list[int]:
    """Return indexes of live-parity summary rows (area parity + summary wording)."""
    indexes: list[int] = []
    for index, line in enumerate(lines):
        if not (line.startswith("| ") and line.endswith(" |")):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 5 and cells[2] == "parity" and cells[3].startswith(_BACKLOG_SUMMARY_PREFIX):
            indexes.append(index)
    return indexes


def open_backlog_items(report: Report, *, record_path: Path, date: str, run_id: str, backlog_path: Path) -> list[str]:
    """Record ONE open summary row for a failing live run; update an existing summary row."""
    if not report.failures:
        return []
    text = backlog_path.read_text(encoding="utf-8") if backlog_path.is_file() else ""
    lines = text.splitlines()
    summary_indexes = _backlog_summary_indexes(lines)
    if summary_indexes:
        update_index = summary_indexes[0]
        item_id = lines[update_index].strip("|").split("|")[0].strip()
        row = _backlog_summary_row(report, item_id, record_path=record_path, date=date, run_id=run_id)
        out: list[str] = []
        for index, line in enumerate(lines):
            if index == update_index:
                out.append(row.rstrip("\n"))
            elif index in summary_indexes:
                continue
            else:
                out.append(line)
        backlog_path.write_text("\n".join(out) + "\n", encoding="utf-8")
        return [item_id]
    item_id = f"B-{_next_backlog_id(text):03d}"
    row = _backlog_summary_row(report, item_id, record_path=record_path, date=date, run_id=run_id)
    if "| ID | State | Area | One-line | Next step / link |" in text:
        new_text = text.rstrip() + "\n" + row
    else:
        prefix = text.rstrip() + "\n\n" if text.strip() else "# Active backlog\n\n"
        new_text = prefix + _BACKLOG_HEADER + row
    backlog_path.write_text(new_text, encoding="utf-8")
    return [item_id]


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _git_base_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        return out.stdout.strip() or "unknown"
    except OSError, subprocess.SubprocessError:
        return "unknown"


def run_live(
    args: argparse.Namespace,
    *,
    runners: Mapping[str, Callable[[LiveContext], LegResult]] | None = None,
    model_probe: Callable[..., dict[str, Any]] | None = None,
    skeleton_factory: Callable[..., str] | None = None,
    mock_factory: Callable[..., Any] | None = None,
    gates_dir: Path | None = None,
    scratch_dir: Path | None = None,
    docs_path: Path | None = None,
    backlog_path: Path | None = None,
    open_backlog: bool = True,
    update_docs: bool = True,
) -> int:
    started = time.monotonic()
    now = datetime.now(UTC)
    date = now.strftime("%Y-%m-%d")
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    scratch_run = (scratch_dir or DEFAULT_SCRATCH_DIR) / run_id
    scratch_run.mkdir(parents=True, exist_ok=True)

    probe = model_probe or probe_model_server
    model_info = probe(args.model_url)
    models = list(model_info.get("models") or [])
    model_name = getattr(args, "model", "") or (models[0] if models else "")
    if not model_name:
        raise RuntimeError("No model name given and /v1/models listed none; pass --model.")
    print(
        f"model server: {model_info.get('base_url')} backend={model_info.get('backend')} "
        f"launcher={model_info.get('launcher')} model={model_name}"
    )

    story_file, conditions_file = write_fixed_inputs(scratch_run)
    gate_mock_factory = mock_factory or _start_mock_server
    legs: list[LegResult] = []
    with gate_mock_factory(port=free_port(), directory=args.mock_fixture) as server:
        site_url = f"{getattr(server, 'url', server)}/index.html"
        skeleton = (skeleton_factory or generate_fixed_skeleton)(
            provider=args.provider,
            model_name=model_name,
            model_url=model_info.get("base_url", args.model_url),
            site_url=site_url,
            scratch_run=scratch_run,
        )
        skeleton_file = scratch_run / "skeleton.py"
        skeleton_file.write_text(skeleton, encoding="utf-8")
        ctx = LiveContext(
            provider=args.provider,
            model_name=model_name,
            model_url=model_info.get("base_url", args.model_url),
            site_url=site_url,
            story_file=story_file,
            conditions_file=conditions_file,
            skeleton_file=skeleton_file,
            scratch_run=scratch_run,
            run_id=run_id,
        )
        leg_runners = (
            dict(runners)
            if runners is not None
            else {
                "headless_flat": lambda c: run_headless_leg(c, name="headless_flat", pom=False),
                "headless_pom": lambda c: run_headless_leg(c, name="headless_pom", pom=True),
                "streamlit": run_streamlit_leg,
                "menu": run_menu_leg,
                "ci_action": run_ci_leg,
            }
        )
        for name, runner in leg_runners.items():
            leg = runner(ctx)
            if leg.name != name:
                leg.name = name
            legs.append(leg)

    report = Report()
    compare_legs(legs, report)
    check_must_not(legs, report)
    wall = time.monotonic() - started
    failures = report.failures
    record = build_live_record(
        run_id=run_id,
        date=date,
        base_commit=_git_base_commit(),
        model_name=model_name,
        provider=args.provider,
        model_info=model_info,
        wall_time_s=wall,
        report=report,
        legs=legs,
    )
    gates = gates_dir or DEFAULT_GATES_DIR
    gates.mkdir(parents=True, exist_ok=True)
    record_path = gates / f"{date}-live.json"
    record_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    (scratch_run / "live.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    if update_docs:
        update_docs_latest_gate(docs_path or DEFAULT_PARITY_DOCS, record)
    if open_backlog and failures:
        ids = open_backlog_items(
            report,
            record_path=record_path,
            date=date,
            run_id=run_id,
            backlog_path=backlog_path or DEFAULT_BACKLOG,
        )
        print(f"opened BACKLOG item(s): {', '.join(ids)}")

    print(render_table(report.rows))
    allowed = sum(1 for r in report.rows if r.verdict == ALLOWED)
    pending = sum(1 for r in report.rows if r.verdict == PENDING)
    print(
        f"\n{len(report.rows)} comparisons, {len(failures)} unexpected difference(s), "
        f"{allowed} allowed, {pending} pending"
    )
    print(f"rows record: {record_path}")
    for row in failures:
        print(f"  DIFF  {row.axis}/{row.artefact}: expected {row.expected!r}, got {row.actual!r}")
    return 1 if failures else 0


def _start_mock_server(*, port: int, directory: Path) -> Any:
    from scripts.mock_server import MockServer

    return MockServer.start(port=port, directory=directory)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Live parity gate: one skeleton, every mode and surface.")
    parser.add_argument("--live", action="store_true", help="run the live leg (model + browser + CI action)")
    parser.add_argument("--model-url", default=DEFAULT_MODEL_URL, help="local model server base URL")
    parser.add_argument("--model", default="", help="model id (default: first id from /v1/models)")
    parser.add_argument("--provider", default=DEFAULT_PROVIDER, help="LLM provider name")
    parser.add_argument("--mock-fixture", default=str(DEFAULT_MOCK_FIXTURE), help="mock site directory")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.live:
        print("This is the live parity gate. Run: python scripts/parity_gate.py --live", file=sys.stderr)
        return 2
    return run_live(args)


if __name__ == "__main__":
    raise SystemExit(main())
