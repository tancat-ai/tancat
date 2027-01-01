# AGENTS.md — tancat-ai/tancat

> Single source of truth for AI assistants. Read `.clinerules` for session/MCP rules.
> Historical & reference sections moved to `docs/reference/agents_archive.md`.

---

## 1. What This Project Does

Generates Playwright Python test scripts from user stories using a local LLM.
Primary interface: Streamlit UI (`streamlit_app.py`). Secondary: CLI (`cli/main.py`, run with `tancat`; `launch_cli.sh` is the macOS/Linux convenience).
Tests written to `generated_tests/`, run via pytest, evidence exported as Jira/HTML/JSON.

---

## 2. Non-Negotiable Rules

### Package Manager
- ✅ Use `uv add <package>` and `uv sync`
- ❌ NEVER use `pip install` — pip is not on PATH

### Test Format
- ✅ All generated tests use **pytest sync format** with `playwright` fixtures
- ❌ NEVER generate `async def test_` or `asyncio.run()` style tests
- ❌ NEVER use native async/await Playwright API in generated tests

### Helper Functions
- ✅ Testable helpers go in `src/<module_name>.py`, imported into `streamlit_app.py`
- ❌ NEVER put testable functions directly in `streamlit_app.py`

### Type Hints
- ✅ All functions must have full type annotations
- ❌ NEVER remove or omit type hints

### Git Hygiene
- ❌ NEVER commit `.env`, `__pycache__/`, `generated_tests/test_*.py`, or `coverage.xml`
- ❌ NEVER force push to `main` without explicit instruction
- ✅ Always run `ruff` → `mypy` → `pytest` before accepting work as done
- ✅ Review `git diff --staged --stat` before every commit

---

## 3. Protected Files — Do Not Modify Without Explicit Instruction

| File | Reason |
|------|--------|
| `src/test_generator.py` | Working test generation pipeline — stable |
| `src/llm_client.py` | Stable LLM client |
| `.github/workflows/ci.yml` | CI/CD configured and passing |
| `src/llm_providers/` | Provider implementations — stable |
| `src/agents/` | LangGraph multi-agent pipeline — Planner, Generator, Validator, Ingestion, QA Director, Synthesizer |

**Rule:** If you find a bug in a protected file, add a row to the active table in BACKLOG.md and ask before editing.

---

## 4. Project Structure (Key Files)

```
streamlit_app.py             # Primary UI entry point
launch_ui.sh / launch_cli.sh # Launch scripts
pyproject.toml               # Dependencies — managed by uv
pytest.ini                   # testpaths = tests (NOT generated_tests)
cli/                         # CLI module (argparse-based)
src/                         # Core modules — tested via tests/
tests/                       # Unit tests FOR the tool
generated_tests/             # OUTPUT — tests produced by the tool
docs/                        # Documentation hub
scripts/                     # Utility and UAT scripts
```

Full directory tree: see `docs/reference/agents_archive.md` §4.

---

## 5. Architecture Decisions

| Decision | Choice | Do Not Use |
|----------|--------|------------|
| Test format | pytest sync + playwright fixtures | async/await standalone |
| Package manager | `uv` | `pip` |
| UI framework | Streamlit | Flask / Django / React |
| Testable helpers | `src/` modules | `streamlit_app.py` |
| LLM parsing | Regex first, LLM fallback | Always-LLM mode |
| Default LLM provider | `openai-local` (llama.cpp :8080) | Never hardcode `ollama` |

---

## 6. Environment & Run Commands

### Inference hardware (local LLM)

- Machine: AMD Strix Halo / Radeon 8060S — **64GB unified memory**
- GPU/VRAM commit: ~**48GB** of the unified pool
- Qwen 27B (Q4_K_XL) + KV cache: ~**36GB** typical → ~12GB headroom
- Served by `llama-server` (llama.cpp, Vulkan build) on **:8080** — OpenAI-compatible; `.env` has `LLM_PROVIDER=openai-local`
- Launcher/builds live in a local folder outside this repo (PowerShell launchers + rolling build updates)

```bash
# Setup
uv sync && .venv\Scripts\activate && playwright install chromium

# Run
bash launch_ui.sh          # UI only
bash launch_dev.sh         # UI + mock insurance site
tancat                     # Interactive CLI (or python -m cli.main)
bash launch_cli.sh         # macOS/Linux convenience wrapper

# Tests
pytest -q --tb=short       # Default -n 4 from pytest.ini — the tested sweet spot
                            #   (-n 8 crashes on Windows; -n 1 for single-process)
pytest -v                  # Default -n 4 with output
# UAT
python scripts/uat.py --all-sites --save results.json  # Needs LM Studio running on :8080
```

Full environment detail (LM Studio, OpenAI providers): see `docs/reference/agents_archive.md` §6.

---

## 7. Common Issues — Quick Reference

| Symptom | Fix |
|---------|-----|
| "LLM returned empty response" | `OLLAMA_TIMEOUT=300` in `.env` |
| `SyntaxError` on imports | `normalise_code_newlines()` after generation |
| strict mode violation (2 elements) | Use specific ID locator |
| Last criteria omitted | Enumerate criteria with numbers + "DO NOT skip" |
| Buttons clear page | Store output in `st.session_state` |
| pre-commit "files modified" | `git add -A` then commit again |

Full table with causes: see `docs/reference/agents_archive.md` §7.

---

## 8. LLM Prompt Rules (Skeleton-First Pipeline)

- ✅ Enumerate criteria: `1. Criterion`, `2. Criterion` + `(Total: N criteria)`
- ✅ `"Generate ONE skeleton function per criterion"`
- ✅ `"DO NOT use async def — use pytest sync format"`
- ✅ `"DO NOT skip, combine, or omit any criteria"`
- ✅ Placeholder syntax: `{{{{ACTION:description}}}}` for unknown locators
- ✅ `"Use ONLY the placeholder types listed in ALLOWED PLACEHOLDERS"`
- ❌ NEVER use XML tags in prompts
- ❌ NEVER make prompts verbose
- **TWO PHASES:** Phase 1 = skeletons with placeholders. Phase 2 = resolve using scraped DOM.

---

## 9. Adding New Modules

1. Create `src/<module_name>.py` with full type annotations
2. Create `tests/test_<module_name>.py` with unit tests
3. Import into `streamlit_app.py` if needed — never define logic there
4. Run `ruff check` + `mypy` before committing
5. Move playwright imports to module level
6. Create `markdown_docs/src/<module_name>.py.md` using `document-manager` skill
7. Update `markdown_docs/.sweep_progress.json`

---

## 10. Documentation Maintenance

- Module docs in `markdown_docs/src/<module_name>.py.md`
- Use `document-manager` skill to generate/update
- Check `markdown_docs/.sweep_progress.json` for coverage status

### Citation markers in records

A committed record that cites an untracked artefact marks it, so the record stays honest from a
clean clone and the deletion list is mechanical:

- `[gone]` - the file is not on this machine any more. The sentence stays: it is the record of
  what was checked. Never delete the sentence to tidy it up.
- `[disposable]` - the file exists but is gitignored, and the record already states what it
  proved. It can go when the owner says so.

Both lists come from one grep: `grep -rn "\[gone\]\|\[disposable\]" --include="*.md"`. A path in a
runnable command is never marked in place - it would corrupt the command.

### Work tracking - active table, not a diary

`BACKLOG.md` is the only public issue tracker: a short table of genuinely open product bugs and decisions only. `CHANGELOG.md` holds shipped work; closed history lives in the gitignored private archive (`docs/private/archive/`).

Two files track active work; each owns a different class of item. **This split is the single source of truth for where an item lives.**

| File | Owns | Examples |
|------|------|----------|
| `docs/private/ROADMAP_ROADTO_PRODUCTION.md` (private, untracked) | **Big features / phases** (multi-session, spec-backed, portfolio/GTM) | Phase 1-8, AI-010/011/026/028/029, traceability 16b |
| `BACKLOG.md` | **Open product bugs and decisions only** (one table row per item) | B-107, B-110, B-093, AI-058, AI-054 |

**Rules:**
- One canonical location per item. Big-feature scope lives in the roadmap; open bug/decision rows live in BACKLOG.md; a pointer in the other file is one line only.
- Never maintain the same item's status in both files. Status lives in the owner file; everything else points. Never copy a status, checkbox list or session log into the other file.
- `BACKLOG.md` is one table: `| ID | State | Area | One-line | Next step / link |`. States are `open`, `decision` or `needs-info` (see `docs/agents/triage-labels.md`). Keep IDs stable (B-xxx, AI-xxx, d-xxxx).
- No closed or done rows, no header diary and no per-item session history. Shipped work goes to `CHANGELOG.md`; when an item closes at ship-it, delete its row. Closed history is in git or the private archive.
- Verify shipped-ness against the code, not the docs - a "shipped" row with no matching code is a doc bug.
- The generated kanban board and its script are retired. Do not add a board or a freshness hook for one.
- Private archive files are never committed: `docs/private/` is gitignored. The blocking guard is `python scripts/maintenance/private_content_guard.py --check-private`.

### Backlog and roadmap sync
- Status updates (`BACKLOG.md`, `docs/private/ROADMAP_ROADTO_PRODUCTION.md`) happen ONLY during ship-it - never mid-session.
- Update the item in its owner file only; keep any pointer in the other file to one line.
- Delete a BACKLOG row only when the fix is committed, pushed and CI green; record shipped work in `CHANGELOG.md`.
- See ship-it skill section 3 for the full housekeeping checklist.

### Housekeeping (run via ship-it skill or manually before commit)

- If a BACKLOG item closes: delete its row and record the shipped work in `CHANGELOG.md`.
- If `landing/` or the install/licence doc changed: run `python scripts/maintenance/make_landing_assets.py` and commit the regenerated assets + `docs/implementation/landing-asset-sources.json` (CI gate `landing-assets-freshness` fails otherwise)
- If `graphify-out/graph.json` is stale: run `graphify update .` then regenerate callflow.html
- If new `src/` files added: run `document-manager` skill to update markdown_docs
- If the change is visible to a user or tester: add one entry to `CHANGELOG.md` [Unreleased] under Added / Changed / Fixed / Removed, in plain language first, with the test or source that proves it. Internal-only work stays out unless it changes what a user does.
- If modules added/removed/renamed: update `docs/ARCHITECTURE.md`

---

## 11. General Discipline

- **Run `verify_production.py`** before declaring a feature done — unit tests passing ≠ product working
- **Run end-to-end** before declaring a feature done
- **One feature per session** — mixing creates inconsistency
- **Never commit directly** — `smoke.py` → `ruff` → `mypy` → `pytest` → human reviews diff → commit
- **Typos cause runtime errors** — search for misspellings after AI-generated code
- **Check class name consistency** — import name must match class name
- **Coverage mapping**: number-based (TC-001 → `test_01_*`) before keyword fallback

---

## 12. Debugging & UAT

### Verification layers (run in order)

| Layer | Command | What it tests | Cost |
|-------|---------|---------------|------|
| Smoke | `python scripts/smoke.py` | Offline: resolver, parser, imports | <1s |
| Unit | `pytest -q --tb=short` | Internal modules with mocks | ~10s |
| **Production** | `python scripts/verify_production.py` | **Full pipeline → execute → validate evidence** | ~60s |
| **Production (baseline)** | `python scripts/verify_production.py --baseline` | **Same run, regression verdict vs. the known-red set** | ~5–15 min |
| **Eval harness** | `python scripts/eval/eval_harness.py run --mode static` | **Resolution accuracy vs. golden keys (79.1% baseline)** | <1s |
| **Rerun pack (PACK)** | Manual: `docs/eval.md` -> **Pre-release rerun pack (PACK)**; temp HOME/LOCALAPPDATA only | **Same package / export / RAG / licence operation twice: one truthful state and every execution counted** | browser + model; minutes |

- ✅ Run smoke → pytest → **verify_production** before declaring a feature done
- ✅ `verify_production.py` is the single source of truth: "does the product work?"
- ✅ It is permanently RED on the known unresolved-ASSERT class, so its raw verdict has no signal. Run `python scripts/verify_production.py --baseline` for a regression verdict: known-red gates/tests are tolerated, only NEW gate failures / NEW failing tests / over-ceiling unresolved counts fail. Baseline file: `scripts/verify_production_baseline.json` (B-058). Re-record with `--save-baseline` after the ASSERT class (AI-058 / AI-064 / B-054 / B-055) is closed; CI job `verify-baseline` validates the file offline.
- ✅ It generates real tests, runs them against live sites, and validates evidence output
- ✅ Run **eval harness** before shipping changes to pipeline/resolver/prompt files — catches regression
- ✅ Eval harness is a *pre-commit quality gate*, not part of ship-it skill
- ✅ Eval harness tracks: resolution accuracy, test pass rate, false positive rate, skeleton completeness

### When to run the eval harness

**Run it when touching these files:**
- `src/orchestrator.py`, `src/placeholder_scorers.py`, `src/intent_matcher.py`
- `src/test_generator.py`, `src/llm_client.py`
- Any prompt templates or generation logic

Not sure? `python scripts/eval/e2e_trigger.py` lists your changed files and says whether they need the full e2e compare (see `docs/eval.md`).

**Don't run it for:** UI changes, CLI changes, Docker, unrelated features

**Commands:**
```bash
python scripts/eval/eval_harness.py run --mode static        # Fast, offline
python scripts/eval/eval_harness.py run --min-accuracy 79     # Quality gate (exit code 2 if below)
python scripts/eval/eval_harness.py baseline --save            # Update baseline after verified improvement
python scripts/eval/eval_harness.py compare                    # Current vs. saved baseline
python scripts/eval/eval_harness.py dataset --validate         # Validate golden keys
```

**Maintenance:** Golden keys decay — re-validate locators against live sites every 3-6 months.

**A run's numbers have two homes and this repo owns one of them.** Scores, gate 2, wall clock
and the file that owns each value live in `fixtures/heldout_runs/RUNS.md`, backed by
`evidence/run_results.sqlite` (read it with `scripts/eval/eval_harness.py runs`). The front
front door's own run log, kept outside this repo, deliberately holds no scores - it keeps group ids,
step ids and evidence paths. Do not copy a score into it, and do not create a third list.

### Debug CLI
- **`python scripts/debug.py --help`** — unified entry point
- `text-validation` / `skeleton` — offline, no browser or LLM needed
- `scrape <url>` — dump elements from any site
- `resolve <url> --action CLICK --desc "..."` — single placeholder resolution
- `score <url> --desc "..."` — cross-action scoring diagnostics
- `pipeline <url> --story "..."` — full trace, standard mode
- `pom <url> --story "..."` — full trace, **POM mode** (default for new work)

### E2E UAT
- **`python scripts/uat.py --all-sites`** — validates both automationexercise + saucedemo
- POM mode is default; `--flat` for standard mode
- `--save baseline.json` / `--compare baseline.json` for regression tracking
- `--run` to also execute generated tests against the real site
- **GPU VRAM**: use same LM Studio model as Cline to avoid contention

### Targeted debug scripts (`scripts/debug/`)
- `debug_pipeline.py` — full pipeline trace with stage-by-stage output
- `debug_saucedemo_login.py` — login + scrape inventory + resolution test
- `debug_saucedemo_inventory.py` — scrape inventory page only
- `debug_cli_interactive.py` — CLI interactive walkthrough debugger

### Script maintenance
- Scripts live in `scripts/` — new scripts go in root, targeted tools in `scripts/debug/`
- One-off debug scripts that served their purpose move to the gitignored `docs/private/moved-from-public-<date>/` archive (copy first; never commit `docs/private/`); active scratch stays in `scratch/`
- Update `scripts/README.md` when adding new scripts
- CI runs `smoke.py` on every push (Gate 0) — keeps resolver/parsing checks enforced

---

## 12b. Knowledge Graph (graphify) — when to use

`graphify-out/graph.json` is a gitignored, LLM-extracted **view** of the repo — orientation, never truth. It is a generated artifact, not a source of truth (same discipline as §10 "verify shipped-ness against the code").

**Reach for it when the question is graph-shaped:**
- "what is X connected to / what depends on X" — impact before editing a shared module (`graphify_query` BFS, or `affected`)
- "explain the <area>" — orientation before deep code reading (`graphify_explain` / `graphify_path`)
- architecture-path questions ("how does A reach B?") — `graphify_path` DFS

**Never trust it for precision:** line-level bugs, exact wiring, or any answer where a stale extraction would mislead — verify against code before acting. This session's bug hunts (skeleton story-bleed, mock-ensure parity, launcher kill path) all needed direct code reading; graphify pointed at neighborhoods, not lines.

**Maintenance:**
- `graphify update .` after any session that adds/removes `src/` modules, then regenerate `graphify-out/callflow.html` (uncommitted — gitignored)
- `graphify update` is code-only (no LLM needed); semantic extraction/build needs an LLM key (`DEEPSEEK_API_KEY` or `GEMINI_API_KEY`)
- `graphify-out/` is gitignored — never commit it

---

## 12c. zvec-grep (zg) — local semantic search, adopted 2026-09-05

`zg` is a local-first search layer (ripgrep + BM25 + vector) over the whole workspace — source AND the big markdown docs (specs/sessions/BACKLOG) where plain grep fails on prose-shaped questions. Index lives in `.zvec-grep/` (gitignored, regenerable, ~115 MB incl. the local `potion-retrieval-32m` embedding model).

**Use it for content-shaped questions** — "where does X get discussed/implemented", "the rag store seeding marker wipe problem" — `zg query "<question>" --limit N`. Complements graphify (§12b: structure/impact) — same discipline: **hits are leads, verify against code before acting**.

**Maintenance / operations:**
- Re-index after sessions that move code: `zg index` (incremental, ~60s; embedding `local/potion-retrieval-32m`, stays local — remote embeddings need explicit `zg auth`)
- Shared MCP daemon: `zg server on` (loopback :7999, agent toolset) — wired into `.mcp.json` as `zvec-grep` (`zg server --stdio`, lazy; **`.mcp.json` is gitignored** — recreatable: add `{"mcpServers":{"zvec-grep":{"command":"zg","args":["server","--stdio"],"lifecycle":"lazy"}}}`)
- `.zvec-grep/` is gitignored — never commit it; Node 22+ is a dev-tool runtime only
- Server auth: token file or `ZVEC_GREP_SERVER_TOKEN` if the loopback daemon needs locking down

---

## 13. Known Issues — Placeholder Resolution

| Symptom | Status |
|---------|--------|
| ASSERT placeholders resolve to wrong element | Open — needs semantic matching improvement |
| Navigation criteria generate GOTO not CLICK | By design |

Full detail: see `docs/reference/agents_archive.md` §13.

---

## Agent skills

### Issue tracker

Local markdown - open rows live in the active table in `BACKLOG.md`. See `docs/agents/issue-tracker.md`.

### Triage labels

Table State values are `open`, `decision` and `needs-info` (no emoji tags). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context — `CONTEXT.md` at repo root + `docs/adr/` for ADRs. See `docs/agents/domain.md`.

### Learning log (personal, local-only)

The user's code-reading level record lives in `.pi/learning-log.md` — **gitignored, never commit it**. Read it in ANY session that involves explaining or reviewing code (not just `/diff`), match vocabulary to it, and keep it current when teaching moments end. Workflow: `diff-review` skill.

---

*Last updated: 2026-09-26 (Answer-style section removed - it now lives in the user-level
`~/.pi/agent/AGENTS.md`, so every repo and working directory gets one copy.)*
*Historical/reference sections: `docs/reference/agents_archive.md`*
