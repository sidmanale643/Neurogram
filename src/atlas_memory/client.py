"""Synchronous facade over the one AsyncAtlas implementation."""

from __future__ import annotations

import asyncio
from typing import Any

from .async_client import AsyncAtlas
from .config import AtlasConfig


class Atlas:
    """Blocking client for scripts and notebooks outside an event loop."""
    def __init__(self, config: AtlasConfig | None = None, **dependencies: Any) -> None:
        self.config = config or AtlasConfig.from_env(); self._async = AsyncAtlas(self.config, **dependencies)
    def _run(self, operation: Any) -> Any:
        try: asyncio.get_running_loop()
        except RuntimeError: return asyncio.run(operation)
        raise RuntimeError("Use AsyncAtlas from an active event loop")
    def add(self, text: str, **kwargs: Any) -> Any: return self._run(self._async.add(text, **kwargs))
    def extract(self, text: str, **kwargs: Any) -> Any: return self._run(self._async.extract(text, **kwargs))
    def get(self, memory_id: str) -> Any: return self._run(self._async.get(memory_id))
    def list(self, **kwargs: Any) -> Any: return self._run(self._async.list(**kwargs))
    def search(self, query: str, **kwargs: Any) -> Any: return self._run(self._async.search(query, **kwargs))
    def update(self, memory_id: str, **kwargs: Any) -> Any: return self._run(self._async.update(memory_id, **kwargs))
    def delete(self, memory_id: str) -> Any: return self._run(self._async.delete(memory_id))
    def delete_all(self) -> Any: return self._run(self._async.delete_all())
    def related(self, memory_id: str, **kwargs: Any) -> Any: return self._run(self._async.related(memory_id, **kwargs))
    def entities(self, query: str) -> Any: return self._run(self._async.entities(query))
    def entity_memories(self, entity_id: int) -> Any: return self._run(self._async.entity_memories(entity_id))
    def compare(self, left_memory_id: str, right_memory_id: str, **kwargs: Any) -> Any: return self._run(self._async.compare(left_memory_id, right_memory_id, **kwargs))
    def maintain(self, **kwargs: Any) -> Any: return self._run(self._async.maintain(**kwargs))
    def close(self) -> None: self._run(self._async.close())
    def __enter__(self) -> "Atlas": return self
    def __exit__(self, *_: object) -> None: self.close()
