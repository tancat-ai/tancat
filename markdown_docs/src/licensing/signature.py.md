---
purpose: >
  The licence certificate: the six facts the relay signs, the algorithm it signs them with,
  and the one function the product uses to check a stored licence before believing it.
lines: ~140
created: "2026-12-11"
updated: "2026-12-11"
---

# `src/licensing/signature.py`

## High-Level Purpose

The stored licence is a file, and a file can be edited. Editing `"tier": "pro"` used to be enough to
claim Pro without paying (t-1737). The relay now signs the facts that decide what a licence is
worth, and this module verifies that signature before any of them is believed.

## What is signed - and what is not

`SIGNED_FIELDS` is the whole contract:

| Field | Why |
|---|---|
| `key` | the licence key the buyer paid for |
| `instance_id` | the activation, so a second machine cannot reuse a certificate |
| `fingerprint` | the machine the licence was issued to |
| `tier` | what the licence is worth |
| `window_end` | the last release date the updates cover |
| `release_date` | the date the certificate's window starts from |

**Nothing that decays is signed**: no `last_checked`, no short expiry. A decaying field would need a
fresh signature to stay valid, which is a phone-home by another name. The product's promise is that
it works offline between updates.

## Algorithm

ECDSA P-256 with SHA-256. The newer curve would be simpler, but the relay runs on Cloudflare
Workers, whose WebCrypto surface documents ECDSA and not the newer one at this runtime version; the
brief allowed the fallback. The product could verify either, so a later move costs only the relay
and `PUBLIC_KEY_B64`.

## Signatures in transit

The Worker's `crypto.subtle.sign` returns the raw 64-byte `r||s` form; `cryptography` expects DER.
`_der()` converts on the way in, and `sign()` emits the raw form, so the two sides are
interchangeable and the relay never hand-rolls ASN.1.

## The keys

| Half | Where |
|---|---|
| private | a Worker secret, `SIGNING_KEY_JWK` (JSON Web Key), in the owner's keeping: never the repository, never the product |
| public | `PUBLIC_KEY_B64` here, base64 of the uncompressed P-256 point, generated 2026-12-11 |

Rotating the key pair invalidates every licence in force, because the public half is compiled in.

## Functions

| Name | Meaning |
|---|---|
| `payload(fields)` | canonical bytes: the six fields, sorted keys, no spaces |
| `verify(fields, signature, public_key_b64="")` | True only for that payload under that key; never raises |
| `sign(fields, private_key_pem)` | used by tests and the relay's own harness, never by the product |
| `_der(raw)` | accepts the Worker's raw signature as well as DER |
