"""A versioned file for every row in the RAG store (t-1666).

The bundled pack and the doc chunks can be rebuilt from disk at any time
(``python scripts/rag_ingest.py --bundled --force``). The **learned** rows cannot:
they carry ``hit_count``, ``site_hash``, ``last_seen`` and a dedup key that exists
only in the store, so before this a user who moved machine, or rebuilt the store,
lost every pattern the product had learned from their own runs.

This module is the file format, and nothing else - no Milvus, no embedder, no
network:

``tancat-rag-export`` **version 1**, NDJSON (one JSON object per line):

1. a header line -
   ``{"format": "tancat-rag-export", "version": 1, "dimension": 384,
   "embedder": "all-MiniLM-L6-v2@384", "exported_at": 1765000000.0, "count": 2}``;
2. one line per row -
   ``{"text": "...", "vector": [0.01, ...], "metadata": {"entry_type": "learned",
   "selector": "#a", "hit_count": 3, ...}}``.

The vector is carried, not recomputed, so a load is exact: the same neighbours come
back with the same distances and no model is needed to restore a store.

Why NDJSON rather than one array: a 30 MB export can be read a line at a time, a
truncated file fails at the line that is broken, and a human can look at one row
with ``head -2``. The reader is strict - a malformed line names its line number and
raises :class:`ExportFormatError` - because the failure this file exists to prevent
is a learned pattern disappearing quietly.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "EXPORT_FORMAT",
    "EXPORT_VERSION",
    "ExportFormatError",
    "ExportHeader",
    "read_export",
    "write_export",
]

#: The ``format`` value every dump carries, so a wrong file is refused by name.
EXPORT_FORMAT = "tancat-rag-export"

#: Bumped only when the row shape changes in a way an older reader cannot take.
EXPORT_VERSION = 1

#: A single row larger than this is not a row this product can have written.
_MAX_LINE_BYTES = 64 * 1024 * 1024


class ExportFormatError(ValueError):
    """The file is not a ``tancat-rag-export`` this build can read."""


@dataclass(frozen=True)
class ExportHeader:
    """The first line of a dump: what is inside, and in which vector space."""

    dimension: int
    embedder: str = ""
    exported_at: float = 0.0
    count: int = 0
    version: int = EXPORT_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": EXPORT_FORMAT,
            "version": self.version,
            "dimension": self.dimension,
            "embedder": self.embedder,
            "exported_at": self.exported_at,
            "count": self.count,
        }


def write_export(
    path: str | Path,
    rows: Iterable[dict[str, Any]],
    *,
    dimension: int,
    embedder: str | None = None,
) -> int:
    """Write *rows* as one NDJSON dump. Returns the number of rows written.

    The file is written under a temporary name and moved into place, so an
    interrupted dump never leaves a half file that looks complete. If the write
    fails, the temporary file is removed too.
    """
    target = Path(path)
    flat = list(rows)
    header = ExportHeader(
        dimension=int(dimension),
        embedder=str(embedder or ""),
        exported_at=time.time(),
        count=len(flat),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(header.to_dict(), ensure_ascii=False) + "\n")
            for row in flat:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.replace(temporary, target)
    except BaseException:
        # An interrupted dump leaves neither a target nor a .part behind: a stray
        # half file next to a real store is exactly what looks complete and is not.
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    return len(flat)


def read_export(path: str | Path) -> tuple[ExportHeader, list[dict[str, Any]]]:
    """Read a dump. Returns its header and its rows.

    Raises:
        ExportFormatError: the file is missing, empty, of another format or
            version, or a row is malformed (the message names the line).
    """
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ExportFormatError(f"Could not read the export file {target}: {exc}") from exc

    lines = [line for line in raw.splitlines() if line.strip()]
    if not lines:
        raise ExportFormatError(
            f"The export file {target} is empty. Write one with: python scripts/rag_ingest.py --dump PATH"
        )

    first = _parse_object(lines[0], 1, target)
    if first.get("format") != EXPORT_FORMAT:
        raise ExportFormatError(
            f"{target} is not a {EXPORT_FORMAT} file (its first line says format={first.get('format')!r})."
        )
    version = first.get("version")
    if version != EXPORT_VERSION:
        raise ExportFormatError(
            f"{target} was written by export version {version!r}; this build reads version {EXPORT_VERSION}. "
            "Use the build that wrote it, or re-dump from that store."
        )
    dimension = first.get("dimension")
    if not isinstance(dimension, int) or dimension <= 0:
        raise ExportFormatError(f"{target} has no usable dimension in its header ({dimension!r}).")

    header = ExportHeader(
        dimension=dimension,
        embedder=str(first.get("embedder") or ""),
        exported_at=float(first.get("exported_at") or 0.0),
        count=int(first.get("count") or 0),
        version=version,
    )

    rows: list[dict[str, Any]] = []
    for number, line in enumerate(lines[1:], start=2):
        row = _parse_object(line, number, target)
        rows.append(_validated_row(row, number, target, dimension))
    return header, rows


def _parse_object(line: str, number: int, path: Path) -> dict[str, Any]:
    if len(line) > _MAX_LINE_BYTES:  # pragma: no cover - a guard, not a path
        raise ExportFormatError(f"{path} line {number} is too long to be one row.")
    try:
        value = json.loads(line)
    except ValueError as exc:
        raise ExportFormatError(f"{path} line {number} is not JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ExportFormatError(f"{path} line {number} is not a JSON object.")
    return value


def _validated_row(row: dict[str, Any], number: int, path: Path, dimension: int) -> dict[str, Any]:
    """Return the row in its stored shape, or refuse it by line number."""
    vector = row.get("vector")
    if not isinstance(vector, Sequence) or isinstance(vector, (str, bytes)):
        raise ExportFormatError(f"{path} line {number} has no vector list.")
    if len(vector) != dimension:
        raise ExportFormatError(
            f"{path} line {number} carries a {len(vector)}-dimension vector; the file says {dimension}."
        )
    text = row.get("text", "")
    metadata = row.get("metadata", {})
    if not isinstance(text, str):
        raise ExportFormatError(f"{path} line {number} has a non-text 'text' field.")
    if not isinstance(metadata, dict):
        raise ExportFormatError(f"{path} line {number} has no metadata object.")
    return {
        "text": text,
        "vector": [float(value) for value in vector],
        "metadata": {str(key): value for key, value in metadata.items()},
    }
