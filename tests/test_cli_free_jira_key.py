"""j-0584: the CLI menu hides the Pro-only Jira Project Key on Free.

The UI hides the field on Free behind one short Pro line, and Jira-ready
Markdown export is refused by the usage meter. The CLI menu used to offer
`Jira Project Key` on Free anyway and let it save a key. Free now sees no
actionable menu item and no stale saved key; Pro keeps the menu item and flow.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from src.cli import main as cli_main
from src.cli.session import Session, create_session
from src.usage_meter import (
    JIRA_REQUIRES_PRO_MESSAGE,
    FreeTierLimitError,
    UsageMeter,
    jira_key_allowed,
)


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


def _run_menu(
    monkeypatch: pytest.MonkeyPatch,
    session: Session,
    picks: list[Any],
    saved: dict[str, Any],
) -> tuple[int, list[list[str]]]:
    monkeypatch.setattr(cli_main, "create_session", lambda: session)
    monkeypatch.setattr(cli_main, "_apply_session_llm_config", lambda _session: None)
    monkeypatch.setattr(cli_main, "_apply_project_storage", lambda: None)
    monkeypatch.setattr(cli_main, "_offer_found_endpoint", lambda _session: None)
    monkeypatch.setattr(cli_main, "pause_nav", lambda: None)
    monkeypatch.setattr(cli_main, "save_setting", lambda key, value: saved.__setitem__(key, value))
    monkeypatch.setattr(cli_main, "load_setting", lambda key, default=None: saved.get(key, default))
    remaining = iter(picks)
    seen: list[list[str]] = []

    def fake_print_menu(options: list[str], *args: object, **kwargs: object) -> int:
        seen.append(list(options))
        pick = next(remaining)
        if isinstance(pick, int):
            return pick
        return options.index(pick)

    monkeypatch.setattr(cli_main, "print_menu", fake_print_menu)
    return asyncio.run(cli_main.interactive_session()), seen


def test_jira_pro_message_is_one_neutral_sentence() -> None:
    assert JIRA_REQUIRES_PRO_MESSAGE == (
        "Jira Project Key is a Pro feature - request a licence key at tancat.dev and activate it."
    )
    assert "Account" not in JIRA_REQUIRES_PRO_MESSAGE
    assert "Settings" not in JIRA_REQUIRES_PRO_MESSAGE
    assert ". " not in JIRA_REQUIRES_PRO_MESSAGE


def test_jira_key_allowed_reads_the_pro_claim_and_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    assert jira_key_allowed() is False

    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "0")
    assert jira_key_allowed() is True

    _pro_licence(monkeypatch, tmp_path)
    assert jira_key_allowed() is True


def test_free_create_session_drops_a_stale_saved_jira_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    saved = {"jira_project_key": "PAY"}
    monkeypatch.setattr("src.cli.session.load_setting", lambda key, default=None: saved.get(key, default))
    monkeypatch.setattr("src.settings_store.load_setting", lambda key, default=None: saved.get(key, default))
    assert create_session().jira_project_key == "TEST"


def test_pro_create_session_keeps_the_saved_jira_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _pro_licence(monkeypatch, tmp_path)
    saved = {"jira_project_key": "PAY"}
    monkeypatch.setattr("src.cli.session.load_setting", lambda key, default=None: saved.get(key, default))
    monkeypatch.setattr("src.settings_store.load_setting", lambda key, default=None: saved.get(key, default))
    assert create_session().jira_project_key == "PAY"


def test_free_cli_menu_hides_jira_item_and_shows_one_neutral_pro_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _free_licence(monkeypatch, tmp_path)
    session = Session(
        raw_requirements="As a user I want to sign in and see my account.",
        starting_url="https://example.com/",
        jira_project_key="PAY",
    )
    saved: dict[str, Any] = {}

    rc, seen = _run_menu(monkeypatch, session, [-1], saved)
    out = capsys.readouterr().out

    assert rc == 0
    assert "Jira Project Key" not in seen[-1]
    assert "Build Requirements" in seen[-1]
    assert "Build Living Test Plan" not in seen[-1]
    assert "Jira Project Key" not in "\n".join(f"[{i + 1}] {item}" for i, item in enumerate(seen[-1]))
    assert "Jira :" not in out
    assert "PAY" not in out
    assert out.count(JIRA_REQUIRES_PRO_MESSAGE) == 1
    assert "Account" not in out
    assert "Settings" not in out
    assert (
        "Your story, URL and requirements are not saved between runs; your LLM settings, consent mode and POM mode are."
    ) in out
    assert "Jira key" not in out
    assert saved == {}


def test_pro_cli_menu_keeps_jira_item_and_saves_the_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _pro_licence(monkeypatch, tmp_path)
    session = Session(
        raw_requirements="As a user I want to sign in and see my account.",
        starting_url="https://example.com/",
        jira_project_key="PAY",
    )
    saved: dict[str, Any] = {}
    monkeypatch.setattr(cli_main, "read_optional", lambda prompt, default="": "pay2")

    rc, seen = _run_menu(monkeypatch, session, ["Jira Project Key", -1], saved)
    out = capsys.readouterr().out

    assert rc == 0
    assert "Jira Project Key" in seen[-1]
    assert "Jira : PAY" in out
    assert JIRA_REQUIRES_PRO_MESSAGE not in out
    assert session.jira_project_key == "PAY2"
    assert saved == {"jira_project_key": "PAY2"}
    assert "Jira project key set to 'PAY2'" in out
    assert (
        "Your story, URL and requirements are not saved between runs; "
        "your LLM settings, consent mode, POM mode and the Jira key are."
    ) in out


def test_free_menu_refuses_to_save_if_the_jira_item_is_somehow_reached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Defence in depth: even a menu that offered the item cannot save on Free."""
    _free_licence(monkeypatch, tmp_path)
    session = Session(
        raw_requirements="As a user I want to sign in and see my account.",
        starting_url="https://example.com/",
    )
    saved: dict[str, Any] = {}
    checks = iter([True, False, False])
    monkeypatch.setattr("src.usage_meter.jira_key_allowed", lambda: next(checks, False))
    monkeypatch.setattr(
        cli_main,
        "read_optional",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("the key prompt must not open on Free")),
    )

    rc, _seen = _run_menu(monkeypatch, session, ["Jira Project Key", -1], saved)
    out = capsys.readouterr().out

    assert rc == 0
    assert saved == {}
    assert JIRA_REQUIRES_PRO_MESSAGE in out


def test_free_export_still_refuses_with_a_stale_saved_jira_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _free_licence(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "src.settings_store.load_setting", lambda key, default=None: {"jira_project_key": "PAY"}.get(key, default)
    )
    meter = UsageMeter(
        run_db_path=tmp_path / "run_results.sqlite",
        ledger_path=tmp_path / "usage_ledger.json",
        storage_root=tmp_path,
        env={"AITEST_ENFORCE_FREE_TIER": "1"},
    )
    with pytest.raises(FreeTierLimitError) as caught:
        meter.assert_export_allowed("jira")
    assert "The Jira-ready Markdown report requires a paid tier." in str(caught.value)
