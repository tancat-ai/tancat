# TanCat

TanCat turns a user story into Playwright tests you can read, review and run - on your own
machine, with your own model.

Paste a user story → get executable Playwright pytest tests with real DOM selectors.

Works offline with a local model and no API key. A cloud endpoint is optional: point it at your
own OpenAI, Azure OpenAI or OpenAI-compatible gateway if you prefer one.

| Metric | Status |
|--------|--------|
| CI/CD Pipeline | [![CI](https://github.com/tancat-ai/tancat/actions/workflows/ci.yml/badge.svg)](https://github.com/tancat-ai/tancat/actions) |
| Python Version | ![Python 3.14](https://img.shields.io/badge/python-3.14-blue.svg) |
| License | ![License](https://img.shields.io/badge/license-BSL_1.1-blue.svg) |
| Code Quality | [![Ruff](https://img.shields.io/badge/linter-ruff-261230.svg)](https://github.com/astral-sh/ruff) |

## Demo

A short walkthrough video is planned. Until it is recorded, the
[Your first run](https://github.com/tancat-ai/tancat/blob/main/docs/user/getting-started/first-run.md) page in the user docs
specifies exactly what the video will show, and walks the same story end to end
with real expected output.

## How It Works

```
User story (natural language)
    ↓
Skeleton generation — LLM produces test structure with placeholders
    ↓
DOM scraping — real page structure captured, never injected into prompts
    ↓
Placeholder resolution — placeholders replaced with actual selectors
    ↓
Executable pytest file (sync format, ready to run)
```

## Key Features

- **AI-Powered Generation** — Natural language stories → pytest sync tests
- **Self-Learning RAG** — the resolver improves with use: passing runs and self-healed locators teach a local, site-scoped store (no telemetry, no cloud)
- **Self-Healing** — failed locators are reviewed and repaired automatically, then written back so the next generation resolves correctly
- **Local LLMs, or yours** — runs offline with llama.cpp, Ollama or LM Studio; a cloud endpoint is configured, never required
- **Semantic Scraper** — Three-layer extraction (BS4 + CDP accessibility tree + ARIA snapshot) captures computed accessible names, placeholder text, and container elements that CSS-only scrapers miss
- **Real Selectors** — Scrapes actual DOM; no selector hallucination
- **Skeleton-First Pipeline** — Two-phase generation eliminates bad selectors
- **Page Object Models** — Optional POM output for scalable test suites
- **Streamlit UI** — Primary interface for non-technical QA testers
- **CLI** — Command-line mode for CI/CD integration
- **Evidence Tracking** — Annotated screenshots, Gantt timelines, heat maps
- **Multi-Format Reports** — local Markdown, Jira-ready Markdown, or standalone HTML

## Quick Start

### Prerequisites

- Python 3.14
- [uv](https://github.com/astral-sh/uv) (package manager)
- A model to point it at: a local server (current llama.cpp defaults to port `:9931`; TanCat probes both `:8080` and `:9931`, along with Ollama and LM Studio), or a cloud endpoint you have configured

### Install & Run

The short path:

```bash
uv tool install "tancat[pdf,ocr]"
tancat install-browser
tancat ui
# → http://localhost:8501
```

The `[pdf,ocr]` extras install the PDF reader and CPU OCR that document mode uses. On Windows,
`TanCat-Setup.exe` installs those extras for you.

`tancat install-browser` downloads the Chromium build the generated tests drive.
Run plain `tancat` for the interactive CLI menu. Set `TANCAT_UI_PORT` to use a
port other than 8501.

### Work on the code

```bash
uv sync --extra pdf --extra ocr
uv run playwright install chromium
bash launch_ui.sh
# → http://localhost:8501
```

Or use the CLI. After `uv sync --extra pdf --extra ocr`, the `tancat` console script opens the interactive menu.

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
macOS/Linux). `bash launch_cli.sh` stays as a
macOS/Linux convenience; it no longer runs a full `uv sync` on every start. The
[Install](https://github.com/tancat-ai/tancat/blob/main/docs/user/getting-started/install.md) page covers the launch options,
and `tancat --help` prints the usage text.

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
loopback for a local model: llama.cpp on `:8080` and `:9931` (current llama.cpp
defaults to `:9931`; existing `--port 8080` launchers keep working), Ollama on
`:11434` and LM Studio on `:1234`. If one answers, TanCat offers it; otherwise it
points you at the configure page.

Pick the provider in the Streamlit sidebar or the CLI "Configure LLM" menu. The
supported providers are: Ollama, LM Studio, OpenAI-compatible (local),
OpenAI (cloud), **Azure OpenAI**, OpenAI-compatible (cloud), and OpenRouter.
Local providers need no key. Cloud providers need a key; the app stores it in
memory for the session unless you save it encrypted.

Every provider is configured with **base URL + model + key**. For a generic
endpoint the model is whatever the endpoint serves; for Azure OpenAI the "model"
is your deployment name.

### Azure OpenAI (first-class)

Azure is not a plain OpenAI-compatible endpoint: the deployment name is in the
request path, `api-version` is a query parameter, and the key goes in the
`api-key` header. The app builds:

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
provider --- no adapter needed:

```
LLM_PROVIDER=openai-compatible
OPENAI_COMPATIBLE_BASE_URL=https://<api-id>.execute-api.<region>.amazonaws.com/api/v1
OPENAI_COMPATIBLE_API_KEY=<bedrock-gateway-api-key>
OPENAI_COMPATIBLE_MODEL=anthropic.claude-3-5-sonnet-20241022-v2:0
```

The base URL shape is the API Gateway invoke URL with a trailing `/api/v1`
(add the stage if you deployed one):
`https://<api-id>.execute-api.<region>.amazonaws.com/<stage>/api/v1`.
The gateway speaks `/chat/completions` with `Authorization: Bearer`, which is
exactly what the compatible provider sends.

### Any other gateway

The same compatible path covers LiteLLM, Portkey, Azure API Management,
self-hosted vLLM/SGLang/TGI, Together, Groq, and DeepSeek: set the provider to
OpenAI-compatible, paste the gateway's `/v1` base URL and key, and name the
model. See [.env.example](https://github.com/tancat-ai/tancat/blob/main/.env.example) for the full list of variables.

## Architecture

```
Phase 1: SKELETON GENERATION (LLM)
────────────────────────────────────
streamlit_app.py / cli/main.py
        │
        ▼
  orchestrator.py ──┐
        │            │
   ┌────┼────┬──────┴──────────────┐
   ▼    ▼     ▼                    ▼
 spec  test  scraper              LLM
 analyzer generator (scraper)    client
          │                        │
          ▼                        ▼
      skeleton with           prompt_utils.py
      placeholders ←───────── prompt template

Phase 2: PLACEHOLDER RESOLUTION (DOM Data)
────────────────────────────────────────────
        │
        ▼
placeholder_orchestrator.py (coordinates per-page resolution)
   │            │              │
   ▼            ▼              ▼
journey_    stateful_    semantic_
scraper     scraper      candidate_ranker
                            │
                            ▼
                placeholder_resolver
                (semantic_matcher + intent_matcher)
                            │
                            ▼
                locator_builder → code_postprocessor

Phase 3: PERSISTENCE + REPORTING
─────────────────────────────────
        │
        ▼
  pipeline_writer.py ──→ generated_tests/
        │
   evidence_tracker.py → .evidence.json sidecars
        │
   report_builder ←──┐
        │            │
        ▼            ▼
  failure_reporter  evidence_loader
        │
        ▼
  report_formatters → local markdown / Jira-ready markdown / html
```

For a full module map and dependency graph, see the contributor links below.
- Interactive call-flow diagram: generated locally with `graphify update .` (not committed to the repo).

## Documentation

| Doc | Purpose |
|-----|---------|
| [docs/user/](https://tancat.dev/docs/) | User documentation - install, configure your LLM, first run, guides, licensing |
| [CONTRIBUTING.md](https://github.com/tancat-ai/tancat/blob/main/CONTRIBUTING.md) | How to contribute, report bugs and run the checks |
| [CHANGELOG.md](https://github.com/tancat-ai/tancat/blob/main/CHANGELOG.md) | Release history |
| [SECURITY.md](https://github.com/tancat-ai/tancat/blob/main/SECURITY.md) | Security policy and responsible disclosure |
| [LICENSE](https://github.com/tancat-ai/tancat/blob/main/LICENSE) | Business Source License 1.1 |
| [NOTICE](https://github.com/tancat-ai/tancat/blob/main/NOTICE) | Copyright and third-party notices |

## For Contributors

See [CONTRIBUTING.md](https://github.com/tancat-ai/tancat/blob/main/CONTRIBUTING.md) first for how to build, test and send a change.

Contributor and maintainer references:

- [AGENTS.md](https://github.com/tancat-ai/tancat/blob/main/AGENTS.md) - AI coding agent conventions
- [BACKLOG.md](https://github.com/tancat-ai/tancat/blob/main/BACKLOG.md) - active table of open product bugs and decisions
- [CONTEXT.md](https://github.com/tancat-ai/tancat/blob/main/CONTEXT.md) - single-page project context
- [ARCHITECTURE.md](https://github.com/tancat-ai/tancat/blob/main/docs/ARCHITECTURE.md) - system architecture, data flows, dependency graph
- [PROJECT_KNOWLEDGE.md](https://github.com/tancat-ai/tancat/blob/main/docs/PROJECT_KNOWLEDGE.md) - decisions, gotchas, recurring bugs
- [DEMO_GUIDE.md](https://github.com/tancat-ai/tancat/blob/main/docs/DEMO_GUIDE.md) - step-by-step demo for stakeholders

Pre-commit checklist: `smoke.py` (offline import/resolver check) → `ruff` → `mypy` → `pytest`.

## Licence and price

The code is under the **Business Source License 1.1** - see [LICENSE](https://github.com/tancat-ai/tancat/blob/main/LICENSE).

The source is free to read, modify and use, including production use for any internal
purpose. Two limits apply until each version's Change Date (four years after its first
public release): you may not offer TanCat as a competing product or service, and the
licence is not OSI open source until it converts to the Apache License, Version 2.0 on
that date.

TanCat Pro is the paid product: one licence per machine, sold on [tancat.dev](https://tancat.dev). The price, the terms of sale and the update window live there - on [tancat.dev/pricing.html](https://tancat.dev/pricing.html) and [tancat.dev/terms.html](https://tancat.dev/terms.html) - so this page does not repeat them.
