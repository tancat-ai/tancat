# TanCat CLI spec - written from behaviour, 2026-11-04

**Feature ID:** CLI-001
**Created:** 2026-11-04
**Updated:** 2026-12-01
**Status:** Accepted 2026-12-01 - all five must-fix findings agreed; the single leave word is Quit
**Priority:** Must fix before launch
**Depends on:** -

Evidence: the CLI was driven as a user on this machine (Windows, Python 3.14, repo venv).
Every finding quotes or cites what was actually seen. Raw transcripts:
`walk80.txt` (menu walk at 80 cols), `walk120.txt` (120 cols),
`plan.txt` (plan-gate walk with the offline fake LLM), kept outside the repo in the
author's `.clowder/tmp/` (disposable). What was NOT driven is listed at the end.

---

## Summary (two minutes)

The headless half of the CLI is in good shape: `tancat run` and `tancat check-llm` have
stable flags, documented exit codes (0/1/2) and a `--json` contract that CI already depends
on. The interactive menu is the weak half: it has never been walked as a user, and the walk
found one prompt that traps a user who follows its own instructions, three overlapping ways
to quit with two different wordings for the same thing, an exit message that contradicts
what actually persists, screen borders that do not line up at any width, and a menu whose
numbering silently changes meaning mid-session. None of this is architectural; all of it is
small, local fixes. The spec below says what the CLI must do, what must not change, and
ranks the fixes.

---

## 1. Who the CLI is for

Two users, one binary:

1. **A person at a terminal** - a QA engineer who wants a guided walk from story to
   generated tests, without opening the Streamlit UI. The interactive menu exists for them,
   and only them: the UI is the primary interface; the menu is the terminal-first path and
   the demo path.
2. **CI and scripts** - a GitHub Action, a script, or an agent calling `tancat run` and
   `tancat check-llm` with flags, reading JSON and exit codes, never seeing a menu.

Every command must serve one of these two without making the other pay for it.

## 2. Command surface (as it should be, and mostly already is)

```
tancat                     Interactive menu (default when no args).
tancat run [flags]         Headless generation. CI/script friendly.
tancat run-tests <DIR>     Run a generated package's tests; counts the run (t-1783).
tancat check-llm [flags]   Probe the configured LLM endpoint.
tancat licence activate KEY | status | release
tancat config set|get update_check on|off
tancat update [--check]
tancat --help | --version
```

Verified today: all of these exist and respond. `tancat --help` prints a full, readable
guide including a first-run example and the URL allow-list. `tancat --version` prints
version, commit, Python, platform, provider/model. `tancat licence status` prints the
licence state and file path. `tancat update --check` prints "You have the latest version,
0.1.2." and exits 0.

The one gap: `tancat licence --help` is not a help screen. It prints one usage line to
stderr and exits 2 (finding 4).

The menu's role now that Streamlit exists: keep it, but treat it as the guided tour - the
menu label says "Mirrors the Streamlit app workflow" and it does. It must stay optional,
never the only documented path.

## 3. Output contract

**Exit codes** (verified today unless marked):

| Command | Codes |
|---------|-------|
| interactive menu | 0 normal leave, 130 Ctrl+C ("Interrupted. Goodbye!"), 1 unexpected error, 2 bad LLM_PROVIDER config |
| `tancat run` | 0 generated, 1 generation error, 2 configuration error (documented in `run --help`, confirmed: bad URL and bad provider both exit 2) |
| `tancat check-llm` | 0 healthy, 1 unhealthy, 2 config error |
| `tancat licence ...` | 0 ok, 1 failure, 2 usage (incl. `--help`, see finding 4) |
| unknown subcommand/flag | 2 |

**JSON**: every command a script or agent would call must offer `--json` and must keep
stdout clean of prose when it is set. Today `run` and `check-llm` have `--json`. The `run`
JSON object (from `src/cli/headless.py:449-474`) is the frozen contract - see "must not
change". Not verified: whether a real `--json` run stays stdout-clean end to end (see
"unverified").

`licence status`, `config`, and `update` are low-frequency human commands; prose is fine,
but their exit codes above must hold.

## 4. Interactive experience (as it should be)

Verified behaviour the spec keeps, plus the fixes the findings imply:

- **Choosing**: type a number and Enter, or arrow keys and Enter. `Q` quits from
  every screen where quitting is allowed; `B` goes back one screen; `M` returns to
  the main menu. The footer shows `[B] Back  [M] Main Menu  [Q] Quit` in that order.
- **Defaults**: prompts with a default show it in the form "(current: X)" - the Jira key
  prompt does this correctly. Enter keeps the default. Keep that convention everywhere.
- **Leaving**: the numbered list carries actions only; the `Q` shortcut in the footer is
  the single way to leave, with one message. The 2026-11-04 walk found three ways and two
  wordings (finding 1); fixed on 2026-12-02.
- **Ctrl+C**: anywhere, prints "Interrupted. Goodbye." and exits 130 without a traceback.
  (Verified: the piped path prints "Interrupted." from menus; the top-level handler exists
  in `_run_interactive`.)
- **The plan gate**: after "Build Living Test Plan", the conditions table prints, then a
  review menu: Edit a condition / Sign off and confirm / Cancel. Signing off asks
  tester name (default "Anonymous") and optional notes, then "Plan signed off. Generation
  unlocked." The pipeline refuses to run an unsigned plan with a clear message. Keep this
  gate exactly; the cancel item says what it does (finding 10).

## 5. How it starts

The docs today say `bash launch_cli.sh` (README.md:79, docs/PROJECT_KNOWLEDGE.md:23). A
Windows user without Git Bash has no documented path. As it should be:

- **Windows**: `tancat` (installed console script after `uv sync`), or
  `.venv\Scripts\python -m cli.main`. No bash.
- **macOS/Linux**: `tancat`, or `python -m cli.main`; `launch_cli.sh` stays as a convenience.
- `launch_cli.sh` must stop doing a full `uv sync` on every start, or say so up front: on
  this machine one start spent 23.8 s syncing and uninstalled 47 packages before the menu
  appeared (front door's measured run, same machine). The menu itself starts in well under
  a second from the venv.

## 6. What must NOT change

CI depends on these; the spec pins them:

1. `tancat run`'s flags exactly as printed by `tancat run --help` today: `--story`,
   `--url`, `--criteria`, `--workspace`, `--storage-root`, `--pom`, `--no-pom`,
   `--consent-mode`, `--provider`, `--model`, `--llm-base-url`, `--llm-api-key`,
   `--header`, `--credential-profile`, `--ignore-file`, `--jira-project-key`,
   `--skeleton-file`, `--conditions-file`, `--danger-zone`, `--allowed-domains`,
   `--allow-private-networks`, `--json`.
2. The exit-code triple 0/1/2 and their meanings.
3. The `--json` object key set: `ok`, `exit_code`, `mode`, `package`, `manifest`,
   `workspace`, `test_count`, `conditions`, `unresolved`, `skipped_lines`, `ignores`,
   `pom_mode`, `provider`, `model`, `duration_s`, `license`, `usage`, `reports`.
4. The URL allow-list rules as worded in `run --help` (localhost / staging / -dev / .test /
   .local safe; everything else needs `--danger-zone` or `--allowed-domains`).
5. An unknown `--provider` is refused with exit 2, not defaulted.

## 7. Findings, each with its fix

### Must fix before launch

1. **Three ways to leave, two words for the same thing.** At the 2026-11-04 walk the
   main menu offered `[5] Exit`, `[6] Quit`, and a `[Q] Quit` shortcut bar. Exit said
   "Your story, URL and plan are not persisted between runs."; Quit said "Quitting
   without saving." Same behaviour, different words. *Fix (owner, 2026-12-02)*: the
   numbered list carries actions only; Quit is the single `[Q] Quit` shortcut in the
   footer, with one message. The earlier 2026-12-01 fix kept one word, Quit.
2. **The Additional URLs prompt traps a user who follows it.** It says "Additional URLs
   (one per line, empty line to finish)", but the code (`menu_renderer.py:613-623`) only
   breaks on an empty line when at least one URL has been typed. With no additional URLs,
   Enter does nothing, forever; the only escape is Ctrl+D/Ctrl+Z, which the prompt never
   mentions. Verified in the drive: the first empty line was swallowed. *Fix*: break on the
   first empty line; an empty list is a valid answer.
3. **`tancat licence --help` exits 2.** Every other `--help` exits 0 with real help; this
   one prints one usage line to stderr and exits 2. Scripts probing for help get a
   failure. *Fix*: a real help screen, exit 0.
4. **Screen borders never line up.** The header box is drawn at terminal width minus 2;
   the separator line under the menu is drawn at full width, so it overhangs by 2 columns
   on every screen, at every width (seen at 80: box 78 vs separator 80; at 120: box 118
   vs separator 120). *Fix*: one width function for every border line.
5. **The exit message contradicts what persists.** "Your story, URL and plan are not
   persisted between runs" - but consent mode, POM mode and the Jira key ARE persisted
   (saved via `save_setting` at the moment they are set, `src/cli/main.py` POM/Jira/consent
   handlers). A user who trusts the message is surprised next start. *Fix*: the message
   says what persists and what does not.

### Fix later (tracked, not launch-blocking)

6. **Menu numbering changes meaning mid-session.** `[3]` is "Enter User Story" before a
   story exists, "Enter Target URLs" while a story exists with no URL, and "Re-enter
   Target URLs" after. Item count jumps 6 -> 13 after one story. A user who learned the
   numbers hits the wrong thing. *Fix*: stable order and stable labels, or letter
   shortcuts for the core four.
7. **The 78-wide rule above the header box never grows.** At 120 columns the boxes widen
   but the `====` rule above them stays 78. Same fix family as finding 4.
8. **State panel shows unset defaults as if configured.** After entering only a story,
   the panel reads "Consent : auto-dismiss", "POM Mode : OFF", "Jira : TEST" - values the
   user never chose. "TEST" as a silent Jira default especially invites accidental
   evidence exports. *Fix*: show "not set" until the user sets each, and mark Jira's
   default explicitly.
9. **`tancat run` conflates a malformed URL with a non-allow-listed one.**
   `--url not-a-url` produces the allow-list error ("not on the safe allow-list ... Set
   --danger-zone"). *Fix*: parse first; a malformed URL is a different, shorter error.
10. **"Skip sign-off" wording.** Choosing it printed "Plan not signed off. Generation
    will be locked." but the main menu still offered "Run Intelligent Pipeline", which
    then refused. The label implied you skip ahead; the truth is you cannot generate.
    *Fix (2026-12-03)*: the item is now "Cancel", with the C shortcut. The test-table
    menu's "Skip" is now "Use the plan as it is", with S.
11. **Double colon in the URL prompt.** Rendered as
    `Starting URL (e.g. https://your-site.example/)::` - the prompt already ends in a
    colon and `read_optional` appends another. *Fix*: strip one.
12. **No documented Windows start path** (see section 5). *Fix*: README and
    docs/PROJECT_KNOWLEDGE.md lead with `tancat` / `python -m cli.main`, and say what
    `launch_cli.sh` costs (full `uv sync` each start).
13. **Menu prompts collide when stdin is piped.** In the piped path the prompts
    `Enter selection:`, `Starting URL ...` and `Additional URLs ...` all land on one line
    with no separators. Cosmetic only for real terminals; matters for scripted walks and
    captured transcripts. *Fix*: newline before each prompt.
14. **The conditions table ignores the CLI's width fallback.**
    `_display_conditions_table` (`pipeline_runner.py`) calls
    `shutil.get_terminal_size((120, 24))` directly rather than the retro UI's width helper.
    A narrow terminal gets a 120-column table. *Fix*: use the shared width function.

## 8. What was not verified (say so, do not guess)

- **No screen past the plan gate was driven**: "Expand into Test Rows", "Run Intelligent
  Pipeline" and every post-run screen (reports, evidence, self-heal) need a live LLM and a
  browser scrape; the brief stopped before both. The plan gate itself was reached with the
  offline fake LLM (`scripts/fake_llm.py`, in-process server) - no model, no scrape.
- **Whether `tancat run --json` keeps stdout clean** through a real generation - not
  checked without a full run.
- **Arrow-key/colour behaviour on a real Windows console** (the `msvcrt` path): the walk
  used the piped/Git-Bash path, which the code keys off automatically. Colour is gated on
  `os.isatty`, so piped output was plain - correct, but the live-colour path was not seen.
- **`tancat licence activate` / `release`** against the real relay: only their refusal
  paths (usage errors, exit 2) were exercised.

---
Transcripts and drivers (outside the repo, disposable, in the author's `.clowder/tmp/`):
`walk80.txt`, `walk120.txt`, `plan.txt`, `drive_cli.py`, `drive_plan.py`,
`answers1.txt`, `answers_plan.txt`.