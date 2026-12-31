"""j-0601: current llama.cpp defaults to port 9931; TanCat probes 8080 then 9931.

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
from src.cli import headless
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


def _clear_connection_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.cli.session as session_mod
    import src.settings_store as store

    for name in ("LLM_PROVIDER", "OPENAI_BASE_URL", "OPENAI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(session_mod, "load_setting", lambda key, default=None: default)
    monkeypatch.setattr(store, "load_setting", lambda key, default=None: default)


def _fake_ports(monkeypatch: pytest.MonkeyPatch, up_ports: set[int]) -> list[str]:
    """Make the real probe see fake HTTP answers on loopback; never mock the probe itself."""
    calls: list[str] = []

    class _Reply:
        def __init__(self) -> None:
            self.status_code = 200

    def fake_get(url: str, timeout: float | None = None) -> Any:
        calls.append(url)
        port = int(url.split("/")[2].split(":")[1])
        if port in up_ports:
            return _Reply()
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", fake_get)
    return calls


def _run_check_llm(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], flags: Sequence[str] = (), *, ok: bool = True
) -> tuple[int, str, str]:
    import src.llm_health as health
    from src.llm_health import HealthCheckResult

    seen = ""

    def fake_check(client: Any, requested_model: str | None = None) -> HealthCheckResult:
        nonlocal seen
        seen = client.base_url
        return HealthCheckResult(
            provider=client.provider_name,
            base_url=client.base_url,
            requested_model=requested_model or client.model,
            reachable=ok,
            key_ok=True,
            model_available=ok,
            capability_ok=ok,
        )

    monkeypatch.setattr(health, "check_llm", fake_check)
    rc = headless.check_llm_main(cli_main.build_parser().parse_args(["check-llm", *flags]))
    return rc, seen, capsys.readouterr().out


def _run_headless(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    flags: Sequence[str] = (),
) -> tuple[int, str]:
    package = tmp_path / "pkg"
    package.mkdir(exist_ok=True)
    test_file = package / "test_demo.py"
    test_file.write_text("def test_demo(page):\n    pass\n", encoding="utf-8")
    captured = ""

    async def fake_pipeline(**kwargs: Any) -> None:
        nonlocal captured
        captured = str(kwargs["base_url"])
        session = kwargs["session"]
        session.set("pipeline_saved_path", str(test_file))
        session.set("pipeline_results", "def test_demo(page):\n    pass\n")
        session.set("pipeline_conditions", [])

    monkeypatch.setattr(headless, "_apply_extra_headers", lambda flags: "")
    monkeypatch.setattr(headless, "_license_usage_section", lambda: {})
    monkeypatch.setattr(headless, "init_storage", lambda root=None, workspace="default": None)
    monkeypatch.setattr(headless, "_write_reports", lambda *a, **k: headless.WrittenReports())
    monkeypatch.setattr(headless, "_run_pipeline_async", fake_pipeline)
    monkeypatch.setenv("AITEST_SELF_TEST", "1")
    rc = headless.main(["--story", "story", "--url", "http://localhost:8781/", "--workspace", "ws", "--json", *flags])
    capsys.readouterr()
    return rc, captured


@pytest.mark.parametrize(
    ("up_ports", "expected_url", "expected_calls"),
    [
        (
            {9931},
            "http://localhost:9931/v1",
            ["http://localhost:8080/v1/models", "http://localhost:9931/v1/models"],
        ),
        ({8080}, "http://localhost:8080/v1", ["http://localhost:8080/v1/models"]),
        ({8080, 9931}, "http://localhost:8080/v1", ["http://localhost:8080/v1/models"]),
    ],
)
def test_headless_check_llm_probes_default_openai_local_port(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    up_ports: set[int],
    expected_url: str,
    expected_calls: list[str],
) -> None:
    _clear_connection_sources(monkeypatch)
    calls = _fake_ports(monkeypatch, up_ports)

    rc, used, _out = _run_check_llm(monkeypatch, capsys)

    assert rc == 0
    assert used == expected_url
    assert calls == expected_calls


@pytest.mark.parametrize(
    ("up_ports", "expected_url", "expected_calls"),
    [
        (
            {9931},
            "http://localhost:9931/v1",
            ["http://localhost:8080/v1/models", "http://localhost:9931/v1/models"],
        ),
        ({8080}, "http://localhost:8080/v1", ["http://localhost:8080/v1/models"]),
        ({8080, 9931}, "http://localhost:8080/v1", ["http://localhost:8080/v1/models"]),
    ],
)
def test_headless_run_probes_default_openai_local_port(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    up_ports: set[int],
    expected_url: str,
    expected_calls: list[str],
) -> None:
    _clear_connection_sources(monkeypatch)
    calls = _fake_ports(monkeypatch, up_ports)

    rc, used = _run_headless(monkeypatch, capsys, tmp_path)

    assert rc == 0
    assert used == expected_url
    assert calls == expected_calls


@pytest.mark.parametrize("source", ["flag", "saved", "env"])
def test_headless_keeps_explicit_base_url_from_flag_saved_or_env(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    source: str,
) -> None:
    explicit = "http://127.0.0.1:9931/v1"
    flags: list[str] = []
    _clear_connection_sources(monkeypatch)
    if source == "flag":
        flags = ["--provider", "openai-local", "--llm-base-url", explicit]
    elif source == "saved":
        import src.cli.session as session_mod

        monkeypatch.setattr(
            session_mod,
            "load_setting",
            lambda key, default=None: explicit if key == "provider_base_url" else default,
        )
    else:
        monkeypatch.setenv("OPENAI_BASE_URL", explicit)
    calls = _fake_ports(monkeypatch, {8080, 9931})

    rc, check_used, _out = _run_check_llm(monkeypatch, capsys, flags)
    run_rc, run_used = _run_headless(monkeypatch, capsys, tmp_path, flags)

    assert rc == 0
    assert run_rc == 0
    assert check_used == explicit
    assert run_used == explicit
    assert calls == [], "an explicit base URL must not trigger the default-port probe"


def test_headless_no_server_falls_back_to_8080_and_error_names_both_ports(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _clear_connection_sources(monkeypatch)
    calls = _fake_ports(monkeypatch, set())

    rc, used, out = _run_check_llm(monkeypatch, capsys, ok=False)

    assert rc == 1
    assert used == "http://localhost:8080/v1"
    assert calls == [
        "http://localhost:8080/v1/models",
        "http://localhost:9931/v1/models",
        "http://localhost:8000/v1/models",
        "http://localhost:5000/v1/models",
    ]
    assert "Could not connect to the model server at http://localhost:8080 or http://localhost:9931." in out
    assert "set the model address with --llm-base-url or in Configure LLM" in out


def test_headless_run_no_server_falls_back_to_8080(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _clear_connection_sources(monkeypatch)
    calls = _fake_ports(monkeypatch, set())

    rc, used = _run_headless(monkeypatch, capsys, tmp_path)

    assert rc == 0
    assert used == "http://localhost:8080/v1"
    assert calls == [
        "http://localhost:8080/v1/models",
        "http://localhost:9931/v1/models",
        "http://localhost:8000/v1/models",
        "http://localhost:5000/v1/models",
    ]


def test_check_llm_help_names_both_ports(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli_main.build_parser().parse_args(["check-llm", "--help"])
    printed = " ".join(capsys.readouterr().out.split())
    assert "http://localhost:8080 then http://localhost:9931" in printed
    assert "when no base URL is set" in printed


def test_docs_and_landing_say_llama_cpp_defaults_to_9931_and_probes_both_ports() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    configure = (ROOT / "docs" / "user" / "getting-started" / "configure-llm.md").read_text(encoding="utf-8")
    first_run = (ROOT / "docs" / "user" / "getting-started" / "first-run.md").read_text(encoding="utf-8")
    install = (ROOT / "docs" / "user" / "getting-started" / "install.md").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    landing = (ROOT / "landing" / "index.html").read_text(encoding="utf-8")

    assert "configure-llm.md" in readme and "9931" not in readme and "8080" not in readme
    assert "explicit default address is `http://localhost:8080`" in configure
    assert "`:8080` then `:9931`" in configure
    assert "port 9931" in configure and "9931" in configure and "8080" in configure
    assert "`http://127.0.0.1:8080` then" in first_run and "http://127.0.0.1:9931" in first_run
    assert "four" in first_run
    assert "defaults to port 9931" in install and "probes 8080 then 9931" in install
    assert "localhost:8080 and :9931" in env_example
    assert "9931" not in landing and "8080" not in landing
    assert "OpenAI-compatible endpoint is all it needs." in landing
    assert "llama.cpp, Ollama, or LM Studio" in landing
    assert "Swap models at any time by changing the endpoint." in landing
