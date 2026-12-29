#!/usr/bin/env python3
"""Generate the public kanban.html from BACKLOG.md.

The roadmap now lives under the ignored ``docs/private/``. A default run is
public-only: it reads BACKLOG.md and never reads anything under ``docs/private/``,
so the committed board carries no private content. ``--with-private`` includes
the private roadmap for a local view - that output must not be committed.
``--check-private`` fails when a committed board carries private content, a
tracked fixture/evidence path carries developer-machine content, or any tracked
file carries a local home path, an old repository-handle link, or a removed
private ops path (the blocking CI guard); ``--check`` runs the board guard, then
checks freshness.

BACKLOG.md  -> bugs, issues found, unplanned changes
ROADMAP.md  -> planned features and milestones (private; local view only)

Items sharing an ID are deduplicated; when the roadmap is included its status
wins for column assignment.
"""

from __future__ import annotations

import getpass
import os
import platform
import re
import socket
import subprocess
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from html import escape as html_escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
BACKLOG_PATH = ROOT / "BACKLOG.md"
PRIVATE_DIR = ROOT / "docs" / "private"
ROADMAP_PUBLIC_PATH = ROOT / "docs" / "plans" / "ROADMAP_ROADTO_PRODUCTION.md"
ROADMAP_PRIVATE_PATH = PRIVATE_DIR / "ROADMAP_ROADTO_PRODUCTION.md"
KANBAN_PATH = ROOT / "kanban.html"

# -- Developer-machine guard ---------------------------------------------------

#: Tracked roots that hold fixtures, evidence, or committed run output. Source,
#: tests, and agent notes are outside this list: a home path in a code comment
#: is a different guard's problem, and historical docs are prose (see the
#: CONTRIBUTING note for what this deliberately cannot see).
MACHINE_SCAN_ROOTS: tuple[str, ...] = (
    "fixtures",
    "docs",
    "exported_tests",
    "generated_tests",
    "screenshots",
    "evidence",
    "training_data",
    "scripts/archive",
)

_DOCS_ROOT = "docs"
_MIN_IDENTITY_LEN = 3

#: An ABSOLUTE citation to an ignored directory must name a file (with an
#: extension) or a file:line. The t-0912 scrub publishes the safe relative form
#: (``scratch/gate1_out/...``) and the README says so; only a machine-absolute
#: form is a leak.
_IGNORED_CITATION_RE = re.compile(
    r"(?<![\w.-])(?:[a-z]:/|/)[^\s`'\"<>]*(?:scratch|docs/private|graphify-out"
    r"|\.zvec-grep|evidence)/[^\s`'\"<>]*\.[A-Za-z0-9]{1,8}(?::\d+)?"
)

#: Any absolute Windows / macOS / Linux home path, matched after backslashes
#: are normalised to forward slashes (JSON-escaped paths included).
_HOME_PATH_RE = re.compile(
    r"(?i)(?:[a-z]:/+(?:Users|Documents and Settings)/+|/c/Users/+|/(?:home|Users)/+)"
    r"([^/\s\"'<>]+)"
)

#: An XML/HTML attribute, not the word ``hostname`` in prose.
_HOSTNAME_ATTRIBUTE_RE = re.compile(
    r"<\w+[^>]*\bhostname\s*=\s*['\"][^'\"]+['\"]",
    re.IGNORECASE,
)

#: Private ops files removed from the public tree in j-0587. Stored as path parts
#: so this guard's own source does not carry the literal removed paths.
_PUBLIC_REMOVED_PATH_PARTS: tuple[tuple[str, ...], ...] = (
    ("docs", "security", "license-" + "key-" + "ops.md"),
    ("docs", "launch", "launch-" + "checklist.html"),
    ("docs", "plans", "RESEARCH_" + "contact_" + "email_" + "setup.md"),
)
_PUBLIC_REMOVED_PATHS: tuple[str, ...] = tuple("/".join(parts) for parts in _PUBLIC_REMOVED_PATH_PARTS)

#: The old personal-handle repository URL, matched with or without a host/scheme.
#: Built from parts so the old link does not recur literally in the guarded tree.
_OLD_HANDLE_LINK_RE = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?(?:github\.com/)?" + "laca" + "ttano" + r"/tancat-ai/tancat\b"
)

#: User-profile paths caught across the whole public tree: Windows drive and
#: MSYS forms, plus a case-sensitive macOS ``/Users/<name>`` form (so a URL route
#: like ``/users/@me`` is not a match). Linux ``/home/`` paths stay with the
#: fixture/evidence machine scan, where container home directories do not occur.
_WINDOWS_HOME_PATH_RE = re.compile(r"(?i)(?:[a-z]:/+Users/+|/c/" + r"Users/+)[^/\s\"'<>]+")
_MACOS_HOME_PATH_RE = re.compile(r"/Users/[^/\s\"'<>]+")

_BINARY_SUFFIXES = frozenset(
    {
        ".7z",
        ".bin",
        ".bmp",
        ".db",
        ".gif",
        ".gz",
        ".ico",
        ".jpeg",
        ".jpg",
        ".mp4",
        ".otf",
        ".pdf",
        ".png",
        ".sqlite",
        ".ttf",
        ".webm",
        ".webp",
        ".woff",
        ".woff2",
        ".zip",
    }
)


class DeveloperMachineFinding:
    """One developer-machine shape found in a tracked file."""

    def __init__(self, path: str, line: int, kind: str, matched: str) -> None:
        self.path = path
        self.line = line
        self.kind = kind
        self.matched = matched

    def format(self) -> str:
        """Render as ``file:line: kind: match`` for the CI log."""
        return f"{self.path}:{self.line}: {self.kind}: {self.matched!r}"


# ── Column mapping ──────────────────────────────────────────────────────────

TODO_EMOJIS = {"\U0001f195", "\U0001f534", "\u2753"}  # new, red, ?
PROGRESS_EMOJIS = {"\U0001f7e1", "\U0001f527"}  # yellow, wrench
DONE_EMOJIS = {"\u2705"}  # checkmark

TODO_LABEL = "To Do"
PROGRESS_LABEL = "In Progress"
DONE_LABEL = "Done"

# Standard issue ID patterns
_STD_ID_PAT = r"(?:AI|B|CI|REF|BREAK|FC)-\d+"

# Leading dash strip pattern (em-dash, en-dash, plain hyphen)
_LEADING_DASH_RE = re.compile(r"^[\u2014\u2013-]\s*")


# ── Backlog parser ──────────────────────────────────────────────────────────


def parse_backlog(path: Path) -> list[dict]:
    """Parse BACKLOG.md into structured items with status, id, title."""
    text = path.read_text(encoding="utf-8")

    # Match section headers: ## or ###, optional emoji, optional ID, dash, title
    header_re = re.compile(
        r"^(#{2,3})\s*"  # ## or ###
        r"([\u2705\U0001f195\U0001f7e1\U0001f534\u2753]?)\s*"  # optional emoji
        r"([A-Z]+-\d+\s+)?\s*"  # optional ID
        r"(?:[\u2014\u2013-]\s*)?"  # optional dash
        r"(.+)$",  # rest is title
    )

    status_override_re = re.compile(r"\*\*Status:\*\*\s*([\u2705\U0001f7e1\U0001f534\u2753])\s*(.*)")

    items: list[dict] = []
    current: dict | None = None
    section_emoji: str | None = None

    for lineno, line in enumerate(text.split("\n"), start=1):
        m = header_re.match(line)
        if m:
            level = len(m.group(1))
            emoji = m.group(2) or ""
            item_id = (m.group(3) or "").strip()
            title = (m.group(4) or "").strip()

            # Save previous item
            if current:
                items.append(current)
                current = None

            if level == 2:
                if item_id:
                    current = _make_item(emoji or "\U0001f195", item_id, title, lineno, "BACKLOG.md")
                    section_emoji = None
                else:
                    section_emoji = emoji or "\U0001f195"
                    current = None
            elif level == 3:
                if item_id:
                    sub_emoji = emoji or section_emoji or "\U0001f195"
                    current = _make_item(sub_emoji, item_id, title, lineno, "BACKLOG.md")
        elif current is not None:
            current["content"].append(line)
            sm = status_override_re.search(line)
            if sm:
                current["status_override"] = sm.group(1)

    if current is not None:
        items.append(current)

    return items


# ── Roadmap parser ──────────────────────────────────────────────────────────


def parse_roadmap(path: Path) -> list[dict]:
    """Parse ROADMAP_ROADTO_PRODUCTION.md items from Tier 1-5 sections.

    Skips the summary checklist table, session tracking, and rules.
    """
    text = path.read_text(encoding="utf-8")

    # Match ### headers, capturing ID and title separately
    item_header_re = re.compile(
        r"^###\s+"
        r"(?:\d+[a-z]?\.\s+)?"  # optional number (12b.)
        r"(" + _STD_ID_PAT + r")?\s*"  # optional standard ID (group 1)
        r"(.+)$"  # rest = title (group 2)
    )

    status_re = re.compile(r"\*\*Status[:*]{1,3}\s*`\[([x~SR\s])\]`")

    items: list[dict] = []
    current: dict | None = None
    in_tier = False
    in_checklist = False
    relative_path = _relative_path(path)

    for lineno, line in enumerate(text.split("\n"), start=1):
        # Track tier sections
        if re.match(r"^## Tier \d", line):
            in_tier = True
            in_checklist = False
            continue

        # Stop parsing at these sections
        if re.match(
            r"^(## (?:Summary Checklist|Future Considerations|Session Tracking|Rules for Implementation))",
            line,
        ):
            in_tier = False
            continue

        # Skip the summary checklist table
        if in_checklist:
            if line.startswith("|"):
                continue
            in_checklist = False

        if re.match(r"^\| # \| Item \| Tier \| Status", line):
            in_checklist = True
            continue

        if not in_tier or in_checklist:
            continue

        # Match item headers
        m = item_header_re.match(line)
        if m:
            if current:
                items.append(current)

            raw_id = (m.group(1) or "").strip()
            raw_title = (m.group(2) or "").strip()
            # Strip leading dash (em-dash, en-dash, hyphen)
            title = _LEADING_DASH_RE.sub("", raw_title).strip()

            item_id = raw_id if raw_id else _generate_roadmap_id(title)
            current = _make_item("", item_id, title, lineno, relative_path)
            current["roadmap_status"] = "[ ]"  # default until we find status line

        elif current is not None:
            current["content"].append(line)
            sm = status_re.search(line)
            if sm:
                current["roadmap_status"] = f"[{sm.group(1)}]"

    if current is not None:
        items.append(current)

    return items


def _generate_roadmap_id(title: str) -> str:
    """Generate a readable ID for roadmap items without standard IDs."""
    # Extract phase number
    pm = re.match(r"Phase\s+(\d+[a-z]?)", title)
    if pm:
        return f"PHASE-{pm.group(1)}"

    # Use first significant words from title
    words = [w for w in title.split() if w not in ("the", "a", "an", "for", "of")]
    if words:
        prefix = "-".join(w.upper()[:8] for w in words[:2])
        return f"RD-{prefix}"

    return f"RD-{abs(hash(title)) % 10000:04d}"


# ── Item helpers ────────────────────────────────────────────────────────────


def _make_item(emoji: str, item_id: str, title: str, lineno: int, source_path: str) -> dict:
    # Clean common suffixes: "(2026-...)", "(COMPLETE ...)"
    title = re.sub(r"\s*\(COMPLETE\s*[\u2014\u2013-].*?\)$", "", title).strip()
    title = re.sub(r"\s*\(\d{4}-\d{2}-\d{2}\)$", "", title).strip()
    return {
        "emoji": emoji,
        "id": item_id,
        "title": title,
        "content": [],
        "line": lineno,
        "source_path": source_path,
    }


def _column_for(item: dict) -> str:
    """Determine which column an item belongs in.

    Roadmap status markers take priority over backlog emoji status.
    """
    # Roadmap status wins
    rs = item.get("roadmap_status")
    if rs:
        if rs in ("[x]", "[S]"):
            return DONE_LABEL
        if rs == "[~]":
            return PROGRESS_LABEL
        return TODO_LABEL

    # Backlog status override (from **Status:** line)
    override = item.get("status_override")
    if override == "\u2705":
        return DONE_LABEL
    if override == "\U0001f7e1":
        return PROGRESS_LABEL

    # Backlog emoji
    emoji = item["emoji"]
    if emoji in DONE_EMOJIS:
        return DONE_LABEL
    if emoji in PROGRESS_EMOJIS:
        return PROGRESS_LABEL
    return TODO_LABEL


# ── Merge logic ─────────────────────────────────────────────────────────────


def merge_items(roadmap_items: list[dict], backlog_items: list[dict]) -> list[dict]:
    """Merge roadmap and backlog items, deduplicating by ID.

    Roadmap items are added first (features). Backlog items merge in by ID.
    For shared IDs, roadmap status wins for column assignment.
    """
    merged: dict[str, dict] = {}

    # Roadmap first
    for item in roadmap_items:
        rs = item.get("roadmap_status", "")
        if rs == "[R]":
            continue  # skip removed items
        merged[item["id"]] = item

    # Backlog second
    for item in backlog_items:
        bid = item["id"]
        if bid in merged:
            existing = merged[bid]
            existing["content"].extend(item.get("content", []))
            existing["backlog_line"] = item.get("line", 0)
            if "roadmap_status" not in existing:
                existing["emoji"] = item.get("emoji", "")
                existing["status_override"] = item.get("status_override")
        else:
            merged[bid] = item

    return list(merged.values())


# ── HTML generator ──────────────────────────────────────────────────────────


def generate_html(items: list[dict], source_updated: str, *, roadmap_used: bool = False) -> str:
    """Generate a self-contained kanban HTML page."""
    columns: dict[str, list[dict]] = {
        TODO_LABEL: [],
        PROGRESS_LABEL: [],
        DONE_LABEL: [],
    }
    for item in items:
        col = _column_for(item)
        columns[col].append(item)

    done_count = str(len(columns[DONE_LABEL]))
    roadmap_count = sum(1 for it in items if "ROADMAP" in it.get("source_path", ""))
    backlog_count = len(items) - roadmap_count
    if roadmap_used:
        source_line = (
            f"Generated from <code>BACKLOG.md</code> ({backlog_count}) + "
            f"<code>ROADMAP_ROADTO_PRODUCTION.md</code> ({roadmap_count})"
        )
    else:
        source_line = f"Generated from <code>BACKLOG.md</code> ({backlog_count}) &mdash; private roadmap omitted"
    src_time = html_escape(source_updated)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Kanban \u2014 tancat-ai/tancat</title>
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: #0d1117;
    color: #c9d1d9;
    padding: 20px;
}}
header {{
    margin-bottom: 24px;
}}
header h1 {{ font-size: 1.4rem; color: #58a6ff; }}
header p {{ font-size: 0.8rem; color: #8b949e; margin-top: 4px; }}
.board {{
    display: grid;
    grid-template-columns: 1fr 1fr 1fr;
    gap: 16px;
    align-items: start;
}}
@media (max-width: 900px) {{
    .board {{ grid-template-columns: 1fr; }}
}}
.column {{
    background: #161b22;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 12px;
    min-height: 200px;
}}
.column h2 {{
    font-size: 0.9rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    padding-bottom: 8px;
    margin-bottom: 8px;
    border-bottom: 1px solid #30363d;
}}
.column.todo h2 {{ color: #f0883e; }}
.column.progress h2 {{ color: #d29922; }}
.column.done h2 {{ color: #3fb950; }}
.done-section {{ display: none; }}
.done-section.open {{ display: block; }}
.toggle-done {{
    background: none;
    border: 1px solid #30363d;
    color: #8b949e;
    padding: 4px 12px;
    border-radius: 4px;
    cursor: pointer;
    font-size: 0.75rem;
    margin-bottom: 8px;
}}
.toggle-done:hover {{ color: #c9d1d9; background: #21262d; }}
.card {{
    background: #21262d;
    border: 1px solid #30363d;
    border-radius: 4px;
    padding: 10px;
    margin-bottom: 8px;
    transition: border-color 0.15s;
}}
.card:hover {{ border-color: #58a6ff; }}
.card-id {{
    font-size: 0.7rem;
    font-weight: 700;
    color: #58a6ff;
    margin-bottom: 4px;
}}
.card-title {{
    font-size: 0.85rem;
    line-height: 1.35;
    margin-bottom: 6px;
}}
.card-meta {{
    font-size: 0.7rem;
    color: #8b949e;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 4px;
}}
.card-link {{
    color: #58a6ff;
    text-decoration: none;
    font-size: 0.7rem;
}}
.card-link:hover {{ text-decoration: underline; }}
.source-badge {{
    font-size: 0.6rem;
    padding: 1px 5px;
    border-radius: 3px;
    background: #1a3a5c;
    color: #58a6ff;
    text-transform: uppercase;
    letter-spacing: 0.05em;
}}
.source-badge.roadmap {{ background: #2d1a3c; color: #bc8cff; }}
.empty {{
    color: #484f58;
    font-size: 0.8rem;
    font-style: italic;
    padding: 16px 0;
    text-align: center;
}}
</style>
</head>
<body>
<header>
    <h1>\U0001f4cb Kanban Board</h1>
    <p>{source_line} &mdash; {src_time}</p>
</header>
<div class="board">
    {_render_column(TODO_LABEL, "todo", columns[TODO_LABEL])}
    {_render_column(PROGRESS_LABEL, "progress", columns[PROGRESS_LABEL])}
    {_render_column(DONE_LABEL, "done", columns[DONE_LABEL], done_count)}
</div>
<script>
(function() {{
    var btn = document.getElementById('toggle-done-btn');
    var section = document.getElementById('done-section');
    var count = "{done_count}";
    if (btn && section) {{
        btn.addEventListener('click', function() {{
            section.classList.toggle('open');
            btn.textContent = section.classList.contains('open')
                ? 'Hide completed (' + count + ')' : 'Show completed (' + count + ')';
        }});
    }}
}})();
</script>
</body>
</html>"""


def _render_column(label: str, css_class: str, items: list[dict], done_count: str = "0") -> str:
    """Render a single kanban column as HTML."""
    if label == DONE_LABEL:
        count = len(items)
        toggle = f'<button id="toggle-done-btn" class="toggle-done">Show completed ({count})</button>'
        section_open = " done-section"
        section_id = ' id="done-section"'
    else:
        toggle = ""
        section_open = ""
        section_id = ""

    if not items and label != DONE_LABEL:
        cards = '<div class="empty">No items</div>'
    elif not items:
        cards = '<div class="empty">No completed items</div>'
    else:
        cards = "\n".join(_render_card(item) for item in items)

    return f"""<div class="column {css_class}">
    <h2>{label} ({len(items)})</h2>
    {toggle}
    <div{section_id} class="{section_open.strip()}">
    {cards}
    </div>
</div>"""


def _render_card(item: dict) -> str:
    """Render a single card as HTML."""
    item_id = html_escape(item["id"])
    title = html_escape(item.get("title", ""))
    line = item.get("line", 0)
    source_path = item.get("source_path", "BACKLOG.md")

    # Priority / additional info from content
    extra = ""
    for cline in item.get("content", [])[:3]:
        pm = re.match(r"\*\*Priority:\*\*\s*(.*)", cline)
        if pm:
            extra = pm.group(1).strip()
            break

    # Source badge
    is_roadmap = source_path != "BACKLOG.md"
    badge_cls = "roadmap" if is_roadmap else ""
    badge_label = "ROADMAP" if is_roadmap else "BACKLOG"
    source_badge = f'<span class="source-badge {badge_cls}">{badge_label}</span>'

    meta_parts = []
    if extra:
        meta_parts.append(f"<span>{html_escape(extra)}</span>")
    meta_parts.append(source_badge)

    # Link to source file
    source_label = source_path.split("/")[-1] if "/" in source_path else source_path
    if line:
        meta_parts.append(
            f'<a class="card-link" href="{source_path}#L{line}" target="_blank">{source_label}:{line}</a>'
        )

    # Also show backlog link for merged items
    bline = item.get("backlog_line", 0)
    if bline and is_roadmap:
        meta_parts.append(f'<a class="card-link" href="BACKLOG.md#L{bline}" target="_blank">BACKLOG.md:{bline}</a>')

    meta = "\n".join(meta_parts)

    return f"""<div class="card">
    <div class="card-id">{item_id}</div>
    <div class="card-title">{title}</div>
    <div class="card-meta">{meta}</div>
</div>"""


# ── Private-content guard ─────────────────────────────────────────────────────

#: Board markers that only a roadmap-sourced card emits.
_PRIVATE_BOARD_MARKERS = ("source-badge roadmap", "ROADMAP_ROADTO_PRODUCTION.md")

_MD_PREFIX_RE = re.compile(r"^[\s>#*+`\-]*")
_ID_PREFIX_RE = re.compile(r"^(?:\d+[a-z]?\.\s*|(?:[A-Z]+-\d+)\s*|Phase\s+\d+[a-z]?\s*)?[\s\u2014\u2013\-:]*")
_MIN_FINGERPRINT = 12


def _content_phrase(line: str) -> str:
    """Strip markdown and item-id noise so a heading matches its rendered title."""
    text = _MD_PREFIX_RE.sub("", line).strip()
    return _ID_PREFIX_RE.sub("", text).strip()


def _private_fingerprints(
    private_dir: Path | None = None,
    public_text: str | None = None,
) -> list[str]:
    """Strings a public artefact must never carry.

    Built from the private files: their names, their content phrases, and the
    board markers only a roadmap-sourced card emits. Anything also present in
    the public inputs is dropped, so a backlog title shared with the roadmap is
    not treated as a private signal.
    """
    directory = private_dir if private_dir is not None else PRIVATE_DIR
    if public_text is None:
        public_text = BACKLOG_PATH.read_text(encoding="utf-8") if BACKLOG_PATH.exists() else ""

    raw: list[str] = list(_PRIVATE_BOARD_MARKERS)
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if not path.is_file():
                continue
            raw.append(path.name)
            if path.suffix.lower() != ".md":
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                raw.append(stripped)
                phrase = _content_phrase(stripped)
                if phrase:
                    raw.append(phrase)

    fingerprints: list[str] = []
    seen: set[str] = set()
    for value in raw:
        if value in seen or len(value) < _MIN_FINGERPRINT or value in public_text:
            continue
        seen.add(value)
        fingerprints.append(value)
    return fingerprints


def private_content_bleed(
    artifact_text: str,
    *,
    private_dir: Path | None = None,
    public_text: str | None = None,
) -> list[str]:
    """Return the private fingerprints found in a public artefact (empty = clean)."""
    return [
        fingerprint for fingerprint in _private_fingerprints(private_dir, public_text) if fingerprint in artifact_text
    ]


# ── Check mode ───────────────────────────────────────────────────────────────


_GENERIC_IDENTITIES = frozenset({"admin", "appuser", "actionuser", "root", "runner", "user"})
_GENERIC_MACHINE_NAMES = frozenset({"build", "docker", "localhost", "runner"})


def _developer_identities() -> tuple[set[str], set[str]]:
    """Return the current user and machine names, derived at check time."""
    user_candidates: list[str | None] = [
        os.environ.get("USERNAME"),
        os.environ.get("USER"),
        os.environ.get("LOGNAME"),
    ]
    try:
        user_candidates.append(getpass.getuser())
    except Exception:
        pass
    machine_candidates: list[str | None] = [
        os.environ.get("COMPUTERNAME"),
        os.environ.get("HOSTNAME"),
        socket.gethostname(),
        platform.node(),
    ]
    users = {
        value
        for value in user_candidates
        if value and len(value) >= _MIN_IDENTITY_LEN and value.lower() not in _GENERIC_IDENTITIES
    }
    machines = {
        value
        for value in machine_candidates
        if value and len(value) >= _MIN_IDENTITY_LEN and value.lower() not in _GENERIC_MACHINE_NAMES
    }
    return users, machines


def _is_docs_path(path: Path, root: Path) -> bool:
    """True when *path* is under the docs/ root (prose, not run output)."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        relative = path
    return bool(relative.parts) and relative.parts[0] == _DOCS_ROOT


def _read_text(path: Path) -> str | None:
    """Read a text file; return None for binary or unreadable files."""
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


def _tracked_machine_paths(root: Path = ROOT) -> list[Path]:
    """Return tracked files under the fixture/evidence/run-output roots."""
    command = ["git", "ls-files", "-z", "--", *MACHINE_SCAN_ROOTS]
    try:
        completed = subprocess.run(command, cwd=str(root), capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f"git ls-files failed: {exc}") from exc
    names = completed.stdout.decode("utf-8", errors="replace").split("\0")
    return [root / name for name in names if name]


def developer_machine_findings(
    paths: Iterable[Path],
    *,
    root: Path = ROOT,
) -> list[DeveloperMachineFinding]:
    """Return developer-machine shapes found in *paths*.

    Covers an absolute Windows/macOS/Linux home path, an XML/HTML hostname
    attribute, the current user's name, the current machine name (run output
    only), and an absolute citation to a gitignored path that names a file.
    Docs are scanned for home paths and hostname attributes, but not for plain
    user or machine names: the hostname is also the public handle, and flagging
    it in prose would be a false positive.
    """
    users, machines = _developer_identities()
    user_patterns = [re.compile(rf"(?i)\b{re.escape(value)}\b") for value in users]
    machine_patterns = [re.compile(rf"\b{re.escape(value)}\b") for value in machines]

    findings: list[DeveloperMachineFinding] = []
    seen: set[tuple[str, int, str, str]] = set()
    for path in paths:
        text = _read_text(path)
        if text is None:
            continue
        try:
            relative = path.relative_to(root)
        except ValueError:
            relative = path
        is_docs = _is_docs_path(path, root)
        for line_number, raw_line in enumerate(text.splitlines(), start=1):
            line = raw_line.replace("\\", "/")
            checks: list[tuple[str, str]] = []
            match = _HOME_PATH_RE.search(line)
            if match:
                checks.append(("home path", match.group(0)))
            match = _HOSTNAME_ATTRIBUTE_RE.search(raw_line)
            if match:
                checks.append(("hostname attribute", match.group(0)))
            if not is_docs:
                for pattern in user_patterns:
                    match = pattern.search(raw_line)
                    if match:
                        checks.append(("current username", match.group(0)))
                        break
                for pattern in machine_patterns:
                    match = pattern.search(raw_line)
                    if match:
                        checks.append(("machine name", match.group(0)))
                        break
                match = _IGNORED_CITATION_RE.search(line)
                if match:
                    checks.append(("ignored-path citation", match.group(0)))
            for kind, matched in checks:
                key = (str(relative), line_number, kind, matched)
                if key in seen:
                    continue
                seen.add(key)
                findings.append(
                    DeveloperMachineFinding(
                        path=str(relative),
                        line=line_number,
                        kind=kind,
                        matched=matched,
                    )
                )
    return findings


def developer_machine_check(
    paths: Iterable[Path] | None = None,
    *,
    root: Path = ROOT,
) -> int:
    """Exit 0 if tracked fixture/evidence paths are clean, 1 otherwise."""
    try:
        files = list(paths) if paths is not None else _tracked_machine_paths(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    findings = developer_machine_findings(files, root=root)
    if not findings:
        print("OK: tracked fixtures/evidence carry no developer-machine content")
        return 0
    print("ERROR: tracked fixtures/evidence carry developer-machine content:")
    for finding in findings[:50]:
        print(f"  - {finding.format()}")
    if len(findings) > 50:
        print(f"  ... and {len(findings) - 50} more")
    print("Remove the machine-specific text, or cite a committed relative path instead.")
    return 1


def _all_tracked_paths(root: Path = ROOT) -> list[Path]:
    """Return every tracked file in the repository."""
    command = ["git", "ls-files", "-z"]
    try:
        completed = subprocess.run(command, cwd=str(root), capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f"git ls-files failed: {exc}") from exc
    names = completed.stdout.decode("utf-8", errors="replace").split("\0")
    return [root / name for name in names if name]


def public_content_findings(
    paths: Iterable[Path],
    *,
    root: Path = ROOT,
) -> list[DeveloperMachineFinding]:
    """Return public-tree leaks: home paths, old handle links, removed private paths.

    Unlike ``developer_machine_findings`` this runs over every tracked text file,
    including root docs, notebooks, tests and source, and checks only these
    durable shapes rather than exact private sentences.
    """
    findings: list[DeveloperMachineFinding] = []
    seen: set[tuple[str, int, str, str]] = set()

    def add(relative: str, line_number: int, kind: str, matched: str) -> None:
        key = (relative, line_number, kind, matched)
        if key in seen:
            return
        seen.add(key)
        findings.append(DeveloperMachineFinding(relative, line_number, kind, matched))

    for path in paths:
        try:
            relative_path = path.relative_to(root)
        except ValueError:
            relative_path = path
        relative = relative_path.as_posix()
        if relative == "scripts/maintenance/kanban.py":
            # The guard's own regex literals name the shapes it detects.
            continue
        if relative in _PUBLIC_REMOVED_PATHS:
            add(relative, 1, "removed private file", relative)
            continue
        text = _read_text(path)
        if text is None:
            continue
        for line_number, raw_line in enumerate(text.splitlines(), start=1):
            normalized = raw_line.replace("\\", "/")
            match = _WINDOWS_HOME_PATH_RE.search(normalized) or _MACOS_HOME_PATH_RE.search(normalized)
            if match:
                add(relative, line_number, "home path", match.group(0))
            match = _OLD_HANDLE_LINK_RE.search(raw_line)
            if match:
                add(relative, line_number, "old handle link", match.group(0))
            for removed in _PUBLIC_REMOVED_PATHS:
                if removed in normalized:
                    add(relative, line_number, "removed private path", removed)
                    break
    return findings


def public_content_check(
    paths: Iterable[Path] | None = None,
    *,
    root: Path = ROOT,
) -> int:
    """Exit 0 if the tracked public tree has none of the three public-content leaks."""
    try:
        files = list(paths) if paths is not None else _all_tracked_paths(root)
    except RuntimeError as exc:
        print(f"ERROR: {exc}")
        return 1
    findings = public_content_findings(files, root=root)
    if not findings:
        print("OK: public tree carries no local home paths, old repository-handle links or removed private paths")
        return 0
    print("ERROR: public tree carries local home paths, old repository-handle links or removed private paths:")
    for finding in findings[:50]:
        print(f"  - {finding.format()}")
    if len(findings) > 50:
        print(f"  ... and {len(findings) - 50} more")
    print("Remove or redact the content; keep private notes under docs/private/.")
    return 1


def private_content_check(include_machine: bool = True) -> int:
    """Exit 0 if public artefacts carry no private content, 1 if they do.

    This is its own blocking CI gate (``--check-private``): a committed artefact
    with private or developer-machine material fails the build. ``--check``
    keeps ``include_machine=False`` so the local pre-commit freshness hook is
    not blocked by the historical findings this guard exists to surface.
    """
    if not KANBAN_PATH.exists():
        print("ERROR: kanban.html does not exist. Run scripts/maintenance/kanban.py")
        return 1

    existing = KANBAN_PATH.read_text(encoding="utf-8")
    bleed = private_content_bleed(existing)
    if bleed:
        print("ERROR: kanban.html carries content from docs/private/:")
        for marker in bleed[:5]:
            print(f"  - {marker[:100]!r}")
        print("Regenerate the public board: python scripts/maintenance/kanban.py")
        return 1

    print("OK: kanban.html carries no content from docs/private/")
    if not include_machine:
        return 0
    if public_content_check() != 0:
        return 1
    return developer_machine_check()


def check_mode() -> int:
    """Exit 0 if kanban.html is public-only and up to date, 1 otherwise."""
    if not KANBAN_PATH.exists():
        print("ERROR: kanban.html does not exist. Run kanban.py without --check to generate it.")
        return 1

    # The board guard runs first. The machine-content scan is the CI gate
    # (``--check-private``); it is deliberately not part of this local
    # freshness check, because that scan reports historical findings until the
    # owner decides how to clear them.
    if private_content_check(include_machine=False) != 0:
        return 1

    existing = KANBAN_PATH.read_text(encoding="utf-8")
    roadmap_path = _roadmap_path(with_private=False)
    items = _load_all_items(with_private=False)
    new_html = generate_html(items, _source_timestamp(False), roadmap_used=roadmap_path is not None)

    # Normalize the "Generated from ... <timestamp></p>" line before comparing.
    # Strip the whole line to a canonical form so a wall-clock/min-advance in the
    # embedded timestamp (source-file mtime or regen time) can never make the check
    # flaky — only the item content (counts + rows) is compared.
    _norm = re.compile(r"Generated from.*?</p>", re.DOTALL)
    new_normalized = _norm.sub("Generated from BACKLOG.md</p>", new_html)
    existing_normalized = _norm.sub("Generated from BACKLOG.md</p>", existing)

    if new_normalized.strip() != existing_normalized.strip():
        print("ERROR: kanban.html is stale. Run: python scripts/maintenance/kanban.py")
        return 1

    print("OK: kanban.html is up to date")
    return 0


# ── Main ─────────────────────────────────────────────────────────────────────


def _source_timestamp(with_private: bool = False) -> str:
    """Human-readable timestamp for the newest source file used."""
    sources = [BACKLOG_PATH]
    roadmap_path = _roadmap_path(with_private)
    if roadmap_path is not None:
        sources.append(roadmap_path)
    mtimes = [path.stat().st_mtime for path in sources if path.exists()]
    mtime = max(mtimes) if mtimes else 0.0
    dt = datetime.fromtimestamp(mtime, tz=UTC)
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def _relative_path(path: Path) -> str:
    """Get the path relative to ROOT, falling back to absolute."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _roadmap_path(with_private: bool = False) -> Path | None:
    """The roadmap to read: the private copy only on request, else the public copy."""
    if with_private and ROADMAP_PRIVATE_PATH.exists():
        return ROADMAP_PRIVATE_PATH
    if ROADMAP_PUBLIC_PATH.exists():
        return ROADMAP_PUBLIC_PATH
    return None


def _load_all_items(with_private: bool = False) -> list[dict]:
    """Parse the available sources and return merged items."""
    roadmap_items: list[dict] = []
    roadmap_path = _roadmap_path(with_private)
    if roadmap_path is not None:
        roadmap_items = parse_roadmap(roadmap_path)

    backlog_items: list[dict] = []
    if BACKLOG_PATH.exists():
        backlog_items = parse_backlog(BACKLOG_PATH)

    return merge_items(roadmap_items, backlog_items)


def main() -> None:
    args = set(sys.argv[1:])
    if "--check-private" in args:
        sys.exit(private_content_check())
    if "--check" in args:
        sys.exit(check_mode())

    with_private = "--with-private" in args
    roadmap_path = _roadmap_path(with_private)
    items = _load_all_items(with_private)
    roadmap_count = sum(1 for it in items if "ROADMAP" in it.get("source_path", ""))
    backlog_count = len(items) - roadmap_count

    html = generate_html(items, _source_timestamp(with_private), roadmap_used=roadmap_path is not None)
    KANBAN_PATH.write_text(html, encoding="utf-8")
    if roadmap_path == ROADMAP_PRIVATE_PATH:
        print("WARNING: kanban.html contains private roadmap content; do not commit it.")
    print(f"OK: generated kanban.html ({roadmap_count} from roadmap, {backlog_count} from backlog)")


if __name__ == "__main__":
    main()
