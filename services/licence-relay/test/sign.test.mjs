// t-1745: the relay signs a certificate, and this proves it without deploying anything.
//
// The Worker cannot be run as-is outside Cloudflare, but its pure helpers are exported for this
// harness (`__stable`, `__windowEnd`, `__certificate`). Node's WebCrypto is the same API the
// Worker uses, so the signing path is exercised for real here: a P-256 key is generated, the
// certificate is signed, and the signature is verified with the public half.

import { test } from "node:test";
import assert from "node:assert/strict";
import { webcrypto } from "node:crypto";

import { __stable, __windowEnd, __certificate, __digestOf, __normaliseFingerprint } from "../src/index.js";

if (!globalThis.crypto) {
  globalThis.crypto = webcrypto;
}

function base64(bytes) {
  return Buffer.from(bytes).toString("base64");
}

function fromBase64(text) {
  return new Uint8Array(Buffer.from(text, "base64"));
}

async function keyPairJwk() {
  const pair = await crypto.subtle.generateKey(
    { name: "ECDSA", namedCurve: "P-256" },
    true,
    ["sign", "verify"],
  );
  return {
    privateJwk: await crypto.subtle.exportKey("jwk", pair.privateKey),
    publicKey: pair.publicKey,
  };
}

test("stable() sorts keys at every depth and adds no spaces", () => {
  assert.equal(
    __stable({ b: 1, a: { d: 2, c: [3, { f: 4, e: 5 }] } }),
    '{"a":{"c":[3,{"e":5,"f":4}],"d":2},"b":1}',
  );
});

test("the window end is twelve months after the purchase date", () => {
  assert.equal(__windowEnd("2026-11-26T00:04:47.460Z"), "2027-11-26");
  assert.equal(__windowEnd("not a date"), "");
});

test("a certificate signs over exactly the six facts, and verifies", async () => {
  const { privateJwk, publicKey } = await keyPairJwk();
  const env = { SIGNING_KEY_JWK: JSON.stringify(privateJwk) };

  const signed = await __certificate(env, {
    key: "00000-00000-00000-00000-00000",
    instanceId: "lki_testinstance",
    fingerprint: { cpu_id: "aaa", machine_guid: "bbb" },
    tier: "pro",
    createdAt: "2026-11-26T00:04:47.460Z",
  });

  assert.ok(signed, "no certificate was produced");
  assert.deepEqual(Object.keys(signed).sort(), [
    "fingerprint",
    "instance_id",
    "key",
    "release_date",
    "signature",
    "tier",
    "window_end",
  ]);
  assert.equal(signed.window_end, "2027-11-26");
  assert.equal(signed.tier, "pro");

  const fields = {
    key: signed.key,
    instance_id: signed.instance_id,
    fingerprint: signed.fingerprint,
    tier: signed.tier,
    window_end: signed.window_end,
    release_date: signed.release_date,
  };
  const verified = await crypto.subtle.verify(
    { name: "ECDSA", hash: "SHA-256" },
    publicKey,
    fromBase64(signed.signature),
    new TextEncoder().encode(__stable(fields)),
  );
  assert.equal(verified, true, "the signature did not verify against the public half");
});

test("an edited field no longer verifies, and one character is enough", async () => {
  const { privateJwk, publicKey } = await keyPairJwk();
  const signed = await __certificate(
    { SIGNING_KEY_JWK: JSON.stringify(privateJwk) },
    {
      key: "k",
      instanceId: "i",
      fingerprint: { cpu_id: "aaa" },
      tier: "pro",
      createdAt: "2026-11-26T00:04:47.460Z",
    },
  );

  const edited = { ...signed, tier: "pro " };
  const fields = {
    key: edited.key,
    instance_id: edited.instance_id,
    fingerprint: edited.fingerprint,
    tier: edited.tier,
    window_end: edited.window_end,
    release_date: edited.release_date,
  };
  const verified = await crypto.subtle.verify(
    { name: "ECDSA", hash: "SHA-256" },
    publicKey,
    fromBase64(edited.signature),
    new TextEncoder().encode(__stable(fields)),
  );
  assert.equal(verified, false);
});

test("no key configured means no certificate, rather than an unsigned one", async () => {
  const signed = await __certificate({}, {
    key: "k",
    instanceId: "i",
    fingerprint: {},
    tier: "pro",
    createdAt: "2026-11-26T00:04:47.460Z",
  });
  assert.equal(signed, null);
});

test("the base64 helper round-trips the signature bytes", () => {
  const bytes = new Uint8Array([0, 1, 2, 250, 255]);
  assert.deepEqual(Array.from(fromBase64(base64(bytes))), [0, 1, 2, 250, 255]);
});

test("the digest matches src/licensing/fingerprint.py for the same set", async () => {
  // Python: sha256("tancat-machine-identity-v1:" + "cpu_id=a|machine_guid=b")[:32].
  // The constant below is that value, so a change to either side fails here.
  const digest = await __digestOf({ machine_guid: "b", cpu_id: "a" });
  // Pinned from `python -c "from src.licensing import fingerprint; print(fingerprint.digest(...))"`.
  assert.equal(digest, "2b4ef2872fac6e8a0434c63314a642fc");
  assert.equal(digest, await __digestOf({ cpu_id: "a", machine_guid: "b" }), "order must not matter");
  assert.equal(await __digestOf({}), "", "an empty set has no digest");
});

test("a certificate is never issued over an empty fingerprint set", async () => {
  const { privateJwk } = await keyPairJwk();
  const signed = await __certificate(
    { SIGNING_KEY_JWK: JSON.stringify(privateJwk) },
    { key: "k", instanceId: "i", fingerprint: {}, tier: "pro", createdAt: "2026-11-26T00:04:47.460Z" },
  );
  assert.equal(signed, null, "an empty set must not be signed");
});

test("only non-empty strings are components", () => {
  assert.deepEqual(__normaliseFingerprint({ a: "x", b: "", c: 3, d: null }), { a: "x" });
  assert.deepEqual(__normaliseFingerprint(null), {});
});
