"""Rerun idempotency for the RAG store and flow memory (t-2150 R8 / t-2152).

Pins the unambiguous parts of finding R8:
- re-ingesting the same doc chunks adds nothing;
- a repeated forced bundled golden seed does not duplicate goldens and leaves
  learned patterns untouched;
- repeating a learned pattern or a flow transition still bumps ``hit_count``
  (occurrence semantics, owner decision pending) without adding a row.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from src.flow_memory import FlowMemoryStore, FlowTransition
from src.pdf_ingest import doc_chunk_key
from src.rag_bundled import ensure_bundled_seeded
from src.rag_store import (
    DocChunk,
    GoldenPattern,
    KnowledgeEntry,
    LearnedPattern,
    MergeReport,
    RAGStore,
    SearchHit,
)


class _FakeEmbedder:
    """Deterministic embedder - no model download, no network."""

    def __init__(self, dimension: int = 16) -> None:
        self._dimension = dimension

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def identity(self) -> str:
        return f"fake@{self._dimension}"

    def embed(self, text: str) -> list[float]:
        return self._vector(text)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self._dimension
        for i, ch in enumerate(text):
            vec[i % self._dimension] += ord(ch) / 1000.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec


class _InMemoryBackend:
    """Tiny in-memory backend with the dedup/hit methods the store calls."""

    def __init__(self, dimension: int = 16) -> None:
        self._dimension = dimension
        self._entries: list[tuple[list[float], dict[str, Any], str]] = []

    @property
    def dimension(self) -> int:
        return self._dimension

    def upsert(self, entries: list[KnowledgeEntry]) -> int:
        for e in entries:
            self._entries.append((e.vector, e.metadata, e.text))
        return len(entries)

    def search(self, query_vector: list[float], k: int) -> list[SearchHit]:
        scored = [
            (sum(x * y for x, y in zip(query_vector, vec, strict=True)), meta) for vec, meta, _text in self._entries
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [SearchHit(distance=score, metadata=meta) for score, meta in scored[:k]]

    def count(self) -> int:
        return len(self._entries)

    def counts_by_type(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for _vec, meta, _text in self._entries:
            key = str(meta.get("entry_type", "unknown"))
            counts[key] = counts.get(key, 0) + 1
        return counts

    def query_dedup_keys(self, entry_type: str) -> list[str]:
        return [
            str(meta["dedup_key"])
            for _vec, meta, _text in self._entries
            if meta.get("entry_type") == entry_type and meta.get("dedup_key")
        ]

    def delete_learned(self) -> int:
        before = len(self._entries)
        self._entries = [e for e in self._entries if e[1].get("entry_type") in ("golden", "doc")]
        return before - len(self._entries)

    def clear(self) -> None:
        self._entries.clear()

    def dump(self, path: str | Path) -> int:
        raise NotImplementedError

    def load(self, path: str | Path) -> int:
        raise NotImplementedError

    def merge(self, path: str | Path) -> MergeReport:
        raise NotImplementedError

    def find_learned(self, action_type: str, description: str, site_hash: str) -> dict[str, Any] | None:
        return self._find("learned", action_type, description, site_hash)

    def find_negative(self, action_type: str, description: str, site_hash: str) -> dict[str, Any] | None:
        return self._find("learned_negative", action_type, description, site_hash)

    def _find(
        self,
        entry_type: str,
        action_type: str,
        description: str,
        site_hash: str,
    ) -> dict[str, Any] | None:
        for _vec, meta, _text in self._entries:
            if (
                meta.get("entry_type") == entry_type
                and meta.get("action_type") == action_type
                and meta.get("description") == description
                and meta.get("site_hash") == site_hash
            ):
                return dict(meta)
        return None

    def increment_learned_hit(self, row: dict[str, Any]) -> int:
        for _vec, meta, _text in self._entries:
            if (
                meta.get("entry_type") in ("learned", "learned_negative")
                and meta.get("action_type") == row.get("action_type")
                and meta.get("description") == row.get("description")
                and meta.get("site_hash") == row.get("site_hash")
            ):
                new_hit = int(meta.get("hit_count", 0)) + 1
                meta["hit_count"] = new_hit
                return new_hit
        return 0


def _store() -> RAGStore:
    embedder = _FakeEmbedder()
    return RAGStore(_InMemoryBackend(embedder.dimension), embedder)


def _learned() -> LearnedPattern:
    return LearnedPattern(
        action_type="CLICK",
        description="Add to cart button",
        locator="button.add-to-cart",
        site_hash="abc123",
    )


def test_reingesting_same_doc_chunks_adds_nothing() -> None:
    store = _store()
    chunk = DocChunk(
        text="Playwright locators resolve to the first match.", source="locators.md", heading_path="Locators"
    )
    chunk.dedup_key = doc_chunk_key(chunk)

    assert store.add_docs([chunk]) == (1, 0)
    # Same chunk again: skipped, no new row.
    assert store.add_docs([chunk]) == (0, 1)
    assert store.counts_by_type().get("doc") == 1


def test_bundled_force_reseed_does_not_duplicate_goldens(tmp_path: Path) -> None:
    store = _store()
    marker = tmp_path / ".rag_bundled_seeded.json"

    # A learned pattern stands in for user/learned data that must survive.
    store.upsert_pattern(_learned())

    first = ensure_bundled_seeded(store=store, marker_path=marker)
    assert first["status"] == "seeded"
    counts_after_first = store.counts_by_type()
    assert counts_after_first.get("golden", 0) > 0

    second = ensure_bundled_seeded(store=store, marker_path=marker, force=True)
    assert second["status"] == "seeded"
    counts_after_second = store.counts_by_type()
    # Reseeding the same pack adds no goldens.
    assert counts_after_second.get("golden") == counts_after_first.get("golden")
    # Learned patterns are untouched by the golden reseed.
    assert counts_after_second.get("learned") == 1


def test_add_patterns_skips_duplicates_within_one_batch_and_across_calls() -> None:
    store = _store()
    pattern = GoldenPattern(
        action="CLICK",
        description="Add to cart button",
        expected_locator="button.add-to-cart",
        expected_page="/products",
        site_hash="abc123",
    )

    assert store.add_patterns([pattern, pattern]) == 1
    assert store.add_patterns([pattern]) == 0
    assert store.counts_by_type().get("golden") == 1


def test_repeat_learned_pattern_bumps_hit_count_not_rows() -> None:
    store = _store()

    assert store.upsert_pattern(_learned()) == ("inserted", 1)
    assert store.upsert_pattern(_learned()) == ("exists", 2)

    assert store.counts_by_type().get("learned") == 1


def test_flow_repeat_bumps_hit_count_not_rows(tmp_path: Path) -> None:
    store = FlowMemoryStore(tmp_path / "flow_memory.json")
    transition = FlowTransition("login", "CLICK", "sign in", "dashboard")

    assert store.upsert_flow(transition, "site-a.com") == "inserted"
    assert store.upsert_flow(transition, "site-a.com") == "exists"

    patterns = store.query("login")
    assert len(patterns) == 1
    assert patterns[0].hit_count == 2
    assert store.stats()["patterns"] == 1
