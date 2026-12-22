"""RAG (Retrieval-Augmented Generation) vector store for placeholder resolution.

Provides a retrieval layer that indexes verified locator patterns and Playwright
documentation chunks. At resolution time, the placeholder description is embedded
and used to retrieve similar patterns — feeding a scoring bonus to
``PlaceholderScorer`` and augmenting the LLM disambiguation prompt.

Architecture::

    RAGStore
      ├─ EmbeddingProvider (sentence-transformers)
      └─ VectorStoreBackend (Milvus Lite)

All retrieval is advisory: an empty or missing store behaves as if disabled.

Usage::

    from src.rag_store import RAGStore, MilvusLiteBackend, SentenceTransformerEmbedder
    from src.storage import get_storage

    embedder = SentenceTransformerEmbedder()
    backend = MilvusLiteBackend(get_storage().rag_path(), embedder.dimension)
    store = RAGStore(backend, embedder)

    # Ingestion
    store.add_patterns([GoldenPattern(...), ...])
    store.add_docs([DocChunk(...), ...])

    # Retrieval
    results = store.retrieve("Add to cart button", action_type="CLICK", k=5)
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar

from src.rag_export import ExportFormatError, read_export, write_export
from src.rag_switches import (
    PART_DOC_CHUNKS,
    PART_GOLDEN,
    PART_LEARNED,
    PART_NEGATIVES,
    disabled_entry_types,
    part_enabled,
)

logger = logging.getLogger(__name__)

#: The value an operation returns, so the retry wrapper keeps its type.
_Result = TypeVar("_Result")

#: Words a dead gRPC channel uses, and a data error never does. A failure that
#: matches one of these is worth one client rebuild; anything else is a real
#: error and must reach the caller unchanged.
_TRANSPORT_HINTS: tuple[str, ...] = (
    "too many pings",
    "too_many_pings",
    "goaway",
    "unavailable",
    "socket closed",
    "connection reset",
    "connection refused",
    "connection closed",
    "failed to connect",
    "server closed",
    "channel closed",
    "deadline exceeded",
    "eof occurred",
    "broken pipe",
    "stream removed",
    "stream terminated",
    "rpc error",
)

#: Rows read or written per call - keeps a large dump off one statement.
_EXPORT_BATCH = 512

#: Milvus query caps the returned rows; the same ceiling the other queries use.
_QUERY_LIMIT = 100_000

#: Rows per page when a store is read out. Small enough that a page is cheap, large
#: enough that a 100,000-row store is 100 round trips, not 100,000.
_DUMP_PAGE = 1_000


def _is_transport_failure(exc: BaseException) -> bool:
    """True when *exc* is a broken connection, not a bad query or a real bug.

    A throttled or closed gRPC channel surfaces as ``MilvusException`` or a
    ``grpc`` error whose text names the transport (``Too many pings``, a GOAWAY, an
    unavailable service). Rebuilding the client fixes exactly that class and nothing
    else: a filter Milvus rejected, a schema mismatch or our own
    :class:`EmbeddingMismatchError` is re-raised untouched, because a rebuild would
    only hide it.

    The ``__cause__`` / ``__context__`` chain is walked, because pymilvus wraps the
    gRPC error in its own exception.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, EmbeddingMismatchError):
            return False
        module = type(current).__module__ or ""
        if module.startswith("grpc"):
            return True
        name = type(current).__name__
        if name in ("MilvusUnavailableException", "MilvusConnectionError"):
            return True
        text = str(current).lower()
        if any(hint in text for hint in _TRANSPORT_HINTS):
            return True
        current = current.__cause__ or current.__context__
    return False


def _row_identity(metadata: dict[str, Any]) -> str:
    """The identity a merge matches a row on, or "" when nothing identifies it.

    A doc chunk carries a ``dedup_key``. A learned row does not - the store dedups
    those on ``(action_type, description, site_hash)`` when it writes one - so the
    same triple is used here. Anything else is keyless and is reported as such.
    """
    key = str(metadata.get("dedup_key") or "").strip()
    if key:
        return f"dedup:{key}"
    entry_type = str(metadata.get("entry_type") or "").strip()
    if entry_type in ("learned", "learned_negative"):
        action = str(metadata.get("action_type") or "").strip()
        description = str(metadata.get("description") or "").strip()
        site = str(metadata.get("site_hash") or "").strip()
        if action or description or site:
            return f"learned:{entry_type}|{action}|{description}|{site}"
    return ""


class StoreNotEmptyError(RuntimeError):
    """A ``load`` was aimed at a store that already holds rows (d-0215).

    ``load`` restores into an EMPTY store. Inserting the same file twice used to
    duplicate every row, because ``upsert`` is a plain insert - a second ``--load``
    of three rows took the store to six. The refusal names the row count and the
    two honest ways forward: a fresh store, or ``--merge``.
    """


@dataclass(frozen=True)
class MergeReport:
    """What a ``merge`` did: rows added, rows already present, rows left out.

    ``without_key`` counts rows nothing identifies - they cannot be matched against
    what the store holds, so a merge leaves them out rather than risk a duplicate.
    """

    added: int = 0
    skipped: int = 0
    without_key: int = 0

    def to_dict(self) -> dict[str, int]:
        return {"added": self.added, "skipped": self.skipped, "without_key": self.without_key}


class EmbeddingMismatchError(RuntimeError):
    """The RAG store was created with a different embedding model than configured.

    Raised at store-open time when the stored embedder stamp (model + dim)
    does not match the configured embedder — refusing retrieval instead of
    silently returning garbage (Phase 6 6b — BACKLOG AI-045 #2). The message
    carries the fix: ``python scripts/rag_ingest.py --reindex``.
    """


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class GoldenPattern:
    """A verified placeholder → selector mapping from the eval dataset."""

    action: str  # CLICK, FILL, ASSERT, GOTO, SELECT
    description: str  # e.g. "Add to cart button"
    expected_locator: str  # e.g. "button.add-to-cart"
    tolerance_selectors: list[str] = field(default_factory=list)
    expected_page: str = ""
    #: One-way sha256 of the dataset site's canonical ``host[:port]`` (B-047
    #: residual). Empty = legacy site-agnostic golden (still applies anywhere).
    site_hash: str = ""

    @property
    def query_text(self) -> str:
        """Text used for embedding: action + description."""
        return f"{self.action}: {self.description}"


def golden_dedup_key_fields(
    *,
    action: str,
    description: str,
    locator: str,
    page: str,
    site_hash: str,
) -> str:
    """Stable dedup key from the fields that define one stored golden mapping."""
    payload = "\x00".join(("golden", site_hash, action, description, locator, page))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def golden_dedup_key(pattern: GoldenPattern) -> str:
    """Stable dedup key for a golden pattern (t-2152, documented t-2169).

    Namespaced as ``golden`` and built from the fields the RAG store keeps
    (site, action, description, selector, page) plus the embedded text, so the
    same bundled pattern always gets the same key while distinct goldens never
    collide. Used by ``RAGStore.add_patterns`` to skip goldens already present
    on a repeated seed.

    ``tolerance_selectors`` is deliberately NOT in the key: it is neither
    stored in a golden row nor read by RAG retrieval/scoring (only the eval
    golden-key verification uses it). Two dataset entries that differ only in
    tolerance selectors are therefore one identical stored golden, and the RAG
    store keeps one row for them (99 unique goldens from 114 pack definitions).
    """
    return golden_dedup_key_fields(
        action=pattern.action,
        description=pattern.description,
        locator=pattern.expected_locator,
        page=pattern.expected_page,
        site_hash=pattern.site_hash,
    )


def golden_dedup_key_from_row(row: dict[str, Any]) -> str:
    """Dedup key for a stored golden row, including legacy keyless rows.

    Older rows carry ``text`` (``ACTION: description``) plus ``action_type``,
    ``selector``, ``page`` and ``site_hash``, and may have no ``description``
    field; the description is recovered from the stored text when absent.
    """
    action = str(row.get("action_type", ""))
    description = str(row.get("description") or "")
    if not description:
        text = str(row.get("text", ""))
        prefix = f"{action}: "
        description = text[len(prefix) :] if text.startswith(prefix) else text
    return golden_dedup_key_fields(
        action=action,
        description=description,
        locator=str(row.get("selector", "")),
        page=str(row.get("page", "")),
        site_hash=str(row.get("site_hash", "")),
    )


@dataclass(slots=True)
class DocChunk:
    """A chunk of Playwright documentation (or other domain text).

    ``dedup_key`` is a stable content hash (see :func:`src.pdf_ingest.doc_chunk_key`)
    used by :meth:`RAGStore.add_docs` to make re-ingestion idempotent — a chunk
    whose key already exists in the store is skipped rather than duplicated.
    Empty ("" = not computed) means "always insert" for back-compat with
    callers that build chunks without the key.
    """

    text: str
    source: str = ""  # e.g. "playwright-locators.md"
    heading_path: str = ""  # e.g. "Locators > Best Practices"
    dedup_key: str = ""  # sha256(source \x00 heading_path \x00 normalised text)
    # ── 16b provenance (Phase 1 — stop discarding provenance) ─────
    #: Physical PDF page index (1-indexed). 0 = not a PDF / unknown.
    page: int = 0
    #: Printed page label (e.g. "5"). "" if the page has no label.
    page_label: str = ""
    #: Parse route: "text" (PyMuPDF extraction) | "ocr" (OCR fallback).
    route: str = "text"


@dataclass(slots=True)
class LearnedPattern:
    """A verified placeholder → selector mapping learned from execution.

    Written back by :func:`src.rag_learn.learn_from_evidence` when a
    generated test step passes against the live site (B-036 Phase 3).
    ``site_hash`` is a one-way sha256 of the site identity (``host[:port]``,
    B-047) — no URLs or PII are ever stored (AI-035 privacy design).
    """

    action_type: str  # CLICK, FILL, ASSERT, GOTO, SELECT
    description: str  # evidence step label / placeholder description
    locator: str  # verified locator from the passing step
    site_hash: str  # sha256(host[:port]), one-way
    confidence: float = 0.9  # verified by execution, below self-healing's 1.0
    source: str = "evidence"  # "evidence" (B-036) | "self_healing" (AI-035)

    @property
    def query_text(self) -> str:
        """Text used for embedding: action + description (matches GoldenPattern)."""
        return f"{self.action_type}: {self.description}"


@dataclass(slots=True)
class KnowledgeEntry:
    """Internal entry ready for vector store upsert."""

    vector: list[float]
    text: str
    metadata: dict[str, Any]  # Milvus dynamic fields: str/int/float values


@dataclass(slots=True)
class SearchHit:
    """A single search result from the vector store."""

    distance: float
    metadata: dict[str, Any]

    @property
    def confidence(self) -> float:
        """Confidence score (0.0–1.0, higher = more similar).

        For COSINE metric (used by both Milvus and InMemoryBackend),
        ``distance`` is the cosine similarity value.  We clamp it
        to [0, 1] so it can be used as a confidence threshold.
        """
        return max(0.0, min(1.0, self.distance))


@dataclass(slots=True)
class RetrievedPattern:
    """A retrieval result returned to the resolver."""

    description: str
    selector: str
    action_type: str
    confidence: float
    source: str = ""  # "golden", "doc", "learned", or "learned_negative"
    page: str = ""  # URL fragment for golden patterns
    site_hash: str = ""  # one-way site identity hash (learned patterns)
    hit_count: int = 0  # evidence count (learned / learned_negative)
    last_seen: float = 0.0  # wall-clock time of last record (recency tie-break)
    # ── 16b provenance (Phase 1 — carry doc identity through retrieval) ─
    #: Document source (filename) for doc chunks.
    doc_source: str = ""
    #: Physical PDF page index (1-indexed). 0 = not a PDF / unknown.
    doc_page: int = 0
    #: Printed page label.
    doc_page_label: str = ""
    #: Parse route: "text" | "ocr".
    doc_route: str = "text"


# ---------------------------------------------------------------------------
# Embedding Provider Protocol
# ---------------------------------------------------------------------------


class EmbeddingProvider(Protocol):
    """Protocol for text → vector embedding."""

    @property
    def dimension(self) -> int: ...

    def embed(self, text: str) -> list[float]: ...
    def embed_batch(self, texts: list[str]) -> list[list[float]]: ...


# ---------------------------------------------------------------------------
# Sentence-Transformers embedder
# ---------------------------------------------------------------------------


class SentenceTransformerEmbedder:
    """Embedding provider backed by ``sentence-transformers``.

    Default model: ``all-MiniLM-L6-v2`` (384-dim, ~80 MB, CPU-only).
    The model is downloaded on first use and cached by Hugging Face.
    """

    _DEFAULT_MODEL = "all-MiniLM-L6-v2"

    def __init__(self, model_name: str | None = None) -> None:
        self._model_name = model_name or self._DEFAULT_MODEL
        self._model: Any | None = None

    @property
    def dimension(self) -> int:
        return 384  # all-MiniLM-L6-v2

    @property
    def model_name(self) -> str:
        """The configured sentence-transformer model name."""
        return self._model_name

    @property
    def identity(self) -> str:
        """Stable embedder identity for store stamping: ``'<model>@<dim>'``.

        Changing either the model or the dimension changes the identity, so a
        store created with a different identity is refused (Phase 6 6b).
        """
        return f"{self._model_name}@{self.dimension}"

    @property
    def _loaded_model(self) -> Any:
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_name)
        return self._model

    def embed(self, text: str) -> list[float]:
        return self._loaded_model.encode(text, normalize_embeddings=True).tolist()  # type: ignore[no-any-return]

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        result = self._loaded_model.encode(texts, normalize_embeddings=True)
        return [vec.tolist() for vec in result]


# The only embedder that could have built a pre-stamp (legacy) store — no
# model configuration existed before embedder-identity tracking (Phase 6 6b).
DEFAULT_EMBEDDER_IDENTITY: str = f"{SentenceTransformerEmbedder._DEFAULT_MODEL}@384"


# ---------------------------------------------------------------------------
# Vector Store Backend Protocol
# ---------------------------------------------------------------------------


class VectorStoreBackend(Protocol):
    """Protocol for vector store backends.

    A backend stores vector entries and supports similarity search.
    ``MilvusLiteBackend`` is the v1 implementation. The protocol makes
    swapping to ChromaDB / hosted Milvus a one-file change in Phase 6.
    """

    @property
    def dimension(self) -> int: ...

    def upsert(self, entries: list[KnowledgeEntry]) -> int: ...
    def search(self, query_vector: list[float], k: int) -> list[SearchHit]: ...
    def count(self) -> int: ...
    def clear(self) -> None: ...

    def counts_by_type(self) -> dict[str, int]:
        """Count stored entries grouped by ``entry_type`` (golden/doc/learned)."""
        ...

    def query_dedup_keys(self, entry_type: str) -> list[str]:
        """Return the non-empty ``dedup_key`` values stored for *entry_type*.

        Used by :meth:`RAGStore.add_docs` to make re-ingestion idempotent.
        Backends without support return an empty list (dedup disabled).
        """
        return []  # pragma: no cover - protocol default

    def rekey_legacy_goldens(self) -> list[str]:
        """Give keyless legacy golden rows their stable key; return the keys.

        Optional capability used by ``RAGStore.add_patterns`` so a forced
        reseed recognises a golden stored before dedup keys existed and
        updates it in place instead of inserting a duplicate. Backends without
        it return an empty list (no legacy rows rekeyed).
        """
        return []  # pragma: no cover - protocol default

    def delete_learned(self) -> int:
        """Delete entries that are neither golden nor doc (learned patterns).

        Returns the number of entries removed.
        """
        ...

    def dump(self, path: str | Path) -> int:
        """Write every row - vector and metadata - to a versioned file (t-1666).

        Returns the number of rows written. The format is ``tancat-rag-export``
        NDJSON; :func:`src.rag_export.read_export` reads it. Learned rows carry
        facts that exist nowhere else on disk, so this is the only way they move.
        """
        ...

    def load(self, path: str | Path) -> int:
        """Insert the rows of a :meth:`dump` file into an EMPTY store.

        Returns the number inserted. Refuses a file written in another vector space
        (dimension or embedder) - the same rule the store applies to its own embedder
        stamp - and refuses a store that already holds rows, because the insert
        would duplicate them (d-0215).
        """
        ...

    def merge(self, path: str | Path) -> MergeReport:
        """Add only the rows of a :meth:`dump` file that the store does not hold.

        Matched on ``dedup_key``, and on ``(action_type, description, site_hash)``
        for learned rows. Returns the added, skipped and keyless counts.
        """
        ...

    def find_learned(
        self,
        action_type: str,
        description: str,
        site_hash: str,
    ) -> dict[str, Any] | None:
        """Find an existing learned-pattern row by dedup key.

        Returns the full row (incl. primary key, vector, and metadata) or
        ``None`` when no row matches ``(action_type, description, site_hash)``.
        """
        ...

    def increment_learned_hit(self, row: dict[str, Any]) -> int:
        """Increment ``hit_count`` on an existing learned row; returns the new count."""
        ...

    def find_negative(
        self,
        action_type: str,
        description: str,
        site_hash: str,
    ) -> dict[str, Any] | None:
        """Find an existing ``learned_negative`` row by dedup key (AI-058).

        Mirrors ``find_learned`` for the contrastive negative store.
        """
        ...


# ---------------------------------------------------------------------------
# Milvus Lite backend
# ---------------------------------------------------------------------------

_COLLECTION_NAME = "rag_entries"


#: Suffix of the embedder-stamp sidecar written next to the Milvus db dir.
_EMBEDDER_STAMP_SUFFIX = ".embedder.json"


def embedder_stamp_path(db_path: str) -> str:
    """Path of the embedder-stamp sidecar for a Milvus db path.

    Milvus Lite stores its db as a *directory*; the stamp lives as a sibling
    file so ``shutil.rmtree`` of the db dir never silently carries a stale
    stamp into a rebuilt store.
    """
    return str(db_path) + _EMBEDDER_STAMP_SUFFIX


class MilvusLiteBackend:
    """Vector store backend backed by Milvus Lite (embedded).

    Stores the database at *db_path* (a ``.db`` file).
    Single-writer — safe for dev/CLI/single-process Streamlit.
    For multi-worker SaaS (Phase 6), swap to ``ChromaDBBackend``.

    Embedder stamping (Phase 6 6b): on first creation the backend writes a
    sidecar stamp (``<db_path>.embedder.json``) recording the embedder
    identity + dimension. Opening an existing store verifies the stamp
    against the configured identity and raises :class:`EmbeddingMismatchError`
    on mismatch — never silently returning vectors from a different embedding
    space.
    """

    def __init__(
        self,
        db_path: str,
        dimension: int,
        *,
        embedder_identity: str | None = None,
    ) -> None:
        self._db_path = str(db_path)
        self._dimension = dimension
        self._embedder_identity = embedder_identity
        self._client: Any | None = None

    @property
    def dimension(self) -> int:
        return self._dimension

    # -- embedder stamp (Phase 6 6b) -----------------------------------------

    def _stamp_path(self) -> str:
        return embedder_stamp_path(self._db_path)

    def _read_stamp(self) -> dict[str, Any] | None:
        try:
            with open(self._stamp_path(), encoding="utf-8") as fh:
                data = json.load(fh)
        except OSError, ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _write_stamp(self, embedder_identity: str | None) -> None:
        payload = {
            "embedder": embedder_identity,
            "dim": self._dimension,
            "created_at": time.time(),
        }
        with open(self._stamp_path(), "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def _verify_stamp(self, embedder_identity: str | None) -> None:
        """Compare the stored stamp against *embedder_identity*; refuse on mismatch.

        Refusal policy:
        * dimension mismatch → always refuse (inserts would fail confusingly);
        * embedder identity mismatch → refuse (cosine similarity is meaningless
          across embedding spaces — the silent-corruption case);
        * legacy store (no sidecar) → accept only the default embedder (the only
          model that could have built it) and migrate the stamp forward;
          any other identity is refused because the store cannot be verified.
        """
        stored = self._read_stamp()
        if stored is None:
            if embedder_identity in (None, DEFAULT_EMBEDDER_IDENTITY):
                self._write_stamp(embedder_identity)
                return
            raise EmbeddingMismatchError(
                f"RAG store at {self._db_path} has no embedder stamp (created before "
                "embedder-identity tracking) and cannot be verified against embedder "
                f"'{embedder_identity}'. Re-embed with: "
                "`python scripts/rag_ingest.py --reindex`"
            )
        stored_dim = stored.get("dim")
        if stored_dim is not None and int(stored_dim) != self._dimension:
            raise EmbeddingMismatchError(
                f"RAG store at {self._db_path} was created with dimension "
                f"{stored_dim} but the configured embedder produces "
                f"{self._dimension}-dim vectors. Re-embed with: "
                "`python scripts/rag_ingest.py --reindex`"
            )
        stored_embedder = stored.get("embedder")
        if stored_embedder is not None and embedder_identity is not None and stored_embedder != embedder_identity:
            raise EmbeddingMismatchError(
                f"RAG store at {self._db_path} was created with embedder "
                f"'{stored_embedder}' but the configured embedder is "
                f"'{embedder_identity}'. Refusing retrieval to prevent silent "
                "corruption. Re-embed with: `python scripts/rag_ingest.py --reindex`"
            )

    def verify_embedder(self, embedder_identity: str | None) -> None:
        """Cross-check the stored stamp against *embedder_identity*.

        Called by :class:`RAGStore` before every operation with the actual
        embedder's identity, so a store opened with a different declared
        identity cannot smuggle mismatched vectors past the constructor-time
        check. The lazy client is opened first so a brand-new store gets
        created + stamped before the cross-check (otherwise a first-run
        store would look like an unverifiable legacy one). In-memory/fake
        backends may omit this method (callers use ``getattr``).
        """
        _ = self._c  # ensure the collection exists (created + stamped)
        self._verify_stamp(embedder_identity)

    # -- client lazy init ----------------------------------------------------

    @property
    def _c(self) -> Any:
        if self._client is None:
            self._client = self._new_client()
        return self._client

    def _new_client(self) -> Any:
        """Open the Milvus client, creating and verifying the collection.

        Split out of ``_c`` so the health wrapper can build a *fresh* client after
        a transport failure (and so a test can hand it a stub).
        """
        from pymilvus import DataType, MilvusClient

        client = MilvusClient(self._db_path)

        # Create collection if it doesn't exist
        if not client.has_collection(_COLLECTION_NAME):
            schema = client.create_schema(
                auto_id=True,
                enable_dynamic_field=True,
            )
            schema.add_field("id", DataType.INT64, is_primary=True)
            schema.add_field(
                "vector",
                DataType.FLOAT_VECTOR,
                dim=self._dimension,
            )
            client.create_collection(
                _COLLECTION_NAME,
                schema=schema,
            )

            # Create index for search
            index_params = client.prepare_index_params()
            index_params.add_index(
                field_name="vector",
                index_type="IVF_FLAT",
                metric_type="COSINE",
                params={"nlist": 128},
            )
            client.create_index(
                _COLLECTION_NAME,
                index_params,
            )
            # Embedder stamp: recorded at creation so a later model change
            # is detected instead of silently corrupting retrieval.
            self._write_stamp(self._embedder_identity)
        else:
            # Existing store: verify the embedder stamp before any use.
            self._verify_stamp(self._embedder_identity)

        client.load_collection(_COLLECTION_NAME)
        return client

    # -- health and one rebuild (t-1666) -------------------------------------

    def _probe(self, client: Any) -> None:
        """One cheap call through the channel: it raises when the channel is dead.

        ``has_collection`` is a metadata round trip (about half a millisecond
        against the embedded store) and it uses the SAME gRPC channel as the
        query, so a throttled or closed channel fails here instead of surfacing
        as an empty search.
        """
        client.has_collection(_COLLECTION_NAME)

    def _close(self) -> None:
        """Close and forget the client. A close that raises still forgets it."""
        client, self._client = self._client, None
        if client is None:
            return
        try:
            client.close()
        except Exception:  # noqa: BLE001 - the channel is already broken; we only want it gone
            logger.debug("RAG store: closing the failed Milvus client raised; ignoring", exc_info=True)

    def _rebuild(self, operation: str, exc: BaseException) -> None:
        """Drop the dead client and say so in one line, then let the caller retry."""
        reason = " ".join(str(exc).split())[:200] or type(exc).__name__
        logger.warning(
            "RAG store: the Milvus connection failed during %s (%s) - rebuilt the client once and retrying.",
            operation,
            reason,
        )
        self._close()

    def _call(self, operation: str, action: Callable[[Any], _Result]) -> _Result:
        """Run one operation against a usable client, rebuilding once on a dead channel.

        Before use, the client is probed. A transport-level failure closes the
        client, logs one line and runs *action* once more on a fresh client. If the
        retry fails too, the error propagates: the caller degrades exactly as it did
        before this, and nothing is hidden. A non-transport error is never retried.
        """
        try:
            self._probe(self._c)
            return action(self._c)
        except Exception as exc:  # noqa: BLE001 - sorted into transport vs real below
            if not _is_transport_failure(exc):
                raise
            self._rebuild(operation, exc)
            return action(self._c)

    # -- operations ----------------------------------------------------------

    def upsert(self, entries: list[KnowledgeEntry]) -> int:
        """Insert or update entries. Returns number inserted.

        Phase 6c: serialised behind the cross-process RAG write lock —
        Milvus Lite is single-writer and concurrent ``MilvusClient``
        processes corrupt the store on ``manifest.json.tmp``.
        """
        if not entries:
            return 0
        from src.rag_store_lock import store_lock

        data = [
            {
                "vector": e.vector,
                "text": e.text,
                **e.metadata,
            }
            for e in entries
        ]
        with store_lock(self._db_path):
            result = self._call("upsert", lambda client: client.insert(_COLLECTION_NAME, data))
            # Note: explicit flush() is omitted — it triggers a known
            # milvus-lite race condition on Windows (manifest.json.tmp
            # already exists).  Search triggers auto-flush.
            return int(result["insert_count"])

    def search(self, query_vector: list[float], k: int) -> list[SearchHit]:
        """Search for the k nearest neighbours."""
        results = self._call(
            "search",
            lambda client: client.search(
                _COLLECTION_NAME,
                [query_vector],
                limit=k,
                # ``site_hash`` must be returned for the site-scoping gates
                # (B-047 residual): golden/learned patterns read it at scoring
                # time — without it every pattern looks site-agnostic.
                output_fields=["text", "action_type", "selector", "entry_type", "page", "site_hash"],
            ),
        )
        if not results or not results[0]:
            return []
        return [
            SearchHit(
                distance=hit["distance"],
                metadata=hit.get("entity", {}),
            )
            for hit in results[0]
        ]

    def count(self) -> int:
        """Total number of entries in the collection."""
        stats = self._call("count", lambda client: client.get_collection_stats(_COLLECTION_NAME))
        return int(stats["row_count"])

    def counts_by_type(self) -> dict[str, int]:
        """Count stored entries grouped by ``entry_type`` metadata.

        B-036 Phase 2: used by ``rag_ingest --stats`` and the bundled-pack
        diagnostics. Entries without an ``entry_type`` are bucketed as
        ``unknown``.
        """
        from collections import Counter

        rows = self._call(
            "counts_by_type",
            lambda client: client.query(
                _COLLECTION_NAME,
                filter="",
                output_fields=["entry_type"],
                limit=_QUERY_LIMIT,
            ),
        )
        counter: Counter[str] = Counter(str(row.get("entry_type", "unknown")) for row in rows)
        return dict(counter)

    def query_dedup_keys(self, entry_type: str) -> list[str]:
        """Return non-empty ``dedup_key`` values stored for *entry_type*.

        One batched query (not per-chunk).  Entries written before dedup-key
        tracking have no ``dedup_key`` field and are simply absent from the
        result — they are treated as "no key" by the caller, so a re-ingest of
        their content inserts a fresh keyed row (cleaned up by --reindex or
        --prune-dupes).
        """
        rows = self._call(
            "query_dedup_keys",
            lambda client: client.query(
                _COLLECTION_NAME,
                filter=f"entry_type == '{entry_type}'",
                output_fields=["dedup_key"],
                limit=_QUERY_LIMIT,
            ),
        )
        return [str(row["dedup_key"]) for row in rows if row.get("dedup_key")]

    def delete_learned(self) -> int:
        """Delete non-golden/doc entries (learned patterns).

        Keeps the bundled golden pack and doc chunks intact so a re-seed
        never duplicates them. Returns the number of entries removed.
        """
        rows = self._call(
            "delete_learned",
            lambda client: client.query(
                _COLLECTION_NAME,
                filter="",
                output_fields=["id", "entry_type"],
                limit=_QUERY_LIMIT,
            ),
        )
        ids = [row["id"] for row in rows if str(row.get("entry_type", "")) not in ("golden", "doc")]
        if not ids:
            return 0
        from src.rag_store_lock import store_lock

        with store_lock(self._db_path):
            result = self._call("delete_learned", lambda client: client.delete(_COLLECTION_NAME, ids=ids))
        if isinstance(result, dict):
            return int(result.get("delete_count", len(ids)))
        # Backward-compat: older Milvus returns the deleted primary keys.
        return len(result)

    def find_learned(
        self,
        action_type: str,
        description: str,
        site_hash: str,
    ) -> dict[str, Any] | None:
        """Find an existing learned-pattern row by dedup key (Milvus impl).

        Multi-field AND filter over dynamic fields (verified against
        Milvus-lite 2026-08-03). Returns the full row so the caller can
        upsert it back with an incremented ``hit_count``.
        """
        rows = self._call(
            "find_learned",
            lambda client: client.query(
                _COLLECTION_NAME,
                filter=(
                    "entry_type == 'learned' "
                    f"and action_type == '{action_type}' "
                    f"and description == '{description}' "
                    f"and site_hash == '{site_hash}'"
                ),
                output_fields=["*"],
                limit=1,
            ),
        )
        return rows[0] if rows else None

    def find_negative(
        self,
        action_type: str,
        description: str,
        site_hash: str,
    ) -> dict[str, Any] | None:
        """Find an existing ``learned_negative`` row by dedup key (Milvus impl).

        AI-058: mirrors ``find_learned`` but filters ``entry_type ==
        'learned_negative'``. Returns the full row so the caller can upsert
        it back with an incremented ``hit_count`` / fresh ``last_seen``.
        """
        rows = self._call(
            "find_negative",
            lambda client: client.query(
                _COLLECTION_NAME,
                filter=(
                    "entry_type == 'learned_negative' "
                    f"and action_type == '{action_type}' "
                    f"and description == '{description}' "
                    f"and site_hash == '{site_hash}'"
                ),
                output_fields=["*"],
                limit=1,
            ),
        )
        return rows[0] if rows else None

    def rekey_legacy_goldens(self) -> list[str]:
        """Give keyless legacy golden rows their stable key (Milvus impl).

        A golden row written before dedup keys existed is keyed from its own
        stored fields and written back with ``dedup_key`` set (vector and
        metadata preserved), so a forced reseed skips it instead of adding a
        duplicate copy (t-2169). Returns the keys now present.
        """
        rows = self._all_rows(
            ["*"],
            operation="rekey_legacy_goldens",
            purpose="a legacy golden row would keep its empty key and duplicate on the next reseed",
            nothing="No legacy golden rows were rekeyed.",
        )
        updates: list[dict[str, Any]] = []
        keys: list[str] = []
        for row in rows:
            if str(row.get("entry_type", "")) != "golden" or row.get("dedup_key"):
                continue
            key = golden_dedup_key_from_row(row)
            updates.append({**row, "dedup_key": key})
            keys.append(key)
        if not updates:
            return []
        from src.rag_store_lock import store_lock

        with store_lock(self._db_path):
            self._call("rekey_legacy_goldens", lambda client: client.upsert(_COLLECTION_NAME, updates))
        return keys

    def increment_learned_hit(self, row: dict[str, Any]) -> int:
        """Increment ``hit_count`` on an existing learned row (Milvus impl).

        Milvus upsert replaces the whole entity, so the full row from
        ``find_learned`` (which includes the vector) is written back with
        ``hit_count + 1`` and a fresh ``last_seen`` (AI-058 recency). Returns
        the new count.
        """
        current = int(row.get("hit_count", 0))
        new_hit = current + 1
        data = {**row, "hit_count": new_hit, "last_seen": time.time()}
        from src.rag_store_lock import store_lock

        with store_lock(self._db_path):
            self._call("increment_learned_hit", lambda client: client.upsert(_COLLECTION_NAME, [data]))
        return new_hit

    # -- export and restore (t-1666, d-0215, d-0216) -------------------------

    def _paged_rows(self, output_fields: list[str], *, operation: str) -> list[dict[str, Any]]:
        """Read every row, one page at a time, and refuse to stop early (d-0216).

        A single ``query(limit=100_000)`` silently clipped a larger store and the
        header then reported the clipped count, so a truncated dump looked complete.
        Pages are read until one comes back short; if the store still answers full
        pages at the ceiling, this raises rather than returning a partial answer - a
        dump that cannot be complete must fail loudly.
        """
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:

            def _page(client: Any, start: int = offset) -> Any:
                return client.query(
                    _COLLECTION_NAME,
                    filter="",
                    output_fields=output_fields,
                    limit=_DUMP_PAGE,
                    offset=start,
                )

            page = self._call(operation, _page)
            rows.extend(page)
            if len(page) < _DUMP_PAGE:
                return rows
            offset += _DUMP_PAGE
            if len(rows) >= _QUERY_LIMIT:
                raise ExportFormatError(
                    f"The RAG store holds more than {_QUERY_LIMIT} rows, which is more than this build can "
                    f"read out in one pass. Nothing was written. Dump it in parts "
                    "(`python scripts/rag_ingest.py --prune-learned` first, or start a fresh store)."
                )

    def _all_rows(
        self,
        output_fields: list[str],
        *,
        operation: str,
        purpose: str,
        nothing: str,
    ) -> list[dict[str, Any]]:
        """Read every row, and refuse when fewer came back than the store holds.

        The same guarantee for every reader, not only ``dump`` (d-0218): a clipped or
        changing read behind a merge could let a row through that the store already
        has, which is the duplicate the merge exists to prevent. *purpose* finishes
        the sentence "Read N of the M row(s) the store holds, so ...", and *nothing*
        says what did not happen.
        """
        expected = self.count()
        rows = self._paged_rows(output_fields, operation=operation)
        if len(rows) < expected:
            raise ExportFormatError(
                f"Read {len(rows)} of the {expected} row(s) the store holds, so {purpose}. {nothing} The "
                "store is changing under the read; run the command again."
            )
        return rows

    def _read_export(self, path: str | Path) -> list[dict[str, Any]]:
        """Read an export file and check it belongs to this store's vector space."""
        header, rows = read_export(path)
        if header.dimension != self._dimension:
            raise EmbeddingMismatchError(
                f"The export {path} carries {header.dimension}-dimension vectors, but this store uses "
                f"{self._dimension}. Load it into a store built with the same embedder "
                "(`python scripts/rag_ingest.py --reindex` rebuilds this one)."
            )
        if header.embedder and self._embedder_identity and header.embedder != self._embedder_identity:
            raise EmbeddingMismatchError(
                f"The export {path} was written with embedder '{header.embedder}', but this store uses "
                f"'{self._embedder_identity}'. Refusing to mix two vector spaces; rebuild with "
                "`python scripts/rag_ingest.py --reindex` or load into a matching store."
            )
        return rows

    def _insert_export_rows(self, rows: list[dict[str, Any]]) -> int:
        """Insert exported rows in batches through the normal upsert path."""
        inserted = 0
        for start in range(0, len(rows), _EXPORT_BATCH):
            batch = rows[start : start + _EXPORT_BATCH]
            inserted += self.upsert(
                [
                    KnowledgeEntry(
                        vector=[float(value) for value in row["vector"]],
                        text=str(row.get("text", "")),
                        metadata=dict(row.get("metadata") or {}),
                    )
                    for row in batch
                ]
            )
        return inserted

    def _existing_identities(self) -> set[str]:
        """Every identity this store already holds, in the merge's own spelling.

        Read with the same guarantee ``dump`` has (d-0218): pages plus a row-count
        cross-check, refusing rather than merging on an incomplete read - a clipped
        read would let a row through that the store already has.
        """
        rows = self._all_rows(
            ["dedup_key", "entry_type", "action_type", "description", "site_hash"],
            operation="merge",
            purpose="a merge on that read could insert a row the store already has",
            nothing="Nothing was merged.",
        )
        return {identity for row in rows if (identity := _row_identity(row))}

    def dump(self, path: str | Path) -> int:
        """Write every row, with its vector and metadata, to a versioned file.

        Learned rows carry ``hit_count``, ``site_hash`` and a dedup key that exists
        nowhere else, so this file is the only way they move between machines or
        survive a rebuilt store. The bundled pack and the doc chunks can be
        re-seeded; these cannot.

        Returns:
            The number of rows written (the header records the same count).

        Raises:
            ExportFormatError: the store holds more rows than one pass can read, or
                fewer rows came back than the store says it holds. A truncated dump
                is never written: it would look complete.
        """
        rows = self._all_rows(
            ["*"],
            operation="dump",
            purpose="the dump would have been incomplete",
            nothing="Nothing was written.",
        )
        payload: list[dict[str, Any]] = []
        for row in rows:
            vector = row.get("vector")
            if not isinstance(vector, list) or not vector:
                # A row without its vector cannot be restored, and a silently
                # dropped learned pattern is the exact failure this prevents.
                logger.warning("RAG store: skipped one row with no vector while dumping (%s)", row.get("id"))
                continue
            payload.append(
                {
                    "text": str(row.get("text", "")),
                    # ``id`` is auto-assigned, so it is not carried: the restored
                    # store gives each row its own, exactly as an insert would.
                    "vector": [float(value) for value in vector],
                    "metadata": {str(key): value for key, value in row.items() if key not in ("id", "vector", "text")},
                }
            )
        return write_export(path, payload, dimension=self._dimension, embedder=self._embedder_identity)

    def load(self, path: str | Path) -> int:
        """Insert the rows of a :meth:`dump` file into this store.

        The file's dimension and embedder are checked against this store before a
        single row is written: restoring a 384-dimension export into another model's
        space would produce plausible-looking nonsense, which is the one failure the
        embedder stamp exists to prevent. Vectors travel with the rows, so no model
        is loaded and nothing is re-embedded.

        Returns:
            The number of rows inserted.

        Raises:
            StoreNotEmptyError: the store already holds rows. ``upsert`` is a plain
                insert, so a second load used to duplicate every row (d-0215); the
                refusal names the count and points at ``merge`` or a fresh store.
        """
        current = self.count()
        if current:
            raise StoreNotEmptyError(
                f"The RAG store at {self._db_path} already holds {current} row(s), and a load inserts every "
                "row again - loading twice would duplicate the store. Load into an empty store, or use "
                "`python scripts/rag_ingest.py --merge PATH` to add only the rows that are missing."
            )
        return self._insert_export_rows(self._read_export(path))

    def merge(self, path: str | Path) -> MergeReport:
        """Add the rows of a :meth:`dump` file that this store does not already hold.

        The identity of a row, in order of preference:

        1. its ``dedup_key`` (doc chunks carry one);
        2. for a learned or learned-negative row, ``(entry_type, action_type,
           description, site_hash)`` - the same key the store already dedups on when
           it writes one;
        3. nothing. Such a row cannot be proven missing, so it is **left out** and
           counted as ``without_key``: a merge never duplicates anything, and the
           count says what was left so a load into an empty store can restore it.

        A row already present is skipped, and a duplicate *within the file* is
        skipped too - the first copy wins. Nothing is deleted, and the store's own
        dedup and write-lock behaviour is untouched.

        Returns:
            A :class:`MergeReport` with the added, skipped and keyless counts.
        """
        rows = self._read_export(path)
        existing = self._existing_identities()
        to_write: list[dict[str, Any]] = []
        added = 0
        skipped = 0
        without_key = 0
        for row in rows:
            identity = _row_identity(row.get("metadata") or {})
            if not identity:
                without_key += 1
                continue
            if identity in existing:
                skipped += 1
                continue
            existing.add(identity)
            added += 1
            to_write.append(row)
        self._insert_export_rows(to_write)
        return MergeReport(added=added, skipped=skipped, without_key=without_key)

    def clear(self) -> None:
        """Delete all entries (for testing / rebuild).

        Closes the underlying Milvus client and attempts to delete
        the database.  Milvus Lite stores the database as a directory
        (multiple files), so we use ``shutil.rmtree``.  On Windows,
        milvus-lite may not release its file locks immediately — the
        directory is left for the caller or OS to clean up.  The
        embedder-stamp sidecar is removed too so a rebuilt store never
        inherits a stale stamp.
        """
        self._close()
        import os
        import shutil

        for target in (self._db_path, self._stamp_path()):
            try:
                if os.path.isdir(target):
                    shutil.rmtree(target)
                else:
                    os.remove(target)
            except FileNotFoundError, PermissionError, OSError:
                pass  # milvus-lite may hold file locks


# ---------------------------------------------------------------------------
# RAGStore — high-level API
# ---------------------------------------------------------------------------


class RAGStore:
    """High-level retrieval store: embeds text and delegates to a vector backend.

    Two knowledge sources:
    - ``GoldenPattern`` — verified placeholder → selector mappings
    - ``DocChunk`` — domain documentation chunks
    """

    def __init__(
        self,
        backend: VectorStoreBackend,
        embedder: EmbeddingProvider,
    ) -> None:
        self._backend = backend
        self._embedder = embedder
        self._identity: str | None = getattr(embedder, "identity", None)

    def _ensure_embedder_match(self) -> None:
        """Refuse operations when the store's stamp doesn't match this embedder.

        Phase 6 6b: the backend verifies its constructor-declared identity at
        open; this cross-check uses the *actual* embedder's identity so a store
        opened with a different declared identity cannot smuggle mismatched
        vectors through. Backends without ``verify_embedder`` (in-memory
        fakes) skip the check.
        """
        verify = getattr(self._backend, "verify_embedder", None)
        if verify is not None:
            verify(self._identity)

    # -- ingestion -----------------------------------------------------------

    def add_patterns(self, patterns: list[GoldenPattern]) -> int:
        """Embed and store golden locator patterns. Returns count inserted.

        Dedups by :func:`golden_dedup_key`: a golden whose key already exists
        in the store is skipped, so a repeated seed (for example a second
        ``ensure_bundled_seeded(force=True)``) adds no duplicate rows. A keyless
        legacy golden row (written before dedup-key tracking) is rekeyed in
        place by the backend first, so it is recognised instead of duplicated.
        Learned and user rows have other entry types and are never touched here.

        Inert when the golden part is switched off (``RAG_GOLDEN=0``): nothing
        is embedded and nothing is written, so the part cannot leak into a
        measurement through a later retrieval.
        """
        if not patterns:
            return 0
        if not part_enabled(PART_GOLDEN):
            logger.debug("RAG_GOLDEN=0 - %d golden pattern(s) not written", len(patterns))
            return 0
        self._ensure_embedder_match()
        rekey = getattr(self._backend, "rekey_legacy_goldens", None)
        if callable(rekey):
            rekey()
        existing_keys = set(self._backend.query_dedup_keys("golden"))
        seen: set[str] = set()
        fresh: list[tuple[GoldenPattern, str]] = []
        for pattern in patterns:
            key = golden_dedup_key(pattern)
            if key in existing_keys or key in seen:
                continue
            seen.add(key)
            fresh.append((pattern, key))
        if not fresh:
            return 0
        texts = [p.query_text for p, _key in fresh]
        vectors = self._embedder.embed_batch(texts)
        entries = [
            KnowledgeEntry(
                vector=vec,
                text=p.query_text,
                metadata={
                    "action_type": p.action,
                    "description": p.description,
                    "selector": p.expected_locator,
                    "entry_type": "golden",
                    "page": p.expected_page,
                    # B-047 residual: site-scoped goldens only earn a bonus
                    # on their own site (empty = legacy agnostic).
                    "site_hash": p.site_hash,
                    "dedup_key": key,
                },
            )
            for vec, (p, key) in zip(vectors, fresh, strict=True)
        ]
        return self._backend.upsert(entries)

    def add_docs(self, chunks: list[DocChunk]) -> tuple[int, int]:
        """Embed and store documentation chunks, deduping by ``dedup_key``.

        Returns ``(inserted, skipped)`` where *skipped* counts chunks whose
        non-empty ``dedup_key`` already exists in the store (re-ingestion is
        idempotent).  Chunks with an empty ``dedup_key`` are always inserted
        (back-compat for callers that don't compute the key).

        Inert when the doc-chunk part is switched off (``RAG_DOC_CHUNKS=0``):
        returns ``(0, 0)`` and writes nothing.
        """
        if not chunks:
            return (0, 0)
        if not part_enabled(PART_DOC_CHUNKS):
            logger.debug("RAG_DOC_CHUNKS=0 - %d doc chunk(s) not written", len(chunks))
            return (0, 0)
        self._ensure_embedder_match()

        existing_keys = set(self._backend.query_dedup_keys("doc"))
        new_chunks = [c for c in chunks if not c.dedup_key or c.dedup_key not in existing_keys]
        skipped = len(chunks) - len(new_chunks)
        if not new_chunks:
            return (0, skipped)

        texts = [c.text for c in new_chunks]
        vectors = self._embedder.embed_batch(texts)
        entries = [
            KnowledgeEntry(
                vector=vec,
                text=c.text,
                metadata={
                    "action_type": "",
                    "selector": "",
                    "entry_type": "doc",
                    "page": "",
                    "source": c.source,
                    "heading_path": c.heading_path,
                    "dedup_key": c.dedup_key,
                    # 16b Phase 1 — carry provenance through the store
                    "doc_page": c.page,
                    "doc_page_label": c.page_label,
                    "doc_route": c.route,
                },
            )
            for vec, c in zip(vectors, new_chunks, strict=True)
        ]
        inserted = self._backend.upsert(entries)
        return (inserted, skipped)

    # -- retrieval -----------------------------------------------------------

    def retrieve(
        self,
        query: str,
        *,
        action_type: str = "",
        k: int = 5,
        min_confidence: float = 0.6,
    ) -> list[RetrievedPattern]:
        """Retrieve the top-k patterns/docs for a query.

        Returns results with confidence ≥ *min_confidence*, sorted
        descending by confidence.
        """
        self._ensure_embedder_match()
        if self._backend.count() == 0:
            return []

        query_vector = self._embedder.embed(query)
        hits = self._backend.search(query_vector, k=k)

        # j-0247: a part switched off is not read either. Drop its rows before
        # anything downstream can score them.
        off_types = disabled_entry_types()

        results: list[RetrievedPattern] = []
        for hit in hits:
            if hit.confidence < min_confidence:
                continue
            md = hit.metadata
            if off_types and str(md.get("entry_type", "")) in off_types:
                continue
            results.append(
                RetrievedPattern(
                    description=md.get("text", query),
                    selector=md.get("selector", ""),
                    action_type=md.get("action_type", action_type),
                    confidence=hit.confidence,
                    source=md.get("entry_type", ""),
                    page=md.get("page", ""),
                    site_hash=md.get("site_hash", ""),
                    hit_count=int(md.get("hit_count", 0) or 0),
                    last_seen=float(md.get("last_seen", 0.0) or 0.0),
                    # 16b Phase 1 — carry doc provenance through retrieval
                    doc_source=md.get("source", ""),
                    doc_page=int(md.get("doc_page", 0) or 0),
                    doc_page_label=md.get("doc_page_label", ""),
                    doc_route=md.get("doc_route", "text"),
                )
            )

        # Stable sort by confidence descending
        results.sort(key=lambda r: r.confidence, reverse=True)
        return results

    @property
    def is_empty(self) -> bool:
        self._ensure_embedder_match()
        return self._backend.count() == 0

    def counts_by_type(self) -> dict[str, int]:
        """Count stored entries grouped by ``entry_type`` (golden/doc/learned)."""
        self._ensure_embedder_match()
        return self._backend.counts_by_type()

    def delete_learned(self) -> int:
        """Delete non-golden/doc entries (learned patterns).

        Keeps golden patterns and doc chunks so re-seeding stays
        dedup-free. Returns the number of entries removed.
        """
        self._ensure_embedder_match()
        return self._backend.delete_learned()

    def upsert_pattern(self, pattern: LearnedPattern) -> tuple[str, int]:
        """Insert or dedup a learned pattern (AI-035 core, B-036 Phase 3).

        Dedup key: ``(action_type, description, site_hash)``. When a row
        with the same key already exists, its ``hit_count`` is incremented
        (no new row — the store stays bounded) and ``("exists", hit_count)``
        is returned. Otherwise the pattern is embedded and inserted with
        ``hit_count=1`` and ``("inserted", 1)`` is returned.
        """
        if not part_enabled(PART_LEARNED):
            logger.debug("RAG_LEARNED=0 - learned pattern not written")
            return ("disabled", 0)

        existing = self._backend.find_learned(
            pattern.action_type,
            pattern.description,
            pattern.site_hash,
        )
        if existing is not None:
            hit = self._backend.increment_learned_hit(existing)
            return ("exists", hit)

        self._ensure_embedder_match()
        vector = self._embedder.embed(pattern.query_text)
        self._backend.upsert(
            [
                KnowledgeEntry(
                    vector=vector,
                    text=pattern.query_text,
                    metadata={
                        "entry_type": "learned",
                        "action_type": pattern.action_type,
                        "description": pattern.description,
                        "selector": pattern.locator,
                        "site_hash": pattern.site_hash,
                        "confidence": float(pattern.confidence),
                        "source": pattern.source,
                        "hit_count": 1,
                        "created_at": time.time(),
                    },
                )
            ]
        )
        return ("inserted", 1)

    def upsert_negative_pattern(self, pattern: LearnedPattern) -> tuple[str, int]:
        """Insert or dedup a learned-NEGATIVE pattern (AI-058 contrastive store).

        Mirrors :meth:`upsert_pattern` with ``entry_type="learned_negative"` —
        dedup on ``(action_type, description, site_hash)``; a repeat bumps
        ``hit_count`` and refreshes ``last_seen`` (recency tie-break). The
        single-row-per-key invariant mirrors the positive store, so a
        ``(description, selector, site)`` pair resolves to one net signal.
        """
        if not part_enabled(PART_NEGATIVES):
            logger.debug("RAG_NEGATIVES=0 - learned negative not written")
            return ("disabled", 0)

        existing = self._backend.find_negative(
            pattern.action_type,
            pattern.description,
            pattern.site_hash,
        )
        if existing is not None:
            hit = self._backend.increment_learned_hit(existing)
            return ("exists", hit)

        self._ensure_embedder_match()
        vector = self._embedder.embed(pattern.query_text)
        now = time.time()
        self._backend.upsert(
            [
                KnowledgeEntry(
                    vector=vector,
                    text=pattern.query_text,
                    metadata={
                        "entry_type": "learned_negative",
                        "action_type": pattern.action_type,
                        "description": pattern.description,
                        "selector": pattern.locator,
                        "site_hash": pattern.site_hash,
                        "confidence": float(pattern.confidence),
                        "source": pattern.source,
                        "hit_count": 1,
                        "created_at": now,
                        "last_seen": now,
                    },
                )
            ]
        )
        return ("inserted", 1)
