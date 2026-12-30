"""j-0576: Export Clean Package works from a saved test-file path; Jira key is Pro-only.

The Run & Fix export panel used to pass pipeline_saved_path (a test FILE) to
export_clean_suite, whose stub guard globbed test_*.py inside that file and found
nothing. It also showed the Jira Project Key field on Free while the Jira-ready
Markdown download was disabled as Pro-only.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src.export_service import ExportResult, export_clean_suite, resolve_source_package_dir
from src.pipeline_models import ExportMode
from src.usage_meter import JIRA_REQUIRES_PRO_MESSAGE
from tests.apptest_support import APPTEST_TIMEOUT

TEST_CODE = """\
from playwright.sync_api import Page, expect
import pytest

@pytest.mark.evidence(condition_ref="TC01.01", story_ref="S01")
def test_tc01_01_home(page: Page, evidence_tracker):
    evidence_tracker.navigate("http://example.test/", expected_page="http://example.test/")
    expect(page).to_have_url("http://example.test/")
"""


def _make_generated_package(tmp_path: Path) -> tuple[Path, Path]:
    package = tmp_path / "runs" / "run-1" / "package"
    package.mkdir(parents=True)
    (package.parent / "run.json").write_text(
        json.dumps({"run_id": "run-1", "kind": "generate", "workspace": "default"}), encoding="utf-8"
    )
    (package / "package_manifest.json").write_text(
        json.dumps(
            {
                "package_name": "package",
                "run_id": "run-1",
                "created_at": "2026-12-28T10:00:00",
                "source_story": "As a customer I want to order a loaf from Riverstone Bakery.",
                "starting_url": "http://example.test/",
                "additional_urls": [],
                "provider": "openai-local",
                "model": "llama",
                "generated_test_files": ["test_flow.py"],
                "page_object_files": [],
                "scrape_manifest_path": "",
                "reports": [],
                "evidence_paths": [],
                "run_results_count": 0,
                "last_run_at": "",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    test_file = package / "test_flow.py"
    test_file.write_text(TEST_CODE, encoding="utf-8")
    return package, test_file


def _write_pro_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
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


def _write_free_licence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))
    monkeypatch.setenv("AITEST_ENFORCE_FREE_TIER", "1")


def _render_run_fix(saved_path: str) -> None:  # pragma: no cover - executed by AppTest
    import streamlit as st

    from src.storage import reset_storage
    from src.ui.streamlit_app import _init_session_state, run_fix_page

    reset_storage()
    _init_session_state()
    st.session_state["pipeline_saved_path"] = saved_path
    st.session_state["pipeline_results"] = "def test_demo(page):\n    pass\n"
    st.session_state["pipeline_criteria"] = "1. Order a loaf"
    run_fix_page()


def _ui_app(monkeypatch: pytest.MonkeyPatch, saved_path: Path) -> AppTest:
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_run_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.ui.streamlit_app.load_setting", lambda key, default=None: default)
    monkeypatch.setattr("src.ui.streamlit_app.save_setting", lambda key, value: None)
    at = AppTest.from_function(_render_run_fix, args=(str(saved_path),), default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    return at


# ---------------------------------------------------------------------------
# 1. Export Clean Package: test-file path and package-dir path both work
# ---------------------------------------------------------------------------


def test_resolve_source_package_dir_accepts_file_and_directory(tmp_path: Path) -> None:
    package, test_file = _make_generated_package(tmp_path)
    assert resolve_source_package_dir(test_file) == package
    assert resolve_source_package_dir(package) == package
    with pytest.raises(FileNotFoundError):
        resolve_source_package_dir(tmp_path / "missing")


@pytest.mark.parametrize("source_is_file", [True, False])
def test_export_clean_suite_exports_real_generated_package_from_either_path(
    tmp_path: Path, source_is_file: bool
) -> None:
    package, test_file = _make_generated_package(tmp_path)
    source = test_file if source_is_file else package
    result = export_clean_suite(
        source_package_dir=source,
        export_mode=ExportMode.FLAT,
        output_base_dir=str(tmp_path / "exported_tests"),
        story_slug="order_loaf",
    )
    assert isinstance(result, ExportResult)
    exported = Path(result.export_dir) / "test_flow.py"
    assert exported.is_file(), result.summary()
    text = exported.read_text(encoding="utf-8")
    assert "def test_tc01_01_home" in text
    assert "evidence_tracker" not in text
    assert "@pytest.mark.evidence" not in text
    assert (Path(result.export_dir) / "conftest.py").is_file()
    assert Path(result.readme).is_file()


def test_run_fix_ui_exports_from_a_saved_test_file_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_free_licence(monkeypatch, tmp_path)
    _package, test_file = _make_generated_package(tmp_path)
    for _name in (
        "TANCAT_STORAGE_ROOT",
        "AITEST_STORAGE_ROOT",
        "TANCAT_DEV_STORAGE",
        "TANCAT_WORKSPACE",
        "WORKSPACE",
    ):
        monkeypatch.delenv(_name, raising=False)
    monkeypatch.setenv("TANCAT_ARTEFACTS_ROOT", str(tmp_path / "artefacts"))
    at = _ui_app(monkeypatch, test_file)
    assert not at.exception, at.exception

    button = next(button for button in at.button if button.label == "Export Clean Package")
    button.click()
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception
    assert not at.error, [error.value for error in at.error]

    exported_files = list((tmp_path / "artefacts" / "exported_tests").glob("*/test_flow.py"))
    assert len(exported_files) == 1, list((tmp_path / "artefacts" / "exported_tests").glob("*"))
    text = exported_files[0].read_text(encoding="utf-8")
    assert "def test_tc01_01_home" in text
    assert "evidence_tracker" not in text


# ---------------------------------------------------------------------------
# 2. Jira Project Key: short Pro line on Free; field on Pro
# ---------------------------------------------------------------------------


def test_run_fix_ui_hides_jira_key_on_free_with_one_short_pro_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_free_licence(monkeypatch, tmp_path)
    _package, test_file = _make_generated_package(tmp_path)
    at = _ui_app(monkeypatch, test_file)
    assert not at.exception, at.exception

    labels = [field.label for field in at.text_input]
    assert "Jira Project Key" not in labels, labels
    captions = [caption.value for caption in at.caption]
    assert any(JIRA_REQUIRES_PRO_MESSAGE in text for text in captions), captions


def test_run_fix_ui_keeps_jira_key_on_pro(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_pro_licence(monkeypatch, tmp_path)
    _package, test_file = _make_generated_package(tmp_path)
    monkeypatch.setattr(
        "src.ui.streamlit_app.load_setting",
        lambda key, default=None: {"jira_project_key": "PAY"}.get(key, default),
    )
    monkeypatch.setattr("src.ui.streamlit_app.save_setting", lambda key, value: None)
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_packages", lambda *a, **k: [])
    monkeypatch.setattr("src.pipeline_artifact_manager.find_existing_run_packages", lambda *a, **k: [])
    at = AppTest.from_function(_render_run_fix, args=(str(test_file),), default_timeout=APPTEST_TIMEOUT)
    at.run(timeout=APPTEST_TIMEOUT)
    assert not at.exception, at.exception

    field = next((widget for widget in at.text_input if widget.label == "Jira Project Key"), None)
    assert field is not None
    assert field.value == "PAY"
    captions = [caption.value for caption in at.caption]
    assert not any("Jira Project Key is a Pro feature" in text for text in captions), captions
