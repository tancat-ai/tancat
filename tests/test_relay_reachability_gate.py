"""The release gate's judgement, exercised on every answer it accepts or refuses.

`scripts/check_relay_reachable.py` is the only thing that asks the shipped relay address
whether it answers, and a release is gated on its verdict. Until t-1542 its decision was
only ever tested by the live release run - so a wrong rule could pass every local check
and still wave a broken Worker through. **d-0179 was exactly that:** the gate accepted
``not_found``, and our Worker answers ``not_found`` for an unknown ROUTE, so a Worker
deployed without ``/activate`` would have passed.

This file pins the whole rule table offline: no socket, no DNS, no release. The network
call itself (``_post``) is replaced, which is how the network-failure cases are covered
too. The one live call stays where it belongs - the release workflow.
"""

from __future__ import annotations

import importlib.util
import json
import socket
import types
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

_GATE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_relay_reachable.py"


def _load_gate() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("relay_gate_under_test", _GATE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GATE = _load_gate()


def _answer(status: int, body: object) -> str:
    return json.dumps(body)


# ---------------------------------------------------------------------------
# The one accepted answer
# ---------------------------------------------------------------------------


def test_the_store_refusing_an_unknown_key_passes() -> None:
    """The live behaviour on 2026-11-28: the store's 404, relayed as our code."""
    passed, message = GATE.decide(404, _answer(404, {"error": "not_recognised"}))
    assert passed is True, message
    assert "not_recognised" in message


def test_a_4xx_refusal_on_another_client_status_still_passes() -> None:
    """The relay forwards the store's status; the CODE is the contract, not the digit."""
    passed, message = GATE.decide(400, _answer(400, {"error": "not_recognised"}))
    assert passed is True, message


# ---------------------------------------------------------------------------
# d-0179 - the answer that must NOT pass, because a missing route looks like it
# ---------------------------------------------------------------------------


def test_not_found_fails_and_names_the_missing_route() -> None:
    """Our Worker answers `not_found` for an unknown ROUTE. This is the d-0179 bug."""
    passed, message = GATE.decide(404, _answer(404, {"error": "not_found"}))
    assert passed is False, "not_found passed the gate: a Worker without /activate would ship"
    assert "route" in message.lower(), message
    assert "/activate" in message, message


def test_not_found_fails_even_when_the_status_looks_like_the_accepted_one() -> None:
    """The regression in its exact disguise: same 404 the accepted answer uses."""
    accepted, _ = GATE.decide(404, _answer(404, {"error": "not_recognised"}))
    refused, message = GATE.decide(404, _answer(404, {"error": "not_found"}))
    assert accepted is True
    assert refused is False, f"both 404 answers were accepted: {message}"


# ---------------------------------------------------------------------------
# The other refusals the release must not wave through
# ---------------------------------------------------------------------------


def test_a_method_not_allowed_fails_and_names_post() -> None:
    passed, message = GATE.decide(405, _answer(405, {"error": "method_not_allowed"}))
    assert passed is False
    assert "POST" in message, message


def test_a_200_fails_because_a_wrong_key_was_accepted() -> None:
    passed, message = GATE.decide(200, _answer(200, {"activation": {"key": "x", "status": "active"}}))
    assert passed is False
    assert "ACCEPTED" in message, message


def test_an_upstream_error_fails_because_the_store_is_unreachable() -> None:
    passed, message = GATE.decide(530, _answer(530, {"error": "upstream_error"}))
    assert passed is False
    assert "store is not" in message, message


def test_a_non_json_answer_fails_as_not_our_relay() -> None:
    passed, message = GATE.decide(404, "<html><body>Not Found</body></html>")
    assert passed is False
    assert "not with JSON" in message, message


def test_an_empty_body_fails() -> None:
    passed, message = GATE.decide(404, "")
    assert passed is False
    assert "not a refusal of an unknown key" in message, message


def test_another_of_our_codes_fails_because_it_is_not_about_an_unknown_key() -> None:
    passed, message = GATE.decide(403, _answer(403, {"error": "activation_limit"}))
    assert passed is False
    assert "not a refusal of an UNKNOWN key" in message, message


def test_an_unknown_code_fails() -> None:
    passed, message = GATE.decide(500, _answer(500, {"error": "something_else"}))
    assert passed is False
    assert "not a refusal of an unknown key" in message, message


def test_not_recognised_outside_4xx_fails() -> None:
    """A 2xx carrying our refusal code is not a refusal - something else answered."""
    passed, message = GATE.decide(201, _answer(201, {"error": "not_recognised"}))
    assert passed is False
    assert "4xx" in message, message


# ---------------------------------------------------------------------------
# The network: covered through the same function, with the one live call replaced
# ---------------------------------------------------------------------------


def test_a_dns_failure_fails_and_says_dns() -> None:
    with patch.object(GATE, "_post", side_effect=socket.gaierror(11001, "getaddrinfo failed")):
        code, message = GATE.ask_relay("https://relay.test", 5.0)
    assert code == 0, message
    assert "does not resolve (DNS)" in message, message


def test_a_refused_connection_fails_as_unreachable() -> None:
    with patch.object(GATE, "_post", side_effect=urllib.error.URLError(ConnectionRefusedError(111, "refused"))):
        code, message = GATE.ask_relay("https://relay.test", 5.0)
    assert code == 0, message
    assert "could not be reached" in message, message


def test_a_timeout_fails_and_names_the_limit() -> None:
    with patch.object(GATE, "_post", side_effect=TimeoutError("timed out")):
        code, message = GATE.ask_relay("https://relay.test", 7.0)
    assert code == 0, message
    assert "7s" in message, message


def test_the_accepted_answer_comes_back_as_a_pass_through_ask_relay() -> None:
    with patch.object(GATE, "_post", return_value=(404, _answer(404, {"error": "not_recognised"}))):
        code, message = GATE.ask_relay("https://relay.test", 5.0)
    assert code == 1, message
    assert "not_recognised" in message


def test_the_d0179_answer_comes_back_as_a_refusal_through_ask_relay() -> None:
    with patch.object(GATE, "_post", return_value=(404, _answer(404, {"error": "not_found"}))):
        code, message = GATE.ask_relay("https://relay.test", 5.0)
    assert code == 0, message
    assert "route" in message.lower(), message


def test_a_non_https_address_is_refused_before_any_call() -> None:
    with patch.object(GATE, "_post") as post:
        code, message = GATE.ask_relay("http://relay.test", 5.0)
    assert code == 0
    assert "not https" in message, message
    post.assert_not_called()


# ---------------------------------------------------------------------------
# The rule the gate must keep: the shipped default is what it asks
# ---------------------------------------------------------------------------


def test_the_gate_asks_the_products_own_default() -> None:
    """No second copy of the address: the gate imports the shipped constant."""
    from src.licensing import activation

    assert GATE.keys is activation
    assert GATE.keys.DEFAULT_RELAY_URL == activation.DEFAULT_RELAY_URL


@pytest.mark.parametrize(
    "code", ["not_recognised", "not_found", "method_not_allowed", "upstream_error", "activation_limit"]
)
def test_every_code_it_can_see_gets_a_sentence(code: str) -> None:
    """Each answer produces a readable reason, never an empty message or a traceback."""
    passed, message = GATE.decide(404, _answer(404, {"error": code}))
    assert passed is (code == "not_recognised")
    assert message.strip(), f"{code} produced no message"
