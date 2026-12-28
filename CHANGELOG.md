# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Version numbers follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### Fixed
- **CI action runs with quiet pytest arguments keep their real test results.** The default `pytest-args` value (`-q --tb=short`) hides per-test console lines, so the run service now reads pytest's own JUnit XML when the console result is missing or incomplete; the product JUnit and CI report keep every test and outcome instead of reporting 0 tests. An empty result can no longer overwrite a real pytest JUnit. (`tests/test_ci_quiet_junit_truth.py`) (2026-12-28, t-2330, j-0572)
- **Fresh Windows installs now pick Python 3.14 instead of 3.15.** `pyproject.toml` caps `requires-python` at `>=3.14,<3.15` (with `uv.lock`'s header matching) because `faiss-cpu` ships cp314 wheels only; a clean `uv tool install tancat` no longer selects Python 3.15 and fails resolving faiss-cpu. The installer now reports uv's real `No solution found` line instead of blaming a proxy or firewall, and the README, docs, landing page, install PDF and licence PDF source say Python 3.14. (2026-12-27, t-2327, j-0571)

### Added
- **The CLI and CI are now easy to find from the browser UI and the user docs.** A new user guide, `docs/user/guides/cli-and-ci.md`, covers the interactive CLI, `tancat run`, `tancat run-tests`, `tancat doctor`, `tancat check-llm`, `tancat licence`, when to use the CLI versus the browser UI, licence-file setup with `TANCAT_LICENCE_FILE`, and a GitHub Actions example using `tancat-ai/tancat@v1` with a link to the full `docs/ci.md` reference. The install, first-run, licensing CI, support, index and landing install pages link to it, and the Streamlit sidebar footer now carries visible Documentation and CLI and CI guide links to `https://tancat.dev/docs/`. (2026-12-27, t-2315, j-0568)

### Fixed
- **Settings > Browser & OCR and Data & storage no longer show a placeholder browser folder or environment-variable jargon in the normal view.** The Browser folder line appears only when PLAYWRIGHT_BROWSERS_PATH is actually set, with the real path. The OCR_BACKEND, PLAYWRIGHT_BROWSERS_PATH, TANCAT_STORAGE_ROOT and TANCAT_ARTEFACTS_ROOT notes now sit in a collapsed "Advanced: environment variables (IT / air-gapped setups)" expander with one plain sentence that normal use does not need them; Data & storage keeps its path captions and the plain read-only sentence. The OCR select, its explanation and the env overrides are unchanged. (2026-12-26, t-2306, t-2309, j-0567)
- **One journey action contract across the UI, CLI and executor.** Canonical actions are `navigate` (`goto` alias), `click`, `fill`, `wait` and `capture` (`scrape` alias). Every action offered by the UI and CLI now saves and runs through the same validator; the executor handles `scrape` like `capture` and rejects an unknown action with a clear failure instead of silently ignoring it. Saved journey steps now round-trip every field, including the link preference and timeout, and the wait action honors the UI duration field. (2026-12-26, t-2296, j-0563)
- **Saved settings and headless flags now follow one precedence.** For `pom_mode` and `consent_mode`, an explicit `tancat run` flag (`--pom` / `--no-pom` or `--consent-mode`) wins over the saved UI/CLI setting, and the saved setting wins over the default (flat off; auto-dismiss). Plan Type/Source kind and Test Table Action hint are labelled as metadata/hints, Intent as a fallback hint, the URL-source singleton menu is gone, and `Remove saved key` returns to the menu cleanly. (2026-12-26, t-2298, j-0565)
- **Consent handling now does what each option says.** Consent Handling offers only `auto-dismiss` (default, closes consent banners automatically) and `leave-as-is`; the unused `test-consent-flow` option is removed. `leave-as-is` keeps consent banners on screen during generation scrapes and generated test runs, while `auto-dismiss` continues to close them. (2026-12-26, t-2287, j-0561)

---

## [1.0.0] - 2026-12-26

### Added
- **The app keeps its local state in one folder and generated work in a visible project folder.** State (licence, settings, run history, RAG and flow memory) lives in `%LOCALAPPDATA%\TanCat` on Windows (`~/.local/share/TanCat` elsewhere) and generated tests, runs, evidence and reports default to `Documents\TanCat` (`~/TanCat` elsewhere). `TANCAT_ARTEFACTS_ROOT` moves the generated-work folder; `TANCAT_WORKSPACE` selects a project workspace; `TANCAT_STORAGE_ROOT` (or `AITEST_STORAGE_ROOT`) keeps both under one root; `TANCAT_LICENCE_FILE` points at another licence file. `tancat doctor` and the Test Generator use the same artefact root, and the docs and uninstaller describe the split. Existing flat packages are left where they are. (2026-12-21, t-2142, t-2144, j-0411)
- **Run history keeps every execution, including reruns.** The workspace `run_results.sqlite` now has an execution ledger, so running the same package again adds a history entry instead of replacing the previous result and flaky-test history survives. Tests cover repeat runs, per-execution results and the existing latest-snapshot readers. (2026-12-21, t-2150, t-2148)
- **`tancat run-tests <PACKAGE> [--test NAME] [--json]` runs a saved suite from the command line.** It uses the same single run service as the UI, enforces the free-tier run limit, records the run and exits with pytest's own status (`0` passed, `3` refused by the limit, `2` not a package). The UI run path now counts once per run. (2026-12-12, t-1783)
- **`tancat doctor` checks a machine and names the command that fixes a problem.** Seven checks cover uv, the Python and install type, the Chromium build Playwright uses, the model endpoint, the licence and update window, the workspace folder and the UI port; `--json` returns the same checks for the installer and CI. A free install passes; only a broken licence or unusable install fails. (2026-12-09, t-1649)
- **Learned patterns can be exported, merged and restored.** `scripts/rag_ingest.py --dump PATH`, `--load PATH` and `--merge PATH` write and read a versioned NDJSON file with vectors, so moving or rebuilding a store keeps learned rows without re-embedding. A load refuses a non-empty store; a merge skips rows already present and never invents a duplicate; an incomplete read raises and writes nothing. (2026-12-09, t-1666, t-1674, t-1676, t-1678)
- **A field reused for several criteria is reported.** When one selector answers two or more materially different criteria (for example a field used for postcode, scheme and overnight location), the run summary, evidence sidecar and Scrape Summary show the selector and criteria. It is a report for the tester; it adds no gate and no automatic change. (2026-12-09, t-1656)
- **The app now offers `opencode-go` and other cloud endpoints through one provider path.** The provider list includes `OpenCode Go (cloud)` and the app can send per-provider headers (flags, saved setting or `AITEST_LLM_HEADERS`) and shows each provider's own key field. `tancat check-llm`, `tancat run` and the sidebar show the provider and model in use; `tancat --version` names the provider and model from the last run. (2026-12-12, t-1790, t-1793, t-1796, t-1797)
- **An evidence bundle can be made from the command line.** `python -m cli.evidence_cli bundle --package DIR` zips the run's evidence files with relative paths, writes through a temporary file and prints the file count and size; a missing or empty evidence folder is refused with one sentence. (2026-12-12, t-1804)
- **The user docs explain how to ask for a refund.** `docs/user/reference/licensing.md` gives the support email, what to include (order email or the first and last groups of the licence key, purchase date and what went wrong), and links the terms of use for the 30-day request window and policy. It names Creem as merchant of record (with its link), says a refund returns by the original payment method, and says a refunded licence key is disabled in the store without making any statement about the installed copy. (2026-12-23, t-2185, t-2190)
- **Generated packages are self-contained and carry their conftest.** The writer copies the conftest beside the generated tests inside the package and no longer relies on a shared copy at the storage root; an existing conftest is kept. The template ships inside the wheel, so a package copied to another machine still resolves the evidence fixture and its timeouts. (2026-12-11, t-1769; 2026-12-14, t-1881, t-1884)
- **The app can be installed and started as a tool and ships inside the package.** `tancat ui` starts the Streamlit app on port 8501 (or `TANCAT_UI_PORT`), `tancat install-browser` installs Chromium with a plain explanation, and the wheel contains the app module and logo. `install.md`, the landing install page and the Pro install PDF lead with `uv tool install tancat`, `tancat install-browser` and `tancat ui`; the clone path stays for working on the code. (2026-12-09, j-0360)
- **A first start looks for a local model instead of showing a settings form.** `src/llm_discovery.py` probes llama.cpp, Ollama and LM Studio on loopback for one second each, offers what it found with `Use it` / `Choose my own`, and otherwise points at the configure page in one sentence. It runs once per session, never touches the network beyond loopback and is skipped when a provider is already configured. (2026-12-09, t-1633)
- **Document input mode reads PDF and Markdown specifications.** Uploaded documents are parsed through pluggable OCR backends, with a quality summary that distinguishes full, partial and skipped pages and explains why a page could not be read. (2026-08-17 to 2026-10-13)
- **The product can learn from passing runs and reuse navigation and locator knowledge.** The RAG store and Flow Memory learn verified locators and page flows from evidence, scoped by site or project (AI-042, AI-045 and related work). The sidebar shows learned counts and can clear learned data; the bundled golden pack and document pack are seeded locally. (2026-08-10 to 2026-09-06)
- **Self-healing handles failed steps after a test run.** It classifies failures, proposes or applies a patch, re-runs to verify the repair and writes a receipt; the work is bounded so a stuck page cannot run forever. (2026-08-10 to 2026-12-11)
- **Evidence screenshots redact typed credentials.** Passwords and secrets entered into generated tests are masked before screenshots are saved, so evidence can be shared without exposing credentials. (2026-08-25)
- **The egress guard and published audit record the product's outbound calls.** The SSRF guard blocks unsafe schemes and metadata addresses while allowing loopback for local mocks; the egress audit is run in CI and published in `docs/security/egress-audit.md`. (2026-08-17)
- **A GitHub Action, GitLab include template and Docker action can generate and run tests in CI.** The action generates tests on a runner, runs pytest, comments the result and fails on a failed run; the GitLab include and Docker action provide the same path on other runners. (2026-08-13 to 2026-08-15)
- **The public website and user docs gained trust, pricing and product pages.** The site now has a styled 404 page, Open Graph cards, product screenshots, a trust page with the egress summary, pricing and terms pages, and user docs built with MkDocs. (2026-09-08 to 2026-10-13)
- **The UI has three pages: Test Generator, Run & Fix, and Evidence & Reports.** Run & Fix runs a package and shows per-test results with plain statuses; Evidence & Reports shows per-test records, screenshots, heatmaps, durations, run history and saved-package comparison. (2026-08-06)
- **Compare Runs shows per-test changes between two runs of a package.** A table names each test, its status in both runs and whether it was fixed, regressed or changed, with totals for changed, fixed and regressed tests. (2026-08-06)
- **The Living Test Plan and Test Table let the tester review and edit conditions before a run.** The plan gate keeps, adds or drops derived conditions; the Test Table expands them into rows with progress feedback. (2026-08-06 to 2026-09-18)
- **Credential profiles and interactive locator repair help with authenticated sites.** A saved credential profile can log a journey in before scraping, and the Fix Locator flow lets the tester click the right element and records the repair for future runs. (2026-08-06 to 2026-08-13)

### Changed
- **The sidebar now leads with the model and the pages to scrape and folds the rest away.** `Model` (provider, URL, model, Check My LLM) and `Pages To Scrape` come first, followed by the Test Structure toggle; `Advanced Settings`, `Learning Data`, `Saved Packages` and `License & Usage` are collapsed expanders at the bottom. The duplicate Settings / App Settings titles are gone, the OCR picker is labelled `How PDFs are read`, the Project field is `Project name`, learned-locator and page-flow counts use plain words, and the opencode-go and no-model notes use plain names and shorter sentences. Saved-package controls read `Run All Saved Tests`, `Choose a saved package`, `Load Saved Package` and `Re-run Saved Package`. Measured on a seeded temp root at 1440 x 900, the sidebar content height fell from 2575 px to 1544 px; Load Saved Package still fills Run & Fix / Evidence, not the Test Generator fields, and the Page Object Model default is unchanged. (2026-12-23, t-2201, j-0526)
- **The Test Generator first screen has a dark sans-serif theme, a smaller logo header and a clearer primary Run button.** The requirements box sits in a bordered card, the primary action carries a play icon, and the header spacing and title scale were aligned while wording stayed the same. (2026-12-17 and 2026-12-23)
- **The Run & Fix page leads with the suite and run actions and makes results scannable.** The suite identity line shows package name, run id and date, test count and a short path, with the full path and a pointer to Saved Packages / Test Generator in a collapsed `Suite details and how to change it` expander. Run actions come first, then outcome counts, a word-status results table and readable failure cards; generated code, the pytest command and supporting evidence sit in collapsed expanders. (2026-12-17, 2026-12-23, j-0467, t-2203)
- **The Evidence page and exported reports use plain labels and tell the truth about status.** Statuses use words (`Passed`, `Failed`, `Skipped`, `Partial pass`), skipped tests read `SKIPPED` with their reason, and a failed step is never reported as passed or verified. Heatmaps, overlays and legends explain what they count, failed points without a position are kept, the health trend uses one pass-rate definition, and the per-test record comes before the dashboard. (2026-12-16 to 2026-12-23, j-0455, j-0462, t-1951, j-0521)
- **The Suite Heatmap shows steps that ran after an earlier failure in an amber After failure bucket, not as Passed.** The Checks by result counts, table column, filter button, legend and tooltip keep these post-failure steps separate, and the Heatmap page and HTML report explain the rule; the Jira Markdown report adds one line naming how many steps ran after a failure and were not counted as passes. Test outcomes, JUnit and other evidence exports are unchanged. (2026-12-24, j-0534)
- **Remaining UI pages use Material icons and plain status words.** Saved Packages, Compare Runs, Journey, downloads and results tables no longer use emoji labels or raw technical words; failure cards and bug reports humanise raw error text and drop unrelated locator suggestions. (2026-12-23, j-0521)
- **Single-test run history shows the package and its scope.** Each row has run date, package (name and run date), status, duration and error; when a test exists in two or more packages a Scope control switches between `All packages` and `This package`. Data comes from the workspace run ledger, with legacy dates formatted readably. (2026-12-24, j-0531)
- **Compare Runs lists runs from the active storage location.** The picker reads the active artefacts root (default `runs/` and named workspaces), lists only runs with a readable `package/run.json`, and shows date, story, site, workspace, result and run id with Story, Site, Workspace and Result filters and Run A and Run B selectors; the empty state names the folder it looked in. (2026-12-23, t-2213)
- **A run now lives in its own folder, and its evidence is beside the package.** Generated runs write `runs/<run-id>/package` with `run.json`, and evidence in the sibling `runs/<run-id>/evidence` folder. Exports, reports, bundles, JUnit, run history and the Evidence page read through one path resolver; old flat packages remain readable. (2026-12-16 to 2026-12-21, t-1965, j-0447, j-0445, t-1951)
- **The Jira issue export tells the same story on the menu, the UI and a headless run.** All three surfaces use one project-key rule (flag, then the saved setting, then `TEST`) and write the same Jira report header; a refused Jira export is explained in a sentence on every surface, CI writes no Jira report, and a written Jira report counts once in the usage ledger. (2026-12-16, t-1970)
- **The report formerly called the Jira export is now Jira-ready Markdown.** The report header, UI download label and help, CLI help and refusal, usage-meter prompts, landing/pricing pages, README and user docs use the Jira-ready Markdown name and say to paste or attach it into a Jira issue; the header states that Jira Cloud does not import the file automatically. The entitlement gate, project-key rule and metering are unchanged. (2026-12-24, j-0537, j-0540)
- **The GitHub Action's run report and JUnit XML use the product's own run facts.** The action keeps the run id, totals, per-test status and duration and writes the same JUnit layout and logs as a local run instead of a separate fallback. (2026-12-16, j-0452)
- **The free tier now allows 5 runs and 3 evidence exports per rolling 30 days.** The limits live in one place, the sidebar and `tancat licence status` say how many runs/exports remain and when the next slot returns, and the pricing, terms, docs and tests read the same numbers. (2026-12-08, t-1631)
- **The licence is one machine per key and has an explicit update window.** The terms and tests use one licence per machine; updates are included for 12 months and the window is checked from the signed licence certificate at update/startup. A closed update window refuses only a newer build while keeping the paid tier and features for the version the buyer holds. (2026-12-10, 2026-12-11, t-1708, t-1736, t-1753)
- **The licence files and settings use the product's own names and paths.** The four documented user-facing settings are `TANCAT_WORKSPACE`, `TANCAT_RAG_SCOPE`, `TANCAT_LICENCE_FILE` and `TANCAT_UI_PORT`; the old spellings for those four are gone with no fallback. The uninstaller now asks about the data folder after Inno's own confirmation, names the folder it will delete and says the licence and saved settings are included. (2026-12-13, j-0411, j-0406)
- **The sales and support copy matches the approved licence and honest claims.** Support is email from the developer with a two-working-day reply aim in UK business hours; the pricing card no longer promises to set up a customer's environment, and landing copy, egress notes, image attribution and the licence wording were corrected together. (2026-10-13 to 2026-11-29, t-1554, t-0803, t-0770 to t-0773)
- **The landing hero uses the defensible positioning sentence.** The home page says "TanCat turns your user story into Playwright tests you can run, without writing Playwright: you review the plan in plain English, and the evidence report shows what each test actually checked." The claim is registered in `docs/implementation/landing-claims.json` (row `c85`) with its source files and no promise of perfect tests or no-skills claims. (2026-12-23, t-2197)
- **The README and package metadata describe the product a buyer gets.** The repository description, website, topics and README now explain what TanCat does, its install and licensing, and link internal files by absolute URL; the README no longer claims the product is purely offline when a cloud provider is configured. (2026-12-11, t-1757)
- **Evidence screenshots are lossless WebP and capture is faster.** The default format moved from PNG to lossless WebP, cutting evidence size roughly in half while keeping screenshots readable; capture re-encoding was reduced about four times. Evidence files are cleaned on rerun so stale screenshots from earlier runs do not remain. (2026-09-11, 2026-09-21, 2026-12-21, j-0500)
- **The generated suite and its report are refreshed after a run.** A generated package no longer keeps its generation-time report: after a run the report, local JSON/markdown, manifest run counts and evidence paths are refreshed from the run's own results, and a skipped test with a failed step is reported as failed with a note. (2026-12-15, 2026-12-16, j-0439, j-0445)
- **The doctor, the Test Generator and the installer follow the artefacts root and report honest install state.** `tancat doctor` uses the artefact root, reports the exact fix command and checks browser launch through Playwright itself; the Windows installer page points at the current `TanCat-Setup.exe` update rather than `pip`/`uv`. (2026-12-13 to 2026-12-21, t-1822, t-2144)
- **Document and OCR handling has clearer outcomes.** Scanned PDFs are read through the local OCR backends, GPU OCR is hidden when unavailable, PDF ingestion distinguishes full, partial, empty and skipped pages, and the OCR engine in use is named. The bundled OCR model runs on the PyTorch engine and is recorded as MIT. (2026-08-24 to 2026-10-13)
- **The resolver stops guessing where to go.** Navigation only targets a destination the user gave or the browser actually reached; guessed URL candidates, dead-page links and keyword URL transitions are removed or blocked, and page-state assertions check the observed landing page. (2026-07-23 to 2026-10-23)
- **Generated assertions use the criterion's real expected value.** Page-fact checks read the searched value from the criterion, `assert_value` and `assert_count` receive their required expected argument, and an exact-value check uses only data-like values from the resolver or an earlier step, never the criterion sentence itself. (2026-12-15, 2026-12-22, 2026-12-23, t-1908, t-1929, t-2175, t-2179)
- **The verdict knows which element and action a check covered.** The element's section heading and the preceding action travel into the correspondence verdict, so an element in the wrong section can be marked unverified instead of green; the walk records visibility instead of forcing hidden sections open. (2026-12-15, 2026-12-16, t-1908, t-1914, t-1917, t-1929)
- **An action on a hidden or disabled control is refused, and the walk handles slow or blocked pages better.** The walker records disabled state, refuses to click hidden or disabled targets, waits boundedly for a control to become usable, stops on an ad takeover and does not emit a check the walk never observed. A generated package carries its timings and conftest with it. (2026-12-11 to 2026-12-16, t-1764, t-1915, t-1929, t-1936)
- **The app no longer loses a root URL or mis-clicks an entry URL.** An entry-URL GOTO resolves as a navigate action, not a home-link click, and URL matching accepts the trailing-slash forms sites use. (2026-12-17, 2026-12-18, t-2081)
- **Providers are labelled and chosen with their own endpoint and model.** Selecting a provider uses that provider's base URL and model defaults unless explicitly overridden, key warnings use the provider's display name, the provider precedence is shown in help and `--version`, and cloud provider keys are read from each provider's own environment variable. (2026-12-12, t-1790, t-1793, t-1797)
- **The Windows installer and release assets use the product's current name and paths.** The uninstaller asks in the right order and names `%LOCALAPPDATA%\TanCat`; the release fingerprint record names the shipped version and the installer guard rejects stale versioned assets. (2026-12-13 to 2026-12-19, j-0411, j-0406, j-0490)

### Fixed
- **A rerun keeps the full package result and the previous evidence intact.** Subset, no-match, failed-only and self-heal runs no longer overwrite the full suite result; evidence bytes, report URLs and heatmaps stay scoped to the run, old screenshots are removed when a rerun replaces them, and run folders claim unique ids even for two runs in the same second. Re-running the same package updates its run row by run id instead of failing as a duplicate. (2026-12-21, t-2158, t-2165, t-2148, j-0500)
- **Exports are charged only after a successful write, and identical repeats count once.** A failed export leaves no partial file and no meter charge; repeating the same format, destination and content (including a Jira rebuild with the same content) does not spend another export, while changed bytes do. (2026-12-21, t-2160)
- **One failed step is no longer hidden by a skip or a green status.** Across the conftest, reports, HTML, evidence cards and run history a failed step makes the test failed; a skipped test with a failed step says so, and skipped tests show `SKIPPED` with their reason instead of `PASSED`. (2026-12-16 to 2026-12-19, d-0304, j-0445, j-0489, j-0491)
- **Reports, manifests and evidence links point at the run's real files.** After a run the report rows, coverage status, durations, skipped reasons, test names and manifest counts are rebuilt from the run's results; report and evidence links resolve through the run's package/evidence folders, including for old packages. (2026-12-15 to 2026-12-17, j-0439, j-0445, j-0447, t-1965)
- **A re-run refreshes an existing Jira-ready Markdown report.** `refresh_package_after_run` now regenerates `report_jira.md` from the run's own results, keeping its `Project:` header and manifest entry, instead of leaving the generation-time report stale; a package without an existing report is left without one, so the report gate is unchanged. (2026-12-24, j-0537, j-0540)
- **JUnit XML and evidence exports carry the real test and real traceability refs.** JUnit XML now includes the required suite timestamp and hostname, a stable module classname and file, typed failure and error elements whose counts match, XML-safe text, traceability properties and opt-in attachment markers; reports, CSV, NDJSON and JUnit show the real condition, story, criterion, node id and file instead of a synthetic `TC-001` id. (2026-12-24, j-0538)
- **The Evidence page finds fresh runs and shows what actually happened.** It discovers `runs/<run-id>/evidence`, keeps failed and skipped checks with no element position, draws one block per document layout, names the pass-rate definition and separates `Tester Confirmed` from `All Tests Passing`; interactive heatmaps and overlays render inside iframes. The evidence index keeps one row per sidecar, drops duplicates and deleted sidecars, `search --rerun` resolves run-layout packages, and a failed report names the real check kind. (2026-12-16 to 2026-12-23, t-1951, j-0455, j-0462, j-0499, t-1986)
- **RAG and flow storage do not duplicate or lose learned data.** Bundled golden patterns and document chunks are seeded with stable keys, repeated forced seeds leave counts unchanged, legacy golden rows are rekeyed in place, and a dead Milvus channel is rebuilt once for the next operation. (2026-12-09 to 2026-12-22, t-1666, t-2152, t-2150, t-2169)
- **The licence survives renewal, expiry and release cases.** A licence validated once no longer fails at the next load; a closed update window keeps the paid tier for the version held; a key past its expiry drops to Free; releasing a refused record works and names the email when it cannot; and an unreachable relay says release, not update check. (2026-11-28 to 2026-12-11, t-1753, t-1755, t-1760, t-1708, t-1718, t-1721)
- **A failed repair says why and leaves the code as it was.** A repair always ends within its run bound, restores the original file bytes on failure or timeout, records the failing test and message in `adaptation.json`, and no longer patches unrelated lines of a selector table. (2026-12-11, t-1763, d-0254, t-1787)
- **Self-heal and manual Fix Locator keep a patch only when the test passes again.** Automatic self-heal and manual codegen repair snapshot the test bytes, re-run the exact test under bounded 120s per-test / 300s wall limits with process-tree kill, keep and learn a locator only after a passing verification, and restore the original bytes on failure, skip, timeout or collection error. Each automatic attempt writes an `adaptation.json`-style receipt with applied and reverted counts; the UI shows Reverted and honest fixed/remaining counts, offers a revert for a kept manual fix, and no longer shows 'All tests already pass' or hides a run error on timeout or collection failure. Skip repair derives the step's action or refuses unknown/value actions instead of writing `.click()` and asking the user to edit it. (2026-12-24, t-2243)
- **Generated tests are bounded and report the bound they hit.** Evidence probes and actions have timeouts, a stuck page stops instead of waiting 30 seconds per probe, and generated code may not emit `timeout=0` or `time.sleep`. (2026-12-11, t-1764, d-0252)
- **Generated tests and facts match the page.** Price text accepts common currency forms, product names and prices target their own elements, page-state checks use the observed landing page, and normal element matching no longer picks container elements or guess destinations. (2026-08-17 to 2026-12-17, t-0754, t-0803, j-0466, t-2081)
- **Windows runs no longer crash on non-UTF-8 pytest output.** Run & Fix, Self-Heal and report paths decode subprocess output explicitly with replacement instead of raising a cp1252 error. (2026-10-12 to 2026-12-11, t-0714, t-0717)
- **The install PDF no longer embeds Microsoft fonts, and licence records stay current.** The install/licence PDF uses bundled open-licence fonts; the dependency licence record is regenerated and checked by a guard. (2026-10-11, t-0653, t-0671)
- **The installer no longer stops at an unknown Inno constant.** The uninstall prompt no longer uses the unknown `{userprofile}` constant, and a guard rejects any unknown Inno constant before the installer is built. (2026-12-13, j-0406, d-0260)
- **The tool's own package and version checks read the right place.** `tancat --version` reads the last run from the run layout and legacy packages; the release date record matches the installed version; and an installed Windows app points at the new `TanCat-Setup.exe` rather than `pip`/`uv`. (2026-12-15 to 2026-12-17, t-2000)
- **A run's package manifest lists each page object once.** Duplicate page-object paths are removed from the manifest and saved-package tests isolate the run layout. (2026-12-19, d-0298)
- **The doctor checks the browser that Playwright actually launches.** It reports a missing headless browser or helper with the exact file names and the `tancat doctor` fix, and its model probe costs about one second per endpoint instead of a 21-second wait. (2026-12-13, t-1822)
- **The licence relay and the store are reached at their real addresses.** The shipped relay default points at the deployed Worker and the live store, and the release gate accepts only the store's `not_recognised` refusal for an unknown key before publishing. (2026-11-28 to 2026-12-03, t-1540, t-1542, t-1614)
- **Captured evidence is truthful for clicks, navigation and overlays.** A click with no observed navigation, a dead locator after navigation, a modal overlay, a trailing-slash URL, a `select` fill and a confirmation modal no longer produce silent false passes or crashes. (2026-08-06 to 2026-12-15)
- **The e2e runner finishes and explains skipped or failed checks.** Visibility checks stop waiting on vanished selectors, skip insertion stays inside each test, failed checks name the check kind, and e2e skip causes are reduced. (2026-12-18 to 2026-12-19, j-0483, j-0484)

### Removed
- **The Load baseline starter preset is removed.** The sidebar button, the baseline constants, the CLI menu entries and their tests are gone; the product no longer offers a pre-filled example story preset. (2026-10-10, t-0597)
- **Guessed-URL navigation paths are removed.** The resolver no longer probes guessed URLs or navigates to a page name it cannot tie to the requirement or to an observed browser transition. (2026-10-23, t-0877, B-093)
- **The old spellings of the four documented settings are removed.** The settings are `TANCAT_WORKSPACE`, `TANCAT_RAG_SCOPE`, `TANCAT_LICENCE_FILE` and `TANCAT_UI_PORT`; the earlier names for those four have no fallback. (2026-12-13, j-0411)

## [0.1.2] - 2026-11-29

### Fixed
- **The package's default relay address is the deployed relay, and a release refuses to publish if that address stops answering (2026-11-28, j-0323, t-1540, t-1542, d-0179):** the wheel shipped `https://licence.tancat.dev`, a host with no DNS record, so `tancat licence activate` could not reach the licence service at all; it now ships `https://tancat-licence-relay.licence-relay.workers.dev`, the deployed Worker, and `AITEST_LICENCE_RELAY_URL` still overrides it. The release workflow now runs `scripts/check_relay_reachable.py` in its build job: it asks that address for the store's refusal of an unknown key (`not_recognised`), and stops the release on a DNS, TLS or timeout failure, a non-JSON answer, a 200, `upstream_error`, or `not_found` - the Worker's answer for a missing route, which a broken `/activate` would produce. 0.1.1 could not be replaced once published, so the fix goes out as a new version.

---

## [0.3.0] — 2026-04-10

### Added
- Multi-provider LLM support (`src/llm_providers/`) — Ollama, OpenAI, Anthropic, OpenRouter
- Pipeline architecture (`src/orchestrator.py`, `src/pipeline_models.py`, `src/pipeline_writer.py`)
- Anchor link extraction in page context scraper
- `src/coverage_utils.py` — coverage display-mapping logic extracted from `streamlit_app.py`
- `src/run_utils.py` — test command construction with re-run-failed-only support
- `src/semantic_candidate_ranker.py` — context candidate prioritisation
- `src/placeholder_resolver.py` — resolves LLM-generated placeholders in test output
- `src/skeleton_parser.py` — handles skeleton test scripts
- Credential profile selection persistence in Streamlit session state

### Fixed
- Migration from `pip` to `uv` as the sole package manager
- Coverage map now correctly reflects run outcomes (B-008)
- Structured failure tracking (`failed_pages`) with backward compatibility

---

## [0.2.0] — 2026-03-29

### Added
- `src/user_story_parser.py` — parses Gherkin, Jira AC bullets, numbered, and free-form stories
- `src/code_validator.py` — `ast.parse()` validation guard before saving generated tests (B-009)
- Multi-page scraping Phase A — `scrape_multiple_pages()`, `MultiPageContext`, `ScraperState`
- `.env.example` updated with correct `OLLAMA_TIMEOUT=300` default

### Fixed
- Parser banner incorrect on mixed pass/fail runs (B-006) — added 2 regression tests
- Duplicate error panels in run results UI (B-007)
- `src/pytest_output_parser.py` missing from repo (BREAK-1)
- Session state wipe blanking run results panel (BREAK-2)

---

## [0.1.0] — 2026-03-13

### Added
- Streamlit UI (`streamlit_app.py`) as primary entry point
- `src/page_context_scraper.py` — subprocess-based Playwright DOM scraper
- `src/pytest_output_parser.py` — parses pytest stdout into structured `RunResult`
- `src/report_utils.py` — generates local, Jira, and standalone HTML evidence bundles
- `src/file_utils.py` — test file save, rename, and newline normalisation helpers
- `src/llm_client.py` — Ollama API client with configurable timeout
- `src/test_generator.py` — core test generation pipeline
- Three report download formats: `local.md`, `jira.md`, `standalone.html`
- Ollama model selector in sidebar (live fetch via `ollama list`)
- Auto-save generated tests to `generated_tests/`
- Coverage tab with number-based test-to-criterion matching
- Run Now flow with pytest subprocess execution
- `pytest.ini` with `testpaths = tests` (generated tests excluded from default run)
- `launch_ui.sh` and `launch_dev.sh` startup scripts

### Fixed
- LLM generates async tests instead of pytest sync format (B-001)
- LLM output occasionally has all imports on one line (B-002) — `normalise_code_newlines()`
- Generated tests not saved automatically (B-003)
- Mock server startup incorrectly bundled into general launch script (B-005)

---

[1.0.0]: https://github.com/tancat-ai/tancat/compare/v0.3.0...v1.0.0
[0.3.0]: https://github.com/lacattano/tancat-ai/tancat/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/lacattano/tancat-ai/tancat/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/lacattano/tancat-ai/tancat/releases/tag/v0.1.0
