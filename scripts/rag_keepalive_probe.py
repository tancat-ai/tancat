"""t-1654: measure the RAG client's keepalive behaviour on a given grpcio.

What this is: an instrument that drives the RAG client under sustained traffic and reports
both keepalive markers, for whichever grpcio the environment has.

What it is not: the answer to the grpcio question. That was settled by the record, not by
this probe (t-1657, t-1658): the bisect blamed pymilvus 3.0.2's channel/reconnect
lifecycle, and cleared grpcio. A ten-minute run here showed nothing on 1.83.0 or 1.86.0
because it tests one in-process store under steady load, not the multi-site, long-lived
shape the symptom came from. Run it to watch a client's behaviour, or to compare two
grpcio versions on the same machine; do not read a zero here as proof that a version is
safe.

What this does, with no model server and no browser:

  1. opens a Milvus Lite store in a temporary directory (the same embedded client the
     product uses, so the gRPC channel and its keepalive are the product's);
  2. inserts a batch of patterns with deterministic pseudo-vectors (no embedding model,
     so nothing is downloaded and the measurement is about the client, not the model);
  3. drives a sustained retrieval loop for a fixed number of minutes - search, insert a
     little more, search again - so an idle channel has time to send keepalive pings;
  4. copies fd 2 to a file for the whole run, because gRPC's C core writes GOAWAY lines
     there directly, and counts both markers with the same function the UAT uses
     (`scripts/uat.py: count_rag_symptoms`).

Run it once per grpcio version, in that version's environment:

    python scripts/rag_keepalive_probe.py --minutes 10 --out probe-1.83.json
    python scripts/rag_keepalive_probe.py --minutes 10 --out probe-1.86.json

The JSON says which grpcio/pymilvus/milvus-lite ran, how many operations completed, how
many raised, the two symptom counts, and where the raw stderr was kept.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import random
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

#: The product's collection is created at this dimension for the bundled embedder. The
#: probe uses the same so the schema and the index work are the same shape.
DIMENSION = 384

#: Patterns per insert batch, and the small top-up batch the loop adds so the store is
#: written as well as read during the run.
BATCH = 64
TOP_UP = 8


def _versions() -> dict[str, str]:
    import grpc
    import milvus_lite
    import pymilvus

    return {
        "grpcio": grpc.__version__,
        "pymilvus": pymilvus.__version__,
        "milvus_lite": getattr(milvus_lite, "__version__", "unknown"),
    }


def _vector(seed: int) -> list[float]:
    """A deterministic pseudo-vector: same shape as an embedding, no model needed."""
    rng = random.Random(seed)
    raw = [rng.gauss(0.0, 1.0) for _ in range(DIMENSION)]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


def _rows(start: int, count: int) -> list[dict[str, object]]:
    return [
        {
            "vector": _vector(start + i),
            "entry_type": "probe",
            "dedup_key": f"probe-{start + i}",
            "text": f"keepalive probe pattern {start + i}",
        }
        for i in range(count)
    ]


@contextlib.contextmanager
def _stderr_to_file() -> Iterator[Path]:
    """The UAT's capture, imported rather than copied: gRPC writes GOAWAY to fd 2."""
    # uat.py imports the product (src.storage), so the repository root has to be
    # importable even when this runs from a scratch environment.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import uat  # noqa: PLC0415 - a script, imported for one helper

    with uat.capture_stderr_to_file() as path:
        yield path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the RAG client's keepalive on this grpcio.")
    parser.add_argument("--minutes", type=float, default=10.0, help="How long the retrieval loop runs.")
    parser.add_argument("--interval", type=float, default=0.25, help="Seconds between operations.")
    parser.add_argument("--out", type=Path, default=None, help="Write the JSON result here.")
    args = parser.parse_args(argv)

    from pymilvus import MilvusClient

    versions = _versions()
    print(f"grpcio {versions['grpcio']} | pymilvus {versions['pymilvus']} | milvus-lite {versions['milvus_lite']}")

    # Windows keeps the store's .arrow files locked until the client closes, so the
    # directory is best-effort on cleanup rather than a second failure at the end.
    with tempfile.TemporaryDirectory(prefix="rag-keepalive-", ignore_cleanup_errors=True) as tmp:
        db = str(Path(tmp) / "probe.db")
        client = MilvusClient(db)
        schema = client.create_schema(auto_id=True, enable_dynamic_field=True)
        from pymilvus import DataType

        schema.add_field("id", DataType.INT64, is_primary=True)
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIMENSION)
        client.create_collection("probe", schema=schema)
        index = client.prepare_index_params()
        index.add_index(field_name="vector", index_type="IVF_FLAT", metric_type="COSINE", params={"nlist": 64})
        client.create_index("probe", index)
        client.load_collection("probe")

        operations = 0
        raised = 0
        inserted = 0
        started = time.monotonic()
        deadline = started + args.minutes * 60.0

        with _stderr_to_file() as stderr_path:
            client.insert("probe", _rows(0, BATCH))
            inserted += BATCH
            seed = BATCH
            while time.monotonic() < deadline:
                try:
                    client.search(
                        "probe",
                        data=[_vector(operations % 97)],
                        limit=5,
                        output_fields=["dedup_key"],
                    )
                    operations += 1
                except Exception as exc:  # noqa: BLE001 - a failure is the measurement
                    raised += 1
                    print(f"operation raised: {type(exc).__name__}: {exc}", file=sys.stderr)
                if operations % 40 == 0:
                    try:
                        client.insert("probe", _rows(seed, TOP_UP))
                        seed += TOP_UP
                        inserted += TOP_UP
                    except Exception as exc:  # noqa: BLE001
                        raised += 1
                        print(f"insert raised: {type(exc).__name__}: {exc}", file=sys.stderr)
                time.sleep(args.interval)

            with contextlib.suppress(Exception):
                client.close()
            elapsed = time.monotonic() - started
            raw = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.exists() else ""
            kept = Path(tempfile.gettempdir()) / f"rag-keepalive-{versions['grpcio']}.stderr.log"
            kept.write_text(raw, encoding="utf-8")

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import uat  # noqa: PLC0415

    failures, goaways = uat.count_rag_symptoms(raw)

    result = {
        "versions": versions,
        "minutes": args.minutes,
        "elapsed_seconds": round(elapsed, 1),
        "operations": operations,
        "inserted": inserted,
        "raised": raised,
        "failed_operations_marker": failures,
        "goaway_marker": goaways,
        "stderr_file": str(kept),
    }
    print(json.dumps(result, indent=2))
    if args.out:
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
