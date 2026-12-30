"""t-1790: a cloud gateway that needs its own header must work.

The owner met one on 2026-12-12 (pre-v1 row A12): his key authenticated and listed 37 models, but
every chat call answered ``400 MissingSessionID`` until an ``x-opencode-session`` header was sent.
TanCat had no way to send one, so a key from that gateway could not be used at all.

Held here:

* a gateway that requires a header answers both the listing call and the chat call once the header
  is configured - through the provider, and through the CLI's session-level set;
* a malformed pair is refused by name, with a sentence that says what to type;
* a secret-looking header's value never reaches a log line;
* ``tancat --version`` names the provider and model of the **last run**, and says plainly when it is
  showing the saved setting instead.

The gateway is a local stub server: no network, no model, no key.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from src.llm_headers import (
    HEADERS_ENV,
    HeaderError,
    describe,
    is_secret,
    parse_env_value,
    parse_pair,
    parse_pairs,
    resolve,
)

REQUIRED = "x-opencode-session"


class _Gateway(BaseHTTPRequestHandler):
    """A gateway that refuses every call without its own header, and says so the way it did.

    It also demands the two attribution headers Pi sends when that mode is on, so the
    ``opencode-go`` provider can be held to it.
    """

    require_attribution = False
    seen_headers: list[dict[str, str]] = []

    def _answer(self, ok: bool, body: dict[str, object]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _guarded(self) -> bool:
        _Gateway.seen_headers.append(dict(self.headers))
        if _Gateway.require_attribution:
            if self.headers.get("x-opencode-client") and self.headers.get("x-opencode-session"):
                return True
            self._answer(False, {"error": {"message": "MissingSessionID", "type": "invalid_request_error"}})
            return False
        if self.headers.get(REQUIRED) == "abc123":
            return True
        self._answer(False, {"error": {"message": "MissingSessionID", "type": "invalid_request_error"}})
        return False

    def do_GET(self) -> None:  # noqa: N802 - the name is BaseHTTPRequestHandler's contract
        if not self._guarded():
            return
        self._answer(True, {"data": [{"id": "gateway-model"}]})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        if not self._guarded():
            return
        self._answer(
            True,
            {
                "model": "gateway-model",
                "choices": [{"message": {"content": "hello from the gateway"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2},
            },
        )

    def log_message(self, *args: object) -> None:
        """Silence the request log; the test asserts on answers, not on the server's chatter."""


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


# ---------------------------------------------------------------------------
# The gateway
# ---------------------------------------------------------------------------


def test_the_gateway_refuses_without_the_header(gateway: str) -> None:
    """The control: this is the 400 the owner met, so the passing case proves something."""
    from src.llm_providers import get_provider

    provider = get_provider("openai-compatible", base_url=gateway, api_key="k", extra_headers={})

    import httpx

    with pytest.raises(httpx.HTTPStatusError):
        provider.list_models(timeout=5)


def test_a_required_header_reaches_both_the_listing_and_the_chat_call(gateway: str) -> None:
    """One configured header, both calls: the client carries it, so nothing has to remember."""
    from src.llm_providers import ChatMessage, get_provider

    provider = get_provider(
        "openai-compatible",
        base_url=gateway,
        api_key="k",
        extra_headers={REQUIRED: "abc123"},
    )

    assert provider.list_models(timeout=5) == ["gateway-model"]
    answer = provider.complete([ChatMessage(role="user", content="hi")], model="gateway-model", timeout=5)
    assert answer.content == "hello from the gateway"


def test_the_cli_session_set_reaches_a_client_built_with_no_arguments(gateway: str) -> None:
    """The CLI resolves the precedence once, sets it on the client class, and the pipeline's own
    ``LLMClient()`` calls inherit it - which is the path a real run takes.
    """
    from src.llm_client import LLMClient

    LLMClient.set_session_extra_headers({REQUIRED: "abc123"})
    try:
        client = LLMClient(provider="openai-compatible", base_url=gateway, model="gateway-model", api_key="k")
        # The listing call is enough: it is the call the gateway refused first, and it goes through
        # a fresh client the provider builds itself.
        assert client.list_models(timeout=5) == ["gateway-model"]
    finally:
        LLMClient.set_session_extra_headers(None)


def test_the_environment_variable_is_the_last_rank(gateway: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.llm_providers import get_provider

    monkeypatch.setenv(HEADERS_ENV, f"{REQUIRED}:abc123")

    provider = get_provider("openai-compatible", base_url=gateway, api_key="k")
    assert provider.list_models(timeout=5) == ["gateway-model"]


# ---------------------------------------------------------------------------
# Parsing and precedence
# ---------------------------------------------------------------------------


def test_a_pair_is_key_colon_value() -> None:
    assert parse_pair("x-opencode-session: abc123 ") == (REQUIRED, "abc123")
    assert parse_pairs(["a:1", "b:2"]) == {"a": "1", "b": "2"}
    assert parse_pairs(["a:1", "a:2"]) == {"a": "2"}, "a later pair wins"


@pytest.mark.parametrize(
    ("pair", "reason"),
    [
        ("no-colon", "has no colon"),
        (":value", "needs a name"),
        ("bad name:x", "is not valid"),
        ("empty:", "has no value"),
    ],
)
def test_a_malformed_pair_is_refused_by_name(pair: str, reason: str) -> None:
    with pytest.raises(HeaderError) as raised:
        parse_pair(pair)

    assert reason in str(raised.value), f"the reason did not name the problem: {raised.value}"


def test_the_environment_value_separates_pairs_with_semicolons() -> None:
    assert parse_env_value("a:1;b:2") == {"a": "1", "b": "2"}
    assert parse_env_value("  ") == {}
    with pytest.raises(HeaderError):
        parse_env_value("a:1;broken")


def test_the_flag_beats_the_saved_setting_which_beats_the_environment() -> None:
    saved = "saved-header:saved-value"
    env = "env-header:env-value"

    headers, source = resolve(flags=["flag-header:flag-value"], saved=saved, env=env)
    assert source == "flag"
    assert headers == {"flag-header": "flag-value"}, "the ranks are not merged"

    headers, source = resolve(flags=[], saved=saved, env=env)
    assert source == "saved setting"
    assert headers == {"saved-header": "saved-value"}

    headers, source = resolve(flags=[], saved="", env=env)
    assert source == "environment"
    assert headers == {"env-header": "env-value"}

    assert resolve(flags=[], saved="", env="") == ({}, "none")


# ---------------------------------------------------------------------------
# Secrets never reach a log
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["authorization", "x-api-key", "X-Session-Token", "api-key", "token"])
def test_a_secret_looking_name_is_recognised(name: str) -> None:
    assert is_secret(name)


def test_a_secret_value_is_redacted_and_never_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "s3cr3t-value-that-must-not-be-printed"
    monkeypatch.setenv(HEADERS_ENV, f"authorization:{secret};x-team:core")

    from src.llm_providers import get_provider

    with caplog.at_level("DEBUG"):
        get_provider("openai-local", base_url="http://127.0.0.1:9")

    assert secret not in caplog.text, f"a header value reached the log:\n{caplog.text}"
    assert "authorization" in caplog.text, "the header names should be loggable"

    rendered = describe({"authorization": secret, "x-team": "core"})
    assert secret not in rendered
    assert "core" in rendered, "a non-secret value may be shown"


# ---------------------------------------------------------------------------
# The version line
# ---------------------------------------------------------------------------


def _version(monkeypatch: pytest.MonkeyPatch, root: Path) -> str:
    from src.pipeline_artifact_manager import PackageManifest, save_package_manifest

    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(root))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    from src.storage import init_storage, reset_storage

    reset_storage()
    init_storage(root=root, workspace="default")
    package = root / "generated_tests" / "test_20261212_login"
    package.mkdir(parents=True, exist_ok=True)
    save_package_manifest(
        package,
        PackageManifest(
            package_name=package.name,
            created_at="2026-12-12T10:00:00+00:00",
            provider="openai",
            model="gpt-4o-mini",
        ),
    )

    from src.cli.main import _version_info

    try:
        return _version_info()
    finally:
        reset_storage()


def test_the_version_line_names_the_last_runs_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    text = _version(monkeypatch, tmp_path / "root")

    assert "Model: OpenAI (cloud), model gpt-4o-mini" in text, text
    assert "the last run" in text


def test_the_version_line_says_when_it_is_showing_the_saved_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.storage import init_storage, reset_storage

    monkeypatch.setenv("AITEST_STORAGE_ROOT", str(tmp_path / "empty"))
    monkeypatch.setenv("TANCAT_WORKSPACE", "default")
    reset_storage()
    init_storage(root=tmp_path / "empty", workspace="default")
    from src.cli.main import _version_info

    try:
        text = _version_info()
    finally:
        reset_storage()

    assert "Model: not checked yet (OpenAI-Compatible (local), default model llama)" in text, text
    assert "the last run" not in text
    assert "precedence" not in text


# ---------------------------------------------------------------------------
# The opencode-go provider (t-1790 addendum)
# ---------------------------------------------------------------------------


@pytest.fixture
def attribution_gateway() -> Iterator[str]:
    """The same gateway, but it wants Pi's two headers instead of one configured header."""
    _Gateway.require_attribution = True
    _Gateway.seen_headers = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        _Gateway.require_attribution = False
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_opencode_go_provider_sends_both_headers_on_every_call(attribution_gateway: str) -> None:
    """No configuration: the provider is the configuration."""
    from src.llm_providers import ChatMessage, get_provider

    provider = get_provider("opencode-go", base_url=attribution_gateway, api_key="k")

    assert provider.list_models(timeout=5) == ["gateway-model"]
    answer = provider.complete([ChatMessage(role="user", content="hi")], model="gateway-model", timeout=5)
    assert answer.content == "hello from the gateway"

    seen = _Gateway.seen_headers
    assert len(seen) >= 2, "the listing and the chat call are both recorded"
    for headers in seen:
        assert headers.get("x-opencode-client", "").startswith("tancat-"), headers.get("x-opencode-client")
        assert len(headers.get("x-opencode-session", "")) == 32


def _session_of(provider: object) -> str:
    """The session header a provider's HTTP client carries (the client is the provider's own)."""
    from typing import Any, cast

    client = cast("Any", provider)._client
    return str(client.headers["x-opencode-session"])


def test_the_session_is_one_per_run_and_a_new_one_after_reset(attribution_gateway: str) -> None:
    """Stable for the duration of a run, fresh for the next one - the contract Pi relies on."""
    from src.llm_headers import reset_session, session_id
    from src.llm_providers import get_provider

    first = reset_session()
    a = get_provider("opencode-go", base_url=attribution_gateway, api_key="k")
    b = get_provider("opencode-go", base_url=attribution_gateway, api_key="k")
    assert _session_of(a) == _session_of(b) == first
    assert session_id() == first

    second = reset_session()
    c = get_provider("opencode-go", base_url=attribution_gateway, api_key="k")
    assert second != first
    assert _session_of(c) == second


def test_the_client_header_names_the_product_and_its_version() -> None:
    from src.llm_headers import product_name

    assert product_name().startswith("tancat-")
    assert product_name() != "tancat-", "the version must be in the name"


def test_neither_attribution_header_value_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The owner asked for this by name: both values stay out of every log line."""
    from src.llm_headers import opencode_headers
    from src.llm_providers import get_provider

    monkeypatch.setenv(HEADERS_ENV, "x-team:core")
    headers = opencode_headers()
    with caplog.at_level("DEBUG"):
        get_provider("opencode-go", base_url="http://127.0.0.1:9", api_key="k")

    for value in headers.values():
        assert value not in caplog.text, f"a header value reached the log: {value}\n{caplog.text}"
    assert "x-opencode-client" in caplog.text, "the names are loggable"
    assert "x-team" in caplog.text


# ---------------------------------------------------------------------------
# The CLI surface
# ---------------------------------------------------------------------------


def test_the_cli_refuses_a_malformed_pair_before_any_request(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.cli.headless import build_parser, run

    monkeypatch.setenv("TANCAT_LICENCE_FILE", "")
    args = build_parser().parse_args(["--story", "s", "--url", "http://localhost:9", "--header", "broken"])

    assert run(args) == 2
    err = capsys.readouterr().err
    assert "KEY:VALUE" in err, f"the refusal did not say what to type: {err}"
    assert "--header x-opencode-session:abc123" in err


def test_the_cli_flag_wins_over_the_saved_setting_and_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.cli.headless import _apply_extra_headers
    from src.llm_client import LLMClient
    from src.settings_store import save_setting

    save_setting("llm_headers", "saved-rank:saved-value")
    monkeypatch.setenv(HEADERS_ENV, "env-rank:env-value")
    seen: list[dict[str, str] | None] = []
    monkeypatch.setattr(LLMClient, "set_session_extra_headers", classmethod(lambda cls, h: seen.append(h)))

    assert _apply_extra_headers(["flag-rank:flag-value"]) == ""
    assert seen == [{"flag-rank": "flag-value"}], "the flag must win, and the ranks must not merge"

    save_setting("llm_headers", "")
    monkeypatch.delenv(HEADERS_ENV, raising=False)


def test_the_saved_setting_is_used_when_no_flag_is_given(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``tancat config set llm_headers`` is the middle rank, and it really reaches the client."""
    from src.cli.headless import _apply_extra_headers
    from src.cli.main import _config_command
    from src.llm_client import LLMClient
    from src.settings_store import save_setting

    monkeypatch.setenv(HEADERS_ENV, "env-rank:env-value")
    save_setting("llm_headers", "")
    assert _config_command(["set", "llm_headers", f"{REQUIRED}:abc123"]) == 0
    seen: list[dict[str, str] | None] = []
    monkeypatch.setattr(LLMClient, "set_session_extra_headers", classmethod(lambda cls, h: seen.append(h)))

    assert _apply_extra_headers([]) == ""
    assert seen == [{REQUIRED: "abc123"}], "the saved setting outranks the environment"

    save_setting("llm_headers", "")
    capsys.readouterr()


def test_a_malformed_saved_setting_is_refused_when_it_is_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.cli.main import _config_command
    from src.settings_store import save_setting

    save_setting("llm_headers", "")
    assert _config_command(["set", "llm_headers", "no-colon-here"]) == 2
    assert "KEY:VALUE" in capsys.readouterr().err
