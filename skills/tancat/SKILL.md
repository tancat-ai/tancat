---
name: tancat
description: Use when an AI coding agent needs to drive TanCat - install it, generate tests headlessly, run a generated package, or check licensing and model setup.
---

# Drive TanCat from a coding agent

TanCat turns a user story into executable Playwright pytest tests with the LLM endpoint you configure. Use local commands only. GitHub Action and CI pipeline integration are not part of v1.0.0.

## Steps

1. Check the install.
   - Use Python 3.14 and `uv`.
   - Run `tancat --version`.
   - If `tancat` is missing, run `uv tool install --python 3.14 "tancat[pdf,ocr]"`.
   - If Chromium is missing, run `tancat install-browser`.
   - Run `tancat doctor`. Fix each `FAIL` line with the fix it prints.

2. Check the model endpoint.
   - Run `tancat check-llm`.
   - Point TanCat at a local or cloud endpoint with the provider options or `.env`.
   - See https://tancat.dev/docs/getting-started/configure-llm/ for providers and settings.

3. Check the licence before a headless command.
   - Free includes the browser UI and the interactive CLI.
   - Local headless commands need a valid Pro licence.
   - Check the tier with `tancat licence status`.
   - Activate a key once on the machine with `tancat licence activate <KEY>`.
   - If the licence is missing or not Pro, `tancat run` and `tancat run-tests` print this sentence and exit with code 2: "This command needs a Pro licence. Buy a licence at tancat.dev, then run 'tancat licence activate <KEY>'."
   - In text output the CLI prints `ERROR: ` before that sentence; with `--json` the sentence is the `error` field of the JSON object. The exit code is 2 in both modes. Do not hide or rewrite the refusal.

4. Generate tests headlessly (Pro).
   - Run `tancat run --story stories/checkout.md --url https://staging.example.com --workspace checkout-demo`.
   - `--story` accepts a file path or inline story text.
   - Run `tancat run --help` for all options, including provider, model, consent mode, and staging safety flags.
   - Add `--json` when a script reads the result.
   - The command writes a run package and evidence under the TanCat output folder.

5. Run a generated or exported package (Pro).
   - Use the package directory that the app exported or the pipeline wrote.
   - Run `tancat run-tests "<package-dir>"`.
   - Add `--test NAME` to run tests whose name contains `NAME`, or `--json` for one JSON result.
   - The command exits with 0 when the tests pass and pytest's own code when they fail.
   - Do not run tests against production without the owner's consent.

6. Read the docs when a step needs detail.
   - Docs home: https://tancat.dev/docs/
   - Install: https://tancat.dev/docs/getting-started/install/
   - Your first run: https://tancat.dev/docs/getting-started/first-run/
   - Configure your LLM: https://tancat.dev/docs/getting-started/configure-llm/
   - CLI and headless: https://tancat.dev/docs/guides/cli-and-ci/
   - Licensing and tiers: https://tancat.dev/docs/reference/licensing/
   - Evidence and reports: https://tancat.dev/docs/guides/evidence/
   - Support and troubleshooting: https://tancat.dev/docs/guides/support/

7. Do not claim or add features that are not in v1.0.0.
   - GitHub Action and CI pipeline integration are not part of v1.0.0.
   - Do not create GitHub Actions workflows or GitLab CI setup for TanCat.
   - Free keeps the browser UI and interactive CLI. Pro adds local headless runs, Page Object Model mode, the Jira-ready Markdown report, and multi-site suites.
