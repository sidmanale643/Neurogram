"""MCP stdio adapter that delegates every operation to :class:`AsyncAtlas`."""

from __future__ import annotations

import logging
import sys
from typing import Any

from ..async_client import AsyncAtlas

LOGGER = logging.getLogger(__name__)


def create_server(atlas: AsyncAtlas | None = None) -> Any:
    """Create an MCP server without constructing storage or models at import time."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "The MCP adapter is optional. Install it with `uv sync --extra mcp`."
        ) from exc

    client = atlas or AsyncAtlas()
    server = FastMCP("Atlas", instructions="Atlas semantic memory tools.")

    @server.tool(title="Add memory", annotations={"readOnlyHint": False})
    async def add_memory(
        text: str,
        type: str | None = None,
        title: str | None = None,
        confidence: float | None = None,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Store durable memory text and return the Atlas memory result."""
        metadata = {
            key: value
            for key, value in {"type": type, "title": title, "confidence": confidence, "tags": tags}.items()
            if value is not None
        }
        return await client.add(text, source="mcp", metadata=metadata)

    @server.tool(title="List memories", annotations={"readOnlyHint": True})
    async def list_memories(limit: int = 20, offset: int = 0) -> dict[str, Any]:
        """List recent memories, newest first."""
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("limit must be 1-100 and offset must be non-negative")
        return {"memories": await client.list(limit=limit, offset=offset)}

    @server.tool(title="Get memory", annotations={"readOnlyHint": True})
    async def get_memory(id: str) -> dict[str, Any]:
        """Fetch one memory by ID."""
        memory = await client.get(id)
        if memory is None:
            raise ValueError(f"Memory not found: {id}")
        return memory

    @server.tool(title="Search memories", annotations={"readOnlyHint": True})
    async def search_memories(
        query: str,
        limit: int = 20,
        score_threshold: float | None = None,
        strategy: str = "hybrid",
    ) -> dict[str, Any]:
        """Search memories using Atlas retrieval."""
        if not query.strip():
            raise ValueError("query is required")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be 1-100")
        if strategy not in {"hybrid", "vector", "bm25"}:
            raise ValueError("strategy must be hybrid, vector, or bm25")
        return {
            "query": query,
            "strategy": strategy,
            "memories": await client.search(query, limit=limit, score_threshold=score_threshold, strategy=strategy),
        }

    @server.tool(title="Get related memories", annotations={"readOnlyHint": True})
    async def get_related_memories(id: str, limit: int = 5, score_threshold: float = 0.65) -> dict[str, Any]:
        """Find memories related through graph, semantic, and keyword signals."""
        if not 1 <= limit <= 20:
            raise ValueError("limit must be 1-20")
        result = await client.related(id, limit=limit, score_threshold=score_threshold)
        if result is None:
            raise ValueError(f"Memory not found: {id}")
        return result

    @server.tool(title="Find entities", annotations={"readOnlyHint": True})
    async def find_entities(query: str) -> dict[str, Any]:
        """Find canonical entities by name or alias."""
        if not query.strip():
            raise ValueError("query is required")
        return {"entities": await client.entities(query)}

    @server.tool(title="Get entity memories", annotations={"readOnlyHint": True})
    async def get_entity_memories(entity_id: int) -> dict[str, Any]:
        """List all active memories linked to an entity."""
        if entity_id <= 0:
            raise ValueError("entity_id must be positive")
        return {"entityId": entity_id, "memories": await client.entity_memories(entity_id)}

    @server.tool(title="Update memory summary", annotations={"readOnlyHint": False, "idempotentHint": True})
    async def update_memory_summary(id: str, summary: str) -> dict[str, Any]:
        """Replace a memory summary without changing its source text."""
        if not summary.strip():
            raise ValueError("summary is required")
        memory = await client.update(id, summary=summary)
        if memory is None:
            raise ValueError(f"Memory not found: {id}")
        return memory

    @server.tool(title="Delete memory", annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True})
    async def delete_memory(id: str) -> dict[str, Any]:
        """Permanently delete one memory."""
        if not await client.delete(id):
            raise ValueError(f"Memory not found: {id}")
        return {"ok": True, "deletedMemoryId": id}

    return server


def main() -> None:
    """Start MCP over stdio; protocol data remains exclusively on stdout."""
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        server = create_server()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    LOGGER.info("Atlas MCP server running on stdio")
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
