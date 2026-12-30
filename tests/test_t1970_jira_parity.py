"""t-1970 (G4 of the parity spec): the issue (Jira) export tells one story.

Same run, same `report_jira.md` header on the menu, the Streamlit UI and a
headless `tancat run`: one project-key rule (flag, then the saved setting the
menu and the UI edit, then TEST). A refused Jira-ready Markdown report is said in a
sentence wherever it is blocked. CI declares no Jira-ready Markdown report and writes
none (the action exports AITEST_JIRA_EXPORT=0). One that is written is one export in
the usage ledger, like CSV, NDJSON and JUnit.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from src.pipeline_report_service import PipelineReportService
from src.pytest_output_parser import RunResult
from src.report_formats import SURFACE_FORMATS
from tests.apptest_support import APPTEST_TIMEOUT
from tests.test_usage_meter import _paid_license

_CRITERIA = "1. Backpack in cart"
_CODE = "def test_01_backpack(page):\n    pass\n"
_FREE_REFUSAL = "The Jira-ready Markdown report is a Pro feature. Buy a licence at tancat.dev to use it."


@pytest.fixture(autouse=True)
def _free_unlicensed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts free, with the Free cap enforced and the Jira switch on."""
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")
    monkeypatch.delenv("AITEST_JIRA_EXPORT", raising=False)
    for legacy in ("AITEST_LICENSE_KEY", "AITEST_LICENSE_FILE"):
        monkeypatch.delenv(legacy, raising=False)


def _fake_settings(monkeypatch: pytest.MonkeyPatch, saved: dict[str, Any]) -> dict[str, Any]:
    monkeypatch.setattr("src.settings_store.load_setting", lambda key, default=None: saved.get(key, default))
    monkeypatch.setattr("src.settings_store.save_setting", lambda key, value: saved.__setitem__(key, value))
    return saved


def _fake_pipeline(package: Path) -> Callable[..., Awaitable[None]]:
    """A pipeline stand-in: saves a test file and fills the session, no model."""

    async def run(**kwargs: Any) -> None:
        session: Any = kwargs["session"]
        saved = package / "test_eval_001.py"
        saved.write_text(_CODE, encoding="utf-8")
        session.set("pipeline_saved_path", str(saved))
        session.set("pipeline_manifest_path", str(package / "manifest.json"))
        session.set("pipeline_results", _CODE)
        session.set("pipeline_conditions", [_CRITERIA])
        session.set("pipeline_criteria", _CRITERIA)

    return run


def _normalised_report(text: str) -> str:
    """Drop the one timestamp line so two renders can be compared as facts."""
    return re.sub(r"^Generated: .*$", "Generated: <time>", text, flags=re.MULTILINE)


def _three_surface_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> dict[str, str]:
    """Build the Jira report for the same inputs through the three local surfaces."""
    import src.cli.pipeline_runner as pipeline_runner
    from src.cli.headless import _write_reports
    from src.cli.session import create_session
    from src.ui_pipeline import build_report_bundle

    # The menu's report step also writes evidence exports; not this test's subject.
    monkeypatch.setattr(pipeline_runner, "_export_evidence_formats", lambda package: {})

    reports: dict[str, str] = {}

    headless_dir = tmp_path / "headless_pkg"
    headless_dir.mkdir()
    written = _write_reports(str(headless_dir / "test_01.py"), _CRITERIA, _CODE)
    assert written.get("jira"), "headless wrote no report_jira.md"
    reports["headless"] = Path(written.get("jira")).read_text(encoding="utf-8")

    menu_dir = tmp_path / "menu_pkg"
    menu_dir.mkdir()
    session = create_session()
    session.pipeline_results = _CODE
    session.pipeline_saved_path = str(menu_dir / "test_01.py")
    session.pipeline_criteria = _CRITERIA
    session.pipeline_run_result = RunResult()
    pipeline_runner.generate_reports(session)
    capsys.readouterr()
    reports["menu"] = (menu_dir / "report_jira.md").read_text(encoding="utf-8")

    ui_dir = tmp_path / "ui_pkg"
    ui_dir.mkdir()
    bundle = build_report_bundle(
        criteria_text=_CRITERIA,
        generated_code=_CODE,
        run_result=RunResult(),
        saved_path=str(ui_dir / "test_01.py"),
    )
    assert bundle.jira_blocked == ""
    reports["ui"] = Path(bundle.jira_report_path).read_text(encoding="utf-8")
    return reports


# ---------------------------------------------------------------------------
# One project-key rule -> the same report_jira.md header on every surface
# ---------------------------------------------------------------------------


def test_the_three_surfaces_write_the_same_jira_report_header(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _paid_license(monkeypatch, tier="self-serve")
    _fake_settings(monkeypatch, {})

    reports = _three_surface_reports(tmp_path, monkeypatch, capsys)

    for surface, text in reports.items():
        assert "Project: TEST" in text.splitlines(), f"{surface}: no default TEST header"
    normalised = {surface: _normalised_report(text) for surface, text in reports.items()}
    assert normalised["headless"] == normalised["menu"] == normalised["ui"]


def test_the_saved_setting_is_the_same_key_on_every_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The menu field and the UI field edit one setting; headless reads it too."""
    _paid_license(monkeypatch, tier="self-serve")
    saved = _fake_settings(monkeypatch, {"jira_project_key": " pay "})

    reports = _three_surface_reports(tmp_path, monkeypatch, capsys)

    for surface, text in reports.items():
        assert "Project: PAY" in text.splitlines(), f"{surface}: saved setting not used"
    normalised = {surface: _normalised_report(text) for surface, text in reports.items()}
    assert normalised["headless"] == normalised["menu"] == normalised["ui"]
    # Reading the setting does not rewrite it (the surfaces normalise on read).
    assert saved["jira_project_key"] == " pay "


def test_headless_flag_overrides_the_saved_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _paid_license(monkeypatch, tier="self-serve")
    _fake_settings(monkeypatch, {"jira_project_key": "PAY"})
    from src.cli.headless import _write_reports

    package = tmp_path / "pkg"
    package.mkdir()
    written = _write_reports(str(package / "test_01.py"), _CRITERIA, _CODE, jira_project_key="flagkey12399")
    text = Path(written.get("jira")).read_text(encoding="utf-8")
    # 10-character cap, upper-cased - the same normalisation as the setting.
    assert "Project: FLAGKEY123" in text.splitlines()


def test_config_command_sets_and_gets_the_jira_project_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.cli.main import _config_command

    saved = _fake_settings(monkeypatch, {})
    assert _config_command(["set", "jira_project_key", "pay"]) == 0
    assert saved["jira_project_key"] == "PAY"
    capsys.readouterr()
    assert _config_command(["get", "jira_project_key"]) == 0
    assert "jira_project_key = PAY" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# A refused export is said in a sentence on every surface
# ---------------------------------------------------------------------------


def _free_bundle(tmp_path: Path) -> Any:
    package = tmp_path / "free_pkg"
    package.mkdir()
    return PipelineReportService().build_reports(
        criteria_text=_CRITERIA,
        generated_code=_CODE,
        run_result=RunResult(),
        package_dir=str(package),
    )


def test_headless_says_the_refusal_in_text_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import src.cli.headless as headless

    for mode_args in ([], ["--json"]):
        package = tmp_path / ("pkg_json" if mode_args else "pkg_text")
        package.mkdir()
        monkeypatch.setattr(headless, "_run_pipeline_async", _fake_pipeline(package))
        monkeypatch.setattr(headless, "init_storage", lambda **kwargs: None)
        monkeypatch.setenv("AITEST_SELF_TEST", "1")
        args = headless.build_parser().parse_args(
            ["--story", "add one item to the cart", "--url", "http://localhost:8080", *mode_args]
        )
        assert headless.run(args) == 0
        out = capsys.readouterr().out
        if mode_args:
            payload = json.loads(out.strip().splitlines()[-1])
            assert payload["reports_blocked"]["jira"].startswith(_FREE_REFUSAL)
            assert "jira" not in payload["reports"]
        else:
            report_lines = [line.strip() for line in out.splitlines() if "report:" in line.lower()]
            assert not any(
                line.lower().startswith("jira report:") and "not produced" not in line for line in report_lines
            ), report_lines
            assert f"Jira-ready Markdown: not produced - {_FREE_REFUSAL}" in out
        assert not (package / "report_jira.md").exists(), "free tier wrote report_jira.md"


def test_menu_says_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import src.cli.pipeline_runner as pipeline_runner
    from src.cli.session import create_session

    monkeypatch.setattr(pipeline_runner, "_export_evidence_formats", lambda package: {})
    _fake_settings(monkeypatch, {})
    package = tmp_path / "menu_pkg"
    package.mkdir()
    session = create_session()
    session.pipeline_results = _CODE
    session.pipeline_saved_path = str(package / "test_01.py")
    session.pipeline_criteria = _CRITERIA
    session.pipeline_run_result = RunResult()
    pipeline_runner.generate_reports(session)
    out = capsys.readouterr().out
    assert "not produced" in out
    assert _FREE_REFUSAL in out
    assert not (package / "report_jira.md").exists()


def test_ui_stores_the_refusal_and_shows_it_as_a_warning(tmp_path: Path) -> None:
    from src.ui_pipeline import PipelineSessionState, store_report_bundle

    bundle = _free_bundle(tmp_path)
    assert bundle.jira_report == ""
    assert bundle.jira_blocked.startswith(_FREE_REFUSAL)
    assert not (tmp_path / "free_pkg" / "report_jira.md").exists()

    state = PipelineSessionState({})
    store_report_bundle(bundle, state)
    assert state.get("pipeline_jira_blocked") == bundle.jira_blocked

    def _panel() -> None:  # pragma: no cover - executed by AppTest
        from src.ui.ui_downloads import RenderDownloads

        RenderDownloads.render()

    at = AppTest.from_function(_panel, default_timeout=APPTEST_TIMEOUT)
    at.session_state["pipeline_jira_blocked"] = state.get("pipeline_jira_blocked")
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception
    assert [w.value for w in at.warning] == [f"Jira-ready Markdown: not produced - {bundle.jira_blocked}"]


# ---------------------------------------------------------------------------
# CI declares no Jira report and writes none
# ---------------------------------------------------------------------------


def test_ci_declares_no_jira_and_the_action_switches_it_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    action = (Path(__file__).resolve().parent.parent / "action" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "export AITEST_JIRA_EXPORT=0" in action
    assert "jira" not in SURFACE_FORMATS["ci_action"]

    _paid_license(monkeypatch, tier="self-serve")
    _fake_settings(monkeypatch, {})
    monkeypatch.setenv("AITEST_JIRA_EXPORT", "0")
    package = tmp_path / "ci_pkg"
    package.mkdir()
    from src.cli.headless import _write_reports

    written = _write_reports(str(package / "test_eval_001.py"), _CRITERIA, _CODE)
    assert "jira" not in written.paths or not written.get("jira")
    assert written.blocked == {}
    assert not (package / "report_jira.md").exists()
    # The formats CI does declare are still written.
    assert written.get("json") and Path(written.get("json")).is_file()
    assert written.get("html") and Path(written.get("html")).is_file()


# ---------------------------------------------------------------------------
# A written Jira report is one export in the ledger
# ---------------------------------------------------------------------------


def test_written_jira_report_is_recorded_as_an_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _paid_license(monkeypatch, tier="self-serve")
    _fake_settings(monkeypatch, {})
    from src.ui_pipeline import build_report_bundle

    package = tmp_path / "pkg"
    package.mkdir()
    bundle = build_report_bundle(
        criteria_text=_CRITERIA,
        generated_code=_CODE,
        run_result=RunResult(),
        saved_path=str(package / "test_01.py"),
    )
    ledger = json.loads((tmp_path / "usage_ledger.json").read_text(encoding="utf-8"))
    jira_entries = [e for e in ledger.get("exports", []) if e.get("format") == "jira"]
    assert len(jira_entries) == 1
    assert jira_entries[0]["output"] == str(bundle.jira_report_path)


def test_refused_jira_report_is_not_recorded_as_an_export(tmp_path: Path) -> None:
    _free_bundle(tmp_path)
    ledger_path = tmp_path / "usage_ledger.json"
    if ledger_path.exists():
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        assert not [e for e in ledger.get("exports", []) if e.get("format") == "jira"]
