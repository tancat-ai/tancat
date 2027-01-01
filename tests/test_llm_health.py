"""Phase 6d — BYO-LLM health check.

Hermetic tests for :mod:`src.llm_health`. Every check is a pure function of the
``LLMClient`` it is handed, so tests inject a fake client and assert the report
— no network, no LLM, CI-able.

Covers the onboarding branches:
- happy path (reachable + key ok + model listed + capability ok) → ``ok``
- unreachable endpoint (list + probe both fail to connect)
- model-not-in-list
- empty capability response (thinking-model false-positive class)
- soft context-floor warning never blocks ``ok``
- report rendering
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class FakeChatCompletion:
    content: str = "pong"


class FakeLLMClient:
    """Minimal LLMClient stand-in with configurable list/probe behaviour."""

    def __init__(
        self,
        *,
        provider: str = "lm-studio",
        base_url: str = "http://localhost:1234",
        model: str = "Qwen/Qwen2.5-14B-Instruct",
        models: list[str] | None = None,
        list_error: Exception | None = None,
        probe_result: str | None = "pong",
        probe_error: Exception | None = None,
    ) -> None:
        self._provider = provider
        self._base_url = base_url
        self._model = model
        self._models = models
        self._list_error = list_error
        self._probe_result = probe_result
        self._probe_error = probe_error
        self.probe_calls = 0

    @property
    def provider_name(self) -> str:
        return self._provider

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def model(self) -> str:
        return self._model

    def list_models(self, timeout: int = 30) -> list[str]:
        if self._list_error is not None:
            raise self._list_error
        return list(self._models if self._models is not None else [self._model])

    def _complete_sync(self, prompt: str, **kwargs: Any) -> FakeChatCompletion:
        self.probe_calls += 1
        if self._probe_error is not None:
            raise self._probe_error
        return FakeChatCompletion(content=self._probe_result if self._probe_result is not None else "")


def test_happy_path_ok() -> None:
    """A reachable endpoint with the model listed and a non-empty probe is OK."""
    from src.llm_health import check_llm

    client = FakeLLMClient(
        model="Qwen/Qwen2.5-14B-Instruct",
        models=["Qwen/Qwen2.5-14B-Instruct", "llama3:8b"],
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)

    assert result.ok is True
    assert result.reachable is True
    assert result.key_ok is True
    assert result.model_available is True
    assert result.capability_ok is True
    assert result.sample_output == "pong"
    assert "OK" in result.headline
    assert client.probe_calls == 1


def test_unreachable_endpoint() -> None:
    """Both list and probe failing to connect → unreachable, not OK."""
    from src.llm_health import check_llm

    client = FakeLLMClient(
        list_error=ConnectionError("refused"),
        probe_error=ConnectionError("refused"),
    )
    result = check_llm(client, context_floor=0)

    assert result.ok is False
    assert result.reachable is False
    assert result.capability_ok is False
    assert "UNREACHABLE" in result.headline
    assert any("connect" in e.lower() for e in result.errors)


def test_model_not_in_list() -> None:
    """A requested model that is not in the provider's list is flagged."""
    from src.llm_health import check_llm

    client = FakeLLMClient(
        model="gpt-9-not-here",
        models=["gpt-4o", "gpt-4o-mini"],
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)

    assert result.model_available is False
    assert result.ok is False  # model missing is a hard gate
    assert "not in the" in " ".join(result.errors)


def test_stored_alias_matches_advertised_gguf_path() -> None:
    """llama.cpp advertises the GGUF path; the app stores 'llama' (t-0715).

    On a fresh launch the openai-local default model is ``llama`` while
    /v1/models advertises the loaded GGUF path. The health check must accept
    the stored name as naming that model, so the report is green.
    """
    from src.llm_health import check_llm

    client = FakeLLMClient(
        provider="openai-local",
        base_url="http://127.0.0.1:8080/v1",
        model="llama",
        models=[
            "C:" + "\\" + "Users\\demo\\.lmstudio\\models\\unsloth\\Qwen3.8-27B-GGUF\\Qwen3.8-27B-UD-Q4_K_XL_v2.gguf"
        ],
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)

    assert result.model_available is True
    assert result.ok is True
    assert "OK" in result.headline


def test_substring_model_name_matches_advertised_path() -> None:
    """A short stored name is accepted when it is a substring of the path."""
    from src.llm_health import check_llm

    client = FakeLLMClient(
        provider="openai-local",
        model="Qwen3.8-27B",
        models=["/models/unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-UD-Q4_K_XL_v2.gguf"],
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)

    assert result.model_available is True
    assert result.ok is True


def test_documented_parenthetical_label_matches_advertised_gguf_path() -> None:
    """The documented label '... (GGUF)' must match the served GGUF path (j-0617)."""
    from src.llm_health import _model_key, _model_matches, check_llm

    models = ["/models/unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-UD-Q4_K_XL_v2.gguf"]
    assert _model_key("Qwen3.8-27B-UD-Q4_K_XL (GGUF)") == "qwen3.8-27b-ud-q4_k_xl"
    assert _model_key("Qwen3.8-27B-UD-Q4_K_XL (Q4)") != _model_key("Qwen3.8-27B-UD-Q4_K_XL (Q8)")
    assert _model_matches("Qwen3.8-27B-UD-Q4_K_XL (GGUF)", models, provider="openai-local") is True
    client = FakeLLMClient(
        provider="openai-local",
        model="Qwen3.8-27B-UD-Q4_K_XL (GGUF)",
        models=models,
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)
    assert result.model_available is True
    assert result.ok is True


def test_unrelated_model_still_not_available() -> None:
    """The looser match must not turn a wrong model into a pass."""
    from src.llm_health import check_llm

    client = FakeLLMClient(
        provider="openai-local",
        model="totally-different-model",
        models=[r"C:\models\Qwen3.8-27B-UD-Q4_K_XL_v2.gguf"],
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)

    assert result.model_available is False
    assert result.ok is False


def test_alias_not_accepted_on_multi_model_endpoint() -> None:
    """A generic alias only names the loaded model when one model is advertised."""
    from src.llm_health import _model_matches

    assert _model_matches("llama", [r"C:\models\a.gguf", r"C:\models\b.gguf"], provider="lm-studio") is False
    assert _model_matches("llama", [r"C:\models\a.gguf"], provider="lm-studio") is True


def test_check_llm_default_list_timeout_is_realistic() -> None:
    """The health-check list timeout must clear a slow local server (t-0715)."""
    import inspect

    from src.llm_health import check_llm
    from src.provider_config import LOCAL_MODEL_LIST_TIMEOUT

    default = inspect.signature(check_llm).parameters["list_timeout"].default
    assert default == LOCAL_MODEL_LIST_TIMEOUT
    assert default >= 10  # 2s timed out on the demo server; 7s was too close.


def test_empty_probe_response_is_not_ok() -> None:
    """A reachable endpoint that returns empty content is flagged (thinking-class)."""
    from src.llm_health import check_llm

    client = FakeLLMClient(models=["m"], probe_result="")
    result = check_llm(client, context_floor=0)

    assert result.reachable is True
    assert result.capability_ok is False
    assert result.ok is False
    assert any("empty content" in e for e in result.errors)


def test_reachable_when_list_fails_but_probe_succeeds() -> None:
    """A transient list failure that the probe overwrites → reachable + OK."""
    from src.llm_health import check_llm

    client = FakeLLMClient(
        models=None,
        list_error=RuntimeError("list endpoint glitch"),
        probe_result="pong",
    )
    result = check_llm(client, context_floor=0)

    assert result.reachable is True
    assert result.capability_ok is True
    # The "List models failed" error is cleared once the probe proves the
    # endpoint is usable (model_available stays True — no list to contradict it).
    assert result.ok is True
    assert not any("List models failed" in e for e in result.errors)


def test_context_floor_warning_does_not_block() -> None:
    """The soft size warning surfaces but never sets ok to False."""
    from src.llm_health import check_llm

    client = FakeLLMClient(model="Qwen/Qwen2.5-14B-Instruct", models=["Qwen/Qwen2.5-14B-Instruct"], probe_result="pong")
    result = check_llm(client, context_floor=32768)

    assert result.ok is True
    assert any("context tokens" in w for w in result.warnings)


def test_probe_sends_thinking_off_and_zero_temp() -> None:
    """The capability probe must opt out of thinking mode (AI-050) and pin temp.

    A thinking model left on would burn its budget on reasoning and return
    empty content — a false 'broken response'. The probe must never do that.
    """
    from src.llm_health import _probe_capability

    captured: dict[str, Any] = {}

    class CaptureClient(FakeLLMClient):
        def _complete_sync(self, prompt: str, **kwargs: Any) -> FakeChatCompletion:
            captured.update(kwargs)
            return super()._complete_sync(prompt, **kwargs)

    client = CaptureClient(probe_result="pong")
    _probe_capability(client, timeout=20)
    assert captured.get("enable_thinking") is False
    assert captured.get("temperature") == 0.0


def test_render_report_happy() -> None:
    from src.llm_health import check_llm, render_details, render_report

    client = FakeLLMClient(model="Qwen/Qwen2.5-14B-Instruct", models=["Qwen/Qwen2.5-14B-Instruct"], probe_result="pong")
    result = check_llm(client, context_floor=0)
    report = render_report(result)
    assert "is ready" in report
    assert result.base_url in report
    details = render_details(result)
    assert "LLM OK" in details
    assert "reachable: yes" in details
    assert "responds : yes" in details


def test_render_report_unreachable() -> None:
    from src.llm_health import check_llm, render_details, render_report

    client = FakeLLMClient(list_error=ConnectionError("x"), probe_error=ConnectionError("x"))
    result = check_llm(client, context_floor=0)
    report = render_report(result)
    assert "Could not connect to the model server" in report
    assert "Start your model server" in report
    assert result.model_available is False
    details = render_details(result)
    assert "UNREACHABLE" in details
    assert "reachable: no" in details


def test_min_context_chars_known_and_unknown() -> None:
    from src.llm_health import min_context_chars

    assert min_context_chars("lm-studio") > 0
    assert min_context_chars("openai") > 0
    # Unknown provider → no floor (skip the size check).
    assert min_context_chars("definitely-not-a-provider") == 0


def test_build_client_returns_real_llmclient_type() -> None:
    """build_client must construct the real LLMClient (the honest seam)."""
    from src.llm_client import LLMClient
    from src.llm_health import build_client

    client = build_client("lm-studio", base_url="http://localhost:1234", model="m")
    assert isinstance(client, LLMClient)
    assert client.provider_name == "lm-studio"


# -- key validity for cloud / compatible providers (F5) ------------------------


def test_keyless_provider_reports_no_key_required() -> None:
    from src.llm_health import check_llm, render_details

    client = FakeLLMClient(provider="lm-studio", model="m", models=["m"])
    result = check_llm(client, context_floor=0)

    assert result.key_required is False
    assert result.key_ok is True
    assert "ok (no key required)" in render_details(result)


def test_keyed_provider_success_reports_key_ok() -> None:
    from src.llm_health import check_llm, render_details

    client = FakeLLMClient(provider="openrouter", model="m", models=["m"], probe_result="pong")
    result = check_llm(client, context_floor=0)

    assert result.key_required is True
    assert result.key_ok is True
    assert result.ok is True
    report = render_details(result)
    assert "key      : ok\n" in report
    assert "no key required" not in report


def test_keyed_provider_auth_error_reports_key_invalid() -> None:
    """A rejected key must read as KEY INVALID, not as an unreachable endpoint."""
    from src.llm_health import check_llm, render_details, render_report

    auth_error = RuntimeError("HTTP 401 Unauthorized")
    client = FakeLLMClient(
        provider="openai-compatible",
        model="m",
        list_error=auth_error,
        probe_error=auth_error,
    )
    result = check_llm(client, context_floor=0)

    assert result.key_required is True
    assert result.key_ok is False
    assert result.ok is False
    assert "KEY INVALID" in result.headline
    assert "rejected the API key" in render_report(result)
    assert "key      : INVALID" in render_details(result)
    assert "ok (no key required)" not in render_details(result)


def test_keyed_provider_network_error_is_not_a_key_failure() -> None:
    """A genuine connection failure must not be blamed on the key."""
    from src.llm_health import check_llm, render_details, render_report

    client = FakeLLMClient(
        provider="openai-compatible",
        model="m",
        list_error=ConnectionError("connection refused"),
        probe_error=ConnectionError("connection refused"),
    )
    result = check_llm(client, context_floor=0)

    assert result.key_ok is True  # no evidence of a key problem
    assert result.key_verified is False  # but no keyed call completed either
    assert "UNREACHABLE" in result.headline
    assert "unverified" in render_details(result)  # never claims "ok"
    assert "Could not connect" in render_report(result)
