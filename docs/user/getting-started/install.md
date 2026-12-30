---
description: Install TanCat - Python 3.14, uv tool install or uv sync, the Chromium browser, and Docker. Requirements and setup for the self-hosted test generator.
---

# Install

## Requirements

| Requirement | Why |
|---|---|
| Python 3.14 | Python 3.14 is required (3.15 is not supported yet). |
| [uv](https://docs.astral.sh/uv/) | The package manager. TanCat uses `uv sync`, not `pip`. |
| Chromium (Playwright) | The browser the generated tests run in. |
| An LLM endpoint | llama.cpp, Ollama, LM Studio, or a cloud provider. Current llama.cpp defaults to port 9931; TanCat probes both 9931 and 8080. See [Configure your LLM](configure-llm.md). |
| Docker (optional) | Only if you want the container image. |

## Install the tool

The short path for a manual tester:

```bash
uv tool install --python 3.14 "tancat[pdf,ocr]"
tancat install-browser
tancat ui
```

The `[pdf,ocr]` extras install the PDF reader and CPU OCR that document mode uses.
On Windows, `TanCat-Setup.exe` installs them for you.

`uv tool install` puts `tancat` on your PATH. `tancat install-browser` downloads
the Chromium build that matches the installed Playwright version.
`tancat ui` serves the app at <http://localhost:8501>; set
`TANCAT_UI_PORT=8600` to use another port. Run `tancat` on its own for the
interactive CLI menu.

## Install from a clone (working on the code)

```bash
git clone https://github.com/tancat-ai/tancat.git
cd tancat
uv sync --extra pdf --extra ocr
uv run playwright install chromium
```

`uv sync --extra pdf --extra ocr` creates `.venv/` and installs the pinned dependency set from
`uv.lock`. `uv run playwright install chromium` downloads the browser build that
matches the Playwright version in the lockfile. Use this path when you are
changing TanCat itself; the tool install above is enough to use it.

!!! tip "No `pip`"
    Use `uv add <package>` and `uv sync`. TanCat does not support a bare
    `pip install` workflow.

## Run it

=== "Streamlit UI"

    From the tool install:

    ```bash
    tancat ui
    ```

    From a clone:

    ```bash
    bash launch_ui.sh
    ```

    The launcher syncs dependencies and starts Streamlit. You should see:

    ```
    🚀  Starting UI at http://localhost:8501
    ```

    Open <http://localhost:8501>.

=== "CLI"

    Windows (PowerShell or Command Prompt):

    ```bat
    .venv\Scripts\activate
    tancat
    ```

    macOS / Linux:

    ```bash
    source .venv/bin/activate
    tancat
    ```

    `python -m cli.main` starts the same menu from the project environment
    (`.venv\Scripts\python -m cli.main` on Windows, `.venv/bin/python -m cli.main`
    on macOS/Linux). `bash launch_cli.sh` is a
    macOS/Linux convenience; it no longer runs a full `uv sync` on every start.
    You should see the TanCat header and a numbered main menu.

For the full interactive CLI, local headless commands and their Pro licence setup, see
[CLI and headless](../guides/cli-and-ci.md).

=== "Docker"

    ```bash
    docker build -t tancat .
    docker run --rm -p 8501:8080 tancat
    ```

    The image runs the Streamlit UI on port 8080 inside the container. Mapping it
    to host port 8501 avoids the common clash with a local model server already
    using 8080 (an older llama.cpp setup; current llama.cpp defaults to port 9931).
    Open <http://localhost:8501>.

## Where TanCat saves files

TanCat keeps its own state separate from the generated work you may want to open, edit or keep.
On Windows, app data (settings, learned locators, run history and the licence file) lives under
`%LOCALAPPDATA%\TanCat\`, and generated tests, run packages, evidence and reports live under
`Documents\TanCat\` in your Documents folder. On macOS and Linux the generated-work folder
defaults to `~/TanCat`.

A run folder has this shape: `runs\<run-id>\` with `package\`, `evidence\`, `report\` and
`logs\`, plus `run.json`. The pipeline writes no flat `generated_tests/` copy. Older releases
wrote runs under `%LOCALAPPDATA%\TanCat` and flat packages under `generated_tests`; those old
folders are left untouched and are not moved.

To move these folders, set the environment variables before TanCat starts. See
[Administrator setup](../reference/administrator-setup.md) for the exact paths, the
named-project layout, the variable table, PDF OCR, the browser folder and the licence file on
shared or offline machines.

## Share a project between the UI and the CLI

The UI and the interactive CLI keep their learned locators in one store per
project. Name a project in the UI and the interactive CLI follows it
automatically. To point a headless `tancat run` or any other command at the
same project, set the same two variables:

```bash
TANCAT_WORKSPACE=<project> TANCAT_RAG_SCOPE=<project> tancat run --story story.md --url https://staging.example.com
```

`TANCAT_WORKSPACE` chooses the workspace: the state store is
`%LOCALAPPDATA%\TanCat\<project>\evidence\rag_store.db` and the generated work is
under `Documents\TanCat\<project>\` (or under the single root when
`TANCAT_STORAGE_ROOT`/`AITEST_STORAGE_ROOT` is set). `TANCAT_RAG_SCOPE` tags each
learned pattern `scope:<project>` so it follows the project across a new port or
host. `tancat run --workspace <project>` sets the store half too, but not the
scope. Leave both unset and the CLI keeps the legacy `default` workspace and the
host[:port] identity.

## Local headless runs

A licence is activated once, not once per job. For local headless runs:

1. Activate on the machine that runs them:

   ```bash
   tancat licence activate XXXX-XXXX-XXXX-XXXX-XXXX
   ```

2. Run `tancat licence status` to print the stored licence path, tier and update
   window. Keep the licence file private.

3. Optional: if you keep the licence file outside the default app-data folder,
   set `TANCAT_LICENCE_FILE` to its path:

   ```bash
   TANCAT_LICENCE_FILE=/path/to/licence.json tancat run --story story.md --url https://staging.example.com
   ```

`tancat run` and `tancat run-tests` read the stored licence with no relay call and require a valid Pro licence. Activation is once per machine. If the file is missing or the licence is not Pro, those commands refuse with exit code 2 and say how to activate; Free keeps the interactive CLI and the browser UI. `tancat licence status` shows the stored licence.

See [CLI and headless](../guides/cli-and-ci.md) for the headless command list and licence setup.

## Docker Compose

`docker-compose.yml` starts the app together with a bundled Ollama service and
runs the app against it:

```bash
docker compose up
```

The bundled Ollama is the Compose default and is **not** changed by your `.env` -
that file is host-oriented (`openai-local` and localhost URLs). To run a
different provider inside Compose, set `COMPOSE_LLM_PROVIDER` (and its base URL,
for example `OPENAI_BASE_URL`) in `.env`.

By design the Compose file publishes **no host port** - the app and Ollama talk
over the `playwright-network` bridge, and the app is on port 8080 inside that
network. If you want the UI on your machine, use the `docker run` command above
instead.

## Update

A licence is perpetual for the version you receive. It includes all updates
released within 12 months of purchase; updates released after that can be bought
separately. Nothing renews automatically, and security fixes and bug fixes for
the version you hold are free. Updates are released as installable Python packages on the
[releases page](https://github.com/tancat-ai/tancat/releases). You choose when to install one.

TanCat calls our licence service at two moments only: when you activate your licence key, and when
you install a new version. Between those it works offline. It also makes a version check at most once
a day if you leave it on (nothing about you is sent; turn it off with `tancat config set update_check off`). No automatic upgrade -
you choose when to install one.

To activate a key, see [Activate your licence key](../reference/licensing.md#activate-your-licence-key).

### Installed with TanCat-Setup.exe (Windows)

When TanCat reports that a newer version is available, download the new `TanCat-Setup.exe` from the
[releases page](https://github.com/tancat-ai/tancat/releases/latest) and run it.
Double-click the downloaded file; setup upgrades TanCat in place, keeps your
licence, settings and saved work, and starts the app again. You do not need a
terminal or any commands.

### Installed with uv, or from a source checkout

If you installed with `uv tool install --python 3.14 "tancat[pdf,ocr]"`, upgrade with `uv tool upgrade --python 3.14 "tancat[pdf,ocr]"` (or use the exact command `tancat update` prints for your install).
`tancat update --check` is the manual version check and says when a newer
version exists.

From a source checkout:

```bash
git pull
uv sync --extra pdf --extra ocr
```

Re-run `uv run playwright install chromium` after a Playwright version bump - a
new driver needs its matching browser build.

## Next

- [Configure your LLM](configure-llm.md)
- [Your first run](first-run.md)
