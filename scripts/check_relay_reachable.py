"""Release gate: the relay address we SHIP must answer, or the release stops.

Why this exists (t-1540). The shipped default was ``https://licence.tancat.dev`` - a
host that does not resolve - and every licence test passed, because each one replaces
the address with a stub (``AITEST_LICENCE_RELAY_URL``) so no test ever touches the real
one. The default travels inside the wheel to every buyer, so the only honest check is
one that asks the address the wheel carries.

This is that check. It imports ``DEFAULT_RELAY_URL`` from the product itself, never a
copy, sends one activation with a deliberately invalid key, and requires the answer to
be our relay's own JSON error. It runs where a network exists - the release workflow -
and never in the test suite, which stays offline and deterministic.

What a pass means, and what it does not: the address answers, as our relay, and refuses
an unknown key. It does not prove the merchant key is set, that the store is up, or that
a real key activates - the relay's own contract tests and a live activation do that.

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

#: The codes our relay answers for a key it does not recognise. Anything else - a 200, a
#: provider status, or ``upstream_error`` - means the address is not fit to ship.
REFUSAL_CODES = frozenset({keys.NOT_RECOGNISED, "not_found"})

#: A short timeout: an address that needs longer than this is not one a buyer waits on.
DEFAULT_TIMEOUT_SECONDS = 15.0


def _fail(reason: str, detail: str = "") -> tuple[int, str]:
    """One refused check: the reason, then the detail a reader needs to act."""
    return 0, f"REFUSED: {reason}" + (f"\n           {detail}" if detail else "")


def ask_relay(address: str, timeout: float) -> tuple[int, str]:
    """Ask the address one question. Return (exit_code, message).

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

    status, raw = 0, ""
    body: dict[str, object] = {}
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            status, raw = response.status, response.read().decode("utf-8", "replace")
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

    try:
        body = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return _fail(
            f"{address} answered {status} but not with JSON - this is not our relay",
            f"first 160 chars: {raw[:160]!r}",
        )

    code = body.get("error") if isinstance(body, dict) else None
    answer = f"{status} {json.dumps(body, sort_keys=True)}"

    if status == 200:
        return _fail(
            f"{address} ACCEPTED a deliberately invalid key ({answer})",
            "an unknown key must be refused; something other than our relay answered",
        )
    if code == "upstream_error":
        return _fail(
            f"{address} answered {answer}",
            "the relay is reachable but the store is not: no buyer could activate while this is true",
        )
    if code not in REFUSAL_CODES:
        return _fail(
            f"{address} answered {answer}, which is not a refusal of an unknown key",
            f"expected one of {sorted(REFUSAL_CODES)}",
        )

    return 1, f"{answer}   (our relay's refusal of an unknown key)"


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
