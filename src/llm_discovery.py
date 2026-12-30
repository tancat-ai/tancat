"""Find the model on first start instead of asking the user to configure one (t-1633).

A tester who has installed LM Studio or Ollama expects to open the app and choose a
model from a list inside it. Before this, TanCat's first run asked for a terminal, a
known port and a configured connection - three things none of the low-code tools ask.

This module probes the local servers a tester is most likely to have running and
returns one suggestion. It is the same idea and the same client path as the "check my
LLM" probe in :mod:`src.llm_health`, so what is discovered is exactly what the app will
later check and use.

Constraints, from the brief:

- **No new dependency.** The probe borrows ``llm_health.build_client``.
- **No egress.** Every address here is loopback; nothing is sent to us or to a third
  party, and nothing is reported anywhere.
- **Short.** One second per endpoint, four endpoints, once per session, and never at all
  on a machine where a provider is already configured.
- **Offline-testable.** ``probe`` is injectable, so the tests never open a socket.

Shared by the Streamlit sidebar and the CLI menu, so the two cannot disagree about what
was found or what to offer.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from src.provider_config import LOCAL_OPENAI_PROVIDER, get_provider_defaults

#: The page a tester is pointed at when nothing answers.
CONFIGURE_URL = "https://tancat.dev/docs/getting-started/configure-llm/"

#: One second per endpoint, as the brief asks. Four endpoints, so at most four.
PROBE_TIMEOUT_SECONDS = 1.0


@dataclass(frozen=True)
class LocalEndpoint:
    """One server worth asking. The provider key is the one the app would save."""

    provider: str
    label: str
    base_url: str


#: The local servers a tester is most likely to have: llama.cpp on TanCat's older
#: 8080 and the current upstream default 9931, then Ollama and LM Studio. 127.0.0.1
#: rather than localhost, so the address shown back to the user is the one probed.
LOCAL_ENDPOINTS: tuple[LocalEndpoint, ...] = (
    LocalEndpoint(provider=LOCAL_OPENAI_PROVIDER, label="llama.cpp", base_url="http://127.0.0.1:8080"),
    LocalEndpoint(provider=LOCAL_OPENAI_PROVIDER, label="llama.cpp", base_url="http://127.0.0.1:9931"),
    LocalEndpoint(provider="ollama", label="Ollama", base_url="http://127.0.0.1:11434"),
    LocalEndpoint(provider="lm-studio", label="LM Studio", base_url="http://127.0.0.1:1234"),
)


@dataclass(frozen=True)
class Suggestion:
    """What was found, ready to offer and to save."""

    endpoint: LocalEndpoint
    model: str

    def message(self) -> str:
        """One sentence to show the user, in the app's plain voice."""
        return f"Found {self.endpoint.label} at {self.endpoint.base_url} - use it?"


#: The ports every message names, in discovery order, so doctor and the first screen agree.
LOCAL_PORTS_LABEL = "8080, 9931, 11434 or 1234"

#: Shown when no local server answers. One sentence, with the page that explains the rest.
NOTHING_FOUND = (
    f"No local model server answered on {LOCAL_PORTS_LABEL}. "
    f"Start one, or point TanCat at your own endpoint: {CONFIGURE_URL}"
)


def _probe_models(endpoint: LocalEndpoint, timeout: float) -> Sequence[str]:
    """Ask one endpoint for its model list, through the app's own client path.

    Imports lazily: ``llm_health`` builds an ``LLMClient``, and this module is imported
    by the sidebar before any model call is made.

    The client is built with the provider's default model name, so it does not run its
    own model auto-detect first. That detect is a second list call with a 5s timeout
    (and a stderr warning when the port is closed), which is what made this probe take
    3-6s per endpoint against the documented one (d-0205).
    """
    from src.llm_health import build_client

    _, default_model = get_provider_defaults(endpoint.provider)
    client = build_client(endpoint.provider, base_url=endpoint.base_url, model=default_model or "local")
    return client.list_models(timeout=max(1, round(timeout)))


def discover_local_endpoint(
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    probe: Callable[[LocalEndpoint, float], Sequence[str]] = _probe_models,
) -> Suggestion | None:
    """Return the first local server that answers with at least one model, or None.

    A server that is down, slow or confused is skipped: this runs on the first screen and
    must never raise, never block past the timeout, and never stop the app.
    """
    for endpoint in LOCAL_ENDPOINTS:
        try:
            models = probe(endpoint, timeout)
        except Exception:  # noqa: BLE001 - a probe that raises is a probe that found nothing
            continue
        found = [str(model) for model in models or () if str(model).strip()]
        if found:
            return Suggestion(endpoint=endpoint, model=found[0])
    return None


def should_probe(*, flag: str = "", persisted: str = "", env: str = "") -> bool:
    """True only when nothing has chosen a provider: no flag, no saved value, no env.

    This is the gate the brief asks for: a machine that already has a provider is never
    probed, so its first screen never changes under it.
    """
    return not (flag.strip() or persisted.strip() or env.strip())


def first_run_suggestion(
    *,
    flag: str = "",
    persisted: str = "",
    env: str = "",
    timeout: float = PROBE_TIMEOUT_SECONDS,
    probe: Callable[[LocalEndpoint, float], Sequence[str]] = _probe_models,
) -> Suggestion | None:
    """The one call both front ends make: probe only when nothing is configured."""
    if not should_probe(flag=flag, persisted=persisted, env=env):
        return None
    return discover_local_endpoint(timeout=timeout, probe=probe)


__all__ = [
    "CONFIGURE_URL",
    "LOCAL_ENDPOINTS",
    "LOCAL_PORTS_LABEL",
    "NOTHING_FOUND",
    "PROBE_TIMEOUT_SECONDS",
    "LocalEndpoint",
    "Suggestion",
    "discover_local_endpoint",
    "first_run_suggestion",
    "should_probe",
]
