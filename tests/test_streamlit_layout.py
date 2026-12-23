"""Session 1: Streamlit Layout Tests — verify sidebar & main content structure.

These tests use Streamlit's AppTest framework to verify the app renders
expected widgets without crashing. All backend calls (LLM, scraper, etc.)
are mocked so tests run without external dependencies.

Sidebar layout verified (exact sets, not "at least one" - so any addition or
removal fails):
- LLM Provider and Consent Handling selectboxes, plus the How PDFs are read
  selectbox on a build that has the optional [pdf] extra installed
- Provider Base URL, Model, Project name and Starting URL text inputs
- Additional URLs text area
- Page Object Model toggle
- "Check My LLM" button plus exactly one licence action
See tests/streamlit_app_test_helpers.py for the inventory and the deliberate
omissions (saved-package widgets, the licence label, the OCR selectbox).
Main content verified:
- Logo header, Requirements input, Authentication expander
- Run Intelligent Pipeline button (main content, not sidebar)
- No result tabs before the pipeline runs
"""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.streamlit_app_test_helpers import (
    BASE_TEXT_AREA_LABELS,
    BASE_TOGGLE_LABELS,
    CHECK_LLM_BUTTON,
    EXACT_SET_HINT,
    build_sidebar_app,
    expected_selectbox_labels,
    expected_text_input_labels,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app_test() -> AppTest:
    """Create an AppTest instance with all backend dependencies mocked.

    The LLM client, the settings store and the saved-package scan are isolated
    so the sidebar renders its documented base set on any machine (see
    tests/streamlit_app_test_helpers.py).
    """
    return build_sidebar_app()


@pytest.fixture(scope="module")
def at(request: pytest.FixtureRequest) -> AppTest:  # noqa: ARG001
    """Convenience alias for app_test."""
    return request.getfixturevalue("app_test")


# ---------------------------------------------------------------------------
# Sidebar widget tests
# ---------------------------------------------------------------------------


class TestSidebarWidgets:
    """Verify the sidebar renders exactly the documented widget set."""

    def test_no_exception_on_load(self, at: AppTest) -> None:
        """App should load without raising exceptions."""
        assert not at.exception

    def test_sidebar_selectbox_set_is_exact(self, at: AppTest) -> None:
        """Sidebar selectboxes must be exactly the expected set, no more, no less."""
        labels = [w.label for w in at.sidebar.selectbox]
        assert set(labels) == expected_selectbox_labels(), (
            f"Sidebar selectbox set changed. Got: {labels}{EXACT_SET_HINT}"
        )
        assert len(labels) == len(set(labels)), f"Duplicate selectbox labels. Got: {labels}"

    def test_sidebar_text_input_set_is_exact(self, at: AppTest) -> None:
        """Sidebar text_inputs must be exactly the expected set."""
        labels = [w.label for w in at.sidebar.text_input]
        assert set(labels) == expected_text_input_labels(), (
            f"Sidebar text_input set changed. Got: {labels}{EXACT_SET_HINT}"
        )

    def test_sidebar_text_area_set_is_exact(self, at: AppTest) -> None:
        """Sidebar text_areas must be exactly the Additional URLs field."""
        labels = [w.label for w in at.sidebar.text_area]
        assert set(labels) == set(BASE_TEXT_AREA_LABELS), (
            f"Sidebar text_area set changed. Got: {labels}{EXACT_SET_HINT}"
        )

    def test_sidebar_toggle_set_is_exact(self, at: AppTest) -> None:
        """Sidebar toggles must be exactly the Page Object Model toggle."""
        labels = [w.label for w in at.sidebar.toggle]
        assert set(labels) == set(BASE_TOGGLE_LABELS), f"Sidebar toggle set changed. Got: {labels}{EXACT_SET_HINT}"

    def test_sidebar_button_set_is_exact(self, at: AppTest) -> None:
        """Sidebar buttons must be exactly "Check My LLM".

        j-0309: the licence is a signed file, so there is no paste action any more -
        a restored second button (or a preset) still fails.
        """
        labels = [w.label for w in at.sidebar.button]
        assert labels == [CHECK_LLM_BUTTON, "Activate"], f"Sidebar buttons changed. Got: {labels}"

    def test_sidebar_has_consent_mode_selector(self, at: AppTest) -> None:
        """The Consent Handling selectbox is present (it drives consent mode)."""
        labels = [w.label for w in at.sidebar.selectbox]
        assert "Consent Handling" in labels, f"Sidebar should have a Consent Handling selectbox. Got: {labels}"

    def test_sidebar_model_slot_switches_with_available_models(self) -> None:
        """With models offered, the model slot is Select Model + Model Name.

        Fresh AppTest so the shared no-models fixture is not mutated.
        """
        at = build_sidebar_app(models=["demo-model"])
        assert not at.exception
        selectbox_labels = {w.label for w in at.sidebar.selectbox}
        text_input_labels = {w.label for w in at.sidebar.text_input}
        assert selectbox_labels == expected_selectbox_labels(with_models=True), (
            f"Selectbox set with models changed. Got: {selectbox_labels}"
        )
        assert text_input_labels == expected_text_input_labels(with_models=True), (
            f"text_input set with models changed. Got: {text_input_labels}"
        )


class TestSidebarInformationArchitecture:
    """The sidebar leads with the model and pages to scrape, and folds the rest."""

    def test_model_and_pages_come_before_collapsed_settings(self, at: AppTest) -> None:
        assert not at.exception
        subheaders = [row.value for row in at.sidebar.subheader]
        assert subheaders == ["Model", "Pages To Scrape", "Test Structure"], subheaders
        expanders = [box.label for box in at.sidebar.expander]
        assert expanders == [
            "Advanced",
            "Advanced Settings",
            "Learning Data",
            "Saved Packages",
            "License & Usage",
        ], expanders
        for box in at.sidebar.expander:
            if box.label != "Advanced":
                assert box.proto.expanded is False, f"{box.label} should start collapsed"
        assert "App Settings" not in expanders
        assert "Settings" not in subheaders

    def test_settings_and_learning_labels_are_plain(self, at: AppTest) -> None:
        assert not at.exception
        labels = [row.label for row in at.sidebar.selectbox] + [row.label for row in at.sidebar.text_input]
        assert "How PDFs are read" in labels
        assert "Project name" in labels
        assert "OCR Backend (document mode)" not in labels

    def test_opencode_go_warning_uses_its_plain_name(self) -> None:
        app = build_sidebar_app()
        app.sidebar.selectbox[0].set_value("opencode-go")
        app.run()
        warnings = [w.value for w in app.sidebar.warning]
        assert any("OpenCode Go" in w for w in warnings), warnings
        assert not any("opencode-go" in w for w in warnings), warnings


# ---------------------------------------------------------------------------
# Main content tests
# ---------------------------------------------------------------------------


class TestMainContent:
    """Verify main content area renders correctly."""

    def test_title_renders(self, at: AppTest) -> None:
        """App title renders on the product sans theme with readable palette tokens."""
        assert len(at.markdown) >= 1, "Main content should have markdown elements"

        import tomllib

        config_path = Path(__file__).resolve().parents[1] / ".streamlit" / "config.toml"
        theme = tomllib.loads(config_path.read_text(encoding="utf-8"))["theme"]
        sidebar = theme["sidebar"]

        def luminance(colour: str) -> float:
            raw = colour.lstrip("#")
            values = [int(raw[index : index + 2], 16) / 255 for index in (0, 2, 4)]
            linear = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4 for value in values]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(foreground: str, background: str) -> float:
            high, low = sorted((luminance(foreground), luminance(background)), reverse=True)
            return (high + 0.05) / (low + 0.05)

        assert theme["base"] == "dark"
        assert theme["font"] == "sans-serif"
        assert theme["headingFont"] == "sans-serif"
        assert theme["codeFont"] == "monospace"
        assert contrast(theme["primaryColor"], "#ffffff") >= 4.5
        assert contrast(theme["textColor"], theme["backgroundColor"]) >= 4.5
        assert theme["backgroundColor"] != theme["secondaryBackgroundColor"]
        assert sidebar["backgroundColor"] != theme["backgroundColor"]

    def test_run_button_is_main_content_not_sidebar(self, at: AppTest) -> None:
        """The Run button lives in main content and is not duplicated into the sidebar."""
        run_label = "Run Intelligent Pipeline"
        sidebar_labels = [b.label for b in at.sidebar.button]
        assert run_label not in sidebar_labels, f"Run button must not be in the sidebar. Got: {sidebar_labels}"
        main_labels = [b.label for b in at.button]
        assert main_labels.count(run_label) == 1, f"Expected exactly one main-content Run button. Got: {main_labels}"

    def test_no_pipeline_error_on_load(self, at: AppTest) -> None:
        """No error should be displayed on initial load."""
        assert not at.error, "No errors should appear on initial load"

    def test_auth_expander_exists_on_load(self, at: AppTest) -> None:
        """Authentication expander should be visible on initial load.

        The app renders an "Authentication (optional)" expander that is always
        present — it is not a results panel.
        """
        assert len(at.expander) >= 1, "Auth expander should appear on load"
        labels = [e.label for e in at.expander]
        assert any("auth" in label.lower() for label in labels), f"Expected auth expander. Got labels: {labels}"

    def test_no_results_tabs_on_load(self, at: AppTest) -> None:
        """Results tabs should not appear before running pipeline.

        pipeline_results is None initially, so the results tabs (Skeleton,
        Generated Tests, etc.) should not render.
        """
        assert len(at.tabs) == 0, "No result tabs should appear before pipeline runs"


# ---------------------------------------------------------------------------
# Session state tests
# ---------------------------------------------------------------------------


class TestSessionStateInit:
    """Verify session state is initialized correctly."""

    def test_app_loads_without_error(self, at: AppTest) -> None:
        """App should load and initialize session state without errors."""
        assert not at.exception, "App should load without exceptions"

    def test_pipeline_error_is_empty(self, at: AppTest) -> None:
        """pipeline_error should be empty string on initial load."""
        assert not at.error, "No error displayed means pipeline_error is empty"
