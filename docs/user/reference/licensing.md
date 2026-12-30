---
description: TanCat licensing and tiers - the free limits, how to activate a Pro licence key, and what the paid tiers add to a machine.
---

# Licensing and tiers

TanCat runs unlicensed on the **Free** tier. A licence key raises the limits and
unlocks the paid features. A licence key tells TanCat what your plan allows. It
is not copy protection.

## Tiers

| | Free | Pro |
|---|---|---|
| Core test generation | Yes | Yes |
| Evidence export (CSV / NDJSON / JUnit / HTML) | Yes | Yes |
| Self-healing | Yes | Yes |
| Learning from your runs | Yes | Yes |
| Jira-ready Markdown report | - | Yes |
| Page Object Model mode | - | Yes |
| Multi-site suites | - | Yes |
| Local headless CLI runs | - | Yes |
| Licence | Business Source License 1.1 (source-available) | Commercial licence, one machine per key: a licence key issued with your order |
| Price | Free | $499 per machine |
| Support | - | Email support - direct from the developer |
| Updates | - | All updates released within 12 months of purchase; later updates optional and paid |
| Runs | 5 per 30 days | Unlimited |
| Evidence exports | 3 per 30 days | Unlimited |

**Support.** Support is provided by email at hello@tancat.dev, by the developer who builds TanCat. You get help with installation, licensing, and defects in TanCat. We aim to reply within two working days, Monday to Friday, UK business hours. Support does not include custom development, third-party systems, or on-site work, and we do not offer telephone or out-of-hours support. A contractual service level is available on request.

The sidebar shows a compact account summary. The full counters are shown under **Settings > Account** and in `tancat licence status`, with the runs and exports left and the date the next free slot returns.

Both counters are local. Nothing is sent anywhere. Hitting a limit pauses new runs or exports until a slot returns; it does not switch the product off or lock you out of the core.

![The Account section in Settings: the licence state, the pointer to where the
licence file is kept, the licence key field with its Activate button, and the
usage counters.](../assets/streamlit-license-usage.png)

*The **Settings > Account** section. A 30-day window is rolling, so a free slot
returns when the oldest use leaves it.*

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
carries on: on the version you hold, your runs, evidence exports and the Jira-ready Markdown report stay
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
you; turn it off with `tancat config set update_check off`. No automatic upgrade:
you choose when to install one.

## Activate your licence key

Your key is in your order email.

1. Run:

   ```bash
   tancat licence activate XXXX-XXXX-XXXX-XXXX-XXXX
   ```

   The product sends the key and this machine's name to our licence service, which
   records the activation against your purchase. On success the key and the
   activation are stored on this machine.

2. In the UI, open **Settings > Account**: the licence key field has the same
   result.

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
| The licence service cannot be reached | the product runs on the Free tier until you connect and retry |

A refused activation never removes a licence this machine already holds. For local
headless runs, see [Local headless runs](#local-headless-runs).

## Local headless runs

Activate once on the machine that runs them, then reuse the stored licence:

1. Run `tancat licence activate <KEY>` on that machine.
2. Run `tancat licence status` to print the stored licence path, tier and update window. Keep the licence file private.
3. Optional: if the licence file is kept outside the default app-data folder, set `TANCAT_LICENCE_FILE` to that path before running. `tancat run` and `tancat run-tests` read it, with no relay call, and both require a valid Pro licence.

Activation is once per machine. If the file is missing or the licence is not Pro, the local headless commands refuse with exit code 2 and name the activation command; Free keeps the interactive CLI and the browser UI. `tancat licence status` says how to activate it.

For the local headless commands and licence-file setup, see
[CLI and headless](../guides/cli-and-ci.md).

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

The refund policy, including the 30-day full-refund request window, is in
the [terms of use](https://tancat.dev/terms.html). Creem, our merchant of
record (https://creem.io), handles the payment and refund under its own terms;
the money returns by the original payment method, and how long it takes to
appear is set by Creem and your bank.

A refunded licence key is disabled in the store.

## Next

- [Evidence and reports](../guides/evidence.md)
- [Back to the docs home](../index.md)
