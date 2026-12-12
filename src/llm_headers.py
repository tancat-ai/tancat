"""Extra HTTP headers for the LLM provider (t-1790).

Some cloud gateways want a header of their own on every call. The owner met one on 2026-12-12
(pre-v1 row A12): his key authenticated and listed 37 models, but every chat call answered
``400 MissingSessionID`` until an ``x-opencode-session`` header was sent. TanCat had no way to
send one, so a key from that gateway could not be used at all.

The set is configured three ways, and **the first that is present wins - the whole set, never a
merge**:

1. ``--header KEY:VALUE`` on ``tancat run`` and ``tancat check-llm`` (repeatable);
2. the saved setting ``llm_headers`` (``tancat config set llm_headers "KEY:VALUE"``);
3. the environment variable ``AITEST_LLM_HEADERS``, pairs separated by ``;``.

Why "the whole set": a value from the environment leaking into a run that configured its own
headers is the kind of surprise that makes a request fail in a way nobody can explain.

The values go on every request the provider makes - the chat call, the model listing and the
probe - because they are set on the provider's HTTP client, not on one call. A header whose name
looks like a secret is **never printed**: :func:`describe` replaces its value, and that is what
logging and the CLI use.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Mapping

logger = logging.getLogger(__name__)

#: The environment variable, in the same style as this project's other settings.
HEADERS_ENV = "AITEST_LLM_HEADERS"

#: The key in the saved settings store (``tancat config set llm_headers ...``).
HEADERS_SETTING = "llm_headers"

#: A name that contains one of these is treated as a secret and never printed.
SECRET_MARKERS = ("authorization", "api-key", "apikey", "x-api-key", "token", "session", "secret", "password")

#: Used in ``describe`` for a value that must not be shown.
REDACTED = "***"


class HeaderError(ValueError):
    """A configured header that cannot be sent, with a reason a person can act on."""


def is_secret(name: str) -> bool:
    """True when the header's name says its value must not be printed."""
    lowered = name.strip().lower()
    return any(marker in lowered for marker in SECRET_MARKERS)


def _valid_name(name: str) -> bool:
    """RFC 7230 token: letters, digits and ``!#$%&'*+-.^_`|~``; no spaces, no colons."""
    allowed = set("!#$%&'*+-.^_`|~")
    return bool(name) and all(char.isalnum() or char in allowed for char in name)


def parse_pair(pair: str) -> tuple[str, str]:
    """Parse one ``KEY:VALUE`` pair, or raise :class:`HeaderError` with a named reason."""
    text = pair.strip()
    if ":" not in text:
        raise HeaderError(
            f"a header must be written KEY:VALUE, and {text!r} has no colon. "
            "Example: --header x-opencode-session:abc123"
        )
    name, _, value = text.partition(":")
    name = name.strip()
    value = value.strip()
    if not name:
        raise HeaderError(f"a header needs a name before the colon: {pair!r} has none")
    if not _valid_name(name):
        raise HeaderError(
            f"the header name {name!r} is not valid: use letters, digits and '-', with no spaces. "
            "Example: --header x-opencode-session:abc123"
        )
    if not value:
        raise HeaderError(f"the header {name!r} has no value. Example: --header {name}:abc123")
    return name, value


def parse_pairs(pairs: Iterable[str]) -> dict[str, str]:
    """Parse repeated ``KEY:VALUE`` pairs into one set. A later pair wins over an earlier one."""
    headers: dict[str, str] = {}
    for pair in pairs:
        name, value = parse_pair(pair)
        headers[name] = value
    return headers


def parse_env_value(raw: str) -> dict[str, str]:
    """Parse the environment variable: pairs separated by ``;`` (a value may hold commas)."""
    text = (raw or "").strip()
    if not text:
        return {}
    return parse_pairs(part for part in text.split(";") if part.strip())


def resolve(
    flags: Iterable[str] = (),
    saved: str = "",
    env: str | None = None,
) -> tuple[dict[str, str], str]:
    """Return ``(headers, source)`` with the documented precedence.

    ``flags`` (``--header``) beats the saved setting, which beats the environment. The winner
    supplies the whole set. ``source`` is ``"flag"``, ``"saved setting"``, ``"environment"`` or
    ``"none"`` - the caller can say where the set came from, which is what makes a log line
    answerable.
    """
    flag_pairs = list(flags)
    if flag_pairs:
        return parse_pairs(flag_pairs), "flag"
    if (saved or "").strip():
        return parse_env_value(saved), "saved setting"
    if env is None:
        env = os.environ.get(HEADERS_ENV, "")
    if (env or "").strip():
        return parse_env_value(env), "environment"
    return {}, "none"


def default_headers() -> dict[str, str]:
    """The headers this process should send: the saved setting, then the environment.

    The provider factories call this, so every path (UI, CLI, menu, a library caller) gets the
    same set. A malformed saved setting or environment value is logged as a warning and ignored
    rather than breaking a run: a provider that cannot be built is worse than one without an
    extra header.
    """
    saved = ""
    try:
        from src.settings_store import load_setting

        saved = str(load_setting(HEADERS_SETTING, "") or "")
    except Exception:  # a broken settings file must not stop a run
        saved = ""
    try:
        headers, source = resolve((), saved=saved)
    except HeaderError as exc:
        logger.warning("ignoring the %s (%s): %s", HEADERS_ENV, "saved setting" if saved else "environment", exc)
        return {}
    if headers:
        logger.debug("extra LLM headers from the %s: %s", source, describe(headers))
    return headers


def describe(headers: Mapping[str, str]) -> str:
    """A log-safe rendering: names in full, values only when the name is not secret."""
    if not headers:
        return "(none)"
    parts = []
    for name, value in headers.items():
        parts.append(f"{name}: {REDACTED if is_secret(name) else value}")
    return ", ".join(parts)


def describe_names(headers: Mapping[str, str]) -> str:
    """Just the names - for the CLI, which should say what it will send without any value."""
    return ", ".join(headers) if headers else "(none)"
