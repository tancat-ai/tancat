---
description: Use TanCat from the interactive CLI and run local headless commands such as tancat run and tancat run-tests on your own machine.
---

# CLI and headless

TanCat works in the browser UI and from a terminal. Both run the same pipeline
and share the same saved model settings, project name and learning store. Use
the browser when you want to review the requirements, test cases and evidence visually; use the CLI
for scripted runs or machines without a desktop.

GitHub Action and CI pipeline integration are not part of v1.0.0. This page covers the interactive CLI and local headless commands you can run on a machine you control.

## Which interface to use

| You want to ... | Use |
|---|---|
| Paste a story, review the requirements to test and the test cases, run tests and inspect evidence in one place | The browser UI (`tancat ui`) |
| Do the same steps from a terminal with numbered menus | The interactive CLI (`tancat`) |
| Generate or run tests from a script or scheduled job on your own machine | Headless commands (`tancat run`, `tancat run-tests`), with a Pro licence |

## The interactive CLI

Install the tool once, or use a source checkout:

```bash
uv tool install --python 3.14 "tancat[pdf,ocr]"
tancat install-browser
tancat
```

The `[pdf,ocr]` extras install the PDF reader and CPU OCR used by document mode.
Plain `tancat` opens the numbered menu. On a clone you can run the same menu
with `python -m cli.main` (Windows: `.venv\Scripts\python -m cli.main`;
macOS/Linux: `.venv/bin/python -m cli.main`). On macOS/Linux, `bash
launch_cli.sh` is a convenience wrapper.

The menu walks through the same work as the UI: choose and check the model
connection, enter the story and target URLs, set cookie banners and sign-in
details, build and sign off the requirements to test, build and confirm the test
cases, generate the tests, run the generated tests, and view or export reports. Your saved choices and learned locators are shared with the UI
for the same project - see
[Share a project between the UI and the CLI](../getting-started/install.md#share-a-project-between-the-ui-and-the-cli).

## Headless commands

Headless commands are for local scripts and scheduled jobs, and require a valid Pro licence;
Free keeps the interactive CLI and the browser UI. Install the tool as above,
then run `tancat` commands directly. From a checkout, use `uv run tancat ...`
or the project environment.

| Command | What it does |
|---|---|
| `tancat run --story story.md --url https://staging.example.com` | Generates a test package from the story, without opening the UI. Requires a valid Pro licence. `--story` takes a file path or inline story text; `--url` is the target site. Optional flags include `--criteria`, `--workspace`, `--pom`/`--no-pom`, `--consent-mode auto-dismiss\|leave-as-is`, provider settings (`--provider`, `--model`, `--llm-base-url`, `--llm-api-key`), `--json`, and the staging safety flags. Run `tancat run --help` for the full list and the URL allow-list. |
| `tancat run-tests <package-dir>` | Requires a valid Pro licence. Runs the tests in a package the pipeline wrote, for example `Documents\TanCat\runs\<run-id>\package` on Windows (`~/TanCat/runs/<run-id>/package` elsewhere). Add `--test NAME` to run matching tests only, or `--json` for one JSON result. |
| `tancat doctor` | Checks this machine: uv, Python, browser, model endpoint, licence, workspace and UI port. Each line is `OK` or `FAIL`, and a `FAIL` prints the fix. Add `--json` for the installer and scripts. |
| `tancat check-llm` | Probes the configured LLM endpoint for reachability, key, model and response. Accepts `--provider`, `--model`, `--llm-base-url`, repeatable `--header KEY:VALUE`, and `--json`. |
| `tancat licence activate <KEY>` | Activates your licence key once on this machine. |
| `tancat licence status` | Shows the stored licence, its tier and where the licence file lives. |
| `tancat licence release` | Releases this machine from the licence key, for example before moving to a new machine. |

Other commands are listed in `tancat --help`, including `tancat config set
update_check on|off` and `tancat update --check`.

A typical headless run against staging:

```bash
tancat check-llm
tancat run --story stories/checkout.md --url https://staging.example.com --workspace checkout-demo
```

Then run the package that was written:

```bash
tancat run-tests "Documents\TanCat\runs\<run-id>\package"
```

See [Configure your LLM](../getting-started/configure-llm.md) for provider
settings and [Evidence and reports](evidence.md) for the files a run writes.

## Licence setup for local headless runs

Local headless runs are part of the Pro tier. Set up the licence once on the
machine that runs them, not in every job.

1. Activate your key on the machine:

   ```bash
   tancat licence activate XXXX-XXXX-XXXX-XXXX-XXXX
   ```

2. Run `tancat licence status` to print the stored licence path, tier and update
   window. Keep the licence file private.

3. Optional: if you keep the licence file outside the default app-data folder,
   set `TANCAT_LICENCE_FILE` to its path before you run:

   ```bash
   TANCAT_LICENCE_FILE=/path/to/licence.json \
     tancat run --story story.md --url https://staging.example.com --workspace local-demo
   ```

Each run reads the stored licence with no relay call. Activation is once per
machine. If the file is missing or the licence is not Pro, `tancat run` and
`tancat run-tests` refuse with exit code 2 and say how to activate it. Free keeps
the interactive CLI and the browser UI. `tancat licence status` shows the stored
licence; for the licence rules and update window, see
[Local headless runs](../reference/licensing.md#local-headless-runs).

Updates to TanCat are released as installable Python packages. A licence key is
activated once and checked again only when you install a new version; between
those moments it works offline. TanCat makes a version check at most once a day
if you leave it on. No automatic upgrade: you choose when to install one.

## Next

- [Install](../getting-started/install.md)
- [Your first run](../getting-started/first-run.md)
- [Licensing and tiers](../reference/licensing.md)
- [Support and troubleshooting](support.md)
