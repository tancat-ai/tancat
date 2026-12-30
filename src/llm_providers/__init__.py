"""
LLM Provider implementations for tancat-ai/tancat.

This module provides a unified interface for interacting with different LLM backends:
- Ollama (native API)
- LM Studio (Open/AI-compatible API)
- Any OpenAI-compatible server

All providers implement the LLMProvider abstract base class.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

# Browser-like User-Agent for the OpenAI-compatible HTTP clients. Some
# compatible gateways sit behind Cloudflare, which returns HTTP 1010
# ("browser signature" block) for the default httpx/SDK User-Agent. The repo's
# own debug proxy (scripts/debug/opencode_proxy) exists for exactly this reason
# against opencode.ai/zen, so the product client sends the same kind of UA.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


@dataclass
class ChatMessage:
    """Represents a single chat message in a conversation."""

    role: str  # 'system', 'user', or 'assistant'
    content: str


@dataclass
class ChatCompletion:
    """Represents an LLM completion response."""

    content: str
    model: str
    usage: dict[str, int] | None = None  # {'prompt_tokens': int, 'completion_tokens': int}


def generation_max_tokens() -> int:
    """Return the per-call generation token cap.

    No provider currently sends a max_tokens/num_predict limit, so a runaway
    generation (e.g. the model repeating placeholders) burns the full request
    timeout (600s for skeleton calls) before the client gives up. A cap makes
    the server stop early and fail fast instead. Configurable via
    ``LLM_MAX_TOKENS`` (default 4096 — safely above the largest legit output
    of ~2k tokens for a full generated test file).
    """
    import os

    try:
        return max(512, int(os.environ.get("LLM_MAX_TOKENS", "4096")))
    except ValueError:
        return 4096


#: How long each localhost port may take before auto-detect moves on. It was shortened
#: to 0.5s while the probe ran on the render thread; the probe is now bounded off-thread
#: (t-1509), so the cost is paid in the background and a server that answers in a second
#: or two is found again (t-1514). Keep this at 2.0s unless the probe path changes.
LOCAL_DETECT_TIMEOUT = 2.0


class ProviderConfigError(ValueError):
    """A provider cannot be built because a setting it needs is missing.

    One sentence, naming the variable to set - the same voice as the other refusals ("Could not
    reach the licence service..."). Every CLI entry point catches this and prints it: a missing
    key is a configuration answer, never a traceback (t-1793).
    """


class LLMProvider(ABC):
    """Abstract base class for all LLM providers.

    All provider implementations must implement these methods to ensure
    a consistent interface across different backends.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Returns the name of this provider (e.g., 'ollama', 'lm-studio')."""
        pass

    @property
    @abstractmethod
    def base_url(self) -> str:
        """Returns the configured provider base URL."""
        pass

    def _extra(self) -> dict[str, str]:
        """The extra headers this provider was built with (t-1790)."""
        value = getattr(self, "_extra_headers", None)
        return dict(value) if value else {}

    def merged_headers(self, base: dict[str, str]) -> dict[str, str]:
        """*base* plus the configured extra headers.

        They are sent on every request the provider makes - the chat call, the model listing and
        the probe - because they sit on the client, not on one call. A name the caller sets for
        identity (``Authorization``, ``api-key``) stays the caller's: the configured set is
        applied on top, so an extra header of the same name would win, which is why a provider
        with both is a configuration the caller should see rather than a silent override.
        """
        return {**base, **self._extra()}

    @abstractmethod
    def complete(
        self,
        messages: list[ChatMessage],
        model: str | None = None,
        timeout: int = 300,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> ChatCompletion:
        """Send a chat completion request to the LLM.

        Args:
            messages: List of chat messages in conversation order.
            model: Optional model override (uses provider default if not provided).
            timeout: Request timeout in seconds.
            temperature: Sampling temperature (0.0 = deterministic, None = provider default).
            enable_thinking: Explicit thinking-mode switch for thinking-capable
                models (e.g. Qwen3 via the chat template). ``None`` (default)
                sends NOTHING — the model/server default governs and is never
                silently overridden. ``True``/``False`` is forwarded to
                OpenAI-compatible endpoints as ``chat_template_kwargs``;
                providers without a thinking concept accept and ignore it.

        Returns:
            ChatCompletion with the assistant's response.

        Raises:
            TimeoutError: If the request exceeds the timeout.
            ConnectionError: If the provider is unreachable.
            ValueError: If the model is invalid or not available.
        """
        pass

    @abstractmethod
    def list_models(self, timeout: int = 30) -> list[str]:
        """List available models on this provider.

        Args:
            timeout: Request timeout in seconds for listing models.

        Returns:
            List of model names (e.g., ['qwen2.5:7b', 'llama2:latest']).

        Raises:
            ConnectionError: If the provider is unreachable.
        """
        pass


class OllamaProvider(LLMProvider):
    """Ollama native API provider implementation."""

    DEFAULT_BASE_URL = "http://localhost:11434"
    PROVIDER_NAME = "ollama"

    def __init__(
        self,
        base_url: str | None = None,
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        import os

        import httpx

        self._base_url = base_url or self.DEFAULT_BASE_URL.rstrip("/")
        self._extra_headers = dict(extra_headers or {})
        timeout_value = int(os.environ.get("OLLAMA_TIMEOUT", "300"))

        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=timeout_value if timeout_value else 300,
            headers=self._extra(),
        )

    @property
    def provider_name(self) -> str:
        return self.PROVIDER_NAME

    @property
    def base_url(self) -> str:
        """Returns the configured Ollama API base URL."""
        import os

        return os.environ.get("OLLAMA_BASE_URL", self.DEFAULT_BASE_URL).rstrip("/")

    def complete(
        self,
        messages: list[ChatMessage],
        model: str | None = None,
        timeout: int = 300,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> ChatCompletion:
        import os

        _ = enable_thinking  # Ollama's /api/chat has no thinking switch; accepted for contract parity

        model = model or os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")

        # Ollama expects messages in its native format
        ollama_messages = [{"role": msg.role, "content": msg.content} for msg in messages]

        payload: dict[str, Any] = {"model": model, "messages": ollama_messages, "stream": False}
        options: dict[str, Any] = {"num_predict": generation_max_tokens()}
        if temperature is not None:
            options["temperature"] = temperature
        payload["options"] = options

        response = self._client.post("/api/chat", json=payload, timeout=timeout)

        response.raise_for_status()
        data = response.json()

        return ChatCompletion(
            content=data["message"]["content"],
            model=data.get("model", model),
            usage={"prompt_tokens": data.get("eval_count", 0), "completion_tokens": data.get("eval_count", 0)}
            if "eval_count" in data
            else None,
        )

    def list_models(self, timeout: int = 30) -> list[str]:
        response = self._client.get("/api/tags", timeout=timeout)
        response.raise_for_status()

        return [m["name"] for m in response.json().get("models", [])]


class LMStudioProvider(LLMProvider):
    """LM Studio (OpenAI-compatible API) provider implementation."""

    DEFAULT_BASE_URL = "http://localhost:1234"
    PROVIDER_NAME = "lm-studio"

    def __init__(
        self,
        base_url: str | None = None,
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        self._base_url = base_url or self.DEFAULT_BASE_URL.rstrip("/")
        self._extra_headers = dict(extra_headers or {})
        import httpx

        self._client = httpx.Client(base_url=f"{self._base_url}/v1", timeout=300, headers=self._extra())

    @property
    def provider_name(self) -> str:
        return self.PROVIDER_NAME

    @property
    def base_url(self) -> str:
        """Returns the configured LM Studio API base URL."""
        import os

        return os.environ.get("LM_STUDIO_BASE_URL", self.DEFAULT_BASE_URL).rstrip("/")

    def complete(
        self,
        messages: list[ChatMessage],
        model: str | None = None,
        timeout: int = 300,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> ChatCompletion:
        import os

        model = model or os.environ.get("LM_STUDIO_MODEL", "lmstudio-community/Qwen2.5-7B-Instruct-GGUF")

        # Normalize messages to OpenAI format (LM Studio expects this)
        openai_messages = [{"role": msg.role, "content": msg.content} for msg in messages]

        payload: dict[str, Any] = {"model": model, "messages": openai_messages, "stream": False}
        if temperature is not None:
            payload["temperature"] = temperature
        # Explicit thinking-mode switch (None = send nothing, model default
        # governs). Proven necessary for thinking models like Qwen3.6/3.8:
        # their thinking phase can exhaust the max_tokens budget and return
        # empty content (see docs/sessions/2026-08-18_llm_model_ab_investigation.md).
        if enable_thinking is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        payload["max_tokens"] = generation_max_tokens()

        response = self._client.post("/chat/completions", json=payload, timeout=timeout)

        response.raise_for_status()
        data = response.json()

        return ChatCompletion(
            content=data["choices"][0]["message"]["content"],
            model=data.get("model", model),
            usage={
                "prompt_tokens": data.get("usage", {}).get("prompt_tokens", 0),
                "completion_tokens": data.get("usage", {}).get("completion_tokens", 0),
            }
            if "usage" in data
            else None,
        )

    def get_loaded_model(self, timeout: int = 5) -> str | None:
        """Return the model ID that is currently loaded in LM Studio memory.

        Queries LM Studio's native API endpoint which exposes model state.
        Returns the first LLM-type model whose state is 'loaded', or None
        if no model is currently loaded (e.g. JIT-loading mode).
        """
        try:
            # /api/v0/models is LM Studio's native endpoint (not OpenAI-compatible)
            # so hit the base URL directly, not the /v1 proxy
            response = self._client.get(f"{self._base_url}/api/v0/models", timeout=timeout)
            response.raise_for_status()
            for model in response.json().get("data", []):
                if model.get("state") == "loaded" and model.get("type") in ("llm", "vlm"):
                    return model["id"]
        except Exception:
            # If the endpoint is unavailable, fall back gracefully
            pass
        return None

    def list_models(self, timeout: int = 30) -> list[str]:
        # Use a fresh client for list_models to avoid stale connections
        # in Streamlit's multi-threaded context (fixes OSError [Errno 22])
        import httpx

        with httpx.Client(base_url=f"{self._base_url}/v1", timeout=timeout) as client:
            response = client.get("/models")
            response.raise_for_status()

            return [m["id"] for m in response.json().get("data", [])]


class OpenAIProvider(LLMProvider):
    """OpenAI API provider implementation.

    Supports two modes:
    - Cloud mode (default): Requires a valid API key, targets api.openai.com
    - Local mode (is_local=True): No API key required, targets localhost,
      auto-detects available models via /v1/models
    """

    PROVIDER_NAME = "openai"
    LOCAL_PROVIDER_NAME = "openai-local"
    LOCAL_DEFAULT_PORTS = [8080, 9931, 8000, 5000]  # llama.cpp (older 8080, current default 9931), vLLM, text-gen-webui

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        is_local: bool = False,
        is_openai_compatible: bool = False,
        extra_headers: dict[str, str] | None = None,
    ):
        import os

        self._extra_headers = dict(extra_headers or {})
        self._is_local = is_local
        self._is_openai_compatible = is_openai_compatible

        if is_local:
            # Local mode: no API key required, use dummy key for auth header
            self._api_key = api_key or "llama"
            self._base_url = base_url or self._detect_local_url()
        elif is_openai_compatible:
            # OpenAI-compatible cloud mode (OpenRouter, Together AI, Groq, etc.)
            compat_key: str | None = api_key or os.environ.get("OPENAI_COMPATIBLE_API_KEY")
            if not compat_key:
                raise ValueError(
                    "API key is required for OpenAI-compatible providers. "
                    "Set OPENAI_COMPATIBLE_API_KEY in your .env file."
                )
            self._api_key = compat_key
            self._base_url = base_url or os.environ.get("OPENAI_COMPATIBLE_BASE_URL", "https://openrouter.ai/api/v1")
        else:
            # Cloud mode: API key is required
            resolved_key: str | None = api_key or os.environ.get("OPENAI_API_KEY")
            if not resolved_key:
                raise ValueError(
                    "OpenAI API key is required for cloud mode. "
                    "Set OPENAI_API_KEY in your .env file, or use an "
                    "OpenAI-compatible local server instead "
                    "(select 'OpenAI-Compatible (local)' from the provider menu)."
                )
            self._api_key = resolved_key
            self._base_url = base_url or "https://api.openai.com/v1"

        import httpx

        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=300,
            headers=self.merged_headers({"Authorization": f"Bearer {self._api_key}", "User-Agent": BROWSER_USER_AGENT}),
        )

    def _detect_local_url(self, timeout: float = LOCAL_DETECT_TIMEOUT) -> str:
        """Probe common local OpenAI-compatible ports and return the first responsive one."""
        return detect_local_url(timeout=timeout)

    def get_loaded_model(self, timeout: int = 5) -> str | None:
        """Return the first model ID available via /v1/models.

        Local OpenAI-compatible servers expose models at /v1/models.
        Returns the first model ID, or None if the endpoint is unavailable.
        """
        try:
            response = self._client.get("/models", timeout=timeout)
            if response.status_code in (200, 401):
                data = response.json()
                models = data.get("data", [])
                if models:
                    return models[0].get("id")
        except Exception:
            pass
        return None

    @property
    def provider_name(self) -> str:
        if self._is_openai_compatible:
            return "openai-compatible"
        return self.LOCAL_PROVIDER_NAME if self._is_local else self.PROVIDER_NAME

    @property
    def base_url(self) -> str:
        """Returns the configured OpenAI API base URL."""
        return self._base_url

    @property
    def api_key(self) -> str | None:
        """Returns the configured OpenAI API key (masked)."""
        if self._is_local:
            return "<local mode — no key required>"
        if not self._api_key:
            return None
        return f"{self._api_key[:4]}...{self._api_key[-4:]}" if len(self._api_key) > 8 else "***"

    def complete(
        self,
        messages: list[ChatMessage],
        model: str | None = None,
        timeout: int = 300,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> ChatCompletion:
        import os

        if self._is_local:
            model = model or os.environ.get("OPENAI_MODEL", "llama")
        elif self._is_openai_compatible:
            model = model or os.environ.get("OPENAI_COMPATIBLE_MODEL", "")
            if not model:
                # No safe cross-provider default: fail with a clear message
                # instead of sending an invalid model id to the endpoint.
                raise ValueError(
                    "No model configured for the OpenAI-compatible provider. "
                    "Name a model (or set OPENAI_COMPATIBLE_MODEL) — model ids differ per endpoint."
                )
        else:
            model = model or os.environ.get("OPENAI_MODEL", "gpt-4o")

        openai_messages = [{"role": msg.role, "content": msg.content} for msg in messages]

        payload: dict[str, Any] = {"model": model, "messages": openai_messages, "stream": False}
        if temperature is not None:
            payload["temperature"] = temperature
        if enable_thinking is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        payload["max_tokens"] = generation_max_tokens()

        response = self._client.post("/chat/completions", json=payload, timeout=timeout)

        response.raise_for_status()
        data = response.json()

        return ChatCompletion(
            content=data["choices"][0]["message"]["content"],
            model=data.get("model", model),
            usage={
                "prompt_tokens": data.get("usage", {}).get("prompt_tokens", 0),
                "completion_tokens": data.get("usage", {}).get("completion_tokens", 0),
            }
            if "usage" in data
            else None,
        )

    def list_models(self, timeout: int = 30) -> list[str]:
        # Use a fresh client for list_models to avoid stale connections
        # in Streamlit's multi-threaded context (fixes OSError [Errno 22])
        import httpx

        with httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            headers=self.merged_headers({"Authorization": f"Bearer {self._api_key}", "User-Agent": BROWSER_USER_AGENT}),
        ) as client:
            response = client.get("/models")
            # In local mode, 401 means the server is up but the dummy key is not recognized — still OK
            if not self._is_local:
                response.raise_for_status()

            if response.status_code in (200, 401):
                return [
                    m["id"] for m in response.json().get("data", []) if not m.get("owned_by", "").startswith("system")
                ]
        return []


class OpenCodeGoProvider(OpenAIProvider):
    """opencode-go: the OpenAI-compatible gateway that wants the two attribution headers.

    t-1793: the documented ``OPENCODE_GO_*`` variables are read **here**, before anything is
    constructed, so a buyer who exports them and names the provider needs nothing else. The
    OpenAI-compatible parent raises "API key is required for OpenAI-compatible providers" from its
    own constructor; this class answers first, in words that name the variable to set.
    """

    PROVIDER_NAME = "opencode-go"

    #: The variables a buyer sets. Named in the refusal, so the sentence is also the instruction.
    KEY_ENV = "OPENCODE_GO_API_KEY"
    BASE_URL_ENV = "OPENCODE_GO_BASE_URL"
    MODEL_ENV = "OPENCODE_GO_MODEL"

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        import os

        key = (api_key or os.environ.get(self.KEY_ENV) or os.environ.get("OPENAI_COMPATIBLE_API_KEY") or "").strip()
        if not key:
            raise ProviderConfigError(
                f"The opencode-go gateway needs an API key. Set {self.KEY_ENV} "
                f"(with {self.BASE_URL_ENV} and {self.MODEL_ENV}) and run the command again."
            )
        url = (
            base_url or os.environ.get(self.BASE_URL_ENV) or os.environ.get("OPENAI_COMPATIBLE_BASE_URL") or ""
        ).strip()
        if not url:
            raise ProviderConfigError(
                f"The opencode-go gateway needs its endpoint. Set {self.BASE_URL_ENV} "
                "(for example https://opencode.ai/inference/go/openai/v1) and run the command again."
            )
        super().__init__(
            api_key=key,
            base_url=url,
            is_openai_compatible=True,
            extra_headers=extra_headers,
        )

    @property
    def provider_name(self) -> str:
        """Its own name: the parent reports "openai-compatible" for every compatible endpoint."""
        return self.PROVIDER_NAME


AZURE_OPENAI_API_VERSION_DEFAULT = "2024-10-21"


class AzureOpenAIProvider(LLMProvider):
    """Azure OpenAI provider.

    Azure OpenAI is *not* a drop-in OpenAI-compatible endpoint. Three things
    differ, and all three are load-bearing:

    * the chat path carries the **deployment** name:
      ``/openai/deployments/{deployment}/chat/completions``;
    * every request needs an ``api-version`` query parameter;
    * authentication uses the ``api-key`` header, not ``Authorization: Bearer``.

    Because the deployment in the URL selects the model, the request body never
    sends a ``model`` field. The app's "model" value for this provider is the
    deployment name; ``AZURE_OPENAI_DEPLOYMENT`` is the environment fallback.
    """

    PROVIDER_NAME = "azure-openai"
    DEFAULT_API_VERSION = AZURE_OPENAI_API_VERSION_DEFAULT

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        api_version: str | None = None,
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        import os

        self._extra_headers = dict(extra_headers or {})
        resolved_key = api_key or os.environ.get("AZURE_OPENAI_API_KEY", "").strip()
        if not resolved_key:
            raise ValueError("API key is required for Azure OpenAI. Set AZURE_OPENAI_API_KEY in your .env file.")
        self._api_key = resolved_key

        resolved_endpoint = (base_url or os.environ.get("AZURE_OPENAI_ENDPOINT", "")).strip().rstrip("/")
        if not resolved_endpoint:
            raise ValueError(
                "Azure OpenAI needs the resource endpoint. Set AZURE_OPENAI_ENDPOINT "
                "(e.g. https://my-resource.openai.azure.com) or enter a base URL."
            )
        self._base_url = resolved_endpoint
        self._api_version = (
            api_version or os.environ.get("AZURE_OPENAI_API_VERSION", "").strip() or self.DEFAULT_API_VERSION
        )

        import httpx

        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=300,
            # Azure authenticates with the api-key header, NOT Bearer.
            headers=self.merged_headers({"api-key": self._api_key, "User-Agent": BROWSER_USER_AGENT}),
        )

    @property
    def provider_name(self) -> str:
        return self.PROVIDER_NAME

    @property
    def base_url(self) -> str:
        return self._base_url

    @property
    def api_version(self) -> str:
        return self._api_version

    def _deployment(self, model: str | None) -> str:
        """Resolve the deployment name (the app's "model" for Azure)."""
        import os

        deployment = (model or os.environ.get("AZURE_OPENAI_DEPLOYMENT", "")).strip()
        if not deployment:
            raise ValueError(
                "No deployment configured for Azure OpenAI. Name the deployment "
                "(or set AZURE_OPENAI_DEPLOYMENT) - it is the model in the URL."
            )
        return deployment

    def _chat_path(self, deployment: str) -> str:
        """The Azure chat-completions path: deployment in the URL + api-version."""
        return f"/openai/deployments/{deployment}/chat/completions?api-version={self._api_version}"

    def complete(
        self,
        messages: list[ChatMessage],
        model: str | None = None,
        timeout: int = 300,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> ChatCompletion:
        # Azure has no chat_template_kwargs switch; accepted for contract parity
        # but never sent (an unknown body field would be a 400, not a fallback).
        _ = enable_thinking

        deployment = self._deployment(model)
        openai_messages = [{"role": msg.role, "content": msg.content} for msg in messages]

        # No "model" key: the deployment in the URL already selects the model.
        payload: dict[str, Any] = {"messages": openai_messages, "stream": False}
        if temperature is not None:
            payload["temperature"] = temperature
        payload["max_tokens"] = generation_max_tokens()

        response = self._client.post(self._chat_path(deployment), json=payload, timeout=timeout)

        response.raise_for_status()
        data = response.json()

        return ChatCompletion(
            content=data["choices"][0]["message"]["content"],
            model=data.get("model", deployment),
            usage={
                "prompt_tokens": data.get("usage", {}).get("prompt_tokens", 0),
                "completion_tokens": data.get("usage", {}).get("completion_tokens", 0),
            }
            if "usage" in data
            else None,
        )

    def list_models(self, timeout: int = 30) -> list[str]:
        """List the account's deployments (Azure's analogue of /models)."""
        import httpx

        with httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            headers=self.merged_headers({"api-key": self._api_key, "User-Agent": BROWSER_USER_AGENT}),
        ) as client:
            response = client.get(f"/openai/deployments?api-version={self._api_version}")
            response.raise_for_status()
            data = response.json()
            return [d.get("id") or d.get("model") for d in data.get("data", []) if d.get("id") or d.get("model")]


# Exported symbols
__all__ = [
    "ChatMessage",
    "ChatCompletion",
    "LLMProvider",
    "OllamaProvider",
    "LMStudioProvider",
    "OpenAIProvider",
    "OpenCodeGoProvider",
    "ProviderConfigError",
    "AzureOpenAIProvider",
    "AZURE_OPENAI_API_VERSION_DEFAULT",
    "get_provider",
    "create_provider_from_env",
    "auto_detect_provider",
    "detect_local_url",
]


def detect_local_url(timeout: float = LOCAL_DETECT_TIMEOUT) -> str:
    """Probe local OpenAI-compatible ports and return the first responsive base URL.

    Checks ports in ``OpenAIProvider.LOCAL_DEFAULT_PORTS`` order: 8080, 9931 (llama.cpp;
    older launchers use 8080 and current upstream defaults to 9931), 8000 (vLLM),
    5000 (text-gen-webui). Falls back to ``http://localhost:8080/v1`` when none answer.
    """
    import httpx

    for port in OpenAIProvider.LOCAL_DEFAULT_PORTS:
        candidate = f"http://localhost:{port}/v1"
        try:
            resp = httpx.get(f"{candidate}/models", timeout=timeout)
            if resp.status_code in (200, 401):
                # 200 = success, 401 = server up but wrong/missing key (OK for local)
                return candidate
        except httpx.ConnectError, httpx.TimeoutException:
            continue
    return f"http://localhost:{OpenAIProvider.LOCAL_DEFAULT_PORTS[0]}/v1"


def auto_detect_provider() -> LLMProvider:
    """Probe local ports to find an active LLM provider.

    Checks:
    1. OpenAI-compatible local servers (llama.cpp :8080/:9931, vLLM :8000, text-gen-webui :5000)
    2. LM Studio (http://localhost:1234/v1)
    3. Ollama (http://localhost:11434)

    Returns:
        The first active LLMProvider found.

    Raises:
        ConnectionError: If no local providers are active.
    """
    import httpx

    # 1. Try OpenAI-compatible local servers first (most common default)
    for port in OpenAIProvider.LOCAL_DEFAULT_PORTS:
        try:
            probe_url = f"http://localhost:{port}/v1/models"
            resp = httpx.get(probe_url, timeout=1.0)
            if resp.status_code in (200, 401):
                return OpenAIProvider(is_local=True, base_url=f"http://localhost:{port}/v1")
        except httpx.ConnectError, httpx.TimeoutException:
            continue

    # 2. Try LM Studio
    try:
        lm_url = "http://localhost:1234/v1/models"
        resp = httpx.get(lm_url, timeout=1.0)
        if resp.status_code == 200:
            return LMStudioProvider()
    except httpx.ConnectError, httpx.TimeoutException:
        pass

    # 3. Try Ollama
    try:
        ollama_url = "http://localhost:11434/api/tags"
        resp = httpx.get(ollama_url, timeout=1.0)
        if resp.status_code == 200:
            return OllamaProvider()
    except httpx.ConnectError, httpx.TimeoutException:
        pass

    raise ConnectionError("No local LLM providers (LM Studio, Ollama, or OpenAI-compatible) are currently active.")


def get_provider(provider_name: str, **kwargs: Any) -> LLMProvider:
    """Factory function to create an LLM provider instance.

    Args:
        provider_name: Name of the provider ('ollama', 'lm-studio', 'openai',
            'openai-local', 'openai-compatible', or 'openrouter').
        **kwargs: Additional keyword arguments passed to the provider constructor.

    Returns:
        An instantiated LLMProvider subclass.

    Raises:
        ValueError: If an unknown provider name is provided.
    """
    providers: dict[str, type[LLMProvider]] = {
        "ollama": OllamaProvider,
        "lm-studio": LMStudioProvider,
        "openai": OpenAIProvider,
        "openai-local": OpenAIProvider,
        "azure-openai": AzureOpenAIProvider,
        "openai-compatible": OpenAIProvider,
        "openrouter": OpenAIProvider,
        "opencode-go": OpenCodeGoProvider,
    }

    if provider_name not in providers:
        raise ValueError(f"Unknown provider '{provider_name}'. Available providers: {list(providers.keys())}")

    # t-1790: one set of extra headers for whichever provider is built. The CLI resolves the
    # precedence (flag, then saved setting, then environment) and exports the winner, so a
    # provider built here sends exactly what was configured.
    if kwargs.get("extra_headers") is None:
        from src.llm_headers import default_headers

        kwargs["extra_headers"] = default_headers(provider_name)

    # openai-local needs is_local=True
    if provider_name == "openai-local":
        kwargs.setdefault("is_local", True)

    # openai-compatible needs is_openai_compatible=True
    if provider_name == "openai-compatible":
        kwargs.setdefault("is_openai_compatible", True)

    # openrouter is a convenience alias for openai-compatible with default base URL
    if provider_name == "openrouter":
        kwargs.setdefault("is_openai_compatible", True)

    return providers[provider_name](**kwargs)


def create_provider_from_env(extra_headers: dict[str, str] | None = None) -> LLMProvider:
    """Create an LLM provider instance from environment variables.

    This function reads the following env vars to determine which provider to use:
    - LLM_PROVIDER: 'ollama', 'lm-studio', 'openai', 'openai-local',
      'azure-openai', 'openai-compatible', or 'openrouter'
      (default: 'openai-local')

    Each provider has its own required environment variables:
    - ollama: OLLAMA_BASE_URL, OLLAMA_MODEL, OLLAMA_TIMEOUT
    - lm-studio: LM_STUDIO_BASE_URL, LM_STUDIO_MODEL
    - openai: OPENAI_API_KEY, OPENAI_MODEL
    - openai-local: OPENAI_BASE_URL, OPENAI_MODEL (no API key required)
    - azure-openai: AZURE_OPENAI_API_KEY, AZURE_OPENAI_ENDPOINT,
      AZURE_OPENAI_DEPLOYMENT, AZURE_OPENAI_API_VERSION (optional)
    - openai-compatible: OPENAI_COMPATIBLE_API_KEY, OPENAI_COMPATIBLE_BASE_URL,
      OPENAI_COMPATIBLE_MODEL
    - openrouter: OPENAI_COMPATIBLE_API_KEY, OPENAI_COMPATIBLE_MODEL
      (base URL auto-set to https://openrouter.ai/api/v1)

    Returns:
        An instantiated LLMProvider subclass.

    Raises:
        ValueError: If required environment variables are missing or invalid.
    """
    import os

    from src.llm_headers import default_headers

    if extra_headers is None:
        extra_headers = default_headers(os.environ.get("LLM_PROVIDER", "").lower())

    # AGENTS.md section 5: the default provider is openai-local (llama.cpp; explicit
    # default :8080, discovery also probes 9931), never ollama - an unset
    # LLM_PROVIDER used to target :11434 silently and only failed at the first
    # LLM call.
    provider_name = os.environ.get("LLM_PROVIDER", "openai-local").lower()

    if provider_name == "ollama":
        return OllamaProvider(base_url=os.environ.get("OLLAMA_BASE_URL"), extra_headers=extra_headers)
    elif provider_name == "lm-studio":
        return LMStudioProvider(base_url=os.environ.get("LM_STUDIO_BASE_URL"), extra_headers=extra_headers)
    elif provider_name == "openai-local":
        return OpenAIProvider(
            base_url=os.environ.get("OPENAI_BASE_URL"),
            is_local=True,
            extra_headers=extra_headers,
        )
    elif provider_name == "openai":
        return OpenAIProvider(
            api_key=os.environ.get("OPENAI_API_KEY"),
            base_url=os.environ.get("OPENAI_BASE_URL"),
            extra_headers=extra_headers,
        )
    elif provider_name == "azure-openai":
        return AzureOpenAIProvider(
            api_key=os.environ.get("AZURE_OPENAI_API_KEY"),
            base_url=os.environ.get("AZURE_OPENAI_ENDPOINT"),
            api_version=os.environ.get("AZURE_OPENAI_API_VERSION"),
            extra_headers=extra_headers,
        )
    elif provider_name == "openai-compatible":
        return OpenAIProvider(
            api_key=os.environ.get("OPENAI_COMPATIBLE_API_KEY"),
            base_url=os.environ.get("OPENAI_COMPATIBLE_BASE_URL"),
            is_openai_compatible=True,
            extra_headers=extra_headers,
        )
    elif provider_name == "opencode-go":
        # The class resolves OPENCODE_GO_API_KEY and OPENCODE_GO_BASE_URL itself (t-1793).
        return OpenCodeGoProvider(extra_headers=extra_headers)
    elif provider_name == "openrouter":
        return OpenAIProvider(
            api_key=os.environ.get("OPENAI_COMPATIBLE_API_KEY"),
            base_url=os.environ.get("OPENAI_COMPATIBLE_BASE_URL") or "https://openrouter.ai/api/v1",
            is_openai_compatible=True,
            extra_headers=extra_headers,
        )
    else:
        raise ValueError(
            f"Unknown LLM_PROVIDER '{provider_name}'. Must be one of: "
            f"ollama, lm-studio, openai, openai-local, azure-openai, "
            f"openai-compatible, openrouter"
        )
