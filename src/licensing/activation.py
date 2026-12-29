"""Licence keys: activated once at sale, checked once per update, offline between.

**The design the owner settled (2026-11-26).** A licence is a key the store issues
with the order. It is:

- **activated once**, when the buyer enters it - one call to our licence relay, which
  holds the merchant API key the product must never ship;
- **checked once per update** - the only moment a disabled, revoked or expired key
  surfaces;
- **offline in between** - startup, runs and premium features read the cache this
  module writes, and nothing else is called.

Accepted trade, stated in the docs: with no periodic check, a key the store disables
today goes unnoticed until the next update.

**The relay, never the provider.** Every request goes to our own relay
(``AITEST_LICENCE_RELAY_URL``). The product never holds a merchant API key and never
addresses the store directly, so a provider change touches the relay, not a release.

**Never ask a buyer to pay again.** Every refusal this module can produce says what
happened and what still works; none of them asks for money.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from src.licensing import fingerprint as fp
from src.licensing import signature as sig
from src.licensing.window import WINDOW_MONTHS, add_months

__all__ = [
    "CACHE_FILENAME",
    "DEFAULT_RELAY_URL",
    "RELEASE_UNREACHABLE",
    "RELAY_URL_ENV",
    "Activation",
    "ActivationResult",
    "ValidationResult",
    "activate",
    "clear",
    "user_agent",
    "default_instance_name",
    "default_path",
    "deactivate",
    "load",
    "relay_url",
    "save",
    "validate",
]

#: Where the relay lives. One constant; ``AITEST_LICENCE_RELAY_URL`` overrides it for
#: a staging relay or a local test, and nothing else in the product builds a URL.
#:
#: This is the deployed Worker (``services/licence-relay``, deployed 2026-11-28 by
#: t-1539). It was ``https://licence.tancat.dev``, a host that does not resolve - and no
#: test noticed, because every licence test replaces the address with a stub. A shipped
#: default is only checked by something that talks to it: that is
#: ``scripts/check_relay_reachable.py``, which the release workflow runs and the offline
#: suite never does. Change this line only after the new address is deployed and that
#: check passes against it.
DEFAULT_RELAY_URL = "https://tancat-licence-relay.licence-relay.workers.dev"

#: The environment variable that points at the licence relay.
RELAY_URL_ENV = "AITEST_LICENCE_RELAY_URL"

#: The environment variable that points at the stored licence.
CACHE_ENV = "TANCAT_LICENCE_FILE"

#: The stored licence's file name, inside the settings directory.
CACHE_FILENAME = "licence.json"

#: Seconds to wait for the relay. Activation is a buyer waiting at a prompt; update
#: is a person running a command. Short enough that a dead relay never hangs either.
TIMEOUT_SECONDS = 10.0

#: The relay's error codes, and the copy each one becomes. This is the whole mapping:
#: the relay translates the store's statuses into these, so no provider status appears
#: in the product and no provider name appears in a sentence.
ACTIVATION_LIMIT = "activation_limit"
EMPTY_KEY = "empty_key"
NOT_RECOGNISED = "not_recognised"
ALREADY_RELEASED = "already_released"
REVOKED_OR_EXPIRED = "revoked_or_expired"
NOT_FOUND = "not_found"
UNREACHABLE = "unreachable"
#: A 403 that did not come from our relay: the edge refused the request before it
#: reached the Worker (Cloudflare answers "error code: 1010" to a default urllib
#: user agent). Our fault, not the buyer's (t-1506).
BLOCKED_AT_EDGE = "blocked_at_edge"
#: The relay's word for "the store failed and I could not name why". It is not a charge
#: refusal and not a dead key, so the product reads it as "no usable answer" (t-1508).
UPSTREAM_ERROR = "upstream_error"
#: The store answered 200 and named the key's state. Only "active" is a pass; the
#: others are refusals a buyer can read, and an unreadable answer is its own kind of
#: refusal rather than a silent pass (t-1505).
INACTIVE = "inactive"
DISABLED = "disabled"
EXPIRED = "expired"
UNKNOWN_STATUS = "unknown_status"

#: Activation refusals. The last one is the network case, and it keeps the buyer on
#: the free tier rather than blocking them.
# The two refusals the file check owns (t-1745). They are not relay codes: the relay never
# sees an unverifiable or wrongly bound file, the product decides here.
UNVERIFIED = "unverified"
OTHER_MACHINE = "other_machine"
FILE_MESSAGES: dict[str, str] = {
    UNVERIFIED: (
        "This licence file cannot be verified, so it is not being trusted here. Activate the "
        "key from your order email again - that replaces the file with a signed one."
    ),
    OTHER_MACHINE: (
        "This licence was issued to another machine. To move it, run 'tancat licence release' "
        "on the old machine, then activate the key here. If the old machine is gone, email "
        "hello@tancat.dev."
    ),
}

ACTIVATION_MESSAGES: dict[str, str] = {
    EMPTY_KEY: "Enter your licence key before activating.",
    ACTIVATION_LIMIT: (
        "This key has been used on its maximum number of machines. "
        "Release it on the other machine first, or email hello@tancat.dev."
    ),
    NOT_RECOGNISED: "This key is not recognised. Check it against the one in your order email - nothing on this machine has changed.",
    ALREADY_RELEASED: ("This machine was already released from this key. Enter the key again to activate it here."),
    UNREACHABLE: (
        "Could not reach the licence service - the product runs on the free tier until you connect and retry."
    ),
    BLOCKED_AT_EDGE: (
        "The licence service blocked this request before it reached us (edge error 1010). That is a fault at "
        "our end, not with your key - nothing on this machine has changed. Email hello@tancat.dev with this "
        "message and we will fix it; the product runs on the free tier meanwhile."
    ),
}

#: Validation refusals, for the upgrade gate only.
#: Release refusals (t-1760). Release is not the update check, so it says its own sentence:
#: the buyer asked to move the licence, and the answer names that, their machine's state, and
#: the one command to run again. The behaviour is unchanged - the file is kept either way.
RELEASE_UNREACHABLE = (
    "Could not reach the licence service, so this machine is still activated. Nothing on this machine has "
    "changed - run 'tancat licence release' again when you are connected."
)

VALIDATION_MESSAGES: dict[str, str] = {
    REVOKED_OR_EXPIRED: "This licence key is no longer active: the store reports it as revoked or expired.",
    INACTIVE: "This licence key is inactive: the store reports it as disabled.",
    DISABLED: "This licence key has been disabled by the store.",
    EXPIRED: "This licence key has expired.",
    NOT_FOUND: "This licence key is no longer recognised by the store.",
    UNKNOWN_STATUS: ("The licence service gave an answer this version does not understand - check for an update."),
    UNREACHABLE: "Could not reach the licence service, so the update check could not be made.",
    BLOCKED_AT_EDGE: (
        "The licence service blocked this request before it reached us (edge error 1010), so the update "
        "check could not be made."
    ),
}

#: A 200 answer's ``status`` word to the refusal it means. Only ``active`` passes,
#: and every other word - including one this build has never seen - is refused.
VALIDATION_STATE_CODES: dict[str, str] = {
    "inactive": INACTIVE,
    "disabled": DISABLED,
    "expired": EXPIRED,
}


@dataclass(frozen=True)
class Activation:
    """What the relay told us at activation, plus when we last asked.

    The cache is the truth between updates: every field here is read from disk by
    :func:`load`, and nothing re-derives it from the network.
    """

    key: str
    instance_id: str
    instance_name: str
    status: str
    created_at: str
    expires_at: str = ""
    activation_limit: int | None = None
    last_checked: str = ""
    tier: str = "pro"
    #: t-1745: the machine this licence was issued to (salted digests, fingerprint.py), the
    #: certificate the relay signed over these facts, and the window end it signed.
    fingerprint: dict[str, str] = field(default_factory=dict)
    signature: str = ""
    release_date: str = ""
    certificate_window_end: str = ""

    @property
    def activated_on(self) -> date | None:
        """The calendar date the key was created - the purchase date, in practice."""
        return _as_date(self.created_at)

    @property
    def window_end(self) -> date | None:
        """The last release date this licence's updates cover, or None if unknown.

        t-1753: when the relay signed a window end, that is the answer. The value derived from
        ``created_at`` is only a fallback for a record with no certificate - and such a record is
        refused at load anyway, so in practice the signed date is what decides.
        """
        if self.certificate_window_end:
            return _as_date(self.certificate_window_end)
        start = self.activated_on
        return add_months(start, WINDOW_MONTHS) if start else None

    @property
    def expires_on(self) -> date | None:
        """The date the store says the KEY expires, or None when it does not (t-1691).

        Data only. Whether a passed expiry removes the tier is decided in one place,
        :func:`src.licensing.entitlement.decide`, like the update window.
        """
        return _as_date(self.expires_at)

    @property
    def masked_key(self) -> str:
        """The key with the middle hidden, for a screen someone may photograph."""
        parts = self.key.split("-")
        if len(parts) < 2:
            return "****"
        return f"{parts[0]}-...-{parts[-1]}"

    def as_cache(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ActivationResult:
    """The outcome of entering a key."""

    ok: bool
    activation: Activation | None = None
    code: str = ""
    message: str = ""

    @property
    def reachable(self) -> bool:
        """False when the relay could not be reached - the one retryable failure."""
        return self.code != UNREACHABLE


@dataclass(frozen=True)
class ValidationResult:
    """The outcome of the update-time check."""

    kind: str  # "ok" | "refused" | "network" | "none"
    code: str = ""
    message: str = ""
    activation: Activation | None = None

    @property
    def refused(self) -> bool:
        return self.kind == "refused"

    @property
    def reached(self) -> bool:
        return self.kind != "network"


def _as_date(value: object) -> date | None:
    """Parse an ISO date or timestamp, or ``None``."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def default_path() -> Path:
    """Where the stored licence lives: ``TANCAT_LICENCE_FILE``, or the settings dir."""
    env_path = os.environ.get(CACHE_ENV, "").strip()
    if env_path:
        return Path(env_path)
    from src.secure_config import _config_dir

    return Path(_config_dir()) / CACHE_FILENAME


def relay_url() -> str:
    """The relay's base address - ours, configurable, never the provider's."""
    return os.environ.get(RELAY_URL_ENV, "").strip() or DEFAULT_RELAY_URL


def user_agent() -> str:
    """The user agent every relay call sends: a versioned product string.

    Cloudflare's edge rejects Python's default ``Python-urllib/3.x`` user agent with
    ``403 error code: 1010`` before the request ever reaches the Worker, so a buyer
    would be told the service could not be reached and no activation would ever work
    (t-1506). Built from ``version_info`` so it cannot drift from the release.
    """
    from src.version_info import installed_version

    version = installed_version() or "unknown"
    return f"TanCat/{version} (+https://tancat.dev)"


def default_instance_name() -> str:
    """A name the buyer can recognise in the store's list of activated machines."""
    try:
        host = socket.gethostname().strip()
    except OSError:  # pragma: no cover - a broken hostname must not stop activation
        host = ""
    return host or "this machine"


# ---------------------------------------------------------------------------
# The cache
# ---------------------------------------------------------------------------


def load(path: Path | None = None) -> tuple[Activation | None, Path | None, str]:
    """Read the stored licence. Never touches the network.

    Returns ``(activation, path, problem)``: ``problem`` says why a file that exists
    could not be used, so a caller can show the reason instead of "not present".
    """
    target = path or default_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None, ""
    except PermissionError:
        return (
            None,
            target,
            (
                f"The licence file at {target} could not be read - it exists, but this account has no "
                "permission for it. Delete it and activate the key again."
            ),
        )
    except UnicodeDecodeError:
        # d-0206: a damaged file is not valid UTF-8, and the codec error used to reach
        # the buyer as "utf-8 codec can't decode byte ...". Same plain line as the
        # other unreadable cases: what happened, and the one action that fixes it.
        return (
            None,
            target,
            (
                f"The licence file at {target} could not be read - it is not valid text, so it may be "
                "damaged. Delete it and activate the key again."
            ),
        )
    except OSError as exc:
        return None, target, f"The licence file at {target} could not be read: {exc}"

    try:
        data = json.loads(raw)
    except ValueError:
        return None, target, f"The stored licence at {target} is not valid JSON - activate the key again."
    if not isinstance(data, dict) or not data.get("key") or not data.get("instance_id"):
        return None, target, f"The stored licence at {target} is incomplete - activate the key again."

    activation = Activation(
        key=str(data.get("key", "")),
        instance_id=str(data.get("instance_id", "")),
        instance_name=str(data.get("instance_name", "")),
        status=str(data.get("status", "")),
        created_at=str(data.get("created_at", "")),
        expires_at=str(data.get("expires_at", "") or ""),
        activation_limit=data.get("activation_limit") if isinstance(data.get("activation_limit"), int) else None,
        last_checked=str(data.get("last_checked", "")),
        tier=str(data.get("tier") or "pro"),
        fingerprint=_string_map(data.get("fingerprint")),
        signature=str(data.get("signature") or ""),
        release_date=str(data.get("release_date") or ""),
        certificate_window_end=str(data.get("certificate_window_end") or ""),
    )
    problem = _verified_problem(activation)
    if problem:
        return None, target, problem
    return activation, target, ""


def _string_map(value: object) -> dict[str, str]:
    """A JSON object of strings, or an empty map. Anything else is not a fingerprint."""
    if not isinstance(value, dict):
        return {}
    return {str(name): str(item) for name, item in value.items()}


def _certificate_fields(activation: Activation) -> dict[str, object]:
    """The facts the relay signs. Nothing that decays is in here (t-1745)."""
    return {
        "key": activation.key,
        "instance_id": activation.instance_id,
        "fingerprint": activation.fingerprint,
        "tier": activation.tier,
        "window_end": activation.certificate_window_end,
        "release_date": activation.release_date,
    }


def _verified_problem(activation: Activation) -> str:
    """Why a stored licence was refused, in one sentence a buyer can act on."""
    if not activation.signature or not sig.verify(_certificate_fields(activation), activation.signature):
        return FILE_MESSAGES[UNVERIFIED]
    if not fp.matches(activation.fingerprint, fp.components()):
        return FILE_MESSAGES[OTHER_MACHINE]
    # The window is signed; created_at is not. A file whose unsigned dates imply a different
    # window than the signed one was edited (t-1753), so it is refused rather than trusted.
    if activation.certificate_window_end and activation.created_at:
        start = activation.activated_on
        if start is not None and add_months(start, WINDOW_MONTHS).isoformat() != activation.certificate_window_end:
            return FILE_MESSAGES[UNVERIFIED]
    return ""


def _verified(activation: Activation) -> Activation | None:
    """The stored licence, or None when its certificate or its machine does not check out."""
    return activation if not _verified_problem(activation) else None


def save(activation: Activation, path: Path | None = None) -> Path:
    """Write the licence cache. Best effort: a read-only install keeps running."""
    target = path or default_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(activation.as_cache(), indent=2) + "\n", encoding="utf-8")
    try:
        target.chmod(0o600)
    except OSError:  # pragma: no cover - Windows may refuse; the file is the licence
        pass
    return target


def clear(path: Path | None = None) -> bool:
    """Remove the stored licence. True when a file was removed."""
    target = path or default_path()
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------------
# The relay calls
# ---------------------------------------------------------------------------


def _post(operation: str, payload: dict[str, Any], *, timeout: float = TIMEOUT_SECONDS) -> tuple[int, dict[str, Any]]:
    """POST one operation to the relay. Returns ``(status, body)``; 0 means no answer.

    The only outbound call in the licensing path, and it goes to our relay. The
    egress audit classifies this file as OUR-SERVICE by name, not by accident.
    """
    request = urllib.request.Request(
        # The relay address, in the statement itself: the egress audit classifies
        # this call OUR-SERVICE by name, and a call from this file to anywhere else
        # would be FLAGGED.
        f"{relay_url().rstrip('/')}/{operation}",
        data=json.dumps({"operation": operation, **payload}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": user_agent(),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - our relay, https
            return int(response.status), _json_body(response.read())
    except urllib.error.HTTPError as exc:
        return int(exc.code), _json_body(exc.read())
    except urllib.error.URLError, TimeoutError, OSError:
        return 0, {}


def _json_body(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError, UnicodeDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _code_for(result: dict[str, Any], status: int, operation: str) -> str:
    """The relay's code, or the HTTP status translated the same way when absent."""
    code = str(result.get("error") or result.get("code") or "").strip()
    if code == UPSTREAM_ERROR:
        return UNREACHABLE
    if code in ACTIVATION_MESSAGES or code in VALIDATION_MESSAGES:
        return code
    if status == 0:
        return UNREACHABLE
    if status == 403:
        # Our relay always answers a 403 with one of its own codes. A 403 with no
        # code came from something in front of it - "error code: 1010" is the edge's
        # answer to a default user agent - and must not be read as the buyer's key
        # being on too many machines (t-1506).
        if not code:
            return BLOCKED_AT_EDGE
        return ACTIVATION_LIMIT if operation == "activate" else REVOKED_OR_EXPIRED
    if status == 404:
        return NOT_RECOGNISED if operation == "activate" else NOT_FOUND
    if status == 409:
        return ALREADY_RELEASED
    if status == 410:
        return REVOKED_OR_EXPIRED
    return UNREACHABLE


def _activation_from(
    result: dict[str, Any],
    *,
    key: str,
    instance_name: str,
    fingerprint: dict[str, str] | None = None,
) -> Activation | None:
    """Read the relay's activation object into our cache shape."""
    body = result.get("activation")
    if not isinstance(body, dict):
        return None
    raw_instance = body.get("instance")
    instance: dict[str, Any] = raw_instance if isinstance(raw_instance, dict) else {}
    return Activation(
        key=str(body.get("key") or key),
        instance_id=str(instance.get("id") or body.get("instance_id") or ""),
        instance_name=str(instance.get("name") or instance_name),
        status=str(body.get("status") or "active"),
        created_at=str(body.get("created_at") or _now_iso()),
        expires_at=str(body.get("expires_at") or ""),
        activation_limit=body.get("activation_limit") if isinstance(body.get("activation_limit"), int) else None,
        last_checked=_now_iso(),
        tier=str(body.get("tier") or "pro"),
        fingerprint={str(k): str(v) for k, v in (body.get("fingerprint") or fingerprint or {}).items()}
        if isinstance(body.get("fingerprint") or fingerprint, dict)
        else {},
        signature=str(body.get("signature") or ""),
        release_date=str(body.get("release_date") or ""),
        certificate_window_end=str(body.get("window_end") or ""),
    )


def activate(key: str, instance_name: str = "", *, path: Path | None = None) -> ActivationResult:
    """Activate *key* on this machine, once, through the relay.

    On success the licence is cached and used offline from then on. On failure the
    cache is left exactly as it was: a refused activation never takes away a licence
    this machine already holds.
    """
    cleaned = key.strip()
    if not cleaned:
        return ActivationResult(False, code=EMPTY_KEY, message=ACTIVATION_MESSAGES[EMPTY_KEY])

    name = instance_name.strip() or default_instance_name()
    # The fingerprint set travels with the request: the relay digests it into the instance
    # name, so the store's limit is spent on a machine rather than on a reinstall (t-1745).
    live = fp.components()
    status, body = _post(
        "activate",
        {"key": cleaned, "instance_name": name, "fingerprint": live},
    )
    if status == 200:
        activation = _activation_from(body, key=cleaned, instance_name=name, fingerprint=live)
        if activation is not None and activation.instance_id:
            save(activation, path)
            return ActivationResult(True, activation=activation, message=_activated_sentence(activation))
        code = NOT_RECOGNISED
    else:
        code = _code_for(body, status, "activate")

    message = ACTIVATION_MESSAGES.get(code) or ACTIVATION_MESSAGES[UNREACHABLE]
    return ActivationResult(False, code=code, message=message)


def validate(*, path: Path | None = None) -> ValidationResult:
    """Ask the relay whether the stored key is still active. For the update gate only.

    A network failure is not a refusal: the caller proceeds on the cached licence and
    says the check could not be made.
    """
    activation, _target, problem = load(path)
    if activation is None:
        kind = "none"
        return ValidationResult(kind, code="", message=problem)

    # The fingerprint set travels on validate too (t-1753): the relay signs what it is given, and a
    # certificate over an empty set would fail at the next load, locking a paying buyer out. A record
    # written before certificates has no stored set, so the live one is sent and the relay's
    # signature upgrades the file.
    status, body = _post(
        "validate",
        {
            "key": activation.key,
            "instance_id": activation.instance_id,
            "fingerprint": activation.fingerprint or fp.components(),
        },
    )
    if status == 200:
        raw_state = body.get("status")
        state = str(raw_state).strip().lower() if raw_state is not None else ""
        # Only "active" is a pass (t-1505). A missing or unknown word is a refusal of
        # its own kind: an answer this build cannot read must never open the gate,
        # which is exactly how a disabled key used to slip through.
        if state == "active":
            refreshed = Activation(
                key=activation.key,
                instance_id=activation.instance_id,
                instance_name=activation.instance_name,
                status=state,
                created_at=activation.created_at,
                expires_at=str(body.get("expires_at") or activation.expires_at or ""),
                activation_limit=activation.activation_limit,
                last_checked=_now_iso(),
                fingerprint=activation.fingerprint,
                signature=str(body.get("signature") or activation.signature),
                release_date=str(body.get("release_date") or activation.release_date),
                certificate_window_end=str(body.get("window_end") or activation.certificate_window_end),
            )
            try:
                save(refreshed, path)
            except OSError:  # pragma: no cover - a read-only install still updates
                pass
            return ValidationResult("ok", "ok", "", refreshed)
        code = VALIDATION_STATE_CODES.get(state, UNKNOWN_STATUS)
    else:
        code = _code_for(body, status, "validate")

    if code in (UNREACHABLE, BLOCKED_AT_EDGE):
        return ValidationResult(
            "network",
            code=code,
            message=VALIDATION_MESSAGES[code],
            activation=activation,
        )
    return ValidationResult(
        "refused",
        code=code,
        message=VALIDATION_MESSAGES.get(code) or VALIDATION_MESSAGES[NOT_FOUND],
        activation=activation,
    )


def _key_and_instance(target: Path) -> tuple[str, str]:
    """The key and instance id in the file, read without asking whether it verifies.

    t-1755: releasing is a request to our licence service about a key, and the service - not the
    file - decides. A buyer whose record is refused here (the board was replaced, or too many
    components changed) must still be able to release this machine, which the file's own key and
    instance id are enough for. Release never grants anything, so reading them is not a bypass.
    """
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except OSError, ValueError, UnicodeDecodeError:
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return str(data.get("key") or ""), str(data.get("instance_id") or "")


def deactivate(*, path: Path | None = None) -> tuple[bool, str]:
    """Release this machine from the key, so it can be activated elsewhere.

    The cache is removed whichever way the relay answers - a buyer moving machines
    must not be stuck with a licence they cannot release.
    """
    activation, target, problem = load(path)
    credentials = ("", "")
    if activation is not None:
        credentials = (activation.key, activation.instance_id)
    elif target is not None:
        credentials = _key_and_instance(target)
    if not all(credentials):
        if target is None:
            return False, "No licence is stored on this machine."
        # A file that exists but names no key cannot be released here, so the sentence names the
        # email leg rather than a command the buyer cannot run (t-1755).
        return False, (
            f"The licence file at {target} cannot be read, so nothing can be released from this machine. "
            "Email hello@tancat.dev with the key from your order email and we will move it for you."
        )
    status, body = _post("deactivate", {"key": credentials[0], "instance_id": credentials[1]})
    if status == 200:
        clear(path)
        return True, "This machine has been released from the key. The product runs on the free tier here now."
    code = _code_for(body, status, "deactivate")
    if code == UNREACHABLE:
        return False, RELEASE_UNREACHABLE
    clear(path)
    return True, "This machine has been released from the key."


def _activated_sentence(activation: Activation) -> str:
    end = activation.window_end.isoformat() if activation.window_end else "the end of the update window"
    return (
        f"Licence key activated on this machine. Updates released up to {end} are included; nothing was charged again."
    )
