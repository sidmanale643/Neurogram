"""Derive related memories from graph, semantic, and keyword signals."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import math
from typing import Any

ENTITY_SIGNAL_WEIGHTS = {"person": 0.55, "organization": 0.45, "place": 0.4, "concept": 0.3, "object": 0.25}
RELATIONSHIP_SIGNAL_WEIGHT = 0.55
BM25_SIGNAL_WEIGHT = 0.3


def combine_signals(signals: Sequence[float]) -> float:
    remaining = 1.0
    for signal in signals:
        remaining *= 1 - min(max(float(signal or 0), 0), 1)
    return 1 - remaining


def get_related_memories(
    memory_id: str,
    *,
    get_memory: Callable[[str], Mapping[str, Any] | None],
    get_structural_memory_links: Callable[[str], Sequence[Mapping[str, Any]]],
    search_memory_vectors: Callable[[str, int, float], Sequence[Mapping[str, Any]]] | None = None,
    search_memories_fts: Callable[[str, int], Sequence[Mapping[str, Any]]] | None = None,
    serialize_memory: Callable[[Mapping[str, Any]], Any] = dict,
    limit: int = 5,
    score_threshold: float = 0.65,
) -> dict[str, Any] | None:
    """Mirror the Node related-memory response, including availability flags."""
    origin = get_memory(memory_id)
    if not _recallable(origin):
        return None
    expanded_limit = max(limit * 4, 20)
    # Node always attempts semantic retrieval. When no vector adapter is
    # available, that attempt fails and the response reports the semantic
    # signal as unavailable rather than silently presenting an empty result.
    semantic_available, semantic_hits = search_memory_vectors is not None, []
    try:
        if search_memory_vectors:
            semantic_hits = list(search_memory_vectors(_embedding_text(origin), expanded_limit, score_threshold))
    except Exception:
        semantic_available = False
    bm25_available, bm25_hits = True, []
    try:
        if search_memories_fts:
            bm25_hits = list(search_memories_fts(" ".join(str(origin.get(key) or "") for key in ("title", "summary", "raw_text")).strip(), expanded_limit))
    except Exception:
        bm25_available = False

    candidates: dict[str, dict[str, Any]] = {}
    def candidate(candidate_id: object) -> dict[str, Any]:
        key = str(candidate_id)
        return candidates.setdefault(key, {"memory_id": key, "shared_entities": [], "shared_relationships": [], "semantic_similarity": None, "bm25_score": None})

    for link in get_structural_memory_links(memory_id) or []:
        candidate_id = link.get("memory_id", link.get("memoryId", ""))
        if not candidate_id or str(candidate_id) == str(memory_id):
            continue
        item = candidate(candidate_id)
        item["shared_entities"] = _unique_entities(link.get("shared_entities", link.get("sharedEntities", [])))
        item["shared_relationships"] = _unique_relationships(link.get("shared_relationships", link.get("sharedRelationships", [])))
    for hit in semantic_hits:
        candidate_id, score = hit.get("id", ""), hit.get("score")
        if not candidate_id or str(candidate_id) == str(memory_id) or not isinstance(score, (int, float)) or not math.isfinite(score) or score < score_threshold:
            continue
        candidate(candidate_id)["semantic_similarity"] = float(score)
    # Node uses ``Math.max(...scores, 0)`` before taking absolute values for
    # individual normalization. SQLite FTS BM25 ranks are negative, so this
    # intentionally yields a zero keyword signal unless an adapter supplies a
    # positive score. Do not normalize by the largest absolute rank here.
    maximum = max((float(hit.get("score", 0) or 0) for hit in bm25_hits), default=0)
    for hit in bm25_hits:
        candidate_id = hit.get("id", "")
        if candidate_id and str(candidate_id) != str(memory_id):
            candidate(candidate_id)["bm25_score"] = abs(float(hit.get("score", 0) or 0)) / maximum if maximum else 0

    links = []
    for item in candidates.values():
        memory = get_memory(item["memory_id"])
        if not _recallable(memory):
            continue
        signals = [ENTITY_SIGNAL_WEIGHTS.get(entity["kind"], 0.2) for entity in item["shared_entities"]]
        signals += [RELATIONSHIP_SIGNAL_WEIGHT] * len(item["shared_relationships"])
        if item["semantic_similarity"] is not None:
            signals.append(item["semantic_similarity"])
        if item["bm25_score"] is not None:
            signals.append(item["bm25_score"] * BM25_SIGNAL_WEIGHT)
        score = combine_signals(signals)
        if score:
            links.append({"memory": serialize_memory(memory), "score": score, "reasons": _reasons(item), "sharedEntities": item["shared_entities"], "sharedRelationships": item["shared_relationships"], "semanticSimilarity": item["semantic_similarity"], "bm25Score": item["bm25_score"]})
    links.sort(key=lambda link: (-link["score"], str(link["memory"].get("created_at") or ""), str(link["memory"].get("id") or "")), reverse=False)
    # Node sorts newer creation dates first after descending score.
    links.sort(key=lambda link: (-link["score"], -( _timestamp(link["memory"].get("created_at"))), str(link["memory"].get("id") or "")))
    return {"memoryId": str(memory_id), "links": links[:limit], "semanticAvailable": semantic_available, "bm25Available": bm25_available}


def _embedding_text(memory: Mapping[str, Any]) -> str:
    raw_text = str(memory.get("raw_text") or "").strip()
    summary = str(memory.get("summary") or "").strip()
    return f"{raw_text}\n{summary}" if summary and summary != raw_text else raw_text

def _recallable(memory: Mapping[str, Any] | None) -> bool:
    return bool(memory) and memory.get("lifecycle_status", "active") == "active"

def _timestamp(value: object) -> float:
    from datetime import datetime
    try: return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError: return 0

def _unique_entities(values: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for value in values or []:
        entity_id, name, kind = value.get("id", ""), str(value.get("canonical_name", value.get("canonicalName", value.get("name", ""))) or "").strip(), str(value.get("kind", "concept")).strip()
        if name: found.setdefault(f"id:{entity_id}" if entity_id != "" else f"{kind}:{name.lower()}", {**({"id": entity_id} if entity_id != "" else {}), "canonical_name": name, "kind": kind})
    return list(found.values())

def _unique_relationships(values: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for value in values or []:
        source = value.get("source") if isinstance(value.get("source"), Mapping) else {}
        target = value.get("target") if isinstance(value.get("target"), Mapping) else {}
        subject = str(value.get("subject") or value.get("source_name") or source.get("canonical_name") or "").strip()
        predicate = str(value.get("predicate") or "").strip()
        object_ = str(value.get("object") or value.get("target_name") or target.get("canonical_name") or "").strip()
        if subject and predicate and object_: found.setdefault(f"{subject}\0{predicate}\0{object_}".lower(), {"subject": subject, "predicate": predicate, "object": object_})
    return list(found.values())

def _reasons(candidate: Mapping[str, Any]) -> list[str]:
    reasons = [f"Shared {entity['kind']}: {entity['canonical_name']}" for entity in candidate["shared_entities"]]
    reasons += [f"Shared relationship: {item['subject']} {item['predicate']} {item['object']}" for item in candidate["shared_relationships"]]
    if candidate["semantic_similarity"] is not None: reasons.append(f"Semantic similarity {round(candidate['semantic_similarity'] * 100)}%")
    if candidate["bm25_score"] is not None: reasons.append(f"Keyword relevance {round(candidate['bm25_score'] * 100)}%")
    return reasons
