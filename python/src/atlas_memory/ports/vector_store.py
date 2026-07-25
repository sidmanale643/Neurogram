"""Contracts shared by vector storage adapters."""

from __future__ import annotations

from typing import Mapping, Protocol


class MemoryVectorStore(Protocol):
    """Index and retrieve vectors keyed by the canonical memory ID."""

    def index_memory(self, memory: Mapping[str, object]) -> None: ...

    def search_memories(
        self,
        query: str,
        *,
        limit: int = 10,
        score_threshold: float | None = None,
        owner_hash: str | None = None,
    ) -> list[dict[str, object]]: ...

    def delete_memory(self, memory_id: str) -> None: ...

    def delete_all_memories(self) -> None: ...
