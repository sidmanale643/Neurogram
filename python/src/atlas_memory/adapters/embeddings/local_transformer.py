"""A real, lazy local MiniLM embedding adapter.

Transformers.js uses ``Xenova/all-MiniLM-L6-v2``.  The equivalent PyTorch
checkpoint is ``sentence-transformers/all-MiniLM-L6-v2``; both publish the
same MiniLM L6 384-dimensional sentence representation.  We keep the Xenova
name in Atlas configuration/table metadata for compatibility while resolving
it only for the local Python model download.
"""

from __future__ import annotations

from math import sqrt
from threading import Lock
from typing import Any, Mapping

from ...exceptions import ConfigurationError, FeatureUnavailableError

_PYTHON_MODEL_ALIASES = {
    "Xenova/all-MiniLM-L6-v2": "sentence-transformers/all-MiniLM-L6-v2",
}


def memory_embedding_text(memory: Mapping[str, object]) -> str:
    """Preserve the exact JavaScript ``memoryEmbeddingText`` construction."""
    raw_text = str(memory.get("raw_text") or "").strip()
    summary = str(memory.get("summary") or "").strip()
    return f"{raw_text}\n{summary}" if summary and summary != raw_text else raw_text


def _require_transformers() -> tuple[Any, Any]:
    try:
        import torch
        from transformers import AutoModel, AutoTokenizer
    except ImportError as error:
        raise FeatureUnavailableError(
            "Local embeddings require the optional dependency group "
            '`atlas-memory[local-embeddings]`.'
        ) from error
    return torch, (AutoTokenizer, AutoModel)


class LocalTransformerEmbedder:
    """Mean-pool and L2-normalize MiniLM vectors without placeholder output."""

    def __init__(
        self,
        model: str = "Xenova/all-MiniLM-L6-v2",
        *,
        dimensions: int = 384,
        dtype: str = "q8",
    ) -> None:
        if not isinstance(dimensions, int) or dimensions <= 0:
            raise ConfigurationError("Embedding dimensions must be a positive integer")
        self.model = model
        self.dimensions = dimensions
        self.dtype = dtype
        self._model_name = _PYTHON_MODEL_ALIASES.get(model, model)
        self._tokenizer: Any | None = None
        self._model: Any | None = None
        self._torch: Any | None = None
        self._load_lock = Lock()

    def _load(self) -> None:
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            torch, (auto_tokenizer, auto_model) = _require_transformers()
            try:
                tokenizer = auto_tokenizer.from_pretrained(self._model_name)
                model = auto_model.from_pretrained(self._model_name)
            except Exception as error:
                raise ConfigurationError(
                    f'Unable to load local embedding model "{self.model}" '
                    f'(resolved as "{self._model_name}"): {error}'
                ) from error
            model.eval()
            hidden_size = int(getattr(model.config, "hidden_size", 0))
            if hidden_size != self.dimensions:
                raise ConfigurationError(
                    f'Embedding model "{self.model}" returns {hidden_size or "unknown"} '
                    f"dimensions; expected {self.dimensions}"
                )
            self._torch, self._tokenizer, self._model = torch, tokenizer, model

    def embed(self, text: str) -> list[float]:
        """Embed one non-empty text using attention-mask mean pooling."""
        input_text = str(text or "").strip()
        if not input_text:
            raise ValueError("Cannot embed empty text")
        self._load()
        assert self._torch is not None and self._tokenizer is not None and self._model is not None
        encoded = self._tokenizer(input_text, padding=True, truncation=True, return_tensors="pt")
        with self._torch.no_grad():
            output = self._model(**encoded).last_hidden_state
            mask = encoded["attention_mask"].unsqueeze(-1).expand(output.size()).float()
            pooled = (output * mask).sum(dim=1) / mask.sum(dim=1).clamp(min=1e-9)
            vector = pooled[0]
            vector = vector / self._torch.linalg.vector_norm(vector).clamp(min=1e-12)
        result = [float(value) for value in vector.cpu().tolist()]
        validate_vector(result, self.dimensions)
        # Keep the public guarantee explicit even if a backend changes.
        norm = sqrt(sum(value * value for value in result))
        if not 0.999 <= norm <= 1.001:
            raise ConfigurationError(f"Embedding normalization failed (norm={norm})")
        return result


def validate_vector(vector: object, dimensions: int) -> None:
    """Give the same clear dimension failures as the JavaScript store."""
    if not isinstance(vector, (list, tuple)):
        raise ValueError("Embedding must be an array or typed array")
    if len(vector) != dimensions:
        raise ValueError(f"Embedding has {len(vector)} dimensions; expected {dimensions}")
