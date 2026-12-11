"""A test-only signing key for the licence tests (t-1745).

The product verifies against the public half the relay's real private key belongs to. Tests cannot
hold that private key, so the suite generates its own pair once, signs the caches it writes, and
points the verifier at the matching public half. The real key's public half is still asserted to be
well formed in ``tests/test_licence_signature.py``; only the *verification logic* is exercised with
this pair.
"""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src.licensing import signature

# Generated once per test run, never committed: a private key in a repository trips the secret
# scan, and a per-run pair tests exactly the same thing.
_private_key = ec.generate_private_key(ec.SECP256R1())
TEST_PRIVATE_KEY_PEM = _private_key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
TEST_PUBLIC_KEY_B64 = base64.b64encode(
    _private_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
).decode()


def use_test_key() -> None:
    """Point the verifier at the test key (the caller restores it)."""
    signature.PUBLIC_KEY_B64 = TEST_PUBLIC_KEY_B64


#: A fixed component set for tests, so the suite proves the logic without reading the host's
#: hardware (CI is Linux, where the Windows readers return nothing).
FIXED_COMPONENTS = {
    "machine_guid": "a" * 32,
    "board_uuid": "b" * 32,
    "cpu_id": "c" * 32,
}


def signed_cache(**overrides: object) -> dict[str, object]:
    """A cache the verifier accepts: the fixed fingerprint and a real signature."""

    record: dict[str, object] = {
        "key": "00000-00000-00000-00000-00000",
        "instance_id": "lki_testinstance000000000000",
        "instance_name": "acme-laptop",
        "status": "active",
        "created_at": "2026-11-26T00:04:47.460Z",
        "expires_at": "",
        "activation_limit": 1,
        "last_checked": "2026-11-26T00:04:47.460Z",
        "tier": "pro",
        "fingerprint": dict(FIXED_COMPONENTS),
        "release_date": "2026-11-26",
        "certificate_window_end": "2027-11-26",
    }
    record.update(overrides)
    fields = {
        "key": record["key"],
        "instance_id": record["instance_id"],
        "fingerprint": record["fingerprint"],
        "tier": record["tier"],
        "window_end": record["certificate_window_end"],
        "release_date": record["release_date"],
    }
    record["signature"] = signature.sign(fields, TEST_PRIVATE_KEY_PEM.encode())
    return record
