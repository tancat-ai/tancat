---
description: Use TanCat from the interactive CLI, run headless commands such as tancat run and tancat run-tests, and set up CI with your licence file and the GitHub Action.
---

# CLI and CI

TanCat works in the browser UI and from a terminal. Both run the same pipeline
and share the same saved model settings, project name and learning store. Use
the browser when you want to review the requirements, test cases and evidence visually; use the CLI
for scripted runs, machines without a desktop, or CI.

## Which interface to use

| You want to ... | Use |
|---|---|
| Paste a story, review the requirements to test and the test cases, run tests and inspect evidence in one place | The browser UI (`tancat ui`) |
| Do the same steps from a terminal with numbered menus | The interactive CLI (`tancat`) |
| Generate or run tests from a script or scheduled job | Headless commands (`tancat run`, `tancat run-tests`), with a Pro licence |
| Run generation and tests in a pull request and post a summary comment | The GitHub Action (`tancat-ai/tancat@v1`) |

## The interactive CLI

Install the tool once, or use a source checkout:

```bash
uv tool install "tancat[pdf,ocr]"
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

Headless commands are for scripts and CI, and require a valid Pro licence;
Free keeps the interactive CLI and the browser UI. Install the tool as above,
then run `tancat` commands directly. From a checkout, use `uv run tancat ...`
or the project environment.

| Command | What it does |
|---|---|
| `tancat run --story story.md --url https://staging.example.com` | Generates a test package from the story, without opening the UI. Requires a valid Pro licence. `--story` takes a file path or inline story text; `--url` is the target site. Optional flags include `--criteria`, `--workspace`, `--pom`/`--no-pom`, `--consent-mode auto-dismiss\|leave-as-is`, provider settings (`--provider`, `--model`, `--llm-base-url`, `--llm-api-key`), `--json`, and the staging safety flags. Run `tancat run --help` for the full list and the URL allow-list. |
| `tancat run-tests <package-dir>` | Requires a valid Pro licence. Runs the tests in a package the pipeline wrote, for example `Documents\TanCat\runs\<run-id>\package` on Windows (`~/TanCat/runs/<run-id>/package` elsewhere). Add `--test NAME` to run matching tests only, or `--json` for one JSON result. |
| `tancat doctor` | Checks this machine: uv, Python, browser, model endpoint, licence, workspace and UI port. Each line is `OK` or `FAIL`, and a `FAIL` prints the fix. Add `--json` for the installer and CI. |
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

## CI setup

CI and headless runs are part of the Pro tier. Set up the licence once, not in
every build.

1. Activate your key on a machine you control:

   ```bash
   tancat licence activate XXXX-XXXX-XXXX-XXXX-XXXX
   ```

2. Copy the licence file. `tancat licence status` prints its path. Keep the file
   private - store it as a CI secret rather than committing it.

3. In CI, write the file to a private path on the runner and point
   `TANCAT_LICENCE_FILE` at it:

   ```bash
   TANCAT_LICENCE_FILE=/path/on/runner/licence.json \
     tancat run --story story.md --url https://staging.example.com --workspace ci
   ```

Every run reads the stored licence with no relay call. Do not activate the same
key in each build: activation is once per machine, and a build is a new machine.
If the file is missing or the licence is not Pro, `tancat run` and
`tancat run-tests` refuse with exit code 2 and say how to activate it. Free keeps
the interactive CLI and the browser UI. `tancat licence status` shows the stored
licence; for the licence rules and update window, see
[CI and headless runs](../reference/licensing.md#ci-and-headless-runs).

Updates to TanCat are released as installable Python packages. A licence key is
activated once and checked again only when you install a new version; between
those moments it works offline. TanCat makes a version check at most once a day
if you leave it on. No automatic upgrade: you choose when to install one.

### GitHub Actions

The action runs the same generation pipeline and pytest with the evidence
tracker, and can post one summary comment on a pull request. The LLM API key
comes from a repository secret. Keep the licence file private on the runner;
when you pass it to the action, make it visible inside the action container and
set `TANCAT_LICENCE_FILE` to that container path in the step environment.

```yaml
name: TanCat tests

on:
  pull_request:

permissions:
  contents: read
  pull-requests: write

jobs:
  generate-and-run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: tancat-ai/tancat@v1
        with:
          mode: generate-and-run
          story: |
            As a customer, I want to browse products and add one to my cart.
          url: https://staging.example.com
          provider: openai
          model: gpt-4o
          llm-api-key: ${{ secrets.LLM_API_KEY }}
          workspace: ci-workspace
          repo: ${{ github.repository }}
          pr-number: ${{ github.event.pull_request.number }}
          github-token: ${{ secrets.GITHUB_TOKEN }}
```

The `github-token` input is optional: with it, the action posts the summary
comment on the pull request; without it, the comment payload is written to the
run directory and nothing is posted. The action reads the runner's automatic
`GITHUB_TOKEN`; you do not create a separate token. Modes are `generate-only` (default),
`generate-and-run` and `run-existing` (run a checked-in or previously generated
package). The example above sets `mode: generate-and-run` explicitly so it runs
the tests and posts the comment.

For the complete CI reference - every action input, GitLab CI, PR/MR comment
shape, cache, verified adaptation, ignore list and slash commands - see
[CI/CD Integration](https://github.com/tancat-ai/tancat/blob/main/docs/ci.md) on
GitHub. The user docs stay self-contained for the common GitHub setup above.

## Next

- [Install](../getting-started/install.md)
- [Your first run](../getting-started/first-run.md)
- [Licensing and tiers](../reference/licensing.md)
- [Support and troubleshooting](support.md)
