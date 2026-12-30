"""t-1796: the opencode-go gateway on all three surfaces, not only the command line.

PR 274/275 proved ``check-llm`` and ``run``. Two surfaces had no test at all - the terminal menu
and the Streamlit app - and one (the CI action) had none that would notice a regression.

Tests first, per the brief; product code changed only where a surface did not work, and what that
was is named in the report.

The provider list is a public surface too: the menu numbers it and a script may read it, so its
ORDER is pinned here - a provider is appended, never inserted.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


#: The key the stub's LISTING accepts. A menu that reads the wrong variable sends none or another
#: value, gets 401, and the test fails - which is the point (t-1800).
LISTING_KEY = "listing-key"


class _Gateway(BaseHTTPRequestHandler):
    """The gateway: attribution headers and the right key for the listing, chat answered.

    The **listing** (`GET /models`) is refused with 401 unless ``Authorization`` carries
    :data:`LISTING_KEY`, so a regression to ``OPENAI_COMPATIBLE_API_KEY`` - or to no key at all -
    fails the test instead of passing quietly. Chat calls carry whatever key the provider was built
    with, as a real gateway would accept a valid key from either.
    """

    #: Off for the fixture that stands in for a non-attribution gateway (openrouter, compatible).
    attribution_required = True

    def _answer(self, ok: bool, body: dict[str, object], *, status: int | None = None) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status or (200 if ok else 400))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _guarded(self) -> bool:
        if not self.attribution_required:
            return True
        if self.headers.get("x-opencode-client") and self.headers.get("x-opencode-session"):
            return True
        self._answer(False, {"error": {"message": "MissingSessionID"}})
        return False

    def _listing_allowed(self) -> bool:
        if self.headers.get("Authorization") == f"Bearer {LISTING_KEY}":
            return True
        self._answer(False, {"error": {"message": "Invalid API key"}}, status=401)
        return False

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
        if not self._guarded() or not self._listing_allowed():
            return
        self._answer(True, {"data": [{"id": "deepseek-v4.1-flash"}]})

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self._guarded():
            self._answer(
                True,
                {
                    "model": "deepseek-v4.1-flash",
                    "choices": [{"message": {"content": "OK"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                },
            )

    def log_message(self, *args: object) -> None:
        """Silence the request log."""


@pytest.fixture
def gateway() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def plain_gateway() -> Iterator[str]:
    """A gateway that needs only the key on the listing - the shape openrouter/compatible meet."""
    _Gateway.attribution_required = False
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        _Gateway.attribution_required = True
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _clean_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No real key, no saved settings, and the storage writes into a temporary root."""
    import src.settings_store as store

    monkeypatch.setattr(store, "_settings_path", lambda: tmp_path / "settings.enc")
    for name in (
        "LLM_PROVIDER",
        "OPENCODE_GO_API_KEY",
        "OPENCODE_GO_BASE_URL",
        "OPENCODE_GO_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "OPENAI_COMPATIBLE_BASE_URL",
        "OPENAI_COMPATIBLE_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))


# ---------------------------------------------------------------------------
# 1. The terminal menu
# ---------------------------------------------------------------------------


def test_the_menu_prompts_for_the_key_and_builds_a_working_gateway_client(gateway: str) -> None:
    """Picking the gateway in the menu asks for its key and leaves a client that answers.

    The shape follows ``tests/test_cli_configure_llm.py``: ``print_menu`` returns the index,
    ``read_optional`` supplies the answers, and the prompt is patched so the test never reads
    stdin.
    """
    from src.cli import menu_renderer
    from src.llm_client import LLMClient

    index = menu_renderer.SUPPORTED_PROVIDERS.index("opencode-go")
    with (
        patch.object(menu_renderer, "print_menu", return_value=index),
        # the gateway has no default endpoint, so the menu requires one (read_non_empty)
        patch.object(menu_renderer, "read_non_empty", return_value=gateway),
        patch.object(menu_renderer, "read_optional", side_effect=["deepseek-v4.1-flash"]),
        patch.object(menu_renderer, "_get_available_models", return_value=[]),
        patch.object(menu_renderer, "_prompt_openai_api_key", return_value=LISTING_KEY) as prompt,
    ):
        provider, base_url, model = menu_renderer.configure_llm("openai-local", "http://localhost:8080", "llama")

    prompt.assert_called_once()
    assert provider == "opencode-go"
    assert base_url == gateway
    assert model == "deepseek-v4.1-flash"

    # The client the menu's answers produce really talks to the gateway.
    client = LLMClient(provider=provider, base_url=base_url, model=model)
    assert client.list_models(timeout=5) == ["deepseek-v4.1-flash"]


def test_the_menu_puts_the_key_in_the_providers_own_variable(gateway: str) -> None:
    """``OPENCODE_GO_API_KEY``, not ``OPENAI_API_KEY``: the provider reads its own name."""
    from src.cli import menu_renderer

    index = menu_renderer.SUPPORTED_PROVIDERS.index("opencode-go")
    with (
        patch.object(menu_renderer, "print_menu", return_value=index),
        patch.object(menu_renderer, "read_non_empty", return_value=gateway),
        patch.object(menu_renderer, "read_optional", side_effect=["deepseek-v4.1-flash"]),
        patch.object(menu_renderer, "_get_available_models", return_value=[]),
        patch.object(menu_renderer, "_prompt_openai_api_key", return_value=LISTING_KEY),
    ):
        menu_renderer.configure_llm("openai-local", "http://localhost:8080", "llama")

    assert os.environ.get("OPENCODE_GO_API_KEY") == LISTING_KEY
    assert "OPENAI_API_KEY" not in os.environ, "the key was written to the wrong variable"


def test_the_menu_lists_the_gateways_models_with_the_providers_own_key(
    gateway: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The menu's listing must carry BOTH halves (t-1796, tightened in t-1800).

    The stub refuses the listing with 401 unless ``Authorization`` carries the key the provider's
    own variable holds, and with 400 unless both attribution headers are present. So this fails if
    the menu reads ``OPENAI_COMPATIBLE_API_KEY`` - the value is deliberately set to something else -
    or forgets the attribution headers.
    """
    from src.cli import menu_renderer

    monkeypatch.setenv("OPENCODE_GO_API_KEY", LISTING_KEY)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "the-wrong-variable")

    models = menu_renderer._get_available_models("opencode-go", gateway)

    assert models == ["deepseek-v4.1-flash"], f"the menu's listing got no models back: {models}"


def test_the_listing_uses_each_providers_own_key_variable(plain_gateway: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """openrouter and a generic compatible endpoint keep reading the compatible variable."""
    from src.cli import menu_renderer

    monkeypatch.setenv("OPENCODE_GO_API_KEY", "not-the-compatible-key")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", LISTING_KEY)

    for provider in ("openrouter", "openai-compatible"):
        assert menu_renderer._get_available_models(provider, plain_gateway) == ["deepseek-v4.1-flash"], provider


# ---------------------------------------------------------------------------
# 2. The app
# ---------------------------------------------------------------------------


def test_the_sidebar_offers_the_gateway_and_a_key_box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sidebar lists the provider, and choosing it opens the key box with its own help."""
    from tests.streamlit_app_test_helpers import build_sidebar_app

    app = build_sidebar_app()
    providers = app.sidebar.selectbox[0]
    # the option list is formatted with PROVIDER_LABELS, the value is the provider key
    assert "OpenCode Go (cloud)" in list(providers.options), providers.options

    providers.set_value("opencode-go")
    app.run()

    labels = [box.label for box in app.sidebar.text_input]
    assert "API Key" in labels, labels
    key_box = next(box for box in app.sidebar.text_input if box.label == "API Key")
    assert "OPENCODE_GO_API_KEY" in key_box.help, key_box.help


def test_a_key_typed_in_the_sidebar_builds_the_gateway_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gateway: str
) -> None:
    """What the box is for: the typed key reaches the provider, which then answers."""
    from tests.streamlit_app_test_helpers import build_sidebar_app

    app = build_sidebar_app()
    app.sidebar.selectbox[0].set_value("opencode-go")
    app.run()

    base_url_box = next(box for box in app.sidebar.text_input if box.label == "Provider Base URL")
    base_url_box.set_value(gateway)
    next(box for box in app.sidebar.text_input if box.label == "API Key").set_value(LISTING_KEY)
    app.run()

    assert os.environ.get("OPENCODE_GO_API_KEY") == LISTING_KEY, (
        "the key typed in the sidebar did not reach the provider's variable"
    )
    from src.llm_providers import get_provider

    provider = get_provider("opencode-go", base_url=gateway)
    assert provider.list_models(timeout=5) == ["deepseek-v4.1-flash"]


# ---------------------------------------------------------------------------
# 3. The CI action
# ---------------------------------------------------------------------------


def test_the_action_forwards_the_four_settings() -> None:
    """The action passes provider, model, base URL and key to the driver as explicit flags."""
    script = (REPO_ROOT / "action" / "entrypoint.sh").read_text(encoding="utf-8")

    assert "--provider" in script
    assert "--model" in script
    assert "--llm-base-url" in script
    assert "--llm-api-key" in script
    assert "FORCE_PROVIDER" in script, "the action lets a caller force a provider"


def test_the_drivers_flags_reach_the_gateway(gateway: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The action's shape, driven for real: ``--llm-api-key`` with ``--provider opencode-go``.

    The action cannot export ``OPENCODE_GO_*`` itself, so this is the path that must work: the key
    arrives as a flag and has to land in the variable the provider reads.
    """
    from src.cli.headless import EXIT_CONFIG_ERROR, build_parser, run

    monkeypatch.setenv("AITEST_SELF_TEST", "1")
    args = build_parser().parse_args(
        [
            "--story",
            "a visitor opens the page",
            "--url",
            "http://localhost:9",
            "--provider",
            "opencode-go",
            "--llm-base-url",
            gateway,
            "--llm-api-key",
            "action-key",
            "--model",
            "deepseek-v4.1-flash",
        ]
    )

    # The run itself cannot finish without a model server at the target URL; what this asserts is
    # that the driver got far enough to build the provider instead of refusing the key.
    code = run(args)

    assert code != EXIT_CONFIG_ERROR, "the action's key was refused by the provider"
    assert os.environ.get("OPENCODE_GO_API_KEY") == "action-key", (
        "the key from --llm-api-key did not reach OPENCODE_GO_API_KEY"
    )


def test_the_action_documents_the_gateway() -> None:
    """A buyer reading the action's inputs must find the provider named, not left to guess."""
    action = (REPO_ROOT / "action.yml").read_text(encoding="utf-8")
    ci_doc = (REPO_ROOT / "docs" / "ci.md").read_text(encoding="utf-8")

    text = action + ci_doc
    assert "opencode-go" in text, "the action never names the gateway provider"


# ---------------------------------------------------------------------------
# The provider list is append-only
# ---------------------------------------------------------------------------


def test_the_provider_list_is_appended_to_never_inserted() -> None:
    """The menu numbers this list and a script may read it: order is a public surface.

    A new provider goes on the END. If this fails, a provider was inserted or removed and every
    documented menu number after it has moved.
    """
    from src.provider_config import SUPPORTED_PROVIDERS

    documented = (
        "ollama",
        "lm-studio",
        "openai-local",
        "openai",
        "azure-openai",
        "openai-compatible",
        "openrouter",
        "opencode-go",
    )

    assert SUPPORTED_PROVIDERS == documented, (
        "the provider list changed order or membership; append instead of inserting, and update "
        f"this pin: {SUPPORTED_PROVIDERS}"
    )
