# Architecture

This is the public developer architecture of TanCat 1.0.0: system context, main components, feature flows and boundaries. Function-level details live in the per-module docs under `markdown_docs/src/`, and user behaviour lives in the [user docs](user/index.md).

## 1. What TanCat is

TanCat turns a natural-language user story and a target web application into a runnable pytest + Playwright test package. It records per-step evidence from each run and renders HTML, Markdown, JSON, CSV, NDJSON and JUnit reports.

TanCat is a local-first, self-hosted tool for Python 3.14 (`>=3.14,<3.15`, managed with `uv`). It is not a hosted testing service, does not run tests in our cloud, and has no telemetry. The model can be local or a provider the operator configures. It supports sync pytest tests only: generated code never uses `async def` or standalone `asyncio.run`.

## 2. System context and trust boundaries

The main runtime boundary is the operator's machine. A user drives TanCat through the browser UI, the interactive CLI, or local headless commands. The pipeline talks to the configured LLM endpoint, opens target pages in Chromium, reads local state and writes run artefacts.

There are exactly four outbound destinations in the product runtime:

1. The configured LLM endpoint (local loopback or the operator's cloud endpoint).
2. The target web application being scraped and tested. Target URLs pass the SSRF guard in `src/url_guard.py`: http/https only, link-local and metadata addresses always blocked, private networks opt-in, loopback configurable.
3. The TanCat licence relay, called once when a key is activated and once when a new version is installed. The product never calls the payment store directly and holds no merchant key.
4. PyPI's JSON for this package, at most once a day for the optional update check. It carries no data about the customer and can be turned off.

Optional library-level downloads are disclosed separately from runtime call sites: the RAG embedder fetches its SentenceTransformers model from Hugging Face on first use, and the opt-in GPU OCR backend (`OCR_BACKEND=power`) fetches its model on first use. The default CPU OCR models ship in `src/data/ocr/` and the default OCR path is offline.
See the [egress audit](security/egress-audit.md), [privacy policy](../landing/privacy.html), [terms](../landing/terms.html) and [trust page](../landing/trust.html).

## 3. Entry points and storage layout

| Entry point | Code | What it does |
|---|---|---|
| `tancat ui` | `src/ui/streamlit_app.py` | Streamlit browser UI on port 8501 by default. |
| `tancat` | `src/cli/main.py` | Interactive numbered menu for the same story-to-evidence flow. Free. |
| `tancat run` | `src/cli/headless.py` | Generate a package locally from a story. Requires Pro. |
| `tancat run-tests` | `src/cli/run_tests.py` | Run a saved package locally and record the run. Requires Pro. |
| `tancat check-llm` | `src/cli/headless.py` | Probe the configured LLM endpoint for reachability, key, model and response. |
| `tancat doctor` | `src/doctor.py` | Seven readiness checks, with one-line fixes and `--json`. |
| `tancat licence` | `src/cli/main.py` | `activate`, `status` or `release` the machine licence. |
| `tancat config` | `src/cli/main.py` | Get or set `update_check`, `llm_headers` and `jira_project_key`. |
| `tancat update` | `src/cli/main.py` | Manual version check and the licence-gated upgrade guidance. |

State and artefacts have two roots by default:

- **State** stays in `%LOCALAPPDATA%\TanCat` on Windows, or the XDG data folder off Windows: encrypted settings and provider keys, `licence.json`, `last_run.json`, `doctor.log`, `update_check.json`, and the evidence folder at `<state>/<workspace>/evidence/` for a named workspace (`<state>/evidence/` for the default), holding `run_results.sqlite`, `rag_store.db`, `flow_memory.json` and `.usage_ledger.json`.
- **Artefacts** default to the visible `Documents\TanCat` folder on Windows and `~/TanCat` elsewhere. A named workspace sits under `<workspace>/`. One workspace holds `runs/<run-id>/` and the legacy `generated_tests/` folder.

One run lives at `<artefacts>/<workspace>/runs/<run-id>/`:

- `run.json`: run id, kind, workspace, story, URL, provider, model, timestamps and outcome.
- `package/`: generated `test_*.py`, `pages/`, `conftest.py`, scrape and package manifests, coverage and verification summaries, and reports.
- `evidence/`: per-test sidecar JSON files and screenshots, beside `package/`.
- `report/junit.xml`: pytest's own run JUnit XML.
- `logs/run.log`: pipeline trace and captured pytest output.

New runs never create a flat `generated_tests/` copy. Older flat packages on disk are left untouched and are read as a legacy fallback. The results database never lives inside a run folder; it stays in the state root so clearing one run's evidence leaves history intact. `src/paths.py` is the one resolver for these paths, built on `src/storage.py`.

Overrides are set before start-up, not edited in Settings: `TANCAT_ARTEFACTS_ROOT` moves artefacts; `TANCAT_STORAGE_ROOT` (or the older `AITEST_STORAGE_ROOT`) puts all state and artefacts under one root; `TANCAT_WORKSPACE` names the workspace; `TANCAT_LICENCE_FILE` moves the licence; `TANCAT_RAG_SCOPE` sets the learning scope.
The workspace may never sit inside the published `landing/` folder.

## 4. Story-to-tests generation

The production pipeline is linear. `src/orchestrator.py` runs `run_pipeline()` through these stages:

1. **Analysis and planning.** `src/spec_analyzer.py` turns the story into structured requirements (`src/test_plan.py`). The UI and interactive CLI let the operator review and sign off requirements, then build and confirm test cases (`src/test_table.py`) before generation.
2. **Skeleton generation.** `src/test_generator.py` asks the LLM for one sync pytest function per confirmed case, with typed `{{ACTION:description}}` placeholders where locators belong. `src/skeleton_validator.py` rejects real selectors in the skeleton. The skeleton prompt carries no real locators; later resolution and repair prompts may receive scraped candidate selectors and the failing test code (sections 4 and 6).
3. **Semantic scraping.** `src/scraper.py` opens target pages and combines BeautifulSoup HTML parsing, the CDP `Accessibility.getFullAXTree` tree via `src/accessibility_enricher.py`, and `aria_snapshot(boxes=True)` for names, roles, values, placeholders, visibility and boxes. `src/vision_enricher.py` and `src/element_enricher.py` add optional visual and contextual metadata. `src/journey_scraper.py` follows interaction paths in a subprocess-backed Playwright session; `src/stateful_scraper.py` handles authenticated state.
4. **Placeholder resolution.** `src/placeholder_orchestrator.py` resolves each placeholder against real scraped elements. `src/element_matcher.py` runs the matching passes, `src/placeholder_resolver.py` scores intent, semantics and structure, `src/semantic_candidate_ranker.py` breaks close ties with the LLM, and `src/locator_builder.py` builds the selector. A weak match is never forced: the placeholder is replaced by an explicit `pytest.skip`. See [placeholders and skips](user/guides/skips.md).
5. **Prerequisite injection.** `src/prerequisite_injector.py` detects dependency chains in resolved journeys (for example, login before add to cart) and injects prerequisite steps.
6. **Post-processing and writing.** `src/code_postprocessor.py` normalises imports, newlines and consent handling; `src/code_validator.py` validates syntax and sync pytest shape; `src/test_structure_assembler.py` rebuilds the file from the journey model. `src/pipeline_writer.py` writes one self-contained package under the run folder.

### Generation rules

- **Navigation rule.** A navigation step may only name a destination that is known: a URL the operator gave, a page really scraped, the real `href` of a link on the current page, or the browser's accessible name for that link. No guessed paths or route tables are generated. With no known destination the step is an honest unresolved skip.
- **Arrival rule.** A page-state assertion becomes an arrival check only when the run observed the browser reach that page. An unobserved arrival is an honest skip whose reason names what was missing.
- **Consent and overlays.** Consent handling supports `auto-dismiss` (default) and `leave-as-is`; `src/browser_utils.py` dismisses known consent and modal overlays, retries clicks past overlays, and keeps the consent mode contract.
- **LangGraph status.** The optional multi-agent workflow in `src/agents/` (`src/agents/pipeline_graph.py`) is experimental and opt-in. Normal UI, CLI and headless runs use linear `run_pipeline()`. Graph mode is reachable only through `run_pipeline_via_graph()`, the eval harness `--use-graph` flag, or `TestGenerator.generate_skeleton(use_graph=True)`. `LANGGRAPH_ENABLED` no longer exists, and the graph is not the production default.

## 5. Runs, evidence and reports

`src/pipeline_run_service.py` is the one place a run is allowed, executed and recorded. `run_saved_test()` checks the usage meter, runs pytest in a bounded subprocess, prefers pytest's JUnit XML when console parsing is incomplete, writes `logs/run.log` and `report/junit.xml`, and records the outcome.
Every surface uses it: Streamlit, the interactive menu, saved packages, `tancat run-tests` and the eval harness.

Persistence in `src/sqlite_persistence.py` keeps two shapes in `run_results.sqlite`: `runs` is the latest snapshot per package, while `run_executions` and `run_execution_results` are an append-only ledger of every execution.
A failed-only rerun is merged back into the prior full result; a filtered subset run restores the package snapshot and records only in the ledger. Compare Runs in `src/ui/ui_run_comparison.py` reads the ledger for Changed/Fixed/Regressed deltas, and `src/run_history_chart.py` renders flaky and trend history.

Evidence capture (`src/evidence_tracker.py`) records per-step sidecars (`*.evidence.json`) with the test, requirement and story refs, page URL, each step's type, label, locator, value, result and screenshot, plus the run history across reruns.
Screenshots are encoded by `src/evidence_image.py` as lossless WebP when that is strictly smaller and PNG otherwise; report previews are downscaled presentation copies. `src/credential_redaction.py` masks sensitive inputs before screenshots and redacts values, labels and URL credentials; typed secrets never persist in an evidence sidecar or image.
`src/generated_conftest.py` ships inside each package with the fixture, journey protocol guard, 5-second action and 30-second navigation bounds, and session-end report refresh.

Reports are refreshed after a run by `src/package_report.py`: `report.html`, `report_local.md` and `report_local.json`, plus optional `report_jira.md`.
`src/report_formats.py` states each surface's declared formats: Streamlit and the interactive CLI write markdown, JSON, HTML, Jira, CSV, NDJSON and JUnit; `tancat run` writes markdown, JSON, HTML and Jira; the evidence CLI writes CSV, NDJSON and JUnit. Jira-ready Markdown is Pro.
`src/evidence_export.py` is the single gated path for CSV, NDJSON and JUnit; `src/evidence_bundle.py` zips raw evidence; `src/export_service.py` produces a clean test suite with the evidence tracker stripped.

## 6. Self-healing and locator repair

Failure classification lives in `src/failure_classifier.py`. Repair has three entry points: automated self-healing in `src/self_healing.py`, manual locator repair in `src/locator_repair.py` (headed Playwright codegen), and the equivalent UI Run & Fix and CLI menu actions.
The deferred CI development reference also carries an adaptation engine in `action/adapt.py`, not part of v1.0.0.

- **Self-healing.** `SelfHealingRunner` reads failed results, classifies each failure and asks the LLM for a surgical single-line patch, up to three iterations. Assertion failures are pre-screened and never rewritten. Every candidate patch is verified by a bounded rerun: 120 seconds per test and 300 seconds wall clock, with a whole-process-tree kill on timeout.
- **Keep or revert.** A patch stays in the test file only when its verification run passes. If verification fails, is skipped, times out or collects no results, the original file bytes are restored and the attempt is recorded as reverted. A locator correction is written back to the RAG store only after a passing verification. The receipt is `adaptation.json` in the package, written after attempts so the account survives a crash.
- **Interactive repair.** `run_codegen_session()` captures a human click in a headed browser; `apply_fix_from_codegen()` patches one line, re-runs the test and keeps the patch only when it passes. It too learns the locator only for that site after a pass and restores the original bytes on failure. Skipped tests can be repaired through the same browser capture and patch/revert contract.

## 7. RAG and learned flow store

Learning is local and site-scoped. `src/rag_store.py` is a Milvus Lite vector store at `<state>/<workspace>/evidence/rag_store.db` for a named workspace (`<state>/evidence/rag_store.db` for the default). `src/rag_retriever.py` feeds matching patterns into placeholder scoring; it is advisory and never blocks generation.
`src/rag_bundled.py` seeds a bundled pack of golden patterns and Playwright documentation on first generation, guarded by an idempotent marker in the evidence folder.

- **What is learned.** `src/rag_learn.py` learns locator patterns from passing evidence steps only, plus contrastive negatives from failed steps. Learned locators are tagged with a one-way site hash. A named project sets both the workspace and the RAG scope `scope:<project>` (`src/project.py`), so learning follows a project across a new host or port; an unset project keeps the legacy `host[:port]` identity and `default` workspace.
- **Flow memory.** `src/flow_memory.py` learns navigation shapes from passing runs as normalized route transitions; raw URLs, story text and credentials are never stored. Flow memory fills gaps only after site-specific resolution fails and is not a known destination for the navigation rule.
- **Switches and tools.** `RAG_ENABLED=0` turns RAG off; per-part switches `RAG_GOLDEN`, `RAG_DOC_CHUNKS`, `RAG_LEARNED` and `RAG_NEGATIVES` isolate a part, and invalid values are refused. The UI **Learning Data** expander shows and clears learned locators and page flows separately. `scripts/rag_ingest.py` supports `--bundled`, `--stats`, `--prune-learned`, `--dump`, `--load` and `--merge`.

## 8. Licensing, tiers and usage

`src/licensing/tiers.py` holds the one tier table. Published tiers are Free and Pro; retired keys stay resolvable so an issued licence verifies but is never sold. `src/licensing/entitlement.py` settles one decision for every surface: the tier controls what features run, and the update window controls which versions may run.
A key is activated once through the relay, checked again only when a new version is installed, and the stored licence is read offline in between. One key covers one machine. A version released after the 12-month update window refuses to start; the held version keeps its tier.

| | Free | Pro |
|---|---|---|
| Core generation, learning, self-healing, evidence export | Yes | Yes |
| Browser UI and interactive CLI | Yes | Yes |
| Jira-ready Markdown report | - | Yes |
| Page Object Model mode | - | Yes |
| Local headless `tancat run` and `tancat run-tests` | - | Yes |
| Runs and evidence exports (rolling 30 days) | 5 runs, 3 exports | Unlimited |

Gates read this one entitlement layer: `src/usage_meter.py` counts executions from the ledger and exports from `.usage_ledger.json`, blocks new runs at the 5-run cap and CSV/NDJSON/JUnit evidence exports at the 3-export cap, and `assert_export_allowed` refuses the Jira-ready Markdown report on Free outright; it also exposes `pom_allowed()`, `jira_key_allowed()`, `ci_runs_allowed()` and `ci_runs_refusal()`.
`PipelineRunService` refuses a run, `src/evidence_export.py` refuses an export, `src/pipeline_report_service.py` omits the Jira-ready report, and `src/cli/headless.py` and `src/cli/run_tests.py` refuse local headless commands with exit code 2 when Pro is absent.
`AITEST_FREE_TIER_RUNS`, `AITEST_FREE_TIER_EXPORTS` and `AITEST_TIERS_JSON` tune limits or claims; `AITEST_ENFORCE_FREE_TIER=0` is the self-hoster override. See [licensing and tiers](user/reference/licensing.md).

## 9. Model providers and discovery

`src/provider_config.py` defines the supported providers: Ollama, LM Studio, local OpenAI-compatible (`openai-local`), OpenAI, Azure OpenAI, OpenAI-compatible cloud, OpenRouter and OpenCode Go. Providers share one factory in `src/llm_providers/__init__.py` and one health client in `src/llm_health.py`.

The explicit `openai-local` default address remains `http://localhost:8080`. Current upstream llama.cpp defaults to port 9931; TanCat supports both. First start probes loopback only when no provider is saved or set: llama.cpp on `127.0.0.1:8080` then `127.0.0.1:9931`, Ollama on `127.0.0.1:11434` and LM Studio on `127.0.0.1:1234`, one second each.
`tancat check-llm` and `tancat run` also probe 8080 then 9931 for a default `openai-local` address; an explicit flag, saved address or environment address is used untouched. `src/doctor.py` and `src/llm_discovery.py` share this probe. See [configure your LLM](user/getting-started/configure-llm.md).

## 10. Install, update and diagnostics

`scripts/installer/bootstrap.ps1` is the Windows installer bootstrap used by `TanCat-Setup.exe` (`scripts/installer/tancat.iss`): per-user install, Start menu shortcut, user PATH entry, `uv tool install --python 3.14 "tancat[pdf,ocr]"`, `tancat install-browser`, then start or reuse `tancat ui` on a free port and open the browser. It logs under `%LOCALAPPDATA%\TanCat\logs`. `tancat doctor` is a separate diagnostic command the user can run afterwards.
The uninstaller stops the app, removes only what it installed, and asks before deleting `%LOCALAPPDATA%\TanCat`; the default is to keep licence and settings, and it never deletes workspaces or artefacts. See [installer notes](../scripts/installer/README.md) and [install](user/getting-started/install.md).

`src/doctor.py` runs seven checks (uv, python, browser, model, licence, workspace, ui-port), each `OK` or `FAIL` with a fix, and returns 0 only when all pass. `tancat install-browser` installs the Chromium build matching the installed Playwright.
`src/version_check.py` asks PyPI at most once per 24 hours, with a two-second timeout, silent on failure, identity-checked against this package, and switchable with `tancat config set update_check off` or `AITEST_UPDATE_CHECK=0`. There is no automatic upgrade; `tancat update --check` is the manual check and `tancat update` prints the upgrade path.
State from the earlier data folder is migrated once at start-up by `src/secure_config.py`.

## 11. CLI interactive and headless

`src/cli/main.py` dispatches `tancat` (interactive menu) and the explicit subcommands `run`, `run-tests`, `check-llm`, `ui`, `install-browser`, plus the pre-argparse `licence`, `config`, `update` and `doctor` handlers.
The interactive CLI and Streamlit UI share saved settings, project workspace and learning through `src/cli/session.py`, `src/settings_store.py` and `src/project.py`.

`tancat run` is generate-only headless (`src/cli/headless.py`): staging-safe URL allow-list by default, `--danger-zone` or `--allowed-domains` to extend, SSRF guard always underneath, `--workspace`, `--json`, `--pom`/`--no-pom`, `--consent-mode`, provider flags and `--story` (inline story text or a markdown file path).
Exit codes are 0 success, 1 generation failure, 2 configuration or Pro refusal. Ignore-file parsing lives in `src/ci_ignore.py`: it validates entries and `tancat run` loads and counts them (`ignores loaded: N`); matching is not implemented, so nothing calls it on a run's results and an ignored failure still fails.
`tancat run-tests <package>` runs a saved package through the same run service; exit codes are 0, pytest's own non-zero code, 2 for configuration or Pro refusal, and 3 for a free-tier limit refusal.

## 12. Deferred Action and CI integration

The GitHub Action (`action.yml`, `action/entrypoint.sh`) and the GitLab template (`ci/gitlab-ci.template.yml`) are **deferred from v1.0.0 and are not shipped features**. `docs/ci.md` is kept as a development reference only. Customer docs and the landing pages do not advertise Action or CI setup.
Local `tancat run` and `tancat run-tests` are the supported headless surface. See the [deferred CI/CD reference](ci.md) for the development-only details.

## 13. Component map

| Area | Main components |
|---|---|
| UI | `src/ui/streamlit_app.py`, `src/ui_pipeline.py`, `src/ui/` panels |
| CLI | `src/cli/main.py`, `src/cli/headless.py`, `src/cli/run_tests.py`, `src/cli/pipeline_runner.py` |
| Pipeline | `src/orchestrator.py`, `src/test_generator.py`, `src/placeholder_orchestrator.py`, `src/pipeline_writer.py` |
| Scraping | `src/scraper.py`, `src/journey_scraper.py`, `src/stateful_scraper.py`, `src/accessibility_enricher.py` |
| Resolution | `src/element_matcher.py`, `src/placeholder_resolver.py`, `src/semantic_candidate_ranker.py`, `src/prerequisite_injector.py` |
| Post-process | `src/code_postprocessor.py`, `src/code_validator.py`, `src/test_structure_assembler.py`, `src/export_service.py` |
| Run and reports | `src/pipeline_run_service.py`, `src/sqlite_persistence.py`, `src/package_report.py`, `src/report_formats.py`, `src/evidence_index.py`, `src/evidence_export.py` |
| Evidence | `src/evidence_tracker.py`, `src/credential_redaction.py`, `src/evidence_image.py`, `src/generated_conftest.py` |
| Repair | `src/self_healing.py`, `src/locator_repair.py`, `src/failure_classifier.py` |
| Learning | `src/rag_store.py`, `src/rag_retriever.py`, `src/rag_learn.py`, `src/flow_memory.py`, `src/project.py` |
| Licence and usage | `src/licensing/tiers.py`, `src/licensing/entitlement.py`, `src/licensing/activation.py`, `src/usage_meter.py` |
| Platform | `src/paths.py`, `src/storage.py`, `src/secure_config.py`, `src/doctor.py`, `src/version_check.py`, `src/url_guard.py` |
| Models | `src/provider_config.py`, `src/llm_discovery.py`, `src/llm_health.py`, `src/llm_providers/__init__.py` |

For generated call-flow diagrams, run `graphify update .` locally; the output is not committed. Detailed per-module reference is under [module docs](../markdown_docs/src/README.md).

## 14. Cross-cutting invariants

- Skeleton prompts never carry real locators; placeholder resolution and repair may send scraped candidate selectors and failing test code to the LLM, and every generated selector comes from a scraped element or a verified repair.
- A weak match is a skip, not a guessed selector. A navigation needs a known destination.
- Evidence and screenshots never persist typed secrets; redaction runs before capture.
- Staging URL allow-list and SSRF guard protect target access; the four outbound destinations above are the egress boundary.
- Free and Pro gates all read the entitlement layer; local headless runs require Pro.
- Generated tests are sync pytest with the shipped conftest; Python 3.14 and `uv` are the supported toolchain.
- The public CI Action/GitLab surface is deferred from v1.0.0.

## 15. Where to read next

- [README](../README.md) and [contributor guide](../CONTRIBUTING.md)
- [User docs](user/index.md), [pipeline](user/guides/pipeline.md), [skips](user/guides/skips.md), [evidence](user/guides/evidence.md), [CLI and headless](user/guides/cli-and-ci.md), [licensing](user/reference/licensing.md), [administrator setup](user/reference/administrator-setup.md)
- [Egress audit](security/egress-audit.md), [eval guide](eval.md), [parity](parity.md), [deferred CI/CD reference](ci.md)
- Per-module docs: [markdown_docs/src/README.md](../markdown_docs/src/README.md)
