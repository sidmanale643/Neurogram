"""Contracts for local embedding implementations."""

from __future__ import annotations

from typing import Protocol, Sequence


class Embedder(Protocol):
    """Turn non-empty text into one normalized vector."""

    dimensions: int

    def embed(self, text: str) -> Sequence[float]: ...
