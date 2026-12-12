"""Provider-aware LLM client used by both Streamlit and test helpers."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from typing import Any

from src.llm_providers import (
    ChatCompletion,
    ChatMessage,
    auto_detect_provider,
    create_provider_from_env,
    get_provider,
)

# The linear (non-graph) pipeline historically sent NO temperature, so the
# server's own default (often 1.0 on llama.cpp launches) silently governed
# sampling — maximum entropy at the skeleton stage where determinism matters.
# Pin it via AITEST_LLM_TEMPERATURE (default 0.0, matching the graph agents')
# so launch config can no longer change product behaviour and model A/Bs are
# controlled. See docs/sessions/2026-08-18_llm_sampling_config_fix.md.
LLM_TEMPERATURE_ENV = "AITEST_LLM_TEMPERATURE"


def llm_temperature_default() -> float:
    """Sampling temperature for calls that don't set one explicitly.

    Reads ``AITEST_LLM_TEMPERATURE`` (clamped 0.0-2.0); invalid values fall
    back to 0.0 with a warning. The 0.0 default matches the LangGraph agents'
    ``temperature=0`` (proven: 100% byte-for-byte skeleton self-consistency).
    """
    raw = os.getenv(LLM_TEMPERATURE_ENV)
    if raw is None or raw.strip() == "":
        return 0.0
    try:
        value = float(raw)
    except ValueError:
        print(
            f"Warning: invalid {LLM_TEMPERATURE_ENV}={raw!r}, using 0.0",
            file=sys.stderr,
        )
        return 0.0
    return max(0.0, min(2.0, value))


#: Explicit switch for thinking-capable models (Qwen3.6/3.8) on the structured
#: linear call sites (skeleton generation + resolution ranking). Mirror of the
#: temperature pin: constant default so A/B legs can't drift on it. Default
#: ``off`` (the proven-broken thinking collapse fix, 2026-08-18); set
#: ``AITEST_ENABLE_THINKING=1`` to run a thinking-ON leg. Delivered mode is
#: still logged per call by :meth:`LLMClient._complete_sync` and recorded in
#: ``eval_runs.thinking`` — never silent.
LLM_ENABLE_THINKING_ENV = "AITEST_ENABLE_THINKING"


def enable_thinking_default() -> bool:
    """Whether the structured linear call sites send ``enable_thinking=True``.

    Reads ``AITEST_ENABLE_THINKING`` (truthy values ``1/true/yes/on``).
    Defaults to ``False`` — preserves the proven thinking-off behaviour for
    skeleton/resolution. A thinking-ON A/B leg sets the env var explicitly and
    the resulting value is recorded in ``eval_runs.thinking``.
    """
    raw = os.getenv(LLM_ENABLE_THINKING_ENV)
    if raw is None or raw.strip() == "":
        return False
    return raw.strip().lower() in ("1", "true", "yes", "on")


#: Default per-call generation timeout (seconds). Constant in code unless
#: overridden via AITEST_GENERATION_TIMEOUT so a thinking-ON A/B leg can raise
#: it fairly without silent drift. 600s is ample for thinking-off; thinking-ON
#: on complex stories can exceed it, and a too-short timeout silently yields
#: empty code (the flat-zeros failure mode).
def generation_env_timeout() -> int:
    """Resolve the generation timeout from ``AITEST_GENERATION_TIMEOUT``."""
    raw = os.getenv("AITEST_GENERATION_TIMEOUT")
    if raw is None or raw.strip() == "":
        return 600
    try:
        value = int(float(raw))
    except ValueError:
        return 600
    return max(60, value)


class LLMClient:
    """High-level client for generating Playwright code from local or remote LLMs."""

    DEFAULT_SYSTEM_INSTRUCTION = """You are an expert QA engineer and Python developer specializing in Playwright testing.

 CRITICAL REQUIREMENTS:
 1. Generate pytest sync Playwright tests only.
 2. Do not use asyncio, async def, or async_playwright.
 3. Use `from playwright.sync_api import Page, expect`.
 4. Include `import pytest` at module top when pytest decorators or pytest.skip are used.
 5. Return valid Python code only, with no markdown fences, chain-of-thought, or commentary.
 6. Include screenshot capture logic only when the prompt explicitly asks for it.
 7. Do not invent selectors when page context or placeholder rules say not to.
 """

    # Session-level provider state set by CLI/Streamlit so all fallback clients
    # use the user-selected provider instead of falling back to .env.
    _session_provider: str | None = None
    _session_extra_headers: dict[str, str] | None = None
    _session_base_url: str | None = None
    _session_model: str | None = None

    @classmethod
    def set_session_provider(
        cls,
        provider: str,
        base_url: str | None = None,
        model: str | None = None,
    ) -> None:
        """Set the active provider for all LLMClient instances created without explicit provider.

        Call this from CLI or Streamlit after the user selects a provider so that
        any fallback LLMClient() calls throughout the pipeline use the same provider.
        """
        cls._session_provider = provider
        cls._session_base_url = base_url
        cls._session_model = model

    @classmethod
    def set_session_extra_headers(cls, headers: dict[str, str] | None) -> None:
        """Header set for every provider this process builds (t-1790).

        The CLI resolves the precedence once (``--header``, then the saved setting, then
        ``$AITEST_LLM_HEADERS``) and sets it here, so the pipeline's own ``LLMClient()`` calls -
        which take no arguments - send the same headers the command was given.
        """
        cls._session_extra_headers = dict(headers or {}) or None

    def __init__(
        self,
        provider: str | None = None,
        provider_name: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        selected_provider = provider_name or provider
        resolved_headers = extra_headers if extra_headers is not None else self._session_extra_headers

        # If no explicit provider, use session-level selection (CLI/Streamlit UI choice)
        if selected_provider is None and self._session_provider is not None:
            selected_provider = self._session_provider
            if base_url is None and self._session_base_url is not None:
                base_url = self._session_base_url

        if selected_provider is not None:
            provider_kwargs: dict[str, object] = {"base_url": base_url, "api_key": api_key}
            if resolved_headers is not None:
                provider_kwargs["extra_headers"] = resolved_headers
            self._provider = get_provider(selected_provider, **provider_kwargs)
        else:
            try:
                self._provider = auto_detect_provider()
            except ConnectionError:
                # Fallback to env if auto-detect fails
                self._provider = create_provider_from_env(extra_headers=resolved_headers)

        selected_model = model
        if selected_model is None and self._session_model is not None:
            selected_model = self._session_model

        self._model = selected_model or self._get_default_model()
        self.system_instruction = self.DEFAULT_SYSTEM_INSTRUCTION
        self._conversation_history: list[ChatMessage] = []

    def _get_default_model(self) -> str:
        """Return the default model name for the configured provider."""
        # 1. Check for provider-specific environment variables first
        if self._provider.provider_name == "opencode-go":
            # t-1793: its own variable, like every other provider's.
            return os.environ.get("OPENCODE_GO_MODEL") or ""
        if self._provider.provider_name == "ollama":
            env_model = os.environ.get("OLLAMA_MODEL")
            if env_model:
                return env_model
        elif self._provider.provider_name == "lm-studio":
            env_model = os.environ.get("LM_STUDIO_MODEL")
            if env_model:
                return env_model
        elif self._provider.provider_name == "openai":
            env_model = os.environ.get("OPENAI_MODEL")
            if env_model:
                return env_model
        elif self._provider.provider_name == "openai-local":
            env_model = os.environ.get("OPENAI_MODEL")
            if env_model:
                return env_model
        elif self._provider.provider_name == "openai-compatible":
            env_model = os.environ.get("OPENAI_COMPATIBLE_MODEL")
            if env_model:
                return env_model
        elif self._provider.provider_name == "azure-openai":
            # For Azure the app's "model" is the deployment name.
            env_model = os.environ.get("AZURE_OPENAI_DEPLOYMENT")
            if env_model:
                return env_model

        # 2. For local providers that expose a loaded/available model endpoint,
        # prefer the model already hosted by the user's server.
        if self._provider.provider_name == "lm-studio":
            from src.llm_providers import LMStudioProvider

            if isinstance(self._provider, LMStudioProvider):
                loaded = self._provider.get_loaded_model(timeout=5)
                if loaded:
                    self._debug(f"Using loaded model: {loaded}")
                    return loaded
        if self._provider.provider_name == "openai-local":
            from src.llm_providers import OpenAIProvider

            if isinstance(self._provider, OpenAIProvider):
                loaded = self._provider.get_loaded_model(timeout=5)
                if loaded:
                    self._debug(f"Using local OpenAI-compatible model: {loaded}")
                    return loaded

        # 3. If no env var, try to list models and pick the first one (for local providers)
        if self._provider.provider_name in (
            "ollama",
            "lm-studio",
            "openai-local",
            "openai-compatible",
            "azure-openai",
        ):
            try:
                models = self.list_models(timeout=5)
                if models:
                    self._debug(f"Auto-detected model: {models[0]}")
                    return models[0]
            except Exception as e:
                self._debug(f"Failed to auto-detect model: {e}")

        # 4. Final fallbacks
        if self._provider.provider_name == "ollama":
            return "qwen2.5:7b"
        if self._provider.provider_name == "lm-studio":
            return "lmstudio-community/Qwen2.5-7B-Instruct-GGUF"
        if self._provider.provider_name == "openai-local":
            return "llama"
        if self._provider.provider_name == "openai-compatible":
            # No universal default exists across compatible endpoints (an
            # OpenRouter id is not a Groq, Together or OpenCode id). Return an
            # empty model so the provider raises a clear "name a model" error
            # instead of sending a wrong id.
            return ""
        if self._provider.provider_name == "azure-openai":
            # Azure deployments are account-specific, so there is no default;
            # the provider raises a clear "name a deployment" error instead.
            return ""
        return "gpt-4o"

    @property
    def provider_name(self) -> str:
        """Return the configured provider name."""
        return self._provider.provider_name

    @property
    def model(self) -> str:
        """Return the active model name."""
        return self._model

    @property
    def base_url(self) -> str:
        """Return the provider base URL."""
        return self._provider.base_url

    def reset_conversation(
        self,
        system_instruction: str | None = None,
        *,
        system_prompt: str | None = None,
    ) -> None:
        """Reset conversation state with a fresh system message."""
        system_text = system_prompt or system_instruction or self.system_instruction
        self._conversation_history = [ChatMessage(role="system", content=system_text)]

    def get_conversation_summary(self) -> dict[str, Any]:
        """Return lightweight debugging metadata for the current conversation."""
        return {
            "provider": self.provider_name,
            "model": self.model,
            "message_count": len(self._conversation_history),
            "system_instruction_length": len(self.system_instruction),
        }

    def close(self) -> None:
        """Close the provider's HTTP client, if it opened one.

        A client holds a connection pool. The startup probe builds one off-thread and
        may abandon it, so it calls this in a finally rather than leaving the pool to
        the garbage collector (t-1514).
        """
        client = getattr(self._provider, "_client", None)
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # pragma: no cover - closing must never raise
                pass

    def list_models(self, timeout: int = 30) -> list[str]:
        """List models exposed by the current provider."""
        return self._provider.list_models(timeout=timeout)

    def normalise_code_newlines(self, code: str) -> str:
        """Apply minimal whitespace cleanup to model output."""
        if not code or not code.strip():
            return code.strip()

        lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        cleaned_lines = [line.rstrip() for line in lines]
        while cleaned_lines and not cleaned_lines[0].strip():
            cleaned_lines.pop(0)
        while cleaned_lines and not cleaned_lines[-1].strip():
            cleaned_lines.pop()
        return "\n".join(cleaned_lines)

    def _extract_code(self, raw_text: str) -> str:
        """Extract Python code from completions that may include prose or fences."""
        if not raw_text:
            return ""

        cleaned = re.sub(r"<channel\|>+", "\n", raw_text).strip()
        cleaned = re.sub(r"(?is)<think>.*?</think>", "", cleaned)
        if "</think>" in cleaned:
            cleaned = cleaned.split("</think>")[-1]
        cleaned = cleaned.strip()

        fence_matches = re.findall(r"```(?:python)?\n(.*?)```", cleaned, re.S)
        if fence_matches:
            return "\n\n".join(m.strip() for m in fence_matches if m.strip())

        if re.match(r"^```(?:python)?\s*```$", cleaned, re.S):
            return ""

        code_start_patterns = [
            re.compile(r"(?m)^(from\s+playwright\.sync_api\s+import[^\n]*)"),
            re.compile(r"(?m)^(import\s+pytest\b[^\n]*)"),
            re.compile(r"(?m)^(@pytest\.mark[^\n]*)"),
            re.compile(r"(?m)^(def\s+test_\w+\s*\()"),
        ]
        for pattern in code_start_patterns:
            match = pattern.search(cleaned)
            if match:
                return cleaned[match.start() :].strip()

        return cleaned

    def _debug(self, message: str) -> None:
        """Print debug message to stderr if logging is enabled.

        stderr keeps diagnostic output out of the UI/table rendering that
        prints to stdout — without this, ``[llm_client]`` lines interleave
        with the CLI menus during LLM-backed steps.
        """
        if os.getenv("PIPELINE_DEBUG", "").strip() == "1":
            print(f"[llm_client] {message}", flush=True, file=sys.stderr)

    def _complete_sync(
        self,
        prompt: str,
        timeout: int = 300,
        system_prompt: str | None = None,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> ChatCompletion:
        if not prompt or not prompt.strip():
            raise ValueError("Prompt cannot be empty")

        # Pin sampling: calls that don't set a temperature get the pipeline
        # default (AITEST_LLM_TEMPERATURE, 0.0) instead of the server's
        # arbitrary default. Explicit temperatures (e.g. the graph agents'
        # temperature=0) always win.
        if temperature is None:
            temperature = llm_temperature_default()

        self.reset_conversation(system_prompt=system_prompt)
        self._conversation_history.append(ChatMessage(role="user", content=prompt))

        import time

        start_time = time.time()
        try:
            temp_label = f"temp={temperature}"
            # Thinking mode is logged like temperature: never silent. "default"
            # means nothing was sent and the model/server default governs.
            thinking_label = "default" if enable_thinking is None else f"{'on' if enable_thinking else 'off'}"
            self._debug(
                f"Calling provider={self.provider_name} model={self._model} timeout={timeout} {temp_label} thinking={thinking_label}"
            )
            completion = self._provider.complete(
                messages=self._conversation_history,
                model=self._model,
                timeout=timeout,
                temperature=temperature,
                enable_thinking=enable_thinking,
            )
            elapsed = time.time() - start_time
            content_len = len(completion.content) if completion.content else 0
            self._debug(f"Received completion in {elapsed:.2f}s, length={content_len} chars")

            if not completion.content or content_len < 10:
                print(f"Warning: LLM returned suspiciously short response: '{completion.content}'", file=sys.stderr)

            self._conversation_history.append(ChatMessage(role="assistant", content=completion.content))
            return completion
        except Exception as e:
            elapsed = time.time() - start_time
            self._debug(f"LLM call failed after {elapsed:.2f}s: {e}")
            self._conversation_history.pop()
            raise

    async def generate(
        self,
        prompt: str,
        timeout: int | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> str:
        """Async wrapper used by the intelligent pipeline.

        ``timeout`` defaults to ``AITEST_GENERATION_TIMEOUT`` (600s) so a
        thinking-ON A/B leg can raise it fairly — thinking generation on
        complex stories can exceed the 600s default, and a too-short timeout
        silently turns generated code into an empty string (the flat-zeros
        failure mode, see 2026-08-18 doc §10).
        """
        if timeout is None:
            timeout = generation_env_timeout()
        try:
            completion = await asyncio.to_thread(
                self._complete_sync, prompt, timeout, system_prompt, temperature, enable_thinking
            )
        except Exception as exc:
            raise RuntimeError(f"Failed to generate tests: {exc}") from exc

        cleaned = self._extract_code(completion.content)
        return self.normalise_code_newlines(cleaned)

    def generate_test(
        self,
        prompt: str,
        timeout: int = 300,
        system_prompt: str | None = None,
        temperature: float | None = None,
        enable_thinking: bool | None = None,
    ) -> str:
        """Sync generation helper retained for existing tests and utility flows.

        ``temperature`` is threaded through so callers can override the pinned
        pipeline default; ``None`` resolves to ``AITEST_LLM_TEMPERATURE`` / 0.0
        (see :func:`llm_temperature_default`). ``enable_thinking=None`` sends
        nothing (model/server default governs).
        """
        try:
            completion = self._complete_sync(prompt, timeout, system_prompt, temperature, enable_thinking)
        except ValueError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Failed to generate tests: {exc}") from exc

        cleaned = self._extract_code(completion.content)
        return self.normalise_code_newlines(cleaned)

    def generate_tests(self, acceptance_criteria: list[str], timeout: int = 300) -> dict[str, Any]:
        """Generate code from a list of acceptance criteria."""
        if not acceptance_criteria:
            raise ValueError("acceptance_criteria cannot be empty")

        criteria_text = "\n".join(f"{index + 1}. {criterion}" for index, criterion in enumerate(acceptance_criteria))
        total_count = len(acceptance_criteria)
        prompt = f"""You are an expert QA engineer creating Playwright tests.

ACCEPTANCE CRITERIA ({total_count} total):
{criteria_text}

Total: {total_count} criteria

INSTRUCTIONS:
- Generate EXACTLY ONE test function per criterion
- DO NOT use async def - use pytest sync format only
- DO NOT skip, combine, or omit any criteria
- Each test must be independent and runnable standalone
"""

        completion = self._complete_sync(prompt, timeout)
        return {
            "test_code": self.normalise_code_newlines(self._extract_code(completion.content)),
            "model_used": completion.model,
            "provider_used": self.provider_name,
            "tokens_used": completion.usage or {},
        }

    def create_vision_completion(
        self,
        image_base64: str,
        prompt: str,
    ) -> str:
        """Send a vision-capable LLM an image + text prompt.

        Uses the same provider infrastructure as complete() but
        sends the image as base64 data URI in the message content.

        For ollama/lm-studio: uses chat completions with images field.
        For openai: uses chat.completions.create() with image_url content part.

        Args:
            image_base64: Base64-encoded PNG image string (without data URI prefix).
            prompt: Text prompt for the vision LLM.

        Returns:
            Text response from the vision LLM.

        Raises:
            ValueError: If the provider/model does not support vision.
        """
        if not prompt or not prompt.strip():
            raise ValueError("Prompt cannot be empty")

        self.reset_conversation()

        # Build message content with image + text
        if self.provider_name in ("ollama", "lm-studio"):
            # Ollama format: images as base64 array in message
            ollama_content: list[dict[str, Any]] = [
                {"type": "text", "text": prompt},
            ]
            # Add image as base64 data URI
            image_data_uri = f"data:image/png;base64,{image_base64}"
            ollama_content.append({"type": "image_url", "image_url": image_data_uri})

            self._conversation_history.append(
                ChatMessage(role="user", content=ollama_content)  # type: ignore[arg-type]
            )
        else:
            # OpenAI-compatible format
            openai_content: list[dict[str, Any]] = [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/png;base64,{image_base64}",
                        "detail": "high",
                    },
                },
                {"type": "text", "text": prompt},
            ]

            self._conversation_history.append(
                ChatMessage(role="user", content=openai_content)  # type: ignore[arg-type]
            )

        import time

        start_time = time.time()
        try:
            self._debug(f"Calling vision provider={self.provider_name} model={self._model}")
            completion = self._provider.complete(
                messages=self._conversation_history,
                model=self._model,
                timeout=120,
            )
            elapsed = time.time() - start_time
            content_len = len(completion.content) if completion.content else 0
            self._debug(f"Received vision completion in {elapsed:.2f}s, length={content_len} chars")

            if not completion.content or len(completion.content) < 10:
                print(
                    f"Warning: Vision LLM returned suspiciously short response: '{completion.content}'", file=sys.stderr
                )

            self._conversation_history.append(ChatMessage(role="assistant", content=completion.content))
            return completion.content or ""
        except Exception as e:
            elapsed = time.time() - start_time
            self._debug(f"Vision LLM call failed after {elapsed:.2f}s: {e}")
            self._conversation_history.pop()
            raise


def create_llm_client(provider_name: str | None = None, model: str | None = None) -> LLMClient:
    """Create an LLMClient instance."""
    return LLMClient(provider_name=provider_name, model=model)
