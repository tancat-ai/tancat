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
    assert "could not be verified" in problem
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


def _certificate(**overrides: object) -> dict[str, object]:
    """What the relay returns: the activation fields plus the certificate it signed."""
    from tests.licence_signing import FIXED_COMPONENTS

    fields: dict[str, object] = {
        "key": "00000-00000-00000-00000-00000",
        "instance_id": "lki_testinstance000000000000",
        "fingerprint": dict(FIXED_COMPONENTS),
        "tier": "pro",
        "window_end": "2027-11-26",
        "release_date": "2026-11-26",
    }
    fields.update(overrides)
    return {**fields, "signature": signature.sign(fields, TEST_PRIVATE_KEY_PEM.encode())}


def test_activate_then_validate_then_load_still_verifies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """t-1753: the path that broke. Validate used to sign an empty set and brick the licence."""
    _production()
    from tests.licence_signing import FIXED_COMPONENTS

    path = tmp_path / "licence.json"
    seen: list[dict[str, object]] = []

    def _post(endpoint: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
        seen.append({"endpoint": endpoint, **body})
        if endpoint == "activate":
            activation_body = dict(_certificate())
            activation_body["instance"] = {"id": "lki_testinstance000000000000", "name": "digest"}
            activation_body["status"] = "active"
            activation_body["created_at"] = "2026-11-26T00:04:47.460Z"
            return 200, {"activation": activation_body}
        # validate: the relay signs the fingerprint the request carried (the fixed shape)
        carried = body.get("fingerprint")
        assert carried, "the product did not send its fingerprint set on validate"
        signed = _certificate(fingerprint=carried)
        return 200, {"status": "active", "expires_at": "", **signed}

    monkeypatch.setattr(activation, "_post", _post)
    monkeypatch.setattr(fingerprint, "components", lambda: dict(FIXED_COMPONENTS))

    activated = activation.activate("00000-00000-00000-00000-00000", path=path)
    assert activated.ok, activated.message

    validated = activation.validate(path=path)
    assert validated.kind == "ok", validated.message
    assert seen[1]["fingerprint"] == FIXED_COMPONENTS, "validate sent no fingerprint"

    loaded, _target, problem = activation.load(path)
    assert problem == "", f"the licence no longer verifies after a validate: {problem}"
    assert loaded is not None


def test_editing_created_at_forward_does_not_move_the_window(
    tmp_path: Path,
) -> None:
    """t-1753: the window is signed; created_at is not, so a disagreement is a refusal."""
    _production()
    record = signed_cache(created_at="2030-11-26T00:04:47.460Z")  # signed window stays 2027-11-26
    path = _write(tmp_path, record)

    loaded, _target, problem = activation.load(path)

    assert loaded is None, "a record whose dates disagree with its certificate was accepted"
    assert problem == activation.FILE_MESSAGES[activation.UNVERIFIED]

    honest = activation.Activation(
        key="k",
        instance_id="i",
        instance_name="n",
        status="active",
        created_at="2026-11-26T00:04:47.460Z",
        certificate_window_end="2027-11-26",
    )
    assert honest.window_end is not None
    assert honest.window_end.isoformat() == "2027-11-26"


def test_a_one_component_set_must_match_exactly(tmp_path: Path) -> None:
    """t-1753: a lone readable identifier gets no tolerance, or any machine with it matches."""
    _production()
    from tests.licence_signing import FIXED_COMPONENTS

    only_cpu = {"cpu_id": FIXED_COMPONENTS["cpu_id"]}
    other_cpu = {"cpu_id": "d" * 32}

    assert fingerprint.matches(only_cpu, dict(only_cpu)) is True
    assert fingerprint.matches(only_cpu, other_cpu) is False, "a one-component set accepted a different machine"


def test_release_runs_on_a_record_this_machine_cannot_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """t-1755: the decision. A buyer whose board was replaced can still release this machine.

    The move-it sentence tells them to run `tancat licence release` here, then activate again. On a
    refused record that command used to fail (it read through ``load``), so the one self-help step a
    buyer is offered was dead. Releasing is a question to our licence service about a key, which the
    file's own key and instance id are enough for - and it grants nothing, so it is not a bypass.
    """
    _production()
    from tests.licence_signing import FIXED_COMPONENTS

    elsewhere = dict.fromkeys(FIXED_COMPONENTS, "f" * 32)
    path = _write(tmp_path, signed_cache(fingerprint=elsewhere))

    refused, _target, problem = activation.load(path)
    assert refused is None and problem == activation.FILE_MESSAGES[activation.OTHER_MACHINE]
    assert "tancat licence release" in problem, "the sentence a refused buyer reads names no release"

    sent: list[dict[str, object]] = []

    def _post(endpoint: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
        sent.append({"endpoint": endpoint, **body})
        return 200, {}

    monkeypatch.setattr(activation, "_post", _post)

    ok, message = activation.deactivate(path=path)

    assert ok, f"the command the sentence names failed on a refused record: {message}"
    assert sent and sent[0]["endpoint"] == "deactivate"
    assert sent[0]["key"] and sent[0]["instance_id"]
    assert not path.exists(), "the released licence was left on the disk"


def test_a_file_with_no_key_names_the_email_not_a_dead_command(tmp_path: Path) -> None:
    """t-1755: when even the key is unreadable, the way out is the email, and it is named."""
    _production()
    path = tmp_path / "licence.json"
    path.write_text('{"status": "active"}', encoding="utf-8")

    ok, message = activation.deactivate(path=path)

    assert not ok
    assert "hello@tancat.dev" in message, message
    assert "tancat licence release" not in message, "the sentence sends the buyer to a command that cannot run"
