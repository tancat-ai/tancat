"""t-2235: Settings page and the trimmed sidebar.

Presentation/navigation only: every existing setting stays reachable and
persists through the same settings-store keys.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.errors import AppTestError

from src.licensing.activation import Activation
from src.usage_meter import POM_REQUIRES_PRO_MESSAGE
from tests.apptest_support import APPTEST_TIMEOUT
from tests.streamlit_app_test_helpers import CHECK_LLM_BUTTON, build_sidebar_app


def _render_settings_page() -> None:  # pragma: no cover - executed by AppTest
    from src.ui.ui_sidebar import SettingsPage as Page

    Page.render()


def _pro_activation() -> Activation:
    """An active Pro licence cache, so the Pro POM paths are available."""
    created = date.today().isoformat()
    return Activation(
        key="00000-00000-00000-00000-00000",
        instance_id="lki_test",
        instance_name="test",
        status="active",
        created_at=f"{created}T00:00:00+00:00",
        expires_at="",
        activation_limit=1,
        last_checked=f"{created}T00:00:00+00:00",
        tier="pro",
    )


@contextmanager
def _settings_store(
    initial: dict[str, Any] | None = None,
    *,
    licence: Activation | None = None,
    missing_pdf_ocr: bool = False,
) -> Iterator[dict[str, Any]]:
    store: dict[str, Any] = dict(initial or {})

    def fake_load() -> dict[str, Any]:
        return dict(store)

    def fake_save(data: dict[str, Any]) -> None:
        store.clear()
        store.update(data)

    with (
        patch("src.settings_store._load_settings", side_effect=fake_load),
        patch("src.settings_store._save_settings", side_effect=fake_save),
        patch("src.licensing.activation.load", return_value=(licence, None, "")),
        patch("src.rag_bundled.store_stats", return_value={"learned": 2, "golden": 4, "doc": 3, "total": 9}),
        patch(
            "src.flow_memory.FlowMemoryStore.stats",
            return_value={
                "patterns": 2,
                "sites": 1,
                "cross_site": 0,
                "suite_chains": 1,
                "within_test": 1,
                "last_learned_at": "",
                "path": "memory",
            },
        ),
    ):
        if missing_pdf_ocr:
            with (
                patch("src.ocr_backends.PyMuPDFBackend.available", new_callable=PropertyMock, return_value=False),
                patch(
                    "src.ocr_backends.RapidOCRBackend.engine_available", new_callable=PropertyMock, return_value=False
                ),
                patch(
                    "src.ocr_backends.UnlimitedOCRBackend.engine_available",
                    new_callable=PropertyMock,
                    return_value=False,
                ),
                patch("src.pdf_ingest.pdf_reader_available", return_value=False),
            ):
                yield store
        else:
            with (
                patch("src.ui.ui_sidebar._ocr_backend_choices", return_value=(["auto", "cpu", "power"], [])),
                patch("src.pdf_ingest.pdf_reader_available", return_value=True),
            ):
                yield store


def _app_settings(
    initial: dict[str, Any] | None = None,
    *,
    licence: Activation | None = None,
    missing_pdf_ocr: bool = False,
) -> tuple[AppTest, dict[str, Any], Any]:
    """Return (AppTest, live store dict, context manager still open).

    The caller must close the context manager after running the app.
    """
    ctx = _settings_store(initial, licence=licence, missing_pdf_ocr=missing_pdf_ocr)
    store = ctx.__enter__()
    try:
        at = AppTest.from_function(_render_settings_page, default_timeout=APPTEST_TIMEOUT)
    except Exception:
        ctx.__exit__(None, None, None)
        raise
    return at, store, ctx


class TestSettingsPage:
    def test_has_five_named_sections_and_plain_what_this_changes_lines(self) -> None:
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            subheaders = [row.value for row in at.subheader]
            assert subheaders == [
                "Generation",
                "Learning & memory",
                "Learned Locators",
                "Learned Page Flows",
                "Browser & OCR",
                "Data & storage",
                "Account",
            ], subheaders
            what_changes = [cap.value for cap in at.caption if cap.value.startswith("What this changes:")]
            assert len(what_changes) == 5, what_changes
            # Settings stay on the page itself; only the IT environment-variable
            # notes sit behind a collapsed expander.
            assert [box.label for box in at.expander] == ["Advanced: environment variables (IT / air-gapped setups)"]
            assert at.expander[0].proto.expanded is False
        finally:
            ctx.__exit__(None, None, None)

    def test_generation_pom_free_is_locked_labelled_pro_and_cannot_turn_on(self) -> None:
        at, store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            toggle = at.toggle[0]
            assert toggle.label == "Page Object Model (Pro)"
            assert toggle.value is False
            assert toggle.disabled is True
            captions = [cap.value for cap in at.caption]
            assert any("Current: Flat" in text for text in captions), captions
            assert any("Flat keeps locators inline" in text for text in captions), captions
            assert any("Page Object Model puts reusable page classes" in text for text in captions), captions
            assert any(POM_REQUIRES_PRO_MESSAGE in text for text in captions), captions
            assert not any("activate it in Account" in text for text in captions), captions
            assert "Account" not in POM_REQUIRES_PRO_MESSAGE, POM_REQUIRES_PRO_MESSAGE
            assert ". " not in POM_REQUIRES_PRO_MESSAGE, POM_REQUIRES_PRO_MESSAGE
            assert "Pro feature" in POM_REQUIRES_PRO_MESSAGE and "activate it" in POM_REQUIRES_PRO_MESSAGE
            assert not any("does not lock the switch" in text for text in captions), captions

            with pytest.raises(AppTestError):
                toggle.set_value(True)
            assert at.toggle[0].value is False
            assert store.get("pom_mode") is not True
        finally:
            ctx.__exit__(None, None, None)

    def test_generation_pom_defaults_off_and_saves_through_the_same_setting(self) -> None:
        at, store, ctx = _app_settings(licence=_pro_activation())
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            toggle = at.toggle[0]
            assert toggle.label == "Page Object Model"
            assert toggle.disabled is False
            assert toggle.value is False
            captions = [cap.value for cap in at.caption]
            assert any("Current: Flat" in text for text in captions), captions
            assert any("Flat keeps locators inline" in text for text in captions), captions
            assert any("Page Object Model puts reusable page classes" in text for text in captions), captions

            toggle.set_value(True)
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            assert at.toggle[0].value is True
            assert store.get("pom_mode") is True
            captions = [cap.value for cap in at.caption]
            assert any("Current: Page Object Model" in text for text in captions), captions

            at.toggle[0].set_value(False)
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            assert at.toggle[0].value is False
            assert store.get("pom_mode") is False
            captions = [cap.value for cap in at.caption]
            assert any("Current: Flat" in text for text in captions), captions
        finally:
            ctx.__exit__(None, None, None)

    def test_learning_counts_and_prune_actions_are_visible_not_hidden(self) -> None:
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            captions = " ".join(cap.value for cap in at.caption)
            assert "**From your runs:** 2" in captions
            assert "**Total stored:** 9" in captions
            assert "**Routes learned:** 2" in captions, captions
            buttons = [button.label for button in at.button]
            assert "Clear learned locators" in buttons, buttons
            assert "Clear learned page flows" in buttons, buttons
        finally:
            ctx.__exit__(None, None, None)

    def test_ocr_choices_use_auto_cpu_power_names_and_save_the_same_key(self) -> None:
        at, store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            box = at.selectbox[0]
            assert box.label == "How PDFs are read"
            assert [label.split(" - ")[0] for label in box.options] == ["Automatic", "CPU", "Power"], box.options
            captions = [cap.value for cap in at.caption]
            assert any("Engine in use:" in text for text in captions), captions
            assert not any("OCR_BACKEND" in text for text in captions), captions
            assert not any("PLAYWRIGHT_BROWSERS_PATH" in text for text in captions), captions
            box.select_index(2)
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            assert store.get("ocr_backend") == "power"
        finally:
            ctx.__exit__(None, None, None)

    def test_missing_pdf_and_ocr_warn_once_with_no_developer_commands(self) -> None:
        """j-0575: missing extras show one plain warning per missing feature, not install commands."""
        at, _store, ctx = _app_settings(missing_pdf_ocr=True)
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            warnings = [row.value for row in at.warning]
            pdf_warnings = [text for text in warnings if "cannot read PDFs" in text]
            assert len(pdf_warnings) == 1, warnings
            assert len([text for text in warnings if "CPU OCR engine is not installed" in text]) == 1, warnings
            shown = " ".join(warnings + [row.value for row in at.caption] + [row.value for row in at.error])
            for developer_phrase in ("uv sync", "pip install", "--extra", "pypdfium2", "pdfplumber", "rapidocr"):
                assert developer_phrase not in shown, f"Settings shows developer detail: {developer_phrase!r}"
            assert "How PDFs are read" not in [box.label for box in at.selectbox]
        finally:
            ctx.__exit__(None, None, None)

    def test_environment_variables_are_in_a_collapsed_it_expander(self) -> None:
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            captions = [cap.value for cap in at.caption]
            assert not any("OCR_BACKEND" in text for text in captions), captions
            assert not any("PLAYWRIGHT_BROWSERS_PATH" in text for text in captions), captions
            assert not any("TANCAT_STORAGE_ROOT" in text for text in captions), captions
            assert not any("TANCAT_ARTEFACTS_ROOT" in text for text in captions), captions
            assert not any("Advanced environment overrides" in text for text in captions), captions

            expanders = [box.label for box in at.expander]
            assert expanders == ["Advanced: environment variables (IT / air-gapped setups)"], expanders
            advanced = at.expander[0]
            assert advanced.proto.expanded is False
            notes = " ".join(markdown.value for markdown in advanced.markdown)
            assert "OCR_BACKEND=auto|cpu|power" in notes
            assert "PLAYWRIGHT_BROWSERS_PATH" in notes
            assert "TANCAT_STORAGE_ROOT" in notes
            assert "TANCAT_ARTEFACTS_ROOT" in notes
            assert "These are set before launch by IT or air-gapped setups and are not needed for normal use." in notes
        finally:
            ctx.__exit__(None, None, None)

    def test_browser_folder_line_only_when_playwright_path_is_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            assert not any("Browser folder:" in cap.value for cap in at.caption)
            assert not any("default Playwright browser folder" in cap.value for cap in at.caption)
        finally:
            ctx.__exit__(None, None, None)

        custom_path = "C:/custom/playwright-browsers"
        monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", custom_path)
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            captions = [cap.value for cap in at.caption]
            assert any(f"Browser folder: `{custom_path}`" in text for text in captions), captions
            assert not any("default Playwright browser folder" in text for text in captions), captions
        finally:
            ctx.__exit__(None, None, None)

    def test_data_storage_path_captions_stay_plain_and_env_notes_sit_in_advanced_expander(self) -> None:
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            captions = [cap.value for cap in at.caption]
            assert not any("TANCAT_STORAGE_ROOT" in text for text in captions), captions
            assert not any("TANCAT_ARTEFACTS_ROOT" in text for text in captions), captions
            assert "These locations are read-only here. Existing runs stay where they are." in captions
            for prefix in (
                "Workspace: `default`",
                "State folder:",
                "Artefacts folder:",
                "Saved tests:",
                "Runs:",
                "Results database:",
            ):
                assert any(text.startswith(prefix) for text in captions), (prefix, captions)

            advanced = next(
                box for box in at.expander if box.label == "Advanced: environment variables (IT / air-gapped setups)"
            )
            assert advanced.proto.expanded is False
            notes = " ".join(markdown.value for markdown in advanced.markdown)
            assert "TANCAT_STORAGE_ROOT" in notes
            assert "TANCAT_ARTEFACTS_ROOT" in notes
        finally:
            ctx.__exit__(None, None, None)

    def test_data_storage_shows_workspace_paths_and_persists_project_name(self) -> None:
        at, store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            captions = [cap.value for cap in at.caption]
            assert any("Workspace: `default`" in text for text in captions), captions
            assert any("State folder:" in text for text in captions), captions
            assert any("Artefacts folder:" in text for text in captions), captions
            assert any("Results database:" in text for text in captions), captions

            project = next(widget for widget in at.text_input if widget.label == "Project name")
            project.set_value("alpha-project")
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            assert store.get("workspace") == "alpha-project"
            captions = [cap.value for cap in at.caption]
            assert any("Workspace: `alpha-project`" in text for text in captions), captions
        finally:
            ctx.__exit__(None, None, None)

    def test_account_shows_status_activation_and_usage(self) -> None:
        at, _store, ctx = _app_settings()
        try:
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            captions = [cap.value for cap in at.caption]
            joined = " ".join(captions)
            # j-0579: the state is stated once; no separate "Current:" echo in Account.
            assert not any("Current: free tier" in text for text in captions), captions
            assert not any("Current: licence" in text for text in captions), captions
            state_sentences = [text for text in captions + [row.value for row in at.info] if "No licence key" in text]
            assert len(state_sentences) == 1, state_sentences
            assert "No licence key - running on the free tier." in state_sentences[0]
            assert (
                "What this changes: your licence, and how many free runs and exports are left this month." in captions
            )
            assert "Licence file:" in joined
            assert "Activate it once" in joined
            assert "Free tier:" in joined
            assert [box.label for box in at.text_input if box.label == "Licence key"]
            assert [button.label for button in at.button if button.label == "Activate"]
        finally:
            ctx.__exit__(None, None, None)


class TestTrimmedSidebarAndMovedControls:
    def test_navigation_registers_the_settings_page(self) -> None:
        at = build_sidebar_app()
        names = [page["page_name"] for page in at._registered_pages.values()]
        assert names == ["Test Generator", "Run & Fix", "Evidence & Reports", "Settings"], names

    def test_sidebar_keeps_only_model_project_and_compact_account(self) -> None:
        at = build_sidebar_app()
        assert not at.exception, at.exception
        assert [w.label for w in at.sidebar.selectbox] == ["LLM Provider"]
        assert [w.label for w in at.sidebar.text_input] == ["Provider Base URL", "Model", "Project name"]
        assert [w.label for w in at.sidebar.text_area] == []
        assert [w.label for w in at.sidebar.toggle] == []
        assert [b.label for b in at.sidebar.button] == [CHECK_LLM_BUTTON]
        assert [box.label for box in at.sidebar.expander] == []
        captions = [cap.value for cap in at.sidebar.caption]
        assert any(text.startswith("Account:") for text in captions), captions
        assert any(text.startswith("Usage:") for text in captions), captions
        assert any("Open Settings > Account" in text for text in captions), captions

    def test_sidebar_footer_links_to_docs_and_cli_ci_guide(self) -> None:
        at = build_sidebar_app()
        assert not at.exception, at.exception
        links = {button.label: button.url for button in at.sidebar.link_button}
        assert links.get("Documentation") == "https://tancat.dev/docs/"
        assert links.get("CLI and CI guide") == "https://tancat.dev/docs/guides/cli-and-ci/"

    def test_moved_generator_and_settings_controls_are_not_duplicated_in_the_sidebar(self) -> None:
        at = build_sidebar_app()
        assert not at.exception, at.exception
        sidebar_labels = (
            [w.label for w in at.sidebar.selectbox]
            + [w.label for w in at.sidebar.text_input]
            + [w.label for w in at.sidebar.text_area]
            + [w.label for w in at.sidebar.toggle]
        )
        for moved in (
            "Starting URL",
            "Additional URLs",
            "Consent Handling",
            "Page Object Model",
            "How PDFs are read",
            "Licence key",
        ):
            assert moved not in sidebar_labels, f"{moved} still appears in the sidebar"
        # Test Generator owns the target-page controls.
        main_text_inputs = [w.label for w in at.text_input]
        main_text_areas = [w.label for w in at.text_area]
        main_selectboxes = [w.label for w in at.selectbox]
        assert "Starting URL" in main_text_inputs
        assert "Additional URLs" in main_text_areas
        assert "Consent Handling" in main_selectboxes
        # Settings is not rendered on the default page.
        assert "How PDFs are read" not in main_selectboxes
        assert "Page Object Model" not in [w.label for w in at.toggle]

    def test_sidebar_project_field_persists_workspace_setting(self, tmp_path: Path) -> None:
        store: dict[str, Any] = {}

        def fake_save(data: dict[str, Any]) -> None:
            store.clear()
            store.update(data)

        mock_llm_instance = MagicMock()
        mock_llm_instance.list_models.return_value = []
        mock_llm_class = MagicMock()
        mock_llm_class.return_value = mock_llm_instance
        mock_llm_class.set_session_provider = MagicMock()
        with (
            patch("src.llm_client.LLMClient", new=mock_llm_class),
            patch.object(Path, "exists", lambda _self: False),
            patch("src.settings_store._load_settings", side_effect=lambda: dict(store)),
            patch("src.settings_store._save_settings", side_effect=fake_save),
            patch("src.licensing.activation.load", return_value=(None, None, "")),
            patch("src.pipeline_artifact_manager.find_existing_packages", return_value=[]),
            patch("src.pipeline_artifact_manager.find_existing_run_packages", return_value=[]),
            patch("src.rag_bundled.store_stats", return_value={}),
            patch("src.flow_memory.FlowMemoryStore.stats", return_value={"patterns": 0}),
            patch("src.llm_discovery.first_run_suggestion", return_value=None),
        ):
            at = AppTest.from_file(
                str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=APPTEST_TIMEOUT
            )
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            project = next(w for w in at.sidebar.text_input if w.label == "Project name")
            project.set_value("sidebar-name")
            at.run(timeout=APPTEST_TIMEOUT)
            assert not at.exception, at.exception
            assert store.get("workspace") == "sidebar-name"
            sidebar_caption = " ".join(cap.value for cap in at.sidebar.caption)
            assert "Workspace: `sidebar-name`" in sidebar_caption, sidebar_caption
