"""
Retrieval over the Qdrant `jmdict_chunks` collection.

Modes (all evaluated in eval/eval.py --ir):
    auto    - query routing (default): the rewritten query is classified and
              sent down the matching plan —
                ja          Japanese input → BM25 arm + exact-match arm
                              (kanji_form / reading), RRF with the exact arm
                              weighted higher so exact entries pin to the top
                en_word     English query of up to 3 words → dense + BM25 +
                              exact-match (gloss_keys) arms fused with RRF
                              (the fused list is 2x the per-arm cutoff), then
                              a formula query adds the exact-match,
                              commonness, canonical (first-sense gloss) and
                              headline-gloss (first gloss) priors
                en_sentence longer English input → dense-heavy RRF (dense arm
                              weighted 2x) - gloss exact-match can't fire
    vector  - dense cosine search only (baseline)
    text    - sparse BM25 search only
    hybrid  - server-side Reciprocal Rank Fusion of three prefetch arms:
                • dense semantic match
                • BM25 lexical match
                • dense match restricted to exact kanji_form / reading /
                  gloss_keys hits
              (explicit-mode default, best on the gold set before routing)

`gloss_keys` is a keyword-indexed payload field of normalised meanings
(lowercased, parentheticals stripped, "to"-less verb variant included) built
by scripts/ja/build_chunks.py — it fixes exact-match for English queries whose
raw glosses carry parentheticals, e.g. 犬 is "dog (Canis (lupus) familiaris)".

Query rewriting runs before retrieval (app.common.query_rewrite). Japanese
sentence splits and the headword trie live in app.ja.segment. A re-ranking
stage (local cross-encoder / external Rerank API) was implemented and evaluated —
both hurt MRR on this bilingual corpus — and was removed entirely.
"""

import logging
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import wraps
from types import MappingProxyType
from typing import Any

from fastembed.sparse.sparse_embedding_base import SparseEmbedding
from qdrant_client.models import (
    Condition,
    Document,
    FieldCondition,
    Filter,
    FormulaQuery,
    Fusion,
    FusionQuery,
    MatchValue,
    MultExpression,
    OrderBy,
    OrderByQuery,
    Prefetch,
    Rrf,
    RrfQuery,
    SparseVector,
    SumExpression,
)

from app.common.embedder import QueryVectors, embed_query
from app.common.query_rewrite import (
    Rewrite,
    contains_japanese,
    gloss_key,
    is_japanese,
    normalise,
    rewrite_query,
)
from app.config import (
    COLLECTION,
    DENSE_VECTOR,
    QUERY_REWRITE,
    SPARSE_VECTOR,
    qdrant_client,
    qdrant_limited,
)
from app.ja.segment import MAX_JA_QUERY_CHARS, _counter_alias, _hiragana_alias, _latin_alias, segment_japanese
from app.ja.transliterate import transliterate_query

log = logging.getLogger(__name__)

MODES = ("auto", "hybrid", "vector", "text")
PREFETCH_MIN = 200      # min candidates fetched per arm — retrieval is cheap,
PREFETCH_FACTOR = 4     # so a generous pool is free and lets fusion rescue
                        # entries that rank poorly in a single arm. This is the
                        # recall ceiling: the formula can only reorder what the
                        # arms return, and raising 30→100 moved Hit@5 77→91 on
                        # eval/eval.py (a diluted entry like 空, whose vector
                        # is spread over 30 glosses, only surfaces this deep).
FUSION_FACTOR = 2       # the fused list is wider than each arm: a formula
                        # prior can lift entries that rank deep in *every*
                        # arm (時間 reaches the 4-arm RRF at ~rank 204, only
                        # via the exact arms), so the fusion cutoff must not
                        # equal the arm cutoff — at 1x it sat right on a tie
                        # and 時間 fell out of the pool, losing "time".
EXACT_BONUS = 1.0       # additive boost when the query equals a kanji_form /
                        # reading / gloss_key — several arm positions, so an
                        # exact dictionary hit beats a merely-similar entry
COMMON_BOOST = 1.0      # flat prior on JMdict's own commonness (1.0 tier-1 pri
                        # markers, 0.5 tier-2, nf gradient otherwise). Unlike
                        # CANONICAL_BOOST it applies to every candidate, not
                        # just first-sense gloss matches, so it still nudges
                        # results for queries that match no gloss exactly.
CANONICAL_BOOST = 3.0   # K x wf_score x (query is a *first-sense* gloss)
                        # x commonness. The one canonicality prior; all
                        # signals are needed:
                        #   wf_score  - corpus Zipf frequency (~0-7), the only
                        #               signal fine-grained enough to order
                        #               near-synonyms that share JMdict's pri
                        #               markers and band (仕事 5.7/作業 4.9)
                        #               and to rank katakana either way
                        #               (ゲーム 5.6 vs キャット 3.1).
                        #   primary   - is the query what the entry *mainly*
                        #               means? Frequency alone is harmful
                        #               without it: 足 ("leg") lists "money" as
                        #               a minor sense and outranks お金;
                        #               委員長 lists "chair" and beats 椅子.
                        #   commonness - JMdict's own tiering, as a plain
                        #               multiplier: the corpus estimate is
                        #               polluted for untagged kanji spellings
                        #               the lexicon barely knows (字消し 3.43
                        #               edged out the everyday 消しゴム 3.35;
                        #               に文字 "garlic" 4.02 out of a particle's
                        #               frequency), so an untagged entry keeps
                        #               none of its wf_score and a tier-2 one
                        #               keeps half. A 0.7+0.3c floor scored the
                        #               same on every gold query but needed a
                        #               second knob — plain commonness does
                        #               the same job with one number.
HEAD_BONUS = 1.5        # K x wf_score x (query is the entry's *first* gloss).
                        # The canonical prior says "the query is what the entry
                        # means"; this says "it is the entry's headline meaning".
                        # It separates true translation pairs from broad senses
                        # that list the query late: 出る ("to leave" is gloss 1)
                        # over 行く ("to leave" is gloss 4), 問う/尋ねる over
                        # 頼む ("to request", "to beg", "to ask"), 海 over
                        # 鱒 ("trout", "sea trout"), 生きる ("to live") over
                        # 有る ("to be"), 求める ("to want") over 要る ("to be
                        # needed"). Keyed on wf_score so rare entries can't
                        # ride a one-word gloss into the top 5.
MAX_QUERY_CHARS = 150   # input cap, any language — longer text is pasted prose,
                        # never a headword or gloss. Rejected before rewrite /
                        # embed / retrieval, so a long paste costs no model or
                        # DB call. ~3.5x the longest real question in the gold
                        # set (42 chars).


_EMPTY_META: MappingProxyType[str, object] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class SearchResponse:
    """Immutable: instances are shared across callers through the per-process
    search cache, so `results` is a tuple and `meta` a read-only mapping — a
    caller can't `sort()`/`pop()` its way into corrupting the cached copy."""
    results: tuple[dict, ...]
    rewrite: Rewrite
    mode: str
    latency_ms: int
    meta: MappingProxyType[str, object] = _EMPTY_META
    # Built while a dependency was failing (inflection-index probe or
    # segmentation): served, but never cached, so the next request retries.
    degraded: bool = False


def _cache_unless_degraded(maxsize: int):
    """lru_cache for functions returning (SearchResponse, …) that does not
    store degraded or empty responses. Nearest-neighbour search always finds
    hits, so an empty result means an empty or half-ingested collection and
    must be retried, not remembered. Keeps lru_cache's `cache_clear()`."""
    def decorate(fn):
        cache: OrderedDict = OrderedDict()
        lock = threading.Lock()

        @wraps(fn)
        def wrapper(*args):
            with lock:
                if args in cache:
                    cache.move_to_end(args)
                    return cache[args]
            result = fn(*args)
            if not result[0].degraded and result[0].results:
                with lock:
                    cache[args] = result
                    if len(cache) > maxsize:
                        cache.popitem(last=False)
            return result

        wrapper.cache_clear = cache.clear  # ty: ignore[missing-attribute]
        return wrapper
    return decorate


def _variant_forms(p: dict) -> dict | None:
    """Written-form ↔ reading pairings for the variant-forms display.

    JMdict scopes the binding two ways: ``reading_restrictions`` maps a
    reading to the kebs it may appear with (``[]`` = re_nokanji, kana-only —
    the reading applies to *no* written form), and ``ke_inf`` labels each
    keb (sK search-only / rK rare / ateji / io / iK / oK / ik). A reading
    absent from the map is unrestricted and applies to every keb.

    Returns ``{"forms": [{form, readings, labels}], "readings": [...],
    "kana_only": [...]}`` — ``forms[].readings`` lists only the readings
    *bound* to that keb; ``readings`` carries the unrestricted ones (shown
    once, since they apply to all forms); ``kana_only`` the re_nokanji
    readings. ``None`` when the entry has no restrictions or labels —
    plain alternate forms need no annotation block."""
    rr = p.get("reading_restrictions") or {}
    ki = p.get("ke_inf") or {}
    kforms = p.get("kanji_forms") or []
    reads = p.get("readings") or []
    if not (rr or ki) or not kforms:
        return None
    rows = [
        {
            "form": keb,
            "readings": [r for r in reads if keb in (rr.get(r) or [])],
            "labels": ki.get(keb) or [],
        }
        for keb in kforms
    ]
    return {
        "forms": rows,
        "readings": [r for r in reads if r not in rr] if rr else reads,
        "kana_only": [r for r in reads if rr.get(r) == []],
    }


def _hit_to_dict(hit, score: float | None = None) -> dict:
    p = hit.payload or {}
    return {
        "id": int(hit.id),
        "kanji_form": p.get("kanji_form"),
        "reading": p.get("reading", ""),
        "kanji_forms": p.get("kanji_forms") or [],
        "readings": p.get("readings") or [],
        "meanings": p.get("meanings", []),
        # Pronunciation (IPA) — the es pack's furigana slot; absent on ja.
        "ipa": p.get("ipa"),
        "example_sentences": p.get("example_sentences", []),
        "examples_es": p.get("examples_es", []),
        "is_common": p.get("is_common", False),
        "text": p.get("text", ""),
        # Conjugation table (verb/adjective entries) + the label of the row
        # the *query itself* inflects — filled by _auto_search.
        "inflected_forms": p.get("inflected_forms", []),
        # Etymology source languages ([{lang, text}]) and reading→kanji-form
        # bindings — payload passthrough; display enrichment happens at the
        # API/lite boundary (app.ja.etymology).
        "lsource": p.get("lsource") or [],
        "reading_restrictions": p.get("reading_restrictions") or {},
        # Written-form ↔ reading pairings + per-form ke_inf labels, computed
        # once here so the SPA and lite render identical variant blocks.
        "variants": _variant_forms(p),
        # Per-sense structure — canonical display data (glosses with their
        # own pos/misc/field/dial/s_inf/xrefs/stagk/stagr/examples). The old
        # entry-level unions were dropped at build time; senses replaced them.
        "senses": p.get("senses") or [],
        "inflection": None,
        "score": round(float(hit.score if score is None else score), 4),
    }


def entry_forms(r: dict) -> tuple[str | None, ...]:
    """Every written form of a result — primary kanji_form/reading plus the
    variant lists — the same fields _exact_filter matches a Japanese query
    against (a kana query like しごと hits via `reading`, an alternate like
    しまうま via `readings`)."""
    return (r.get("kanji_form"), r.get("reading"),
            *(r.get("kanji_forms") or ()), *(r.get("readings") or ()))


# _infl_indexed's memo: None = never probed, True = latched for the process,
# False = trusted only until the next _INFL_PROBE_RETRY_S re-probe. Probes run
# under _infl_probe_lock: unlocked, two threads past an expired negative TTL
# probe concurrently — one stores True, the other hits a transient error and
# stores False over it, un-latching the supposedly process-permanent positive
# (the expiring TTL alone would stampede the probe). Held across the
# get_collection round-trip on purpose: serializing the rare call is the
# one-probe-per-TTL budget.
_infl_indexed_cache: bool | None = None
_infl_probed_at = 0.0
_infl_probe_failed = False  # the last probe raised (not just "no index")
# Set when this request's filters ran without the inflection arm because the
# probe failed: the response is then served but not cached. Per request
# (contextvars follow the request's thread), unlike the module-level probe state.
_request_degraded: ContextVar[bool] = ContextVar("_request_degraded", default=False)
_infl_probe_lock = threading.Lock()
# Non-positive answers re-probe on this cadence instead of latching until
# restart — one get_collection round-trip per TTL per process, never per search.
_INFL_PROBE_RETRY_S = 30.0


def _infl_latched() -> bool:
    """The memo's positive, read fresh: threads parked on _infl_probe_lock must
    see the winner's latched True the moment it releases, not a stale view."""
    return bool(_infl_indexed_cache)


def _infl_indexed() -> bool:
    """True when the live payload index includes infl_forms — the conjugation
    arm only rides along once the collection has been re-ingested with the
    table (Qdrant strict mode 400s an un-indexed filter field). Cached so
    _exact_filter never pays a get_collection round-trip per search: the
    positive answer latches for the process lifetime — the schema is fixed at
    ingest time and ingest completes before the API boots — while anything
    else (a pre-re-ingest collection, a transport error) is re-probed after
    _INFL_PROBE_RETRY_S. Degradation, not a latched outage: the old all-latching
    version turned one dropped packet on the first probe into a conjugation arm
    gone until process restart."""
    global _infl_indexed_cache, _infl_probed_at, _infl_probe_failed
    if _infl_latched():
        return True
    with _infl_probe_lock:  # release guaranteed by the with-block, even on a probe error
        # Double-check under the lock: a thread that waited out the winner's
        # probe must not pay a second round-trip — or, worse, overwrite the
        # winner's latched True with its own failure.
        if _infl_latched():
            return True
        if _infl_indexed_cache is not None and time.monotonic() - _infl_probed_at < _INFL_PROBE_RETRY_S:
            if _infl_probe_failed:
                _request_degraded.set(True)
            return False
        try:
            schema = qdrant_client().get_collection(COLLECTION).payload_schema or {}
            _infl_indexed_cache = "infl_forms" in schema
            _infl_probe_failed = False
        except Exception:
            _infl_indexed_cache = False  # degrade now, retry after the TTL
            _infl_probe_failed = True
            _request_degraded.set(True)
        _infl_probed_at = time.monotonic()
        return bool(_infl_indexed_cache)


def _exact_filter(query: str) -> Filter:
    # kanji_form/reading match Japanese input verbatim; kanji_forms/readings
    # hold every variant form so alternates (斑馬, シマウマ) hit too;
    # infl_forms holds the entry's inflected forms (exact-match fires only
    # after the re-ingest that ships the conjugation table);
    # gloss_keys expects the same normalisation used at index time
    # (lowercased, parens stripped).
    should: list[Condition] = [
        FieldCondition(key="kanji_form", match=MatchValue(value=query)),
        FieldCondition(key="reading", match=MatchValue(value=query)),
        FieldCondition(key="kanji_forms", match=MatchValue(value=query)),
        FieldCondition(key="readings", match=MatchValue(value=query)),
        FieldCondition(key="gloss_keys", match=MatchValue(value=gloss_key(query))),
    ]
    if _infl_indexed():
        should.append(FieldCondition(key="infl_forms", match=MatchValue(value=query)))
    return Filter(should=should)


def _head_filter(query: str) -> Filter:
    """Matches entries whose *first* gloss (of the first sense) is the query —
    the headline translation, as opposed to any gloss of that sense."""
    return Filter(should=[
        FieldCondition(key="head_gloss_keys", match=MatchValue(value=gloss_key(query))),
    ])


def _primary_filter(query: str) -> Filter:
    """Matches only entries whose *first sense* means the query — Japanese
    input matches verbatim as before (a headword is its own primary sense)."""
    return Filter(should=[
        FieldCondition(key="kanji_form", match=MatchValue(value=query)),
        FieldCondition(key="reading", match=MatchValue(value=query)),
        FieldCondition(key="kanji_forms", match=MatchValue(value=query)),
        FieldCondition(key="readings", match=MatchValue(value=query)),
        FieldCondition(key="primary_gloss_keys", match=MatchValue(value=gloss_key(query))),
    ])


def _canonical_terms(query: str) -> list[MultExpression]:
    """The formula terms of the canonical rule — CANONICAL_BOOST x wf_score x
    first-sense-match x commonness (see CANONICAL_BOOST). One helper both
    routes use so the en_word and ja layers can't drift."""
    return [MultExpression(mult=[
        CANONICAL_BOOST, "wf_score", _primary_filter(query), "commonness",
    ])]




def _sparse(vec: SparseEmbedding | Document) -> SparseVector | Document:
    if isinstance(vec, Document):
        return vec
    return SparseVector(indices=vec.indices.tolist(), values=vec.values.tolist())


def _sparse_of(vectors: QueryVectors) -> SparseEmbedding | Document:
    """The sparse component of embed_query's result, for the search arms that
    always request the sparse model. `None` comes back only when a caller
    passed sparse=False — a plan bug, not a runtime state — so this raises
    instead of feeding None into a Qdrant query."""
    if vectors[1] is not None:
        return vectors[1]
    raise RuntimeError("search arm ran with the sparse embedding disabled")


def _pool(num_results: int) -> int:
    return max(PREFETCH_MIN, num_results * PREFETCH_FACTOR)


# ── Retrieval arms ───────────────────────────────────────────────────────────

def vector_search(query: str, num_results: int = 5, *, vectors=None) -> list[dict]:
    """Dense cosine search only."""
    dense, _ = vectors or embed_query(query, sparse=False)
    hits = qdrant_client().query_points(COLLECTION, query=dense, using=DENSE_VECTOR, limit=num_results).points
    return [_hit_to_dict(h) for h in hits]


def text_search(query: str, num_results: int = 5, *, vectors=None) -> list[dict]:
    """Sparse BM25 search only."""
    vectors = vectors or embed_query(query, dense=False)
    hits = qdrant_client().query_points(
        COLLECTION, query=_sparse(_sparse_of(vectors)), using=SPARSE_VECTOR, limit=num_results
    ).points
    return [_hit_to_dict(h) for h in hits]


def hybrid_search(query: str, num_results: int = 5, *, vectors=None) -> list[dict]:
    """Dense + BM25 + exact-match arms fused with RRF inside Qdrant."""
    vectors = vectors or embed_query(query)
    pool = _pool(num_results)
    dense, _ = vectors
    sparse_vec = _sparse(_sparse_of(vectors))
    hits = qdrant_client().query_points(
        COLLECTION,
        prefetch=[
            Prefetch(query=dense, using=DENSE_VECTOR, limit=pool),
            Prefetch(query=sparse_vec, using=SPARSE_VECTOR, limit=pool),
            Prefetch(query=dense, using=DENSE_VECTOR, filter=_exact_filter(query), limit=pool),
        ],
        query=FusionQuery(fusion=Fusion.RRF),
        limit=num_results,
    ).points
    return [_hit_to_dict(h) for h in hits]


# ── Query routing (mode="auto") ──────────────────────────────────────────────

def route_query(query: str) -> str:
    """ja | en_word | en_sentence — which retrieval plan fits this query."""
    if is_japanese(query) or _latin_alias(query):
        return "ja"
    # ≤3 tokens covers gloss-style queries ("to eat", "to be late",
    # "thank you", "train station"); real descriptions run longer.
    return "en_word" if len(query.split()) <= 3 else "en_sentence"


def _rrf(prefetches: list[Prefetch], weights: list[float], limit: int,
         k: int | None = None) -> dict[str, Any]:
    return {"prefetch": prefetches,
            "query": RrfQuery(rrf=Rrf(weights=weights, k=k)), "limit": limit}


def _auto_search(query: str, num_results: int, *, vectors, route: str) -> list[dict]:
    dense, _ = vectors
    sparse_vec = _sparse(_sparse_of(vectors))
    pool = _pool(num_results)

    if route == "ja":
        # Dense embeddings are English-tuned (they score ~0 MRR on kana in
        # eval/retrieval_eval.md), so Japanese input goes BM25 + exact-match
        # only. The exact arm is weighted higher so a headword/reading hit
        # always outranks a merely-similar BM25 result — and the same formula
        # layer the en_word route uses ranks the fused pool, because bare RRF
        # is frequency-blind: a kana query that two entries share (じてんしゃ
        # → 自転車 and 次点者) came back rare-word-first.
        params: dict[str, Any] = {
            "prefetch": Prefetch(**_rrf(
                [
                    Prefetch(query=sparse_vec, using=SPARSE_VECTOR, limit=pool),
                    # The exact arm can't ride the query's own sparse vector: a
                    # conjugated input (走った) tokenizes into a word form no
                    # document contains (docs hold the 走る/はしる stems), so
                    # its BM25 score is 0 everywhere and the arm emits nothing
                    # — RRF fuses [empty + empty] and the formula factor never
                    # sees the match (count() proves the filter matches). An
                    # order-by prefetch ranks the exact-match subset WITHOUT a
                    # vector, so the arm always carries its filter's points.
                    Prefetch(query=OrderByQuery(order_by=OrderBy(key="commonness")),
                             filter=_exact_filter(query), limit=pool),
                ],
                weights=[1.0, 2.0],
                limit=pool,
            )),
            "query": FormulaQuery(
                defaults={"wf_score": 0.0},
                formula=SumExpression(sum=[
                    "$score",
                    MultExpression(mult=[COMMON_BOOST, "commonness"]),
                    *_canonical_terms(query),
                ]),
            ),
            "limit": num_results,
        }
    elif route == "en_sentence":
        # No exact arm — a sentence can't equal a headword or a gloss key.
        # Dense carries semantics, so it gets double weight.
        params = _rrf(
            [
                Prefetch(query=dense, using=DENSE_VECTOR, limit=pool),
                Prefetch(query=sparse_vec, using=SPARSE_VECTOR, limit=pool),
            ],
            weights=[2.0, 1.0],
            limit=num_results,
        )
    else:  # en_word
        # Full hybrid fused with RRF, then a formula query layers three priors
        # on the fused score: +EXACT_BONUS when the query equals a headword,
        # reading or normalised gloss; the canonical rule
        # (CANONICAL_BOOST x wf_score x commonness-gate when the query is the
        # entry's *first-sense* gloss); and HEAD_BONUS x wf_score when it is
        # the entry's *first* gloss — the headline translation, which is what
        # separates 出る ("to leave" is gloss 1) from 行く (gloss 4) and 問う
        # ("to ask" is gloss 1) from 頼む (gloss 3).
        # Both exact-match arms (sparse and dense, filtered on gloss_keys)
        # make sure exact matches reach the fused pool: a diluted headword like 犬
        # (14 glosses spread its dense vector, cos("dog", doc) ≈ 0.39) sits at
        # deep single-arm ranks that an unweighted RRF truncates out of the
        # pool before the formula's canonical factor can ever lift it — the
        # unweighted fusion is what lost 犬 for "dog" in the 0.8.0 eval run.
        # The canonical prior is what puts 犬 above ワン子 once both are in the
        # pool. (Nested prefetch → RRF → formula is the documented pattern; a
        # main query can't be both fusion+formula.)
        exact = _exact_filter(query)
        params: dict[str, Any] = {
            "prefetch": Prefetch(
                prefetch=[
                    Prefetch(query=dense, using=DENSE_VECTOR, limit=pool),
                    Prefetch(query=sparse_vec, using=SPARSE_VECTOR, limit=pool),
                    Prefetch(query=sparse_vec, using=SPARSE_VECTOR, filter=exact, limit=pool),
                    Prefetch(query=dense, using=DENSE_VECTOR, filter=exact, limit=pool),
                ],
                query=RrfQuery(rrf=Rrf()),  # all four arms equally weighted —
                # the formula's priors do the discriminating, so the weights
                # only decide which arm reaches the pool first; every shape
                # measured (1.05/1/2.5/2, 1/1/2/2, 1/1/1.5/1.5, all-equal,
                # asymmetric exact arms) scored the same 149/154/156.
                limit=pool * FUSION_FACTOR,
            ),
            "query": FormulaQuery(
                defaults={"wf_score": 0.0},
                formula=SumExpression(sum=[
                    "$score",
                    MultExpression(mult=[EXACT_BONUS, exact]),
                    MultExpression(mult=[COMMON_BOOST, "commonness"]),
                    MultExpression(mult=[HEAD_BONUS, "wf_score", _head_filter(query)]),
                    *_canonical_terms(query),
                ]),
            ),
            "limit": num_results,
        }

    hits = qdrant_client().query_points(COLLECTION, **params).points
    results = [_hit_to_dict(h) for h in hits]
    # "走った is an inflected form of 走る" — when the query itself equals one
    # of the entry's inflected surfaces, name the row so the card can say so.
    # Verified against both spellings only when they differ.
    for r in results:
        for row in r.get("inflected_forms") or ():
            if row.get("surface") == query or row.get("kana") == query:
                r["inflection"] = row["form"]
                break
    return results


_SEARCHERS = {"hybrid": hybrid_search, "vector": vector_search, "text": text_search}


_HALFWIDTH_KANA = re.compile("[\uff61-\uff9f]+")


# ── Public entry point ───────────────────────────────────────────────────────

def search(
    query: str,
    num_results: int = 5,
    mode: str = "auto",
    *,
    rewrite_mode: str | None = None,
    transliterate: bool = False,
) -> SearchResponse:
    """Full pipeline: rewrite → route (auto) → retrieve.

    Results are cached per-process: the same (query, settings) pair — whether
    repeated by one user or first asked by another — is served without
    re-embedding or re-querying. Queries are normalised (whitespace, plus case unless romaji transliteration is on)
    before keying so superficial variants share an entry. The cache is safe
    because the collection is static between ingest runs (which restart the
    process).

    Over-long queries are rejected before any model or DB call — the response
    carries empty results and meta["too_long"], so callers can show a warning
    rather than a misleading "nothing found". Validation and those rejections
    happen *before* the cache so a pasted paragraph or a bad mode never takes
    a slot from a real result.

    `latency_ms` is always this call's wall time: a cache hit is re-stamped
    (and flagged meta["cached"]) instead of replaying the original
    computation's timing into the monitoring DB.
    """
    if mode not in _SEARCHERS and mode != "auto":
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    t0 = time.perf_counter()
    original = query.strip()
    # Half-width katakana (ﾈｺ) is Japanese too. Only that block is folded: full NFKC
    # would also rewrite the full-width spellings headwords use (Ｔシャツ).
    normalized = _HALFWIDTH_KANA.sub(lambda m: unicodedata.normalize("NFKC", m[0]), " ".join(query.split()))
    # Romaji transliteration reads case (HOTERU → katakana ホテル), so only the
    # plain path folds case into the cache key.
    headword = _latin_alias(normalized)
    if headword:
        normalized = headword
    elif not transliterate:
        normalized = normalized.lower()
    too_long = None
    if len(normalized) > MAX_QUERY_CHARS:
        too_long = MAX_QUERY_CHARS
    # A Japanese query longer than the segmentation ceiling is a sentence, not
    # a lookup. Rewriting never changes Japanese input beyond normalise(), so
    # the post-rewrite length is known here.
    elif is_japanese(normalized) and len(normalise(normalized)) > MAX_JA_QUERY_CHARS:
        too_long = MAX_JA_QUERY_CHARS
    if too_long:
        return SearchResponse(results=(), rewrite=Rewrite(original, normalized, "none"), mode=mode,
                              latency_ms=_ms_since(t0), meta=MappingProxyType({"too_long": too_long}))

    # None and the configured default are the same setting — resolve before
    # keying so they share one cache entry.
    resp, computed_at = _search_cached(
        normalized, num_results, mode, (rewrite_mode or QUERY_REWRITE).lower(), transliterate,
    )
    if computed_at < t0:  # served from cache: computed before this call began
        resp = replace(resp, latency_ms=_ms_since(t0), meta=MappingProxyType({**resp.meta, "cached": True}))
    # The cache is keyed on the normalised query, so response.rewrite's
    # `original` comes back normalised (lowercase, collapsed whitespace);
    # surface the user's exact input instead. `query` — the rewritten value —
    # is unchanged: that is what the pipeline actually searched.
    if resp.rewrite.original != original:
        resp = replace(resp, rewrite=replace(resp.rewrite, original=original))
    return resp


def _ms_since(t: float) -> int:
    return int((time.perf_counter() - t) * 1000)


@_cache_unless_degraded(maxsize=512)
def _search_cached(
    query: str,
    num_results: int,
    mode: str,
    rewrite_mode: str,
    transliterate: bool = False,
) -> tuple[SearchResponse, float]:
    """Returns (response, perf_counter at completion) — the timestamp lets
    `search` tell a cache hit from a fresh computation without touching
    `cache_info()`, which isn't attributable per call across threads."""
    t0 = time.perf_counter()
    if transliterate and (kana := transliterate_query(query)) != query:
        rw = Rewrite(query, normalise(kana), "transliterate")
    elif _latin_alias(query):
        rw = Rewrite(query, query, "none")  # rewriting would lowercase the headword
    else:
        rw = rewrite_query(query.lower(), rewrite_mode)
    # Digit-typed counter ('25日') never text-matches its kanji-spelled
    # headword ('二十五日') — swap in the spelling so the real entry answers.
    if alias := _counter_alias(rw.query):
        rw = replace(rw, query=alias, method="counter")
    # A cached/invalid search needs no database permit, and rewriting can
    # wait on an LLM independently of the Qdrant budget.
    return _retrieve_rewritten(rw, num_results, mode, t0, time.perf_counter())


@qdrant_limited
def _retrieve_rewritten(
    rw: Rewrite, num_results: int, mode: str, t0: float, t1: float,
) -> tuple[SearchResponse, float]:
    _request_degraded.set(False)  # filters below set it when they degrade
    # The LLM pivot puts Japanese headwords first. Try them in rank order,
    # falling back to the English gloss only when every pivot search is empty
    # (e.g. the model invented a word outside the dictionary). Explicit
    # `vector`/`text`/`hybrid` modes keep their original single-query path;
    # the pivot is part of the auto router's contract.
    pivot = rw.japanese if mode == "auto" else ()
    candidates = tuple(dict.fromkeys((*pivot, rw.query))) if pivot else (rw.query,)
    kana_alias = _hiragana_alias(rw.query) if mode == "auto" and not rw.changed else None
    if kana_alias:
        candidates = (rw.query, kana_alias)
    retrieval_query = rw.query
    route = ""  # "" = no route (explicit vector/text/hybrid modes); meta omits it
    vectors = None
    results: list[dict] = []
    original_results: list[dict] = []
    embed_s = retrieve_s = 0.0
    for candidate in candidates:
        retrieval_query = candidate
        route = route_query(candidate) if mode == "auto" else ""
        # Only embed with the model(s) the plan will read: the Japanese route
        # and explicit `text` mode never read the dense vector (English-tuned,
        # ~useless on kana), explicit `vector` mode never reads the sparse one.
        t_embed = time.perf_counter()
        vectors = embed_query(
            candidate, dense=route != "ja" and mode != "text", sparse=mode != "vector"
        )
        embed_s += time.perf_counter() - t_embed

        t_retrieve = time.perf_counter()
        if mode == "auto":
            results = _auto_search(candidate, num_results, vectors=vectors, route=route)
        else:
            results = _SEARCHERS[mode](candidate, num_results, vectors=vectors)
        retrieve_s += time.perf_counter() - t_retrieve
        if kana_alias:
            exact = any(candidate in entry_forms(r) or r.get("inflection") for r in results)
            if candidate != kana_alias:
                # The trie does not contain inflected surfaces. Check the live
                # results before letting the katakana spelling take precedence.
                if exact:
                    break
                original_results = results
                continue
            if exact:
                rw = replace(rw, query=kana_alias, method="kana")
            else:
                # A stale trie can know a word the live collection doesn't.
                retrieval_query, results = rw.query, original_results
            break
        if results:
            break
    t2 = t1 + embed_s
    t3 = t2 + retrieve_s

    degraded = False
    meta: dict[str, object] = {
        "rewrite_ms": int((t1 - t0) * 1000),
        "embed_ms": int((t2 - t1) * 1000),
        "retrieve_ms": int((t3 - t2) * 1000),
    }
    if route:
        meta["route"] = route
        # A Japanese query with no exact headword hit may be a compound
        # expression — decompose it so the UI can show the parts. Mixed
        # queries that merely *contain* Japanese ("JavaScript不要の…") route
        # en_* but still deserve the breakdown.
        if (route == "ja" or contains_japanese(retrieval_query)) and not any(
                retrieval_query in entry_forms(r) for r in results):
            t4 = time.perf_counter()
            try:
                if segments := segment_japanese(retrieval_query):
                    meta["segments"] = tuple(segments)
                    if not results:
                        # Compound query with no single entry — surface the
                        # segment entries as the results themselves so the UI
                        # and API consumers get the decomposed words directly.
                        # An inflected segment carries `_stem` (its committed
                        # dictionary stem — 走った → 走る): the card then shows
                        # the ROOT entry, which JMdict actually indexes,
                        # instead of a pseudo-entry for the conjuncted surface
                        # (is_common-less, no examples, reading glued from
                        # morphemes). The segment chip keeps the surface; the
                        # conjugation detail lives in its tooltip options.
                        results = [
                            {
                                "id": None,
                                # `_stem`: the root's committed dictionary
                                # entry replaces the surface fields.
                                **(
                                    {
                                        "kanji_form": s["_stem"]["kanji_form"],
                                        "reading": s["_stem"]["reading"],
                                        "meanings": s["_stem"]["meanings"],
                                        "is_common": bool(s["_stem"].get("is_common")),
                                    }
                                    if s.get("_stem")
                                    else {
                                        "kanji_form": s["kanji_form"],
                                        "reading": s["reading"],
                                        "meanings": s["meanings"],
                                        "is_common": False,
                                    }
                                ),
                                "example_sentences": [],
                                "text": s["text"],
                                "score": 0.0,
                            }
                            for s in segments[:num_results]
                        ]
            except Exception as exc:
                log.warning("segmentation failed: %s", type(exc).__name__)
                degraded = True
            # Segmentation runs after t3 — without its own timer its whole cost
            # (Sudachi dict load on the cold path) hides inside latency_ms.
            meta["segment_ms"] = int((time.perf_counter() - t4) * 1000)

    latency_ms = _ms_since(t0)
    log.info(
        "search %s%s: rewrite=%dms embed=%dms retrieve=%dms%s total=%dms",
        mode, f"/{route}" if route else "",
        meta["rewrite_ms"], meta["embed_ms"], meta["retrieve_ms"],
        f" segment={meta['segment_ms']}ms" if "segment_ms" in meta else "",
        latency_ms,
    )
    resp = SearchResponse(results=tuple(results), rewrite=rw, mode=mode,
                          latency_ms=latency_ms, meta=MappingProxyType(meta),
                          degraded=degraded or _request_degraded.get() or rw.failed)
    return resp, time.perf_counter()
