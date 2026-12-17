# Pre-v1.0.0 checks

The list to work through before v1.0.0 is tagged. Most of it has not been run yet: this is
the plan, and each row says what a pass looks like, taken from the code and the tests where
they exist. A row that has been run says so in its own pass column - **Passed <date>,
<who>** - and its evidence is in `docs/private/v1-evidence/<row>/`.

**Group A must pass before v1 ships.** **Group B should pass: ship anyway if a row fails,
and write down why.** Rows marked **unproven** have no code or test that fixes the answer
today; the row says what should happen, in plain words, and nothing confirms it yet.

## How to use this file

- One row is one action. Do the rows in order within a group.
- Marks: **OWNER** = needs you at the keyboard (a real key, a real card, a machine with no
  Python). **AGENT** = an agent can do it on this machine with commands. **SCOUT** = no
  browser and no model: reading files and running offline checks only.
- Evidence, two halves, both needed for a row to count as done:
  1. one verdict line in the v1 release record: `<row> pass|fail, <date>, <who>` plus one
     line of why on a fail;
  2. the raw artefact (screenshot, log, export file, zip) in
     `docs/private/v1-evidence/<row id>/` - that folder is gitignored, so a screenshot of
     a real key never reaches the repository.
- Where a row names a sentence in quotes, that is the exact string the product prints.
- Commands are written without a path prefix. Add `../../.venv/Scripts/python.exe` instead
  of `python` when working in a job worktree (d-0232).

## Group A - must pass before v1 ships

| # | Check | How | Pass looks like | Who | Evidence |
|---|---|---|---|---|---|
| A1 | Install on a machine with no Python and no developer tools - **the one check that needs hardware we do not have** | Run `TanCat-Setup.exe` on a Windows machine that has never had Python, uv or a developer tool, then Start menu -> TanCat. **No such machine exists today** (owner, 2026-12-11), so run the strongest substitute available and record which one | With a truly clean machine: "Windows protected your PC" -> More info -> Run anyway; setup ends with `Starting TanCat on http://localhost:8501...` and the app opens; no Python asked for, no window closes on an error. **Substitute 1, strongest - a throwaway Windows VM with nothing installed:** proves the whole path and the run-anyway prompt, but not SmartScreen's reputation for our file on a real machine, nor a real user's Windows Update and anti-virus policy. **Substitute 2 - a fresh local Windows user account with no Python and no developer tools:** proves the per-user install, PATH and first run, but not a machine-wide uv or Python already on the PC, and not the browser's first-download warning. **Substitute 3, weakest - a full uninstall plus deleting `%LOCALAPPDATA%\TanCat`, then reinstalling:** proves the reinstall and the licence's absence, but uv, Chromium, the PATH entry and the downloaded file's reputation all survive, so it does not test a buyer's first experience. This row stays in Group A: it is a buyer's first five minutes | OWNER | Which substitute was used, a screenshot of the prompt (if seen), the setup window's last lines, the app's first screen, and one line on what that substitute could not prove |
| A2 | Doctor, before a model is running | `tancat doctor` in a new PowerShell | Six lines `OK`, one `FAIL` for `model` reading `No local model server answered on 8080, 11434 or 1234.`, ending `7 checks: 6 passed, 1 failed.` | OWNER | Pasted output |
| A3 | Doctor, with a local model running | Start llama.cpp, Ollama or LM Studio; `tancat doctor` again | Seven `OK` lines and `Nothing to do: this machine is ready.`; `python` line names the uv tool install, `browser` line names a Chromium build | OWNER | Pasted output |
| A4 | Activate a real key, then generate and run | `tancat licence activate <KEY>`; `tancat licence status`; one `tancat run` | `Licence key activated on this machine. Updates released up to <date> are included; nothing was charged again.`; status shows `Tier:         pro` and `Updates to:   <date>`; the run finishes with no free-tier message | OWNER | Screenshot of status, the run's summary |
| A5 | Run with the network off | Disconnect the machine (or block outbound), repeat A4's run | The run behaves exactly as A4; `tancat licence status` still `pro`; nothing complains about the licence | OWNER | Short screen recording or two screenshots |
| A6 | Release the licence, then activate again | `tancat licence release`; `tancat licence status`; `tancat licence activate <KEY>` | `This machine has been released from the key. The product runs on the free tier here now.`; status shows free with the free limits; the second activation succeeds with A4's sentence | OWNER | Pasted output of all three commands |
| A7 | Free tier: the fifth run, and the message at the limit | On a free install, run the same package five times, then a sixth: `tancat run-tests <package>` (t-1783 - before that command existed this row could not be run from the command line at all) | The sixth prints `Free tier run limit reached (5/5 runs in the current 30-day window). Your next free run returns on <day month>.` and names what Pro adds | AGENT | The exact printed message and the sidebar line |
| A8 | Free tier: three exports, and the message | Free install: export evidence three times, then a fourth | The fourth prints `Free tier evidence-export limit reached (3/3 exports in the current 30-day window).` plus the return date | AGENT | The printed message |
| A9 | Free tier: nothing switches off | At the limit, open the app and use everything that is not a run or an export | All core screens open; generation, settings and self-heal still work; the sidebar says `Free tier: 0 of 5 runs left this month` and the date the slot returns | AGENT | Screenshot of the sidebar at the limit |
| A10 | Free tier: the counter returns | Read the return date in `tancat licence status` (the free-tier line), or `next_run_free_at` in the headless `--json` summary, then confirm a use older than 30 days stops counting | The counter drops one when the oldest use leaves the window and the date shown matches; **unproven** on a live clock without waiting 30 days - the only proof today is `tests/test_usage_meter.py` with a backdated `now` | SCOUT | The test run's output, plus the date in status |
| A11 | A local model generates a test from a real page | Start a local model; `tancat check-llm`; `tancat run --story "<one real story>" --url <a real page>` | The check's line starts `LLM OK`, names the provider and the model, and says it is reachable and responsive; a pytest file is written, executes, and its evidence sidecar appears | OWNER | The generated file's path and the run summary |
| A12 | A cloud API key generates a test from the same page | `LLM_PROVIDER=openai`, `OPENAI_API_KEY=...`, `OPENAI_MODEL=...`; `tancat check-llm`; the same `tancat run`. A gateway that wants the two opencode headers: `--provider opencode-go` with `OPENCODE_GO_API_KEY`, `OPENCODE_GO_BASE_URL`, `OPENCODE_GO_MODEL` - nothing else to set (t-1790 addendum). A gateway that wants a header of its own: add `--header KEY:VALUE` (repeatable) to **both** commands, or `tancat config set llm_headers "KEY:VALUE"`, or `AITEST_LLM_HEADERS="KEY:VALUE"` - the precedence is the flag, then the saved setting, then the variable, and the first present wins as a whole set; the header goes on every request, including the model listing (t-1790) **Which provider an environment variable selects:** `--provider`, then the **saved setting** (the UI's choice, or `tancat config`), then `$LLM_PROVIDER`. A saved setting therefore beats an exported variable - and a saved `provider_base_url` beats the environment's base URL too - so name the endpoint with `--provider` and `--llm-base-url` when testing a specific one (t-1793). | Same as A11; `tancat --version` names the provider and model **of the last run** (it says `saved setting` when no run has been recorded) | OWNER | The version line, the run summary, and the key's billing page showing one call |
| A13 | No model reachable | Stop every local model server; `tancat check-llm`; then `tancat run` anyway | The check's line starts `LLM UNREACHABLE` and names the provider and the base URL it could not reach; the run stops with one sentence and writes no half-built package. **The run's own sentence is unproven** - no code or test fixes its wording | AGENT | Both messages |
| A14 | Eval run against the recorded baseline | `python scripts/eval/eval_harness.py run --mode static`, then `python scripts/eval/eval_harness.py compare` | No worse than the reference in `scripts/eval/baseline.json`. Do not retype a number here: that file holds the number, and `fixtures/heldout_runs/RUNS.md` names the file that owns each recorded score | AGENT | The harness's own output, both commands |
| A15 | Exports: pytest file, HTML, CSV, NDJSON, JUnit, evidence bundle | After a finished run: open the HTML report; `python -m cli.evidence_cli export --format csv -o evidence.csv` and the same for `ndjson` and `junit`; bundle the evidence | The pytest file is the generated test as written; the HTML report opens and shows the run; all three exports open in their format; the bundle is a zip of the evidence folder | AGENT | One file of each format, and the zip |
| A16 | Jira export (Pro) | On a Pro licence, export the Jira report; then repeat on a free install | On Pro the report file is written; on free it is refused with `Jira export requires a paid tier.` and nothing is written | AGENT | Both outcomes, the refusal text included |
| A17 | Activation with the relay unreachable | `AITEST_LICENCE_RELAY_URL=http://127.0.0.1:9 tancat licence activate <KEY>` | `Could not reach the licence service - the product runs on the free tier until you connect and retry.`, exit code 1, no licence file written, any existing licence untouched | AGENT | The message and the exit code |
| A19 | The payment path in test mode | In the store's test mode: Buy Pro, pay with the test card, follow the redirect, open the order email, activate the key | The install page shows `Payment received` and, in full, `Your licence key is in the order email we have just sent to the address you used. Paste it at step 2 below to activate it.`; the key arrives by email; `tancat licence activate` accepts it; status shows `pro` and an update window 12 months after the purchase date | OWNER | Screenshots of the success page, the email and status (key masked) |
| A20 | Codegen, then the repair engine after the page changes | Generate a test for a real page and run it; change the page slightly (move an element, change a label); run again so the test fails; repair it: `python action/adapt.py --package <package dir> --junit <junit.xml>`, or press Self-healing in the UI | Exactly one candidate, for the element the failure actually names - a right label beats a wrong href, and a prominent button never beats the link the failure was about (the j-0312 cart case); only the **first** failure is repaired; only that one test is re-run; the patch is kept when the re-run passes and reverted when it fails; `adaptation.json` lists every attempt as kept or reverted with its reason. It does not ask before patching, and it never touches a step that was passing. **A revert is the gate working, not the engine failing:** when the re-run still fails - on a different step, or for a reason a locator patch cannot fix - the engine restores the file byte for byte, and that can be the right answer. Read `adaptation.json`'s `why_reverted` (the failing test and its message) before calling a revert a failure. **Unproven:** the UI's own receipt wording (a `HealingReport` panel, not `adaptation.json`) | AGENT | `adaptation.json`, the re-run's output, the locator before and after |
| A21 | Second and third run of one unchanged test | On a free install, run the same test three times with nothing changed: `tancat run-tests <package> --test <name>` | Every count is three, not six: three rows in the run history for that test; the free tier reads 3 of 5 runs; the evidence folder still holds one sidecar for that test (`<test_name>.evidence.json` is overwritten by the re-run) and the index one row for it; the vector store gains no row - a repeated learned pattern increments `hit_count` instead of inserting. Any count that differs is a **fail**, and the row's verdict names both numbers. **Unproven:** whether a plain repeated run writes any learned row at all, which depends on learning being on | AGENT | The run history, the free-tier line, the sidecar list, and the store's row count before and after |
| A22 | A licence whose update window has ended (moved from B1, t-1750) | With a key bought more than 12 months ago, on the version you held: `tancat licence status`, then `tancat run` once, then `tancat update` | Status keeps the key's tier (`pro`) and the window end, and reads `This build:   <date> - inside the window`; the held version runs with every Pro feature it had. `tancat update` on that build prints the upgrade command and exits 0 - it cannot know the new build's date; the refusal happens when the **newer** build starts (B9 quotes both variants). If a newer build was installed anyway, `tancat update` prints `ERROR: ` and the refusal, and exits 3. **Unproven** without a key bought over a year ago | OWNER | Status output, the update output and its exit code |
| A23 | Update path: previous release, then this one (moved from B5, t-1750) | `uv tool install tancat==<previous>`, activate, then `tancat update`, run the command it prints, `tancat --version`, `tancat licence status` | The version becomes v1.0.0; the licence is still there with the same tier and window; `tancat update --check` answers `You have the latest version, <v>.`; nothing asks to activate again | OWNER | The four command outputs |
| A24 | Install page after the release moves (moved from B6, t-1750) | `python scripts/installer/write_fingerprint.py --from-release`, then `--check`, then load the install page | The page's version, date, size and SHA-256 are the served file's own; `--check` exits 0; `Get-FileHash .\TanCat-Setup.exe -Algorithm SHA256` matches the page | AGENT | `--check` output and the page's fingerprint block |
| A25 | **The relay signs before the release that needs it (t-1753).** Without this row, a release shipped before the deploy refuses every new buyer's activation | `cd services/licence-relay && npx wrangler secret put SIGNING_KEY_JWK` (paste the P-256 JWK), `npx wrangler deploy`, then activate a **fresh** key on a machine with no licence: `tancat licence activate <NEW KEY>` and read the file at `%LOCALAPPDATA%\TanCat\licence.json` | The file carries `signature`, `fingerprint`, `release_date` and `certificate_window_end`; `tancat licence status` reads `Tier: pro`; a second `tancat licence status` after `tancat update` (the update check) still reads pro - the activate -> validate -> load path that bricks a licence if the relay signs an empty fingerprint set. **Runs before the tag**, not after: an unsigned certificate is refused by this build | OWNER | `wrangler secret list` (name and type only), the deploy's version id, the licence file's field names, and the two status outputs |

## Group B - should pass

| # | Check | How | Pass looks like | Who | Evidence |
|---|---|---|---|---|---|
| B2 | A key the store disabled | Disable the key in the store, then `tancat licence status` and `tancat update` | Status keeps the old answer until an update (accepted trade); `tancat update` refuses with the store's word and the tier drops to free with the free limits | OWNER | Both outputs, and the store's own page | 
| B3 | A licence file edited by hand | Edit `created_at` or `tier` in `%LOCALAPPDATA%\TanCat\licence.json`, then `tancat licence status` | The file is refused as unusable and the product runs free, and both are said out loud: `Stored licence: could not be used - This licence file cannot be verified, so it is not being trusted here. Activate the key from your order email again - that replaces the file with a signed one.` then `No licence in force: running as Free Community.`, and the file marked `(present, but could not be used)`. **Passed 2026-12-11, maker (scout):** a hand-edited `tier` and a hand-edited `created_at` were both refused with that sentence, the untouched copy still read `Tier: pro`, and nothing fell back to free silently. The signed-licence work this row waited on landed first (j-0387, PR #264) | AGENT | The edited file (key masked) and both status outputs |
| B4 | The same licence file copied to a second machine | Copy that file to a second machine, `tancat licence status`, `tancat run`, then `tancat update` | The copy is refused with `This licence was issued to another machine. To move it, run 'tancat licence release' on the old machine, then activate the key here. If the old machine is gone, email hello@tancat.dev.` and the first machine keeps its licence. **Passed 2026-12-11, maker (scout), on the product's half:** a signed record whose live fingerprint set differed on all three components (`machine_guid`, `board_uuid`, `cpu_id`) was refused with that sentence and read `Tier: free`, and `tancat licence release` on the refused record reached the relay call instead of stopping at "cannot be verified" (the relay was unreachable in that run, so no store state changed). **The real-hardware half is still the owner's:** two actual machines, and the first keeps its licence | OWNER | Both machines' status output |
| B7 | Uninstall, then reinstall | Uninstall from Add/Remove Programs; read the prompt; reinstall; `tancat licence status` | The prompt asks about `%LOCALAPPDATA%\TanCat` by name, lists what is in it, and defaults to keep; the workspace folder is never deleted; after reinstall the licence and settings are still there | OWNER | Screenshots of the prompt, before-and-after status |
| B8 | Clock edge: a licence expiring today | A copy of the cache with `expires_at` set to today; `tancat licence status`; then a copy with yesterday's date | Pro today: the expiry date is the key's last good day. The day after is free and names the date. **Passed 2026-12-11, maker (scout):** today's copy read `Tier: pro`; yesterday's read `Tier: free` and `Why: Your licence key expired on <date>. Running on the free tier with the free limits. Renew at ...`. `expires_at` is not one of the signed fields, so **both halves can be proven on one day** - the clock does not have to move | AGENT | Status output, both copies |
| B9 | Clock edge: a build dated just after a window end | **Preconditions: a licence on this machine, and a recorded last run** (`%LOCALAPPDATA%\TanCat\last_run.json`, written by any earlier allowed start). Then ask the gate for a build one day past the window: `python -c "from src.licensing.entitlement import decide; print(decide(build_date=...).message)"` | **With** the recorded version: `This version was released on <build date>, after your year of updates ended on <window end>. Buy the update, or reinstall the version you own. Version <v> keeps working. To return to it: pip install 'tancat==<v>'. Renew at https://tancat.dev/#pricing when a renewal is available, or email hello@tancat.dev.` **With the licence but no recorded run:** the same opening, then `To go back, reinstall the last version released before <window end> - every version released up to that date runs under your licence: https://github.com/tancat-ai/tancat/releases.` and the same renewal line. A machine with **no licence at all** sees neither: the message is empty (`kind` is `unlicensed`) and it runs free. The tier is untouched in every case, and an older build still runs. **Unproven** as a buyer meets it: no test pins the two full strings end to end | AGENT | The message, and which variant it was |
| B10 | Activation with the relay pointed at the wrong store (moved from A18, t-1750) | Run the Worker with `API_BASE` on a host that is not the store (a test-mode deploy, or a local `wrangler dev`), activate against it | Fails closed: the unreachable sentence, no licence written. **Unproven:** the code maps the relay's `upstream_error` to that sentence, but nobody has run a misconfigured Worker. **This row goes back to Group A** if the release gate that proves the Worker's `API_BASE` is the live store (`scripts/check_relay_reachable.py` in `release.yml`) is removed or stops covering the store base - a buyer only meets this if we misconfigure | AGENT | The message, and the relay's log line |

## Row counts

Group A: 24 rows. Group B: 7 rows. Anything marked unproven is still a row: it is a
question to answer, and its answer goes in the release record either way. A1 is the one
check that needs hardware we do not have - it stays in Group A and names its substitutes.

Four rows changed group on the review of 2026-12-11 (t-1750), and each keeps its new id in
its own row: **B1 became A22**, **B5 became A23** and **B6 became A24**, because a failure in
any of them stops a sale or a refund path - a buyer who cannot upgrade, cannot run the
version they hold, or sees a wrong hash on the download page. **A18 became B10**, because a
buyer only meets a misconfigured relay if we ship one; it returns to Group A if the release
gate that proves the Worker's store base is removed.

## What none of this covers

- A real card payment: A19 runs in the store's test mode, so no money moves and no real
  fraud check runs.
- A signed installer: nothing is signed. A1 is the "More info, then Run anyway" path, and
  reputation cannot be tested on one machine.
- Genuinely different hardware: B4 copies a file between two machines; it does not test a
  machine with a different GPU, no GPU, or a different Windows build.
- A macOS or Linux installation: the setup program is Windows only; other platforms use
  `uv tool install tancat`, which no row here walks through.
- A genuinely first-time machine: A1 can only be run on a substitute today, because there
  is no machine here with no Python and no developer tools, and each substitute proves less.

## Where each expected result comes from

- Installer and setup: `scripts/installer/bootstrap.ps1`, `TanCat.cmd`, `tancat.iss`, and
  `scripts/installer/README.md` (uninstall prompt, signing, fingerprint).
- Doctor: `src/doctor.py` (seven checks, `OK`/`FAIL` layout, the sentences) and
  `tests/test_cli_doctor.py`.
- Licence tier and window: `src/licensing/entitlement.py: decide()` and
  `src/licensing/license.py`; `tests/test_licence_window_tier.py`.
- Activation, release, refusals: `src/licensing/activation.py` (the message table);
  `tests/test_licence_key_activation.py`, `tests/test_licensing_cli.py`.
- Free tier: `src/usage_meter.py` (`FreeTierLimitError`, the sidebar line) and
  `tests/test_usage_meter.py`.
- Models: `src/llm_providers/__init__.py` (provider names and their variables),
  `src/llm_health.py` (the one-line verdicts), `src/llm_discovery.py` (the three ports).
- Eval: `scripts/eval/eval_harness.py`, `scripts/eval/baseline.json`, and the register in
  `fixtures/heldout_runs/RUNS.md`.
- Exports: `src/evidence_export.py` (CSV, NDJSON, JUnit), `src/pipeline_report_service.py`
  (HTML and Jira), `src/cli/pipeline_runner.py` (the evidence zip).
- Update and fingerprint: `src/cli/main.py: _update_command`, `src/version_check.py`,
  `scripts/installer/write_fingerprint.py`, `scripts/installer/artifact.json`.
- Repair engine: `action/adapt.py` (first failure only, keep-on-pass and revert-on-fail,
  `adaptation.json`) with `tests/test_ci_adapt.py` and
  `tests/test_ci_adapt_cart_regression.py` for the j-0312 cases; the UI's button is in
  `src/ui/ui_run_results.py` and the loop in `src/self_healing.py`.
- Second runs: `src/sqlite_persistence.py` (one `runs` row per execution),
  `src/usage_meter.py` (`count_runs_this_month`), `src/evidence_tracker.py` (the sidecar's
  name), `src/evidence_index.py` (upsert keyed on the sidecar path) and `src/rag_store.py`
  (`increment_learned_hit` on a repeated learned pattern).
- Payment page: `landing/install.html` (`?paid=1` block) and `landing/index.html`
  (`checkoutUrl`).

## Verdicts, 2026-12-11 (t-1761, maker-2)

One line per row that was run. Evidence for every line is under
`docs/private/v1-evidence/<row>/`; the detail is in that folder's `README.md`.
Build under test: the current `main` build, installed over the 0.1.2 wheel on this
machine so the installed path could be exercised.

| row | verdict | one line of proof |
|---|---|---|
| A2 | **pass** | `tancat doctor` with no model: `7 checks: 6 passed, 1 failed`, the FAIL being the row's exact model sentence. |
| A3 | **pass** | With the model up: `7 checks: 7 passed, 0 failed` and `Nothing to do: this machine is ready.` |
| A13 | **pass** | `check-llm` starts `LLM UNREACHABLE - could not reach openai-local at http://localhost:8080.`; `tancat run` exits 1 in 8.21s with one line and writes no files. |
| A15 | **partial** | CSV, NDJSON and JUnit each exported 10 sidecars and the JUnit parses; the HTML report renders but names no test; the evidence zip was not produced (interactive-menu only). |
| A16 | **pass** | Pro allows the Jira export; the free install refuses with `Jira export requires a paid tier.` |
| A20 | **fail** | One candidate and the right element were resolved (`#email` -> `#email-address`) and patched; the engine's re-run then hung, so no `adaptation.json`, no keep-or-revert decision, and the patch stayed applied until it was restored. |
| A8 | **pass, cap substituted** | With the cap lowered to one, a free export is refused with the row's sentence shape and names the return date; the real 3/3 text is unverified. |
| A9 | **pass** | At the limit, generate, self-heal, evidence export and RAG all stay enabled; Jira and POM stay withheld; the sidebar names the return date. |

Not run, and why, is in `docs/private/v1-evidence/NOT-DONE.md`: A7 and A21 (a generation
failed after 678s, so no runs were recorded), A14 (the longest row, skipped on time), B7
(the uninstaller is interactive and this machine holds a live licence).

### Runbook defects found

- **A2 and A3** assume the installed build has `doctor`. This machine's installed 0.1.2
  wheel does not (four commands only), so the rows can only be run after installing the
  build under test. The rows should say which build to test.
- **A13** reads as if the check and the run print the same sentence. They do not: the run
  prints `GENERATION FAILED after 8.21s: ... [WinError 10061] ...` and names neither the
  provider nor the base URL.
- **A15** asks for the evidence bundle, which is an interactive-menu action with no
  headless command; a scout cannot produce it.
- **A20** does not say what to expect when the repaired test hangs. In that case the engine
  hangs too (its 300s re-run bound does not release while browser children hold the pipes),
  the patch is left in place and no `adaptation.json` is written.
  **Since this run** the engine is bounded (PR 267, t-1763): the re-run ends at a 300 s wall bound that kills the whole process tree and a 120 s per-test bound that makes a slow test fail as a verification result, a patch that cannot prove itself is restored byte for byte and checked by digest, and `adaptation.json` is always written - even from the `finally` when the run dies before a candidate - so a re-run of A20 should now finish with a receipt that says which of the three happened - kept, with the patch left in place; reverted, with the file restored byte for byte; or `timed-out`, with the file restored and the timeout recorded.

## Verdicts, 2026-12-12 (t-1773, maker-2) - the model rows

A second sitting, on the local model (qwen3.8-27b, stopped as soon as each generation ended).
Evidence under `docs/private/v1-evidence/<row>/`, the detail in each folder's `README.md`.

| row | verdict | one line of proof |
|---|---|---|
| A20 (re-run) | **pass** | The engine finished inside its bounds: `1 candidate(s), 0 kept, 1 reverted, 0 timed out`, `adaptation.json` with `bounds {300, 120}` and `restored_matches_original: True`; `#email-address` -> `#email-addr` was resolved correctly, and the file on disk matches the receipt. |
| A21 | **not run** (superseded 2026-12-12, below) | There is no headless path that executes a package and records a run: three `tancat run` invocations wrote no `run_results.sqlite`, and `assert_run_allowed` has one call site, the UI/menu run (`src/pipeline_run_service.py:114`). |
| A7 | **not run** (superseded 2026-12-12, below) | Same blocker: the run counter only moves on a product-recorded run, so the sixth-run refusal cannot be reached from a headless command. |

### Runbook defects found in this sitting

- **A7 and A21 are marked AGENT, and an agent cannot do them today.** `tancat run` generates
  and does not execute (`--help`: "Exit codes: 0 generated, 1 generation error"), and
  `evidence_cli search --rerun` runs a bare pytest with no counter and no run row. Either
  the rows move to OWNER (the UI/menu run) or the product gains a headless "execute this
  package" command.
- **A20's receipt loses the reason in its tail.** The `re_run.tail` in `adaptation.json` was
  300 characters of pytest-asyncio deprecation warnings, not the failing lines that made it
  revert. A person reading a reverted repair gets no reason from the receipt.
- **A20 does not say that a revert is a correct outcome.** The engine patches the first
  source step and re-runs the whole test; a test that also asserts the old locator on its own
  line still fails, so the patch is reverted. The row reads as if a reverted repair is a
  failure of the engine.

## Verdicts, 2026-12-12 (t-1785, maker-2) - A21 and A7, now that `run-tests` exists

PR 271 added `tancat run-tests <package> [--test NAME]`, which executes a package, records the
run on the free-tier meter and exits 3 at the limit. Both rows were run on a free install
(`TANCAT_LICENCE_FILE` at a path that does not exist), evidence under
`docs/private/v1-evidence/<row>/`.

| row | verdict | one line of proof |
|---|---|---|
| A21 | **pass** | One test, three times, nothing changed: **3** run rows, the meter at **3 of 5**, **1** sidecar for that test and **1** index row - every count three, not six. |
| A7 | **pass** | The fifth run left the meter at **0 of 5 left**; the sixth was refused with **exit 3** and `Free tier run limit reached (5/5 runs in the current 30-day window). Your next free run returns on 11 January.`; the meter still read **5/5** afterwards, so a refused attempt does not count. |

Two notes from the run, neither a fail:
- the A21 package expects `id="email"` on the page, and the scratch site had been left at
  `id="email-address"` from the A20 setup; the page was put back to `id="email"` for these
  runs.
- the evidence index finds these sidecars when it is pointed at the package directory, not
  at the storage root's own evidence folder, where a build scores 0 rows. The row's "one
  index row" is met; the row does not say which directory it means.

## Verdicts, 2026-12-12 (t-1789, maker-2) - A12, the cloud key

| row | verdict | one line of proof |
|---|---|---|
| A12 | **fail** (superseded 2026-12-12, below) | The key authenticates (`key: ok`, `model: listed (37 available)`) and the endpoint is reachable, but every chat call is refused `400 Bad Request` - the gateway requires an `x-opencode-session` header the product cannot send; the same request with that header answers 200. |

Detail, in `docs/private/v1-evidence/A12/`: `check-llm` with the environment alone tested the
*saved* provider (openai-local/llama) and reported `LLM UNREACHABLE`; with explicit flags it
reported `LLM BROKEN RESPONSE - openai / deepseek-v4.1-flash`; generation failed in 0.54s with
the same 400, so no pytest file was written and there was nothing to run with `run-tests`.
`tancat --version` printed the saved setting, not the provider a run used.

### Runbook defects found in this sitting

- **A12's setup does not survive a saved provider setting.** The row says to load the four
  environment variables; the command's precedence is `--provider`, then the saved setting, then
  `$LLM_PROVIDER`, so on a machine that has ever saved a provider the environment is ignored and
  the row tests the local endpoint instead. The row should pass `--provider`, `--model` and
  `--llm-base-url` explicitly.
- **A12 requires `tancat --version` to name "the provider and model actually used".** It prints
  the saved setting, so with flags or the environment it names something else.
- **A12 assumes a plain OpenAI-compatible endpoint.** A gateway that needs an extra header
  (opencode-go needs `x-opencode-session`) is refused 400 on every call, and the product has no
  way to send one. A buyer with such a key cannot use TanCat today.

## Verdicts, 2026-12-12 (t-1795, maker-2) - A12 retried, with the opencode-go provider

PR 274 gave the gateway a named provider that sends its two attribution headers, and PR 275
made it read its own `OPENCODE_GO_*` variables. Same key, same page; evidence under
`docs/private/v1-evidence/A12/` (the earlier fail is kept there as `README-2026-12-12-fail-superseded.md`).

| row | verdict | one line of proof |
|---|---|---|
| A12 | **pass** | `LLM OK - opencode-go / deepseek-v4.1-flash is reachable and responsive.`; 17 tests generated in **215.94 s** (the local 27B took ~11 min on the same page); `tancat --version` then reads `Provider opencode-go, model deepseek-v4.1-flash (the last run)`; `run-tests` executed and recorded one run (17 total, 2 passed, 14 failed). |

Notes from the retry, none of them a row failure:
- **On a machine with a saved provider, all three must be named.** `check-llm` with no flag
  tested `openai-local` at localhost; with `--provider opencode-go` alone it still used the
  saved base URL and model (`http://localhost:8080`, `llama`). Passing `--provider`,
  `--model` and `--llm-base-url` is what makes the row test the cloud endpoint, so the row
  should say so.
- **`tancat --version` reports the last *run*, not the last generation.** Straight after the
  generation it read "the saved setting - no run recorded yet"; only after `run-tests` did it
  name opencode-go. The row's order (version before run) therefore cannot pass as written.
- **14 of 17 generated tests failed on the live page**, mostly on criteria the page cannot
  satisfy ("localisation rules unspecified", "accessibility requirements undefined"). That is
  a generation-quality observation for the owner, not this row's subject.

## Verdicts, 2026-12-17 (t-2001, maker-2) - agent-runnable pre-v1 refresh

Build under test: `origin/main` at `e6a090ce` (PR 310 on top of PR 307-309). Each row ran
under its own fresh temporary HOME, LOCALAPPDATA, APPDATA, USERPROFILE and storage root
under `scratch/t-2001/<ROW>/env` (no model server was running; A9, A15, A20, A21 and A7
used headless Playwright only, no desktop window). The real
`C:/Users/l_a_c/AppData/Local/TanCat` was never passed to a row: all 41 entries kept
their path/type/size/sha256 (see `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/real-tancat-untouched.txt`;
two mtimes in the real folder changed by an external main-checkout Streamlit process on
:8765 during the window, not by these rows, and its run_results.sqlite gained no runs).

| row | verdict | one line of proof |
|---|---|---|
| A17 | **pass** | `Could not reach the licence service - the product runs on the free tier until you connect and retry.` with exit code 1, no new licence file written, and an existing signed copy's sha256 unchanged; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A17/` |
| A13 | **pass** | `LLM UNREACHABLE - could not reach openai-local at http://localhost:8080.` (provider and base URL named); `tancat run` exited 1 in 11s with one `GENERATION FAILED after 8.25s: ...` line and wrote only the empty `evidence/` and `generated_tests/` folders (no half package); the row's own unproven run-sentence wording still names neither provider nor base URL; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A13/` |
| A10 | **pass** | `tests/test_usage_meter.py`: 20 passed; with an old 45-day run and a recent 10-day run seeded, `UsageMeter().summary()` read `used=1, limit=5, remaining=4, next_free_at=2027-01-06T12:46:23Z`, and `licence status` read `Free tier: 4 of 5 runs left this month; 3 of 3 evidence exports left. Next run resets on 6 January.` - the live 30-day clock is unproven as the row says; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A10/` |
| A16 | **pass** | Pro signed licence wrote `report_jira.md` (312 bytes, `report_jira_exists: True`); free fresh root returned `Jira export requires a paid tier. ...`, `report_jira_exists: False`, `jira_report_length: 0`; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A16/` |
| A8 | **pass** | Exports 1-3 exited 0 (`Exported 4 sidecar(s)...`); the fourth exited 1 with `Free tier evidence-export limit reached (3/3 exports in the current 30-day window). Your next free export returns on 16 January. ...`, wrote no `out-4.csv`, and the ledger held exactly 3 entries; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A8/` |
| A15 | **pass** | Generated pytest file present (4027 bytes); refreshed `report.html` opened headlessly as `Test Coverage Report` with run id `20261216-133759-generate`, TC01.01-04, all four test names and stat values 4/1/2/1; CSV parsed 4 rows (`failed, skipped, failed, passed`) with reason/criterion/verdict columns; NDJSON parsed 4 lines; JUnit parsed 4 testcases; bundle zip was valid with 34 entries (4 sidecars + 30 images); the run itself exited 1 (2 failed, 1 passed, 1 skipped on the live site); evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A15/` |
| A14 | **fail** | `run --mode static` exited 0 (9 stories, Resolution accuracy 93.8%, run `20261217-125400-eval`), but `compare` exited 1 with `sqlite3.OperationalError: unable to open database file` (traceback `eval_runner.py:832`); `compare` opens repo-root `evidence/run_results.sqlite` while `run` wrote to the isolated storage root and it never creates the repo folder - defect d-0348 recorded; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A14/` |
| B3 | **pass** | `tier` and `created_at` hand edits both printed `Stored licence: could not be used - This licence file cannot be verified, so it is not being trusted here. Activate the key from your order email again - that replaces the file with a signed one.` then `No licence in force: running as Free Community.` and marked the file `(present, but could not be used)`; untouched copy read `Tier: pro`; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/B3/` |
| B8 | **pass** | `expires_at` = today 2026-12-17 read `Tier: pro`; `expires_at` = yesterday 2026-12-16 read `Tier: free` with `Why: Your licence key expired on 2026-12-16. Running on the free tier with the free limits. ...`; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/B8/` |
| B4 | **pass (product half)** | Simulated second-machine fingerprint mismatch (all three components different) was refused with `This licence was issued to another machine. To move it, run 'tancat licence release' on the old machine, then activate the key here. If the old machine is gone, email hello@tancat.dev.` and `license_status()` read `tier: free`; `deactivate` on the refused copy failed closed (`ok: False`, copy kept and unchanged) and the first-machine copy sha256 was unchanged; the real two-machine hardware half remains OWNER; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/B4/` |
| B9 | **pass** | `decide(build_date=2027-12-08)` with recorded last run `0.1.3` printed `This version was released on 2027-12-08, after your year of updates ended on 2027-12-07. Buy the update, or reinstall the version you own. Version 0.1.3 keeps working. To return to it: pip install 'tancat==0.1.3'. Renew at https://tancat.dev/#pricing ...`; without the record it printed the same opening and `To go back, reinstall the last version released before 2027-12-07 ... https://github.com/tancat-ai/tancat/releases.`; no licence gave `kind: unlicensed, tier: free, may_run: True, message: ''`; tier stayed pro/valid in both window cases; unproven as a buyer meets it; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/B9/` |
| A20 | **pass** | Local page `#email-address` -> `#email-addr`: baseline test passed; failing test wrote junit; `action/adapt.py` reported `adaptation: 1 candidate(s), 1 kept, 0 reverted, 0 timed out`, candidate `#email-address -> #email-addr` (label `email input field`, tier 2 accessible-name match), re-run `1 passed in 0.68s`, `adaptation.json` kept record with `bounds {300,120}`, source changed to `#email-addr` and re-passed; UI `HealingReport` receipt wording remains unproven; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A20/` |
| A7 | **pass** | Five `tancat run-tests` runs exited 0; `licence status` after the fifth read `Free tier: 0 of 5 runs left this month; 3 of 3 evidence exports left. Next run resets on 16 January.`; the sixth exited 3 with `Free tier run limit reached (5/5 runs in the current 30-day window). Your next free run returns on 16 January. Pro removes the cap and adds Jira export, POM and CI runs; request a licence at tancat.dev.`; run rows stayed 5 and meter `used=5, limit=5, next_free_at=2027-01-16`; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A7/` |
| A21 | **pass** | Three unchanged runs exited 0: SQLite had 3 `runs` rows and 3 `test_results` rows; `licence status` read `Free tier: 2 of 5 runs left this month; 3 of 3 evidence exports left.`; the package held 1 sidecar `test_tc01_02_counts[chromium].evidence.json`; EvidenceIndex had 1 row for `tc01_02`; RAG store had 1 learned row (`counts_by_type {'learned': 1}`) with `hit_count: 3` (no second row; the previously unproven learned-row question is now observed); evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A21/` |
| A9 | **pass** | At 5 seeded runs the sidebar read `Free tier: 0 of 5 runs left this month; 3 of 3 evidence exports left. Next run resets on 16 January.`; Test Generator, Run & Fix and Evidence & Reports opened headlessly with no page errors; generation controls and Settings panel opened; `feature_enabled` reported generate/evidence_export/self_heal/rag_learning True and jira_export/pom/ci_runs False (the Self-Healing button renders only with a loaded run); evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/A9/` |
| B10 | **pass (product half)** | Stub relay returned `503 {"error":"upstream_error"}` for `POST /activate` (operation/key/instance_name/fingerprint logged); `licence activate` exited 1 with `Could not reach the licence service - the product runs on the free tier until you connect and retry.`, empty stderr, no licence file written; a misconfigured real Worker remains unproven as the row says; evidence `C:/Users/l_a_c/code/_reports/t-2001-pre-v1/B10/` |

Rows not run in this sitting, and why: A24 waits on the v1.0.0 installer asset; the owner rows
A1-A6, A11, A12, A19, A22, A23, A25, B2, B4's real-hardware second machine and B7 need the
owner at the keyboard (real keys/store keys, clean machine, installer/uninstaller, or
another machine). No listed row was skipped for a missing model server; B10's real
misconfigured-Worker half was not deployed (only the product's stub-relay half ran). The
unproven subparts named by rows remain as written: A13 run-sentence wording, A20 UI
`HealingReport` receipt, B10 real Worker, B4 real two-machine half, A14's failed compare.
