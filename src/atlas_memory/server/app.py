"""FastAPI compatibility layer over ``AsyncAtlas``.

HTTP policy belongs here: the independent SDK does not know about request IPs,
quotas, CORS, or browser-shaped error responses.
"""

from __future__ import annotations

import hashlib
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..async_client import AsyncAtlas
from ..core.entities import EntityGraphService

QUOTA_LIMIT = 10


def create_app(atlas: AsyncAtlas | None = None) -> Any:
    """Create a FastAPI application without creating storage at module import."""
    try:
        from fastapi import FastAPI, HTTPException, Request
        from fastapi.middleware.cors import CORSMiddleware
        from fastapi.responses import FileResponse, JSONResponse
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "The FastAPI service is optional. Install it with `uv sync --extra server`."
        ) from exc
    # FastAPI resolves postponed endpoint annotations from module globals.
    globals()["Request"] = Request

    client = atlas or AsyncAtlas()
    owns_client = atlas is None

    @asynccontextmanager
    async def lifespan(_: Any):
        yield
        if owns_client:
            await client.close()

    app = FastAPI(title="Atlas API", version="0.1.0", lifespan=lifespan)
    origins = [item.strip() for item in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:5174").split(",") if item.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        """Keep the existing React client's ``{error: ...}`` error contract."""
        detail = exc.detail
        if isinstance(detail, dict):
            payload = dict(detail)
            payload.setdefault("error", str(detail.get("error") or detail.get("detail") or "Request failed"))
        else:
            payload = {"error": str(detail)}
        return JSONResponse(status_code=exc.status_code, content=payload)

    def owner(request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        address = forwarded or (request.client.host if request.client else "unknown")
        return hashlib.sha256(address.encode()).hexdigest()

    def owned_memory(request: Request, memory_id: str) -> dict[str, Any]:
        memory = client.repository.get_memory(memory_id, owner_hash=owner(request))
        if memory is None:
            raise HTTPException(404, "Memory not found")
        return memory

    def serialize(memory: dict[str, Any]) -> dict[str, Any]:
        result = dict(memory)
        result["entities"] = client.repository.get_entities_for_memory(memory["id"])
        result["relationships"] = client.repository.get_relationships_for_memory(memory["id"])
        result["regions"] = client.repository.get_region_activations(memory["id"]) if hasattr(client.repository, "get_region_activations") else []
        return result

    def owned_memories(request: Request, *, limit: int = 100, offset: int = 0, source: str | None = None) -> list[dict[str, Any]]:
        return client.repository.get_memories(limit=limit, offset=offset, source=source, owner_hash=owner(request))

    @app.get("/api/memory-quota")
    async def memory_quota(request: Request) -> dict[str, Any]:
        used = len(owned_memories(request, limit=QUOTA_LIMIT + 1))
        return {"limit": QUOTA_LIMIT, "used": used, "remaining": max(0, QUOTA_LIMIT - used)}

    @app.post("/api/memories", status_code=201)
    async def create_memory(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        text = str(body.get("text") or "").strip()
        if not text or len(text) > 2000:
            raise HTTPException(400, "text is required and must be 2000 characters or fewer")
        if len(owned_memories(request, limit=QUOTA_LIMIT + 1)) >= QUOTA_LIMIT:
            raise HTTPException(429, {"error": "You have reached the 10-memory limit for this network.", "code": "MEMORY_QUOTA_REACHED"})
        memory = await client.add(text, ingestion_date=body.get("ingestionDate"), source="ui", metadata={"ownerHash": owner(request)})
        return serialize(memory)

    @app.get("/api/memories")
    async def list_memories(request: Request, limit: int = 100, offset: int = 0, source: str | None = None) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100 or offset < 0:
            raise HTTPException(400, "limit must be 1-100 and offset must be non-negative")
        return [serialize(memory) for memory in owned_memories(request, limit=limit, offset=offset, source=source)]

    @app.get("/api/memories/search")
    async def search_memories(request: Request, q: str = "", limit: int = 10, strategy: str = "hybrid", scoreThreshold: float | None = None) -> dict[str, Any]:
        if not q.strip():
            raise HTTPException(400, "q query param required")
        if not 1 <= limit <= 100 or strategy not in {"hybrid", "vector", "bm25"}:
            raise HTTPException(400, "Invalid search parameters")
        hits = await client.search(q, limit=max(limit * 10, 100), strategy=strategy, score_threshold=scoreThreshold)
        scope = owner(request)
        memories = [{**serialize(hit), "rrfScore": hit.get("score")} for hit in hits if hit.get("owner_hash") == scope][:limit]
        return {"query": q, "strategy": strategy, "memories": memories}

    @app.get("/api/memories/{memory_id}")
    async def get_memory(request: Request, memory_id: str) -> dict[str, Any]:
        return serialize(owned_memory(request, memory_id))

    @app.get("/api/memories/{memory_id}/links")
    async def memory_links(request: Request, memory_id: str, limit: int = 5, scoreThreshold: float = .65) -> dict[str, Any]:
        owned_memory(request, memory_id)
        result = await client.related(memory_id, limit=limit, score_threshold=scoreThreshold)
        assert result is not None
        scope = owner(request)
        result["links"] = [link for link in result["links"] if link["memory"].get("owner_hash") == scope]
        return result

    @app.patch("/api/memories/{memory_id}/summary")
    async def update_summary(request: Request, memory_id: str, body: dict[str, Any]) -> dict[str, bool]:
        owned_memory(request, memory_id)
        summary = str(body.get("summary") or "").strip()
        if not summary:
            raise HTTPException(400, "summary is required")
        await client.update(memory_id, summary=summary)
        return {"ok": True}

    @app.delete("/api/memories/{memory_id}")
    async def delete_memory(request: Request, memory_id: str) -> dict[str, bool]:
        owned_memory(request, memory_id)
        await client.delete(memory_id)
        return {"ok": True}

    @app.delete("/api/memories")
    async def delete_all_memories(request: Request) -> dict[str, bool]:
        for memory in owned_memories(request, limit=1_000_000):
            await client.delete(memory["id"])
        return {"ok": True}

    @app.post("/api/memories/maintenance")
    async def maintenance() -> dict[str, int]:
        return await client.maintain()

    @app.get("/api/catalog/memories")
    async def memory_catalog(request: Request, limit: int = 50, offset: int = 0, q: str | None = None) -> dict[str, Any]:
        rows = owned_memories(request, limit=1_000_000)
        if q:
            needle = q.casefold()
            rows = [row for row in rows if needle in " ".join(str(row.get(key) or "") for key in ("title", "summary", "raw_text")).casefold()]
        items = [{**serialize(row), "linked_count": len(client.repository.get_structural_memory_links(row["id"]))} for row in rows]
        return {"items": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}

    @app.get("/api/catalog/entities")
    async def entity_catalog(request: Request, limit: int = 50, offset: int = 0, q: str | None = None) -> dict[str, Any]:
        scope_ids = {memory["id"] for memory in owned_memories(request, limit=1_000_000)}
        entities = []
        for item in client.repository.list_entities():
            if q and q.casefold() not in item["canonical_name"].casefold():
                continue
            memories = [memory for memory in client.repository.get_memories_for_entity(item["id"]) if memory["id"] in scope_ids]
            if not memories:
                continue
            entities.append({**item, "memory_count": len(memories), "relationship_count": len(client.repository.get_relationships_for_entity(item["id"])), "alias_count": len(client.repository.get_entity_aliases(item["id"])), "pending_suggestion_count": len([suggestion for suggestion in client.repository.get_resolution_suggestions_for_entity(item["id"]) if suggestion["status"] == "pending"])})
        return {"items": entities[offset:offset + limit], "total": len(entities), "limit": limit, "offset": offset}

    @app.get("/api/entities/{entity_id}/graph")
    async def entity_graph(request: Request, entity_id: int) -> dict[str, Any]:
        entity = client.repository.get_entity(entity_id)
        memories = [serialize(memory) for memory in client.repository.get_memories_for_entity(entity_id) if memory.get("owner_hash") == owner(request)]
        if entity is None or not memories:
            raise HTTPException(404, "Entity not found")
        return {"entity": entity, "aliases": client.repository.get_entity_aliases(entity_id), "memories": memories, "relationships": client.repository.get_relationships_for_entity(entity_id), "suggestions": client.repository.get_resolution_suggestions_for_entity(entity_id)}

    @app.get("/api/entities/{entity_id}/memories")
    async def entity_memories(request: Request, entity_id: int) -> list[dict[str, Any]]:
        return [serialize(memory) for memory in client.repository.get_memories_for_entity(entity_id) if memory.get("owner_hash") == owner(request)]

    @app.get("/api/entities")
    async def entities(request: Request, q: str) -> list[dict[str, Any]]:
        scope_ids = {memory["id"] for memory in owned_memories(request, limit=1_000_000)}
        return [entity for entity in await client.entities(q) if any(memory["id"] in scope_ids for memory in client.repository.get_memories_for_entity(entity["id"]))]

    @app.delete("/api/entities")
    async def delete_entities() -> dict[str, bool]:
        # Entity rows are derived graph state and are pruned when their last
        # memory disappears; preserve the legacy endpoint's successful shape.
        client.repository.prune_orphan_entities()
        return {"ok": True}

    @app.get("/api/graph")
    async def graph(request: Request) -> dict[str, Any]:
        memories = owned_memories(request, limit=1_000_000)
        nodes = [{"id": memory["id"], "label": memory.get("title") or memory["id"], "type": "memory", "memoryType": memory.get("type")} for memory in memories]
        edges = []
        for memory in memories:
            for entity in client.repository.get_entities_for_memory(memory["id"]):
                entity_id = f"entity:{entity['id']}"
                if not any(node["id"] == entity_id for node in nodes):
                    nodes.append({"id": entity_id, "label": entity["canonical_name"], "type": "entity", "kind": entity["kind"]})
                edges.append({"source": memory["id"], "target": entity_id, "label": "mentions"})
        return {"nodes": nodes, "edges": edges}

    @app.get("/api/entity-resolution/suggestions")
    async def suggestions(status: str = "pending") -> dict[str, Any]:
        if status not in {"pending", "merged", "rejected"}:
            raise HTTPException(400, f"Invalid status: {status}")
        return {"suggestions": client.repository.get_resolution_suggestions(status=status)}

    @app.patch("/api/entity-resolution/suggestions/{suggestion_id}")
    async def resolve_suggestion(suggestion_id: int, body: dict[str, Any]) -> dict[str, Any]:
        try:
            result = EntityGraphService(client.repository).resolve_suggestion(suggestion_id, str(body.get("decision")))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if result is None:
            raise HTTPException(404, "Suggestion not found")
        return result

    @app.post("/api/memory-comparisons")
    async def compare(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        left_id, right_id = str(body.get("leftMemoryId") or ""), str(body.get("rightMemoryId") or "")
        owned_memory(request, left_id)
        owned_memory(request, right_id)
        try:
            return await client.compare(left_id, right_id, regenerate=bool(body.get("regenerate")))
        except RuntimeError as exc:
            raise HTTPException(503, {"error": "Comparison unavailable", "detail": str(exc)}) from exc

    @app.post("/api/extract")
    async def extract(request: Request, body: dict[str, Any]) -> dict[str, Any]:
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "text is required")
        try:
            return await client.extract(text, ingestion_date=body.get("ingestionDate"), owner_hash=owner(request))
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, {"error": str(exc)}) from exc

    @app.get("/api/sources/{source_id}")
    async def source(request: Request, source_id: str) -> dict[str, Any]:
        item = client.repository.get_source(source_id, include_revisions=True)
        if item is None or item.get("metadata_json", {}).get("ownerHash") != owner(request):
            raise HTTPException(404, "Source not found")
        return {**item, "links": client.repository.get_source_memory_links(source_id)}

    @app.post("/api/sources/{source_id}/revisions", status_code=201)
    async def source_revision(request: Request, source_id: str, body: dict[str, Any]) -> dict[str, Any]:
        item = client.repository.get_source(source_id)
        if item is None or item.get("metadata_json", {}).get("ownerHash") != owner(request):
            raise HTTPException(404, "Source not found")
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "text is required")
        revision_id = str(uuid4())
        client.repository.create_source_revision(revision_id, source_id, text, author=body.get("author"), reason=body.get("reason"), metadata=body.get("metadata"))
        return {"id": revision_id, "sourceId": source_id}

    # The SDK has no frontend dependency. When run from this repository (or
    # with ATLAS_WEB_ROOT set), the optional FastAPI adapter serves the static app:
    # Vite's output wins for hashed app assets, then shared public assets and
    # fonts provide the absolute paths used by the brain renderer and theme.
    source_root = next(
        (parent for parent in Path(__file__).resolve().parents if (parent / "public").is_dir()),
        Path.cwd(),
    )
    web_root = Path(os.getenv("ATLAS_WEB_ROOT", source_root)).expanduser()
    app_assets = web_root / "public" / "app" / "assets"
    public_root = web_root / "public"
    spa_index = web_root / "public" / "app" / "index.html"

    def static_file(root: Path, requested: str) -> Path | None:
        candidate = (root / requested).resolve()
        try:
            candidate.relative_to(root.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    @app.get("/assets/{asset_path:path}")
    async def asset(asset_path: str) -> Any:
        for root in (app_assets, public_root / "assets"):
            if candidate := static_file(root, asset_path):
                return FileResponse(candidate)
        raise HTTPException(404, "Asset not found")

    @app.get("/fonts/{font_path:path}")
    async def font(font_path: str) -> Any:
        if candidate := static_file(public_root / "fonts", font_path):
            return FileResponse(candidate)
        raise HTTPException(404, "Font not found")

    @app.get("/")
    @app.get("/{spa_path:path}")
    async def spa(spa_path: str = "") -> Any:
        if spa_index.is_file():
            return FileResponse(spa_index)
        raise HTTPException(404, "Atlas frontend is not built")

    return app


def main() -> None:
    try:
        import uvicorn
    except ModuleNotFoundError as exc:
        raise SystemExit("The FastAPI service is optional. Install it with `uv sync --extra server`.") from exc
    uvicorn.run(create_app(), host="127.0.0.1", port=int(os.getenv("PORT", "3001")))
