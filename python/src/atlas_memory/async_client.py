"""The independent asynchronous Atlas SDK."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from .adapters.sqlite import SQLiteAdapter
from .adapters.llm import AsyncStructuredLLM
from .config import AtlasConfig
from .core.comparison import ComparisonService, build_memory_structural_diff, compare_memories
from .core.cognitive import annotate_memory
from .core.ingestion import retrieve_extraction_context
from .core.ingestion import IngestionService
from .core.lifecycle import FadeConfig, FadeMemoryService
from .core.related import _embedding_text, get_related_memories
from .core.retrieval import RetrievalService
from .models.schemas import LlmSemanticExtractionSchema, MemoryWriteDecisionSchema
from .core.extraction import decide_memory_write, extract_atomic_memories


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AsyncAtlas:
    """A local-first Atlas SDK with no HTTP, Node, or worker requirement.

    Optional vector and LLM adapters can be injected.  The base SDK remains
    immediately useful with its SQLite source of truth and FTS retrieval.
    """

    def __init__(self, config: AtlasConfig | None = None, *, repository: SQLiteAdapter | None = None, vector_store: Any | None = None, llm: Any | None = None) -> None:
        self.config = config or AtlasConfig.from_env()
        self.repository = repository or SQLiteAdapter(self.config)
        self.vector_store, self.llm = vector_store, llm or AsyncStructuredLLM(self.config)
        self.fade_memory_service = FadeMemoryService(self.repository, config=FadeConfig.from_env())
        self.retrieval = RetrievalService(self.repository, vector_store, fade_memory_service=self.fade_memory_service)
        self.comparisons = ComparisonService(self.repository, model=getattr(self.llm, "model", self.config.resolved_llm_model))
        self.ingestion = IngestionService(_IngestionDependencies(self))
        self._closed = False

    def _open(self) -> None:
        if self._closed:
            raise RuntimeError("Atlas is closed")

    async def add(self, text: str, *, ingestion_date: str | None = None, source: str = "ui", metadata: Mapping[str, Any] | None = None, memory_id: str | None = None) -> dict[str, Any]:
        self._open()
        if not str(text or "").strip():
            raise ValueError("Memory text is required")
        persisted_source = source if source in {"ui", "cli", "import"} else "import"
        result = await self.ingestion.ingest(text=str(text).strip(), ingestion_date=ingestion_date or _now(), source=persisted_source, metadata=metadata, memory_id=memory_id)
        if not result["memories"]:
            return result
        memory = result["memories"][0]["memory"]
        await self._maybe_index(memory)
        return memory

    async def extract(self, text: str, *, ingestion_date: str | None = None, owner_hash: str | None = None) -> dict[str, Any]:
        """Extract semantic atoms without writing a source or memory."""
        self._open()
        if not str(text or "").strip():
            raise ValueError("Memory text is required")
        try:
            context = await retrieve_extraction_context(text, self.ingestion.d, owner_hash)
        except Exception:
            context = {"entities": []}
        return await self.ingestion.d.extract_atomic_memories(str(text).strip(), ingestion_date or _now(), context)

    async def annotate(self, memory: Mapping[str, Any], _: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Create a cognitive annotation for the durable worker queue."""
        self._open()
        return await annotate_memory(memory, self.ingestion.d._request)

    async def get(self, memory_id: str) -> dict[str, Any] | None:
        self._open(); return self.repository.get_memory(memory_id)

    async def list(self, *, limit: int = 100, offset: int = 0, source: str | None = None) -> list[dict[str, Any]]:
        self._open(); return self.repository.get_memories(limit=limit, offset=offset, source=source)

    async def search(self, query: str, *, limit: int = 10, strategy: str = "hybrid", score_threshold: float | None = None, reinforce: bool = True) -> list[dict[str, Any]]:
        self._open()
        # Leave hybrid as hybrid when vectors are unavailable.  Node catches
        # the unavailable vector branch and still fuses its empty result with
        # FTS.  Rewriting to ``bm25`` would incorrectly apply score_threshold
        # to keyword hits, which Node's hybrid strategy never does.
        return self.retrieval.search(query, limit=limit, strategy=strategy, score_threshold=score_threshold, reinforce=reinforce)

    async def update(self, memory_id: str, **values: Any) -> dict[str, Any] | None:
        self._open(); memory = self.repository.update_memory(memory_id, **values)
        if memory is not None: await self._maybe_index(memory)
        return memory

    async def delete(self, memory_id: str) -> bool:
        self._open()
        if self.repository.get_memory(memory_id) is None: return False
        self.repository.delete_memory(memory_id)
        if self.vector_store is not None: await _maybe_await(self.vector_store.delete_memory(memory_id))
        return True

    async def delete_all(self) -> int:
        self._open(); memories = self.repository.get_memories(limit=1_000_000); ids = [memory["id"] for memory in memories]
        for memory_id in ids: self.repository.delete_memory(memory_id)
        if self.vector_store is not None: await _maybe_await(self.vector_store.delete_all_memories())
        return len(ids)

    async def related(self, memory_id: str, *, limit: int = 5, score_threshold: float = .65) -> dict[str, Any] | None:
        self._open()
        vectors = None
        if self.vector_store is not None:
            origin = self.repository.get_memory(memory_id)
            if origin is not None:
                query = _embedding_text(origin)
                requested_limit = max(limit * 4, 20)
                try:
                    vector_hits = await _maybe_await(self.vector_store.search_memories(query, limit=requested_limit, score_threshold=score_threshold))
                    vectors = lambda _query, _limit, _threshold: vector_hits
                except Exception as error:
                    def vectors(_query: str, _limit: int, _threshold: float, _error: Exception = error) -> list[dict[str, Any]]:
                        raise _error
        return get_related_memories(memory_id, get_memory=self.repository.get_memory, get_structural_memory_links=self.repository.get_structural_memory_links, search_memory_vectors=vectors, search_memories_fts=lambda query, requested_limit: self.repository.search_fts(query, limit=requested_limit), serialize_memory=self.repository.serialize_memory, limit=limit, score_threshold=score_threshold)

    async def entities(self, query: str) -> list[dict[str, Any]]:
        """Return canonical entities whose name or alias contains ``query``."""
        self._open()
        needle = str(query or "").strip().casefold()
        if not needle:
            return []
        results = []
        for entity in self.repository.list_entities():
            aliases = self.repository.get_entity_aliases(int(entity["id"]))
            values = [entity["canonical_name"], *(alias["alias"] for alias in aliases)]
            if any(needle in str(value).casefold() for value in values):
                results.append({**entity, "aliases": aliases})
        return results

    async def entity_memories(self, entity_id: int) -> list[dict[str, Any]]:
        """Return active memories linked to a canonical entity."""
        self._open()
        return self.repository.get_memories_for_entity(entity_id)

    async def compare(self, left_memory_id: str, right_memory_id: str, *, regenerate: bool = False) -> dict[str, Any]:
        self._open(); left, right = self.repository.get_memory(left_memory_id), self.repository.get_memory(right_memory_id)
        if left is None or right is None: raise ValueError("Memory not found")
        # Node serializes both memories before structural comparison and cache
        # hashing so extraction, graph links, and region activations all take
        # part in the comparison contract.
        serialize = getattr(self.repository, "serialize_memory", None)
        if callable(serialize):
            left, right = serialize(left), serialize(right)
        cached = None if regenerate else self.comparisons.lookup(left, right)
        if cached: return {"left": left, "right": right, "structuralDiff": build_memory_structural_diff(left, right), "analysis": cached["comparison_json"], "generation": {"cached": True, "saved": True, "inputHash": cached["input_hash"], "generatedAt": cached["generated_at"]}}
        if self.llm is None: raise RuntimeError("Comparison requires an LLM adapter")
        analysis = await compare_memories(left, right, self.llm); cache = self.comparisons.save(left, right, analysis)
        return {"left": left, "right": right, "structuralDiff": build_memory_structural_diff(left, right), "analysis": analysis, "generation": {"cached": False, "saved": True, "inputHash": cache["input_hash"], "generatedAt": cache["generated_at"]}}

    async def maintain(self, *, now: str | None = None) -> dict[str, int]:
        self._open(); return self.fade_memory_service.maintain(now=now, delete_memory_vector=None if self.vector_store is None else self.vector_store.delete_memory)

    async def close(self) -> None:
        if self._closed: return
        close = getattr(self.vector_store, "close", None)
        if callable(close): await _maybe_await(close())
        self.repository.close(); self._closed = True

    async def __aenter__(self) -> "AsyncAtlas": return self
    async def __aexit__(self, *_: object) -> None: await self.close()

    async def _maybe_index(self, memory: Mapping[str, Any]) -> None:
        if self.vector_store is not None: await _maybe_await(self.vector_store.index_memory(memory))


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class _IngestionDependencies:
    """Bridge the core ingestion service to an Atlas client's configured adapters."""

    def __init__(self, atlas: AsyncAtlas) -> None:
        self.atlas = atlas
        self.repository = atlas.repository
        self.model = getattr(atlas.llm, "model", atlas.config.resolved_llm_model)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.repository, name)

    async def extract_atomic_memories(self, text: str, ingestion_date: str, context: Mapping[str, Any]) -> dict[str, Any]:
        return await extract_atomic_memories(text, ingestion_date, context, self._request)

    async def decide_memory_write(self, incoming: Mapping[str, Any], candidates: list[Mapping[str, Any]]) -> dict[str, Any]:
        return await decide_memory_write(incoming, candidates, self._request)

    async def search_memory_vectors(self, text: str, *, limit: int = 50) -> list[dict[str, Any]]:
        if self.atlas.vector_store is None:
            raise RuntimeError("Vector search is not configured")
        return await _maybe_await(self.atlas.vector_store.search_memories(text, limit=limit))

    async def _request(self, **kwargs: Any) -> dict[str, Any]:
        schema_name = kwargs["schema_name"]
        response_model = LlmSemanticExtractionSchema if schema_name == "semantic_memory_extraction" else MemoryWriteDecisionSchema
        response = await self.atlas.llm.request(**kwargs, response_model=response_model)
        return response.model_dump() if hasattr(response, "model_dump") else response
