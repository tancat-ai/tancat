"""Generation parity across the five product surfaces.

This is the deterministic check behind the "Generation parity" section of
docs/parity.md. It runs one plain (unnumbered) story through:

- headless flat (``src.cli.headless`` / ``tancat run --no-pom``)
- headless POM (``tancat run --pom``)
- Streamlit service layer (``src.ui_pipeline`` + ``PipelineRunService``)
- CLI menu path (``src.cli.pipeline_runner``)
- CI action (``action/entrypoint.sh`` calling ``tancat run``)

The model is ``scripts/fake_llm.py`` with request recording. No GPU and no
real model are used. The test compares the ordered generation requests (model,
system/user messages, stream, temperature, max_tokens, chat_template_kwargs
and every other payload field) and the outputs: requirements rows, plan
projection, skeleton code and stable package facts.

By design, and therefore not a failure:
- Headless and CI skip the plan/table review; Streamlit auto-builds a test
  table on sign-off and the CLI menu can build one. This check runs the base
  no-table path. A confirmed table changes conditions to ``Txx`` rows
  (``src/test_table.py::table_to_conditions``) and adds ``TestTableExpander``
  requests; that is a separate UI/menu-only variant, not a five-way parity
  difference, so it is excluded here.
- POM only changes the later page-object layout/call shape, not the skeleton
  prompt or the skeleton. Flat test source is compared byte-for-byte; POM is
  compared on the shared requirements/plan/skeleton/package facts.
- Paths, run ids, timestamps, durations, progress text, response metadata and
  resolution-stage requests are noise.
- The Action has no criteria input (it passes only ``--story``), while the
  Streamlit/CLI raw-requirements path parses the plain story into a numbered
  acceptance-criteria block. The analyzer system prompt and every request
  field still match; the test asserts the exact input-shape difference in the
  analyzer user message. Skeleton requests and all outputs match exactly.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import src.cli.headless as headless
from scripts.fake_llm import FakeLLMServer
from scripts.mock_server import MockServer
from src.cli import pipeline_runner
from src.cli.session import Session
from src.llm_client import LLMClient
from src.spec_analyzer import SpecAnalyzer
from src.test_plan import build_story_ref
from src.ui_pipeline import (
    PipelineSessionState,
    build_test_plan,
    parse_requirements_text,
    run_pipeline,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MODEL_NAME = "fake-model"
PROVIDER = "openai-local"

# Plain, unnumbered, multi-concern story (> 200 chars): SpecAnalyzer must call
# the model rather than take its deterministic numbered-criteria path.
STORY = (
    "As a visitor, I want an account settings page that shows my display name and email address, "
    "lets me change my display name, and confirms the saved value is visible afterwards. "
    "The page should load from the home link, keep the settings form clearly labelled, and let me "
    "check the result on the same page."
)

MOCK_SITE_HTML = """<!doctype html>
<html>
<head><title>Account settings</title></head>
<body>
  <h1>Account settings</h1>
  <label for="displayName">Display name</label>
  <input id="displayName" name="displayName" value="Ada">
  <button id="saveBtn">First interactive element</button>
  <p id="result">Result visible</p>
  <a href="/index.html">Home</a>
</body>
</html>
"""

LEG_NAMES = ("headless_flat", "headless_pom", "streamlit", "cli_menu", "ci_action")
FLAT_LEGS = ("headless_flat", "streamlit", "cli_menu", "ci_action")


@dataclass(frozen=True)
class LegEvidence:
    """Generation-stage evidence captured from one surface leg."""

    name: str
    requests: list[dict[str, Any]]
    conditions: list[dict[str, Any]]
    plan: dict[str, Any]
    skeleton: str
    package_dir: Path


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


_ENV_KEYS = (
    "AITEST_ENFORCE_FREE_TIER",
    "AITEST_ENABLE_THINKING",
    "AITEST_LLM_TEMPERATURE",
    "AITEST_STORAGE_ROOT",
    "FLOW_MEMORY_ENABLED",
    "PIPELINE_DEBUG",
    "RAG_ENABLED",
    "TANCAT_ARTEFACTS_ROOT",
    "TANCAT_STORAGE_ROOT",
    "TANCAT_WORKSPACE",
)


@contextlib.contextmanager
def _leg_environment(leg_root: Path, *, workspace: str = "parity") -> Iterator[None]:
    """Isolate one leg's storage/env and restore the previous state afterwards."""
    from src import storage as storage_module
    from src.storage import init_storage

    previous_env = {name: os.environ.get(name) for name in _ENV_KEYS}
    previous_storage = storage_module._storage
    leg_root.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        {
            "AITEST_ENFORCE_FREE_TIER": "0",
            "AITEST_ENABLE_THINKING": "0",
            "AITEST_LLM_TEMPERATURE": "0.0",
            "AITEST_STORAGE_ROOT": str(leg_root),
            "FLOW_MEMORY_ENABLED": "0",
            "PIPELINE_DEBUG": "0",
            "RAG_ENABLED": "0",
            "TANCAT_ARTEFACTS_ROOT": str(leg_root),
            "TANCAT_STORAGE_ROOT": str(leg_root),
            "TANCAT_WORKSPACE": workspace,
        }
    )
    try:
        init_storage(root=leg_root, workspace=workspace)
        yield
    finally:
        storage_module._storage = previous_storage
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _condition_rows(conditions: list[Any]) -> list[dict[str, Any]]:
    return [condition.to_dict() if hasattr(condition, "to_dict") else dict(condition) for condition in conditions]


def _plan_projection_from_package(package_dir: Path) -> dict[str, Any]:
    plan_path = package_dir / "test_plan.json"
    if plan_path.is_file():
        data = json.loads(plan_path.read_text(encoding="utf-8"))
        return {"story_ref": data["story_ref"], "conditions": data["conditions"]}
    raise AssertionError(f"missing test_plan.json in {package_dir}")


def _package_facts(package_dir: Path) -> dict[str, Any]:
    manifest = json.loads((package_dir / "package_manifest.json").read_text(encoding="utf-8"))
    coverage = json.loads((package_dir / "coverage_summary.json").read_text(encoding="utf-8"))
    test_files = sorted(package_dir.glob("test_*.py"))
    assert len(test_files) == 1, f"expected one test file in {package_dir}, got {test_files}"
    coverage_keys = (
        "journey_count",
        "page_count",
        "unresolved_placeholder_count",
        "unresolved_placeholders",
        "tests",
        "test_resolution_counts",
        "test_verification_verdicts",
    )
    coverage_facts = {key: coverage.get(key) for key in coverage_keys}
    # The verification receipt embeds the scan timestamp; timing is noise.
    for verdict in coverage_facts.get("test_verification_verdicts") or []:
        if isinstance(verdict, dict) and isinstance(verdict.get("checked"), str):
            verdict["checked"] = re.sub(r"timestamp=\d+(?:\.\d+)?", "timestamp=<noise>", verdict["checked"])
    test_source = test_files[0].read_text(encoding="utf-8")
    # The generated file header and trail timestamps are timing noise.
    test_source = re.sub(r"(?m)^Generated: .*$", "Generated: <noise>", test_source)
    test_source = re.sub(r"timestamp=\d+(?:\.\d+)?", "timestamp=<noise>", test_source)
    return {
        "manifest": {
            "source_story": manifest.get("source_story"),
            "starting_url": manifest.get("starting_url"),
            "additional_urls": manifest.get("additional_urls"),
            "provider": manifest.get("provider"),
            "model": manifest.get("model"),
            "generated_test_files": manifest.get("generated_test_files"),
        },
        "coverage": coverage_facts,
        "test_source": test_source,
    }


def _generation_requests(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only story->requirements->skeleton generation requests, in order.

    Preflight probes (``pong``), resolution calls and other non-generation
    calls are noise for this check and are dropped.
    """
    selected: list[dict[str, Any]] = []
    for request in requests:
        body = request.get("body")
        if not isinstance(body, dict):
            continue
        messages = body.get("messages")
        if not isinstance(messages, list):
            continue
        user_text = "\n".join(
            str(message.get("content", ""))
            for message in messages
            if isinstance(message, dict) and message.get("role") == "user"
        )
        if user_text.startswith("Analyze the following specification:"):
            stage = "analyzer"
        elif "Generate EXACTLY ONE pytest test function" in user_text:
            stage = "skeleton_fragment"
        elif "Generate EXACTLY" in user_text and "test functions. One per criterion" in user_text:
            stage = "skeleton_full"
        elif user_text.startswith("Condition: ["):
            stage = "table_row"
        else:
            continue
        selected.append({"stage": stage, "path": request.get("path"), "body": body})
    return selected


def _extract_analyzer_parts(request: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    body = request["body"]
    config = {key: value for key, value in body.items() if key != "messages"}
    messages = body["messages"]
    system_messages = [
        message if isinstance(message, dict) else {"content": str(message)}
        for message in messages
        if message.get("role") == "system"
    ]
    user_messages = [
        message if isinstance(message, dict) else {"content": str(message)}
        for message in messages
        if message.get("role") == "user"
    ]
    assert len(system_messages) == 1 and len(user_messages) == 1, (
        f"expected one system and one user message: {messages}"
    )
    return {"path": request["path"], **config}, system_messages + user_messages


def _run_headless_leg(
    leg_root: Path,
    site_url: str,
    fake_url: str,
    fake: FakeLLMServer,
    *,
    pom: bool,
    name: str,
) -> LegEvidence:
    with _leg_environment(leg_root / name):
        fake.clear_requests()
        captured: list[PipelineSessionState] = []
        original_session = PipelineSessionState

        def _capture_session(*args: Any, **kwargs: Any) -> PipelineSessionState:
            session = original_session(*args, **kwargs)
            captured.append(session)
            return session

        args = headless.build_parser().parse_args(
            [
                "--story",
                STORY,
                "--url",
                site_url,
                "--provider",
                PROVIDER,
                "--model",
                MODEL_NAME,
                "--llm-base-url",
                fake_url,
                "--storage-root",
                str(leg_root / name),
                "--workspace",
                "parity",
                "--consent-mode",
                "auto-dismiss",
                "--pom" if pom else "--no-pom",
                "--json",
            ]
        )
        with patch.object(headless, "PipelineSessionState", _capture_session):
            with contextlib.redirect_stdout(io.StringIO()):
                rc = headless.run(args)
        assert rc == 0, f"{name}: headless run failed with rc={rc}"
        assert captured, f"{name}: no pipeline session was captured"
        session = captured[-1]
        saved_path = str(session.get("pipeline_saved_path") or "")
        assert saved_path, f"{name}: no saved test path"
        package_dir = Path(saved_path).resolve().parent
        conditions = _condition_rows(session.get("pipeline_conditions") or [])
        return LegEvidence(
            name=name,
            requests=_generation_requests(fake.requests),
            conditions=conditions,
            plan=_plan_projection_from_package(package_dir),
            skeleton=str(session.get("pipeline_skeleton") or ""),
            package_dir=package_dir,
        )


def _run_streamlit_leg(
    leg_root: Path,
    site_url: str,
    fake_url: str,
    fake: FakeLLMServer,
) -> LegEvidence:
    from src.pipeline_run_service import PipelineRunService

    parsed_story, parsed_criteria = parse_requirements_text(STORY)
    assert parsed_story == STORY
    with _leg_environment(leg_root / "streamlit"):
        fake.clear_requests()
        with contextlib.redirect_stdout(io.StringIO()):
            plan = build_test_plan(
                user_story=parsed_story,
                criteria=parsed_criteria,
                provider=PROVIDER,
                provider_base_url=fake_url,
                model_name=MODEL_NAME,
            )
            session = PipelineSessionState()
            asyncio.run(
                run_pipeline(
                    user_story=parsed_story,
                    criteria=parsed_criteria,
                    provider=PROVIDER,
                    provider_base_url=fake_url,
                    model_name=MODEL_NAME,
                    target_urls=[site_url],
                    consent_mode="auto-dismiss",
                    reviewed_conditions=plan.conditions,
                    session=session,
                    pom_mode=False,
                )
            )
            saved_path = str(session.get("pipeline_saved_path") or "")
            assert saved_path, "streamlit: no saved test path"
            # The Streamlit service layer's run step (PipelineRunService) is
            # exercised too; the generation comparison stays on package facts.
            PipelineRunService().run_saved_test(saved_path, persist=False)
        package_dir = Path(saved_path).resolve().parent
        conditions = _condition_rows(session.get("pipeline_conditions") or plan.conditions)
        return LegEvidence(
            name="streamlit",
            requests=_generation_requests(fake.requests),
            conditions=conditions,
            plan={"story_ref": plan.story_ref, "conditions": _condition_rows(plan.conditions)},
            skeleton=str(session.get("pipeline_skeleton") or ""),
            package_dir=package_dir,
        )


def _run_menu_leg(
    leg_root: Path,
    site_url: str,
    fake_url: str,
    fake: FakeLLMServer,
) -> LegEvidence:
    with _leg_environment(leg_root / "cli_menu"):
        fake.clear_requests()
        session = Session(raw_requirements=STORY)
        session.provider = PROVIDER
        session.provider_base_url = fake_url
        session.model_name = MODEL_NAME
        session.starting_url = site_url
        session.additional_urls = ""
        session.consent_mode = "auto-dismiss"
        session.pom_mode = False
        session.jira_project_key = "TEST"

        async def _flow() -> None:
            await pipeline_runner.build_test_plan(session)
            assert session.plan_confirmed, "cli_menu: plan was not signed off"
            await pipeline_runner.run_pipeline(session)

        def _fake_read_optional(prompt: str, default: str = "") -> str:
            return "Parity Tester" if "Tester" in prompt else ""

        with (
            patch.object(pipeline_runner, "print_menu", return_value=1),
            patch.object(pipeline_runner, "read_optional", side_effect=_fake_read_optional),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            asyncio.run(_flow())
        assert not session.pipeline_error, f"cli_menu: pipeline error: {session.pipeline_error}"
        saved_path = str(session.pipeline_saved_path or "")
        assert saved_path, "cli_menu: no saved test path"
        assert session.test_plan is not None
        package_dir = Path(saved_path).resolve().parent
        conditions = _condition_rows(session.test_plan.conditions)
        return LegEvidence(
            name="cli_menu",
            requests=_generation_requests(fake.requests),
            conditions=conditions,
            plan={
                "story_ref": session.test_plan.story_ref,
                "conditions": _condition_rows(session.test_plan.conditions),
            },
            skeleton=str(session.pipeline_skeleton or ""),
            package_dir=package_dir,
        )


_CI_CAPTURE_RUNNER = """\
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path({repo_root!r})
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import src.cli.headless as headless  # noqa: E402
from src.cli.main import main as cli_main  # noqa: E402


def main() -> int:
    sessions = []
    original = headless.PipelineSessionState

    def capture(*args, **kwargs):
        session = original(*args, **kwargs)
        sessions.append(session)
        return session

    headless.PipelineSessionState = capture
    rc = cli_main(sys.argv[1:])
    out_path = os.environ.get("PARITY_CAPTURE_FILE", "")
    if out_path:
        payload = {{}}
        if sessions:
            session = sessions[-1]
            conditions = []
            for condition in session.get("pipeline_conditions") or []:
                conditions.append(condition.to_dict() if hasattr(condition, "to_dict") else condition)
            payload = {{
                "conditions": conditions,
                "skeleton": session.get("pipeline_skeleton") or "",
                "saved_path": session.get("pipeline_saved_path") or "",
            }}
        Path(out_path).write_text(json.dumps(payload), encoding="utf-8")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
"""


def _ci_runner_env(workspace: Path, site_url: str, fake_url: str, capture_file: Path, shim_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    for name in _ENV_KEYS:
        env.pop(name, None)
    env.update(
        {
            "GITHUB_WORKSPACE": workspace.as_posix(),
            "INPUT_MODE": "generate-only",
            "INPUT_STORY": STORY,
            "INPUT_URL": site_url,
            "INPUT_WORKSPACE": "parity-ci",
            "INPUT_PROVIDER": PROVIDER,
            "INPUT_MODEL": MODEL_NAME,
            "INPUT_LLM-BASE-URL": fake_url,
            "INPUT_POM": "false",
            "INPUT_SELF-TEST": "false",
            "AITEST_ENFORCE_FREE_TIER": "0",
            "AITEST_ENABLE_THINKING": "0",
            "AITEST_LLM_TEMPERATURE": "0.0",
            "FLOW_MEMORY_ENABLED": "0",
            "PIPELINE_DEBUG": "0",
            "RAG_ENABLED": "0",
            "PARITY_CAPTURE_FILE": str(capture_file),
            "PYTHONPATH": str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", ""),
        }
    )
    venv_bin = str(Path(sys.executable).parent)
    env["PATH"] = str(shim_dir) + os.pathsep + venv_bin + os.pathsep + env.get("PATH", "")
    return env


def _run_ci_action_leg(
    leg_root: Path,
    site_url: str,
    fake_url: str,
    fake: FakeLLMServer,
) -> LegEvidence:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("CI action leg needs bash; bash is not available on this machine")
    assert bash is not None
    leg_dir = leg_root / "ci_action"
    workspace = leg_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    shim_dir = leg_dir / "bin"
    shim_dir.mkdir(parents=True, exist_ok=True)
    capture_file = leg_dir / "capture.json"
    runner_path = leg_dir / "capture_runner.py"
    runner_path.write_text(_CI_CAPTURE_RUNNER.format(repo_root=str(REPO_ROOT)), encoding="utf-8")
    shim = shim_dir / "tancat"
    shim.write_text(
        f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "{runner_path.as_posix()}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)

    env = _ci_runner_env(workspace, site_url, fake_url, capture_file, shim_dir)
    fake.clear_requests()
    completed = subprocess.run(
        [bash, str(REPO_ROOT / "action" / "entrypoint.sh")],
        cwd=str(workspace),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=180,
    )
    generate_err = workspace / "parity-ci" / "results" / "generate.err"
    generate_err_text = (
        generate_err.read_text(encoding="utf-8", errors="replace")[-4000:] if generate_err.is_file() else "(missing)"
    )
    assert completed.returncode == 0, (
        f"ci_action: entrypoint exited {completed.returncode}\n"
        f"stdout:\n{completed.stdout[-2000:]}\n"
        f"stderr:\n{completed.stderr[-2000:]}\n"
        f"generate.err:\n{generate_err_text}"
    )
    assert capture_file.is_file(), "ci_action: the tancat shim did not capture the pipeline session"
    captured = json.loads(capture_file.read_text(encoding="utf-8"))
    saved_path = str(captured.get("saved_path") or "")
    assert saved_path, "ci_action: no saved test path"
    package_dir = Path(saved_path).resolve().parent
    conditions = [dict(row) for row in (captured.get("conditions") or [])]
    return LegEvidence(
        name="ci_action",
        requests=_generation_requests(fake.requests),
        conditions=conditions,
        plan=_plan_projection_from_package(package_dir),
        skeleton=str(captured.get("skeleton") or ""),
        package_dir=package_dir,
    )


def test_generation_pipeline_parity_across_five_surfaces(tmp_path: Path) -> None:
    """Story -> requirements -> skeleton requests and outputs agree across all five legs."""
    site_dir = tmp_path / "mock_site"
    site_dir.mkdir()
    (site_dir / "index.html").write_text(MOCK_SITE_HTML, encoding="utf-8")
    site_port = _free_port()
    site_url = f"http://localhost:{site_port}/index.html"

    leg_root = tmp_path / "legs"
    with (
        MockServer.start(port=site_port, directory=str(site_dir)),
        FakeLLMServer(record_requests=True) as fake,
    ):
        evidence: dict[str, LegEvidence] = {}
        evidence["headless_flat"] = _run_headless_leg(
            leg_root, site_url, fake.url, fake, pom=False, name="headless_flat"
        )
        evidence["headless_pom"] = _run_headless_leg(leg_root, site_url, fake.url, fake, pom=True, name="headless_pom")
        evidence["streamlit"] = _run_streamlit_leg(leg_root, site_url, fake.url, fake)
        evidence["cli_menu"] = _run_menu_leg(leg_root, site_url, fake.url, fake)
        evidence["ci_action"] = _run_ci_action_leg(leg_root, site_url, fake.url, fake)

    # --- model request comparison -----------------------------------------
    req_trace = {name: evidence[name].requests for name in LEG_NAMES}
    for name in LEG_NAMES:
        stages = [entry["stage"] for entry in req_trace[name]]
        assert stages == ["analyzer", "skeleton_fragment", "skeleton_fragment", "skeleton_fragment"], (
            f"{name}: unexpected generation request order {stages}"
        )

    analyzer_configs: dict[str, dict[str, Any]] = {}
    analyzer_messages: dict[str, list[dict[str, str]]] = {}
    for name in LEG_NAMES:
        analyzer = req_trace[name][0]
        config, messages = _extract_analyzer_parts(analyzer)
        analyzer_configs[name] = config
        analyzer_messages[name] = messages

    assert len({json.dumps(config, sort_keys=True) for config in analyzer_configs.values()}) == 1, (
        f"analyzer request fields differ across surfaces: {analyzer_configs}"
    )
    assert len({json.dumps(messages, sort_keys=True) for messages in analyzer_messages.values()}) == 2, (
        "expected exactly the documented input-shape split in analyzer user messages"
    )
    for name in LEG_NAMES:
        system = analyzer_messages[name][0]["content"]
        user = analyzer_messages[name][1]["content"]
        assert system == SpecAnalyzer.SYSTEM_PROMPT
        if name in ("headless_flat", "headless_pom", "ci_action"):
            assert user == (
                f"Analyze the following specification:\n\nUser Story:\n{STORY}\n\nAcceptance Criteria:\n"
            ), f"{name}: analyzer user message changed"
        else:
            assert user == (
                f"Analyze the following specification:\n\nUser Story:\n{STORY}\n\nAcceptance Criteria:\n1. {STORY}"
            ), f"{name}: analyzer user message changed"

    skeleton_traces = {
        name: [entry for entry in req_trace[name] if entry["stage"] == "skeleton_fragment"] for name in LEG_NAMES
    }
    skeleton_trace_ref = skeleton_traces["headless_flat"]
    assert len(skeleton_trace_ref) == 3
    for name in LEG_NAMES:
        assert skeleton_traces[name] == skeleton_trace_ref, (
            f"{name}: skeleton generation request trace differs from headless_flat"
        )
    for entry in skeleton_trace_ref:
        body = entry["body"]
        messages = body["messages"]
        assert messages[0]["role"] == "system"
        assert messages[0]["content"] == LLMClient.DEFAULT_SYSTEM_INSTRUCTION
        assert messages[1]["role"] == "user"
        assert body["model"] == MODEL_NAME
        assert body["stream"] is False
        assert body["temperature"] == 0.0
        assert body["max_tokens"]
        assert body["chat_template_kwargs"] == {"enable_thinking": False}

    # --- output comparison ------------------------------------------------
    rows = {name: evidence[name].conditions for name in LEG_NAMES}
    assert len({json.dumps(value, sort_keys=True) for value in rows.values()}) == 1, (
        f"requirements rows differ across surfaces: {rows}"
    )
    plans = {name: evidence[name].plan for name in LEG_NAMES}
    assert len({json.dumps(value, sort_keys=True) for value in plans.values()}) == 1, (
        f"plan projection differs across surfaces: {plans}"
    )
    assert all(plan["story_ref"] == build_story_ref(STORY) for plan in plans.values())
    assert plans["headless_flat"]["conditions"] == rows["headless_flat"]
    assert all(entry["conditions"] == rows["headless_flat"] for entry in plans.values())

    skeletons = {name: evidence[name].skeleton for name in LEG_NAMES}
    assert all(skeleton for skeleton in skeletons.values()), f"empty skeleton captured: {skeletons}"
    assert len(set(skeletons.values())) == 1, "skeleton code differs across surfaces"

    package_facts = {name: _package_facts(evidence[name].package_dir) for name in LEG_NAMES}
    shared_facts = {
        name: {
            "manifest": facts["manifest"],
            "coverage": facts["coverage"],
        }
        for name, facts in package_facts.items()
    }
    assert len({json.dumps(value, sort_keys=True) for value in shared_facts.values()}) == 1, (
        f"stable package facts differ across surfaces: {shared_facts}"
    )
    flat_sources = {name: package_facts[name]["test_source"] for name in FLAT_LEGS}
    assert len(set(flat_sources.values())) == 1, "flat generated test source differs across surfaces"
    assert package_facts["headless_flat"]["test_source"]
    pom_source = package_facts["headless_pom"]["test_source"]
    assert "from pages." in pom_source, "POM leg did not emit a page-object import"
    assert "from pages." not in flat_sources["headless_flat"], "flat leg unexpectedly emitted POM imports"
    for name in LEG_NAMES:
        assert (evidence[name].package_dir / "package_manifest.json").is_file()
