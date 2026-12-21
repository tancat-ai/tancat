"""SQLite-backed persistence for run results.

Provides a single-file database replacement for the JSON-based persistence
layer.  All public API methods mirror the signatures in
``run_result_persistence.py`` so the wrapper layer can delegate transparently.

No server process required — ``sqlite3`` is in the Python standard library.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.pytest_output_parser import RunResult
from src.run_result_persistence import PersistedRunResult, PersistedTestResult, RunHistory
from src.storage import get_storage

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default database location
# ---------------------------------------------------------------------------

#: Optional explicit override used by tests (patched to a temp DB path). None =
#: ask the storage resolver at construction time, so importing this module does
#: not create or touch the user's data folders.
_DEFAULT_DB_DIR: Path | None = None
_DEFAULT_DB_FILE: Path | None = None


def default_db_file() -> Path:
    """The current state DB path: the test override when set, else storage.db_path()."""
    if _DEFAULT_DB_FILE is not None:
        return Path(_DEFAULT_DB_FILE)

    return get_storage().db_path()


# ---------------------------------------------------------------------------
# Schema — executed once on first initialisation
# ---------------------------------------------------------------------------

_SCHEMA_SQL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id        TEXT PRIMARY KEY,
        test_package  TEXT    NOT NULL DEFAULT '',
        total         INTEGER NOT NULL DEFAULT 0,
        passed        INTEGER NOT NULL DEFAULT 0,
        failed        INTEGER NOT NULL DEFAULT 0,
        skipped       INTEGER NOT NULL DEFAULT 0,
        errors        INTEGER NOT NULL DEFAULT 0,
        duration      REAL    NOT NULL DEFAULT 0.0,
        raw_output    TEXT,
        created_at    TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS test_results (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id        TEXT    NOT NULL,
        name          TEXT    NOT NULL,
        status        TEXT    NOT NULL,
        duration      REAL    NOT NULL DEFAULT 0.0,
        error_message TEXT,
        file_path     TEXT,
        FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_test_results_run_id ON test_results(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_test_results_name ON test_results(name)",
    "CREATE INDEX IF NOT EXISTS idx_test_results_status ON test_results(status)",
    "CREATE INDEX IF NOT EXISTS idx_test_results_name_status ON test_results(name, status)",
    # -- t-2150: every execution, separate from the latest package snapshot --
    # ``runs`` keeps one row per package run_id for today's readers; these
    # tables keep every execution so the meter, history and flaky detection do
    # not lose a package rerun.  Additive only: old DB files gain them on open.
    """
    CREATE TABLE IF NOT EXISTS run_executions (
        execution_id  INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id        TEXT    NOT NULL,
        test_package  TEXT    NOT NULL DEFAULT '',
        total         INTEGER NOT NULL DEFAULT 0,
        passed        INTEGER NOT NULL DEFAULT 0,
        failed        INTEGER NOT NULL DEFAULT 0,
        skipped       INTEGER NOT NULL DEFAULT 0,
        errors        INTEGER NOT NULL DEFAULT 0,
        duration      REAL    NOT NULL DEFAULT 0.0,
        raw_output    TEXT,
        created_at    TEXT    NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS run_execution_results (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        execution_id  INTEGER NOT NULL,
        name          TEXT    NOT NULL,
        status        TEXT    NOT NULL,
        duration      REAL    NOT NULL DEFAULT 0.0,
        error_message TEXT,
        file_path     TEXT,
        FOREIGN KEY (execution_id) REFERENCES run_executions(execution_id) ON DELETE CASCADE
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_run_executions_run_id ON run_executions(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_run_executions_created_at ON run_executions(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_run_execution_results_execution_id ON run_execution_results(execution_id)",
    "CREATE INDEX IF NOT EXISTS idx_run_execution_results_name ON run_execution_results(name)",
    "CREATE INDEX IF NOT EXISTS idx_run_execution_results_status ON run_execution_results(status)",
    "CREATE INDEX IF NOT EXISTS idx_run_execution_results_name_status ON run_execution_results(name, status)",
    # ── AI-028: evidence index for search, filter & export ──────────────
    """
    CREATE TABLE IF NOT EXISTS evidence_index (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        sidecar_path    TEXT    NOT NULL UNIQUE,
        test_name       TEXT    NOT NULL,
        condition_ref   TEXT,
        story_ref       TEXT,
        status          TEXT    NOT NULL,
        page_url        TEXT,
        step_labels     TEXT,
        step_types      TEXT,
        step_locators   TEXT,
        step_values     TEXT,
        test_package    TEXT    NOT NULL,
        file_mtime      REAL    NOT NULL,
        indexed_at      TEXT    NOT NULL,
        run_at          TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_evidence_status ON evidence_index(status)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_condition_ref ON evidence_index(condition_ref)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_story_ref ON evidence_index(story_ref)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_page_url ON evidence_index(page_url)",
    "CREATE INDEX IF NOT EXISTS idx_evidence_test_name ON evidence_index(test_name)",
]


# ---------------------------------------------------------------------------
# SQLite Persistence Class
# ---------------------------------------------------------------------------


class SQLitePersistence:
    """SQLite-backed persistence for run results.

    Parameters
    ----------
    db_path :
        Absolute or relative path to the ``.sqlite`` database file.
        Defaults to ``evidence/run_results.sqlite``.
    """

    def __init__(self, db_path: Path | None = None, busy_timeout_ms: int = 30000) -> None:
        self._db_path = Path(db_path) if db_path is not None else default_db_file()
        self._busy_timeout_ms = busy_timeout_ms
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._connect_and_schema()
        except sqlite3.OperationalError:
            # Transient (e.g. "database is locked" when xdist workers / the
            # Streamlit+CLI pair open the same DB at once). Never destructive —
            # surface the error instead of deleting a healthy database file.
            raise
        except sqlite3.DatabaseError:
            # B-034: a genuinely corrupt database file ("file is not a
            # database"/malformed) must not break the app — delete and recreate
            # it (the evidence index rebuilds from sidecars afterwards).
            logger.warning("database corrupt at %s — recreating file", self._db_path)
            self._close_connection()
            self._delete_db_files()
            self._connect_and_schema()

    def _connect_and_schema(self) -> None:
        """Open the connection, apply PRAGMAs and create the schema."""
        self._conn: sqlite3.Connection = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

        # PRAGMA configuration — WAL for concurrency, FK enforcement for CASCADE
        # busy_timeout: concurrent opens (parallel pytest workers, Streamlit +
        # CLI, export + run) wait for each other's locks instead of failing with
        # "database is locked". Without it the corruption-recovery path above
        # would mistake a transient lock for corruption and delete the file.
        self._conn.execute(f"PRAGMA busy_timeout = {int(self._busy_timeout_ms)}")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")

        self._create_schema()

    def _close_connection(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    def _delete_db_files(self) -> None:
        """Remove the database file plus WAL/SHM sidecars (best effort)."""
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(str(self._db_path) + suffix).unlink(missing_ok=True)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Property: expose db_path for wrappers / export tools
    # ------------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        """Path to the SQLite database file."""
        return self._db_path

    # ------------------------------------------------------------------
    # Schema initialisation
    # ------------------------------------------------------------------

    def _create_schema(self) -> None:
        """Create tables and indexes if they don't exist."""
        for sql in _SCHEMA_SQL:
            self._conn.execute(sql)
        self._conn.commit()

        # Schema Migration: Add step_locators and step_values if missing
        for column in ("step_locators TEXT", "step_values TEXT", "run_at TEXT"):
            try:
                self._conn.execute(f"ALTER TABLE evidence_index ADD COLUMN {column}")
            except sqlite3.OperationalError:
                pass  # Column likely already exists
        self._conn.commit()
        self._backfill_legacy_executions()

    def _backfill_legacy_executions(self) -> None:
        """Treat each old ``runs`` row as one execution, once (t-2150).

        Old DB files have only ``runs`` and ``test_results``.  On first open an
        execution row is created for every old run that has no execution yet;
        repeated opens are a no-op (``NOT EXISTS``).  Existing rows are never
        rewritten, so the latest snapshot and ``load_run_result`` stay intact.
        """
        rows = self._conn.execute(
            """
            SELECT r.run_id, r.test_package, r.total, r.passed, r.failed, r.skipped,
                   r.errors, r.duration, r.raw_output, r.created_at
            FROM runs r
            WHERE NOT EXISTS (SELECT 1 FROM run_executions e WHERE e.run_id = r.run_id)
            ORDER BY r.created_at, r.run_id
            """
        ).fetchall()
        if not rows:
            return
        with self._conn:
            for row in rows:
                cursor = self._conn.execute(
                    """
                    INSERT INTO run_executions
                        (run_id, test_package, total, passed, failed, skipped, errors,
                         duration, raw_output, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["run_id"],
                        row["test_package"],
                        row["total"],
                        row["passed"],
                        row["failed"],
                        row["skipped"],
                        row["errors"],
                        row["duration"],
                        row["raw_output"],
                        row["created_at"],
                    ),
                )
                execution_id = int(cursor.lastrowid or 0)
                self._conn.execute(
                    """
                    INSERT INTO run_execution_results
                        (execution_id, name, status, duration, error_message, file_path)
                    SELECT ?, name, status, duration, error_message, file_path
                    FROM test_results WHERE run_id = ? ORDER BY id
                    """,
                    (execution_id, row["run_id"]),
                )

    # ------------------------------------------------------------------
    # CRUD — persist run result
    # ------------------------------------------------------------------

    def _append_execution(
        self,
        run_result: RunResult,
        test_package: str,
        run_id: str,
        timestamp: str,
    ) -> int:
        """Insert one execution and its per-test rows; caller owns transaction."""
        cursor = self._conn.execute(
            """
            INSERT INTO run_executions
                (run_id, test_package, total, passed, failed, skipped, errors,
                 duration, raw_output, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                test_package,
                run_result.total,
                run_result.passed,
                run_result.failed,
                run_result.skipped,
                run_result.errors,
                run_result.duration,
                run_result.raw_output,
                timestamp,
            ),
        )
        execution_id = int(cursor.lastrowid or 0)
        for r in run_result.results:
            self._conn.execute(
                """
                INSERT INTO run_execution_results
                    (execution_id, name, status, duration, error_message, file_path)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    execution_id,
                    r.name,
                    r.status,
                    r.duration,
                    r.error_message,
                    r.file_path,
                ),
            )
        return execution_id

    def persist_run_result(
        self,
        run_result: RunResult,
        test_package: str = "",
        run_id: str | None = None,
    ) -> str:
        """Write a run to the database.

        Updates the latest package snapshot (``runs`` + ``test_results``) and
        appends one execution to the additive ledger (``run_executions`` +
        ``run_execution_results``) in one transaction.

        Returns the ``run_id``: the run folder's id when the package belongs to
        a run (j-0430), so the results row and the package share one identity;
        otherwise an ISO-8601 timestamp.
        """
        timestamp = datetime.now(UTC).isoformat()
        row_id = (run_id or "").strip() or timestamp

        # t-2148: one runs row per run_id, latest execution wins (no UNIQUE
        # failure). t-2150: every execution is also appended to the ledger so
        # the meter, history and flaky detection keep all repeat executions.
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO runs
                    (run_id, test_package, total, passed, failed, skipped, errors,
                     duration, raw_output, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    test_package = excluded.test_package,
                    total = excluded.total,
                    passed = excluded.passed,
                    failed = excluded.failed,
                    skipped = excluded.skipped,
                    errors = excluded.errors,
                    duration = excluded.duration,
                    raw_output = excluded.raw_output,
                    created_at = excluded.created_at
                """,
                (
                    row_id,
                    test_package,
                    run_result.total,
                    run_result.passed,
                    run_result.failed,
                    run_result.skipped,
                    run_result.errors,
                    run_result.duration,
                    run_result.raw_output,
                    timestamp,
                ),
            )

            # Replace this run's latest-snapshot rows; prior executions stay in
            # run_execution_results and are never deleted here.
            self._conn.execute("DELETE FROM test_results WHERE run_id = ?", (row_id,))
            for r in run_result.results:
                self._conn.execute(
                    """
                    INSERT INTO test_results
                        (run_id, name, status, duration, error_message, file_path)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row_id,
                        r.name,
                        r.status,
                        r.duration,
                        r.error_message,
                        r.file_path,
                    ),
                )
            self._append_execution(run_result, test_package, row_id, timestamp)

        return row_id

    def record_execution(
        self,
        run_result: RunResult,
        test_package: str = "",
        run_id: str | None = None,
    ) -> int:
        """Append one execution to the ledger without changing the latest snapshot.

        Returns the new ``execution_id``.  ``persist_run_result`` calls this
        inside its snapshot transaction; a caller that must record an execution
        without replacing the package's latest full result (filtered runs,
        failed-only or partial runs, next job package-rerun-truth) can call
        this method directly.
        """
        timestamp = datetime.now(UTC).isoformat()
        row_id = (run_id or "").strip() or timestamp
        with self._conn:
            return self._append_execution(run_result, test_package, row_id, timestamp)

    # ------------------------------------------------------------------
    # CRUD — load single run
    # ------------------------------------------------------------------

    def load_run_result(self, run_id: str) -> PersistedRunResult | None:
        """Load a single run by ``run_id``.

        Returns ``None`` if the run does not exist.
        """
        row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()

        if row is None:
            return None

        run = PersistedRunResult(
            run_id=row["run_id"],
            test_package=row["test_package"],
            total=row["total"],
            passed=row["passed"],
            failed=row["failed"],
            skipped=row["skipped"],
            errors=row["errors"],
            duration=row["duration"],
            raw_output=row["raw_output"] or "",
            created_at=row["created_at"],
        )

        # Load individual test results for this run
        cursor = self._conn.execute("SELECT * FROM test_results WHERE run_id = ? ORDER BY id", (run_id,))

        for tr_row in cursor.fetchall():
            run.results.append(
                PersistedTestResult(
                    name=tr_row["name"],
                    status=tr_row["status"],
                    duration=tr_row["duration"],
                    error_message=tr_row["error_message"] or "",
                    file_path=tr_row["file_path"] or "",
                )
            )

        return run

    def _load_execution(self, row: sqlite3.Row) -> PersistedRunResult:
        """Build a ``PersistedRunResult`` from one ``run_executions`` row."""
        execution = PersistedRunResult(
            run_id=row["run_id"],
            test_package=row["test_package"],
            total=row["total"],
            passed=row["passed"],
            failed=row["failed"],
            skipped=row["skipped"],
            errors=row["errors"],
            duration=row["duration"],
            raw_output=row["raw_output"] or "",
            execution_id=int(row["execution_id"]),
            created_at=row["created_at"],
        )
        cursor = self._conn.execute(
            "SELECT * FROM run_execution_results WHERE execution_id = ? ORDER BY id",
            (row["execution_id"],),
        )
        for tr_row in cursor.fetchall():
            execution.results.append(
                PersistedTestResult(
                    name=tr_row["name"],
                    status=tr_row["status"],
                    duration=tr_row["duration"],
                    error_message=tr_row["error_message"] or "",
                    file_path=tr_row["file_path"] or "",
                )
            )
        return execution

    def load_run_executions(self, run_id: str) -> list[PersistedRunResult]:
        """Every execution recorded for one package ``run_id`` (oldest first)."""
        rows = self._conn.execute(
            "SELECT * FROM run_executions WHERE run_id = ? ORDER BY created_at, execution_id",
            (run_id,),
        ).fetchall()
        return [self._load_execution(row) for row in rows]

    def load_all_executions(self) -> list[PersistedRunResult]:
        """Every execution across all packages (oldest first)."""
        rows = self._conn.execute("SELECT * FROM run_executions ORDER BY created_at, execution_id").fetchall()
        return [self._load_execution(row) for row in rows]

    # ------------------------------------------------------------------
    # CRUD — list runs
    # ------------------------------------------------------------------

    def list_run_results(self) -> list[str]:
        """Return sorted list of run_ids (oldest first)."""
        rows = self._conn.execute("SELECT run_id FROM runs ORDER BY created_at").fetchall()
        return [row["run_id"] for row in rows]

    # ------------------------------------------------------------------
    # CRUD — load all runs
    # ------------------------------------------------------------------

    def load_all_run_results(self) -> list[PersistedRunResult]:
        """Load every persisted run (oldest first)."""
        results: list[PersistedRunResult] = []
        for run_id in self.list_run_results():
            run = self.load_run_result(run_id)
            if run is not None:
                results.append(run)
        return results

    def run_stats_by_package(self) -> dict[str, tuple[int, str]]:
        """Return ``{test_package: (run_count, last_run_at)}`` across all runs.

        Aggregated in a single SQL pass so package-level UI (dropdown labels,
        run counts) can reconcile against real run history cheaply, instead of
        loading every run plus its test results (B-043: manifest fields drift
        from the actually-persisted runs).
        """
        rows = self._conn.execute(
            """
            SELECT test_package,
                   COUNT(*)        AS cnt,
                   MAX(created_at) AS last_run_at
            FROM run_executions
            GROUP BY test_package
            """
        ).fetchall()
        return {row["test_package"]: (row["cnt"], row["last_run_at"] or "") for row in rows}

    # ------------------------------------------------------------------
    # History — compute using SQL aggregation
    # ------------------------------------------------------------------

    def compute_run_history(self) -> RunHistory:
        """Aggregate stats directly from SQL instead of in-memory loops."""
        history = RunHistory()

        # Aggregate run-level stats
        row = self._conn.execute(
            """
            SELECT
                COUNT(*)   as total_runs,
                COALESCE(SUM(passed), 0)  as total_passed,
                COALESCE(SUM(failed), 0)  as total_failed,
                COALESCE(SUM(skipped), 0) as total_skipped,
                COALESCE(SUM(errors), 0)  as total_errors
            FROM run_executions
            """
        ).fetchone()

        if row is not None:
            history.total_runs = row["total_runs"]
            history.total_passed = row["total_passed"]
            history.total_failed = row["total_failed"]
            history.total_skipped = row["total_skipped"]
            history.total_errors = row["total_errors"]

        # Aggregate per-test flakiness using SQL GROUP BY
        rows = self._conn.execute(
            """
            SELECT
                name,
                SUM(CASE WHEN status = 'passed'  THEN 1 ELSE 0 END) as passed,
                SUM(CASE WHEN status = 'failed'  THEN 1 ELSE 0 END) as failed,
                SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) as skipped,
                SUM(CASE WHEN status = 'error'   THEN 1 ELSE 0 END) as errors
            FROM run_execution_results
            GROUP BY name
            """
        ).fetchall()

        for tr_row in rows:
            history.test_flakiness[tr_row["name"]] = {
                "passed": tr_row["passed"],
                "failed": tr_row["failed"],
                "skipped": tr_row["skipped"],
                "error": tr_row["errors"],
            }

        return history

    # ------------------------------------------------------------------
    # Flaky test detection — SQL HAVING
    # ------------------------------------------------------------------

    def get_flaky_tests(self, min_runs: int = 2) -> list[tuple[str, dict[str, int]]]:
        """Detect flaky tests using SQL GROUP BY + HAVING.

        A test is *flaky* when it has both passes and failures (or errors)
        across at least ``min_runs`` observations.

        Returns results sorted by flakiness ratio (descending).
        """
        rows = self._conn.execute(
            f"""
            SELECT
                name,
                SUM(CASE WHEN status = 'passed'  THEN 1 ELSE 0 END) as passed,
                SUM(CASE WHEN status = 'failed'  THEN 1 ELSE 0 END) as failed,
                SUM(CASE WHEN status = 'error'   THEN 1 ELSE 0 END) as errors,
                SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) as skipped
            FROM run_execution_results
            GROUP BY name
            HAVING COUNT(*) >= {min_runs}
               AND SUM(CASE WHEN status = 'passed' THEN 1 ELSE 0 END) > 0
               AND (
                   SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) > 0
                OR SUM(CASE WHEN status = 'error'  THEN 1 ELSE 0 END) > 0
               )
            """
        ).fetchall()

        flaky: list[tuple[str, dict[str, int]]] = []
        for row in rows:
            counts = {
                "passed": row["passed"],
                "failed": row["failed"],
                "skipped": row["skipped"],
                "error": row["errors"],
            }
            flaky.append((row["name"], counts))

        # Sort by flakiness ratio (minority / total), descending
        def _flakiness_score(item: tuple[str, dict[str, int]]) -> float:
            _name, counts = item
            total = counts["passed"] + counts["failed"] + counts["error"]
            if total == 0:
                return 0.0
            minority = min(counts["passed"], counts["failed"] + counts["error"])
            return minority / total

        flaky.sort(key=_flakiness_score, reverse=True)
        return flaky

    # ------------------------------------------------------------------
    # Query Interface — ad-hoc SQL queries for charts, Jira, heatmaps
    # ------------------------------------------------------------------

    def query_test_history(
        self,
        test_name_pattern: str = "%",
        status: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_flaky: bool = False,
    ) -> list[dict[str, Any]]:
        """Rich query returning structured dicts for flexible consumption.

        Reads the execution ledger, so a package rerun appears as a separate
        observation instead of replacing the prior one.

        Returns each dict with keys: run_id, test_name, status, duration,
        error_message, file_path, created_at.
        """
        conditions: list[str] = []
        params: list[Any] = []

        conditions.append("er.name LIKE ?")
        params.append(test_name_pattern)

        if status is not None:
            conditions.append("er.status = ?")
            params.append(status)

        if date_from is not None:
            conditions.append("e.created_at >= ?")
            params.append(date_from)

        if date_to is not None:
            conditions.append("e.created_at <= ?")
            params.append(date_to)

        if include_flaky:
            conditions.append(
                "er.name IN ("
                "SELECT name FROM run_execution_results"
                " GROUP BY name"
                " HAVING SUM(CASE WHEN status = 'passed' THEN 1 ELSE 0 END) > 0"
                "    AND (SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) > 0"
                "         OR SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) > 0)"
                ")"
            )

        where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

        sql = f"""
        SELECT
            e.run_id,
            er.name        AS test_name,
            er.status,
            er.duration,
            er.error_message,
            er.file_path,
            e.created_at
        FROM run_execution_results er
        JOIN run_executions e ON er.execution_id = e.execution_id
        {where_clause}
        ORDER BY e.created_at, er.id
        """

        rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_run_stats_for_chart(
        self,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> list[dict[str, Any]]:
        """Chart-optimized aggregation query, one row per execution.

        Returns each dict with keys: run_id, passed, failed, skipped, errors,
        total, pass_rate, duration, created_at.
        """
        conditions: list[str] = []
        params: list[Any] = []

        if date_from is not None:
            conditions.append("created_at >= ?")
            params.append(date_from)

        if date_to is not None:
            conditions.append("created_at <= ?")
            params.append(date_to)

        where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

        sql = f"""
        SELECT
            run_id,
            passed,
            failed,
            skipped,
            errors,
            total,
            -- t-1951: ONE pass-rate definition - passed / all tests (skipped included)
            CASE WHEN (passed + failed + errors + skipped) > 0
                 THEN ROUND(CAST(passed AS REAL) / (passed + failed + errors + skipped) * 100, 1)
                 ELSE 0.0
            END AS pass_rate,
            duration,
            created_at
        FROM run_executions
        {where_clause}
        ORDER BY created_at, execution_id
        """

        rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Housekeeping — delete old runs
    # ------------------------------------------------------------------

    def delete_old_runs(self, keep: int = 50) -> int:
        """Delete oldest runs, keeping the most recent ``keep`` runs.

        Returns the number of runs deleted.  Foreign-key CASCADE removes child
        ``test_results`` rows; the matching execution-ledger rows are removed
        too so deleted packages do not stay in the meter or history.
        """
        # Find run_ids to delete (oldest first, everything beyond ``keep``)
        # Secondary sort on run_id ensures deterministic order when timestamps match
        rows = self._conn.execute(
            """
            SELECT run_id FROM runs
            ORDER BY created_at, run_id
            LIMIT -1 OFFSET ?
            """,
            (keep,),
        ).fetchall()

        deleted = len(rows)
        for row in rows:
            self._conn.execute("DELETE FROM run_executions WHERE run_id = ?", (row["run_id"],))
            self._conn.execute("DELETE FROM runs WHERE run_id = ?", (row["run_id"],))

        self._conn.commit()
        return deleted

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Close the database connection."""
        try:
            self._conn.close()
        except Exception:
            pass

    def __enter__(self) -> SQLitePersistence:
        """Support context-manager protocol."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Close connection on context-manager exit."""
        self.close()
