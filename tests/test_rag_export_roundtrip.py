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

import pytest

from src.rag_export import EXPORT_FORMAT, EXPORT_VERSION, ExportFormatError, read_export
from src.rag_store import EmbeddingMismatchError, KnowledgeEntry, MilvusLiteBackend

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
