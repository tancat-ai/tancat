"""t-1793: the opencode-go provider must be usable from the environment, and a missing key is a sentence.

Minutes after PR 274 merged, with a real key exported:

    LLM_PROVIDER=opencode-go OPENCODE_GO_API_KEY=... OPENCODE_GO_BASE_URL=https://... OPENCODE_GO_MODEL=...
    tancat check-llm --provider opencode-go
    -> ValueError: API key is required for OpenAI-compatible providers. Set OPENAI_COMPATIBLE_API_KEY ...

Two faults: the ``OPENCODE_GO_*`` variables were documented but never read on that path (the
OpenAI-compatible parent demanded its key first), and a missing key came out as a traceback.

Held here:

* check-llm with only the ``OPENCODE_GO_*`` variables and ``LLM_PROVIDER`` reaches the provider and
  does not raise;
* no key at all: a non-zero exit, one sentence naming the variable, no traceback - for check-llm
  and for run;
* a saved ``openai-local`` setting does not silently win over an explicit ``--provider opencode-go``;
* the help says the ranks plainly (flag, then saved setting, then environment).
"""

from __future__ import annotations

import json
import os
import threading
from argparse import Namespace
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


class _Gateway(BaseHTTPRequestHandler):
    """The gateway as it behaves: attribution headers wanted, key wanted, models and chat served."""

    def _answer(self, ok: bool, body: dict[str, object]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(200 if ok else 400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _guarded(self) -> bool:
        if self.headers.get("x-opencode-client") and self.headers.get("x-opencode-session"):
            return True
        self._answer(False, {"error": {"message": "MissingSessionID"}})
        return False

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's contract
        if self._guarded():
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


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty saved-settings store, so a developer's real setting cannot decide these tests."""
    import src.settings_store as store

    monkeypatch.setattr(store, "_settings_path", lambda: tmp_path / "settings.enc")
    for name in (
        "LLM_PROVIDER",
        "OPENCODE_GO_API_KEY",
        "OPENCODE_GO_BASE_URL",
        "OPENCODE_GO_MODEL",
        "OPENAI_COMPATIBLE_API_KEY",
        "OPENAI_COMPATIBLE_BASE_URL",
        "OPENAI_COMPATIBLE_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TANCAT_LICENCE_FILE", str(tmp_path / "no-licence.json"))


def _env_only(monkeypatch: pytest.MonkeyPatch, gateway: str) -> None:
    """Exactly what the owner exported: the four variables and nothing else."""
    monkeypatch.setenv("LLM_PROVIDER", "opencode-go")
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "test-key")
    monkeypatch.setenv("OPENCODE_GO_BASE_URL", gateway)
    monkeypatch.setenv("OPENCODE_GO_MODEL", "deepseek-v4.1-flash")


def _check_llm_args(provider: str = "") -> Namespace:
    return Namespace(provider=provider, model="", llm_base_url="", header=[], json=True)


# ---------------------------------------------------------------------------
# The provider is usable from the environment alone
# ---------------------------------------------------------------------------


def test_check_llm_reaches_the_provider_from_the_environment(
    gateway: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The exact command that failed: the four variables, no flags."""
    from src.cli.headless import EXIT_OK, check_llm_main

    _env_only(monkeypatch, gateway)

    code = check_llm_main(_check_llm_args())

    out = capsys.readouterr()
    assert code == EXIT_OK, f"check-llm said {code}\n{out.err}"
    assert "Traceback" not in out.err
    payload = json.loads(out.out)
    assert payload["provider"] == "opencode-go", payload
    assert payload["ok"] is True, payload


def test_the_provider_resolves_its_own_three_variables(monkeypatch: pytest.MonkeyPatch, gateway: str) -> None:
    from src.llm_providers import OpenCodeGoProvider, get_provider

    _env_only(monkeypatch, gateway)

    provider = get_provider("opencode-go")
    assert isinstance(provider, OpenCodeGoProvider)
    assert provider.base_url == gateway
    headers = {key.lower(): value for key, value in provider._client.headers.items()}
    assert headers["x-opencode-client"].startswith("tancat-")


# ---------------------------------------------------------------------------
# A missing key is a sentence, not a traceback
# ---------------------------------------------------------------------------


def test_check_llm_without_a_key_says_which_variable_to_set(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from src.cli.headless import EXIT_CONFIG_ERROR, check_llm_main

    code = check_llm_main(_check_llm_args("opencode-go"))

    out = capsys.readouterr()
    assert code == EXIT_CONFIG_ERROR
    assert "Traceback" not in out.err + out.out
    assert out.err == ""
    payload = json.loads(out.out)
    assert payload["ok"] is False
    assert payload["exit_code"] == EXIT_CONFIG_ERROR
    assert "OPENCODE_GO_API_KEY" in payload["error"]
    assert payload["error"].startswith("No OpenCode Go API key was found.")


def test_run_without_a_key_says_which_variable_to_set(capsys: pytest.CaptureFixture[str]) -> None:
    """The same sentence from the other command that builds a provider."""
    from src.cli.headless import EXIT_CONFIG_ERROR, build_parser, run

    args = build_parser().parse_args(
        ["--story", "a visitor opens the page", "--url", "http://localhost:9", "--provider", "opencode-go"]
    )

    code = run(args)

    out = capsys.readouterr()
    assert code == EXIT_CONFIG_ERROR, f"run said {code}\n{out.err}"
    assert "Traceback" not in out.err
    assert "OPENCODE_GO_API_KEY" in out.err


def test_the_missing_endpoint_has_its_own_sentence(capsys: pytest.CaptureFixture[str]) -> None:
    from src.cli.headless import EXIT_CONFIG_ERROR, check_llm_main

    os.environ  # noqa: B018 - the fixture cleared the variables already
    code = check_llm_main(_check_llm_args("opencode-go"))

    assert code == EXIT_CONFIG_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert "OPENCODE_GO_API_KEY" in payload["error"]


# ---------------------------------------------------------------------------
# The saved setting does not beat an explicit --provider (the trap from today)
# ---------------------------------------------------------------------------


def test_an_explicit_provider_beats_a_saved_setting(
    gateway: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A saved ``openai-local`` used to win over the exported variable; the flag still wins."""
    from src.cli.headless import EXIT_OK, check_llm_main
    from src.settings_store import save_setting

    save_setting("provider", "openai-local")
    _env_only(monkeypatch, gateway)

    code = check_llm_main(_check_llm_args("opencode-go"))

    out = capsys.readouterr()
    assert code == EXIT_OK, f"the flag did not win:\n{out.err}"
    assert json.loads(out.out)["provider"] == "opencode-go"


def test_the_saved_setting_does_beat_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The documented order, unchanged - this is why the help line exists."""
    from src.cli.session import resolve_session_provider
    from src.settings_store import save_setting

    save_setting("provider", "openai-local")
    monkeypatch.setenv("LLM_PROVIDER", "opencode-go")

    assert resolve_session_provider("") == "openai-local"
    assert resolve_session_provider("opencode-go") == "opencode-go"


# ---------------------------------------------------------------------------
# The help says the ranks plainly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["check-llm", "run"])
def test_the_help_states_the_precedence(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    from src.cli.main import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args([command, "--help"])

    printed = " ".join(capsys.readouterr().out.split())
    assert "SAVED setting" in printed or "saved setting" in printed
    assert "$LLM_PROVIDER" in printed
    assert "--provider" in printed
