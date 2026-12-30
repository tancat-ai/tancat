---
description: TanCat support - run tancat doctor first, what to send, what not to send, reply times, troubleshooting, refunds and security reporting.
---

# Support

This page explains how to get help with TanCat and what information makes a
report quick to reproduce.

## Run tancat doctor first

Before you write, run:

```bash
tancat doctor
```

It checks uv, Python, the browser, the model endpoint, the licence, the workspace
and the UI port. Each line is `OK` or `FAIL`; when a line is `FAIL`, the fix is
printed below it. Copy the text of the whole output, not a screenshot.

## What to send

Include as much of this as applies to your problem:

- The output of `tancat --version`.
- Your operating system and install method: `TanCat-Setup.exe` on Windows,
  `uv tool install --python 3.14 "tancat[pdf,ocr]"`, or a source clone. Also name your model provider and
  model, without any API key.
- The story or criteria you used and the target URL. A redacted story on a demo
  or staging page is fine.
- What happened and what you expected to happen.
- If a run failed, the failing test name and the run id. The run id is the folder
  name under `Documents\TanCat\runs\` on Windows (`~/TanCat/runs/` elsewhere).
- The text of `tancat doctor` output.
- Optional: one redacted evidence file or screenshot for the failing step. For
  a self-heal problem, `adaptation.json` is useful too. A full package is a last
  resort; if we need one, we will ask for one failing test and explain how to
  redact it.

Please do not send your licence key, `licence.json`, `.env`, API keys, passwords or
customer data.

## Who to contact and when to expect a reply

- **Pro:** email [hello@tancat.dev](mailto:hello@tancat.dev). We aim to reply within
  two working days, Monday to Friday, UK business hours. We do not offer telephone
  or out-of-hours support. A contractual service level is available on request.
- **Free:** use these docs and the public GitHub issues for bug reports and feature
  requests. Email support is a Pro feature, so we do not promise an email reply on
  the Free tier.
- **GitHub issues:** open a [bug report or feature request](https://github.com/tancat-ai/tancat/issues/new/choose).
  GitHub issues are public; do not include keys, passwords or customer data.

## Troubleshooting

- **Start here:** run `tancat doctor` and read the fix below any `FAIL` line, as
  described in [Run tancat doctor first](#run-tancat-doctor-first).
- **Model unreachable:** check the endpoint with **Check My LLM** in the UI or `tancat check-llm` in the CLI.
  The check names the part that failed - unreachable, invalid key, missing model or
  an empty response. See
  [Check the endpoint before you write a story](../getting-started/configure-llm.md#check-the-endpoint-before-you-write-a-story).
- **Licence service cannot be reached during activation:** TanCat stays on the
  Free tier until you connect and retry. See
  [If activation fails](../reference/licensing.md#if-activation-fails).
- **Licence service cannot be reached during an update check:** the upgrade goes
  ahead on the licence stored on this machine. See
  [When the licence is checked](../reference/licensing.md#when-the-licence-is-checked).
- **Installer stopped:** read the message on screen, then see
  [Install](../getting-started/install.md) for requirements and the Windows setup
  path. If it still fails, send the message and your `tancat doctor` output.
- **Where run files are:** a run is `Documents\TanCat\runs\<run-id>\` on Windows
  (`~/TanCat/runs/<run-id>/` elsewhere). See
  [Where TanCat saves files](../getting-started/install.md#where-tancat-saves-files)
  and [Where the files land](evidence.md#where-the-files-land).

## Refunds

Refunds follow the [terms of use](https://tancat.dev/terms.html). To ask for a
refund, email [hello@tancat.dev](mailto:hello@tancat.dev) with the order email
address, purchase date and what went wrong - see
[Refunds](../reference/licensing.md#refunds).

## Security

For a security vulnerability, do not open a public issue. Use GitHub private
vulnerability reporting or email [hello@tancat.dev](mailto:hello@tancat.dev), as
described in the [security policy](https://github.com/tancat-ai/tancat/blob/main/SECURITY.md).

## Next

- [CLI and headless](cli-and-ci.md)
- [Licensing and tiers](../reference/licensing.md)
- [Install](../getting-started/install.md)
- [Configure your LLM](../getting-started/configure-llm.md)
