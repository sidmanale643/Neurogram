"""Behavior-compatible BM25, vector, and hybrid memory retrieval.

This module is deliberately small: adapters own persistence and embeddings,
while this service owns strategy selection, rank fusion, loading canonical
memories, and the post-retrieval Fade ordering.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, Protocol

RRF_K = 60
SearchStrategy = Literal["hybrid", "vector", "bm25"]


class MemorySearchRepository(Protocol):
    def get_memory(
        self, memory_id: str, *, owner_hash: str | None = None
    ) -> dict[str, Any] | None: ...

    def search_fts(
        self, query: str, *, limit: int = 20, owner_hash: str | None = None
    ) -> list[dict[str, Any]]: ...


class VectorSearchStore(Protocol):
    def search_memories(
        self,
        query: str,
        *,
        limit: int = 10,
        score_threshold: float | None = None,
        owner_hash: str | None = None,
    ) -> list[dict[str, object]]: ...


class FadeRanker(Protocol):
    def rank_search_hits(
        self,
        hits: Sequence[Mapping[str, Any]],
        *,
        limit: int | None = None,
        reinforce: bool = True,
    ) -> list[dict[str, Any]]: ...


def build_fts_query(query: object) -> str:
    """Mirror Node's exact FTS5 query construction.

    Each whitespace-separated token is a quoted phrase, embedded quotes are
    escaped by doubling, and tokens are OR-ed.  This is intentionally not a
    prefix query and must remain in lockstep with ``src/db.js``.
    """
    terms = str(query).strip().split()
    return " OR ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)


def _hit_id(hit: Mapping[str, object]) -> str | None:
    value = hit.get("id", hit.get("memory_id"))
    return value if isinstance(value, str) else None


def _score(hit: Mapping[str, object]) -> float:
    value = hit.get("score", hit.get("rank", 0.0))
    return float(value) if isinstance(value, (int, float)) else 0.0


def _ids_and_scores(hits: Sequence[Mapping[str, object]]) -> list[dict[str, Any]]:
    return [
        {"id": memory_id, "score": _score(hit)}
        for hit in hits
        if (memory_id := _hit_id(hit)) is not None
    ]


def bm25_only_search(
    query: str,
    *,
    limit: int,
    score_threshold: float | None,
    search_memories_fts: Callable[[str, int], Sequence[Mapping[str, object]]] | None,
) -> list[dict[str, Any]]:
    """Preserve Node's raw-BM25 and threshold behavior exactly."""
    raw_hits = search_memories_fts(query, limit) if search_memories_fts else []
    hits = _ids_and_scores(raw_hits)
    # JavaScript uses ``if (!scoreThreshold)``.  In particular, 0 disables
    # filtering and negative values remain truthy.
    if not score_threshold:
        return hits
    max_score = max((hit["score"] for hit in hits), default=0.0)
    if max_score == 0:
        return hits
    return [
        hit
        for hit in hits
        if abs(hit["score"] / max_score) >= abs(score_threshold)
    ]


def fuse_with_rrf(
    vector_results: Sequence[Mapping[str, object]],
    bm25_results: Sequence[Mapping[str, object]],
    limit: int,
) -> list[dict[str, Any]]:
    """Fuse ranked inputs using JavaScript's 1-indexed RRF with K=60."""
    scores: dict[str, float] = {}
    for results in (vector_results, bm25_results):
        for rank, hit in enumerate(results):
            memory_id = _hit_id(hit)
            if memory_id is not None:
                scores[memory_id] = scores.get(memory_id, 0.0) + 1 / (RRF_K + rank + 1)
    # Python's sort is stable, matching the insertion-order tie behavior of
    # the JavaScript Map plus Array.sort implementation.
    return [
        {"id": memory_id, "score": score}
        for memory_id, score in sorted(scores.items(), key=lambda entry: entry[1], reverse=True)[:limit]
    ]


def hybrid_search_memories(
    query: str,
    *,
    limit: int = 10,
    strategy: SearchStrategy = "hybrid",
    score_threshold: float | None = None,
    search_memory_vectors: Callable[[str, int, float | None], Sequence[Mapping[str, object]]] | None = None,
    search_memories_fts: Callable[[str, int], Sequence[Mapping[str, object]]] | None = None,
) -> list[dict[str, Any]]:
    """Port the ranked-hit portion of Node's ``hybridSearchMemories``.

    It intentionally returns only IDs and ranking scores.  ``RetrievalService``
    is responsible for owner-scoped canonical loading and Fade ranking.
    """
    if strategy not in {"hybrid", "vector", "bm25"}:
        raise ValueError("strategy must be one of: hybrid, vector, bm25")
    if limit < 0:
        raise ValueError("Search limit cannot be negative")
    if strategy == "bm25":
        return bm25_only_search(
            query,
            limit=limit,
            score_threshold=score_threshold,
            search_memories_fts=search_memories_fts,
        )

    expanded_limit = max(limit * 3, 30)
    try:
        vector_hits = (
            search_memory_vectors(query, expanded_limit, score_threshold)
            if search_memory_vectors
            else []
        )
    except Exception:
        vector_hits = []
    if strategy == "vector":
        return _ids_and_scores(vector_hits)
    try:
        bm25_hits = search_memories_fts(query, expanded_limit) if search_memories_fts else []
    except Exception:
        bm25_hits = []
    return fuse_with_rrf(vector_hits, bm25_hits, limit)


class RetrievalService:
    """Retrieve canonical, owner-scoped memories through any search strategy."""

    def __init__(
        self,
        repository: MemorySearchRepository,
        vector_store: VectorSearchStore | None = None,
        *,
        fade_memory_service: FadeRanker | None = None,
    ) -> None:
        self.repository = repository
        self.vector_store = vector_store
        self.fade_memory_service = fade_memory_service

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        score_threshold: float | None = None,
        strategy: SearchStrategy = "hybrid",
        owner_hash: str | None = None,
        reinforce: bool = True,
    ) -> list[dict[str, Any]]:
        def fts(value: str, requested_limit: int) -> Sequence[Mapping[str, object]]:
            return self.repository.search_fts(
                value, limit=requested_limit, owner_hash=owner_hash
            )
        def vectors(
            value: str, requested_limit: int, threshold: float | None
        ) -> Sequence[Mapping[str, object]]:
            if self.vector_store is None:
                return []
            return self.vector_store.search_memories(
                value,
                limit=requested_limit,
                score_threshold=threshold,
                owner_hash=owner_hash,
            )

        ranked = hybrid_search_memories(
            query,
            limit=limit,
            strategy=strategy,
            score_threshold=score_threshold,
            search_memory_vectors=vectors,
            search_memories_fts=fts,
        )

        # FTS/vector indexes are not canonical.  Reload the current rows so
        # deleted/pruned/stale index entries cannot leak into results and owner
        # filtering is enforced on the source of truth as well.
        loaded = [
            {**memory, "score": hit["score"]}
            for hit in ranked
            if (memory := self.repository.get_memory(hit["id"], owner_hash=owner_hash)) is not None
            and memory.get("lifecycle_status", "active") == "active"
        ]
        if self.fade_memory_service is None:
            return loaded[:limit]
        return self.fade_memory_service.rank_search_hits(
            loaded, limit=limit, reinforce=reinforce
        )


__all__ = [
    "RRF_K",
    "RetrievalService",
    "SearchStrategy",
    "bm25_only_search",
    "build_fts_query",
    "fuse_with_rrf",
    "hybrid_search_memories",
]
