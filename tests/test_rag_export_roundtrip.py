"""t-1666: a store's rows can be dumped and restored exactly.

The bundled pack and the doc chunks can be re-seeded from disk; the **learned**
rows cannot, because ``hit_count``, ``site_hash``, ``last_seen`` and the dedup key
live only in the store. These tests use the real embedded Milvus store (local
disk, no network, no model) and assert that a dump restores the counts, the
learned row and the same nearest neighbours.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.rag_export import EXPORT_FORMAT, EXPORT_VERSION, ExportFormatError, read_export, write_export
from src.rag_store import (
    EmbeddingMismatchError,
    KnowledgeEntry,
    MergeReport,
    MilvusLiteBackend,
    StoreNotEmptyError,
)

#: Four basis vectors, so "nearest neighbour" is unambiguous.
_VECTORS = {
    "postcode": [1.0, 0.0, 0.0, 0.0],
    "address": [0.0, 1.0, 0.0, 0.0],
    "scheme": [0.0, 0.0, 1.0, 0.0],
}


def _entries() -> list[KnowledgeEntry]:
    return [
        KnowledgeEntry(
            vector=_VECTORS["postcode"],
            text="FILL postcode",
            metadata={
                "entry_type": "learned",
                "action_type": "FILL",
                "description": "postcode",
                "selector": "#addressLine1",
                "site_hash": "site-a",
                "hit_count": 3,
                "last_seen": 1765000000.0,
            },
        ),
        KnowledgeEntry(
            vector=_VECTORS["address"],
            text="FILL address line 1",
            metadata={
                "entry_type": "learned_negative",
                "action_type": "FILL",
                "description": "address line 1",
                "selector": ".shipping-address",
                "site_hash": "site-a",
                "hit_count": 1,
            },
        ),
        KnowledgeEntry(
            vector=_VECTORS["scheme"],
            text="Shipping scheme",
            metadata={"entry_type": "doc", "dedup_key": "doc-1", "source": "playwright"},
        ),
    ]


def _store(tmp_path: Path, name: str, *, dimension: int = 4, identity: str = "model-a@4") -> MilvusLiteBackend:
    backend = MilvusLiteBackend(str(tmp_path / f"{name}.db"), dimension=dimension, embedder_identity=identity)
    backend.count()  # open it now, so the embedder stamp is written and verified
    return backend


def test_a_dump_round_trips_through_a_fresh_store(tmp_path: Path) -> None:
    source = _store(tmp_path, "source")
    source.upsert(_entries())
    export = tmp_path / "store.ndjson"

    written = source.dump(export)

    assert written == 3
    header, rows = read_export(export)
    assert header.dimension == 4
    assert header.embedder == "model-a@4"
    assert header.count == 3
    assert len(rows) == 3
    assert json.loads(export.read_text(encoding="utf-8").splitlines()[0])["format"] == EXPORT_FORMAT
    assert json.loads(export.read_text(encoding="utf-8").splitlines()[0])["version"] == EXPORT_VERSION


def test_a_load_restores_counts_the_learned_row_and_the_same_neighbours(tmp_path: Path) -> None:
    source = _store(tmp_path, "source")
    source.upsert(_entries())
    export = tmp_path / "store.ndjson"
    source.dump(export)

    restored = _store(tmp_path, "restored")
    loaded = restored.load(export)

    assert loaded == 3
    assert restored.count() == source.count() == 3
    assert restored.counts_by_type() == source.counts_by_type() == {"learned": 1, "learned_negative": 1, "doc": 1}

    for name in _VECTORS:
        before = source.search(_VECTORS[name], k=3)
        after = restored.search(_VECTORS[name], k=3)
        assert [hit.metadata.get("selector", "") for hit in before] == [
            hit.metadata.get("selector", "") for hit in after
        ]
        assert [round(hit.distance, 6) for hit in before] == [round(hit.distance, 6) for hit in after]

    learned = restored.find_learned("FILL", "postcode", "site-a")
    assert learned is not None
    assert learned["selector"] == "#addressLine1"
    assert learned["hit_count"] == 3
    assert learned["last_seen"] == 1765000000.0
    negative = restored.find_negative("FILL", "address line 1", "site-a")
    assert negative is not None and negative["selector"] == ".shipping-address"


def test_an_empty_store_dumps_a_header_and_loads_nothing(tmp_path: Path) -> None:
    source = _store(tmp_path, "empty")
    export = tmp_path / "empty.ndjson"

    assert source.dump(export) == 0
    header, rows = read_export(export)
    assert header.count == 0 and rows == []

    target = _store(tmp_path, "target")
    assert target.load(export) == 0
    assert target.count() == 0


def test_a_dump_from_another_dimension_is_refused(tmp_path: Path) -> None:
    source = _store(tmp_path, "source")
    source.upsert(_entries())
    export = tmp_path / "store.ndjson"
    source.dump(export)

    other_space = _store(tmp_path, "wide", dimension=8, identity="model-b@8")
    with pytest.raises(EmbeddingMismatchError) as excinfo:
        other_space.load(export)

    assert "4-dimension" in str(excinfo.value)
    assert "8" in str(excinfo.value)
    assert other_space.count() == 0


def test_a_dump_from_another_embedder_is_refused(tmp_path: Path) -> None:
    source = _store(tmp_path, "source")
    source.upsert(_entries())
    export = tmp_path / "store.ndjson"
    source.dump(export)

    other_model = _store(tmp_path, "other", identity="model-b@4")
    with pytest.raises(EmbeddingMismatchError) as excinfo:
        other_model.load(export)

    assert "model-a@4" in str(excinfo.value)
    assert "model-b@4" in str(excinfo.value)


def test_a_file_that_is_not_a_dump_is_refused_by_name(tmp_path: Path) -> None:
    wrong = tmp_path / "wrong.ndjson"
    wrong.write_text('{"hello": "world"}\n', encoding="utf-8")

    with pytest.raises(ExportFormatError) as excinfo:
        read_export(wrong)
    assert "tancat-rag-export" in str(excinfo.value)

    empty = tmp_path / "empty-file.ndjson"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ExportFormatError):
        read_export(empty)


def test_a_malformed_row_names_its_line(tmp_path: Path) -> None:
    header = json.dumps({"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "dimension": 4, "count": 1})
    broken = tmp_path / "broken.ndjson"
    broken.write_text(header + "\n" + '{"text": "no vector here"}\n', encoding="utf-8")

    with pytest.raises(ExportFormatError) as excinfo:
        read_export(broken)
    assert "line 2" in str(excinfo.value)


def test_a_version_this_build_cannot_read_is_refused(tmp_path: Path) -> None:
    future = tmp_path / "future.ndjson"
    future.write_text(
        json.dumps({"format": EXPORT_FORMAT, "version": 99, "dimension": 4, "count": 0}) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ExportFormatError) as excinfo:
        read_export(future)
    assert "99" in str(excinfo.value)


# ---------------------------------------------------------------------------
# d-0215: a load restores an EMPTY store; a merge adds only what is missing
# ---------------------------------------------------------------------------


def test_a_load_into_a_store_that_already_holds_rows_is_refused(tmp_path: Path) -> None:
    """The old behaviour took 3 rows to 6 on a second load. Now it refuses."""
    source = _store(tmp_path, "source")
    source.upsert(_entries())
    export = tmp_path / "store.ndjson"
    source.dump(export)

    occupied = _store(tmp_path, "occupied")
    occupied.upsert([_entries()[0]])

    with pytest.raises(StoreNotEmptyError) as excinfo:
        occupied.load(export)

    message = str(excinfo.value)
    assert "already holds 1 row" in message
    assert "--merge" in message
    assert "empty store" in message
    assert occupied.count() == 1


def test_a_merge_skips_what_the_store_holds_and_adds_what_it_lacks(tmp_path: Path) -> None:
    source = _store(tmp_path, "source")
    source.upsert(_entries())
    export = tmp_path / "store.ndjson"
    source.dump(export)

    # The target already holds row 2 (its doc key) and a learned row with row 1's
    # identity - the same triple the store dedups learned patterns on.
    target = _store(tmp_path, "target")
    target.upsert(
        [
            _entries()[2],
            KnowledgeEntry(
                vector=_VECTORS["postcode"],
                text="FILL postcode (already here)",
                metadata={
                    "entry_type": "learned",
                    "action_type": "FILL",
                    "description": "postcode",
                    "selector": "#somewhere-else",
                    "site_hash": "site-a",
                    "hit_count": 9,
                },
            ),
        ]
    )

    report = target.merge(export)

    assert report.added == 1, "only the learned-negative row was missing"
    assert report.skipped == 2
    assert report.without_key == 0
    assert target.count() == 3
    assert target.find_negative("FILL", "address line 1", "site-a") is not None
    # The learned row already here was left exactly as it was (hit_count 9).
    kept = target.find_learned("FILL", "postcode", "site-a")
    assert kept is not None and kept["hit_count"] == 9

    # A second merge adds nothing: no duplicates, ever.
    again = target.merge(export)
    assert again.added == 0
    assert again.skipped == 3
    assert target.count() == 3


def test_a_merge_leaves_out_a_row_nothing_identifies_and_counts_it(tmp_path: Path) -> None:
    keyless = KnowledgeEntry(vector=_VECTORS["scheme"], text="Golden", metadata={"entry_type": "golden"})
    source = _store(tmp_path, "source")
    source.upsert([keyless])
    export = tmp_path / "store.ndjson"
    source.dump(export)

    target = _store(tmp_path, "target")
    report = target.merge(export)

    assert report == MergeReport(added=0, skipped=0, without_key=1)
    assert target.count() == 0, "a row that cannot be matched is not duplicated in silence"

    # A load into the empty store restores it, which is what the count points at.
    assert target.load(export) == 1
    assert target.count() == 1


def test_a_merge_refuses_an_incomplete_read_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """d-0218: the merge's read has the same guarantee as the dump's.

    A clipped read would let a merge insert a row the store already holds, which is
    the duplicate the merge exists to prevent. So it refuses, and inserts nothing.
    """
    source = _store(tmp_path, "source")
    source.upsert([_entries()[2]])
    export = tmp_path / "store.ndjson"
    source.dump(export)

    client = _PagedClient(total=2_500, rows_per_page=700)
    backend = _stubbed_backend(tmp_path, client, monkeypatch)

    with pytest.raises(ExportFormatError) as excinfo:
        backend.merge(export)

    message = str(excinfo.value)
    assert "could insert a row the store already has" in message
    assert "Nothing was merged." in message
    assert client.inserts == 0, "a refused read must not write a row"


# ---------------------------------------------------------------------------
# d-0216: a dump is complete, or it fails loudly
# ---------------------------------------------------------------------------


class _PagedClient:
    """A stub store that answers with pages, so the paging can be seen."""

    def __init__(self, total: int, *, rows_per_page: int | None = None, ignore_offset: bool = False) -> None:
        self.total = total
        self.rows_per_page = rows_per_page
        self.ignore_offset = ignore_offset
        self.offsets: list[int] = []
        self.inserts = 0
        self.rows = [
            {"id": index, "text": f"row {index}", "vector": [1.0, 0.0, 0.0, 0.0], "dedup_key": f"k{index}"}
            for index in range(total)
        ]

    def has_collection(self, name: str) -> bool:
        return True

    def get_collection_stats(self, name: str) -> dict[str, int]:
        return {"row_count": self.total}

    def query(self, name: str, *, filter: str, output_fields: Any, limit: int, offset: int = 0) -> list[Any]:
        self.offsets.append(offset)
        start = 0 if self.ignore_offset else offset
        size = min(limit, self.rows_per_page) if self.rows_per_page else limit
        return self.rows[start : start + size]

    def insert(self, name: str, data: Any) -> dict[str, Any]:
        self.inserts += 1
        return {"insert_count": len(data)}

    def close(self) -> None:
        pass


def _stubbed_backend(tmp_path: Path, client: Any, monkeypatch: pytest.MonkeyPatch) -> MilvusLiteBackend:
    backend = MilvusLiteBackend(str(tmp_path / "stub.db"), dimension=4, embedder_identity="model-a@4")
    backend._client = client
    monkeypatch.setattr(MilvusLiteBackend, "_new_client", lambda self: client)
    return backend


def test_a_dump_larger_than_one_page_is_complete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _PagedClient(total=2_500)
    backend = _stubbed_backend(tmp_path, client, monkeypatch)
    export = tmp_path / "big.ndjson"

    written = backend.dump(export)

    assert written == 2_500
    header, rows = read_export(export)
    assert header.count == 2_500
    assert len(rows) == 2_500
    assert client.offsets == [0, 1_000, 2_000], "read in pages until one came back short"


def test_a_dump_fails_loudly_when_the_store_returns_fewer_rows_than_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _PagedClient(total=2_500, rows_per_page=700)
    backend = _stubbed_backend(tmp_path, client, monkeypatch)
    export = tmp_path / "short.ndjson"

    with pytest.raises(ExportFormatError) as excinfo:
        backend.dump(export)

    assert "incomplete" in str(excinfo.value)
    assert not export.exists(), "a dump that cannot be complete writes nothing"


def test_a_page_that_ignores_the_offset_raises_rather_than_looping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _PagedClient(total=200_000, ignore_offset=True)
    backend = _stubbed_backend(tmp_path, client, monkeypatch)

    with pytest.raises(ExportFormatError) as excinfo:
        backend.dump(tmp_path / "looping.ndjson")

    assert "more than" in str(excinfo.value)
    assert not (tmp_path / "looping.ndjson").exists()


def test_an_interrupted_dump_leaves_no_target_and_no_part_file(tmp_path: Path) -> None:
    target = tmp_path / "store.ndjson"
    unserialisable = {"text": "fine", "vector": [1.0, 0.0, 0.0, 0.0], "metadata": {"bad": {1, 2}}}

    with pytest.raises(TypeError):
        write_export(target, [unserialisable], dimension=4)

    assert not target.exists()
    assert not (tmp_path / "store.ndjson.part").exists()
