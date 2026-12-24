"""Shared harness and the exact expected sidebar inventory for the Streamlit shell.

The sidebar now holds only the current task and navigation:

- ``src/ui/ui_sidebar.py`` - provider, "Check My LLM", project/workspace, compact account footer
- the top of ``src/ui/streamlit_app.py`` - model fields, provider/check controls

Pages To Scrape (Starting URL, Additional URLs, Consent Handling) live on the
Test Generator page. Page Object Model, OCR, learning and account controls live
on the Settings page through ``st.navigation``. Saved Packages lives on Run & Fix.
The helpers pin the *exact* set of widgets the first sidebar render produces,
so a restored or newly added widget fails the layout tests instead of hiding
behind a ``>= 1`` count. When this guard fails because you added a widget on
purpose, add that label to the expected set here - do not loosen the assertion
back to ``>= 1``.

Deliberately left OUT of the exact base inventory, with the reason:

1. ``How PDFs are read`` selectbox - now on Settings, only when the optional
   ``[pdf]`` extra (pypdfium2 + pdfplumber) is installed.
2. Saved-package widgets (``Choose a saved package`` selectbox, ``Run All Saved
   Tests``, ``Load Saved Package``) - now on Run & Fix and only when
   ``generated_tests/`` already holds packages. The builder patches
   ``find_existing_packages`` to ``[]`` to keep the base layout stable.
3. The licence activation button - now in Settings > Account; the sidebar only
   shows a compact account summary.
4. The model input - the builder forces ``list_models() -> []``, so the slot is
   the ``Model`` text input. With models available the same slot is a
   ``Select Model`` selectbox plus a ``Model Name`` text input; that pair has
   its own test.

Note: the app's Run button (``Run Intelligent Pipeline``) is main content, not
sidebar, so it is asserted in the main-content tests, not in this inventory.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from tests.apptest_support import APPTEST_TIMEOUT

APP_PATH = str(Path(__file__).resolve().parents[1] / "streamlit_app.py")

CHECK_LLM_BUTTON = "Check My LLM"
OCR_BACKEND_SELECTBOX = "How PDFs are read"

BASE_SELECTBOX_LABELS = frozenset({"LLM Provider"})
BASE_TEXT_AREA_LABELS: frozenset[str] = frozenset()
BASE_TOGGLE_LABELS: frozenset[str] = frozenset()

#: Appended to the exact-set assertion messages (the five "set changed" guards).
#: A person reading only the pytest terminal needs to know where the expected
#: set lives, or they will loosen the assertion instead of updating it.
EXACT_SET_HINT = (
    " If this is deliberate, add the label to the expected set in "
    "tests/streamlit_app_test_helpers.py (do not loosen the assertion)."
)


def expected_selectbox_labels(*, with_models: bool = False) -> set[str]:
    """The exact sidebar selectbox label set for this build.

    ``with_models`` adds the ``Select Model`` selectbox the sidebar renders
    when the provider offers a model list. OCR moved to Settings, so the PDF
    extra no longer changes the sidebar inventory.
    """
    labels = set(BASE_SELECTBOX_LABELS)
    if with_models:
        labels.add("Select Model")
    return labels


def expected_text_input_labels(*, with_models: bool = False) -> set[str]:
    """The exact sidebar text_input label set for this build."""
    return {
        "Provider Base URL",
        "Model Name" if with_models else "Model",
        "Project name",
    }


def build_sidebar_app(models: list[str] | None = None) -> AppTest:
    """Return an AppTest of the app's first render with the sidebar isolated.

    ``models`` is what the mocked LLM client returns from ``list_models()``.
    The default (``[]``) drives the sidebar's "enter a model by hand" path.
    """
    mock_llm_instance = MagicMock()
    mock_llm_instance.list_models.return_value = list(models or [])

    mock_llm_class = MagicMock()
    mock_llm_class.return_value = mock_llm_instance
    mock_llm_class.set_session_provider = MagicMock()

    def fake_path_exists(self: Path) -> bool:
        return False

    with (
        # Patch the SOURCE class. AppTest executes the root shim, which calls
        # ``src.ui.streamlit_app.main()``; the app does
        # ``from src.llm_client import LLMClient``, so patching
        # ``streamlit_app.LLMClient`` (a separate import of the file) never
        # reaches the executed script - the sidebar would then hit whatever
        # LLM server the host has running and change the rendered widget set.
        patch("src.llm_client.LLMClient", new=mock_llm_class),
        patch.object(Path, "exists", fake_path_exists),
        # Never read or write this machine's saved settings.
        patch("src.settings_store._load_settings", return_value={}),
        patch("src.settings_store._save_settings"),
        # The licence panel renders an activation form only when nothing is stored.
        # This machine may hold one, so force "none": the inventory must describe the
        # build, not the developer's disk (same reason as the settings patch above).
        patch("src.licensing.activation.load", return_value=(None, None, "")),
        # Saved-package widgets depend on generated_tests/ and runs/ contents,
        # not layout. Isolate both discovery calls so a worker that already
        # initialised storage elsewhere cannot leak saved packages into the shell.
        patch("src.pipeline_artifact_manager.find_existing_packages", return_value=[]),
        patch("src.pipeline_artifact_manager.find_existing_run_packages", return_value=[]),
        # The RAG/flow "Prune learned ..." buttons render only when THIS machine's
        # stores hold learned data. Isolate them so the exact inventory is
        # build-shaped, not machine-shaped - the same reason as the two patches
        # above. Without this a developer machine with a populated store fails
        # test_sidebar_button_set_is_exact.
        patch("src.rag_bundled.store_stats", return_value={}),
        patch("src.flow_memory.FlowMemoryStore.stats", return_value={"patterns": 0}),
        # t-1633: the first-run model probe reads this machine's loopback ports. Stub it,
        # for the same reason as the stores above: the inventory must describe the build,
        # not whatever LLM server the host happens to have running.
        patch("src.llm_discovery.first_run_suggestion", return_value=None),
    ):
        at = AppTest.from_file(APP_PATH, default_timeout=APPTEST_TIMEOUT)
        at.run(timeout=APPTEST_TIMEOUT)
    return at
