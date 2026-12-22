"""Evidence index — SQLite-backed search, filter & export metadata.

Indexes ``.evidence.json`` sidecar metadata into the existing
``evidence/run_results.sqlite`` database (AI-012).  Powers the in-tool
search UI, faceted filters, and CSV/NDJSON/JUnit exports (AI-028).

Typical usage::

    from src.evidence_index import EvidenceIndex

    index = EvidenceIndex()
    count = index.build_or_refresh()
    results = index.search(query="dress", status="failed")
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.evidence_loader import effective_test_status
from src.sqlite_persistence import SQLitePersistence

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class EvidenceSearchResult:
    """A single evidence sidecar returned by :meth:`EvidenceIndex.search`."""

    sidecar_path: str
    test_name: str
    condition_ref: str
    story_ref: str
    status: str
    page_url: str
    test_package: str
    matched_field: str  # which column contained the search query
    indexed_at: str = ""  # ISO-8601 when this row was last indexed
    run_at: str = ""  # ISO-8601 when the run itself finished (sidecar timestamp)


@dataclass
class EvidenceFilterOptions:
    """Distinct values available for faceted filter dropdowns."""

    statuses: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    condition_prefixes: list[str] = field(default_factory=list)
    story_refs: list[str] = field(default_factory=list)
    step_types: list[str] = field(default_factory=list)
    total_indexed: int = 0
    last_refreshed: str | None = None


# ---------------------------------------------------------------------------
# EvidenceIndex
# ---------------------------------------------------------------------------


class EvidenceIndex:
    """Indexes evidence sidecar metadata into SQLite for fast search/filter.

    Uses the existing ``SQLitePersistence`` singleton.  The ``evidence_index``
    table is created by ``SQLitePersistence._create_schema()`` on first
    initialisation — no separate migration step needed.
    """

    _SEARCHABLE_FIELDS = (
        "test_name",
        "condition_ref",
        "story_ref",
        "page_url",
        "step_labels",
        "step_locators",
        "step_values",
    )

    def __init__(self, db: SQLitePersistence | None = None) -> None:
        self._db = db or SQLitePersistence()
        self._conn = self._db._conn  # internal access for direct queries
        self._base_dir: Path | None = None  # set by build_or_refresh
        self._recovering = False  # guard against recursive recovery (B-034)

    # ------------------------------------------------------------------
    # B-034: corruption self-healing
    # ------------------------------------------------------------------

    def _health_ok(self) -> bool:
        """True when ``PRAGMA integrity_check`` reports an intact database."""
        try:
            row = self._conn.execute("PRAGMA integrity_check").fetchone()
            return bool(row) and row[0] == "ok"
        except Exception:
            return False

    def _recover(self) -> None:
        """Self-heal a corrupt database.

        Ladder: (1) drop + recreate just the ``evidence_index`` table (keeps
        ``runs``/``test_results`` when the corruption is localised); (2) if the
        file itself is corrupt, delete it and let ``SQLitePersistence`` recreate
        the schema from scratch.

        Guard: if the database is already healthy, the triggering error was
        transient — never drop/recreate a working database.
        """
        if self._health_ok():
            return
        logger.warning("evidence_index database corrupt — attempting self-heal")
        try:
            self._conn.execute("DROP TABLE IF EXISTS evidence_index")
            self._db._create_schema()  # recreate evidence_index + indexes
            self._conn.commit()
        except Exception as exc:
            logger.warning("table-level recovery failed (%s) — recreating database file", exc)
        if not self._health_ok():
            try:
                self._conn.close()
            except Exception:
                pass
            db_path = self._db.db_path
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(db_path) + suffix).unlink(missing_ok=True)
                except Exception:
                    pass
            try:
                self._db = SQLitePersistence(db_path)
                self._conn = self._db._conn
            except Exception as exc:
                logger.error("database recreation failed: %s", exc)
        logger.info("evidence_index recovery complete — index rebuilds from sidecars")

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        """Execute with one-shot corruption recovery + retry (B-034)."""
        try:
            return self._conn.execute(sql, params)
        except sqlite3.DatabaseError:
            if self._recovering:
                raise
            self._recovering = True
            try:
                self._recover()
                return self._conn.execute(sql, params)
            finally:
                self._recovering = False

    def _commit(self) -> None:
        """Commit with one-shot corruption recovery + retry (B-034)."""
        try:
            self._conn.commit()
        except sqlite3.DatabaseError:
            if self._recovering:
                raise
            self._recovering = True
            try:
                self._recover()
                self._conn.commit()
            finally:
                self._recovering = False

    # ------------------------------------------------------------------
    # Build / refresh
    # ------------------------------------------------------------------

    def build_or_refresh(
        self,
        base_dir: Path | None = None,
        force: bool = False,
    ) -> int:
        """Scan all evidence sidecars and upsert into ``evidence_index``.

        Rows are keyed by one canonical absolute path, so the same sidecar found
        through the workspace root or through ``generated_tests`` is one row.
        A refresh also reconciles rows whose sidecar is gone or still uses an
        old relative key.

        Parameters
        ----------
        base_dir:
            Root directory to scan (default: storage singleton's
            ``workspace_dir()``).
        force:
            If ``True``, re-read every sidecar regardless of ``file_mtime``.

        Returns
        -------
        int
            Number of sidecars indexed (new or updated).
        """
        if base_dir is None:
            from src.storage import get_storage

            # The one workspace root contains both layouts: day-one
            # generated_tests/<pkg>/evidence and runs/<run-id>/evidence.
            base_dir = get_storage().workspace_dir()

        base_dir = Path(base_dir).resolve()
        self._base_dir = base_dir  # remember for path resolution

        now = datetime.now(UTC).isoformat()
        indexed = 0

        sidecar_abs_paths = self._find_sidecar_paths(base_dir)
        seen: set[str] = set()
        for abs_path in sidecar_abs_paths:
            try:
                abs_path = abs_path.resolve()
                file_mtime = abs_path.stat().st_mtime
            except OSError:
                continue
            key = str(abs_path)
            if key in seen:
                continue
            seen.add(key)

            if not force and not self._is_stale(key, file_mtime):
                continue

            data = self._read_sidecar(abs_path)
            if data is None:
                continue

            self._upsert_sidecar(key, data, file_mtime, now, base_dir)
            indexed += 1

        self._reconcile_rows(base_dir)
        return indexed

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(
        self,
        query: str = "",
        status: str | None = None,
        url_domain: str | None = None,
        condition_prefix: str | None = None,
        story_ref: str | None = None,
        step_type: str | None = None,
        locator: str | None = None,
        limit: int = 100,
    ) -> list[EvidenceSearchResult]:
        """Full-text search across evidence metadata.

        Parameters
        ----------
        query:
            Free-text search.  Matched against ``test_name``, ``condition_ref``,
            ``story_ref``, ``page_url``, and ``step_labels`` via SQL ``LIKE``.
        status:
            Optional filter — ``"passed"`` or ``"failed"``.
        url_domain:
            Optional domain prefix filter (e.g. ``"automationexercise.com"``).
        condition_prefix:
            Optional prefix filter on ``condition_ref`` (e.g. ``"TC01"``).
        story_ref:
            Optional exact story reference match.
        step_type:
            Optional step type filter (``"navigate"``, ``"click"``,
            ``"fill"``, ``"assertion"``, ``"select"``).
        locator:
            Optional exact or partial locator filter.
        limit:
            Maximum results to return.
        """
        where_clauses: list[str] = []
        params: list[str] = []

        # Full-text search
        if query:
            like = f"%{query}%"
            clauses = " OR ".join(f"{f} LIKE ?" for f in self._SEARCHABLE_FIELDS)
            where_clauses.append(f"({clauses})")
            params.extend([like] * len(self._SEARCHABLE_FIELDS))

        # Faceted filters
        if status is not None:
            where_clauses.append("status = ?")
            params.append(status)

        if url_domain is not None:
            where_clauses.append("page_url LIKE ?")
            params.append(f"%{url_domain}%")

        if condition_prefix is not None:
            where_clauses.append("condition_ref LIKE ?")
            params.append(f"{condition_prefix}%")

        if story_ref is not None:
            where_clauses.append("story_ref = ?")
            params.append(story_ref)

        if step_type is not None:
            where_clauses.append("step_types LIKE ?")
            params.append(f"%{step_type}%")

        if locator is not None:
            where_clauses.append("step_locators LIKE ?")
            params.append(f"%{locator}%")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        sql = f"""
            SELECT * FROM evidence_index
            {where_sql}
            ORDER BY file_mtime DESC
            LIMIT ?
        """
        params.append(str(limit))

        rows = self._execute(sql, params).fetchall()

        return [
            EvidenceSearchResult(
                sidecar_path=row["sidecar_path"],
                test_name=row["test_name"],
                condition_ref=row["condition_ref"] or "",
                story_ref=row["story_ref"] or "",
                status=row["status"],
                page_url=row["page_url"] or "",
                test_package=row["test_package"],
                indexed_at=row["indexed_at"] or "",
                run_at=(row["run_at"] or "") if "run_at" in row.keys() else "",
                matched_field=self._resolve_matched_field(query, row) if query else "",
            )
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Filter options
    # ------------------------------------------------------------------

    def get_filter_options(self) -> EvidenceFilterOptions:
        """Return distinct values for faceted filter dropdowns."""
        statuses = [
            r[0] for r in self._execute("SELECT DISTINCT status FROM evidence_index ORDER BY status").fetchall()
        ]

        domains_raw: list[str] = [
            r[0]
            for r in self._execute("SELECT DISTINCT page_url FROM evidence_index WHERE page_url IS NOT NULL").fetchall()
        ]
        domains = sorted({self._extract_domain(u) for u in domains_raw if u})

        condition_raw: list[str] = [
            r[0]
            for r in self._execute(
                "SELECT DISTINCT condition_ref FROM evidence_index "
                "WHERE condition_ref IS NOT NULL AND condition_ref != '' "
                "ORDER BY condition_ref"
            ).fetchall()
        ]
        condition_prefixes = sorted({self._extract_prefix(c) for c in condition_raw if c})

        story_refs = [
            r[0]
            for r in self._execute(
                "SELECT DISTINCT story_ref FROM evidence_index "
                "WHERE story_ref IS NOT NULL AND story_ref != '' "
                "ORDER BY story_ref"
            ).fetchall()
        ]

        step_types_raw: list[str] = [
            r[0]
            for r in self._execute(
                "SELECT DISTINCT step_types FROM evidence_index WHERE step_types IS NOT NULL"
            ).fetchall()
        ]
        step_types = sorted({t for raw in step_types_raw for t in raw.split("|") if t})

        total = self._execute("SELECT COUNT(*) FROM evidence_index").fetchone()[0]

        last = self._execute("SELECT MAX(indexed_at) FROM evidence_index").fetchone()[0]

        return EvidenceFilterOptions(
            statuses=statuses,
            domains=domains,
            condition_prefixes=condition_prefixes,
            story_refs=story_refs,
            step_types=step_types,
            total_indexed=total,
            last_refreshed=last,
        )

    # ------------------------------------------------------------------
    # Path resolution
    # ------------------------------------------------------------------

    def get_test_package_path(self, sidecar_path: str) -> Path:
        """Resolve a row's ``sidecar_path`` to an absolute :class:`Path`.

        Canonical keys are absolute already. Old relative rows are tried
        against the scan root, its ``generated_tests`` child and its parent
        (the workspace root) so a row saved before the canonical switch still
        opens.
        """
        path = Path(sidecar_path)
        if path.is_absolute():
            return path
        if self._base_dir is not None:
            from src.paths import generated_tests_dir_for

            for candidate in (
                self._base_dir / path,
                generated_tests_dir_for(self._base_dir) / path,
                self._base_dir.parent / path,
            ):
                if candidate.exists():
                    return candidate
            return self._base_dir / path
        from src.storage import get_storage

        storage = get_storage()
        for candidate in (
            storage.generated_tests_dir() / path,
            storage.workspace_dir() / path,
        ):
            if candidate.exists():
                return candidate
        return storage.generated_tests_dir() / path

    def get_sidecar_detail(self, sidecar_path: str) -> dict | None:
        """Load the full sidecar JSON for a given path."""
        try:
            abs_path = self.get_test_package_path(sidecar_path)
            with open(abs_path, encoding="utf-8") as fh:
                return json.load(fh)  # type: ignore[no-any-return]
        except OSError, json.JSONDecodeError:
            return None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _find_sidecar_paths(base_dir: Path) -> list[Path]:
        """Return every ``*.evidence.json`` file under *base_dir* as absolute paths."""
        paths: list[Path] = []
        if base_dir.exists():
            for root, _dirs, files in os.walk(base_dir):
                for fname in files:
                    if fname.endswith(".evidence.json"):
                        paths.append(Path(root) / fname)
        # t-1951: the run layout keeps sidecars in runs/<run-id>/evidence/.
        # A workspace scan finds those under os.walk; a generated_tests scan
        # needs them added. Both routes yield the same canonical key.
        from src.paths import list_run_evidence_dirs

        if base_dir.name == "generated_tests":
            for evidence_dir in list_run_evidence_dirs(base_dir.parent):
                paths.extend(sorted(evidence_dir.glob("*.evidence.json")))
        return paths

    @staticmethod
    def _find_sidecars(base_dir: Path) -> list[str]:
        """Yield relative paths to every ``*.evidence.json`` under *base_dir*."""
        return [str(p.relative_to(base_dir)) for p in EvidenceIndex._find_sidecar_paths(base_dir)]

    def _reconcile_rows(self, base_dir: Path) -> None:
        """Drop rows for missing sidecars and re-key old relative rows.

        A row whose file no longer exists is deleted, so search, filters and
        exports stop showing a deleted sidecar. A row stored under a non-
        canonical path (a relative key from an older build) is re-keyed to its
        canonical absolute path, or deleted when a canonical row already exists.
        """
        rows = self._execute("SELECT id, sidecar_path FROM evidence_index").fetchall()
        if not rows:
            return
        changed = False
        for row in rows:
            stored = row["sidecar_path"]
            resolved = self._resolve_existing_sidecar(stored, base_dir)
            if resolved is None:
                self._execute("DELETE FROM evidence_index WHERE id = ?", (row["id"],))
                changed = True
                continue
            canonical = str(resolved)
            if canonical == stored:
                continue
            existing = self._execute("SELECT 1 FROM evidence_index WHERE sidecar_path = ?", (canonical,)).fetchone()
            if existing is not None:
                self._execute("DELETE FROM evidence_index WHERE id = ?", (row["id"],))
            else:
                self._execute(
                    "UPDATE evidence_index SET sidecar_path = ? WHERE id = ?",
                    (canonical, row["id"]),
                )
            changed = True
        if changed:
            self._commit()

    @staticmethod
    def _resolve_existing_sidecar(sidecar_path: str, base_dir: Path) -> Path | None:
        """Return the canonical path of an existing sidecar, else ``None``."""
        path = Path(sidecar_path)
        if path.is_absolute():
            try:
                return path.resolve() if path.is_file() else None
            except OSError:
                return None
        from src.paths import generated_tests_dir_for

        for candidate in (
            base_dir / path,
            generated_tests_dir_for(base_dir) / path,
            base_dir.parent / path,
        ):
            try:
                if candidate.is_file():
                    return candidate.resolve()
            except OSError:
                continue
        return None

    @staticmethod
    def _read_sidecar(abs_path: Path) -> dict | None:
        """Read and return the parsed sidecar JSON, or ``None`` on failure."""
        try:
            with open(abs_path, encoding="utf-8") as fh:
                return json.load(fh)
        except OSError, json.JSONDecodeError:
            return None

    def _is_stale(self, sidecar_path: str, disk_mtime: float) -> bool:
        """Return ``True`` if the sidecar is new or has changed on disk."""
        row = self._execute(
            "SELECT file_mtime FROM evidence_index WHERE sidecar_path = ?",
            (sidecar_path,),
        ).fetchone()
        if row is None:
            return True  # new file
        return disk_mtime != row["file_mtime"]

    def _upsert_sidecar(
        self,
        sidecar_path: str,
        data: dict,
        file_mtime: float,
        indexed_at: str,
        base_dir: Path,
    ) -> None:
        """Insert or update a single sidecar row."""
        test = data.get("test", {})
        page = data.get("page", {})
        steps: Sequence[dict] = data.get("steps", [])

        test_name = test.get("name", "")
        condition_ref = test.get("condition_ref", "")
        story_ref = test.get("story_ref", "")
        status = effective_test_status(test, list(steps) if steps else [])
        page_url = page.get("url", "")
        step_labels = "|".join(s.get("label", "") or "" for s in steps)
        step_types = "|".join(s.get("type", "") or "" for s in steps)
        step_locators = "|".join(s.get("locator", "") or "" for s in steps)
        step_values = "|".join(str(s.get("value", "") or "") for s in steps)

        # Keep both intents: origin/main's path scan handles absolute run-layout
        # sidecar paths too, and our run_at reads the sidecar's own run time.
        parts = Path(sidecar_path).parts
        test_package = ""
        if "runs" in parts:
            run_idx = len(parts) - 1 - parts[::-1].index("runs")
            if run_idx + 2 < len(parts) and parts[run_idx + 2] == "evidence":
                test_package = parts[run_idx + 1]
        if not test_package and "generated_tests" in parts:
            gt_idx = len(parts) - 1 - parts[::-1].index("generated_tests")
            if gt_idx + 1 < len(parts):
                test_package = parts[gt_idx + 1]
        if not test_package and "evidence" in parts:
            ev_idx = len(parts) - 1 - parts[::-1].index("evidence")
            if ev_idx > 0:
                test_package = parts[ev_idx - 1]
        if not test_package:
            if not Path(sidecar_path).is_absolute():
                test_package = parts[0] if parts else ""
            else:
                test_package = parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")
        run_at = ""
        for key in ("finished_at", "run_at", "timestamp", "started_at"):
            value = data.get(key)
            if value:
                run_at = str(value)
                break

        self._execute(
            """
            INSERT INTO evidence_index
                (sidecar_path, test_name, condition_ref, story_ref, status,
                 page_url, step_labels, step_types, step_locators, step_values,
                 test_package, file_mtime, indexed_at, run_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sidecar_path) DO UPDATE SET
                test_name     = excluded.test_name,
                condition_ref = excluded.condition_ref,
                story_ref     = excluded.story_ref,
                status        = excluded.status,
                page_url      = excluded.page_url,
                step_labels   = excluded.step_labels,
                step_types    = excluded.step_types,
                step_locators = excluded.step_locators,
                step_values   = excluded.step_values,
                test_package  = excluded.test_package,
                file_mtime    = excluded.file_mtime,
                indexed_at    = excluded.indexed_at,
                run_at        = excluded.run_at
            """,
            (
                sidecar_path,
                test_name,
                condition_ref,
                story_ref,
                status,
                page_url,
                step_labels,
                step_types,
                step_locators,
                step_values,
                test_package,
                file_mtime,
                indexed_at,
                run_at,
            ),
        )
        self._commit()

    def _resolve_matched_field(self, query: str, row: sqlite3.Row) -> str:
        """Determine which column(s) matched the search query."""
        query_lower = query.lower()
        matched: list[str] = []
        for col in self._SEARCHABLE_FIELDS:
            val = row[col]
            if val and query_lower in str(val).lower():
                matched.append(col)
        return ", ".join(matched) if matched else ""

    @staticmethod
    def _extract_domain(url: str) -> str:
        """Extract domain from a URL (e.g. ``automationexercise.com``)."""
        try:
            from urllib.parse import urlparse

            parsed = urlparse(url if "://" in url else f"https://{url}")
            return parsed.netloc or parsed.path.split("/")[0]
        except Exception:
            return url

    @staticmethod
    def _extract_prefix(condition_ref: str) -> str:
        """Extract prefix from a condition ref (e.g. ``TC01.06`` → ``TC01``)."""
        return condition_ref.split(".")[0] if "." in condition_ref else condition_ref
