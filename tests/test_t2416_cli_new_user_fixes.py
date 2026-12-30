"""t-2416 / j-0597: CLI first-run fixes and the Pro-only local headless gate."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from src.cli import headless, menu_renderer, pipeline_runner
from src.cli import main as cli_main
from src.cli.run_tests import EXIT_CONFIG_ERROR as RUN_TESTS_CONFIG_ERROR
from src.cli.run_tests import run as run_tests_run
from src.cli.session import Session
from src.llm_health import HealthCheckResult
from src.usage_meter import (
    CI_REQUIRES_PRO_MESSAGE,
    JIRA_REQUIRES_PRO_MESSAGE,
    POM_REQUIRES_PRO_MESSAGE,
)

ROOT = Path(__file__).resolve().parent.parent


def _free_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "no-licence.json"
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    for name in (
        "AITEST_SELF_TEST",
        "OPENAI_API_KEY",
        "OPENCODE_GO_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "AITEST_LICENSE_KEY",
        "AITEST_LICENSE_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    return path


def _pro_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "licence.json"
    created = date.today().isoformat()
    path.write_text(
        json.dumps(
            {
                "key": "00000-00000-00000-00000-00000",
                "instance_id": "lki_test",
                "instance_name": "test",
                "status": "active",
                "created_at": f"{created}T00:00:00+00:00",
                "expires_at": "",
                "activation_limit": 1,
                "last_checked": f"{created}T00:00:00+00:00",
                "tier": "pro",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    monkeypatch.delenv("AITEST_SELF_TEST", raising=False)
    return path


# ---------------------------------------------------------------------------
# B1: missing cloud key is a plain configuration error
# ---------------------------------------------------------------------------


def test_b1_check_llm_openai_missing_key_is_plain_human_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    rc = cli_main.main(["check-llm", "--provider", "openai"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert captured.err.strip() == (
        "ERROR: No OpenAI API key was found. Enter your key in Configure LLM, or set OPENAI_API_KEY, "
        "then run 'tancat check-llm' again."
    )
    assert "Traceback" not in captured.err


def test_b1_check_llm_openai_missing_key_is_plain_json_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    rc = cli_main.main(["check-llm", "--provider", "openai", "--json"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload == {
        "ok": False,
        "exit_code": 2,
        "error": "No OpenAI API key was found. Enter your key in Configure LLM, or set OPENAI_API_KEY.",
    }


def test_b1_run_openai_missing_key_is_a_plain_config_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    rc = headless.main(["--story", "story", "--url", "http://localhost:8000/", "--provider", "openai"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err.strip() == (
        "ERROR: No OpenAI API key was found. Enter your key in Configure LLM, or set OPENAI_API_KEY."
    )
    assert "Traceback" not in captured.err

    rc = headless.main(["--story", "story", "--url", "http://localhost:8000/", "--provider", "openai", "--json"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == ""
    assert json.loads(captured.out)["error"] == (
        "No OpenAI API key was found. Enter your key in Configure LLM, or set OPENAI_API_KEY."
    )


# ---------------------------------------------------------------------------
# B2: saved package loader sees current runs/<id>/package packages
# ---------------------------------------------------------------------------


def test_b2_load_existing_packages_lists_run_layout_and_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.storage import init_storage, reset_storage

    root = tmp_path / "root"
    init_storage(root=root, workspace="default")
    try:
        run_pkg = root / "runs" / "20261230-120000-demo" / "package"
        run_pkg.mkdir(parents=True)
        (run_pkg / "test_demo.py").write_text("def test_demo():\n    pass\n", encoding="utf-8")
        legacy = root / "generated_tests" / "legacy"
        legacy.mkdir(parents=True)
        (legacy / "test_old.py").write_text("def test_old():\n    pass\n", encoding="utf-8")

        packages = menu_renderer.list_saved_packages()
        paths = {Path(pkg["path"]) for pkg in packages}
        assert run_pkg in paths
        assert legacy in paths
        run_item = next(pkg for pkg in packages if Path(pkg["path"]) == run_pkg)
        assert run_item["folder"] == "runs/20261230-120000-demo/package"
        assert run_item["test_count"] == "1"
    finally:
        reset_storage()

    monkeypatch.setattr(cli_main, "list_saved_packages", lambda: [])
    monkeypatch.setattr(cli_main, "pause_nav", lambda: None)
    session = Session()
    cli_main._load_saved_packages_inline(session)
    out = capsys.readouterr().out
    assert "No saved test packages yet. Run the pipeline to create one." in out
    assert str(tmp_path) not in out


# ---------------------------------------------------------------------------
# B3 / S6: release, unreadable licence, and plain status/doctor wording
# ---------------------------------------------------------------------------


def test_b3_release_with_no_licence_is_nothing_to_release_and_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    assert cli_main.main(["licence", "release"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == "No licence is stored on this machine, so there is nothing to release."


def test_b3_release_unreadable_file_never_asks_to_email_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "licence.json"
    path.write_text('{"status": "active"}', encoding="utf-8")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    assert cli_main.main(["licence", "release"]) == 1
    out = capsys.readouterr().out.strip()
    assert out == (
        "This licence file could not be read, so nothing was released. Activate the key from your "
        "order email again; if it still fails, email hello@tancat.dev without the key."
    )
    assert "email hello@tancat.dev with the key" not in out


def test_s6_invalid_licence_status_and_doctor_are_plain_and_pathless_in_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src import doctor
    from src.licensing import entitlement

    path = tmp_path / "licence.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    assert cli_main.main(["licence", "status"]) == 0
    out = capsys.readouterr().out
    stored = next(line for line in out.splitlines() if line.startswith("Stored licence:"))
    assert stored == "Stored licence: could not be used - the file is damaged or unreadable. Activate your key again."
    assert "not valid JSON" not in out
    assert "No licence in force: running on the Free tier." in out
    state = entitlement.resolve()
    result = doctor.check_licence(state)
    assert result.ok is False
    assert result.detail == "Licence file could not be read. Activate your key again."
    assert result.fix == "tancat licence activate <KEY>"


# ---------------------------------------------------------------------------
# B4: password entry is hidden and auth copy is plain
# ---------------------------------------------------------------------------


def test_b4_password_uses_hidden_input_and_plain_sign_in_copy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def fake_menu(options: list[str], *args: object, **kwargs: object) -> int:
        seen.setdefault("menus", []).append(list(options))
        return 0

    monkeypatch.setattr(menu_renderer, "print_menu", fake_menu)
    values = iter(["Std user", "alice"])
    monkeypatch.setattr(menu_renderer, "read_non_empty", lambda prompt: next(values))

    def fake_getpass(prompt: str) -> str:
        seen["prompt"] = prompt
        return "secret-password"

    monkeypatch.setattr(menu_renderer.getpass, "getpass", fake_getpass)

    def fail_input(*args: object, **kwargs: object) -> str:
        raise AssertionError("password must not be read with visible input()")

    monkeypatch.setattr("builtins.input", fail_input)
    result = menu_renderer.collect_authentication()
    out = capsys.readouterr().out
    assert result == {"label": "Std user", "username": "alice", "password": "secret-password"}
    assert seen["prompt"] == "  Password (typing is hidden): "
    assert seen["menus"][0] == ["Enter sign-in details", "Skip (no sign-in needed)"]
    assert "Sign-in details saved for this session only." in out
    assert "secret-password" not in out
    assert "Credential profile" not in out


# ---------------------------------------------------------------------------
# B5: local headless commands require Pro; internal self-test path stays
# ---------------------------------------------------------------------------


def test_b5_free_tancat_run_is_refused_with_buy_licence_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    monkeypatch.setattr(headless, "_apply_extra_headers", lambda flags: "")
    called: list[int] = []

    async def fail_pipeline(**kwargs: Any) -> None:
        called.append(1)

    monkeypatch.setattr(headless, "_run_pipeline_async", fail_pipeline)
    rc = headless.main(
        [
            "--story",
            "story",
            "--url",
            "http://localhost:8000/",
            "--provider",
            "openai-local",
            "--llm-base-url",
            "http://localhost:8080",
            "--model",
            "llama",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert called == []
    assert captured.err.strip() == f"ERROR: {CI_REQUIRES_PRO_MESSAGE}"
    assert "Buy a licence at tancat.dev" in captured.err
    assert "tancat licence activate <KEY>" in captured.err

    rc = headless.main(
        [
            "--story",
            "story",
            "--url",
            "http://localhost:8000/",
            "--provider",
            "openai-local",
            "--llm-base-url",
            "http://localhost:8080",
            "--model",
            "llama",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == ""
    assert json.loads(captured.out) == {"ok": False, "exit_code": 2, "error": CI_REQUIRES_PRO_MESSAGE}


def test_b5_free_tancat_run_tests_is_refused_and_pro_passes_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "test_demo.py").write_text("def test_demo():\n    pass\n", encoding="utf-8")
    args = argparse.Namespace(package=str(package), test="", json=False, verbose=False)
    assert run_tests_run(args) == RUN_TESTS_CONFIG_ERROR
    out = capsys.readouterr()
    assert CI_REQUIRES_PRO_MESSAGE in out.err
    assert out.out == ""

    _pro_licence(monkeypatch, tmp_path)
    from src.usage_meter import ci_runs_allowed

    assert ci_runs_allowed() is True


def test_b5_action_entrypoint_sets_test_only_path_only_in_self_test() -> None:
    entry = (ROOT / "action" / "entrypoint.sh").read_text(encoding="utf-8")
    tree = (ROOT / "action.yml").read_text(encoding="utf-8")
    assert "export AITEST_SELF_TEST=1" in entry
    assert "self-test" in tree
    assert "licence" not in tree.lower(), "no public Action licence input was added"


def test_b5_docs_and_help_state_that_local_headless_runs_need_pro(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    licensing = (ROOT / "docs" / "user" / "reference" / "licensing.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "user" / "guides" / "cli-and-ci.md").read_text(encoding="utf-8")
    assert "both require a valid Pro licence" in licensing
    assert "If the file is missing, the product runs on the Free tier" not in licensing
    assert "TanCat runs on the Free tier" not in guide
    assert "require a valid pro licence" in " ".join(guide.split()).lower()
    assert cli_main.main(["run-tests", "--help"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "Requires a valid Pro licence" in out
    assert "free-tier limit" not in out


# ---------------------------------------------------------------------------
# B6: interactive refusals stay until dismissed
# ---------------------------------------------------------------------------


def test_b6_run_pipeline_error_holds_screen_in_interactive_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = Session(raw_requirements="As a user I want to log in.")
    monkeypatch.setattr(pipeline_runner, "parse_requirements", lambda raw: ("story", "1. criterion"))
    paused: list[int] = []
    monkeypatch.setattr(pipeline_runner, "pause_nav", lambda: paused.append(1))
    menu_renderer.set_raise_on_nav(True)
    try:
        asyncio.run(pipeline_runner.run_pipeline(session))
    finally:
        menu_renderer.set_raise_on_nav(False)
    out = capsys.readouterr().out
    assert "Cannot run yet: build and sign off the requirements first." in out
    assert paused == [1]
    assert session.pipeline_error == "Cannot run yet: build and sign off the requirements first."


def test_b6_build_test_table_error_holds_screen_in_interactive_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = Session()
    paused: list[int] = []
    monkeypatch.setattr(pipeline_runner, "pause_nav", lambda: paused.append(1))
    menu_renderer.set_raise_on_nav(True)
    try:
        pipeline_runner.build_test_table_interactive(session)
    finally:
        menu_renderer.set_raise_on_nav(False)
    out = capsys.readouterr().out
    assert "No requirements to build test cases from" in out
    assert paused == [1]


# ---------------------------------------------------------------------------
# S1: check-llm plain human failure; raw details only on --verbose
# ---------------------------------------------------------------------------


def _health_fake(*, ok: bool = False, reachable: bool = False) -> HealthCheckResult:
    return HealthCheckResult(
        provider="openai-local",
        base_url="http://localhost:8080",
        requested_model="llama",
        reachable=reachable,
        key_ok=True,
        model_available=reachable,
        capability_ok=ok,
        errors=["[WinError 10061] No connection could be made"] if not reachable else [],
    )


def test_s1_check_llm_failure_is_plain_and_verbose_keeps_raw_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import src.llm_health as health

    fake = _health_fake()
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setattr("src.cli.session.load_setting", lambda key, default=None: default)
    monkeypatch.setattr(health, "build_client", lambda *a, **k: object())
    monkeypatch.setattr(health, "check_llm", lambda *a, **k: fake)
    monkeypatch.setattr("src.llm_providers.detect_local_url", lambda: "http://localhost:8080/v1")
    parser = cli_main.build_parser()
    assert headless.check_llm_main(parser.parse_args(["check-llm", "--provider", "openai-local"])) == 1
    out = capsys.readouterr().out.strip()
    assert out == (
        "Could not connect to the model server at http://localhost:8080 or http://localhost:9931.\n"
        "Start your model server, or set the model address with --llm-base-url or in Configure LLM, then run "
        "'tancat check-llm' again."
    )
    assert "[WinError 10061]" not in out

    assert headless.check_llm_main(parser.parse_args(["check-llm", "--provider", "openai-local", "--verbose"])) == 1
    verbose = capsys.readouterr().out
    assert "[WinError 10061]" in verbose
    assert "provider : openai-local" in verbose

    assert headless.check_llm_main(parser.parse_args(["check-llm", "--provider", "openai-local", "--json"])) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["reachable"] is False
    assert payload["model_available"] is False


def test_s1_check_llm_help_is_plain(capsys: pytest.CaptureFixture[str]) -> None:
    parser = cli_main.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["check-llm", "--help"])
    out = capsys.readouterr().out
    assert "Check that your model server answers before you generate tests." in out
    assert "BYO-LLM" not in out


# ---------------------------------------------------------------------------
# S2: Configure LLM plain failure and honest "Not checked yet" save line
# ---------------------------------------------------------------------------


def test_s2_configure_llm_plain_failure_and_saved_not_checked_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(menu_renderer, "print_menu", lambda *a, **k: 2)
    values = iter(["http://localhost:8080", "llama"])
    monkeypatch.setattr(menu_renderer, "read_optional", lambda *a, **k: next(values))
    monkeypatch.setattr(menu_renderer, "read_non_empty", lambda *a, **k: next(values))

    def refuse_get(*args: object, **kwargs: object) -> Any:
        raise httpx.ConnectError("[WinError 10061] No connection could be made")

    monkeypatch.setattr(httpx, "get", refuse_get)
    provider, url, model = menu_renderer.configure_llm("ollama", "http://old", "")
    out = capsys.readouterr().out
    assert provider == "openai-local"
    assert url == "http://localhost:8080"
    assert model == "llama"
    assert "Could not reach http://localhost:8080. Start your model server, or use another address." in out
    assert "Could not list models. Using the default model: llama." in out
    assert "Saved: OpenAI-Compatible (local), http://localhost:8080, model llama. Not checked yet." in out
    assert "openai-local" not in out
    assert "[WinError 10061]" not in out


# ---------------------------------------------------------------------------
# S3: run error paths and help
# ---------------------------------------------------------------------------


def test_s3_missing_story_file_is_plain_and_json_goes_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    rc = headless.main(["--story", "missing-story.md", "--url", "http://localhost:8000/", "--json"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["error"] == "Story file not found: missing-story.md"
    assert payload["exit_code"] == 2

    rc = headless.main(["--story", "missing-story.md", "--url", "http://localhost:8000/"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err.strip() == "ERROR: Story file not found: missing-story.md"


def test_s3_dead_model_is_a_plain_sentence_not_raw_network_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AITEST_SELF_TEST", "1")
    monkeypatch.setattr(headless, "_apply_extra_headers", lambda flags: "")
    monkeypatch.setattr(headless, "init_storage", lambda root=None, workspace="default": None)

    async def dead_pipeline(**kwargs: Any) -> None:
        raise ConnectionError(
            "[WinError 10061] No connection could be made because the target machine actively refused it"
        )

    monkeypatch.setattr(headless, "_run_pipeline_async", dead_pipeline)
    args = [
        "--story",
        "story",
        "--url",
        "http://localhost:8000/",
        "--provider",
        "openai-local",
        "--llm-base-url",
        "http://localhost:8080",
        "--model",
        "llama",
    ]
    assert headless.main(args) == 1
    err = capsys.readouterr().err
    assert err.strip() == (
        "Could not reach your model server at http://localhost:8080. "
        "Start your model server or change the model address, then run again."
    )
    assert "WinError" not in err
    assert "GENERATION FAILED" not in err

    assert headless.main([*args, "--json"]) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["error"].startswith("Could not reach your model server at http://localhost:8080.")
    assert "WinError" not in captured.out + captured.err


def test_s3_unknown_provider_is_plain_json_on_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    rc = headless.main(
        [
            "--story",
            "story",
            "--url",
            "http://localhost:8000/",
            "--provider",
            "nope",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.err == ""
    assert json.loads(captured.out)["error"] == (
        "The model provider is not configured. Enter the missing setting and try again."
    )


def test_s3_run_help_is_plain_hides_parity_flags_and_docs_keep_them() -> None:
    help_text = " ".join(headless.build_parser().format_help().split())
    assert (
        "Folder for generated tests and evidence (default: Documents\\TanCat on Windows, ~/TanCat elsewhere)."
        in help_text
    )
    assert "--skeleton-file" not in help_text
    assert "--conditions-file" not in help_text
    assert "Path to an ignore file; ignored entries are counted and shown in the run summary." in help_text
    assert "does not gate generation yet" not in help_text
    ci = (ROOT / "docs" / "ci.md").read_text(encoding="utf-8")
    assert "--skeleton-file" in ci
    assert "--conditions-file" in ci


# ---------------------------------------------------------------------------
# S4 / S12 / S13 / S14 / S10 / S11 / S7 / S8 / S9
# ---------------------------------------------------------------------------


def test_s4_run_tests_summary_is_plain_and_shortens_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.cli import run_tests
    from src.pipeline_run_service import PipelineRunService

    _pro_licence(monkeypatch, tmp_path)
    package = tmp_path / "runs" / "r1" / "package"
    package.mkdir(parents=True)
    (package / "test_demo.py").write_text("def test_demo():\n    pass\n", encoding="utf-8")
    fake = SimpleNamespace(
        run_result=SimpleNamespace(results=[object()], total=1, passed=0, failed=1, skipped=0, errors=[]),
        display_output=(
            "..\\..\\..\\..\\Documents\\TanCat\\runs\\r1\\package\\test_demo.py::test_fail FAILED [100%]\n"
            "FAILED ..\\..\\..\\..\\Documents\\TanCat\\runs\\r1\\package\\test_demo.py::test_fail"
        ),
        return_code=1,
        command=["pytest", str(package / "test_demo.py")],
    )
    monkeypatch.setattr(PipelineRunService, "run_saved_test", lambda self, *a, **k: fake)
    monkeypatch.setattr("src.sqlite_persistence.default_db_file", lambda: tmp_path / "run_results.sqlite")
    rc = run_tests.run(argparse.Namespace(package=str(package), test="", json=False, verbose=False))
    out = capsys.readouterr().out
    assert rc == 1
    assert "test_demo.py::test_fail" in out
    assert "..\\..\\" not in out
    assert "run_results.sqlite" not in out
    assert "Run saved. Results are in Evidence & Reports." in out


def test_s12_update_help_and_uv_body(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from src.licensing import entitlement
    from src.licensing.window import WindowDecision

    assert cli_main.main(["update", "--help"]) == 0
    help_out = capsys.readouterr().out
    assert "tancat update --check" in help_out
    assert "Show how to install the latest version" in help_out
    assert "pip install" not in help_out

    monkeypatch.setattr(
        entitlement,
        "upgrade_check",
        lambda **kwargs: WindowDecision(True, "", None),
    )
    assert cli_main.main(["update"]) == 0
    out = capsys.readouterr().out
    assert "You have TanCat" in out
    assert "To upgrade with uv: uv tool upgrade tancat" in out
    assert "pip install" not in out


def test_s13_install_browser_completion_and_already_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_call(command: list[str], **kwargs: Any) -> int:
        calls.append((command, kwargs))
        return 0

    monkeypatch.setattr(cli_main.subprocess, "call", fake_call)
    monkeypatch.setattr(cli_main, "_installed_chromium_locations", lambda: [])
    assert cli_main.main(["install-browser"]) == 0
    out = capsys.readouterr().out
    assert "This downloads about 460 MB and takes a few minutes. It does not change your project." in out
    assert "Chromium is installed. Run 'tancat doctor' to check your setup." in out
    assert calls and calls[0][0][-2:] == ["install", "chromium"]

    build = tmp_path / "chromium-1260"
    build.mkdir()
    (build / "chrome.exe").write_text("", encoding="utf-8")
    calls.clear()
    monkeypatch.setattr(cli_main, "_installed_chromium_locations", lambda: [build])
    assert cli_main.main(["install-browser"]) == 0
    out = capsys.readouterr().out
    assert out.strip() == "Chromium is already installed. Nothing to do."
    assert calls == []

    assert cli_main.main(["install-browser", "--help"]) == 0
    assert "Install the Chromium browser that generated tests drive." in capsys.readouterr().out


def test_s14_interactive_pipeline_preflights_model_and_prints_stages(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import src.llm_health as health

    class _Result:
        def __init__(self, ok: bool, reachable: bool) -> None:
            self.ok = ok
            self.reachable = reachable

    async def fake_ui_pipeline(**kwargs: Any) -> None:
        on_stage = kwargs.get("on_stage")
        if on_stage:
            on_stage("reading the story...")
            on_stage("building the tests...")
            on_stage("checking the tests...")
        kwargs["session"].set("pipeline_saved_path", "")
        kwargs["session"].set("pipeline_results", "def test_demo():\n    pass\n")

    monkeypatch.setattr(health, "build_client", lambda *a, **k: object())
    monkeypatch.setattr(health, "check_llm", lambda *a, **k: _Result(False, False))
    session = Session(
        raw_requirements="As a user I want to log in.\n1. Login works.",
        starting_url="https://example.com/",
        plan_confirmed=True,
        provider="openai-local",
        provider_base_url="http://localhost:8080",
        model_name="llama",
    )
    asyncio.run(pipeline_runner.run_pipeline(session))
    out = capsys.readouterr().out
    assert "Checking your model server at http://localhost:8080..." in out
    assert "Could not reach your model server at http://localhost:8080. Start it, then try again." in out

    monkeypatch.setattr(pipeline_runner, "ui_run_pipeline", fake_ui_pipeline)
    monkeypatch.setattr(health, "check_llm", lambda *a, **k: _Result(True, True))
    session2 = Session(
        raw_requirements="As a user I want to log in.\n1. Login works.",
        starting_url="https://example.com/",
        plan_confirmed=True,
        provider="openai-local",
        provider_base_url="http://localhost:8080",
        model_name="llama",
    )
    asyncio.run(pipeline_runner.run_pipeline(session2))
    out = capsys.readouterr().out
    assert "Running pipeline: reading the story..." in out
    assert "Running pipeline: building the tests..." in out
    assert "Running pipeline: checking the tests..." in out


def test_s14_real_ui_pipeline_emits_the_three_stage_lines() -> None:
    from src import ui_pipeline
    from src.spec_analyzer import TestCondition

    stages: list[str] = []

    class FakeAnalyzer:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def analyze(self, text: str) -> list[TestCondition]:
            return [TestCondition(id="TC01.01", type="happy_path", text="Login works", expected="Home", source="AC 1")]

    class FakeGenerator:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

    class FakeOrchestrator:
        last_result = None

        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def run_pipeline(self, **kwargs: Any) -> str:
            return "def test_demo(page):\n    assert True\n"

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ui_pipeline, "LLMClient", lambda *a, **k: object())
    monkeypatch.setattr(ui_pipeline, "SpecAnalyzer", FakeAnalyzer)
    monkeypatch.setattr(ui_pipeline, "TestGenerator", FakeGenerator)
    monkeypatch.setattr(ui_pipeline, "TestOrchestrator", FakeOrchestrator)
    try:
        asyncio.run(
            ui_pipeline.run_pipeline(
                user_story="As a user I want to log in.",
                criteria="1. Login works",
                provider="openai-local",
                provider_base_url="http://localhost:8080",
                model_name="llama",
                target_urls=["https://example.com/"],
                consent_mode="auto-dismiss",
                on_stage=stages.append,
            )
        )
    finally:
        monkeypatch.undo()
    assert stages == ["reading the story...", "building the tests...", "checking the tests..."]


def test_s10_version_is_plain_and_hides_unknown_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_main, "_commit", lambda: "unknown")
    monkeypatch.setattr(cli_main, "_last_run_provider_model", lambda: None)
    lines = cli_main._version_info().splitlines()
    assert lines[0].startswith("tancat ")
    assert "commit unknown" not in lines[0]
    assert lines[1].startswith("Python ")
    assert " on " in lines[1]
    assert lines[2].startswith("Model: not checked yet (")
    assert "precedence" not in "\n".join(lines)
    assert "$LLM_PROVIDER" not in "\n".join(lines)


def test_s11_help_config_update_and_complete_parser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_main.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "Start here:" in out
    assert "tancat          Open the interactive menu" in out
    assert "tancat config set update_check" in out
    assert "launch_ui.sh" not in out
    assert "evidence_cli" not in out

    assert cli_main.main(["config", "--help"]) == 0
    assert "tancat config set update_check" in capsys.readouterr().out

    assert cli_main.main(["install-browser", "--help"]) == 0
    assert "Install the Chromium browser that generated tests drive." in capsys.readouterr().out

    assert cli_main.main(["menu", "--help"]) == 0
    assert "Open the interactive menu" in capsys.readouterr().out

    rc = cli_main.main(["frobnicate"])
    assert rc == 2
    err = capsys.readouterr().err
    for name in ("doctor", "licence", "config", "update", "run-tests"):
        assert name in err


def test_s7_s8_s9_plain_labels_and_tables(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from src import doctor
    from src.spec_analyzer import TestCondition
    from src.test_plan import TestPlan
    from src.test_table import TestRow, TestTable

    session = Session(
        raw_requirements="As a user I want to log in.",
        starting_url="https://example.com/",
        model_available=False,
    )
    monkeypatch.setattr(cli_main, "create_session", lambda: session)
    monkeypatch.setattr(cli_main, "_apply_session_llm_config", lambda s: None)
    monkeypatch.setattr(cli_main, "_apply_project_storage", lambda: None)
    monkeypatch.setattr(cli_main, "_offer_found_endpoint", lambda s: None)
    monkeypatch.setattr(cli_main, "pause_nav", lambda: None)
    seen: list[list[str]] = []

    def fake_print_menu(options: list[str], *args: object, **kwargs: object) -> int:
        seen.append(list(options))
        return -1

    monkeypatch.setattr(cli_main, "print_menu", fake_print_menu)
    assert asyncio.run(cli_main.interactive_session()) == 0
    out = capsys.readouterr().out
    labels = seen[-1]
    for label in (
        "Cookie banners",
        "Page Object Model mode (Pro)",
        "Sign-in details",
        "Extra steps before reading the page",
        "Requirements to test",
        "Generate tests",
    ):
        assert label in labels
    assert "Run Intelligent Pipeline" not in labels
    assert "Model: not set up yet" in out
    assert "LLM :" not in out
    assert JIRA_REQUIRES_PRO_MESSAGE not in out

    captured_options: list[list[str]] = []

    def capture_menu(options: list[str], *args: object, **kwargs: object) -> int:
        captured_options.append(list(options))
        return 1

    monkeypatch.setattr(menu_renderer, "print_menu", capture_menu)
    assert menu_renderer.collect_consent_mode() == "leave-as-is"
    assert captured_options[-1] == ["Close them automatically", "Leave them as they are"]

    assert menu_renderer.collect_journey_steps() == []
    out = capsys.readouterr().out
    assert captured_options[-1] == ["Add extra steps", "Skip (just read the URL)"]
    assert "Skipped extra steps - TanCat will read the page directly." in out

    plan = TestPlan.from_conditions(
        story_ref="story",
        sprint="Backlog",
        conditions=[
            TestCondition(
                id="TC01.01",
                type="happy_path",
                text="Login works",
                expected="Home page",
                source="AC 1",
            )
        ],
    )
    pipeline_runner._display_conditions_table(plan)
    out = capsys.readouterr().out
    assert "Happy path" in out
    assert "happy_path" not in out
    assert "You can edit any requirement before you approve the requirements." in out

    table = TestTable(
        rows=[TestRow(id="T01", condition_ref="TC01.01", intent="Open the page", expected_action="NAVIGATE")]
    )
    pipeline_runner._display_test_rows_table(table)
    out = capsys.readouterr().out
    assert "Navigate" in out
    assert "NAVIGATE" not in out
    assert "These are the checks TanCat will build tests for." in out

    result = doctor.CheckResult(
        "browser", True, "Chromium files are installed (not launched).", details="chromium-1260 in /tmp"
    )
    rendered = doctor.render([result])
    assert "details    chromium-1260 in /tmp" in rendered
    assert doctor.FIX_WORKSPACE.startswith("Set the project folder in Settings")


def test_s8_blank_story_stays_on_the_story_screen(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    modes = iter([0, -1])
    prompts: list[int] = []

    def fake_menu(*args: object, **kwargs: object) -> int:
        prompts.append(1)
        return next(modes)

    monkeypatch.setattr(menu_renderer, "print_menu", fake_menu)
    monkeypatch.setattr(menu_renderer, "nav_input", lambda *a, **k: "")
    monkeypatch.setattr(menu_renderer, "pause_nav", lambda *a, **k: None)
    assert menu_renderer.collect_user_story() == ""
    out = capsys.readouterr().out
    assert "Enter a story, or press B to go back. Nothing was saved." in out
    assert len(prompts) == 2, "the story screen must stay until a story is entered or the user backs out"


def test_s5_shared_licence_and_pro_copy_is_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.usage_meter import UsageSummary, free_tier_line

    assert POM_REQUIRES_PRO_MESSAGE == (
        "Page Object Model mode is a Pro feature. Buy a licence at tancat.dev, then run "
        "'tancat licence activate <KEY>'."
    )
    assert JIRA_REQUIRES_PRO_MESSAGE == (
        "The Jira-ready Markdown report is a Pro feature. Buy a licence at tancat.dev to use it."
    )
    assert CI_REQUIRES_PRO_MESSAGE == (
        "This command needs a Pro licence. Buy a licence at tancat.dev, then run 'tancat licence activate <KEY>'."
    )
    summary = UsageSummary(
        tier="free",
        license_status="unlicensed",
        windows_start="2025-12-30T00:00:00+00:00",
        windows_end="2026-01-29T00:00:00+00:00",
        runs_used=0,
        runs_limit=5,
        exports_used=0,
        exports_limit=3,
        next_run_free_at="2026-01-29T00:00:00+00:00",
        next_export_free_at="",
    )
    assert free_tier_line(summary) == (
        "Free tier: 5 of 5 runs left in the last 30 days; 3 of 3 evidence exports left. "
        "Next free run slot returns on 29 January."
    )
    _free_licence(monkeypatch, tmp_path)
    assert cli_main.main(["licence", "status"]) == 0
    out = capsys.readouterr().out
    assert "No licence in force: running on the Free tier." in out
    assert "Free Community" not in out
    assert "this month" not in out
    assert "tancat licence --help" not in out
    assert cli_main.main(["licence", "--help"]) == 0
    help_out = capsys.readouterr().out
    assert "our licence service once" in help_out
    assert "licence relay" not in help_out
