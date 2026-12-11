"""t-1745: the licence file is signed and bound to one machine.

The suite stands the certificate check aside for every other test (see
``tests/conftest.py``) because those are about the tier, the window and the surfaces. These tests
restore the production functions and drive them with a test key, so the refusals are exercised for
real, without a network and without the relay's private key.

What is being held:

* a signed record verifies and runs;
* one edited character is refused, with the reactivation sentence;
* an unsigned record is refused the same way - reactivation, not a special case;
* a fingerprint set that differs on one component is still this machine;
* a set that differs everywhere is another machine, with the move-it sentence;
* nothing at load touches the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.licensing import activation, fingerprint, signature
from tests.licence_signing import TEST_PRIVATE_KEY_PEM, TEST_PUBLIC_KEY_B64, signed_cache

#: Captured at import, before any fixture replaces it, so the test compares the shipped key.
COMPILED_PUBLIC_KEY = signature.PUBLIC_KEY_B64


@pytest.fixture(autouse=True)
def _fixed_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite must not read this host's hardware: CI is Linux and has none of it."""
    from tests.licence_signing import FIXED_COMPONENTS

    monkeypatch.setattr(fingerprint, "components", lambda: dict(FIXED_COMPONENTS))


def _production() -> None:
    """Restore the real verification for this test.

    Done inline rather than as a fixture: the suite-wide fixture that stands the certificate aside
    is autouse, and fixture ordering is not something a test should depend on.
    """
    activation._verified = activation._production_verified  # type: ignore[attr-defined]
    activation._verified_problem = activation._production_verified_problem  # type: ignore[attr-defined]
    signature.PUBLIC_KEY_B64 = TEST_PUBLIC_KEY_B64


def _write(tmp_path: Path, record: dict[str, object]) -> Path:
    path = tmp_path / "licence.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_a_signed_record_verifies_and_runs(tmp_path: Path) -> None:
    _production()
    path = _write(tmp_path, signed_cache())

    record, target, problem = activation.load(path)

    assert problem == ""
    assert record is not None
    assert record.tier == "pro"
    assert target == path


def test_one_edited_character_is_refused(tmp_path: Path) -> None:
    _production()
    record = signed_cache()
    record["tier"] = "pro "  # one character added
    path = _write(tmp_path, record)

    loaded, _target, problem = activation.load(path)

    assert loaded is None
    assert problem == activation.FILE_MESSAGES[activation.UNVERIFIED]
    assert "cannot be verified" in problem
    assert "activate the key" in problem.lower()


def test_an_unsigned_record_is_refused_with_reactivation(tmp_path: Path) -> None:
    _production()
    record = signed_cache()
    record.pop("signature")
    path = _write(tmp_path, record)

    loaded, _target, problem = activation.load(path)

    assert loaded is None
    assert problem == activation.FILE_MESSAGES[activation.UNVERIFIED]


def test_one_changed_component_is_a_repair_not_a_new_machine(tmp_path: Path) -> None:
    _production()
    live = fingerprint.components()
    changed = dict(live)
    first = sorted(changed)[0]
    changed[first] = "0" * 32

    record = signed_cache(fingerprint=changed)
    path = _write(tmp_path, record)

    loaded, _target, problem = activation.load(path)

    assert problem == ""
    assert loaded is not None


def test_a_set_that_differs_everywhere_is_another_machine(tmp_path: Path) -> None:
    _production()
    live = fingerprint.components()
    other = dict.fromkeys(live, "f" * 32)
    record = signed_cache(fingerprint=other)
    path = _write(tmp_path, record)

    loaded, _target, problem = activation.load(path)

    assert loaded is None
    assert problem == activation.FILE_MESSAGES[activation.OTHER_MACHINE]
    assert "tancat licence release" in problem


def test_loading_makes_no_network_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("load() must not touch the network")

    monkeypatch.setattr(activation, "_post", _refuse)
    _production()
    path = _write(tmp_path, signed_cache())

    record, _target, problem = activation.load(path)

    assert problem == ""
    assert record is not None


def test_the_compiled_public_key_is_a_valid_p256_point() -> None:
    """The key the product ships must parse, and a signature from another key must not verify both."""
    import base64

    from cryptography.hazmat.primitives.asymmetric import ec

    compiled = COMPILED_PUBLIC_KEY
    point = base64.b64decode(compiled)
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    assert key.key_size == 256

    fields = {
        "key": "k",
        "instance_id": "i",
        "fingerprint": {},
        "tier": "pro",
        "window_end": "2027-01-01",
        "release_date": "2026-01-01",
    }
    other_signature = signature.sign(fields, TEST_PRIVATE_KEY_PEM.encode())
    try:
        signature.PUBLIC_KEY_B64 = compiled
        assert signature.verify(fields, other_signature) is False, (
            "a signature from the test key verified against the compiled public key"
        )
    finally:
        signature.PUBLIC_KEY_B64 = compiled
