"""``tancat doctor``: every check with an injected state, and the JSON contract.

Nothing here opens a socket, starts a browser or reaches the network. Each check
takes the facts it reports, ``run_checks`` takes every fact as a callable, and the
two CLI tests replace ``run_checks`` outright - so a missing uv, a missing Chromium,
an unreachable endpoint, a taken port, an absent licence and an unwritable workspace
are all states a test can hand over.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

from src import doctor
from src.cli import main as cli_main
from src.licensing.activation import Activation
from src.licensing.entitlement import LicenceState
from src.licensing.window import RENEWAL_COPY
from src.llm_discovery import LOCAL_ENDPOINTS, Suggestion

LOCAL = LOCAL_ENDPOINTS[0]


def _activated(created_at: str = "2026-06-01") -> LicenceState:
    activation = Activation(
        key="00000-00000-00000-00000-00000",
        instance_id="inst_1",
        instance_name="tester-pc",
        status="active",
        created_at=created_at,
    )
    return LicenceState(
        source="activated",
        tier=activation.tier,
        window_end=activation.window_end,
        activation=activation,
        path=Path("licence.json"),
    )


# ---------------------------------------------------------------------------
# Each check, one injected state at a time
# ---------------------------------------------------------------------------


def test_uv_present_reports_its_version() -> None:
    result = doctor.check_uv("0.11.28")
    assert result.check == "uv"
    assert result.ok is True
    assert "0.11.28" in result.detail
    assert result.fix == ""


def test_uv_missing_names_the_installer_command() -> None:
    result = doctor.check_uv(None)
    assert result.ok is False
    assert "not on PATH" in result.detail
    assert "astral.sh/uv" in result.fix


def test_python_from_the_tool_install_passes() -> None:
    facts = doctor.PythonFacts(
        version="3.14.5",
        prefix=Path("/home/u/.local/share/uv/tools/tancat"),
        tool_dir=Path("/home/u/.local/share/uv/tools"),
        from_tool_install=True,
    )
    result = doctor.check_python(facts)
    assert result.ok is True
    assert "3.14.5" in result.detail
    assert "tool install" in result.detail


def test_python_from_a_checkout_fails_and_names_the_install_command(tmp_path: Path) -> None:
    prefix = tmp_path / "checkout" / ".venv"
    facts = doctor.PythonFacts(
        version="3.14.5",
        prefix=prefix,
        tool_dir=tmp_path / "uv" / "tools",
        from_tool_install=False,
    )
    result = doctor.check_python(facts)
    assert result.ok is False
    assert str(prefix) in result.detail
    assert result.fix == 'uv tool install "tancat[pdf,ocr]"'


def test_browser_present_reports_the_build(tmp_path: Path) -> None:
    build = tmp_path / "chromium-1255"
    (build / "chrome-win").mkdir(parents=True)
    (build / "chrome-win" / "chrome.exe").write_text("", encoding="utf-8")

    result = doctor.check_browser([build])
    assert result.ok is True
    assert result.detail == "Chromium files are installed (not launched)."
    assert "chromium-1255" in result.details
    assert str(tmp_path) in result.details


def test_browser_missing_names_the_install_command(tmp_path: Path) -> None:
    result = doctor.check_browser([tmp_path / "chromium-1255"])
    assert result.ok is False
    assert "Chromium browser files are missing" in result.detail
    assert "chromium-1255" in result.detail
    assert result.fix == "tancat install-browser"


def test_browser_reports_an_empty_location_as_broken(tmp_path: Path) -> None:
    """A folder that exists but holds nothing cannot launch either."""
    (tmp_path / "chromium-1255").mkdir()
    result = doctor.check_browser([tmp_path / "chromium-1255"])
    assert result.ok is False
    assert result.fix == "tancat install-browser"


def test_browser_without_playwrights_answer_says_it_cannot_tell(tmp_path: Path) -> None:
    result = doctor.check_browser([])
    assert result.ok is False
    assert "cannot be checked" in result.detail
    assert result.fix == "tancat install-browser"


def test_playwright_install_locations_reads_playwrights_own_answer() -> None:
    """d-0204: the expected paths come from Playwright, never from a folder name."""
    output = "\n".join(
        [
            "Chrome for Testing 159.0.8154.6 (playwright chromium v1255)",
            "  Install location:    C:\\ms-playwright\\chromium-1255",
            "  Download url:        https://cdn.invalid/chrome-win64.zip",
            "Chrome Headless Shell 159.0.8154.6 (playwright chromium-headless-shell v1255)",
            "  Install location:    C:\\ms-playwright\\chromium_headless_shell-1255",
            "",
        ]
    )

    assert doctor.install_locations_from(output) == (
        Path("C:\\ms-playwright\\chromium-1255"),
        Path("C:\\ms-playwright\\chromium_headless_shell-1255"),
    )
    assert doctor.install_locations_from("") == ()


def test_a_browser_that_cannot_start_is_a_failure_not_an_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """d-0204, the false green: a chromium-* folder is not a browser that starts.

    The tree holds the older ``chromium-1255`` build only. Playwright's own dry-run
    still names ``chromium_headless_shell-1255`` (a headless test launches that
    one), which is absent - so the same interpreter fails on the first test.
    Doctor must report that, not the folder it happened to find.
    """
    browser_dir = tmp_path / "ms-playwright"
    (browser_dir / "chromium-1255" / "chrome-win").mkdir(parents=True)
    (browser_dir / "chromium-1255" / "chrome-win" / "chrome.exe").write_text("", encoding="utf-8")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(browser_dir))

    deps = _all_good(tmp_path)
    del deps["browser_locations"]
    results = doctor.run_checks(**deps)  # type: ignore[arg-type]
    browser = next(result for result in results if result.check == "browser")

    assert browser.ok is False, f"doctor called a browser that cannot start OK: {browser.detail}"
    assert "headless_shell" in browser.detail
    assert browser.fix == "tancat install-browser"


def test_model_endpoint_answering_names_what_was_found() -> None:
    suggestion = Suggestion(endpoint=LOCAL, model="qwen3-27b")
    result = doctor.check_model(suggestion, provider=LOCAL.provider)
    assert result.ok is True
    assert LOCAL.label in result.detail
    assert LOCAL.base_url in result.detail
    assert "qwen3-27b" in result.detail


def test_model_endpoint_answering_on_9931_is_reported() -> None:
    endpoint = next(endpoint for endpoint in LOCAL_ENDPOINTS if endpoint.base_url.endswith(":9931"))
    suggestion = Suggestion(endpoint=endpoint, model="qwen3-27b")
    result = doctor.check_model(suggestion, provider=endpoint.provider)
    assert result.ok is True
    assert "llama.cpp" in result.detail
    assert "http://127.0.0.1:9931" in result.detail


def test_model_endpoint_unreachable_names_the_local_ports_and_the_next_step() -> None:
    result = doctor.check_model(None, provider=LOCAL.provider)
    assert result.ok is False
    assert result.detail == "No local AI model answered on 8080, 9931, 11434 or 1234."
    assert "9931" in result.detail
    assert "LM Studio, Ollama or llama.cpp" in result.fix
    assert "Configure LLM" in result.fix
    assert "tancat doctor" in result.fix


def test_model_endpoint_says_so_when_the_configured_provider_is_not_local() -> None:
    result = doctor.check_model(None, provider="openai")
    assert result.ok is True
    assert "openai" in result.detail
    assert "did not probe" in result.detail
    assert result.fix == "tancat check-llm"


def test_free_install_passes_and_names_the_tier_and_the_activation_command() -> None:
    """No key is the free tier, not a fault: most installs start here."""
    state = LicenceState(source="none", tier="free", window_end=None, path=None)
    result = doctor.check_licence(state, build=date(2026, 11, 13))
    assert result.ok is True
    assert "Free tier" in result.detail
    assert "Free Community" not in result.detail
    assert "tancat licence activate <KEY>" in result.detail
    assert result.fix == ""


def test_licence_file_that_cannot_be_used_names_the_file(tmp_path: Path) -> None:
    path = tmp_path / "licence.json"
    state = LicenceState(
        source="none",
        tier="free",
        window_end=None,
        problem="the key was released on another machine",
        path=path,
    )
    result = doctor.check_licence(state, build=date(2026, 11, 13))
    assert result.ok is False
    assert str(path) in result.detail
    assert "released on another machine" in result.detail
    assert result.detail.count(str(path)) == 1
    assert result.fix == "tancat licence activate <KEY>"


def test_a_closed_window_on_a_build_inside_it_passes() -> None:
    """The buyer keeps what they paid for: the held version still runs, Pro."""
    state = _activated("2024-01-01")
    result = doctor.check_licence(state, build=date(2024, 12, 1))
    assert result.ok is True
    assert "inside that window" in result.detail


def test_licence_inside_its_window_reports_the_window_end() -> None:
    state = _activated("2026-06-01")
    result = doctor.check_licence(state, build=date(2026, 11, 13))
    assert result.ok is True
    assert "00000-...-00000" in result.detail
    assert state.window_end is not None
    assert state.window_end.isoformat() in result.detail


def test_a_key_the_store_no_longer_calls_active_fails_with_the_activation_command() -> None:
    state = _activated("2026-06-01")
    licence = state.activation
    assert licence is not None
    disabled = LicenceState(
        source="activated",
        tier=licence.tier,
        window_end=state.window_end,
        activation=Activation(
            key=licence.key,
            instance_id=licence.instance_id,
            instance_name=licence.instance_name,
            status="disabled",
            created_at=licence.created_at,
        ),
        path=state.path,
    )
    result = doctor.check_licence(disabled, build=date(2026, 11, 13))
    assert result.ok is False
    assert "disabled" in result.detail
    assert result.fix == "tancat licence activate <KEY>"


def test_a_key_copied_from_another_machine_fails_with_its_own_sentence(tmp_path: Path) -> None:
    path = tmp_path / "licence.json"
    state = LicenceState(
        source="none",
        tier="free",
        window_end=None,
        problem="this key is activated on another machine",
        path=path,
    )
    result = doctor.check_licence(state, build=date(2026, 11, 13))
    assert result.ok is False
    assert str(path) in result.detail
    assert "activated on another machine" in result.detail
    assert "free tier" not in result.detail
    assert result.fix == "tancat licence activate <KEY>"


def test_a_build_after_the_window_fails_and_names_both_dates() -> None:
    """t-1708: the window refuses a newer build; the licence keeps its tier."""
    state = _activated("2024-01-01")
    result = doctor.check_licence(state, build=date(2026, 11, 13))
    assert result.ok is False
    assert "released on 2026-11-13" in result.detail
    assert "your year of updates ended on 2025-01-01" in result.detail
    assert result.fix == RENEWAL_COPY


def test_workspace_writable_passes_and_creates_a_missing_folder(tmp_path: Path) -> None:
    target = tmp_path / "workspace"
    result = doctor.check_workspace(target)
    assert result.ok is True
    assert target.is_dir()
    assert "can be written to" in result.detail


def test_workspace_not_writable_names_the_environment_variable(tmp_path: Path) -> None:
    result = doctor.check_workspace(tmp_path, write_probe=lambda _: "Permission denied")
    assert result.ok is False
    assert "cannot be written to" in result.detail
    assert "Permission denied" in result.detail
    assert "TANCAT_WORKSPACE" in result.fix


def test_port_free_passes() -> None:
    result = doctor.check_port(8501, port_state=lambda _: "free")
    assert result.ok is True
    assert "8501" in result.detail


def test_port_already_tancat_is_reported_not_started_twice() -> None:
    result = doctor.check_port(8501, port_state=lambda _: "tancat")
    assert result.ok is True
    assert "already running" in result.detail


def test_port_taken_names_the_next_free_port() -> None:
    taken = {8501: "taken", 8502: "taken", 8503: "free"}
    result = doctor.check_port(8501, port_state=lambda port: taken.get(port, "free"))
    assert result.ok is False
    assert "in use by another program" in result.detail
    assert result.fix == "tancat ui --port 8503"


# ---------------------------------------------------------------------------
# The run, and its two guarantees: no traceback, and one guard per check
# ---------------------------------------------------------------------------


def _all_good(tmp_path: Path) -> dict[str, object]:
    build = tmp_path / "chromium-1255"
    build.mkdir()
    (build / "chrome.exe").write_text("", encoding="utf-8")
    return {
        "uv_version": lambda: "0.11.28",
        "python_facts": lambda: doctor.PythonFacts("3.14.5", tmp_path / "tools" / "tancat", tmp_path / "tools", True),
        "browser_locations": lambda: [tmp_path / "chromium-1255"],
        "find_model": lambda: Suggestion(endpoint=LOCAL, model="qwen3-27b"),
        "configured_provider": lambda: LOCAL.provider,
        "licence_state": lambda: _activated("2026-06-01"),
        "workspace": lambda: tmp_path / "workspace",
        "ui_port": lambda: 8501,
        "port_state": lambda port: "free",
        "build_date": lambda: date(2026, 11, 13),
        "log": lambda text: None,
    }


def test_run_checks_reports_seven_checks_in_order_when_all_pass(tmp_path: Path) -> None:
    results = doctor.run_checks(**_all_good(tmp_path))  # type: ignore[arg-type]
    assert [result.check for result in results] == [
        "uv",
        "python",
        "browser",
        "model",
        "licence",
        "workspace",
        "ui-port",
    ]
    assert all(result.ok for result in results)
    assert "5 passed" not in doctor.render(results)
    assert "Nothing to do" in doctor.render(results)


def test_run_checks_turns_a_raising_check_into_one_line_and_logs_the_detail(tmp_path: Path) -> None:
    logged: list[str] = []
    deps = _all_good(tmp_path)
    deps["uv_version"] = lambda: 1 / 0
    deps["log"] = logged.append

    results = doctor.run_checks(**deps)  # type: ignore[arg-type]
    uv_line = results[0]
    assert uv_line.ok is False
    assert "could not be completed" in uv_line.detail
    assert "Traceback" not in uv_line.detail
    assert "division by zero" in uv_line.detail
    assert "bug report" in uv_line.fix
    assert logged and "Traceback" in logged[0]


def test_run_checks_does_not_probe_when_the_provider_is_not_local(tmp_path: Path) -> None:
    probed: list[int] = []
    deps = _all_good(tmp_path)
    deps["configured_provider"] = lambda: "openai"

    def _never_called() -> Suggestion | None:
        probed.append(1)
        return None

    deps["find_model"] = _never_called

    results = doctor.run_checks(**deps)  # type: ignore[arg-type]
    assert results[3].ok is True
    assert "openai" in results[3].detail
    assert probed == []


# ---------------------------------------------------------------------------
# The command: human output, --json, exit codes, and the help line
# ---------------------------------------------------------------------------


def _results(browser_ok: bool) -> list[doctor.CheckResult]:
    return [
        doctor.CheckResult("uv", True, "uv 0.11.28 is installed."),
        doctor.CheckResult(
            "browser", browser_ok, "No Chromium build was found.", "" if browser_ok else "tancat install-browser"
        ),
    ]


def test_doctor_prints_one_line_per_check_and_a_fix(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "run_checks", lambda **_: _results(browser_ok=False))

    assert cli_main.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "OK    uv" in out
    assert "FAIL  browser" in out
    assert "fix        tancat install-browser" in out
    assert "1 passed, 1 failed" in out


def test_the_model_probes_chatter_goes_to_the_log_not_the_buyers_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """d-0205: the client's stderr lines used to appear above doctor's own output."""
    logged: list[str] = []

    def _probe() -> None:
        print("[llm_client] Failed to auto-detect model: [WinError 10061]", file=sys.stderr)
        return None

    monkeypatch.setattr(doctor, "discover_local_endpoint", _probe)
    monkeypatch.setattr(doctor, "_append_log", logged.append)

    assert doctor._find_local_model() is None
    assert logged == ["[llm_client] Failed to auto-detect model: [WinError 10061]"]


def test_the_human_run_explains_the_wait_before_it_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """d-0205: the model check is the slow one, so the screen says so up front."""
    monkeypatch.setattr(doctor, "run_checks", lambda **_: _results(browser_ok=True))

    assert cli_main.main(["doctor"]) == 0

    lines = capsys.readouterr().out.strip().splitlines()
    assert lines[0] == "tancat doctor - checking this machine"
    assert lines[1] == "The model check looks for a local AI model, up to one second each."
    assert "tancat doctor - checking this machine" not in "\n".join(lines[2:])


def test_doctor_exits_zero_when_every_check_passes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "run_checks", lambda **_: _results(browser_ok=True))

    assert cli_main.main(["doctor"]) == 0
    assert "Nothing to do" in capsys.readouterr().out


def test_doctor_json_is_a_list_of_four_field_objects(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "run_checks", lambda **_: _results(browser_ok=False))

    assert cli_main.main(["doctor", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    assert [item["check"] for item in payload] == ["uv", "browser"]
    for item in payload:
        assert set(item) == {"check", "ok", "detail", "fix"}
        assert isinstance(item["ok"], bool)
        assert item["detail"]
    assert payload[1]["fix"] == "tancat install-browser"


def test_doctor_json_exits_zero_when_every_check_passes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(doctor, "run_checks", lambda **_: _results(browser_ok=True))

    assert cli_main.main(["doctor", "--json"]) == 0
    assert all(item["ok"] for item in json.loads(capsys.readouterr().out))


def test_a_free_install_makes_doctor_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The installer's success gate must not fail a healthy, unactivated machine."""
    real = doctor.run_checks
    deps = _all_good(tmp_path)
    deps["licence_state"] = lambda: LicenceState(source="none", tier="free", window_end=None, path=None)
    monkeypatch.setattr(doctor, "run_checks", lambda: real(**deps))  # type: ignore[arg-type]

    assert cli_main.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Free tier" in out
    assert "FAIL" not in out
    assert "Nothing to do" in out


def test_a_free_install_is_ok_in_json_with_the_tier_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = doctor.run_checks
    deps = _all_good(tmp_path)
    deps["licence_state"] = lambda: LicenceState(source="none", tier="free", window_end=None, path=None)
    monkeypatch.setattr(doctor, "run_checks", lambda: real(**deps))  # type: ignore[arg-type]

    assert cli_main.main(["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    licence = next(item for item in payload if item["check"] == "licence")
    assert licence["ok"] is True
    assert "Free tier" in licence["detail"]
    assert licence["fix"] == ""


def test_a_broken_licence_makes_doctor_exit_one_with_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = doctor.run_checks
    deps = _all_good(tmp_path)
    deps["licence_state"] = lambda: LicenceState(
        source="none",
        tier="free",
        window_end=None,
        problem="this key is activated on another machine",
        path=tmp_path / "licence.json",
    )
    monkeypatch.setattr(doctor, "run_checks", lambda: real(**deps))  # type: ignore[arg-type]

    assert cli_main.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  licence" in out
    assert "activated on another machine" in out
    assert "tancat licence activate <KEY>" in out


def test_a_paid_healthy_licence_makes_doctor_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = doctor.run_checks
    deps = _all_good(tmp_path)  # its licence_state is an activated, in-window key
    monkeypatch.setattr(doctor, "run_checks", lambda: real(**deps))  # type: ignore[arg-type]

    assert cli_main.main(["doctor"]) == 0
    assert "is active; updates run to" in capsys.readouterr().out


def test_doctor_help_lists_its_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main.main(["doctor", "--help"]) == 0
    out = capsys.readouterr().out
    assert "tancat doctor" in out
    assert "--json" in out


def test_the_main_help_lists_doctor_beside_the_other_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "tancat doctor" in out
    assert "tancat install-browser" in out


def test_an_unknown_doctor_option_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main.main(["doctor", "--verbose"]) == 2
    captured = capsys.readouterr()
    assert "unknown option" in captured.err
    assert "Usage: tancat doctor [--json]" in captured.err


def test_the_doctor_workspace_uses_the_artefacts_root_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """t-2144: doctor checks the real artefacts workspace, not the checkout."""
    from src.storage import get_storage, reset_storage

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.delenv("TANCAT_STORAGE_ROOT", raising=False)
    monkeypatch.delenv("AITEST_STORAGE_ROOT", raising=False)
    monkeypatch.delenv("TANCAT_DEV_STORAGE", raising=False)
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(tmp_path / "artefacts"))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    reset_storage()
    try:
        assert doctor._workspace_path() == tmp_path / "artefacts"
        monkeypatch.setenv("TANCAT_WORKSPACE", "shop")
        reset_storage()
        assert doctor._workspace_path() == tmp_path / "artefacts" / "shop"
        # Single-root env still wins over the artefacts override and moves state too.
        monkeypatch.setenv("TANCAT_STORAGE_ROOT", str(tmp_path / "single"))
        reset_storage()
        assert doctor._workspace_path() == tmp_path / "single" / "shop"
        assert get_storage().state_root == tmp_path / "single"
    finally:
        reset_storage()
