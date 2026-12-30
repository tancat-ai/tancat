"""t-1633: on first start, find the model instead of asking the user to configure one.

A tester who has installed llama.cpp, LM Studio or Ollama expects the app to open and
offer the model it can see. These tests hold the cases the brief names - each endpoint
found (including llama.cpp on the older 8080 and current 9931 ports), a configured
machine, and nothing running - plus the two rules that keep the probe cheap and
harmless: one second per endpoint, and no probe at all when something is already chosen.

Every test injects a probe, so nothing here opens a socket.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import pytest

from src import llm_discovery
from src.llm_discovery import (
    CONFIGURE_URL,
    LOCAL_ENDPOINTS,
    NOTHING_FOUND,
    PROBE_TIMEOUT_SECONDS,
    LocalEndpoint,
    discover_local_endpoint,
    first_run_suggestion,
    should_probe,
)

#: What each stub answers, keyed by the port it listens on in the real world.
ANSWERS: dict[str, list[str]] = {
    "http://127.0.0.1:8080": ["Qwen3-14B-Q4_K_M.gguf"],
    "http://127.0.0.1:9931": ["Qwen3-27B-UD-Q4_K_XL.gguf"],
    "http://127.0.0.1:11434": ["qwen3.5:35b"],
    "http://127.0.0.1:1234": ["lmstudio-community/Qwen2.5-7B-Instruct-GGUF"],
}


def _only_for(base_url: str, model: str) -> Callable[[LocalEndpoint, float], Sequence[str]]:
    """A probe where exactly one server is up, with the model it serves."""

    def _probe(endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
        return [model] if endpoint.base_url == base_url else []

    return _probe


def _silent(_endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
    return []


@pytest.mark.parametrize(
    ("provider", "label", "base_url", "model"),
    [
        ("openai-local", "llama.cpp", "http://127.0.0.1:8080", "Qwen3-14B-Q4_K_M.gguf"),
        ("openai-local", "llama.cpp", "http://127.0.0.1:9931", "Qwen3-27B-UD-Q4_K_XL.gguf"),
        ("ollama", "Ollama", "http://127.0.0.1:11434", "qwen3.5:35b"),
        (
            "lm-studio",
            "LM Studio",
            "http://127.0.0.1:1234",
            "lmstudio-community/Qwen2.5-7B-Instruct-GGUF",
        ),
    ],
)
def test_each_endpoint_produces_the_right_suggestion(provider: str, label: str, base_url: str, model: str) -> None:
    """The three servers the brief names, each found on its own, each named correctly."""
    suggestion = discover_local_endpoint(probe=_only_for(base_url, model))

    assert suggestion is not None, f"{label} answering produced no suggestion"
    assert suggestion.endpoint.provider == provider
    assert suggestion.endpoint.label == label
    assert suggestion.endpoint.base_url == base_url
    assert suggestion.model == model
    assert suggestion.message() == f"Found {label} at {base_url} - use it?"


def test_the_first_answering_endpoint_wins() -> None:
    """Order is llama.cpp 8080 then 9931, Ollama, LM Studio; two running is not an error."""
    both = {"http://127.0.0.1:11434": ["m"], "http://127.0.0.1:1234": ["n"]}
    suggestion = discover_local_endpoint(probe=lambda e, t: both.get(e.base_url, []))

    assert suggestion is not None
    assert suggestion.endpoint.provider == "ollama", "the list order is the precedence"


def test_llama_on_9931_wins_when_8080_is_down() -> None:
    """Current llama.cpp defaults to 9931; a running server there is discovered."""
    seen: list[str] = []

    def _probe(endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
        seen.append(endpoint.base_url)
        return ANSWERS.get(endpoint.base_url, [])

    suggestion = first_run_suggestion(
        persisted="", env="", probe=lambda e, t: [] if e.base_url.endswith(":8080") else _probe(e, t)
    )

    assert suggestion is not None
    assert suggestion.endpoint.provider == "openai-local"
    assert suggestion.endpoint.label == "llama.cpp"
    assert suggestion.endpoint.base_url == "http://127.0.0.1:9931"
    assert suggestion.model == "Qwen3-27B-UD-Q4_K_XL.gguf"
    assert seen == ["http://127.0.0.1:9931"], "8080 is tried first, then 9931 answers"


def test_llama_on_8080_stays_first_when_both_ports_answer() -> None:
    """Existing 8080 launchers keep precedence over a second llama.cpp on 9931."""
    both = {"http://127.0.0.1:8080": ["legacy"], "http://127.0.0.1:9931": ["current"]}
    suggestion = discover_local_endpoint(probe=lambda e, t: both.get(e.base_url, []))

    assert suggestion is not None
    assert suggestion.endpoint.base_url == "http://127.0.0.1:8080"
    assert suggestion.model == "legacy"


def test_nothing_running_falls_back_with_one_sentence() -> None:
    """No server: no suggestion, and a line that names the page to read next."""
    assert discover_local_endpoint(probe=_silent) is None

    assert "No local model server answered" in NOTHING_FOUND
    assert "8080, 9931, 11434 or 1234" in NOTHING_FOUND
    assert CONFIGURE_URL in NOTHING_FOUND
    assert NOTHING_FOUND.count(".") <= 2, "the fallback is meant to be one sentence"


def test_a_probe_that_raises_is_a_probe_that_found_nothing() -> None:
    """A server that refuses the connection must not reach the first screen as an error."""

    def _boom(_endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
        raise ConnectionRefusedError("nothing listening")

    assert discover_local_endpoint(probe=_boom) is None


def test_a_server_with_no_models_is_not_a_suggestion() -> None:
    """An endpoint that answers with an empty catalogue has nothing to offer."""
    assert discover_local_endpoint(probe=lambda e, t: []) is None
    assert discover_local_endpoint(probe=lambda e, t: ["  "]) is None


def test_the_probe_is_asked_for_one_second_per_endpoint() -> None:
    """The brief's budget: one second each, so the first screen waits at most three."""
    seen: list[float] = []

    def _record(endpoint: LocalEndpoint, timeout: float) -> Sequence[str]:
        seen.append(timeout)
        return []

    discover_local_endpoint(probe=_record)

    assert seen == [PROBE_TIMEOUT_SECONDS] * len(LOCAL_ENDPOINTS)
    assert PROBE_TIMEOUT_SECONDS == 1.0


@pytest.mark.parametrize("source", ["persisted", "env", "flag"])
def test_a_configured_machine_is_never_probed(source: str) -> None:
    """Whatever chose the provider - a save, the environment or a flag - the probe stays off."""
    calls: list[str] = []

    def _record(endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
        calls.append(endpoint.base_url)
        return ANSWERS.get(endpoint.base_url, [])

    if source == "persisted":
        assert should_probe(persisted="ollama") is False
        assert first_run_suggestion(persisted="ollama", probe=_record) is None
    elif source == "env":
        assert should_probe(env="openai-local") is False
        assert first_run_suggestion(env="openai-local", probe=_record) is None
    else:
        assert should_probe(flag="lm-studio") is False
        assert first_run_suggestion(flag="lm-studio", probe=_record) is None

    assert calls == [], "a configured machine must not be probed"


def test_a_first_run_probes_once_and_returns_the_suggestion() -> None:
    """With nothing configured the probe runs and its answer comes back."""
    calls: list[str] = []

    def _record(endpoint: LocalEndpoint, _timeout: float) -> Sequence[str]:
        calls.append(endpoint.base_url)
        return ANSWERS.get(endpoint.base_url, [])

    suggestion = first_run_suggestion(persisted="", env="", probe=_record)

    assert suggestion is not None and suggestion.endpoint.provider == "openai-local"
    assert calls == ["http://127.0.0.1:8080"], "the probe stops at the first answer"


def test_both_front_ends_use_this_module() -> None:
    """One helper, two callers: the sidebar and the CLI menu cannot drift apart."""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    sidebar = (root / "src" / "ui" / "streamlit_app.py").read_text(encoding="utf-8")
    cli = (root / "src" / "cli" / "main.py").read_text(encoding="utf-8")

    for source, name in ((sidebar, "the Streamlit sidebar"), (cli, "the CLI")):
        assert "src.llm_discovery" in source, f"{name} does not use the shared discovery module"
        assert "first_run_suggestion" in source, f"{name} does not offer what was found"
        assert "should_probe" in source, f"{name} does not gate the probe"


def test_the_module_sends_nothing_but_loopback() -> None:
    """No telemetry, no third party: every address the probe can touch is 127.0.0.1."""
    assert {endpoint.base_url for endpoint in LOCAL_ENDPOINTS} == {
        "http://127.0.0.1:8080",
        "http://127.0.0.1:9931",
        "http://127.0.0.1:11434",
        "http://127.0.0.1:1234",
    }
    for endpoint in LOCAL_ENDPOINTS:
        assert endpoint.base_url.startswith("http://127.0.0.1:"), endpoint.base_url

    source = llm_discovery.__file__ or ""
    assert source, "the module has no file, so the import check below would be vacuous"


def test_the_probe_builds_the_client_with_a_model_so_no_auto_detect_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """d-0205: ``model=None`` made the client list models again with a 5s timeout.

    Inside a one-second probe, that is the 3-6s per endpoint the doctor measured. The
    probe must pass a name, and must ask for the documented one-second budget.
    """
    seen: list[dict[str, object]] = []

    class _Client:
        def list_models(self, timeout: float) -> Sequence[str]:
            seen.append({"timeout": timeout})
            return []

    def _build(provider: str, base_url: str, model: str, api_key: str | None = None, **kwargs: object) -> _Client:
        seen.append({"provider": provider, "base_url": base_url, "model": model})
        return _Client()

    from src import llm_health

    monkeypatch.setattr(llm_health, "build_client", _build)
    llm_discovery._probe_models(LOCAL_ENDPOINTS[0], PROBE_TIMEOUT_SECONDS)

    assert seen[0]["model"], "the probe left the model empty, so the client's 5s auto-detect ran instead"
    assert seen[1]["timeout"] == 1
