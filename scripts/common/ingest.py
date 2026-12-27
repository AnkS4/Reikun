#!/usr/bin/env python3
"""
Embed word+example chunks and load them into Qdrant.

Each point carries two named vectors so hybrid search can run server-side:
    dense  - 384-d cosine vector (semantic meaning)
    bm25   - sparse BM25 vector (exact/lexical text match, IDF-weighted by Qdrant)
plus keyword payload indexes on kanji_form / reading / meanings for the
exact-match arm.

Reads:   data/processed/<lang>/chunks.json  (--lang ja, the default, or es)
Writes:  the Qdrant collection named by QDRANT_COLLECTION (.env) —
         jmdict_chunks for ja, es_words for es

Usage:
    python -m scripts.common.ingest                  # all ~219k JMdict entries (~1 hr)
    python -m scripts.common.ingest --force          # same, dropping a collection that still holds points
    python -m scripts.common.ingest --update         # top-up: upsert new/edited ids, delete vanished
    python -m scripts.common.ingest --update --reuse-vectors   # payload-only refresh — minutes, no re-embed
    python -m scripts.common.ingest --seed-from URL  # fresh build here from another instance's vectors
    python -m scripts.common.ingest --common         # ~37k common/with-examples subset (quick test)
    python -m scripts.common.ingest --limit 1000     # first 1000 for quick testing
    python -m scripts.common.ingest --common --freq-band 48  # widen the subset's nf-band cutoff
"""

import argparse
import hashlib
import json
import logging
import os
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import batched

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    Modifier,
    OptimizersConfigDiff,
    PayloadSchemaType,
    PayloadSelectorInclude,
    PointIdsList,
    PointStruct,
    SparseVector,
    SparseVectorParams,
    VectorParams,
)

from app.common.embedder import VECTOR_DIM, embed_documents
from app.config import (
    COLLECTION,
    DENSE_VECTOR,
    QDRANT_API_KEY,
    QDRANT_INGEST_TIMEOUT,
    QDRANT_TIMEOUT,
    QDRANT_URL,
    SPARSE_VECTOR,
    proc_dir,
)
from scripts.common.util import read_json, write_json_atomic

log = logging.getLogger(__name__)

BATCH_SIZE = 256
CHUNKS_PATH = proc_dir("ja") / "chunks.json"
# Qdrant's default indexing_threshold (KB of vectors per segment before HNSW
# is built). Set to 0 for the bulk upload so segments aren't re-indexed as
# they fill, then restored — the documented fast path for bulk loads.
INDEXING_THRESHOLD_KB = 20_000
# The --common subset filter: entries with example sentences, a common flag, or
# an nf band at or under this cutoff (nfNN ≈ each band = 500 words, so 24 ≈ top
# ~12k by frequency). Rare markerless entries like 縞馬 are outside it — they
# only land in a default (all-entries) ingest.
FREQ_BAND_MAX = 24


def load_chunks(
    common_only: bool = False,
    limit: int | None = None,
    freq_band_max: int = FREQ_BAND_MAX,
    lang: str = "ja",
) -> list[dict]:
    """Load processed chunks — all of them, or the --common subset."""
    chunks_path = proc_dir(lang) / "chunks.json"
    if not chunks_path.exists():
        raise FileNotFoundError(
            f"Missing: {chunks_path}\nRun the language pack's build_chunks first."
        )
    with chunks_path.open(encoding="utf-8") as stream:  # no second full-text copy in memory
        chunks: list[dict] = json.load(stream)
    if common_only:
        chunks = [
            c
            for c in chunks
            if c.get("example_sentences")
            or c.get("is_common")
            or (c.get("freq_band") or 999) <= freq_band_max
        ]
    return chunks[:limit] if limit else chunks


def _point_sigs(client) -> dict[int, str | None]:
    """id → stored chunk signature — None on points ingested before sigs
    existed. Scrolls with only the one sig payload field, so ~220k rows is a
    few cheap pages instead of a full payload transfer."""
    sigs: dict[int, str | None] = {}
    offset = None
    while True:
        page, offset = client.scroll(
            COLLECTION, limit=10_000, offset=offset,
            with_payload=PayloadSelectorInclude(include=["sig"]), with_vectors=False,
        )
        sigs.update({int(p.id): (p.payload or {}).get("sig") for p in page})
        if offset is None:
            return sigs


# lsource is an array of objects — a keyword index on it stores no values, but
# its presence is what Qdrant's is_empty filter requires (the loanwords index
# scrolls must_not is_empty lsource). Without it every /loanwords request 502s.
_INDEX_FIELDS = ("kanji_form", "reading", "gloss_keys", "primary_gloss_keys",
                 "head_gloss_keys", "kanji_forms", "readings", "infl_forms",
                 "lsource")

# wf_score/commonness feed the FormulaQuery mult expressions — strict mode
# (Qdrant Cloud default) requires an index on every filtered/formula field.
_FORMULA_FIELDS = ("wf_score", "commonness")


def _ensure_indexes(client, *, lang: str = "ja") -> None:
    keyword_fields = (*_INDEX_FIELDS, "origin_languages") if lang == "es" else _INDEX_FIELDS
    for field in keyword_fields:
        client.create_payload_index(COLLECTION, field, PayloadSchemaType.KEYWORD)
    for field in _FORMULA_FIELDS:
        client.create_payload_index(COLLECTION, field, PayloadSchemaType.FLOAT)


def recreate_collection(client, *, lang: str = "ja") -> None:
    if client.collection_exists(COLLECTION):
        log.info("  Dropping existing collection '%s' …", COLLECTION)
        client.delete_collection(COLLECTION)

    log.info("  Creating collection '%s' (dense %d-d cosine + sparse BM25) …", COLLECTION, VECTOR_DIM)
    client.create_collection(
        collection_name=COLLECTION,
        vectors_config={DENSE_VECTOR: VectorParams(size=VECTOR_DIM, distance=Distance.COSINE)},
        sparse_vectors_config={SPARSE_VECTOR: SparseVectorParams(modifier=Modifier.IDF)},
        optimizers_config=OptimizersConfigDiff(indexing_threshold=0),  # see INDEXING_THRESHOLD_KB
    )
    # gloss_keys (normalised meanings) drives the exact-match arm for English
    # queries; kanji_form/reading cover Japanese input; kanji_forms/readings
    # hold every variant form so exact match also fires on alternates
    # (斑馬, シマウマ …); infl_forms holds the inflected forms
    # (走った, 走りません) so typing a conjugation exact-matches its entry.
    _ensure_indexes(client, lang=lang)


def chunk_sig(chunk: dict) -> str:
    """Content fingerprint over everything that lands in the point — the
    payload _payload() emits (its shape included, so a payload-field change
    re-upserts) plus the sparse embed input (the dense input is the payload's
    meanings). --update diffs on it, so upstream edits to an existing entry —
    or to the point's own schema — get re-upserted, not just added/deleted."""
    blob = json.dumps(
        {"p": _payload(chunk, sig=""), "s": chunk.get("sparse_text") or chunk["text"]},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def _payload(chunk: dict, sig: str) -> dict:
    return {
        "kanji_form": chunk.get("kanji_form"),
        "reading": chunk["reading"],
        "meanings": chunk["meanings"],
        "gloss_keys": chunk["gloss_keys"],
        "primary_gloss_keys": chunk.get("primary_gloss_keys", []),
        # First gloss of the first sense — the headline translation, used by
        # the HEAD_BONUS term of the en_word formula (see app/ja/retrieval.py).
        "head_gloss_keys": chunk.get("head_gloss_keys", []),
        "example_sentences": chunk["example_sentences"],
        "is_common": chunk.get("is_common", False),
        "commonness": chunk.get("commonness", 0.0),
        "wf_score": chunk.get("wf_score", 0.0),
        # Language-pack POS ("verb"/"noun"/… from the es pack; absent on ja
        # chunks, whose senses carry per-sense POS) — display + pack filters.
        "pos": chunk.get("pos"),
        # Native-Spanish definitions (es pack): the display glosses, kept
        # alongside the English `meanings` the vectors embed.
        "definitions_es": chunk.get("definitions_es"),
        **{
            field: chunk[field]
            for field in ("etymology_es", "origin_languages", "examples_es")
            if chunk.get(field)
        },
        # Pronunciation (IPA) and optional Wikimedia audio URL — display-only.
        "ipa": chunk.get("ipa"),
        "audio_url": chunk.get("audio_url"),
        "text": chunk["text"],
        # All variant forms — keyword-indexed for exact match on alternates.
        "kanji_forms": chunk.get("kanji_forms", []),
        "readings": chunk.get("readings", []),
        # Conjugation table (verb/adjective entries — never in sparse_text, so
        # vectors don't depend on it): inflected_forms are the render rows for
        # word cards; infl_forms flat strings let a typed inflection (走った)
        # exact-match the entry via the infl_forms keyword index.
        "inflected_forms": chunk.get("inflected_forms", []),
        "infl_forms": chunk.get("infl_forms", []),
        "freq_band": chunk.get("freq_band"),
        # Per-sense structure — the canonical display data: glosses with
        # their own pos/misc/field/dial/s_inf/xrefs/stagk/stagr/examples.
        # Replaces the old entry-level unions (pos/misc/field_tags/dial/
        # s_inf/xrefs), which mislabeled minor senses.
        "senses": chunk.get("senses", []),
        # Per-form ke_inf labels (sK/rK/ateji/…) — entry-level by nature.
        "ke_inf": chunk.get("ke_inf", {}),
        "lsource": chunk.get("lsource", []),
        "reading_restrictions": chunk.get("reading_restrictions", {}),
        "notes": chunk.get("notes", []),
        # Content signature — lets --update re-upsert entries whose
        # upstream data changed, not just added/vanished ids.
        "sig": sig,
    }


def _point(chunk: dict, vector: dict, sig: str | None) -> PointStruct:
    """`sig` is the signature already computed during an --update diff, or
    None to compute it here."""
    payload = _payload(chunk, sig if sig is not None else chunk_sig(chunk))
    # Proof of the stored BM25 input for --reuse-vectors. Kept out of _payload so
    # it doesn't change every chunk_sig.
    payload["sparse_sig"] = _sparse_sig(chunk)
    return PointStruct(id=int(chunk["id"]), vector=vector, payload=payload)


def _sparse_sig(chunk: dict) -> str:
    return hashlib.sha1((chunk.get("sparse_text") or chunk["text"]).encode()).hexdigest()[:16]


def to_point(chunk: dict, dense, sparse, sig: str | None = None) -> PointStruct:
    """Point from freshly embedded (numpy) dense and sparse vectors."""
    return _point(chunk, {
        DENSE_VECTOR: dense.tolist(),
        SPARSE_VECTOR: SparseVector(indices=sparse.indices.tolist(), values=sparse.values.tolist()),
    }, sig)


def to_point_reused(chunk: dict, dense, sparse, sig: str | None = None) -> PointStruct:
    """Point from vectors read back from a live collection (--reuse-vectors,
    --seed-from): no numpy round-trip, the stored vectors go straight onto
    the rebuilt point with the new payload."""
    return _point(chunk, {DENSE_VECTOR: dense, SPARSE_VECTOR: sparse}, sig)


def _embed_points(chunks: list[dict], fresh_sigs: dict[int, str]) -> list[PointStruct]:
    """Embed a batch and build its points. Dense input: glosses only — the
    dense model only ever sees English queries (the `ja` route skips it), so
    headword/reading add noise, not signal. Sparse input: all variant forms +
    readings + glosses — BM25 must index every headword variant or the
    BM25-only Japanese route misses alternate forms (しまうま → 縞馬,
    斑馬 → 縞馬)."""
    vectors = embed_documents(
        (", ".join(c["meanings"]) for c in chunks), batch_size=BATCH_SIZE,
        sparse_texts=(c.get("sparse_text") or c["text"] for c in chunks),
    )
    return [to_point(c, d, s, fresh_sigs.get(int(c["id"])))
            for c, (d, s) in zip(chunks, vectors, strict=True)]


def _upsert_pipelined(client, point_batches: Iterable[list[PointStruct]], total: int) -> int:
    """Upsert each batch while the next one is being built: the CPU-bound
    embed and the network-bound upload don't serialise. A single worker
    bounds memory to one pending batch. Logs ~10 progress lines; returns the
    number of points written."""
    step = max(1, total // BATCH_SIZE // 10) * BATCH_SIZE
    done = 0
    pending: tuple[Future, int] | None = None  # (upsert future, batch length)

    def _await(p: tuple[Future, int]) -> int:
        p[0].result()  # surfaces upload errors before queuing more
        return p[1]

    with ThreadPoolExecutor(max_workers=1) as pool:
        for points in point_batches:
            if not points:
                continue
            if pending is not None:
                done += _await(pending)
                if done % step < BATCH_SIZE:
                    log.info("  %d%%  (%s / %s)", done * 100 // total, f"{done:,}", f"{total:,}")
            pending = (pool.submit(client.upsert, COLLECTION, points=points), len(points))
        if pending is not None:
            done += _await(pending)
    log.info("  100%%  (%s / %s)", f"{done:,}", f"{total:,}")
    return done


def _sparse_source(old_payload: dict) -> str:
    """Recompose the BM25 embed input from a stored payload — `sparse_text` is
    built from exactly these fields for points written by the current builder,
    so an equal recomposition proves the stored sparse vector is on-form.

    The plural lists only exist when an entry has variants (len > 1); a
    single-form entry carries just the singular kanji_form/reading, which
    *are* its whole form list — without the fallback every single-form
    entry (~half the corpus) fails recomposition and re-embeds for nothing.
    """
    forms = [f for f in (
        (old_payload.get("kanji_forms") or [old_payload.get("kanji_form")])
        + (old_payload.get("readings") or [old_payload.get("reading")])
    ) if f]
    return f"{' '.join(forms)}: {', '.join(old_payload.get('meanings') or [])}"


def _reusable(old_payload: dict, chunk: dict) -> tuple[bool, str]:
    """Whether this chunk's dense/BM25 vectors may be transplanted from the
    stored point instead of re-embedded.

    Dense: the embed input is exactly the payload's `meanings` join, so
    payload==chunk means the stored dense vector is on-form.

    Sparse: BM25 embeds forms + meanings, but pre-0.8.0 payloads kept the
    variant lists in an older shape (primaries only in the singular fields),
    so the payload can't prove the stored sparse input byte-for-byte. A
    43-point wire test — random corpus sample plus the report words — verified
    the stored sparse vectors re-encode to the current `sparse_text` exactly,
    so legacy-shape points are accepted on the dense + display-text evidence.
    Points written by the current builder carry `inflected_forms` and must
    pass the strict recomposition, keeping form-sensitive updates correct.
    """
    if ", ".join(old_payload.get("meanings") or []) != ", ".join(chunk["meanings"]):
        return False, "meanings"
    if stored := old_payload.get("sparse_sig"):
        return (True, "") if stored == _sparse_sig(chunk) else (False, "sparse text")
    if _sparse_source(old_payload) == (chunk.get("sparse_text") or chunk["text"]):
        return True, ""
    if "inflected_forms" in old_payload:
        return False, "form lists"
    if old_payload.get("text") != chunk["text"]:
        return False, "display text"
    return True, ""


def reuse_vectors_upload(client, todo: list[dict], fresh_sigs: dict[int, str], source=None) -> None:
    """--reuse-vectors: refresh payloads without re-embedding.

    The dense and BM25 vectors depend only on the embed inputs (meanings,
    variant forms) — none of them changed when new payload fields appeared
    (conjugation tables, gloss head-words, wf in the trie). So read the live
    vectors of exactly the `todo` ids back, verify the embed inputs didn't
    drift by recomposing them from the stored payload, and re-upsert with the
    new payload dicts. Chunks whose stored point is missing or whose inputs
    drifted fall back to a fresh embed. ~minutes instead of the ~1 hr full
    re-embed. Reading by id costs one request per batch of `todo`, so a small
    diff stays a few requests instead of a scroll over the whole collection.

    A snapshot upload was the alternative considered and rejected: snapshots
    transport existing vectors between instances, and these vectors only
    live on the Cloud cluster — snapshotting locally would mean embedding
    everything from scratch first, which is the cost this path avoids.

    `source` re-targets the read side for cross-instance seeding
    (--seed-from): read vectors from `source` (e.g. the Cloud cluster)
    while upserting into `client` (e.g. a local build destined for a
    snapshot push) — the checks are the same, so drift still re-embeds
    locally and the snapshot ships proven fingerprints plus current payloads.
    """
    log.info("Reusing server-side vectors (payload-only refresh, batch=%d) …", BATCH_SIZE)
    reader = source or client
    include = PayloadSelectorInclude(include=["meanings", "kanji_form", "reading",
                                              "kanji_forms", "readings", "text", "inflected_forms",
                                              "sparse_sig"])

    def batches():
        for batch in batched(todo, BATCH_SIZE, strict=False):
            stored = {int(r.id): r for r in reader.retrieve(
                COLLECTION, ids=[int(c["id"]) for c in batch], with_payload=include, with_vectors=True)}
            points: list[PointStruct] = []
            drift: list[dict] = []
            reasons: Counter = Counter()
            for chunk in batch:
                cid = int(chunk["id"])
                record = stored.get(cid)
                if record is None:  # not in the source collection (new id, mirror lag)
                    drift.append(chunk)
                    reasons["missing point"] += 1
                    continue
                vec = record.vector or {}
                dense, sparse = vec.get(DENSE_VECTOR), vec.get(SPARSE_VECTOR)
                usable, why = _reusable(record.payload or {}, chunk)
                if dense is not None and sparse is not None and usable:
                    points.append(to_point_reused(chunk, dense, sparse, fresh_sigs.get(cid)))
                else:
                    drift.append(chunk)
                    reasons[why or "missing vectors"] += 1
            if drift:
                log.info("  %s of this batch re-embedding (%s)", f"{len(drift):,}",
                         ", ".join(f"{k} {v:,}" for k, v in sorted(reasons.items())))
                points += _embed_points(drift, fresh_sigs)
            yield points

    _upsert_pipelined(client, batches(), len(todo))


class RefusedRebuild(RuntimeError):
    """A rebuild would have dropped a populated collection without `force`."""


def scope_fields(common_only: bool, limit: int | None, freq_band_max: int, previous: dict | None) -> dict:
    """The scope half of ingest.meta.json — what the collection now covers.

    A full-corpus run (rebuild or update) leaves the whole corpus in place →
    "full". A subset run records its parameters, so startup's refresh can
    re-apply the same --common/--limit instead of growing the collection to
    the full corpus. A subset *update* on an existing collection doesn't
    shrink or reshape it, so it keeps the previous scope stamp unchanged.
    `previous` is the prior meta for an in-place update, None otherwise."""
    if not (common_only or limit):
        return {"scope": "full"}
    if previous is not None and "scope" in previous:
        return {k: previous[k] for k in ("scope", "common_only", "limit", "freq_band_max") if k in previous}
    return {"scope": "subset", "common_only": common_only, "limit": limit, "freq_band_max": freq_band_max}


def run(
    common_only: bool = False,
    limit: int | None = None,
    freq_band_max: int = FREQ_BAND_MAX,
    update: bool = False,
    reuse_vectors: bool = False,
    seed_from: str | None = None,
    lang: str = "ja",
    keep_snapshots: bool = False,
    force: bool = False,
) -> None:
    """Programmatic entry point (used by scripts/startup.py); `main()` is the CLI wrapper.

    `update` tops up a populated collection instead of rebuilding it: diffs on
    point ids (JMdict ent_seq — stable across rebuilds) plus per-chunk content
    sigs, so new entries embed+upsert, upstream edits to existing entries
    re-upsert, and vanished ids get deleted. Points ingested before sigs
    existed all read as changed — the first --update on such a collection
    re-embeds in place once (no drop, no downtime) to install them.

    `reuse_vectors` (--update only) skips the embed phase for entries whose
    embed inputs are byte-stable in the live collection — payload-only
    refresh. Correct whenever the change touched payload fields but not the
    fields the vectors encode (meanings / variant forms); the helper falls
    back to a fresh embed for any entry it can't verify.

    `seed_from` (URL of another instance) builds THIS instance's collection
    fresh by transplanting the source's stored vectors onto chunks.json
    payloads — fingerprint reuse across instances, no local embedding. The
    snapshot-push flow: seed a local Docker build this way, snapshot it,
    upload, and recover on the Cloud cluster — the cloud then never runs its
    own (hours-long) index build. Same drift checks apply, so anything
    unverified is embedded locally before the snapshot is taken.

    `force` allows a rebuild (any non-update run) to drop a collection that
    still holds points — without it such a run refuses before touching
    anything. scripts/startup.py passes it after verifying the collection is
    missing or empty."""
    # Guard against the most dangerous operator error: --lang es with the
    # default Japanese collection would delete 219k JMdict points as "stale".
    if lang == "es" and "es" not in COLLECTION.lower():
        raise ValueError(
            f"--lang es needs QDRANT_COLLECTION=es_words, got {COLLECTION!r}"
        )
    if lang == "ja" and "es" in COLLECTION.lower():
        raise ValueError(
            f"--lang ja needs QDRANT_COLLECTION=jmdict_chunks, got {COLLECTION!r}"
        )
    chunks = load_chunks(common_only, limit, freq_band_max, lang=lang)
    chunks_path = proc_dir(lang) / "chunks.json"
    log.info("Loaded %s chunks from %s", f"{len(chunks):,}", chunks_path.name)

    log.info("Connecting to Qdrant at %s …", QDRANT_URL)
    # A write client of its own: bulk upserts and index builds legitimately run
    # past the request path's short QDRANT_TIMEOUT, and the shared app client's
    # concurrency budget must not throttle an ingestion run.
    client = QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY, timeout=QDRANT_INGEST_TIMEOUT)
    log.info("  Write timeout: %ss", QDRANT_INGEST_TIMEOUT)

    source_client = None
    if seed_from:
        if update:
            raise ValueError("--seed-from builds a FRESH collection; drop --update")
        # Same variable name as scripts/common/push_snapshot.py; the older QDRANT_SOURCE_API_KEY still works.
        source_key = os.environ.get("SOURCE_QDRANT_API_KEY") or os.environ.get("QDRANT_SOURCE_API_KEY")
        source_client = QdrantClient(url=seed_from, api_key=source_key or None, timeout=QDRANT_TIMEOUT)
        log.info("  Seed source: %s — vectors transplanted, not recomputed.", seed_from)

    if not update and not force and client.collection_exists(COLLECTION) \
            and (existing := client.count(COLLECTION).count):
        raise RefusedRebuild(
            f"Collection '{COLLECTION}' already holds {existing:,} points, and a run without --update drops it. "
            "Pass --force to rebuild it, or --update to top it up in place."
        )

    stale: list[int] = []
    fresh_sigs: dict[int, str] = {}
    recreated = False
    if update and client.collection_exists(COLLECTION):
        have = _point_sigs(client)
        fresh = {int(c["id"]) for c in chunks}
        new_ids = fresh - set(have)
        # Only a full-corpus update may reconcile deletes — under a --common /
        # --limit subset every out-of-subset id would read as "vanished".
        if not common_only and limit is None:
            stale = sorted(set(have) - fresh)
        # Sig computed once during the diff and stashed for to_point — a
        # json.dumps+sha1 over the whole chunk dict is the update path's one
        # non-trivial per-entry cost, so changed entries shouldn't pay twice.
        todo = []
        for c in chunks:
            cid = int(c["id"])
            if cid in new_ids:
                todo.append(c)
            elif have[cid] != (sig := chunk_sig(c)):
                fresh_sigs[cid] = sig
                todo.append(c)
        log.info("  Update: %s new + %s changed → %s upserts, %s vanished",
                 f"{len(new_ids):,}", f"{len(todo) - len(new_ids):,}",
                 f"{len(todo):,}", f"{len(stale):,}")
    else:
        recreate_collection(client, lang=lang)
        todo = chunks
        recreated = True  # its HNSW indexing is off; the bulk-load switch must run

    if update and not recreated:
        # A fresh --update may ship payload fields the live collection has no
        # index for yet (infl_forms ...) — create_payload_index is a no-op for
        # fields already indexed, so this runs unconditionally. Strict-mode
        # filtering/formula on an unindexed field is a 400, so this must land
        # BEFORE the first re-upserted point is queryable with it.
        _ensure_indexes(client, lang=lang)

    total = len(todo)
    if not total:
        log.info("Nothing new — collection already matches chunks.json.")
    try:
        if total and (seed_from or (reuse_vectors and update)):
            reuse_vectors_upload(client, todo, fresh_sigs, source=source_client)
        elif total:
            log.info("Embedding + uploading (batch=%d) …", BATCH_SIZE)
            _upsert_pipelined(client, (_embed_points(list(batch), fresh_sigs)
                                       for batch in batched(todo, BATCH_SIZE, strict=False)), total)
    except BaseException:
        # A fresh build (full, --seed-from, or an --update that had to
        # recreate a missing collection) that dies mid-upload leaves a partial
        # collection: with indexing_threshold=0 AND count>0, check_state()
        # would call it "ready" and serve silently truncated results. Drop it
        # so the next boot re-ingests cleanly. A real update is exempt:
        # upserts keep that collection consistent at every point.
        if recreated and client.collection_exists(COLLECTION):
            log.error("Ingest died mid-upload — dropping partial collection so it can't serve truncated data")
            client.delete_collection(COLLECTION)
        raise

    if stale:
        client.delete(COLLECTION, points_selector=PointIdsList(points=stale))
        log.info("  Removed %s points for entries no longer in chunks.json.", f"{len(stale):,}")

    if not update or recreated:
        # Bulk-load path: indexing was disabled for the upload. This also
        # covers `--update` against a missing/vanished collection — the fresh
        # branch above recreates it with indexing off, so without this switch
        # a recovery update would leave it fully populated but unindexed
        # (correct results, full scans).
        log.info("  Re-enabling HNSW indexing (threshold %d KB) …", INDEXING_THRESHOLD_KB)
        client.update_collection(
            COLLECTION, optimizers_config=OptimizersConfigDiff(indexing_threshold=INDEXING_THRESHOLD_KB)
        )

    count = client.count(COLLECTION).count
    log.info("Ingest complete. Collection '%s' → %s points (HNSW builds in the background).", COLLECTION, f"{count:,}")
    # Stamp what a healthy collection looks like — check_state() compares the
    # live point count against this rather than chunks.meta.json's full-corpus
    # entries, so an intentional --common/--limit subset isn't "partial" forever.
    meta_path = proc_dir(lang) / "ingest.meta.json"
    previous = read_json(meta_path) if update and not recreated else None
    try:
        write_json_atomic(meta_path, {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "points": count,
            **scope_fields(common_only, limit, freq_band_max, previous if isinstance(previous, dict) else None),
        })
    except OSError:
        pass

    # Snapshot hygiene (mirrors push_snapshot's delete-after-transfer): snapshots
    # live on the same disk as the collection, so stale ones creep toward the
    # cluster's ceiling (4 GB on the free tier — a Japanese snapshot alone is
    # ~680 MB). Default: delete every snapshot now that the ingest is done —
    # a snapshot is only useful mid-transfer or as a deliberate backup;
    # --keep-snapshots opts out.
    if not keep_snapshots:
        try:
            snaps = client.list_snapshots(COLLECTION)
        except Exception:  # local builds / older targets may not expose them
            snaps = []
        for snap in snaps:
            try:
                client.delete_snapshot(COLLECTION, snap.name, wait=True)
                log.info("  Deleted stale snapshot %s.", snap.name)
            except Exception as exc:
                log.warning("  Could not delete snapshot %s (%s) — prune manually.", snap.name, exc)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description="Embed a language pack's chunks into Qdrant.")
    parser.add_argument(
        "--lang", default="ja", choices=("ja", "es"),
        help="language pack: reads data/processed/<lang>/chunks.json and targets the "
             "collection from QDRANT_COLLECTION (set es_words for the Spanish pack)",
    )
    parser.add_argument(
        "--keep-snapshots", action="store_true",
        help="skip the post-ingest snapshot prune (snapshots are deleted by default, "
             "mirroring push_snapshot's delete-after-transfer so the cluster disk "
             "doesn't creep toward its ceiling)",
    )
    parser.add_argument(
        "--common", action="store_true",
        help="ingest only the common/with-examples/nf-band subset (~37k) instead of all ~219k — quick testing",
    )
    parser.add_argument("--limit", type=int, default=None, help="cap the number of entries (testing)")
    parser.add_argument(
        "--update", action="store_true",
        help="top up a populated collection — upsert new + content-changed ids, delete vanished "
             "ones, no drop/recreate (first run on a pre-signature collection re-embeds once)",
    )
    parser.add_argument(
        "--freq-band", type=int, default=FREQ_BAND_MAX, metavar="N",
        help=f"with --common, also include entries with an nf band ≤ N (default {FREQ_BAND_MAX} ≈ top ~12k)",
    )
    parser.add_argument(
        "--reuse-vectors", action="store_true",
        help="with --update, refresh payloads WITHOUT re-embedding — the stored "
             "dense/BM25 vectors are reused wherever the live embed inputs "
             "match chunks.json (minutes instead of ~1 hr after a payload-only "
             "change; anything drifted is re-embedded)",
    )
    parser.add_argument(
        "--seed-from", type=str, default=None, metavar="URL",
        help="build THIS instance's collection FRESH by transplanting stored vectors from "
             "another instance (e.g. the Cloud cluster) onto current chunks.json payloads — "
             "fingerprint reuse across instances, no local embedding; source key via "
             "SOURCE_QDRANT_API_KEY. Snapshot-push flow: seed a local Docker build, snapshot, "
             "upload, recover on the Cloud cluster.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="allow a rebuild (no --update) to drop a collection that still holds points",
    )
    args = parser.parse_args()
    try:
        run(args.common, args.limit, args.freq_band, update=args.update,
            reuse_vectors=args.reuse_vectors, seed_from=args.seed_from,
            lang=args.lang, keep_snapshots=args.keep_snapshots, force=args.force)
    except RefusedRebuild as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
