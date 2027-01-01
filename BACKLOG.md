# Active backlog

Open product bugs and decisions only.
Shipped work is recorded in [CHANGELOG.md](CHANGELOG.md).
Closed history is in the private archive `docs/private/archive/BACKLOG_2026-12-30.md` (not published).

| ID | State | Area | One-line | Next step / link |
|---|---|---|---|---|
| B-107 | decision | provider | `LLMClient()` probes :8080 before reading `LLM_PROVIDER` | decide env vs probe order; add test - `src/llm_client.py` |
| B-108 | open | journey | flat CDP snapshot passed where a tree is expected; a11y names are lost | transform once in helper - `src/journey_scraper.py`, `src/journey_executor.py` |
| B-110 | open | journey | ad interstitial becomes a page and fails a correct locator | key pages by path and query; ignore vignette - `src/journey_scraper.py` |
| B-111 | open | generator | no check that assertions are set up by steps in the same test | generator check or shared state - `src/prompt_builder.py` |
| B-113 | open | tests | learn-then-resolve E2E never runs in CI | add integration job - `tests/integration/test_learning_loop_e2e.py` |
| B-093 | open | eval | held-out gate 1 below 90% target (latest e2e 102/114 = 89.5%); gate 2 has 7 false positives (11.3%) | re-measure page-cursor and close wrong-element gap - `fixtures/heldout_runs/RUNS.md` |
| d-0374 | open | resolver | eval-003 first-name fill does not stick; value check reads empty | fix fill, keep t-2175 rule - `docs/eval.md:246` |
| B-076 | open | eval | `compare_model_baselines.py` drops a story when sites share a prefix | key rows by `(site, story_head)` - `scripts/eval/compare_model_baselines.py` |
| B-079 | open | providers | `LLMProvider` ABC does not promise `get_loaded_model` | add ABC method or default - `src/llm_providers/__init__.py` |
| B-105 | open | evidence | saved-bundle rebuild and report-format polish checklist | finish open items in B-105 archive; `src/report_formatters.py` |
| B-085 | decision | licensing | retired `self-serve` key still in tiers and gates Jira export | fold into Pro or keep legacy - `src/licensing/tiers.py` |
| B-084 | decision | licensing | no self-serve Pro trial; Pro is bought online as a key | build a time-boxed trial key or drop - `src/licensing/` |
| B-083 | open | metering | free-tier usage ledger resets silently | make it tamper-evident - `src/usage_meter.py` |
| B-051 | open | metering | docs do not say deleting the local counters resets the free caps | say so or decide not to - `docs/user/reference/licensing.md` |
| B-052 | needs-info | security | prompt-injection exposure of skeleton and resolver prompts | write research note and decision - `src/agents/prompt_safety.py` |
| AI-058 | decision | learning | contrastive negatives wired; metric lift unproven | run controlled A/B before Slice 3 - `src/rag_store.py` |
| AI-054 | decision | pipeline | linear vs LangGraph, RAG-on verify and export gate open | settle test strategy; detail in private archive |
| B-106 | decision | journey | no first-class back action; parked for a later gate cycle | future gate with a back-nav story - `src/navigation_target.py` |
| B-114 | open | eval | eval-002 product path: redundant home-link click makes all 6 tests fail (t-2077) | fix duplicate click; see `docs/eval.md` |
| B-115 | open | ingestion | eval-005 fresh generation resolves 9/25 placeholders (36%); all 10 tests skipped (t-2078) | fix remaining fields/buttons; see `docs/eval.md` |
| B-116 | decision | ci | CI ignore list is parsed and counted but not matched to failures (q-0397) | wire matching or keep docs-only - `docs/ci.md` |
| B-117 | open | parity | Live parity gate run 20270101T130156Z (2027-01-01): 140 unexpected differences of 326 comparisons, 12 allowed, 0 pending; full DIFF rows in fixtures/parity/gates/2027-01-01-live.json | rerun after the ci_action and menu legs are fixed; see docs/parity.md |
