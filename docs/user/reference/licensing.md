---
description: TanCat licensing and tiers - the free limits, how to activate a Pro licence key, and what the paid tiers add to a machine.
---

# Licensing and tiers

TanCat runs unlicensed on the **Free** tier. A licence key raises the limits and
unlocks the paid features. A licence is an entitlement marker, not DRM - it
tells the app what the licence allows.

## Tiers

| | Free | Pro |
|---|---|---|
| Core test generation | Yes | Yes |
| Evidence export (CSV / NDJSON / JUnit / HTML) | Yes | Yes |
| Self-healing | Yes | Yes |
| RAG / flow-memory learning | Yes | Yes |
| Jira report export | - | Yes |
| Page Object Model mode | - | Yes |
| Multi-site suites | - | Yes |
| CI / headless runs | - | Yes |
| Licence | Business Source License 1.1 (source-available) | Commercial licence, one machine per key: a licence key issued with your order |
| Price | Free | $499 per machine |
| Support | - | Email support - direct from the developer |
| Updates | - | All updates released within 12 months of purchase; later updates optional and paid |
| Runs | 5 per 30 days | Unlimited |
| Evidence exports | 3 per 30 days | Unlimited |

**Support.** Support is provided by email at hello@tancat.dev, by the developer who builds TanCat. You get help with installation, licensing, and defects in TanCat. We aim to reply within two working days, Monday to Friday, UK business hours. Support does not include custom development, third-party systems, or on-site work, and we do not offer telephone or out-of-hours support. A contractual service level is available on request.

The two counters are shown live in the UI sidebar and in `tancat licence status`, with the runs and exports left and the date the next free slot returns.

Both counters are local. Nothing is sent anywhere. Hitting a limit pauses new runs or exports until a slot returns; it does not switch the product off or lock you out of the core.

![The License & Usage panel in the sidebar: the current tier, the runs and
evidence exports left, and the date the next free slot returns.](../assets/streamlit-license-usage.png)

*The License & Usage panel. A 30-day window is rolling, so the date shown is when
the oldest use leaves it and the first slot comes back.*

## Updates

A licence is **perpetual for the version you receive**. It does not expire.

It includes all updates released within 12 months of purchase. Updates released
after that are not included and can be bought separately if you want them.

**Nothing renews automatically.** You will not be charged again unless you choose
to buy. Security fixes and bug fixes for the version you hold are provided at no
charge.

A version released **after** your year of updates has ended will not start. It asks
you to buy the update or reinstall the version you own, and names the date of the
version it is comparing, so the reason is not a guess. What you already paid for
carries on: on the version you hold, your runs, evidence exports and Jira export stay
as they were. The year of updates buys new versions, not the features you already
have.

The software is licensed under the **Business Source License 1.1**: free to read,
modify and use, including production use for any internal purpose, and it
converts to Apache-2.0 four years after each version's release.

Updates are released as installable Python packages on the
[releases page](https://github.com/tancat-ai/tancat/releases), and you upgrade the
way you upgrade any Python tool. You choose when to install one.

TanCat calls our licence service at two moments in a licence's life and at no
others: when you activate your key, and when you install a new version. Between
those moments it works offline and makes no licensing call. It also makes a
version check at most once a day if you leave it on, which carries nothing about
you and that settings turns off. No automatic upgrade: you choose when to install
one.

## Activate your licence key

Your key is in your order email.

1. Run:

   ```bash
   tancat licence activate XXXX-XXXX-XXXX-XXXX-XXXX
   ```

   The product sends the key and this machine's name to our licence service, which
   records the activation against your purchase. On success the key and the
   activation are stored on this machine.

2. In the UI, the sidebar's **License & Usage** panel has the same field and the
   same result.

3. Confirm it:

   ```bash
   tancat licence status
   ```

   It prints the instance, the activation date, the tier and when the update window
   ends.

One key covers one machine. The store sets the activation limit (one machine today).

To move TanCat to a new machine, release the licence on the old machine first:
`tancat licence release`.

### If activation fails

Each answer is one sentence, and none of them asks you to pay again:

| What happened | What you see |
|---|---|
| The key is on its maximum number of machines | release it on the other machine, or email support |
| The key is not recognised | check it against your order email; nothing on this machine changed |
| The machine was already released from this key | enter the key again to activate it here |
| The licence service cannot be reached | the product runs on the free tier until you connect and retry |

A refused activation never removes a licence this machine already holds. For CI,
see [CI and headless runs](#ci-and-headless-runs).

## CI and headless runs

Activate once, then reuse the stored licence:

1. Run `tancat licence activate <KEY>` on a machine you control.
2. Copy the licence file. `tancat licence status` prints its path.
3. Set `TANCAT_LICENCE_FILE` to that path in CI. Every run and `tancat run` reads it, with no relay call.

Do not activate the same key in each build: activation is once per machine, and a build is a new machine. If the file is missing, the product runs on the Free tier, and `tancat licence status` says how to activate it.

## When the licence is checked

Two moments only:

- **Activation.** The key is checked with the store and stored here.
- **Update.** When you install a new version, the key is checked again. If the store
  reports it as revoked or expired, the upgrade is refused and the version you are
  running keeps working. If the check cannot be made, the upgrade goes ahead on the
  licence stored here.

Everything else - startup, runs, premium features - reads the stored licence. A key
the store disables is therefore noticed at your next update, not before. That is the
accepted trade for a product that works offline.

## Refunds

To ask for a refund, email hello@tancat.dev with:

- the email address used for the order, or the first and last groups of the
  licence key;
- the purchase date;
- what went wrong.

The refund policy is in the [terms of use](https://tancat.dev/terms.html): a
full refund on request within 30 days of purchase, and after that at our
discretion and where the law requires one. Creem, our merchant of record
(https://creem.io), handles the payment and refund under its own terms; the
money returns by the original payment method, and how long it takes to appear is
set by Creem and your bank.

After a refund, the store refuses the key at your next update check. `tancat
update` prints the store's message and refuses the upgrade; the version you
already have installed keeps running on this machine.

## Next

- [Evidence and reports](../guides/evidence.md)
- [Back to the docs home](../index.md)
