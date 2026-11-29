"""Release gate: the relay address we SHIP must answer, or the release stops.

Why this exists (t-1540). The shipped default was ``https://licence.tancat.dev`` - a
host that does not resolve - and every licence test passed, because each one replaces
the address with a stub (``AITEST_LICENCE_RELAY_URL``) so no test ever touches the real
one. The default travels inside the wheel to every buyer, so the only honest check is
one that asks the address the wheel carries.

This is that check. It imports ``DEFAULT_RELAY_URL`` from the product itself, never a
copy, sends one activation with a deliberately invalid key, and requires the answer to
be **the store refusing that key** - ``not_recognised``, and nothing else. It runs where
a network exists - the release workflow - and never in the test suite, which stays
offline and deterministic; the judgement below (``decide``) is pure, so the suite can
test every answer it accepts or refuses without a socket.

What a pass means, and what it does not: the address answers, as our relay, on the
``/activate`` route, and refuses an unknown key. It does not prove the merchant key is
set, that the store is up, or that a real key activates - the relay's own contract tests
and a live activation do that.

Usage::

    python scripts/check_relay_reachable.py
    python scripts/check_relay_reachable.py --url https://example.test   # demonstration
    python scripts/check_relay_reachable.py --timeout 15

Exit code 0 when the shipped address answers as our relay, 1 with the reason when it
does not.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.licensing import activation as keys  # noqa: E402

#: A key that is not a key. The relay must refuse it; nothing is activated or released.
NOT_A_KEY = "TANCAT-RELEASE-CHECK-NOT-A-KEY"

#: The ONLY answer that passes: the store refusing a key it does not know. d-0179: this
#: set used to include ``not_found`` too, and that was the bug - the Worker answers
#: ``not_found`` for an unknown ROUTE, so a Worker deployed without ``/activate`` passed
#: the release gate. A pass now needs a 4xx AND this code, so a missing route fails.
PASSING_CODE = keys.NOT_RECOGNISED

#: The codes our relay emits when it reached the store. Kept for the failure messages:
#: an answer with one of these means the relay is alive, so the reader is pointed at the
#: right thing. ``upstream_error`` is refused separately with its own sentence.
OUR_CODES = frozenset(
    {
        keys.ACTIVATION_LIMIT,
        keys.NOT_RECOGNISED,
        keys.ALREADY_RELEASED,
        keys.REVOKED_OR_EXPIRED,
        "not_found",
    }
)

#: A short timeout: an address that needs longer than this is not one a buyer waits on.
DEFAULT_TIMEOUT_SECONDS = 15.0


def _fail(reason: str, detail: str = "") -> tuple[int, str]:
    """One refused check: the reason, then the detail a reader needs to act."""
    return 0, f"REFUSED: {reason}" + (f"\n           {detail}" if detail else "")


def _post(request: urllib.request.Request, timeout: float) -> tuple[int, str]:
    """The one live call. Its own function so the tests can fail it without a socket."""
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return response.status, response.read().decode("utf-8", "replace")


def decide(status: int, raw: str) -> tuple[bool, str]:
    """The gate's whole judgement, from one answer. Pure: no network, no files.

    Returns ``(passed, message)``. Every branch names what it saw and what it means,
    because each of these is a different thing to fix.

    **The only pass is ``not_recognised`` on a 4xx** - the store refusing a key it does
    not know. d-0179: ``not_found`` also passed before, and the Worker answers
    ``not_found`` for an unknown *route*, so a Worker deployed with ``/activate``
    missing got through the gate. It is now refused, and the message says why.
    """
    try:
        body = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return False, (
            f"answered {status} but not with JSON - this is not our relay\n           first 160 chars: {raw[:160]!r}"
        )
    if not isinstance(body, dict):
        return False, f"answered {status} with JSON that is not an object: {raw[:160]!r}"

    code = body.get("error")
    answer = f"{status} {json.dumps(body, sort_keys=True)}"

    if status == 200:
        return False, (
            f"ACCEPTED a deliberately invalid key ({answer})"
            "\n           an unknown key must be refused; something other than our relay answered"
        )
    if code == "not_found":
        return False, (
            f"answered {answer} - that is this relay's answer for an unknown ROUTE, not for an"
            "\n           unknown key: /activate is missing from the deployed Worker (d-0179)"
        )
    if code == "upstream_error":
        return False, (
            f"answered {answer}"
            "\n           the relay is reachable but the store is not: no buyer could activate while this is true"
        )
    if code == PASSING_CODE:
        if not 400 <= status < 500:
            return False, (
                f"answered {answer} - {PASSING_CODE} on a status outside 4xx means something other"
                "\n           than a refusal of the unknown key reached us"
            )
        return True, f"{answer}   (our relay's refusal of an unknown key)"
    if code == "method_not_allowed":
        return False, (f"answered {answer} - /activate does not accept POST, so the route is not our Worker's")
    if code in OUR_CODES:
        return False, (
            f"answered {answer}, which is not a refusal of an UNKNOWN key"
            "\n           the deployed Worker may be refusing for another reason - read the code above"
        )
    return False, (
        f"answered {answer}, which is not a refusal of an unknown key\n           expected {PASSING_CODE!r} on a 4xx"
    )


def ask_relay(address: str, timeout: float) -> tuple[int, str]:
    """Ask the address one question. Return (exit_code, message) - 0 refused, 1 passed.

    Every failure mode is named separately: a DNS failure, a TLS failure, a timeout, an
    answer that is not JSON, and an answer that is JSON but not our refusal are five
    different things to fix, and a check that calls them all "unreachable" teaches
    nobody anything.
    """
    if not address.startswith("https://"):
        return _fail(f"the shipped address is not https: {address!r}")
    url = address.rstrip("/") + "/activate"
    payload = json.dumps({"key": NOT_A_KEY, "instance_name": "release-check"}).encode()
    request = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": keys.user_agent(),
        },
    )

    try:
        status, raw = _post(request, timeout)
    except urllib.error.HTTPError as exc:
        # A refusal IS an answer: 4xx arrives as an exception with a readable body.
        status, raw = exc.code, exc.read().decode("utf-8", "replace")
    except socket.gaierror as exc:
        return _fail(f"the address does not resolve (DNS): {address}", str(exc))
    except ssl.SSLError as exc:
        return _fail(f"the TLS handshake failed for {address}", str(exc))
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            return _fail(f"the address does not resolve (DNS): {address}", str(reason))
        if isinstance(reason, ssl.SSLError):
            return _fail(f"the TLS handshake failed for {address}", str(reason))
        if isinstance(reason, TimeoutError) or isinstance(exc, TimeoutError):
            return _fail(f"the address did not answer within {timeout:g}s: {address}", str(reason))
        return _fail(f"the address could not be reached: {address}", str(reason))
    except TimeoutError as exc:
        return _fail(f"the address did not answer within {timeout:g}s: {address}", str(exc))

    passed, message = decide(status, raw)
    if passed:
        return 1, message
    return _fail(message)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ask the shipped relay address whether it answers.")
    parser.add_argument("--url", help="ask this address instead of the shipped default (demonstration only)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)

    shipped = keys.DEFAULT_RELAY_URL
    address = args.url or shipped

    print("Licence relay reachability")
    print(f"  shipped default : {shipped}")
    print("  source          : src/licensing/activation.py (DEFAULT_RELAY_URL)")
    if args.url:
        print(f"  asked instead   : {address}  <- NOT the shipped default")

    override = os.environ.get(keys.RELAY_URL_ENV, "").strip()
    if override and not args.url:
        print(f"  {keys.RELAY_URL_ENV} is set to {override!r} and is IGNORED here: the")
        print("  gate must ask what the wheel carries, not what this machine prefers.")

    ok, message = ask_relay(address, args.timeout)
    print(f"  POST /activate  : {message}")
    if ok:
        print("  verdict         : PASS - the shipped address answers as our relay")
        return 0
    print("  verdict         : FAIL - this address must not ship")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
