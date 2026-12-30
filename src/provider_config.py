"""Shared LLM provider configuration for CLI and Streamlit."""

from __future__ import annotations

import os

CLOUD_OPENAI_PROVIDER = "openai"
LOCAL_OPENAI_PROVIDER = "openai-local"
AZURE_OPENAI_PROVIDER = "azure-openai"
OPENAI_COMPATIBLE_PROVIDER = "openai-compatible"
OPENROUTER_PROVIDER = "openrouter"
#: A gateway that wants the two attribution headers Pi sends (t-1790 addendum).
OPENCODE_GO_PROVIDER = "opencode-go"

SUPPORTED_PROVIDERS: tuple[str, ...] = (
    "ollama",
    "lm-studio",
    LOCAL_OPENAI_PROVIDER,
    CLOUD_OPENAI_PROVIDER,
    AZURE_OPENAI_PROVIDER,
    OPENAI_COMPATIBLE_PROVIDER,
    OPENROUTER_PROVIDER,
    OPENCODE_GO_PROVIDER,
)

# The documented default (AGENTS.md section 5, README): llama.cpp on :8080. Current
# llama.cpp defaults to :9931; first-run discovery probes both, and the explicit
# default address stays :8080 for existing launchers.
DEFAULT_PROVIDER = LOCAL_OPENAI_PROVIDER

# The environment variable that carries each provider's API key. Keep this the
# single source of truth so the UI field, the CLI prompt and the provider
# factory all read and write the same variable.
_PROVIDER_KEY_ENV: dict[str, str] = {
    CLOUD_OPENAI_PROVIDER: "OPENAI_API_KEY",
    AZURE_OPENAI_PROVIDER: "AZURE_OPENAI_API_KEY",
    OPENAI_COMPATIBLE_PROVIDER: "OPENAI_COMPATIBLE_API_KEY",
    OPENROUTER_PROVIDER: "OPENAI_COMPATIBLE_API_KEY",
    OPENCODE_GO_PROVIDER: "OPENCODE_GO_API_KEY",
}

PROVIDER_LABELS: dict[str, str] = {
    "ollama": "Ollama (local)",
    "lm-studio": "LM Studio (local)",
    LOCAL_OPENAI_PROVIDER: "OpenAI-Compatible (local)",
    CLOUD_OPENAI_PROVIDER: "OpenAI (cloud)",
    AZURE_OPENAI_PROVIDER: "Azure OpenAI (cloud)",
    OPENAI_COMPATIBLE_PROVIDER: "OpenAI-Compatible (cloud)",
    OPENROUTER_PROVIDER: "OpenRouter (cloud)",
    OPENCODE_GO_PROVIDER: "OpenCode Go (cloud)",
}

# Model-list timeout (seconds) for a local OpenAI-compatible server.
#
# A 2s probe was too short: llama.cpp can take several seconds to answer
# `/v1/models` (7s seen at the t-0706 rehearsal) while it loads the model.
# The UI sidebar swallowed the timeout and rendered an empty model dropdown.
# 15s is the realistic ceiling shared by the sidebar, the CLI and the health
# check so a slow first call still populates the list.
LOCAL_MODEL_LIST_TIMEOUT = 15


def validate_provider(provider: str) -> str:
    """Return *provider* unchanged, or raise for a name the tool does not know.

    d-0132: one message, one rule, so every CLI entry point refuses a misspelt
    provider the same way instead of defaulting silently.

    Precedence is NOT the same on every entry point, so each one is named here:

    - ``tancat run --provider``: the flag only; its default is openai-local.
      The environment is never consulted on this path, and no session is built.
    - ``tancat check-llm --provider``: flag, then the persisted session setting,
      then ``$LLM_PROVIDER``, then openai-local. A valid flag outranks a stale
      environment variable, and a saved choice outranks one too (B-036) - a
      stale env var must never hijack the provider the user saved in the tool.
    - ``tancat`` (interactive): the persisted session setting, then
      ``$LLM_PROVIDER``, then openai-local.

    Raises:
        ValueError: when *provider* is not in ``SUPPORTED_PROVIDERS``.
    """
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"unknown LLM provider '{provider}' - choose one of: {', '.join(SUPPORTED_PROVIDERS)}")
    return provider


def resolve_provider(*, flag: str = "", persisted: str = "", env: str = "") -> str:
    """Pick and validate the provider: flag, then saved setting, then env, then the default.

    d-0132: a name set in any of those places is validated, and the FIRST one
    that is set wins - so a valid --provider still wins over a stale
    ``$LLM_PROVIDER``, and the provider the user saved in the tool wins over a
    stale environment variable (B-036). An unknown name in a HIGHER-precedence
    source is refused rather than skipped: an explicitly wrong flag is a
    mistake, not a default.

    Raises:
        ValueError: when the winning name is not in ``SUPPORTED_PROVIDERS``.
    """
    for candidate in (flag, persisted, env):
        name = candidate.strip()
        if name:
            return validate_provider(name)
    return DEFAULT_PROVIDER


def get_provider_defaults(provider: str) -> tuple[str, str]:
    """Return (base_url, model) defaults for the given provider.

    The compatible cloud providers deliberately have no default *model*: the
    model catalogue differs per endpoint (OpenRouter IDs are not Together, Groq
    or OpenCode IDs), so a hardcoded ``openai/gpt-4o`` was wrong for most of
    them. The user names the model, or sets ``OPENAI_COMPATIBLE_MODEL``; the
    endpoint can also be queried. The base URL defaults to OpenRouter's for both
    compatible keys (the long-standing behaviour) and is overridden by
    ``OPENAI_COMPATIBLE_BASE_URL`` when set.

    Azure OpenAI has no default base URL or model either: the endpoint embeds
    the customer's resource name and the "model" is a deployment they created.

    d-0132: an unknown provider is REFUSED here instead of silently receiving
    the Ollama defaults. A misspelt ``--provider`` used to run against
    localhost:11434 and read as a dead endpoint, which hid the real mistake.

    Raises:
        ValueError: when *provider* is not in ``SUPPORTED_PROVIDERS``.
    """
    validate_provider(provider)
    if provider == OPENCODE_GO_PROVIDER:
        # The gateway's endpoint and model ids are the account's; nothing is invented. The two
        # attribution headers are added by the provider itself (src.llm_headers.opencode_headers).
        return (
            os.environ.get("OPENCODE_GO_BASE_URL", "").strip(),
            os.environ.get("OPENCODE_GO_MODEL", "").strip(),
        )
    if provider == "lm-studio":
        return "http://localhost:1234", "lmstudio-community/Qwen2.5-7B-Instruct-GGUF"
    if provider == LOCAL_OPENAI_PROVIDER:
        return "http://localhost:8080", "llama"
    if provider == CLOUD_OPENAI_PROVIDER:
        return "https://api.openai.com/v1", "gpt-4o"
    if provider == AZURE_OPENAI_PROVIDER:
        # Azure is resource-specific: the endpoint is
        # https://<resource>.openai.azure.com and the "model" is the deployment
        # name in the URL. Neither has a safe default, so the user names both.
        return "", ""
    if provider == OPENAI_COMPATIBLE_PROVIDER:
        return "https://openrouter.ai/api/v1", ""
    if provider == OPENROUTER_PROVIDER:
        # OpenRouter has a fixed endpoint but a huge catalogue — name the model.
        return "https://openrouter.ai/api/v1", ""
    # Ollama: the only branch left, because every other name is refused above.
    return "http://localhost:11434", "qwen3.5:35b"


def provider_short_label(provider: str) -> str:
    """Plain provider name for a sentence (drops the local/cloud qualifier)."""
    return PROVIDER_LABELS.get(provider, provider).split(" (", 1)[0]


def api_key_env_var(provider: str) -> str:
    """Return the environment variable that carries *provider*'s API key."""
    return _PROVIDER_KEY_ENV.get(provider, "OPENAI_API_KEY")


def provider_requires_openai_api_key(provider: str) -> bool:
    """Return True when the provider needs a cloud API key.

    Covers OpenAI cloud, Azure OpenAI and the OpenAI-compatible cloud providers
    (OpenRouter and any generic compatible endpoint); the local providers need
    no key.
    """
    return provider in _PROVIDER_KEY_ENV


def resolve_openai_api_key(*, provider: str, user_api_key: str | None = None) -> str | None:
    """Resolve the effective API key from UI input or the provider's env var."""
    if not provider_requires_openai_api_key(provider):
        return None
    if user_api_key and user_api_key.strip():
        return user_api_key.strip()
    env_key = os.environ.get(api_key_env_var(provider), "").strip()
    return env_key or None


def sync_openai_api_key_to_env(provider: str, api_key: str | None) -> None:
    """Apply a session-scoped API key to the provider's environment variable.

    Never writes to disk. Platform injectors (Azure App Service, AWS, etc.) can
    still pre-populate the variable before the app starts. Writing to the
    provider's own variable (``OPENAI_API_KEY`` for OpenAI,
    ``AZURE_OPENAI_API_KEY`` for Azure, ``OPENAI_COMPATIBLE_API_KEY`` for the
    compatible providers) is what lets fallback ``LLMClient()`` instances,
    built from env alone, pick the key up.
    """
    if provider_requires_openai_api_key(provider) and api_key:
        os.environ[api_key_env_var(provider)] = api_key
