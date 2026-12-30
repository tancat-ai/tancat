"""j-0601: current llama.cpp defaults to port 9931; TanCat probes both 9931 and 8080.

Upstream llama.cpp changed its default ``--port`` from 8080 to 9931 (2026). Existing
launchers pass ``--port 8080`` and keep working, so discovery, local provider probes,
doctor and the docs must know both ports, with 8080 still tried first and kept as the
explicit default address.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from src import doctor
from src.cli import main as cli_main
from src.cli.session import Session, resolve_connection
from src.llm_discovery import LOCAL_ENDPOINTS, LocalEndpoint, Suggestion, discover_local_endpoint
from src.llm_providers import OpenAIProvider, auto_detect_provider
from src.provider_config import DEFAULT_PROVIDER, get_provider_defaults
from src.settings_store import DEFAULT_SETTINGS

ROOT = Path(__file__).resolve().parents[1]
LLAMA_8080 = "http://127.0.0.1:8080"
LLAMA_9931 = "http://127.0.0.1:9931"


def _response(status_code: int) -> Any:
    """Minimal httpx response stand-in; the probes only read status_code."""

    class _Response:
        def __init__(self) -> None:
            self.status_code = status_code

    return _Response()


def test_local_endpoints_put_both_llama_ports_first_in_order() -> None:
    assert [(endpoint.provider, endpoint.label, endpoint.base_url) for endpoint in LOCAL_ENDPOINTS] == [
        ("openai-local", "llama.cpp", LLAMA_8080),
        ("openai-local", "llama.cpp", LLAMA_9931),
        ("ollama", "Ollama", "http://127.0.0.1:11434"),
        ("lm-studio", "LM Studio", "http://127.0.0.1:1234"),
    ]


def test_discovery_picks_llama_on_9931_when_8080_is_silent() -> None:
    seen: list[str] = []

    def probe(endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
        seen.append(endpoint.base_url)
        return ["Qwen3-27B-UD-Q4_K_XL.gguf"] if endpoint.base_url == LLAMA_9931 else []

    suggestion = discover_local_endpoint(probe=probe)

    assert suggestion is not None
    assert suggestion.endpoint.provider == "openai-local"
    assert suggestion.endpoint.label == "llama.cpp"
    assert suggestion.endpoint.base_url == LLAMA_9931
    assert suggestion.model == "Qwen3-27B-UD-Q4_K_XL.gguf"
    assert seen == [LLAMA_8080, LLAMA_9931], "8080 is probed first, then 9931"


def test_provider_local_ports_and_detect_use_9931_without_changing_the_8080_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert OpenAIProvider.LOCAL_DEFAULT_PORTS == [8080, 9931, 8000, 5000]

    calls: list[str] = []

    def only_9931(url: str, timeout: float = 0) -> Any:
        calls.append(url)
        if "localhost:9931" in url:
            return _response(200)
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", only_9931)
    provider = OpenAIProvider(is_local=True, base_url="http://localhost:8080")

    assert provider._detect_local_url(timeout=0.1) == "http://localhost:9931/v1"
    assert calls == [
        "http://localhost:8080/v1/models",
        "http://localhost:9931/v1/models",
    ]

    calls.clear()

    def nothing_up(url: str, timeout: float = 0) -> Any:
        calls.append(url)
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", nothing_up)
    assert provider._detect_local_url(timeout=0.1) == "http://localhost:8080/v1"
    assert [url.split("/")[2] for url in calls] == [
        "localhost:8080",
        "localhost:9931",
        "localhost:8000",
        "localhost:5000",
    ]


def test_auto_detect_provider_finds_llama_on_9931(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_get(url: str, timeout: float = 0) -> Any:
        calls.append(url)
        return _response(200 if "localhost:9931" in url else 503)

    monkeypatch.setattr(httpx, "get", fake_get)
    provider = auto_detect_provider()

    assert isinstance(provider, OpenAIProvider)
    assert provider.provider_name == "openai-local"
    assert provider.base_url == "http://localhost:9931/v1"
    assert calls[:2] == [
        "http://localhost:8080/v1/models",
        "http://localhost:9931/v1/models",
    ]


def test_explicit_default_address_stays_8080_and_explicit_9931_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setattr("src.cli.session.load_setting", lambda *args, **kwargs: "")

    assert DEFAULT_PROVIDER == "openai-local"
    assert DEFAULT_SETTINGS["provider"] == "openai-local"
    assert get_provider_defaults("openai-local") == ("http://localhost:8080", "llama")

    default = resolve_connection(provider_flag="openai-local")
    assert default.base_url == "http://localhost:8080"

    explicit = resolve_connection(provider_flag="openai-local", base_url_flag="http://127.0.0.1:9931")
    assert explicit.base_url == "http://127.0.0.1:9931"


def test_doctor_reports_a_llama_server_found_on_9931() -> None:
    endpoint = LocalEndpoint(provider="openai-local", label="llama.cpp", base_url=LLAMA_9931)
    result = doctor.check_model(Suggestion(endpoint=endpoint, model="Qwen3-27B"), provider="openai-local")

    assert result.ok is True
    assert "llama.cpp" in result.detail
    assert LLAMA_9931 in result.detail

    missing = doctor.check_model(None, provider="openai-local")
    assert missing.ok is False
    assert missing.detail == "No local AI model answered on 8080, 9931, 11434 or 1234."


def test_cli_first_run_offers_llama_on_9931(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    endpoint = LocalEndpoint(provider="openai-local", label="llama.cpp", base_url=LLAMA_9931)
    suggestion = Suggestion(endpoint=endpoint, model="Qwen3-27B")

    monkeypatch.setattr("src.llm_discovery.should_probe", lambda **kwargs: True)
    monkeypatch.setattr("src.llm_discovery.first_run_suggestion", lambda **kwargs: suggestion)
    monkeypatch.setattr(cli_main, "_apply_session_llm_config", lambda session: None)
    session = Session()

    cli_main._offer_found_endpoint(session)

    assert session.provider == "openai-local"
    assert session.provider_base_url == LLAMA_9931
    assert session.model_name == "Qwen3-27B"
    assert f"Found llama.cpp at {LLAMA_9931} - using it." in capsys.readouterr().out


def test_docs_and_landing_say_llama_cpp_defaults_to_9931_and_probes_both_ports() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    configure = (ROOT / "docs" / "user" / "getting-started" / "configure-llm.md").read_text(encoding="utf-8")
    first_run = (ROOT / "docs" / "user" / "getting-started" / "first-run.md").read_text(encoding="utf-8")
    install = (ROOT / "docs" / "user" / "getting-started" / "install.md").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    landing = (ROOT / "landing" / "index.html").read_text(encoding="utf-8")

    assert "9931" in readme and "8080" in readme and "probes" in readme
    assert "probes both `http://127.0.0.1:8080` and `http://127.0.0.1:9931`" in configure
    assert "port 9931" in configure and "9931" in configure and "8080" in configure
    assert "http://127.0.0.1:9931" in first_run and "http://127.0.0.1:8080" in first_run
    assert "four" in first_run
    assert "defaults to port 9931" in install and "probes both 9931 and 8080" in install
    assert "localhost:8080 and :9931" in env_example
    assert "current llama.cpp defaults to port 9931" in landing
    assert "probes both 9931 and 8080" in landing
    assert "llama.cpp @ localhost:9931 or 8080" in landing
