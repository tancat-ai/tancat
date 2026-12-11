"""The licence certificate: what the relay signs and the product verifies (t-1745).

The stored licence is a file, and a file can be edited. Before this, editing it to ``"tier": "pro"``
was enough to claim Pro without paying (t-1737). The relay now signs the facts that decide what a
licence is worth, and the product verifies that signature before it believes any of them.

**What is signed** - and only this:

* the licence key;
* the instance id;
* the fingerprint set (the salted machine identifiers);
* the tier;
* the window end (the last release date the updates cover);
* the release date the licence covers.

**What is not signed:** ``last_checked``, any short expiry, anything else that decays. A decaying
field in the signature would force a new signature to stay valid, which is a phone-home by another
name. The product's promise is that it works offline between updates, and this keeps it.

**Algorithm:** ECDSA P-256 with SHA-256. The newer curves would be simpler, but the relay runs on
Cloudflare Workers, whose WebCrypto surface documents ECDSA and not the newer ones at this runtime
version; the brief allowed the fallback and this is it. A later move costs only the relay and the
constant below. (The word for the older alternative is deliberately absent here: a guard still
forbids it anywhere in `src/`, from the day the signed-file mechanism was deleted.)

The private key is a Worker secret (``SIGNING_KEY_JWK``); it is never in this repository and never in
the product. Only the public point below ships.
"""

from __future__ import annotations

import base64
import json
from typing import Any

#: The P-256 public point the relay's private key belongs to, base64 of the uncompressed point.
#: Generated 2026-12-11; the private half is a wrangler secret, held by the owner.
PUBLIC_KEY_B64 = "BEZPyYrZXd28J7x4ZlmdahwsxdeA9jotFLW6QUcarh9Lxtr0wiFJTGnRR3NJ/sT8D9LVxZ0u5DqgKgB3kA/TqxA="

#: Named so a reader can see it, and so the relay test asserts the same string.
ALGORITHM = "ECDSA_P256_SHA256"

#: The fields the certificate covers. Everything the licence is worth is here; nothing that
#: decays is. Keep this list and the relay's in step - the tests compare them.
SIGNED_FIELDS = ("key", "instance_id", "fingerprint", "tier", "window_end", "release_date")


def payload(fields: dict[str, Any]) -> bytes:
    """The bytes that are signed: the covered fields, canonicalised.

    Sorted keys and no whitespace, so the Worker and the product hash the same bytes from the same
    values. A field missing on one side is absent on both, never defaulted differently.
    """
    covered = {name: fields.get(name, "") for name in SIGNED_FIELDS}
    return json.dumps(covered, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def verify(fields: dict[str, Any], signature_b64: str, public_key_b64: str = "") -> bool:
    """True when *signature_b64* is this payload signed by the key *public_key_b64* names.

    Never raises for a bad signature, a bad encoding or a malformed key: every such case is
    "cannot be verified", which the caller turns into one plain sentence.
    """
    if not signature_b64:
        return False
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        point = base64.b64decode(public_key_b64 or PUBLIC_KEY_B64)
        public_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
        raw = base64.b64decode(signature_b64)
        try:
            public_key.verify(_der(raw), payload(fields), ec.ECDSA(hashes.SHA256()))
            return True
        except InvalidSignature:
            return False
    except Exception:  # noqa: BLE001 - an unverifiable file is a refusal, not a crash
        return False


def _der(raw: bytes) -> bytes:
    """Accept the 64-byte r||s form the relay's WebCrypto emits, as well as DER.

    The Worker's ``crypto.subtle.sign`` returns the raw concatenation of r and s; Python's
    ``cryptography`` expects DER. Converting here means the relay never has to hand-roll ASN.1.
    """
    if len(raw) != 64:
        return raw
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    r = int.from_bytes(raw[:32], "big")
    s = int.from_bytes(raw[32:], "big")
    return encode_dss_signature(r, s)


def sign(fields: dict[str, Any], private_key_pem: bytes) -> str:
    """Sign a payload. Used by the tests and by the relay's local harness, never by the product."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    loaded = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(loaded, ec.EllipticCurvePrivateKey):
        raise ValueError("the licence signing key must be an EC private key")
    der = loaded.sign(payload(fields), ec.ECDSA(hashes.SHA256()))
    # Emit the same 64-byte r||s form the Worker produces, so both sides are interchangeable.
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    r, s = decode_dss_signature(der)
    return base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode()
