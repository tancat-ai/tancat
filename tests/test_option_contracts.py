"""Option-value contract fixes: headless saved defaults, labels, and small CLI choices."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from src.cli import headless, menu_renderer
from src.cli.session import create_session
from src.pipeline_models import ExportMode
from src.settings_store import save_setting
from src.test_plan import (
    PLAN_INTENT_COLUMN_HELP,
    PLAN_INTENT_COLUMN_LABEL,
    PLAN_SRC_COLUMN_HELP,
    PLAN_SRC_COLUMN_LABEL,
    PLAN_TYPE_COLUMN_HELP,
    PLAN_TYPE_COLUMN_LABEL,
    TestPlan,
)
from src.test_table import ACTION_HINT_COLUMN_HELP, ACTION_HINT_COLUMN_LABEL, TestRow, TestTable
from tests.apptest_support import APPTEST_TIMEOUT


def _pro_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An active Pro licence cache on a test path, so the POM paths are allowed."""
    import json
    from datetime import date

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
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


def _run_headless(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    *,
    saved: dict[str, Any] | None = None,
    extra_args: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Run tancat run with the pipeline and report writer stubbed, capturing arguments."""
    captured: dict[str, Any] = {}
    reports: dict[str, Any] = {}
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

    def fake_write_reports(
        saved_path: str,
        criteria_text: str,
        code: str,
        *,
        jira_project_key: str = "",
    ) -> headless.WrittenReports:
        reports.update(
            saved_path=saved_path,
            criteria_text=criteria_text,
            jira_project_key=jira_project_key,
        )
        return headless.WrittenReports()

    monkeypatch.setattr(headless, "_run_pipeline_async", fake_pipeline)
    monkeypatch.setattr(headless, "_write_reports", fake_write_reports)
    monkeypatch.setenv("AITEST_SELF_TEST", "1")

    rc = headless.main(
        [
            "--story",
            "story",
            "--url",
            "http://localhost:8781/",
            "--workspace",
            "ws",
            "--json",
            *(extra_args or []),
        ]
    )
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0, out
    return captured, reports, json.loads(out[-1])


def test_headless_uses_saved_pom_and_consent_without_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _pro_licence(monkeypatch, tmp_path)
    captured, _reports, payload = _run_headless(
        monkeypatch,
        capsys,
        tmp_path,
        saved={"pom_mode": True, "consent_mode": "leave-as-is"},
    )
    assert captured["pom_mode"] is True
    assert captured["consent_mode"] == "leave-as-is"
    assert payload["pom_mode"] is True


def test_headless_flags_override_saved_pom_and_consent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    captured, _reports, payload = _run_headless(
        monkeypatch,
        capsys,
        tmp_path,
        saved={"pom_mode": True, "consent_mode": "leave-as-is"},
        extra_args=["--no-pom", "--consent-mode", "auto-dismiss"],
    )
    assert captured["pom_mode"] is False
    assert captured["consent_mode"] == "auto-dismiss"
    assert payload["pom_mode"] is False


def test_headless_positive_pom_criteria_and_jira_project_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _pro_licence(monkeypatch, tmp_path)
    captured, reports, payload = _run_headless(
        monkeypatch,
        capsys,
        tmp_path,
        saved={},
        extra_args=["--pom", "--criteria", "1. Login succeeds", "--jira-project-key", "PAY"],
    )
    assert captured["pom_mode"] is True
    assert captured["criteria"] == "1. Login succeeds"
    assert reports["jira_project_key"] == "PAY"
    assert payload["pom_mode"] is True


def test_saved_pom_and_consent_round_trip_to_cli_session_and_headless(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _pro_licence(monkeypatch, tmp_path)
    monkeypatch.setattr("src.settings_store._settings_path", lambda: tmp_path / "settings.enc")
    save_setting("pom_mode", True)
    save_setting("consent_mode", "leave-as-is")

    session = create_session()
    assert session.pom_mode is True
    assert session.consent_mode == "leave-as-is"

    captured, _reports, _payload = _run_headless(monkeypatch, capsys, tmp_path)
    assert captured["pom_mode"] is True
    assert captured["consent_mode"] == "leave-as-is"


def test_collect_urls_has_no_single_item_url_source_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_menu(*args: Any, **kwargs: Any) -> int:
        raise AssertionError("collect_urls must not show a URL source menu")

    monkeypatch.setattr(menu_renderer, "print_menu", fail_menu)
    monkeypatch.setattr(menu_renderer, "read_optional", lambda prompt, default="": "https://shop.example.com/")
    monkeypatch.setattr(menu_renderer, "nav_input", lambda: "")
    assert menu_renderer.collect_urls() == ("https://shop.example.com/", "")


def test_remove_saved_key_returns_to_menu_without_prompting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    deleted: list[str] = []
    monkeypatch.setattr("src.secure_config.load_key", lambda provider: "sk-saved-key")
    monkeypatch.setattr("src.secure_config.delete_key", lambda provider: deleted.append(provider))
    monkeypatch.setattr(menu_renderer, "print_menu", lambda *args, **kwargs: 2)

    def no_prompt(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("Remove saved key must not prompt for a new key")

    monkeypatch.setattr("getpass.getpass", no_prompt)
    assert menu_renderer._prompt_openai_api_key("openai") == ""
    assert deleted == ["openai"]
    out = capsys.readouterr().out
    assert "Saved key removed" in out
    assert "Returning to the previous menu" in out


def test_configure_llm_stops_after_removing_saved_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(menu_renderer, "print_menu", lambda *args, **kwargs: 3)
    monkeypatch.setattr(menu_renderer, "_prompt_openai_api_key", lambda provider: "")

    def fail_models(*args: Any, **kwargs: Any) -> list[str]:
        raise AssertionError("cancelled configuration must not continue to model listing")

    monkeypatch.setattr(menu_renderer, "_get_available_models", fail_models)
    assert menu_renderer.configure_llm("ollama", "http://old", "old-model") == (
        "ollama",
        "http://old",
        "old-model",
    )
    assert "previous LLM settings kept" in capsys.readouterr().out


def test_plan_and_test_table_labels_are_truthful(capsys: pytest.CaptureFixture[str]) -> None:
    from src.cli import pipeline_runner

    assert PLAN_TYPE_COLUMN_LABEL == "Type (metadata)"
    assert "does not use it to generate tests" in PLAN_TYPE_COLUMN_HELP
    assert "fallback" in PLAN_INTENT_COLUMN_LABEL
    assert "fallback" in PLAN_INTENT_COLUMN_HELP
    assert PLAN_SRC_COLUMN_LABEL == "Source kind (metadata)"
    assert "does not change the generated test" in PLAN_SRC_COLUMN_HELP
    assert ACTION_HINT_COLUMN_LABEL == "Action hint"
    assert "does not select a Playwright method" in ACTION_HINT_COLUMN_HELP

    condition_fields = {name: label for name, label, _ in pipeline_runner._CONDITION_FIELDS}
    assert condition_fields["type"] == PLAN_TYPE_COLUMN_LABEL
    assert condition_fields["intent"] == PLAN_INTENT_COLUMN_LABEL
    assert condition_fields["src"] == PLAN_SRC_COLUMN_LABEL
    row_fields = {name: label for name, label, _ in pipeline_runner._ROW_FIELDS}
    assert row_fields["expected_action"] == ACTION_HINT_COLUMN_LABEL

    plan = TestPlan.from_conditions(
        story_ref="story_x",
        sprint="Backlog",
        conditions=[],
    )
    pipeline_runner._display_conditions_table(plan)
    assert "No requirements to show" in capsys.readouterr().out

    table = TestTable(rows=[TestRow(id="T01", condition_ref="TC01", intent="Filter A-Z", expected_action="SELECT")])
    pipeline_runner._display_test_rows_table(table)
    out = capsys.readouterr().out
    assert "These are the checks TanCat will build tests for." in out


def _render_run_fix_export(package_path: str) -> None:
    import streamlit as st

    from src.ui.streamlit_app import _init_session_state, run_fix_page

    _init_session_state()
    st.session_state["pipeline_saved_path"] = package_path
    st.session_state["pipeline_results"] = "def test_demo(page):\n    pass\n"
    st.session_state["pipeline_criteria"] = "1. Demo works"
    run_fix_page()


def test_export_mode_selectbox_controls_export_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    calls: list[ExportMode] = []

    def fake_export(*, export_mode: ExportMode, **kwargs: Any) -> SimpleNamespace:
        calls.append(export_mode)
        return SimpleNamespace(export_dir=str(tmp_path / "exported"), test_files=["test_demo.py"], page_objects=[])

    monkeypatch.setattr("src.export_service.export_clean_suite", fake_export)
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_run_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.settings_store.load_setting", lambda key, default=None: default)

    at = AppTest.from_function(_render_run_fix_export, args=(str(package),), default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    export_box = next(box for box in at.selectbox if box.label == "Export Mode")
    assert list(export_box.options) == ["Flat (inline locators)", "POM (page-object modules)"]

    export_box.select_index(1)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    next(button for button in at.button if button.label == "Export Clean Package").click()
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert calls[-1] == ExportMode.POM

    export_box = next(box for box in at.selectbox if box.label == "Export Mode")
    export_box.select_index(0)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    next(button for button in at.button if button.label == "Export Clean Package").click()
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert calls[-1] == ExportMode.FLAT


def test_pom_help_keeps_off_by_default_and_precedence() -> None:
    parser = headless.build_parser()
    action = next(a for a in parser._actions if getattr(a, "dest", "") == "pom")
    help_text = " ".join((action.help or "").split())
    assert "off by default" in help_text
    assert "Precedence" in help_text
    assert "saved pom_mode" in help_text


def test_action_entrypoint_pins_no_pom_and_consent() -> None:
    script = (Path(__file__).resolve().parents[1] / "action" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "--no-pom" in script
    assert "--consent-mode auto-dismiss" in script
