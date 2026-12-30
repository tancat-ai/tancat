"""Guard: BACKLOG.md is a lean active table and the kanban board stays retired."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKLOG = ROOT / "BACKLOG.md"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
PRECOMMIT = ROOT / ".pre-commit-config.yaml"

STATES = {"open", "decision", "needs-info"}
ID_RE = re.compile(r"^(?:B|AI)-\d+|^d-\d+$")
HEADER = "| ID | State | Area | One-line | Next step / link |"


def active_table_problems(text: str) -> list[str]:
    """Return shape problems for BACKLOG.md; empty means the active table is valid."""
    problems: list[str] = []
    lines = text.splitlines()
    if not lines or lines[0] != "# Active backlog":
        problems.append("title must be '# Active backlog'")
    if not text.isascii():
        problems.append("file must be ASCII")
    if len(lines) > 120:
        problems.append(f"file has {len(lines)} lines; maximum is 120")
    banned = [
        "Previous:",
        "Last updated",
        "**Status:**",
        "## \U0001f195",
        "## \u2705",
        "## \U0001f534",
        "## \U0001f7e1",
        "# Fix Log",
        "# Shipped",
        "# Closed",
        "###",
    ]
    for marker in banned:
        if marker in text:
            problems.append(f"closed history or diary marker found: {marker!r}")
    if not any(line.startswith("Open product bugs and decisions only") for line in lines[:8]):
        problems.append("missing active-only note")
    if HEADER not in text:
        problems.append("missing active table header")
        return problems

    start = lines.index(HEADER)
    if start + 1 >= len(lines) or lines[start + 1] != "|---|---|---|---|---|":
        problems.append("missing table separator row")
    rows = [line for line in lines[start + 2 :] if line.strip()]
    if not rows:
        problems.append("table has no rows")
    seen: set[str] = set()
    for number, row in enumerate(rows, start=1):
        if not (row.startswith("| ") and row.endswith(" |")):
            problems.append(f"row {number} is not a table row")
            continue
        cells = [cell.strip() for cell in row.strip("|").split("|")]
        if len(cells) != 5:
            problems.append(f"row {number} has {len(cells)} cells, expected 5")
            continue
        item_id, state, area, one_line, link = cells
        if not ID_RE.match(item_id):
            problems.append(f"row {number} has invalid ID {item_id!r}")
        if item_id in seen:
            problems.append(f"duplicate ID {item_id}")
        seen.add(item_id)
        if state not in STATES:
            problems.append(f"{item_id} has invalid state {state!r}")
        if not area or not one_line or not link:
            problems.append(f"{item_id} has an empty cell")
    return problems


def test_backlog_is_the_lean_active_table() -> None:
    assert active_table_problems(BACKLOG.read_text(encoding="utf-8")) == []


def test_guard_rejects_old_diary_and_closed_sections() -> None:
    poisoned = "# Active backlog\n\nLast updated: 2026-10-24\n\n## \u2705 Shipped\n\n- old\n"
    problems = active_table_problems(poisoned)
    assert any("closed history" in problem or "Last updated" in problem for problem in problems)


def test_kanban_board_and_script_cannot_return() -> None:
    assert not (ROOT / "kanban.html").exists()
    assert not (ROOT / "scripts" / "maintenance" / "kanban.py").exists()
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    names = set(tracked.splitlines())
    assert "kanban.html" not in names
    assert "scripts/maintenance/kanban.py" not in names


def test_backlog_rows_pin_current_eval_and_purchase_facts() -> None:
    """The row facts the review found stale must not drift back."""
    text = BACKLOG.read_text(encoding="utf-8")
    assert "102/114 = 89.5%" in text
    assert "7 false positives (11.3%)" in text
    assert "fixtures/heldout_runs/RUNS.md" in text
    assert "89/113" not in text
    assert "| B-114 | open | eval |" in text and "t-2077" in text
    assert "| B-115 | open | ingestion |" in text and "t-2078" in text
    assert "| B-116 | decision | ci |" in text and "q-0397" in text
    assert "| B-051 | open | metering | docs do not say deleting the local counters resets the free caps |" in text
    assert "| B-084 | decision | licensing | no self-serve Pro trial; Pro is bought online as a key |" in text


def test_board_machinery_is_gone_from_ci_and_pre_commit() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    precommit = PRECOMMIT.read_text(encoding="utf-8")
    assert "kanban-freshness" not in workflow
    assert "kanban-freshness" not in precommit
    assert "scripts/maintenance/kanban.py" not in workflow
    assert "scripts/maintenance/kanban.py" not in precommit
    assert "python3 scripts/maintenance/private_content_guard.py --check-private" in workflow
