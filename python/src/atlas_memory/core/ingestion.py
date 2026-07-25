"""Durable source ingestion, matching, and work scheduling.

This mirrors ``src/ingestion-service.js``. Expensive extraction and matching
happen before the transaction; memory writes, source links, and source status
are committed together so a completed source is immediately readable.
"""
from __future__ import annotations

import inspect
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from ..models.schemas import COGNITIVE_ANNOTATION_SCHEMA_VERSION, SEMANTIC_EXTRACTION_SCHEMA_VERSION
from .extraction import decide_memory_write, extract_atomic_memories

DEFAULT_METADATA = {"confidence": .6, "tags": []}
EXTRACTION_CONTEXT_LIMIT, EXTRACTION_CONTEXT_THRESHOLD = 5, .7

async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    value = fn(*args, **kwargs)
    return await value if inspect.isawaitable(value) else value

def _date(value: str | None) -> str:
    return value or datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

async def retrieve_extraction_context(text: str, dependencies: Any, owner_hash: str | None) -> dict[str, Any]:
    hits = await _call(dependencies.search_memory_vectors, text, limit=EXTRACTION_CONTEXT_LIMIT)
    entities: list[dict[str, Any]] = []
    for hit in hits[:EXTRACTION_CONTEXT_LIMIT]:
        if float(hit.get("score", 0)) < EXTRACTION_CONTEXT_THRESHOLD: continue
        memory = await _call(dependencies.get_memory, hit["id"])
        if owner_hash and (not memory or memory.get("owner_hash") != owner_hash): continue
        for entity in await _call(dependencies.get_entities_for_memory, hit["id"]):
            entities.append({"canonicalName": entity.get("canonical_name") or entity.get("canonicalName"), "aliases": [entity["mention"]] if entity.get("mention") else [], "kind": entity.get("kind")})
    unique: dict[str, dict[str, Any]] = {}
    for entity in entities:
        if not entity["canonicalName"] or not entity["kind"]: continue
        key = f"{entity['kind']}:{entity['canonicalName'].lower()}"
        if key in unique: unique[key]["aliases"] = list(dict.fromkeys(unique[key]["aliases"] + entity["aliases"]))
        else: unique[key] = entity
    return {"entities": list(unique.values())}

class IngestionService:
    """Dependency-injected core ingestion service.

    Required dependency names intentionally match the JavaScript service in
    snake_case. Stores can expose sync or async methods.
    """
    def __init__(self, dependencies: Any) -> None:
        required = ("create_source", "update_source_status", "store_memory", "update_memory_graph", "get_memory", "link_source_memory", "enqueue_annotation_job", "enqueue_vector_index_job", "transaction", "search_memory_vectors", "get_entities_for_memory")
        missing = [name for name in required if not callable(getattr(dependencies, name, None))]
        if missing: raise ValueError(f"Ingestion service is missing required dependency: {missing[0]}")
        self.d = dependencies

    async def ingest(self, *, text: str, ingestion_date: str | None = None, source: str = "ui", metadata: Mapping[str, Any] | None = None, source_id: str | None = None, memory_id: str | None = None) -> dict[str, Any]:
        source_id, metadata, ingestion_date = source_id or str(uuid4()), dict(metadata or {}), _date(ingestion_date)
        existing = await _call(getattr(self.d, "get_source", lambda _: None), source_id)
        if existing:
            if existing["text"] != text: raise ValueError(f"Source {source_id} already exists with different text")
            if existing["extraction_status"] == "completed": return await self._completed(existing)
        else: await _call(self.d.create_source, source_id, text, source, ingestion_date, metadata)
        return await self._process(source_id, text, ingestion_date, source, metadata, memory_id=memory_id)

    async def enqueue(self, *, text: str, ingestion_date: str | None = None, source: str = "ui", metadata: Mapping[str, Any] | None = None, source_id: str | None = None) -> dict[str, Any]:
        if not callable(getattr(self.d, "enqueue_ingestion_job", None)): raise ValueError("Ingestion service is missing required dependency: enqueue_ingestion_job")
        source_id, metadata, ingestion_date = source_id or str(uuid4()), dict(metadata or {}), _date(ingestion_date)
        existing = await _call(getattr(self.d, "get_source", lambda _: None), source_id)
        if existing:
            if existing["text"] != text: raise ValueError(f"Source {source_id} already exists with different text")
            if existing["extraction_status"] == "completed": return await self._completed(existing)
        else: await _call(self.d.create_source, source_id, text, source, ingestion_date, metadata)
        await _call(self.d.enqueue_ingestion_job, source_id)
        return {"sourceId": source_id, "status": "queued", "memories": []}

    async def run_ingestion(self, source_id: str, *, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        source = await _call(self.d.get_source, source_id)
        if not source: raise ValueError(f"Source not found: {source_id}")
        return await self._process(source_id, source["text"], source["ingestion_date"], source["source"], {**source.get("metadata_json", {}), **dict(metadata or {})})

    async def reprocess(self, source_id: str, *, metadata: Mapping[str, Any] | None = None) -> dict[str, Any]:
        source = await _call(self.d.get_source, source_id, include_revisions=True)
        if not source: raise ValueError(f"Source not found: {source_id}")
        revision = (source.get("revisions") or [None])[0]
        return await self._process(source_id, (revision or source)["text"], source["ingestion_date"], source["source"], {**source.get("metadata_json", {}), **dict(metadata or {})}, (revision or {}).get("id"))

    async def _process(self, source_id: str, text: str, ingestion_date: str, source: str, metadata: dict[str, Any], source_revision_id: str | None = None, memory_id: str | None = None) -> dict[str, Any]:
        model = getattr(self.d, "model", None) or await _call(getattr(self.d, "get_model", lambda: "unknown"))
        await _call(self.d.update_source_status, source_id, "processing", increment_attempts=True, model=model, schema_version=SEMANTIC_EXTRACTION_SCHEMA_VERSION)
        try:
            try: context = await retrieve_extraction_context(text, self.d, metadata.get("ownerHash"))
            except Exception: context = {"entities": []}
            atoms = await _call(self.d.extract_atomic_memories, text, ingestion_date, context)
            if memory_id is not None and len(atoms["memories"]) != 1:
                raise ValueError("memory_id requires extraction to produce exactly one atomic memory")
            prepared = [await self._prepare(atom, source, ingestion_date, metadata, model, memory_id=memory_id) for atom in atoms["memories"]]
            def persist() -> list[dict[str, Any]]:
                outcomes = [self._persist(item, source_id, source_revision_id, source, ingestion_date, model) for item in prepared]
                self.d.update_source_status(source_id, "completed", model=model, schema_version=SEMANTIC_EXTRACTION_SCHEMA_VERSION)
                return outcomes
            # The supported repository's transaction is synchronous, matching Node.
            with self.d.transaction(): outcomes = persist()
            return {"sourceId": source_id, "status": "completed", "memories": outcomes, **({"reason": "no_durable_memory"} if not outcomes else {})}
        except Exception as error:
            await _call(self.d.update_source_status, source_id, "failed", error=str(error), model=model, schema_version=SEMANTIC_EXTRACTION_SCHEMA_VERSION)
            setattr(error, "source_id", source_id); setattr(error, "code", getattr(error, "code", "INGESTION_FAILED")); raise

    async def _prepare(self, atom: dict[str, Any], source: str, ingestion_date: str, metadata: dict[str, Any], model: str, *, memory_id: str | None = None) -> dict[str, Any]:
        candidates, available = await self._candidates(atom["text"], metadata.get("ownerHash"))
        decision = {"action": "create", "matchedMemoryId": None, "confidence": 1, "reason": "No similar stored memory was found.", "replacementText": ""}
        if candidates:
            try: decision = await _call(self.d.decide_memory_write, {"text": atom["text"], "summary": atom["summary"], **self._metadata(atom, metadata)}, candidates)
            except Exception: decision = {**decision, "confidence": 0, "reason": "Memory matching was inconclusive."}
        elif not available: decision = {**decision, "confidence": 0, "reason": "Memory candidate search was unavailable."}
        if decision["action"] != "create" and (decision["confidence"] < .85 or decision["matchedMemoryId"] not in {c["id"] for c in candidates}): decision = {**decision, "action": "create", "matchedMemoryId": None, "confidence": 0, "reason": "The possible memory match was uncertain.", "replacementText": ""}
        stored = atom; replacement = decision.get("replacementText", "").strip()
        if decision["action"] == "update" and replacement and replacement != atom["text"]:
            replacement_atoms = await _call(self.d.extract_atomic_memories, replacement, ingestion_date, await self._context_or_empty(replacement, metadata.get("ownerHash")))
            if len(replacement_atoms["memories"]) != 1: raise ValueError("Memory update replacement must resolve to exactly one atomic memory")
            stored = replacement_atoms["memories"][0]
        resolved_memory_id = (memory_id or str(uuid4())) if decision["action"] == "create" else decision["matchedMemoryId"]
        return {"atom": stored, "sourceEvidence": atom["evidenceSpans"], "decision": decision, "memoryId": resolved_memory_id, "metadata": self._metadata(stored, metadata)}

    async def _context_or_empty(self, text: str, owner_hash: str | None) -> dict[str, Any]:
        try: return await retrieve_extraction_context(text, self.d, owner_hash)
        except Exception: return {"entities": []}

    async def _candidates(self, text: str, owner_hash: str | None) -> tuple[list[dict[str, Any]], bool]:
        try:
            hits = await _call(self.d.search_memory_vectors, text, limit=50); result = []
            for hit in hits:
                memory = await _call(self.d.get_memory, hit["id"])
                if not memory or owner_hash and memory.get("owner_hash") != owner_hash: continue
                extraction = await _call(getattr(self.d, "get_latest_extraction", lambda _: None), hit["id"])
                result.append({"id": memory["id"], "text": memory["raw_text"], "summary": memory.get("summary"), "type": memory.get("type"), "title": memory.get("title"), "tags": memory.get("tags"), "extraction": extraction.get("extraction_json") if extraction else None})
                if len(result) == 5: break
            return result, True
        except Exception: return [], False

    def _metadata(self, atom: dict[str, Any], metadata: Mapping[str, Any]) -> dict[str, Any]:
        types = sorted(atom.get("types") or [], key=lambda t: (-t["weight"], t["type"])); category = atom.get("category") or metadata.get("type") or {"episodic": "event", "procedural": "learning", "emotional": "observation", "working": "instruction"}.get(types[0]["type"] if types else "", "fact")
        return {**DEFAULT_METADATA, "type": metadata["type"] if metadata.get("forceType") and metadata.get("type") else category, "title": atom.get("summary") or atom["text"][:50], "confidence": atom.get("durability", {}).get("confidence", .6), "tags": metadata.get("tags") if isinstance(metadata.get("tags"), list) else [], **({"ownerHash": metadata["ownerHash"]} if metadata.get("ownerHash") else {})}

    def _persist(self, item: dict[str, Any], source_id: str, revision_id: str | None, source: str, date: str, model: str) -> dict[str, Any]:
        action, atom, decision, memory_id = {"create": "created", "update": "updated"}.get(item["decision"]["action"], "unchanged"), item["atom"], item["decision"], item["memoryId"]
        if action == "unchanged":
            memory = self.d.get_memory(memory_id)
            if not memory: raise ValueError(f"Matched memory not found: {memory_id}")
        elif action == "updated": memory = self.d.update_memory_graph(memory_id=memory_id, raw_text=atom["text"], ingestion_date=date, extraction=atom, model=model, metadata=item["metadata"], schema_version=SEMANTIC_EXTRACTION_SCHEMA_VERSION)["memory"]
        else: memory = self.d.store_memory(memory_id, atom["text"], date, atom, model, source, item["metadata"])
        self.d.link_source_memory(source_id, memory_id, action, item["sourceEvidence"], source_revision_id=revision_id, model=model, schema_version=SEMANTIC_EXTRACTION_SCHEMA_VERSION, confidence=decision["confidence"], reason=decision["reason"])
        # Existing facts are reinforced for every update/unchanged source link;
        # brand-new memories start with the lifecycle defaults set by storage.
        fade = getattr(self.d, "fade_memory_service", None)
        if action != "created" and fade is not None:
            memory = fade.reinforce(memory_id, source_increment=True)
        if action != "unchanged":
            self.d.enqueue_annotation_job(memory_id, source_id=source_id, model=model, schema_version=COGNITIVE_ANNOTATION_SCHEMA_VERSION); self.d.enqueue_vector_index_job(memory_id, source_id=source_id)
        annotation_status = "pending" if action != "unchanged" else self._status("get_annotation_status", memory_id)
        index_status = "pending" if action != "unchanged" else self._status("get_vector_index_status", memory_id)
        return {"action": action, "memory": self.d.serialize_memory(memory) if callable(getattr(self.d, "serialize_memory", None)) else memory, "matchedMemoryId": None if action == "created" else decision["matchedMemoryId"], "confidence": decision["confidence"], "reason": decision["reason"], "evidenceSpans": item["sourceEvidence"], "annotationStatus": annotation_status, "indexStatus": index_status}

    def _status(self, method: str, memory_id: str) -> str:
        value = getattr(self.d, method, lambda _: None)(memory_id)
        return value if value in {"pending", "processing", "completed", "failed"} else "completed"

    async def _completed(self, source: Mapping[str, Any]) -> dict[str, Any]:
        links = await _call(getattr(self.d, "get_source_memory_links", lambda _: []), source["id"]); memories = []
        for link in links:
            memory = await _call(self.d.get_memory, link["memory_id"])
            memories.append({"action": link["action"], "memory": memory, "matchedMemoryId": None if link["action"] == "created" else link["memory_id"], "confidence": link["decision_confidence"], "reason": link["decision_reason"], "evidenceSpans": link["evidence_json"], "annotationStatus": "completed", "indexStatus": "completed"})
        return {"sourceId": source["id"], "status": "completed", "memories": memories}
