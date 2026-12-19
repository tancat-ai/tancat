# Licence Operations

**Created:** 2026-09-06 as signing-key operations; rewritten 2026-11-26 for licence keys.
**Owner:** Cat Tan Operations Ltd (company number 17576111)
**Scope:** the secret that makes licensing work, and the two moments the product uses it.
Code: `src/licensing/activation.py` (the product side), `services/licence-relay/` (the
relay), `src/licensing/tiers.py` (the tier table).

---

## 1. What exists today

- **A key the store issues with the order.** The store's licence-key feature creates one key
  per purchase, with an activation limit (1) and no expiry. The buyer sees it on the
  confirmation page, in the receipt and in the customer portal.
- **One activation, at the prompt.** The buyer runs `tancat licence activate <KEY>` (or
  uses the sidebar field). The product sends the key and an instance name to our relay;
  the relay holds the store's **merchant API key** and answers. The product never holds
  the merchant key and never addresses the store directly.
- **One check, at update.** When a new version is installed, the product asks the relay
  to validate the stored key and instance. A revoked or expired key refuses the upgrade;
  an unreachable relay lets it proceed on the cached licence.
- **Nothing in between.** Startup, runs and premium features read
  `%LOCALAPPDATA%\TanCat/licence.json` (or `TANCAT_LICENCE_FILE`). There is no periodic check.
- **A signed licence file, one signer and one public key.** Since 2026-12-11 (t-1745,
  t-1753) the relay signs the stored licence with ECDSA P-256 / SHA-256 using the Worker
  secret `SIGNING_KEY_JWK`; the public half is compiled into `src/licensing/signature.py`
  as `PUBLIC_KEY_B64`. The older Ed25519 signed-file mechanism was deleted on 2026-11-26;
  `scripts/maintenance/issue_licence.py` and `signed_file.py` are gone. An unsigned or
  edited record is refused with the reactivation sentence below.

## 1a. The store's error codes, as observed

Read this, not the reference page's table: the store does not use the statuses its
docs imply. Observed on the live test API on **2026-11-26**:

| What happened | Status | Body |
|---|---|---|
| the single activation was already used | **400** (not 403) | `{"status":400,"error":"Bad Request","message":"Activation limit reached"}` |
| the instance was already released | **400** (not 409) | `{"status":400,"error":"Bad Request","message":"License key instnace is already deactivated"}` - their spelling |

The relay therefore classifies on the **message** as well as the status, and answers
`{"error": code}` only, never the store's text. The recorded bodies are replayed
through the Worker by `tests/test_licence_relay_contract.py`
(`tests/fixtures/relay/store-error-bodies.json`), so a change in their wording shows
up as a failing test rather than as a wrong sentence to a buyer.

## 2. The one secret

The **merchant API key** is the whole security boundary. It lives:

- in the store's dashboard, under Settings -> API;
- in the relay only, as a Cloudflare secret (`npx wrangler secret put API_KEY`);
- on this machine as a backup in the password manager, never in the repository.

It is **not** in the product, not in a config file, not in CI and not in a wheel.

### 2a. Which local key file is the one in the Worker (2026-11-28)

The Worker's secret holds the key that came from
`~/.clowder/secrets/creem-live-test-key.txt`. It does **not** hold the key
in `creem-test-api-key.txt`: the test store rejects that file's key with `401
{"error":"Unauthorized","message":["Invalid API Key"]}`, which is the store's answer
for a key it knows nothing about - not the "API Key is missing" answer, so the header
arrived and the value was judged wrong.

This is **test mode**: the deployed store base is the test host, the key in use carries
the store's test prefix, and the test host accepts it. The live merchant key is not
deployed and was not used.

**The file names are wrong, and that is the trap.** The file named "test" holds a key
the store refuses; the file named "live-test" holds the working test key. Neither name
was changed here - whether to rename or archive them is the owner's decision, and it is
recorded as defect **d-0178**. Until that decision is made: check which key the store
accepts, do not trust the file name, and keep using the one above.

No key value appears in this document, the repository, or any report. If you suspect the
wrong key is deployed, the symptom is every activation answering `upstream_error` rather
than `not_recognised`; `python scripts/check_relay_reachable.py` says so directly.

### The licence certificate (2026-12-11, t-1745)

The stored licence is a file, so it is signed and bound to the machine:

- **signed**: the relay signs the key, the instance id, the machine fingerprint, the tier, the window
  end and the licence's release date, with ECDSA P-256. Nothing that decays is signed - no
  `last_checked`, no short expiry - because a decaying field would need a fresh signature to stay
  valid, which is a phone-home by another name.
- **the tolerance is bounded**: one changed component is tolerated only while at least two are compared. A machine where a single identifier reads must match it exactly, and a machine where none reads is refused rather than accepted - both are fail-closed (t-1753).
- **bound**: at activation the product reads the Windows `MachineGuid`, the board UUID and the CPU
  identifier, hashes each with a shipped salt, and sends the set. The relay digests the set into the
  instance name it gives the store, so a second machine is refused by the store's activation limit
  and the store's list names the machine. `load()` compares the stored set with the live one and
  tolerates one changed component (a new disk, a new dock), so a repair is not a new machine.
- **refused, plainly**: an edited or unsigned file says the file cannot be verified and to activate
  again; a set that does not match says the licence belongs to another machine and to run
  `tancat licence release` there. Neither case crashes, and neither falls silently to free.
- **existing licences**: a record without a signature is refused with the reactivation sentence. There
  is no grandfathering, including for our own test key.

Set the key once per environment: `npx wrangler secret put SIGNING_KEY_JWK` (paste the JWK). Rotating
it invalidates every licence in force, because the public half is compiled into the product - so a
rotation ships with a release, and the old key must stay available for licences issued under it.

Rotate the merchant key: create a new key in the store, `wrangler secret put API_KEY`, deploy, then
revoke the old one. A rotation needs no product release, because the product never had
the key.

If the key leaks, an attacker can activate and deactivate keys. They cannot change what
a deployment already holds, because the product reads its own cache between updates.

## 3. The relay

`services/licence-relay` (Cloudflare Worker). Three endpoints - `activate`, `validate`,
`deactivate` - each a thin, named translation of the store's answer into our codes. The
README holds the deploy steps and the smoke test.

Why it exists: the store's licence API needs the merchant key, and a key in a shipped
package is a key in every customer's hands.

### 3a. Where it is, and what it talks to (2026-11-28, live since 2026-12-03)

| | |
|---|---|
| Address | `https://tancat-licence-relay.licence-relay.workers.dev` |
| Shipped default | `src/licensing/activation.py` `DEFAULT_RELAY_URL` - the address above; `AITEST_LICENCE_RELAY_URL` overrides it |
| Store base | `https://api.creem.io` (the **live** store, since 2026-12-03), in `services/licence-relay/wrangler.toml` |
| Merchant key | a Cloudflare secret on the Worker; the **live** key, set 2026-12-03 |
| Signing key | `SIGNING_KEY_JWK` on the Worker: an ECDSA P-256 private key as a JWK. It signs the licence certificate (t-1745); its public half is `src/licensing/signature.py`. Never in the repository, never in the product. |
| Proved | `POST /activate` with an invalid key answers `404 {"error":"not_recognised"}` against the live store (3 December 2026); `GET /` answers 405 `method_not_allowed`, `POST /unknown` answers 404 `not_found` |

**Why the default had to change:** it was `https://licence.tancat.dev`, a host that does
not resolve, and every licence test passed anyway - each test replaces the address with a
stub, so nothing ever asked the real one. A shipped default is only checked by something
that talks to it, so the release workflow now runs
`python scripts/check_relay_reachable.py`: it imports the shipped default, sends one
activation with a deliberately invalid key, and refuses the release unless our relay
refuses that key. The test suite stays offline; the release gate is the one place a
network exists.

## 4. A buyer's two moments

| Moment | What is sent | What happens on failure |
|---|---|---|
| Activation | key + instance name | one sentence naming the reason; the cache is untouched; the product stays on the free tier |
| Update | key + instance id | revoked/expired/unknown refuses the upgrade and names the version that keeps working; no answer proceeds on the cached licence |

## 5. Moving a machine

`tancat licence release` asks the relay to free the instance, then deletes the cache. A
failed *activation* never deletes a working cache; a release deletes it whichever way the
relay answers, because a buyer moving machines must not be stuck.

## 6. The accepted trade, stated plainly

There is no periodic check. A key the store disables today is noticed at the buyer's next
update, not before. That is the price of a product that works offline, and the buyer
documents say so.

## 7. What this does not protect against

- A fork of the source can delete the check or write its own cache file. This is
  entitlement marking, not DRM.
- A buyer with the store's activation limit raised can activate on more machines.
- Anyone holding the merchant key can activate anything. That is why it is a secret and
  not a constant.
