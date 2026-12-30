# Contributing to TanCat

Thank you for your interest in contributing to TanCat! This document explains how to get involved, what we expect from contributors, and how to get your changes accepted.

---

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [How to Report a Bug](#how-to-report-a-bug)
- [How to Request a Feature](#how-to-request-a-feature)
- [Security](#security)
- [Development Setup](#development-setup)
- [Dependency Management](#dependency-management)
- [Making a Pull Request](#making-a-pull-request)
- [Coding Standards](#coding-standards)
- [Commit Message Format](#commit-message-format)

---

## Code of Conduct

This project follows the [Contributor Covenant Code of Conduct](https://www.contributor-covenant.org/version/2/1/code_of_conduct/).
By participating you agree to abide by its terms. Please be respectful and constructive in all interactions.

---

## How to Report a Bug

1. **Search existing issues first** - your bug may already be reported.
2. If not, open a [Bug Report issue](https://github.com/tancat-ai/tancat/issues/new?template=bug_report.yml).
3. Include:
   - A clear, descriptive title
   - Steps to reproduce the problem
   - What you expected to happen vs. what actually happened
   - Your OS, Python version, and LLM provider and model in use
   - Any relevant error output or screenshots

---

## How to Request a Feature

1. Open a [Feature Request issue](https://github.com/tancat-ai/tancat/issues/new?template=feature_request.yml).
2. Describe the problem you are trying to solve, not just the solution you have in mind.
3. If you plan to implement it yourself, say so - we will prioritise reviewing it.

---

## Security

If you discover a security vulnerability, please do **not** open a public issue. See [SECURITY.md](SECURITY.md) for responsible disclosure guidelines.

---

## Public-repo safety

This repository is public and stays public. Private notes live under the
gitignored `docs/private/` directory and are never committed. A blocking CI
job, **Private Content Guard**, runs:

```bash
python scripts/maintenance/private_content_guard.py --check-private
```

It reads the committed public tree via `git ls-files` and never reads the
contents of `docs/private/`. It fails with the file, line and match when it finds:

- local user-profile paths (Windows and macOS home paths; Linux home paths in
  fixture or evidence files) in tracked text files, including root docs,
  notebooks, tests and source;
- old personal-handle repository links;
- the removed private ops files and any reference to their paths;
- a tracked file under `docs/private/` (the private directory must stay untracked and gitignored);
- an absolute Windows, macOS or Linux home path in a tracked fixture, evidence
  file or committed run output (`fixtures/`, `docs/`, `exported_tests/`,
  `generated_tests/`, `screenshots/`, `evidence/`, `training_data/`,
  `scripts/archive/`);
- an XML/HTML `hostname` attribute;
- the current user's name (derived from the environment at check time) or the
  current machine name in run output;
- an absolute citation to a gitignored path that names a file, such as a local
  `scratch/` or `docs/private/` path. The published relative form used by the
  committed evidence (`scratch/gate1_out_.../test.py:44`) is allowed and
  documented in `fixtures/heldout_runs/2026-10-24/README.md`.

It cannot see:

- text inside images, screenshots, PDFs or other binaries, for example a photo
  of a desktop or a terminal;
- untracked or gitignored files - they are not published;
- secrets in source comments or documentation - the secret-scan and gitleaks
  jobs cover credentials, including a full-history scan;
- a plain user or machine name written in prose outside run output. The
  hostname is also the public handle, so prose mentions are not flagged; a home
  path in the same file is still caught.

Run it locally before a release-shaped change:

```bash
python scripts/maintenance/private_content_guard.py --check-private
```

It is stdlib-only plus git, so it needs no `uv sync`.

---

## Development Setup

**Requirements:** Python 3.14, [uv](https://github.com/astral-sh/uv), Git, and a model endpoint (llama.cpp, Ollama, LM Studio, or a cloud provider)

```bash
# 1. Fork and clone
git clone https://github.com/<your-username>/tancat.git
cd tancat

# 2. Install dependencies with the PDF reader and CPU OCR (do NOT use pip)
uv sync --extra pdf --extra ocr

# 3. Activate virtual environment
source .venv/Scripts/activate   # Windows (Git Bash)
source .venv/bin/activate        # macOS / Linux

# 4. Install Playwright browsers
uv run playwright install chromium

# 5. Configure environment
cp .env.example .env
# Edit .env if needed. The default provider is openai-local on
# http://127.0.0.1:8080/v1; set OLLAMA_TIMEOUT=300 for Ollama.
```

> **Always use `uv add <package>` to add dependencies. Never use `pip install` directly.**
> `pip` is not on PATH in this project's virtual environment.

---

## Dependency Management

Dependencies are managed with [uv](https://github.com/astral-sh/uv) and pinned in `uv.lock`. Use
`uv sync --extra pdf --extra ocr` to install the full product environment and `uv add <package>` to add or change a dependency; never use `pip install`.
To check for known vulnerabilities in current dependencies:

```bash
uvx pip-audit
```

Run `uvx pip-audit` as part of your local review before submitting a pull request that updates
dependencies.

### Automated updates (Dependabot)

Dependabot is configured in [`.github/dependabot.yml`](.github/dependabot.yml) and replaces manual
dependency watching.

- **Weekly, on Mondays.** Update pull requests are opened on that schedule, grouped to keep the
review queue small: one pull request for Python (`uv`) minor and patch bumps, and one for GitHub
Actions. Major version bumps arrive as their own pull request, because this repo pins some
dependencies on purpose.
- **Security alerts are on.** A known vulnerability in a pinned dependency raises a Dependabot
alert in the repository's Security tab, independent of the weekly update pull requests.
- **Deliberate holds are excluded where listed.** The `uv` ecosystem has an `ignore` list for the
dependencies marked as ignored in the table below; Dependabot opens no update pull request for an
ignored dependency. Exact pins such as rapidocr are tracked by the review-by date instead. The table
is the durable control: when a hold changes, update the table, `.github/dependabot.yml` and
`uv.lock` together.
- **There is no npm ecosystem** - the repo has no `package.json` or JS lockfile.

Every Dependabot pull request is a normal pull request: it is reviewed and merged like any other
change, and it does not merge itself.

### Dependency holds

Review this table before every release and at each review-by date.

| Dependency | Held range | Reason | Since | Revisit trigger | Review-by date |
|---|---|---|---|---|---|
| torch | `<2.16` (`torch>=2.0,<2.16`) | rapidocr 3.10.1's legacy PyTorch checkpoint is refused by torch 2.16 (`UnpicklingError: weights_only=True` with a checkpoint not in zipfile format), failing CPU OCR tests | 2026-12-24 | rapidocr supports 2.16, or OCR review q-0576 | 2027-03-31 |
| grpcio | 1.83.0 (Dependabot ignore retained; constraint lifted 2026-12-09 by t-1658) | Python 3.15 move; the RAG keepalive bisect cleared grpcio, so no runtime pin remains and `uv.lock` resolves 1.86.0 - only the Dependabot ignore remains | 2026-10-11 | Python 3.15 move - confirm and remove the stale ignore | 2027-03-31 |
| pymilvus | `==3.0.0` | RAG keepalive ping fix upstream: 3.0.2 caused "Too many pings" GOAWAYs; 3.0.4 measured not good enough (t-1662) | 2026-10-11 | RAG keepalive ping fix upstream - re-run `scripts/uat.py --all-sites` | 2027-03-31 |
| rapidocr | `==3.10.1` | Exact pin: the vendored PP-OCRv6 model paths and PyTorch engine wiring are validated against 3.10.1; relaxing the pin could let an untested release into the lock. The review-by date is the check. | 2026-12-14 | Review-by date is the check; post-launch OCR review q-0576 | 2027-03-31 |
| python | `requires-python >=3.14,<3.15` (and `faiss-cpu` via `milvus-lite`) | faiss-cpu 1.16.1 has Windows wheels only through cp314 and no cp315 wheel on any platform; pyclipper (latest 1.4.0) also has no cp315 wheel on any platform, so the optional `[ocr]` extra is blocked on 3.15; `pyproject.toml` holds `requires-python = ">=3.14,<3.15"`. t-2329 found 16 locked packages lacking cp315 Windows wheels at their locked versions - most latest versions have them and need `uv lock --upgrade` when revisiting | 2026-12-27 | faiss-cpu AND pyclipper (if OCR stays) publish cp315 win_amd64 wheels, or q-0491 replaces Milvus Lite with sqlite-vec | 2027-03-31 |

`rapidocr==3.10.1` stays an exact pin rather than a compatible range. The vendored PP-OCRv6 files
and the PyTorch engine parameters in `src/ocr_backends.py` are validated against 3.10.1, and the
torch hold above exists because torch 2.16 breaks that release. Relaxing the pin could let an
untested rapidocr release enter `uv.lock` without the OCR review. The review-by date is the check:
at each review, inspect new rapidocr releases and run the OCR tests before moving the pin and the
torch hold together.

---

## Making a Pull Request

1. **Create a branch** from `main` with a descriptive name:
   ```bash
   git checkout -b feat/your-feature-name
   # or
   git checkout -b fix/the-bug-you-are-fixing
   ```

2. **Write your code** following the standards below.

3. **Run the quality checks** before pushing:
   ```bash
   bash fix.sh          # ruff lint + ruff format + mypy
   pytest tests/ -v     # unit tests - must be green
   ```

   Before pushing, run `python scripts/maintenance/sync_and_refresh.py`. It fetches and merges `origin/main` and regenerates the local 3D map (gitignored, built on demand). It stages and commits nothing; run the tests, then commit.

4. **Stage and review your changes:**
   ```bash
   git add -A
   git diff --staged --stat
   ```

5. **Commit** with a clear message (see format below).

6. **Open a Pull Request** against `main`. Fill in the PR template completely.
   A reviewer will respond within a few business days.

### What makes a PR likely to be accepted

- It solves one clearly defined problem
- All new functions have full type annotations
- New behaviour is covered by unit tests in `tests/`
- `bash fix.sh` and `pytest tests/ -v` both pass cleanly
- It does not modify [protected files](AGENTS.md#3-protected-files--do-not-modify-without-explicit-instruction) without prior discussion

---

## Coding Standards

This project enforces the following non-negotiable rules:

| Rule | Detail |
|------|--------|
| **Package manager** | `uv add` only - never `pip install` |
| **Type hints** | All functions must have full type annotations - no exceptions |
| **Test format** | Generated tests use pytest sync format (`def test_...`) - never `async def` |
| **Testable helpers** | Logic goes in `src/<module>.py` - never directly in `streamlit_app.py` |
| **Linting** | `ruff check` must pass cleanly |
| **Type checking** | `mypy` must pass cleanly |
| **Tests** | `pytest tests/ -v` must be green before any commit |

Run all checks at once:
```bash
bash fix.sh && pytest tests/ -v
```

### New module checklist

If you are adding a new `src/` module:

1. Create `src/<module_name>.py` with full type annotations
2. Create `tests/test_<module_name>.py` with unit tests
3. Import into `streamlit_app.py` if needed - never define logic there directly
4. Run `ruff check src/<module_name>.py` and `mypy src/<module_name>.py`
5. Ensure all Playwright imports are at module level (not inside function bodies)

---

### Saying "shipped" (the rule a page must follow)

**A feature is shipped when a named test proves it, not when the code exists.**

A page may put `shipped` or `available` in its status line only if the same
section carries a marker naming the test that proves it:

```markdown
> **Status:** shipped - Phase 7 (... your feature ...)

<!-- shipped-check: tests/test_ci_report.py::test_report_main_writes_comment_payload -->
```

The checker (`scripts/check_shipped_claims.py`, also run as
`tests/test_shipped_claims.py`) collects **every** marker in the section - a
broad claim with three proofs must be proved three times - and runs them. A
marker counts only when its test **passes with an assertion**. These are
refusals, each reported with the file, the line and the section:

- no marker, or a marker naming a test that does not exist;
- a test that fails, or that **breaks pytest's collection** (the report names
  that marker, not every other page);
- a test that is **skipped** or **xfail** - a skip is the absence of proof, not a
  pass;
- a test that **asserts nothing** - green means nothing if the test proves
  nothing.

A marker inside a `###` subsection counts for the `##` claim, and the report
names the subsection. It never passes quietly.

**It is a heuristic, and it says so.** The assertion read proves that a named test
exists, is not skipped, runs green and contains something assertion-shaped - not
that the assertion is meaningful. `assert True` passes it, an `assert` inside a
nested helper passes it, a call whose name merely contains `fail`/`raises`/`to_have_`
passes it, and the class part of a node id is not matched. The checker prints
these limits every run; the full list is in the module docstring. Treat a green
fence as "someone wrote a proof and it ran", never as "the claim is true".

Two things follow, and both are deliberate:

- **Writing the docs first is fine - the page goes red until the test exists.** A
  red docs check is a task list, not a broken build; the alternative is the lie
  this rule exists to stop (a shipped line for a feature nothing exercises).
- **The compiler will not save you.** The dead-code scan beside this check
  (`test_no_new_dead_code_outside_the_baseline`) finds unused locals, unused
  parameters and unreachable statements - **not** unused functions, which need a
  much noisier setting. And it would **not** have caught the ignore list: that
  matcher was referenced, imported and unit-tested - what was missing was any path
  that called it on a run. Referenced is not shipped.

## Commit Message Format

Use plain, descriptive imperative sentences. No backticks in commit messages.

```
Add evidence tracker module with sidecar JSON output
Fix scraper failing silently when URL has no scheme
Update prompt rules to require evidence_tracker methods
```

Do not use:
- Conventional Commits format (`feat:`, `fix:` prefixes) - not required here
- Backtick characters in the message - they cause rendering issues
- Generic messages like "fix bug" or "update code"

---

## Questions?

Open an [issue](https://github.com/tancat-ai/tancat/issues/new/choose) for anything
that does not fit a bug report or feature request.
