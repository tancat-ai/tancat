# TanCat

TanCat turns a user story into Playwright tests you can read, review and run - on your own
machine, with your own model.

Paste a user story -> get executable Playwright pytest tests with real DOM selectors.

Works with a local model and no API key, and runs offline between licence calls and the
optional version check. A cloud endpoint is optional: point it at your own OpenAI,
Azure OpenAI or OpenAI-compatible gateway if you prefer one.

| Metric | Status |
|--------|--------|
| Python Version | ![Python 3.14](https://img.shields.io/badge/python-3.14-blue.svg) |
| License | ![License](https://img.shields.io/badge/license-BSL_1.1-blue.svg) |
| Code Quality | [![Ruff](https://img.shields.io/badge/ruff-linter-261230.svg)](https://github.com/astral-sh/ruff) |

## Demo

![A current TanCat Test Generator screen in the Streamlit UI: a Model sidebar with Model connection, Model address and Model, and the main area with Pages to test, the Requirements box, Requirements to Test, Test Cases and the Generate tests button.](https://raw.githubusercontent.com/tancat-ai/tancat/main/docs/user/assets/streamlit-test-generator.png)

See all four screens of the story-to-test loop at
[See it work](https://tancat.dev/#see-it-work), or walk one story end to end in
[Your first run](https://github.com/tancat-ai/tancat/blob/main/docs/user/getting-started/first-run.md).

## How It Works

```
User story (natural language)
    |
    v
Skeleton generation - the LLM writes test structure with placeholders
    |
    v
DOM scraping - real page structure captured; selectors matched locally
    |
    v
Placeholder resolution - placeholders become real selectors
    |
    v
Executable pytest file (sync format, ready to run)
```

Selectors are matched locally from the scraped DOM. Scraped candidate records and element
lists go to the configured model only during placeholder resolution, self-healing and
optional vision enrichment.

## Key Features

- **AI-Powered Generation** - natural language stories become pytest sync tests
- **Self-Learning RAG** - passing runs and self-healed locators teach a local, site-scoped store (no telemetry, no cloud)
- **Self-Healing** - failed locators are reviewed and repaired automatically, then written back so the next generation resolves correctly
- **Local LLMs, or yours** - runs offline with llama.cpp, Ollama or LM Studio; a cloud endpoint is configured, never required
- **Semantic Scraper** - three-layer extraction (BS4 + CDP accessibility tree + ARIA snapshot) captures computed accessible names, placeholder text and container elements that CSS-only scrapers miss
- **Real Selectors** - scrapes real DOM; no selector hallucination
- **Skeleton-First Pipeline** - two-phase generation eliminates bad selectors
- **Page Object Models** - optional POM output (Pro)
- **Streamlit UI** - primary interface for non-technical QA testers
- **Interactive CLI** - numbered terminal menu for the same story-to-test workflow
- **Evidence Tracking** - annotated screenshots, Gantt timelines, heat maps
- **Multi-Format Reports** - local Markdown, standalone HTML, or Jira-ready Markdown (Pro)

## Quick Start

### Prerequisites

- Python 3.14 (3.15 is not supported yet)
- [uv](https://github.com/astral-sh/uv) (package manager)
- A model to point it at: llama.cpp (current default port `:9931`; TanCat probes `:8080` then `:9931`), Ollama, LM Studio, or a cloud endpoint you configure

### Install and run

```bash
uv tool install --python 3.14 "tancat[pdf,ocr]"
tancat install-browser
tancat ui
# -> http://localhost:8501
```

The `[pdf,ocr]` extras install the PDF reader and CPU OCR that document mode uses. On Windows,
`TanCat-Setup.exe` installs those extras for you. `tancat install-browser` downloads the
Chromium build the generated tests drive. Run plain `tancat` for the interactive CLI menu.
Set `TANCAT_UI_PORT` to use a port other than 8501.

Free includes the Streamlit UI and the interactive CLI. The local headless commands
`tancat run` and `tancat run-tests` require a Pro licence. Automation pipeline integration
is deferred from v1.0.0.

### Work on the code

```bash
uv sync --extra pdf --extra ocr
uv run playwright install chromium
bash launch_ui.sh
# -> http://localhost:8501
```

Or use the CLI. After `uv sync --extra pdf --extra ocr`, the `tancat` console script opens
the interactive menu.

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
(`.venv\Scripts\python -m cli.main` on Windows, `.venv/bin/python -m cli.main` on
macOS/Linux). `bash launch_cli.sh` stays as a macOS/Linux convenience; it does not run a full
`uv sync` on every start. The [Install](https://github.com/tancat-ai/tancat/blob/main/docs/user/getting-started/install.md) page covers the
launch options, and `tancat --help` prints the usage text.

### Moving learned patterns

The RAG store learns from your own runs, and the learned rows carry hit counts and a
site identity that exist nowhere else on disk. To move them to another machine, or keep
them across a rebuild:

```bash
python scripts/rag_ingest.py --dump learned.ndjson    # every row, vectors included
python scripts/rag_ingest.py --load learned.ndjson    # into an EMPTY store only
python scripts/rag_ingest.py --merge learned.ndjson   # add only what the store lacks
```

`--load` refuses a store that already holds rows, because a load inserts every row
again. `--merge` matches on the dedup key, and for learned patterns on action,
description and site. **A merge never updates a row the store already has:** when the
file and the store describe the same pattern, the stored row is kept, so a newer
`hit_count` in the file is dropped. Merge adds; it does not refresh.

## Connect your LLM

On a first start with no provider saved or set in the environment, TanCat probes
loopback for a local model: llama.cpp on `:8080` then `:9931` (current llama.cpp
defaults to `:9931`; existing `--port 8080` launchers keep working), Ollama on
`:11434` and LM Studio on `:1234`. If one answers, TanCat offers it; otherwise it
points you at the configure page. `tancat check-llm` and `tancat run` also probe
`:8080` then `:9931` when no base URL is set.

The default provider is `openai-local` at `http://localhost:8080`. Auto-detection starts at
`:8080` then `:9931` and uses the `/v1` form (for example `http://localhost:8080/v1`). Pick
the provider in the Streamlit sidebar or the CLI "Configure LLM" menu. The supported
providers are: Ollama, LM Studio, OpenAI-compatible (local), OpenAI (cloud), **Azure
OpenAI**, OpenAI-compatible (cloud), and OpenRouter. Local providers need no key. Cloud
providers need a key; the app stores it in memory for the session unless you save it
encrypted.

Every provider is configured with **base URL + model + key**. For a generic endpoint the
model is whatever the endpoint serves; for Azure OpenAI the "model" is your deployment name.

### llama.cpp

Current upstream llama.cpp defaults to port 9931, and TanCat probes 8080 then 9931 on a
first start. Start llama.cpp on either port:

```bash
llama-server -m model.gguf --host 127.0.0.1 --port 9931
```

Set `LLM_PROVIDER=openai-local` and `OPENAI_BASE_URL=http://127.0.0.1:9931/v1` in `.env`
if you need to pin them. The older port still works: with `--port 8080`, set
`OPENAI_BASE_URL=http://127.0.0.1:8080/v1`; TanCat's explicit default address stays 8080.

### Azure OpenAI

Azure is not a plain OpenAI-compatible endpoint: the deployment name is in the request path,
`api-version` is a query parameter, and the key goes in the `api-key` header. The app builds:

```
POST https://<resource>.openai.azure.com/openai/deployments/<deployment>/chat/completions?api-version=2024-10-21
api-key: <AZURE_OPENAI_API_KEY>
```

Set these in `.env` (or inject them from your platform's secret store):

```
LLM_PROVIDER=azure-openai
AZURE_OPENAI_ENDPOINT=https://my-resource.openai.azure.com
AZURE_OPENAI_DEPLOYMENT=my-gpt4o-deployment
AZURE_OPENAI_API_KEY=...
# AZURE_OPENAI_API_VERSION=2024-10-21   # optional; this is the default
```

### AWS Bedrock (via the Bedrock Access Gateway)

Do **not** point TanCat at `bedrock-runtime` directly. AWS ships the
[Bedrock Access Gateway](https://github.com/aws-samples/bedrock-access-gateway),
an OpenAI-compatible API in front of Bedrock. Use the generic compatible
provider - no adapter needed:

```
LLM_PROVIDER=openai-compatible
OPENAI_COMPATIBLE_BASE_URL=https://<api-id>.execute-api.<region>.amazonaws.com/api/v1
OPENAI_COMPATIBLE_API_KEY=<bedrock-gateway-key>
OPENAI_COMPATIBLE_MODEL=anthropic.claude-3-5-sonnet-20241022-v2:0
```

The base URL is the API Gateway invoke URL with a trailing `/api/v1` (add the stage if you
deployed one): `https://<api-id>.execute-api.<region>.amazonaws.com/<stage>/api/v1`. The
gateway speaks `/chat/completions` with `Authorization: Bearer`, which the compatible
provider sends.

### Any other gateway

The compatible path covers LiteLLM, Portkey, Azure AI gateway, self-hosted vLLM, SGLang,
TGI, Together, Groq and DeepSeek: set the provider to OpenAI-compatible, paste the gateway's
`/v1` base URL and key, and name the model. See [.env.example](https://github.com/tancat-ai/tancat/blob/main/.env.example) for the full
list of variables.

## Privacy and outbound calls

TanCat makes outbound calls to your configured LLM endpoint, your target site, our licence
service when you activate a key or install an update, and pypi.org for the optional daily
version check. The version check sends nothing about you and can be turned off with `tancat config set update_check off`.
There is no telemetry. With a local or self-hosted model, stories, page content and generated
tests stay on your network. See the [egress audit](https://github.com/tancat-ai/tancat/blob/main/docs/security/egress-audit.md) for the
published record.

## Architecture

```
User story
    |
    v
Skeleton generation (LLM) -> placeholders
    |
    v
DOM scraping -> real page elements
    |
    v
Placeholder resolution -> real selectors
    |
    v
Executable pytest tests
```

For the module map and dependency graph, see [ARCHITECTURE.md](https://github.com/tancat-ai/tancat/blob/main/docs/ARCHITECTURE.md).
Call-flow diagrams can be generated locally with `graphify update .` (not committed).

## Documentation

| Doc | Purpose |
|-----|---------|
| [docs/user/](https://tancat.dev/docs/) | User documentation - install, configure your LLM, first run, guides, licensing |
| [Licensing and tiers](https://github.com/tancat-ai/tancat/blob/main/docs/user/reference/licensing.md) | Licence key, free caps, Pro features and activation |
| [CONTRIBUTING.md](https://github.com/tancat-ai/tancat/blob/main/CONTRIBUTING.md) | How to contribute, report bugs and run the checks |
| [CHANGELOG.md](https://github.com/tancat-ai/tancat/blob/main/CHANGELOG.md) | Release history |
| [SECURITY.md](https://github.com/tancat-ai/tancat/blob/main/SECURITY.md) | Security policy and responsible disclosure |
| [LICENSE](https://github.com/tancat-ai/tancat/blob/main/LICENSE) | Business Source License 1.1 |
| [NOTICE](https://github.com/tancat-ai/tancat/blob/main/NOTICE) | Copyright and third-party notices |

## For Contributors

See [CONTRIBUTING.md](https://github.com/tancat-ai/tancat/blob/main/CONTRIBUTING.md) first for how to build, test and send a change.

Contributor and maintainer references:

- [AGENTS.md](https://github.com/tancat-ai/tancat/blob/main/AGENTS.md) - AI coding agent conventions
- [BACKLOG.md](https://github.com/tancat-ai/tancat/blob/main/BACKLOG.md) - active table of open product bugs and decisions (closed history is not published)
- [CONTEXT.md](https://github.com/tancat-ai/tancat/blob/main/CONTEXT.md) - single-page project context
- [ARCHITECTURE.md](https://github.com/tancat-ai/tancat/blob/main/docs/ARCHITECTURE.md) - system architecture and data flows
- [PROJECT_KNOWLEDGE.md](https://github.com/tancat-ai/tancat/blob/main/docs/PROJECT_KNOWLEDGE.md) - decisions, gotchas and recurring bugs

Pre-commit checklist: `smoke.py` -> `ruff` -> `mypy` -> `pytest`.

## Licence and price

The code is under the **Business Source License 1.1** - see [LICENSE](https://github.com/tancat-ai/tancat/blob/main/LICENSE).

The source is free to read, modify and use, including production use for any internal
purpose. Two limits apply until each version's Change Date (four years after its first
public release): you may not offer TanCat as a competing product or service, and the
licence is not OSI open source until it converts to the Apache License, Version 2.0 on
that date.

TanCat Pro is the paid product: one licence per machine, sold on
[tancat.dev](https://tancat.dev). The price, terms of sale and the update window live on
[tancat.dev/pricing.html](https://tancat.dev/pricing.html) and
[tancat.dev/terms.html](https://tancat.dev/terms.html). See
[Licensing and tiers](https://github.com/tancat-ai/tancat/blob/main/docs/user/reference/licensing.md) for what Pro includes and how
activation works.
