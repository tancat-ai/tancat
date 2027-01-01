# Issue Tracker

**Type:** Local markdown

**Location:** `BACKLOG.md` at the repo root.

`BACKLOG.md` is a short active table: open product bugs and decisions only.
Shipped work is recorded in `CHANGELOG.md`; closed history lives in the
gitignored private archive. There is no generated board; the active table is the only view.

The table has one row per active item:

| ID | State | Area | One-line | Next step / link |
|---|---|---|---|---|

- `ID` is stable: `B-XXX` for bugs, `AI-XXX` for improvements/features,
  `d-XXXX` for defects tracked in eval records.
- `State` is one of `open`, `decision` or `needs-info`.
- `Area` is one short word (provider, journey, eval, licensing, metering, ...).
- `One-line` states the problem or decision in one sentence.
- `Next step / link` names the next action and the code, test or doc that owns it.

Rules:

- Add a new row at the end of the table with the next free ID; never renumber.
- Do not add closed/done rows, a header diary, or per-item session history.
- When an item ships at ship-it, delete its row and record the change in
  `CHANGELOG.md`; its full history stays in git and the private archive.
- Ideas and deferred work stay in the private roadmap or archive unless they
  become genuinely active.
- `scripts/parity_gate.py --live` records one `open` summary row for a failing run (updating any existing live-parity summary row); the full DIFF rows stay in the gate JSON, not in `BACKLOG.md`.

**External PRs as triage surface:** No - this is a solo project.
