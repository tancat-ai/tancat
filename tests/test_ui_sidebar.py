"""Tests for the Streamlit sidebar panel (AI-042-F2 flow-memory section)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.flow_memory import FlowMemoryStore, FlowTransition
from src.ui.ui_sidebar import SidebarConfig


class _FakeForm:
    """Context manager returned by the fake sidebar ``form()``."""

    def __enter__(self) -> _FakeForm:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


class _FakeSidebar:
    def __init__(self, *, button_clicked: bool = False, submitted: bool = False, token: str = "") -> None:
        self.calls: list[tuple[str, Any]] = []
        self._button_clicked = button_clicked
        self._submitted = submitted
        self._token = token

    def subheader(self, text: str) -> None:
        self.calls.append(("subheader", text))

    def caption(self, text: str) -> None:
        self.calls.append(("caption", text))

    def button(self, *args: Any, **kwargs: Any) -> bool:  # noqa: ARG002
        self.calls.append(("button", args[0] if args else ""))
        return self._button_clicked

    def success(self, text: str) -> None:
        self.calls.append(("success", text))

    def warning(self, text: str) -> None:
        self.calls.append(("warning", text))

    def error(self, text: str) -> None:
        self.calls.append(("error", text))

    def form(self, *args: Any, **kwargs: Any) -> _FakeForm:  # noqa: ARG002
        self.calls.append(("form", args[0] if args else ""))
        return _FakeForm()

    def text_area(self, *args: Any, **kwargs: Any) -> str:  # noqa: ARG002
        self.calls.append(("text_area", args[0] if args else ""))
        return self._token

    def text_input(self, *args: Any, **kwargs: Any) -> str:  # noqa: ARG002
        self.calls.append(("text_input", args[0] if args else ""))
        return self._token

    def form_submit_button(self, *args: Any, **kwargs: Any) -> bool:  # noqa: ARG002
        self.calls.append(("form_submit_button", args[0] if args else ""))
        return self._submitted


class _FakeSt:
    def __init__(self, *, submitted: bool = False, token: str = "", **sidebar_kwargs: Any) -> None:
        self.sidebar = _FakeSidebar(**sidebar_kwargs)
        self.session_state: dict[str, Any] = {}
        self._submitted = submitted
        self._token = token

    def rerun(self) -> None:
        self.sidebar.calls.append(("rerun", ""))

    def selectbox(self, *args: Any, **kwargs: Any) -> str:
        self.sidebar.calls.append(("selectbox", args[0] if args else ""))
        options = args[1] if len(args) > 1 else kwargs.get("options", [])
        return options[kwargs.get("index", 0)]

    def caption(self, text: str) -> None:
        self.sidebar.calls.append(("caption", text))

    def error(self, text: str) -> None:
        self.sidebar.calls.append(("error", text))

    def warning(self, text: str) -> None:
        self.sidebar.calls.append(("warning", text))

    def text_input(self, *args: Any, **kwargs: Any) -> str:  # noqa: ARG002
        self.sidebar.calls.append(("text_input", args[0] if args else ""))
        return self._token

    def form_submit_button(self, *args: Any, **kwargs: Any) -> bool:  # noqa: ARG002
        self.sidebar.calls.append(("form_submit_button", args[0] if args else ""))
        return self._submitted


def _seeded_store(path: Path) -> FlowMemoryStore:
    store = FlowMemoryStore(path)
    store.upsert_flow(FlowTransition("login", "CLICK", "sign in", "dashboard"), "site-a.com")
    store.upsert_flow(FlowTransition("login", "CLICK", "sign in", "dashboard"), "site-b.com")
    store.upsert_flow(FlowTransition("cart", "GOTO", "checkout", "checkout"), "site-a.com", source="suite_chain")
    return store


def test_render_flow_memory_shows_stats(monkeypatch: Any, tmp_path: Path) -> None:
    """With learned flows, the sidebar shows the stats caption + prune button."""
    store = _seeded_store(tmp_path / "fm.json")
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.flow_memory.FlowMemoryStore", lambda: store)

    SidebarConfig._render_flow_memory()

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("**Routes learned:** 2" in c for c in captions)
    assert any("**Sites:** 2" in c for c in captions)
    assert any("**Shared by sites:** 1" in c for c in captions)
    assert any("**Full-suite routes:** 1" in c for c in captions)
    assert any(kind == "subheader" and text == "Learned Page Flows" for kind, text in fake.sidebar.calls)
    assert any(kind == "button" and "Clear learned page flows" in text for kind, text in fake.sidebar.calls)


def test_render_flow_memory_degrades_when_empty(monkeypatch: Any, tmp_path: Path) -> None:
    """An empty store shows a hint, not a stats block or prune button."""
    store = FlowMemoryStore(tmp_path / "empty.json")
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.flow_memory.FlowMemoryStore", lambda: store)

    SidebarConfig._render_flow_memory()

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("Page flows (navigation steps learned from passing runs): none learned yet." in c for c in captions)
    assert not any(kind == "subheader" for kind, _ in fake.sidebar.calls)
    assert not any(kind == "button" for kind, _ in fake.sidebar.calls)


def test_learned_locator_labels_are_plain(monkeypatch: Any) -> None:
    """A new user sees run/document language, never RAG/Golden/Prune jargon."""
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.rag_bundled.store_stats", lambda: {"learned": 1, "golden": 0, "doc": 0, "total": 1})

    SidebarConfig._render_learned_patterns()

    captions = [text for kind, text in fake.sidebar.calls if kind == "caption"]
    assert any(
        text.startswith("From your runs: 1. From your documents: 0. Bundled examples included with TanCat: ")
        for text in captions
    ), captions
    assert any(kind == "subheader" and text == "Learned Locators" for kind, text in fake.sidebar.calls)
    assert any(kind == "button" and text == "Clear learned locators" for kind, text in fake.sidebar.calls)
    assert not any("RAG Store" in text or "Golden" in text or "Prune" in text for _, text in fake.sidebar.calls)


# ---------------------------------------------------------------------------
# Licence file panel (j-0309): where the file goes, and how to confirm it
# ---------------------------------------------------------------------------


def test_the_licence_panel_offers_activation_once(monkeypatch: Any) -> None:
    """No licence: one field, one button, and the sentence that says it is once."""
    from src.licensing.license import LicenseResult, LicenseStatus

    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)

    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.UNLICENSED))

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("Activate it once" in c for c in captions), captions
    assert ("text_input", "Licence key") in fake.sidebar.calls
    assert ("form_submit_button", "Activate") in fake.sidebar.calls


def test_the_licence_panel_is_quiet_when_a_licence_is_valid(monkeypatch: Any) -> None:
    """Valid: state what is stored and when it is checked again. No form."""
    from src.licensing.license import LicenseResult, LicenseStatus

    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)

    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.VALID, tier="pro", licence_id="00000-...-00000"))

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("Where TanCat keeps your files" in c for c in captions), captions
    assert not any("Licence file:" in c or "TANCAT_LICENCE_FILE" in c for c in captions), captions
    assert any("Checked again when you install an update" in c for c in captions), captions
    assert not [c for c in fake.sidebar.calls if c[0] in ("form", "text_input", "form_submit_button")], (
        "a licence already in force must not ask for the key again"
    )


# ---------------------------------------------------------------------------
# Sidebar activation, through the real form (no relay, temp cache)
# ---------------------------------------------------------------------------


class _RelayResponse:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self._raw = __import__("json").dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _RelayResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _relay(monkeypatch: Any, status: int, body: dict[str, Any]) -> list[str]:
    sent: list[str] = []

    def fake_urlopen(request: Any, timeout: float = 0) -> _RelayResponse:
        sent.append(getattr(request, "full_url", ""))
        return _RelayResponse(status, body)

    monkeypatch.setattr("src.licensing.activation.urllib.request.urlopen", fake_urlopen)
    return sent


def _activation_body() -> dict[str, Any]:
    return {
        "activation": {
            "key": "00000-00000-00000-00000-00000",
            "status": "active",
            "created_at": "2026-11-26T00:04:47.460Z",
            "expires_at": "",
            "activation_limit": 1,
            "instance": {"id": "lki_test", "name": "acme-laptop", "status": "active"},
        }
    }


def _sidebar_with_key(monkeypatch: Any, *, submitted: bool = True, token: str = "00000-00000-00000-00000-00000") -> Any:
    fake = _FakeSt(submitted=submitted, token=token)
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    return fake


def test_sidebar_activation_valid_key_sets_pro_and_shows_dates(tmp_path: Path, monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus, license_status

    cache = tmp_path / "licence.json"
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(cache))
    _relay(monkeypatch, 200, _activation_body())
    fake = _sidebar_with_key(monkeypatch)

    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.UNLICENSED))

    assert cache.exists()
    assert any(kind == "success" for kind, _ in fake.sidebar.calls)
    status = license_status()
    assert status.tier == "pro"
    assert status.window_end == "2027-11-26"

    panel = _sidebar_with_key(monkeypatch, submitted=False)
    SidebarConfig._render_license_entry(status)
    captions = [text for kind, text in panel.sidebar.calls if kind == "caption"]
    assert any("Activated: 2026-11-26" in c for c in captions), captions
    assert any("Updates included until: 2027-11-26" in c for c in captions), captions
    assert sum("Updates included until:" in c for c in captions) == 1, captions
    assert not any("updates to 2027-11-26" in c for c in captions), captions
    assert any("Checked again when you install an update" in c for c in captions), captions

    rendered = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", rendered)
    SidebarConfig.render_license_usage(container=rendered.sidebar)
    successes = [text for kind, text in rendered.sidebar.calls if kind == "success"]
    assert "Licence key active - Pro tier." in successes, successes
    assert not any("pro tier" in text for text in successes), successes


def test_sidebar_activation_invalid_key_stays_free_with_own_wording(tmp_path: Path, monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus, license_status

    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "licence.json"))
    _relay(monkeypatch, 404, {})
    fake = _sidebar_with_key(monkeypatch, token="WRONG-KEY")

    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.UNLICENSED))

    errors = [text for kind, text in fake.sidebar.calls if kind == "error"]
    assert any("not recognised" in e for e in errors), errors
    assert license_status().tier == "free"


def test_sidebar_activation_blank_key_says_enter_a_key(tmp_path: Path, monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus

    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "licence.json"))
    sent = _relay(monkeypatch, 200, {})
    fake = _sidebar_with_key(monkeypatch, token="   ")

    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.UNLICENSED))

    errors = [text for kind, text in fake.sidebar.calls if kind == "error"]
    assert errors == ["Enter your licence key before activating."], errors
    assert sent == [], "a blank key must not call the licence service"
    assert not (tmp_path / "licence.json").exists()


def test_sidebar_activation_limit_says_maximum_machines(tmp_path: Path, monkeypatch: Any) -> None:
    from src.licensing import activation as keys
    from src.licensing.license import LicenseResult, LicenseStatus, license_status

    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "licence.json"))
    _relay(monkeypatch, 403, {"error": keys.ACTIVATION_LIMIT})
    fake = _sidebar_with_key(monkeypatch)

    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.UNLICENSED))

    errors = [text for kind, text in fake.sidebar.calls if kind == "error"]
    assert any("maximum number of machines" in e for e in errors), errors
    assert license_status().tier == "free"


# ---------------------------------------------------------------------------
# OCR backend picker (job j-0039): offer only what this build can run
# ---------------------------------------------------------------------------


def test_ocr_choices_hide_gpu_without_a_gpu(monkeypatch: Any) -> None:
    """A GPU-less build offers the CPU tier and hides the GPU choice."""
    from src.ui.ui_sidebar import _ocr_backend_choices

    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", True)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", False)

    choices, notes = _ocr_backend_choices()

    assert choices == ["auto", "cpu"]
    assert any("Graphics-card OCR is hidden" in n for n in notes)
    assert not any("uv sync" in n for n in notes)


def test_ocr_choices_expose_gpu_when_the_build_has_one(monkeypatch: Any) -> None:
    """A build with PyMuPDF, CPU OCR and a GPU offers all three tiers."""
    from src.ui.ui_sidebar import _ocr_backend_choices

    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", True)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", True)

    choices, notes = _ocr_backend_choices()

    assert choices == ["auto", "cpu", "power"]
    assert notes == []


def test_ocr_choices_are_plain_when_extras_are_missing(monkeypatch: Any) -> None:
    """Missing extras produce plain OCR notes, no developer install commands, and no PDF note."""
    from src.ui.ui_sidebar import _ocr_backend_choices

    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", False)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", False)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", False)

    choices, notes = _ocr_backend_choices()

    assert choices == []
    assert any("CPU OCR engine is not installed" in n for n in notes), notes
    assert any("Graphics-card OCR is hidden" in n for n in notes), notes
    assert not any("cannot read PDFs" in n for n in notes), "the PDF reader warning is repeated in the OCR notes"
    for note in notes:
        for developer_phrase in ("uv sync", "pip install", "--extra"):
            assert developer_phrase not in note, f"UI note shows a developer command: {note!r}"


def test_render_ocr_backend_migrates_an_unavailable_saved_choice(monkeypatch: Any) -> None:
    """A saved GPU choice on a GPU-less build is named and replaced with Automatic."""
    fake = _FakeSt()
    saved: list[tuple[str, Any]] = []
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", True)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", False)
    monkeypatch.setattr("src.ui.ui_sidebar.load_setting", lambda _key, _default=None: "unlimited-ocr")
    monkeypatch.setattr("src.ui.ui_sidebar.save_setting", lambda key, value: saved.append((key, value)))

    result = SidebarConfig._render_ocr_backend()

    assert result == "auto"
    assert ("ocr_backend", "auto") in saved
    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("cannot run on this build" in c for c in captions)


def test_render_ocr_backend_warns_instead_of_offering_a_dead_choice(monkeypatch: Any) -> None:
    """With nothing installable, the panel warns, renders no dropdown, and the store matches it."""
    fake = _FakeSt()
    saved: list[tuple[str, Any]] = []
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", False)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", False)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", False)
    monkeypatch.setattr("src.ui.ui_sidebar.load_setting", lambda _key, _default=None: "unlimited-ocr")
    monkeypatch.setattr("src.ui.ui_sidebar.save_setting", lambda key, value: saved.append((key, value)))

    result = SidebarConfig._render_ocr_backend()

    assert result == "auto"
    assert ("ocr_backend", "auto") in saved
    assert any(kind == "warning" for kind, _ in fake.sidebar.calls)
    assert not any(kind == "selectbox" for kind, _ in fake.sidebar.calls)


def test_gpu_note_names_no_gpu_when_that_is_the_cause(monkeypatch: Any) -> None:
    """A genuinely GPU-less machine gets the no-GPU message."""
    from src.ui.ui_sidebar import _gpu_unavailable_reason

    monkeypatch.setattr("src.ui.ui_sidebar._module_available", lambda _name: True)
    monkeypatch.setattr("torch.cuda.is_available", lambda: False)

    reason = _gpu_unavailable_reason()

    assert reason is not None
    assert reason == "Graphics-card OCR is hidden because this computer has no compatible graphics card."
    assert "CUDA/ROCm" not in reason


def test_gpu_note_names_transformers_when_that_is_the_cause(monkeypatch: Any) -> None:
    """A GPU machine missing transformers is told so, not told it has no GPU."""
    from src.ui.ui_sidebar import _gpu_unavailable_reason

    monkeypatch.setattr("src.ui.ui_sidebar._module_available", lambda name: name == "torch")
    monkeypatch.setattr("torch.cuda.is_available", lambda: True)

    reason = _gpu_unavailable_reason()

    assert reason is not None
    assert "transformers" in reason
    assert "no compatible graphics card" not in reason
    assert "CUDA/ROCm" not in reason
    assert "pip install" not in reason and "uv sync" not in reason


def test_gpu_note_names_torch_when_it_is_missing(monkeypatch: Any) -> None:
    """A build without PyTorch is told the cause without a developer command."""
    from src.ui.ui_sidebar import _gpu_unavailable_reason

    monkeypatch.setattr("src.ui.ui_sidebar._module_available", lambda _name: False)

    reason = _gpu_unavailable_reason()

    assert reason is not None
    assert "PyTorch" in reason
    assert "pip install" not in reason and "uv sync" not in reason


def test_ocr_choices_gpu_note_names_the_true_cause(monkeypatch: Any) -> None:
    """The picker's GPU note names the missing package, not a phantom missing GPU."""
    from src.ui.ui_sidebar import _ocr_backend_choices

    monkeypatch.setattr("src.ui.ui_sidebar._module_available", lambda name: name == "torch")
    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", True)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", False)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", False)
    monkeypatch.setattr("torch.cuda.is_available", lambda: True)

    _, notes = _ocr_backend_choices()

    assert any("transformers" in n for n in notes)
    assert not any("no compatible graphics card" in n for n in notes)
    assert not any("CUDA/ROCm" in n for n in notes)


def test_ocr_choices_hide_everything_when_the_backend_cannot_run(monkeypatch: Any) -> None:
    """When the backend reports the PDF library missing, no tier is offered and no PDF note repeats."""
    from src.ui.ui_sidebar import _ocr_backend_choices

    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", False)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", True)

    choices, notes = _ocr_backend_choices()

    assert choices == []
    assert not any("cannot read PDFs" in n for n in notes), notes
    assert not any("--extra pdf" in n for n in notes), notes
    assert any("until the PDF reader is installed" in n for n in notes), notes


def test_ocr_choices_offer_all_tiers_when_the_backend_reports_them(monkeypatch: Any) -> None:
    """The picker agrees with the backend's availability in the positive case too."""
    from src.ui.ui_sidebar import _ocr_backend_choices

    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", True)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", True)

    choices, notes = _ocr_backend_choices()

    assert choices == ["auto", "cpu", "power"]
    assert notes == []


# ---------------------------------------------------------------------------
# OCR refusal + engine in use (job t-0183): no silent downgrade from the env
# ---------------------------------------------------------------------------


def test_render_ocr_refusal_is_shown_at_the_top_of_settings(monkeypatch: Any) -> None:
    """A configured backend that cannot run is refused visibly, not inside the expander."""
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr(
        "src.ocr_backends.configured_ocr_backend_error",
        lambda: "REFUSED: OCR_BACKEND=power cannot run here",
    )

    SidebarConfig._render_ocr_refusal()

    errors = [t for kind, t in fake.sidebar.calls if kind == "error"]
    assert errors and "REFUSED" in errors[0]


def test_render_ocr_backend_shows_the_engine_in_use(monkeypatch: Any) -> None:
    """The panel names the engine actually in use, so a downgrade is not silent."""
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.ocr_backends.PyMuPDFBackend.available", True)
    monkeypatch.setattr("src.ocr_backends.RapidOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ocr_backends.UnlimitedOCRBackend.engine_available", True)
    monkeypatch.setattr("src.ui.ui_sidebar.load_setting", lambda _key, _default=None: "auto")
    monkeypatch.setattr("src.ui.ui_sidebar.save_setting", lambda _key, _value: None)

    SidebarConfig._render_ocr_backend()

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("Reading method" in c for c in captions)


# ---------------------------------------------------------------------------
# PDF reader notice (document mode has no reader when the [pdf] extra is absent)
# ---------------------------------------------------------------------------


def test_settings_warn_when_the_pdf_reader_is_missing(monkeypatch: Any) -> None:
    """A build with no reader says so in Settings, where document mode is named."""
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.pdf_ingest.pdf_reader_available", lambda: False)

    SidebarConfig._render_pdf_reader_notice()

    warnings = [t for kind, t in fake.sidebar.calls if kind == "warning"]
    assert len(warnings) == 1, warnings
    assert "cannot read PDFs" in warnings[0]
    for developer_phrase in ("uv sync", "pip install", "--extra"):
        assert developer_phrase not in warnings[0]


def test_settings_are_quiet_when_the_pdf_reader_is_present(monkeypatch: Any) -> None:
    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    monkeypatch.setattr("src.pdf_ingest.pdf_reader_available", lambda: True)

    SidebarConfig._render_pdf_reader_notice()

    assert not [t for kind, t in fake.sidebar.calls if kind == "warning"]


# ---------------------------------------------------------------------------
# t-1524: five licence states, and the path when the variable points elsewhere
# ---------------------------------------------------------------------------


def _licence_cache(tmp_path: Any, monkeypatch: Any, *, status: str = "active", created: str = "2026-11-26") -> Any:
    import json
    from pathlib import Path

    path = Path(tmp_path) / "licence.json"
    path.write_text(
        json.dumps(
            {
                "key": "00000-00000-00000-00000-00000",
                "instance_id": "lki_x",
                "instance_name": "this machine",
                "status": status,
                "created_at": f"{created}T00:00:00+00:00",
                "expires_at": "",
                "activation_limit": 1,
                "last_checked": f"{created}T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
    return path


def test_the_level_is_no_licence_without_a_cache(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus

    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "absent.json"))
    assert SidebarConfig.licence_level(LicenseResult(LicenseStatus.UNLICENSED)) == "none"


def test_the_level_is_invalid_when_the_cache_cannot_be_read(tmp_path: Any, monkeypatch: Any) -> None:
    from pathlib import Path

    from src.licensing.license import license_status

    path = Path(tmp_path) / "licence.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))

    assert SidebarConfig.licence_level(license_status()) == "invalid"


def test_the_level_is_inactive_when_the_store_says_the_key_is_not_active(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing.license import license_status

    _licence_cache(tmp_path, monkeypatch, status="disabled")

    assert SidebarConfig.licence_level(license_status()) == "inactive"


def test_the_level_is_window_closed_after_the_window(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing.license import license_status

    _licence_cache(tmp_path, monkeypatch, created="2020-01-01")

    assert SidebarConfig.licence_level(license_status()) == "window_closed"


def test_the_level_is_pro_for_a_live_key(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing.license import license_status

    _licence_cache(tmp_path, monkeypatch)

    assert SidebarConfig.licence_level(license_status()) == "pro"


def test_the_panel_points_to_docs_without_showing_the_licence_path(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus

    target = _licence_cache(tmp_path, monkeypatch)

    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    SidebarConfig._render_license_entry(LicenseResult(LicenseStatus.VALID))

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert any("Where TanCat keeps your files" in c for c in captions), captions
    assert not any("Licence file:" in c for c in captions), captions
    assert not any(str(target) in c or target.name in c for c in captions), captions
    assert not any("TANCAT_LICENCE_FILE" in c or "(set by" in c for c in captions), captions


def test_invalid_stored_licence_wording_does_not_need_a_visible_path(monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus

    fake = _FakeSt()
    monkeypatch.setattr("src.ui.ui_sidebar.st", fake)
    SidebarConfig._render_license_entry(
        LicenseResult(LicenseStatus.INVALID, reason="This licence file cannot be verified.")
    )

    captions = [t for kind, t in fake.sidebar.calls if kind == "caption"]
    assert "Delete the licence file, or enter the key again below." in captions, captions
    assert not any("Delete that file" in c for c in captions), captions
    assert not any("Licence file:" in c for c in captions), captions


def test_each_bad_state_prints_its_own_sentence(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing.license import LicenseResult, LicenseStatus

    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "absent.json"))
    assert "No licence key" in SidebarConfig.licence_headline(LicenseResult(LicenseStatus.UNLICENSED))
    invalid = SidebarConfig.licence_headline(LicenseResult(LicenseStatus.INVALID, reason="the cache is not valid JSON"))
    assert "could not be used" in invalid.lower()
    assert "the cache is not valid JSON" in invalid, "the panel must quote the licence's own reason"


def test_a_closed_window_sentence_names_the_date_and_the_email(tmp_path: Any, monkeypatch: Any) -> None:
    from src.licensing import entitlement
    from src.licensing.license import license_status

    # t-1721: isolate the last-run record. This machine may have one from any real
    # `tancat` run, and that would put a version and a command in the sentence
    # instead of the actionable fallback this test is about.
    monkeypatch.setattr(entitlement, "default_last_run_path", lambda: tmp_path / "no-last-run.json")
    _licence_cache(tmp_path, monkeypatch, created="2020-01-01")
    headline = SidebarConfig.licence_headline(license_status())

    assert "your year of updates ended on 2021-01-01" in headline
    assert "hello@tancat.dev" in headline
    # t-1721: with no last-run record on this machine the sentence gives a command
    # that needs no memory, instead of naming a version it does not know.
    assert "reinstall the last version released before 2021-01-01" in headline
    assert "https://github.com/tancat-ai/tancat/releases" in headline


# ---------------------------------------------------------------------------
# t-1527: the panel and the meter read ONE verdict, so they cannot disagree
# ---------------------------------------------------------------------------


def _status_for(tmp_path: Any, monkeypatch: Any, kind: str) -> Any:
    """Build each of the five states through the product's own code path."""
    import json
    from pathlib import Path

    from src.licensing.license import license_status

    if kind == "none":
        monkeypatch.setenv("TANCAT_LICENCE_FILE", str(Path(tmp_path) / "absent.json"))
        return license_status()
    if kind == "invalid":
        path = Path(tmp_path) / "licence.json"
        path.write_text("{not json", encoding="utf-8")
        monkeypatch.setenv("TANCAT_LICENCE_FILE", str(path))
        return license_status()
    mismatch = tmp_path / f"{kind}.json"
    mismatch.write_text(
        json.dumps(
            {
                "key": "00000-00000-00000-00000-00000",
                "instance_id": "lki_x",
                "instance_name": "this machine",
                "status": "disabled" if kind == "inactive" else "active",
                "created_at": "2020-01-01T00:00:00+00:00" if kind == "window_closed" else "2026-11-26T00:00:00+00:00",
                "expires_at": "",
                "activation_limit": 1,
                "last_checked": "2026-11-26T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(mismatch))
    return license_status()


@pytest.mark.parametrize(
    ("kind", "level", "meter_capped"),
    [
        ("none", "none", True),
        ("invalid", "invalid", True),
        ("inactive", "inactive", True),
        # t-1708: a closed window keeps the paid tier, so the meter is NOT capped;
        # the panel's window_closed state is about the BUILD (it may not run), not
        # about the tier. That is the one state where the two read differently,
        # and deliberately so.
        ("window_closed", "window_closed", False),
        ("pro", "pro", False),
    ],
)
def test_each_state_agrees_with_the_meter(
    tmp_path: Any, monkeypatch: Any, kind: str, level: str, meter_capped: bool
) -> None:
    """The reviewer's proof, inverted: the sentence and the limits say the same thing.

    The panel and the meter read the one decision. A store-ended key is capped (the
    tier is free) and the panel says so; a closed window keeps the paid tier, so the
    meter is unlimited while the panel says the *build* may not run (t-1708).
    """
    from src.usage_meter import UsageMeter

    status = _status_for(tmp_path, monkeypatch, kind)

    assert SidebarConfig.licence_level(status) == level
    summary = UsageMeter().summary()
    assert isinstance(summary.runs_limit, int) is meter_capped, (
        f"{level}: the meter says runs_limit={summary.runs_limit}, the panel says {level}"
    )
    sentence = SidebarConfig.licence_headline(status)
    assert sentence, "every state needs a sentence"
    if meter_capped:
        assert "unlimited" not in sentence.lower(), f"{level}: a capped state must not promise unlimited"
    elif level == "window_closed":
        assert "released on" in sentence.lower(), "the refusal names the release date it compared"
    else:
        assert "active" in sentence.lower() or "pro" in sentence.lower()
