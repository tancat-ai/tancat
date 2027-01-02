"""t-1973: the live parity gate script, unit-tested with mocks (no model, no browser).

Part A (offline) planted-diff tests live in tests/test_parity_check.py. These
cover the live gate's plumbing: one fixed skeleton handed to every leg, each
leg calling the service functions the brief names, comparison rows produced,
the live record written, docs table updated, and a DIFF opening a BACKLOG item.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
GATE_SCRIPT = PROJECT_ROOT / "scripts" / "parity_gate.py"
FIXTURE_RUN_ROOT = PROJECT_ROOT / "fixtures" / "parity" / "run"
FIXTURE_RUN = FIXTURE_RUN_ROOT / "runs" / "20261216-133759-generate"


@pytest.fixture(autouse=True)
def _restore_env() -> Any:
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


def _load_gate() -> Any:
    spec = importlib.util.spec_from_file_location("parity_gate", GATE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


def _load_check() -> Any:
    spec = importlib.util.spec_from_file_location(
        "parity_check_for_gate_test", PROJECT_ROOT / "scripts" / "parity_check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


def _ctx(tmp_path: Path, gate: Any) -> Any:
    scratch_run = tmp_path / "scratch_run"
    scratch_run.mkdir(parents=True, exist_ok=True)
    story = scratch_run / "story.md"
    story.write_text(gate.STORY, encoding="utf-8")
    conditions = scratch_run / "conditions.json"
    conditions.write_text(
        json.dumps([{"id": "TC-001", "text": "c", "expected": "Meets acceptance criteria."}]), encoding="utf-8"
    )
    skeleton = scratch_run / "skeleton.py"
    skeleton.write_text(gate.STORY + "\ndef test_tc01_01_x(page):\n    pass\n", encoding="utf-8")
    return gate.LiveContext(
        provider="openai-local",
        model_name="fake-model",
        model_url="http://127.0.0.1:9999/v1",
        site_url="http://localhost:9999/index.html",
        story_file=story,
        conditions_file=conditions,
        skeleton_file=skeleton,
        scratch_run=scratch_run,
        run_id="test-run",
    )


def _make_package(tmp_path: Path, name: str = "package") -> tuple[Path, Path]:
    package = tmp_path / "parity" / "runs" / "r1" / name
    package.mkdir(parents=True)
    (package / "test_a.py").write_text("def test_a(page):\n    pass\n", encoding="utf-8")
    (package / "report_local.md").write_text("# report\n", encoding="utf-8")
    evidence = package.parent / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    return package, evidence


# ---------------------------------------------------------------------------
# Leg runners call what the brief names
# ---------------------------------------------------------------------------


def test_headless_leg_calls_run_and_run_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    ctx = _ctx(tmp_path, gate)
    package, _ = _make_package(tmp_path)
    calls: dict[str, Any] = {}

    def fake_run(args: Any) -> int:
        calls["args"] = args
        print(json.dumps({"package": str(package / "test_a.py"), "ok": True}))
        return 0

    def fake_run_tests(args: Any) -> int:
        calls["run_tests"] = args
        return 1

    monkeypatch.setattr("src.cli.headless.run", fake_run)
    monkeypatch.setattr("src.cli.run_tests.run", fake_run_tests)
    leg = gate.run_headless_leg(ctx, name="headless_flat", pom=False)
    assert calls["args"].skeleton_file == str(ctx.skeleton_file)
    assert calls["args"].conditions_file == str(ctx.conditions_file)
    assert calls["args"].pom is False
    assert calls["run_tests"].package == str(package)
    assert leg.exit_code == 1
    assert leg.package_dir == package
    assert leg.formats["markdown"] == package / "report_local.md"


def test_streamlit_leg_calls_service_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    ctx = _ctx(tmp_path, gate)
    package, _ = _make_package(tmp_path)
    calls: dict[str, Any] = {}

    async def fake_run_pipeline(**kwargs: Any) -> None:
        calls["pipeline"] = kwargs
        session = kwargs["session"]
        session.set("pipeline_saved_path", str(package / "test_a.py"))
        session.set("pipeline_criteria", "1. c")
        session.set("pipeline_results", "def test_a(page): pass")

    class FakeService:
        def run_saved_test(self, path: str) -> Any:
            calls["run_saved"] = path
            return SimpleNamespace(run_result=object(), return_code=1)

    def fake_store(session: Any, **kwargs: Any) -> None:
        calls["store"] = kwargs

    monkeypatch.setattr("src.ui_pipeline.run_pipeline", fake_run_pipeline)
    monkeypatch.setattr("src.pipeline_run_service.PipelineRunService", FakeService)
    monkeypatch.setattr("src.ui.shared.store_run_report_in_session", fake_store)
    monkeypatch.setattr(gate, "export_gate_formats", lambda evidence, out: {})
    leg = gate.run_streamlit_leg(ctx)
    assert calls["pipeline"]["prebuilt_skeleton"] == ctx.skeleton_file.read_text(encoding="utf-8")
    assert len(calls["pipeline"]["reviewed_conditions"]) == 3
    assert calls["run_saved"] == str(package / "test_a.py")
    assert calls["store"]["saved_path"] == str(package / "test_a.py")
    assert leg.exit_code == 1
    assert leg.surface == "streamlit"


def test_menu_leg_calls_menu_wrappers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    ctx = _ctx(tmp_path, gate)
    package, _ = _make_package(tmp_path)
    calls: dict[str, Any] = {}

    async def fake_menu_pipeline(session: Any, *, prebuilt_skeleton: str | None = None) -> None:
        calls["skeleton"] = prebuilt_skeleton
        calls["confirmed"] = session.plan_confirmed
        calls["conditions"] = list(session.pipeline_conditions)
        session.pipeline_saved_path = str(package / "test_a.py")
        session.pipeline_run_return_code = 1

    def fake_run_tests(session: Any, rerun_failed: bool = False) -> None:
        calls["run_tests"] = True

    def fake_reports(session: Any) -> None:
        calls["reports"] = True
        (package / "report_evidence.csv").write_text("test_name\n", encoding="utf-8")

    monkeypatch.setattr("src.cli.pipeline_runner.run_pipeline", fake_menu_pipeline)
    monkeypatch.setattr("src.cli.pipeline_runner.run_generated_tests", fake_run_tests)
    monkeypatch.setattr("src.cli.pipeline_runner.generate_reports", fake_reports)
    leg = gate.run_menu_leg(ctx)
    assert calls["skeleton"] == ctx.skeleton_file.read_text(encoding="utf-8")
    assert calls["confirmed"] is True
    assert len(calls["conditions"]) == 3
    assert calls["run_tests"] and calls["reports"]
    assert leg.exit_code == 1
    assert "csv" in leg.formats


def test_ci_leg_runs_entrypoint_with_inputs_and_parity_seam(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    ctx = _ctx(tmp_path, gate)
    calls: dict[str, Any] = {}

    def fake_subprocess_run(cmd: list[str], **kwargs: Any) -> Any:
        calls["cmd"] = cmd
        env = kwargs["env"]
        calls["env"] = env
        ws = Path(env["GITHUB_WORKSPACE"]) / env["INPUT_WORKSPACE"]
        result = ws / "results"
        result.mkdir(parents=True, exist_ok=True)
        for name in ("report.md", "report.json", "report.html"):
            (result / name).write_text("x", encoding="utf-8")
        run_dir = ws / "runs" / "ci-run"
        package = run_dir / "package"
        package.mkdir(parents=True)
        (run_dir / "run.json").write_text(
            json.dumps(
                {
                    "run_id": "ci-run",
                    "kind": "run",
                    "workspace": ".ai-test-workspace/parity-gate-parity-test",
                }
            ),
            encoding="utf-8",
        )
        (package / "test_a.py").write_text("def test_a(page): pass\n", encoding="utf-8")
        (package / "report_local.md").write_text("# report\n", encoding="utf-8")
        evidence = run_dir / "evidence"
        evidence.mkdir()
        (evidence / "test_a.evidence.json").write_text(
            json.dumps({"schema_version": "1.0", "test": {"name": "test_a", "status": "passed"}, "steps": []}),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=1, stdout="out", stderr="err")

    git_root = tmp_path / "Git"
    (git_root / "bin").mkdir(parents=True)
    (git_root / "usr" / "bin").mkdir(parents=True)
    fake_bash = git_root / "bin" / "bash.exe"
    fake_bash.write_text("", encoding="utf-8")
    monkeypatch.setenv("PARITY_BASH", str(fake_bash))
    monkeypatch.setattr(gate.subprocess, "run", fake_subprocess_run)
    leg = gate.run_ci_leg(ctx)
    env = calls["env"]
    assert calls["cmd"][0] == str(fake_bash)
    assert env["INPUT_MODE"] == "generate-and-run"
    assert env["GITHUB_WORKSPACE"] == gate.REPO_ROOT.resolve().as_posix()
    assert env["INPUT_STORY"] == ctx.story_file.resolve().as_posix()
    assert env["INPUT_ADAPT"] == "false"
    assert env["TANCAT_PARITY_SKELETON_FILE"] == ctx.skeleton_file.resolve().as_posix()
    assert env["TANCAT_PARITY_CONDITIONS_FILE"] == ctx.conditions_file.resolve().as_posix()
    assert str(git_root / "usr" / "bin") in env["PATH"]
    assert leg.exit_code == 1
    assert set(leg.formats) == {"markdown", "json", "html"}
    assert (leg.package_dir / "test_a.py").is_file()
    assert leg.package_dir == leg.work_dir / "runs" / "ci-run" / "package"
    assert leg.evidence_dir == leg.work_dir / "runs" / "ci-run" / "evidence"
    assert leg.evidence_dir.is_dir(), "copied CI evidence was not at the resolver path (d-0362)"
    assert (leg.evidence_dir / "test_a.evidence.json").is_file()
    assert not (PROJECT_ROOT / env["INPUT_WORKSPACE"]).exists(), "the ignored CI scratch workspace was left behind"


def test_ci_copied_nested_workspace_evidence_loads_and_facts_compare(tmp_path: Path) -> None:
    """Copied CI run: nested workspace in run.json, sidecars in the sibling evidence/."""
    gate = _load_gate()
    run_dir = tmp_path / "scratch" / "20270102T112636Z" / "legs" / "ci_action" / "runs" / "20270102-113128-generate"
    package = run_dir / "package"
    evidence = run_dir / "evidence"
    package.mkdir(parents=True)
    evidence.mkdir(parents=True)
    (package / "test_a.py").write_text("def test_a(page):\n    pass\n", encoding="utf-8")
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "run_id": "20270102-113128-generate",
                "kind": "generate",
                "workspace": ".ai-test-workspace/parity-gate-20270102T112636Z",
                "state_root": str(tmp_path / "repo"),
                "outcome": {"duration_s": 25.22},
            }
        ),
        encoding="utf-8",
    )
    sidecar = {
        "schema_version": "1.0",
        "test": {
            "name": "test_a[chromium]",
            "condition_ref": "TC-01",
            "story_ref": "S01",
            "status": "passed",
            "duration_s": 1.5,
            "criterion": "Open the Products page.",
            "verification": {"label": "verified by element"},
            "verdict": {"status": "passed", "label": "passed"},
        },
        "page": {"url": "http://localhost:62624/index.html"},
        "steps": [{"type": "navigate"}, {"type": "assertion"}],
    }
    (evidence / "test_a[chromium].evidence.json").write_text(json.dumps(sidecar), encoding="utf-8")
    report_json = package / "report.json"
    report_json.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "run_id": "20270102-113128-generate",
                "summary": {
                    "total": 1,
                    "passed": 1,
                    "failed": 0,
                    "skipped": 0,
                    "errors": 0,
                    "partial_pass": 0,
                    "duration_s": 25.22,
                },
                "coverage": [
                    {
                        "test_id": "test_a",
                        "criterion": "Open the Products page.",
                        "story_ref": "S01",
                        "condition_ref": "TC-01",
                        "test_file": "test_a.py",
                        "status": "passed",
                        "duration_s": 1.5,
                        "skip_reason": "",
                        "failure_note": "",
                        "verdict": "passed",
                        "verification": {"label": "verified by element"},
                        "page_url": "http://localhost:62624/index.html",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    resolved = gate._evidence_dir(package)
    assert resolved == evidence
    leg = gate.LegResult(
        name="ci_action",
        surface="ci_action",
        mode="flat",
        work_dir=run_dir.parent.parent.parent,
        package_dir=package,
        evidence_dir=resolved,
        formats={"json": report_json},
        exit_code=0,
    )
    sidecars = gate._load_leg_sidecars(leg)
    assert len(sidecars) == 1
    assert sidecars[0]["test"]["criterion"] == "Open the Products page."
    report = gate.Report()
    extracted = gate.check_leg_s_formats(leg, report)
    assert not report.failures, report.failures
    assert "ci_action evidence sidecars" not in {row.artefact for row in report.rows}
    facts = next(row for row in report.rows if row.artefact == "ci_action json test_a facts")
    assert facts.verdict == "ok"
    assert facts.expected == facts.actual
    assert extracted["json"]["tests"]["test_a"]["status"] == "passed"


def test_ci_bash_resolution_skips_windows_wsl_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    git_root = tmp_path / "Git"
    (git_root / "bin").mkdir(parents=True)
    (git_root / "usr" / "bin").mkdir(parents=True)
    fake_bash = git_root / "bin" / "bash.exe"
    fake_bash.write_text("", encoding="utf-8")
    monkeypatch.delenv("PARITY_BASH", raising=False)
    monkeypatch.setattr(gate, "_ci_bash_candidates", lambda: [fake_bash])
    monkeypatch.setattr(gate.shutil, "which", lambda name: "C:/Windows/System32/bash.exe")
    assert gate._resolve_ci_bash() == fake_bash
    assert gate._git_usr_bin(fake_bash) == git_root / "usr" / "bin"

    # The WSL-stub refusal must be exercised on every OS, not skipped on Linux.
    monkeypatch.setattr(gate, "_ci_bash_candidates", lambda: [])
    monkeypatch.setattr(gate.os, "name", "nt")
    with pytest.raises(RuntimeError, match="Git Bash is required"):
        gate._resolve_ci_bash()


def test_menu_leg_saves_stdout_stderr_and_error_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gate = _load_gate()
    ctx = _ctx(tmp_path, gate)

    async def fake_menu_pipeline(session: Any, *, prebuilt_skeleton: str | None = None) -> None:
        print("menu stdout marker")
        print("menu stderr marker", file=sys.stderr)
        session.pipeline_error = "Could not use your model server at http://127.0.0.1:8080."
        session.pipeline_saved_path = ""

    monkeypatch.setattr("src.cli.pipeline_runner.run_pipeline", fake_menu_pipeline)
    monkeypatch.setattr("src.cli.pipeline_runner.run_generated_tests", lambda session, rerun_failed=False: None)
    monkeypatch.setattr("src.cli.pipeline_runner.generate_reports", lambda session: None)
    leg = gate.run_menu_leg(ctx)
    assert leg.note == "Could not use your model server at http://127.0.0.1:8080."
    assert "menu stdout marker" in (leg.work_dir / "menu.out").read_text(encoding="utf-8")
    assert "menu stderr marker" in (leg.work_dir / "menu.err").read_text(encoding="utf-8")


def test_live_record_includes_leg_notes(tmp_path: Path) -> None:
    gate = _load_gate()
    leg = gate.LegResult(
        name="menu",
        surface="cli_menu",
        mode="flat",
        work_dir=tmp_path,
        package_dir=tmp_path / "missing",
        evidence_dir=tmp_path / "missing-evidence",
        exit_code=1,
        note="Could not use your model server",
    )
    record = gate.build_live_record(
        run_id="r1",
        date="2027-01-01",
        base_commit="abc",
        model_name="m",
        provider="openai-local",
        model_info={"base_url": "http://127.0.0.1:9999", "backend": "llama.cpp", "launcher": "x", "models": ["m"]},
        wall_time_s=1.0,
        report=gate.Report(),
        legs=[leg],
    )
    assert record["legs"] == [
        {
            "name": "menu",
            "surface": "cli_menu",
            "mode": "flat",
            "exit_code": 1,
            "note": "Could not use your model server",
        }
    ]


def test_leg_run_duration_reads_outcome_duration(tmp_path: Path) -> None:
    gate = _load_gate()
    package = tmp_path / "runs" / "r1" / "package"
    package.mkdir(parents=True)
    (package.parent / "run.json").write_text(
        json.dumps({"run_id": "r1", "duration_s": 1.0, "outcome": {"duration_s": 12.34}}),
        encoding="utf-8",
    )
    leg = gate.LegResult(
        name="leg",
        surface="headless",
        mode="flat",
        work_dir=tmp_path,
        package_dir=package,
        evidence_dir=package.parent / "evidence",
    )
    assert gate._leg_run_duration(leg) == 12.34


def test_timing_rows_are_allowed_not_differences(tmp_path: Path) -> None:
    gate = _load_gate()
    check = _load_check()
    ctx = _ctx(tmp_path, gate)
    leg = _fake_leg(gate, check, "headless_flat", "headless", "flat", ctx)
    report = gate.Report()
    gate.check_leg_s_formats(leg, report)
    timing_rows = [r for r in report.rows if "duration" in r.artefact or "suite time" in r.artefact]
    assert timing_rows
    assert all(r.verdict == "allowed" for r in timing_rows)
    assert not [r for r in report.failures if "duration" in r.artefact or "suite time" in r.artefact]


def test_csv_verdict_is_compared_to_run_level_verdict(tmp_path: Path) -> None:
    gate = _load_gate()
    package = tmp_path / "package"
    evidence = tmp_path / "evidence"
    package.mkdir()
    evidence.mkdir()
    sidecar = {
        "schema_version": "1.0",
        "test": {
            "name": "test_a",
            "condition_ref": "TC-01",
            "story_ref": "S01",
            "status": "passed",
            "duration_s": 1.0,
            "criterion": "Open the Products page.",
            "verification": {"label": "verified by element"},
            "verdict": {"status": "passed", "label": "passed"},
        },
        "steps": [],
    }
    sidecar_path = evidence / "test_a.evidence.json"
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")
    csv_path = package / "report_evidence.csv"
    csv_path.write_text(
        "test_name,test_id,test_file,status,duration_s,condition_ref,story_ref,step_count,step_types,criterion,reason,verdict,page_url,sidecar_path\n"
        "test_a,test_a,test_a.py,passed,1.0,TC-01,S01,0,,Open the Products page.,,passed,,../evidence/test_a.evidence.json\n",
        encoding="utf-8",
    )
    leg = gate.LegResult(
        name="streamlit",
        surface="streamlit",
        mode="flat",
        work_dir=tmp_path,
        package_dir=package,
        evidence_dir=evidence,
        formats={"csv": csv_path},
    )
    report = gate.Report()
    gate.check_leg_s_formats(leg, report)
    assert not report.failures, report.failures

    csv_path.write_text(
        csv_path.read_text(encoding="utf-8").replace(",passed,,../evidence", ",verified by element,,../evidence"),
        encoding="utf-8",
    )
    bad_report = gate.Report()
    gate.check_leg_s_formats(leg, bad_report)
    assert any("csv test_a facts" in r.artefact for r in bad_report.failures)


# ---------------------------------------------------------------------------
# run_live orchestration with injected legs
# ---------------------------------------------------------------------------


class _FakeServer:
    url = "http://localhost:9999"

    def __enter__(self) -> _FakeServer:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _fake_leg(gate: Any, check: Any, name: str, surface: str, mode: str, ctx: Any) -> Any:
    leg_dir = ctx.scratch_run / "legs" / name
    leg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURE_RUN, leg_dir / "run")
    package = leg_dir / "run" / "package"
    evidence = leg_dir / "run" / "evidence"
    if mode == "pom":
        (package / "pages").mkdir(exist_ok=True)
        (package / "pages" / "__init__.py").write_text("", encoding="utf-8")
    outputs = check.render_run_outputs(FIXTURE_RUN_ROOT, leg_dir / "rendered")
    keys: tuple[str, ...]
    if surface == "headless":
        keys = ("markdown", "json", "html", "jira")
    elif surface == "ci_action":
        keys = ("markdown", "json", "html")
        (leg_dir / "results").mkdir(parents=True, exist_ok=True)
        (leg_dir / "results" / "report.md").write_text("ci", encoding="utf-8")
    else:
        keys = ("markdown", "json", "html", "jira", "csv", "ndjson", "junit")
    return gate.LegResult(
        name=name,
        surface=surface,
        mode=mode,
        work_dir=leg_dir,
        package_dir=package,
        evidence_dir=evidence,
        formats={key: outputs[key] for key in keys},
        exit_code=1,
    )


def test_run_live_hands_one_skeleton_to_every_leg_and_records_rows(tmp_path: Path) -> None:
    gate = _load_gate()
    check = _load_check()
    seen: list[str] = []
    skeleton_text = "def test_tc01_01_products(page):\n    pass\n"

    def make_runner(name: str, surface: str, mode: str) -> Any:
        def runner(ctx: Any) -> Any:
            seen.append(name)
            assert ctx.skeleton_file.read_text(encoding="utf-8") == skeleton_text
            assert len(json.loads(ctx.conditions_file.read_text(encoding="utf-8"))) == 3
            assert gate.STORY in ctx.story_file.read_text(encoding="utf-8")
            return _fake_leg(gate, check, name, surface, mode, ctx)

        return runner

    def fake_probe(url: str, model: str = "") -> dict[str, Any]:
        return {"base_url": url, "backend": "llama.cpp", "launcher": "test-launcher", "models": ["fake-model"]}

    def fake_skeleton(**kwargs: Any) -> str:
        assert kwargs["model_name"] == "fake-model"
        return skeleton_text

    gates = tmp_path / "gates"
    scratch = tmp_path / "scratch"
    docs = tmp_path / "parity.md"
    docs.write_text("# Parity\n\n<!-- LIVE-GATE:START -->\nold\n<!-- LIVE-GATE:END -->\n", encoding="utf-8")
    backlog = tmp_path / "BACKLOG.md"
    args = gate.build_parser().parse_args(["--live"])
    runners = {
        "headless_flat": make_runner("headless_flat", "headless", "flat"),
        "headless_pom": make_runner("headless_pom", "headless", "pom"),
        "streamlit": make_runner("streamlit", "streamlit", "flat"),
        "menu": make_runner("menu", "cli_menu", "flat"),
        "ci_action": make_runner("ci_action", "ci_action", "flat"),
    }
    rc = gate.run_live(
        args,
        runners=runners,
        model_probe=fake_probe,
        skeleton_factory=fake_skeleton,
        mock_factory=lambda **kwargs: _FakeServer(),
        gates_dir=gates,
        scratch_dir=scratch,
        docs_path=docs,
        backlog_path=backlog,
        open_backlog=True,
    )
    assert rc == 0
    assert seen == ["headless_flat", "headless_pom", "streamlit", "menu", "ci_action"]
    records = list(gates.glob("*-live.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["model"] == "fake-model"
    assert record["provider"] == "openai-local"
    assert record["model_server"]["backend"] == "llama.cpp"
    assert record["model_server"]["launcher"] == "test-launcher"
    assert [leg["name"] for leg in record["legs"]] == [
        "headless_flat",
        "headless_pom",
        "streamlit",
        "menu",
        "ci_action",
    ]
    assert record["summary"]["unexpected_differences"] == 0
    axes = {row["axis"] for row in record["rows"]}
    assert {"live", "must-not"} <= axes
    assert any(r["artefact"] == "headless_flat formats offered" for r in record["rows"])
    assert "fake-model" in docs.read_text(encoding="utf-8")
    assert "old" not in docs.read_text(encoding="utf-8")
    assert not backlog.exists(), "a clean run must not open a BACKLOG item"


def test_a_diff_records_one_summary_backlog_row(tmp_path: Path) -> None:
    gate = _load_gate()
    report = gate.Report()
    report.add("live", "streamlit json total", 4, 3)
    report.add("live", "menu package", 1, 2)
    report.allowed("live", "example", "a", "b")
    report.pending("live", "gate numbers", "a", "b")
    record_path = tmp_path / "2026-12-16-live.json"
    backlog = tmp_path / "BACKLOG.md"
    backlog.write_text(
        "# Active backlog\n\n"
        "| ID | State | Area | One-line | Next step / link |\n"
        "|---|---|---|---|---|\n"
        "| B-113 | open | tests | old row | old link |\n",
        encoding="utf-8",
    )
    ids = gate.open_backlog_items(
        report, record_path=record_path, date="2026-12-16", run_id="run-1", backlog_path=backlog
    )
    assert ids == ["B-114"]
    text = backlog.read_text(encoding="utf-8")
    assert text.count("| B-114 | open | parity |") == 1
    assert (
        f"Live parity gate run run-1 (2026-12-16): 2 unexpected differences of 4 comparisons, "
        f"1 allowed, 1 pending; full DIFF rows in {record_path.as_posix()}"
    ) in text
    assert _BACKLOG_SUMMARY_NEXT_STEP_TEXT in text
    assert "Live parity gate DIFF" not in text
    assert "streamlit json total" not in text
    assert "menu package" not in text
    assert "| B-113 | open | tests | old row | old link |" in text


_BACKLOG_SUMMARY_NEXT_STEP_TEXT = "rerun after the differences are fixed; see docs/parity.md"


def test_existing_summary_row_is_updated_not_duplicated(tmp_path: Path) -> None:
    gate = _load_gate()
    report = gate.Report()
    report.add("live", "ci_action package", 1, 2)
    report.allowed("live", "example", "a", "b")
    report.pending("live", "gate numbers", "a", "b")
    record_path = tmp_path / "2027-01-01-live.json"
    backlog = tmp_path / "BACKLOG.md"
    backlog.write_text(
        "# Active backlog\n\n"
        "| ID | State | Area | One-line | Next step / link |\n"
        "|---|---|---|---|---|\n"
        "| B-113 | open | tests | old row | old link |\n"
        "| B-114 | open | parity | Live parity gate run run-1 (2026-12-16): 9 unexpected differences of 9 comparisons, 0 allowed, 0 pending; full DIFF rows in old/live.json | old link |\n",
        encoding="utf-8",
    )
    ids = gate.open_backlog_items(
        report, record_path=record_path, date="2027-01-01", run_id="run-2", backlog_path=backlog
    )
    assert ids == ["B-114"]
    text = backlog.read_text(encoding="utf-8")
    assert text.count("Live parity gate run ") == 1
    assert "| B-114 | open | parity |" in text
    assert (
        "Live parity gate run run-2 (2027-01-01): 1 unexpected difference of 3 comparisons, 1 allowed, 1 pending"
        in text
    )
    assert record_path.as_posix() in text
    assert "run-1" not in text
    assert "| B-115 |" not in text
    assert "| B-113 | open | tests | old row | old link |" in text


def test_latest_gate_table_replaces_the_marked_block(tmp_path: Path) -> None:
    gate = _load_gate()
    docs = tmp_path / "parity.md"
    docs.write_text("intro\n\n<!-- LIVE-GATE:START -->\nold\n<!-- LIVE-GATE:END -->\n\ntail\n", encoding="utf-8")
    record = {
        "run_id": "run-1",
        "date": "2026-12-16",
        "base_commit": "abcdef0123456789",
        "model": "m",
        "provider": "openai-local",
        "model_server": {"backend": "llama.cpp", "launcher": "launch_qwen3.8.ps1"},
        "wall_time_s": 12.5,
        "summary": {"comparisons": 3, "unexpected_differences": 0},
    }
    gate.update_docs_latest_gate(docs, record)
    gate.update_docs_latest_gate(docs, record)
    text = docs.read_text(encoding="utf-8")
    assert text.count("Latest live gate") <= 1
    assert text.count("<!-- LIVE-GATE:START -->") == 1
    assert "old" not in text
    assert "run-1" in text and "llama.cpp" in text
    assert text.startswith("intro") and "tail" in text


def test_without_live_flag_prints_the_command_and_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    gate = _load_gate()
    assert gate.main([]) == 2
    assert "scripts/parity_gate.py --live" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Product seam: one fixed skeleton reaches every surface
# ---------------------------------------------------------------------------


def test_headless_loads_the_parity_skeleton_and_conditions_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    import src.cli.headless as headless

    calls: dict[str, Any] = {}
    package = tmp_path / "pkg"
    package.mkdir()
    saved = package / "test_a.py"

    async def fake_pipeline(**kwargs: Any) -> None:
        calls.update(kwargs)
        session = kwargs["session"]
        saved.write_text("def test_a(page): pass\n", encoding="utf-8")
        session.set("pipeline_saved_path", str(saved))
        session.set("pipeline_results", "def test_a(page): pass\n")
        session.set("pipeline_criteria", "1. c")
        session.set("pipeline_conditions", ["1. c"])

    monkeypatch.setattr(headless, "_run_pipeline_async", fake_pipeline)
    monkeypatch.setattr(headless, "init_storage", lambda **kwargs: None)
    story = tmp_path / "story.md"
    story.write_text(gate_story(), encoding="utf-8")
    skeleton = tmp_path / "skeleton.py"
    skeleton.write_text("def test_tc01_01_x(page):\n    pass\n", encoding="utf-8")
    conditions = tmp_path / "conditions.json"
    conditions.write_text(
        json.dumps([{"id": "TC-001", "text": "c", "expected": "Meets acceptance criteria."}]), encoding="utf-8"
    )
    args = headless.build_parser().parse_args(
        [
            "--story",
            str(story),
            "--url",
            "http://localhost:8080",
            "--skeleton-file",
            str(skeleton),
            "--conditions-file",
            str(conditions),
        ]
    )
    monkeypatch.setenv("AITEST_SELF_TEST", "1")
    assert headless.run(args) == 0
    assert calls["prebuilt_skeleton"] == skeleton.read_text(encoding="utf-8")
    assert len(calls["reviewed_conditions"]) == 1
    assert calls["reviewed_conditions"][0].text == "c"


def gate_story() -> str:
    return "As a shopper, I want to see the product list."


def test_ui_pipeline_passes_the_prebuilt_skeleton_to_the_orchestrator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import src.ui_pipeline as ui_pipeline

    calls: dict[str, Any] = {}

    class FakeOrchestrator:
        last_result = None

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.last_result = None

        async def run_pipeline(self, **kwargs: Any) -> str:
            calls.update(kwargs)
            return "def test_a(page):\n    pass\n"

    monkeypatch.setattr(ui_pipeline, "LLMClient", lambda **kwargs: object())
    monkeypatch.setattr(ui_pipeline, "TestOrchestrator", FakeOrchestrator)
    session = ui_pipeline.PipelineSessionState()
    conditions = _fixed_conditions(ui_pipeline)
    asyncio.run(
        ui_pipeline.run_pipeline(
            user_story=gate_story(),
            criteria="1. c",
            provider="openai-local",
            provider_base_url="http://127.0.0.1:9999/v1",
            model_name="fake",
            target_urls=["http://localhost:9999/index.html"],
            consent_mode="auto-dismiss",
            reviewed_conditions=conditions,
            session=session,
            prebuilt_skeleton="def test_a(page):\n    pass\n",
        )
    )
    assert calls["prebuilt_skeleton"] == "def test_a(page):\n    pass\n"
    assert calls["reviewed_conditions"] == conditions


def _fixed_conditions(ui_pipeline: Any) -> list[Any]:
    from src.spec_analyzer import TestCondition

    return [
        TestCondition(
            id="TC-001",
            type="happy_path",
            text="c",
            expected="Meets acceptance criteria.",
            source="test",
        )
    ]


def test_run_live_returns_1_and_opens_backlog_when_a_cell_differs(tmp_path: Path) -> None:
    gate = _load_gate()
    check = _load_check()

    def fake_probe(url: str) -> dict[str, Any]:
        return {"base_url": url, "backend": "llama.cpp", "launcher": "test", "models": ["fake-model"]}

    def runner(ctx: Any) -> Any:
        leg = _fake_leg(gate, check, "headless_flat", "headless", "flat", ctx)
        leg.exit_code = 0  # planted DIFF: failed tests but exit 0
        return leg

    gates = tmp_path / "gates"
    docs = tmp_path / "parity.md"
    docs.write_text("# Parity\n\n<!-- LIVE-GATE:START -->\nx\n<!-- LIVE-GATE:END -->\n", encoding="utf-8")
    backlog = tmp_path / "BACKLOG.md"
    backlog.write_text(
        "# Active backlog\n\n"
        "| ID | State | Area | One-line | Next step / link |\n"
        "|---|---|---|---|---|\n"
        "| B-113 | open | tests | old row | old link |\n",
        encoding="utf-8",
    )
    rc = gate.run_live(
        gate.build_parser().parse_args(["--live"]),
        runners={"headless_flat": runner},
        model_probe=fake_probe,
        skeleton_factory=lambda **kwargs: "def test_tc01_01_x(page):\n    pass\n",
        mock_factory=lambda **kwargs: _FakeServer(),
        gates_dir=gates,
        scratch_dir=tmp_path / "scratch",
        docs_path=docs,
        backlog_path=backlog,
        open_backlog=True,
    )
    assert rc == 1
    record = json.loads(next(gates.glob("*-live.json")).read_text(encoding="utf-8"))
    assert record["summary"]["unexpected_differences"] >= 1
    text = backlog.read_text(encoding="utf-8")
    assert text.count("| B-114 | open | parity |") == 1
    assert "Live parity gate run " in text
    assert record["run_id"] in text
    assert "Live parity gate DIFF" not in text
    assert "headless_flat exit zero iff green" not in text
    assert record["summary"]["unexpected_differences"] >= 1


# ---------------------------------------------------------------------------
# Live comparison rows: package file set, verdicts/criteria, full report S
# ---------------------------------------------------------------------------


def _two_headless_legs(tmp_path: Path, gate: Any, check: Any, label: str = "pair") -> tuple[Any, Any]:
    ctx = _ctx(tmp_path / label, gate)
    ref = _fake_leg(gate, check, "leg_ref", "headless", "flat", ctx)
    other = _fake_leg(gate, check, "leg_other", "headless", "flat", ctx)
    return ref, other


def test_compare_legs_catches_extra_or_missing_package_file(tmp_path: Path) -> None:
    gate = _load_gate()
    check = _load_check()

    ref, other = _two_headless_legs(tmp_path, gate, check, "extra")
    (other.package_dir / "extra_notes.txt").write_text("planted", encoding="utf-8")
    report = gate.Report()
    gate.compare_legs([ref, other], report)
    assert any("package file set" in r.artefact for r in report.failures)

    ref2, other2 = _two_headless_legs(tmp_path, gate, check, "missing")
    (other2.package_dir / "coverage_summary.json").unlink()
    report2 = gate.Report()
    gate.compare_legs([ref2, other2], report2)
    failed = {r.artefact for r in report2.failures}
    assert any("package file set" in artefact for artefact in failed)
    assert "leg_other package file kinds missing" in failed


def test_compare_legs_catches_changed_verdict_or_criterion(tmp_path: Path) -> None:
    gate = _load_gate()
    check = _load_check()
    ref, other = _two_headless_legs(tmp_path, gate, check, "verdict")
    sidecar_path = next(p for p in other.evidence_dir.glob("*.json") if "test_tc01_01_" in p.name)
    data = json.loads(sidecar_path.read_text(encoding="utf-8"))
    data["test"]["criterion"] = "A changed criterion sentence"
    data["test"]["verification"]["label"] = "unverified"
    sidecar_path.write_text(json.dumps(data), encoding="utf-8")
    report = gate.Report()
    gate.compare_legs([ref, other], report)
    failed = {r.artefact for r in report.failures}
    assert "leg_other test_tc01_01_product_list_displayed criterion" in failed
    assert "leg_other test_tc01_01_product_list_displayed verdict" in failed


def test_compare_legs_catches_a_report_fact_missing_from_one_leg(tmp_path: Path) -> None:
    gate = _load_gate()
    check = _load_check()
    ref, other = _two_headless_legs(tmp_path, gate, check, "report")
    md_path = other.formats["markdown"]
    text = md_path.read_text(encoding="utf-8")
    stripped = "\n".join(line for line in text.splitlines() if "Skip reason:" not in line)
    md_path.write_text(stripped + "\n", encoding="utf-8")
    report = gate.Report()
    gate.compare_legs([ref, other], report)
    failed = {r.artefact for r in report.failures}
    assert "leg_other markdown test_tc01_02_add_blue_top_to_cart facts" in failed
    assert "markdown test_tc01_02_add_blue_top_to_cart report facts (leg_other vs leg_ref)" in failed

    ref2, other2 = _two_headless_legs(tmp_path, gate, check, "report-json")
    json_path = other2.formats["json"]
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    payload["coverage"][0]["test_name"] = ""
    payload["coverage"][0]["criterion"] = ""
    json_path.write_text(json.dumps(payload), encoding="utf-8")
    report2 = gate.Report()
    gate.compare_legs([ref2, other2], report2)
    failed2 = {r.artefact for r in report2.failures}
    assert "leg_other json test_tc01_01_product_list_displayed facts" in failed2
    assert "json test_tc01_01_product_list_displayed report facts (leg_other vs leg_ref)" in failed2


# ---------------------------------------------------------------------------
# d-0367: one leg's env and storage must not leak into later tests/roots
# ---------------------------------------------------------------------------


def test_a_leg_env_restores_previous_env_values_including_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _load_gate()
    from src.storage import get_storage, init_storage, reset_storage

    reset_storage()
    prior = init_storage(root=tmp_path / "old-root", workspace="old-ws")
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(tmp_path / "old-root"))
    monkeypatch.delenv("TANCAT_WORKSPACE", raising=False)

    leg_root = tmp_path / "leg"
    with gate._set_leg_env(leg_root):
        assert os.environ["AITEST_ENFORCE_FREE_TIER"] == "0"
        assert os.environ["AITEST_STORAGE_ROOT"] == str(leg_root)
        assert os.environ["TANCAT_WORKSPACE"] == "parity"
        assert get_storage().workspace == "parity"
        assert get_storage().root == leg_root

    assert os.environ["AITEST_ENFORCE_FREE_TIER"] == "1"
    assert os.environ["AITEST_STORAGE_ROOT"] == str(tmp_path / "old-root")
    assert "TANCAT_WORKSPACE" not in os.environ
    assert get_storage() is prior
    assert get_storage().workspace == "old-ws"
    reset_storage()


def test_single_output_path_expectation_holds_after_a_parity_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a headless parity leg, run_paths(root=tmp) still writes tmp/runs/<id>."""
    gate = _load_gate()
    from src.paths import run_paths
    from src.storage import reset_storage

    for name in ("TANCAT_WORKSPACE", "AITEST_STORAGE_ROOT", "TANCAT_STORAGE_ROOT", "TANCAT_DEV_STORAGE"):
        monkeypatch.delenv(name, raising=False)
    reset_storage()
    ctx = _ctx(tmp_path, gate)
    package, _ = _make_package(tmp_path)

    def fake_run(args: Any) -> int:
        print(json.dumps({"package": str(package / "test_a.py"), "ok": True}))
        return 0

    def fake_run_tests(args: Any) -> int:
        return 0

    monkeypatch.setattr("src.cli.headless.run", fake_run)
    monkeypatch.setattr("src.cli.run_tests.run", fake_run_tests)
    gate.run_headless_leg(ctx, name="headless_flat", pom=False)

    assert "TANCAT_WORKSPACE" not in os.environ
    assert "AITEST_STORAGE_ROOT" not in os.environ
    paths = run_paths(kind="generate", slug="login flow", root=tmp_path, create=True)
    assert paths.run_dir == tmp_path / "runs" / paths.run_id
    assert paths.package_dir == paths.run_dir / "package"
    assert paths.evidence_dir == paths.run_dir / "evidence"
