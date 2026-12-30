"""POM is a Pro feature: the gate holds on every surface (j-0566).

Page Object Model is the Pro ``pom`` claim in the tier table. A Free deployment
cannot turn it on in the UI, is refused by the CLI menu and by headless
``--pom``, and runs flat when a saved ``pom_mode=True`` remains from a former Pro
licence. A Pro licence keeps every POM path unchanged.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.errors import AppTestError

from src.cli import headless
from src.cli import main as cli_main
from src.cli.session import Session, create_session
from src.usage_meter import POM_REQUIRES_PRO_MESSAGE, pom_allowed
from tests.apptest_support import APPTEST_TIMEOUT


def _free_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


def _pro_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


def _settings(monkeypatch: pytest.MonkeyPatch, saved: dict[str, Any]) -> dict[str, Any]:
    monkeypatch.setattr("src.ui.ui_sidebar.load_setting", lambda key, default=None: saved.get(key, default))
    monkeypatch.setattr("src.ui.ui_sidebar.save_setting", lambda key, value: saved.__setitem__(key, value))
    monkeypatch.setattr("src.settings_store.load_setting", lambda key, default=None: saved.get(key, default))
    monkeypatch.setattr("src.settings_store.save_setting", lambda key, value: saved.__setitem__(key, value))
    return saved


def test_pom_allowed_reads_the_licence_claim(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    assert pom_allowed() is False
    _pro_licence(monkeypatch, tmp_path)
    assert pom_allowed() is True


# ---------------------------------------------------------------------------
# UI: Free is locked off with a Pro notice; Pro is unchanged
# ---------------------------------------------------------------------------


def _render_sidebar_structure() -> None:  # pragma: no cover - executed by AppTest
    import streamlit as st

    from src.ui.ui_sidebar import SidebarConfig

    st.session_state["rendered_pom"] = SidebarConfig.render_test_structure(container=st, show_heading=False)


def _render_generation_settings() -> None:  # pragma: no cover - executed by AppTest
    from src.ui.ui_sidebar import SettingsPage

    SettingsPage._generation()


def test_free_ui_toggle_is_locked_off_even_with_saved_pom_true(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    saved = _settings(monkeypatch, {"pom_mode": True})
    at = AppTest.from_function(_render_sidebar_structure, default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception

    assert at.session_state["rendered_pom"] is False
    toggle = at.toggle[0]
    assert toggle.disabled is True
    assert toggle.value is False
    assert "Pro" in toggle.label
    assert any(POM_REQUIRES_PRO_MESSAGE in caption.value for caption in at.caption)

    # The locked switch cannot be turned on at all, and nothing is saved.
    with pytest.raises(AppTestError):
        toggle.set_value(True)
    assert at.session_state["rendered_pom"] is False
    assert toggle.value is False
    assert saved["pom_mode"] is True  # the stale saved value is not rewritten


def test_free_settings_page_removes_the_unlocked_caption(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    _settings(monkeypatch, {"pom_mode": True})
    at = AppTest.from_function(_render_generation_settings, default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception

    captions = [caption.value for caption in at.caption]
    assert len([text for text in captions if POM_REQUIRES_PRO_MESSAGE in text]) == 1, captions
    assert not any("Current:" in text for text in captions), captions
    assert at.toggle[0].value is False and at.toggle[0].disabled is True
    assert "does not lock the switch" not in " ".join(captions)


def test_pro_ui_toggle_keeps_saved_true_and_saves_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _pro_licence(monkeypatch, tmp_path)
    saved = _settings(monkeypatch, {"pom_mode": True})
    at = AppTest.from_function(_render_sidebar_structure, default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert at.session_state["rendered_pom"] is True
    assert at.toggle[0].disabled is False
    assert at.toggle[0].value is True

    at.toggle[0].set_value(False)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert at.session_state["rendered_pom"] is False
    assert saved["pom_mode"] is False


# ---------------------------------------------------------------------------
# CLI session and menu
# ---------------------------------------------------------------------------


def test_pom_pro_message_is_neutral_on_every_surface() -> None:
    """The shared POM refusal must not name a UI-only place (j-0579, review t-2349)."""
    assert POM_REQUIRES_PRO_MESSAGE == (
        "Page Object Model mode is a Pro feature. Buy a licence at tancat.dev, then run "
        "'tancat licence activate <KEY>'."
    )
    assert "Account" not in POM_REQUIRES_PRO_MESSAGE


def test_free_create_session_drops_stale_saved_pom(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    monkeypatch.setattr("src.cli.session.load_setting", lambda key, default=None: {"pom_mode": True}.get(key, default))
    assert create_session().pom_mode is False


def test_pro_create_session_keeps_saved_pom(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _pro_licence(monkeypatch, tmp_path)
    monkeypatch.setattr("src.cli.session.load_setting", lambda key, default=None: {"pom_mode": True}.get(key, default))
    assert create_session().pom_mode is True


def _drive_cli_menu(monkeypatch: pytest.MonkeyPatch, session: Session, picks: list[Any]) -> int:
    monkeypatch.setattr(cli_main, "create_session", lambda: session)
    monkeypatch.setattr(cli_main, "_apply_session_llm_config", lambda _session: None)
    monkeypatch.setattr(cli_main, "_apply_project_storage", lambda: None)
    monkeypatch.setattr(cli_main, "_offer_found_endpoint", lambda _session: None)
    monkeypatch.setattr(cli_main, "pause_nav", lambda: None)
    remaining = iter(picks)

    def fake_print_menu(options: list[str], *args: object, **kwargs: object) -> int:
        pick = next(remaining)
        return pick if isinstance(pick, int) else options.index(pick)

    monkeypatch.setattr(cli_main, "print_menu", fake_print_menu)
    return asyncio.run(cli_main.interactive_session())


def test_free_cli_menu_refuses_pom_and_does_not_enable_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    session = Session(raw_requirements="As a user I want to log in.", starting_url="https://example.com/")
    saved: dict[str, Any] = {}
    monkeypatch.setattr(cli_main, "save_setting", lambda key, value: saved.__setitem__(key, value))
    monkeypatch.setattr(cli_main, "load_setting", lambda key, default=None: saved.get(key, default))

    rc = _drive_cli_menu(monkeypatch, session, ["Page Object Model mode (Pro)", -1])
    out = capsys.readouterr().out

    assert rc == 0
    assert session.pom_mode is False
    assert "pom_mode" not in saved
    assert POM_REQUIRES_PRO_MESSAGE in out
    assert "Account" not in out


def test_free_cli_stale_saved_pom_says_it_runs_flat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    session = Session(
        raw_requirements="As a user I want to log in.",
        starting_url="https://example.com/",
        pom_mode=False,
    )
    monkeypatch.setattr(cli_main, "load_setting", lambda key, default=None: {"pom_mode": True}.get(key, default))

    rc = _drive_cli_menu(monkeypatch, session, [-1])
    out = capsys.readouterr().out

    assert rc == 0
    assert session.pom_mode is False
    assert POM_REQUIRES_PRO_MESSAGE in out
    assert "Running flat" in out
    assert "Page Object Model: OFF" in out
    assert "Account" not in out


def test_pro_cli_menu_toggles_and_saves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _pro_licence(monkeypatch, tmp_path)
    session = Session(raw_requirements="As a user I want to log in.", starting_url="https://example.com/")
    saved: dict[str, Any] = {}
    monkeypatch.setattr(cli_main, "save_setting", lambda key, value: saved.__setitem__(key, value))
    monkeypatch.setattr(cli_main, "load_setting", lambda key, default=None: saved.get(key, default))

    rc = _drive_cli_menu(monkeypatch, session, ["Page Object Model mode (Pro)", -1])
    out = capsys.readouterr().out

    assert rc == 0
    assert session.pom_mode is True
    assert saved["pom_mode"] is True
    assert "Page Object Model mode: ON" in out


# ---------------------------------------------------------------------------
# Headless `tancat run`
# ---------------------------------------------------------------------------


def _run_headless(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    *,
    saved: dict[str, Any] | None = None,
    extra_args: list[str] | None = None,
    json_output: bool = True,
) -> tuple[int, dict[str, Any] | None, str, str, dict[str, Any]]:
    captured: dict[str, Any] = {}
    fake_package = tmp_path / "ws" / "runs" / "run-1" / "package" / "test_demo.py"
    fake_package.parent.mkdir(parents=True, exist_ok=True)
    fake_package.write_text("def test_demo(page):\n    pass\n", encoding="utf-8")

    if saved is not None:
        monkeypatch.setattr("src.settings_store.load_setting", lambda key, default=None: saved.get(key, default))
    monkeypatch.setattr(headless, "_apply_extra_headers", lambda flags: "")
    monkeypatch.setattr(headless, "_license_usage_section", lambda: {})
    monkeypatch.setattr(headless, "init_storage", lambda root=None, workspace="default": None)
    monkeypatch.setattr(
        "src.cli.session.resolve_connection",
        lambda **kwargs: SimpleNamespace(
            provider="openai-local",
            base_url="http://localhost:8080/v1",
            model="llama",
        ),
    )

    async def fake_pipeline(**kwargs: Any) -> None:
        captured.update(kwargs)
        session = kwargs["session"]
        session.set("pipeline_saved_path", str(fake_package))
        session.set("pipeline_results", "def test_demo(page):\n    pass\n")
        session.set("pipeline_conditions", [])

    monkeypatch.setattr(headless, "_run_pipeline_async", fake_pipeline)
    monkeypatch.setattr(headless, "_write_reports", lambda *args, **kwargs: headless.WrittenReports())

    argv = [
        "--story",
        "story",
        "--url",
        "http://localhost:8781/",
        "--workspace",
        "ws",
        *(extra_args or []),
    ]
    if json_output:
        argv.append("--json")
    rc = headless.main(argv)
    captured_out = capsys.readouterr()
    payload = None
    lines = captured_out.out.strip().splitlines()
    if lines:
        try:
            payload = json.loads(lines[-1])
        except ValueError:
            payload = None
    return rc, payload, captured_out.out, captured_out.err, captured


def test_free_headless_pom_flag_is_refused_with_a_sentence(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _free_licence(monkeypatch, tmp_path)
    rc, payload, _out, _err, captured = _run_headless(monkeypatch, capsys, tmp_path, extra_args=["--pom"])
    assert rc == headless.EXIT_CONFIG_ERROR
    assert payload is not None
    assert payload["ok"] is False
    assert POM_REQUIRES_PRO_MESSAGE in payload["error"]
    assert "Account" not in payload["error"]
    assert captured == {}


def test_free_headless_pom_flag_refusal_is_plain_on_the_error_stream(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _free_licence(monkeypatch, tmp_path)
    rc, _payload, _out, err, captured = _run_headless(
        monkeypatch, capsys, tmp_path, extra_args=["--pom"], json_output=False
    )
    assert rc == headless.EXIT_CONFIG_ERROR
    assert POM_REQUIRES_PRO_MESSAGE in err
    assert "Account" not in err
    assert captured == {}


def test_free_headless_stale_saved_pom_is_refused_by_the_pro_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from src.usage_meter import CI_REQUIRES_PRO_MESSAGE

    _free_licence(monkeypatch, tmp_path)
    rc, payload, _out, err, captured = _run_headless(monkeypatch, capsys, tmp_path, saved={"pom_mode": True})
    assert rc == headless.EXIT_CONFIG_ERROR
    assert captured == {}
    assert payload is not None
    assert payload["error"] == CI_REQUIRES_PRO_MESSAGE
    assert POM_REQUIRES_PRO_MESSAGE in err
    assert "Running flat" in err


def test_free_headless_no_pom_is_still_refused_by_the_pro_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from src.usage_meter import CI_REQUIRES_PRO_MESSAGE

    _free_licence(monkeypatch, tmp_path)
    rc, payload, _out, _err, captured = _run_headless(
        monkeypatch, capsys, tmp_path, saved={"pom_mode": True}, extra_args=["--no-pom"]
    )
    assert rc == headless.EXIT_CONFIG_ERROR
    assert captured == {}
    assert payload is not None
    assert payload["error"] == CI_REQUIRES_PRO_MESSAGE


def test_pro_headless_pom_paths_are_unchanged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _pro_licence(monkeypatch, tmp_path)

    rc, payload, _out, _err, captured = _run_headless(monkeypatch, capsys, tmp_path, saved={"pom_mode": True})
    assert rc == 0
    assert captured["pom_mode"] is True
    assert payload is not None and payload["pom_mode"] is True

    rc, payload, _out, _err, captured = _run_headless(monkeypatch, capsys, tmp_path, saved={}, extra_args=["--pom"])
    assert rc == 0
    assert captured["pom_mode"] is True
    assert payload is not None and payload["pom_mode"] is True

    rc, payload, _out, _err, captured = _run_headless(
        monkeypatch, capsys, tmp_path, saved={"pom_mode": True}, extra_args=["--no-pom"]
    )
    assert rc == 0
    assert captured["pom_mode"] is False
    assert payload is not None and payload["pom_mode"] is False


# ---------------------------------------------------------------------------
# The shared pipeline entry: stale POM never reaches generation on Free
# ---------------------------------------------------------------------------


def _fake_orchestrator(captured: dict[str, Any]) -> type:
    class FakeOrchestrator:
        last_result = None

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["pom_mode"] = kwargs.get("pom_mode")

        async def run_pipeline(self, **kwargs: Any) -> str:
            return "def test_a(page):\n    pass\n"

    return FakeOrchestrator


def _run_ui_pipeline(monkeypatch: pytest.MonkeyPatch, *, pom_mode: bool) -> dict[str, Any]:
    import src.ui_pipeline as ui_pipeline
    from src.spec_analyzer import TestCondition

    captured: dict[str, Any] = {}
    monkeypatch.setattr(ui_pipeline, "LLMClient", lambda **kwargs: object())
    monkeypatch.setattr(ui_pipeline, "TestOrchestrator", _fake_orchestrator(captured))
    conditions = [
        TestCondition(id="TC-001", type="happy_path", text="c", expected="ok", source="test"),
    ]
    asyncio.run(
        ui_pipeline.run_pipeline(
            user_story="story",
            criteria="1. c",
            provider="openai-local",
            provider_base_url="http://127.0.0.1:9999/v1",
            model_name="fake",
            target_urls=["http://localhost:9999/index.html"],
            consent_mode="auto-dismiss",
            reviewed_conditions=conditions,
            session=ui_pipeline.PipelineSessionState(),
            pom_mode=pom_mode,
        )
    )
    return captured


def test_free_ui_pipeline_forces_flat_even_when_caller_asks_pom(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _free_licence(monkeypatch, tmp_path)
    assert _run_ui_pipeline(monkeypatch, pom_mode=True)["pom_mode"] is False


def test_pro_ui_pipeline_passes_pom_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _pro_licence(monkeypatch, tmp_path)
    assert _run_ui_pipeline(monkeypatch, pom_mode=True)["pom_mode"] is True
