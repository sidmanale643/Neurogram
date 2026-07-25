"""LanceDB implementation of Atlas's memory vector index."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...adapters.embeddings.local_transformer import (
    LocalTransformerEmbedder,
    memory_embedding_text,
    validate_vector,
)
from ...config import AtlasConfig
from ...exceptions import ConfigurationError, FeatureUnavailableError

_REQUIRED_FIELDS = {
    "memory_id",
    "vector",
    "type",
    "title",
    "confidence",
    "tags",
    "scope",
    "embedding_model",
    "source",
    "ingestion_date",
    "created_at",
    "updated_at",
}


def _require_lancedb() -> tuple[Any, Any]:
    try:
        import lancedb
        import pyarrow as pa
    except ImportError as error:
        raise FeatureUnavailableError(
            "LanceDB vectors require the optional dependency group "
            '`atlas-memory[lancedb]`.'
        ) from error
    return lancedb, pa


def _escape_sql(value: object) -> str:
    return str(value).replace("'", "''")


class LanceDBMemoryVectorStore:
    """Create, validate, and query the behavior-compatible LanceDB table.

    The connection and table are opened lazily so importing or configuring
    Atlas never downloads dependencies or touches the local vector directory.
    """

    def __init__(
        self,
        config: AtlasConfig | None = None,
        *,
        path: str | Path | None = None,
        table_name: str | None = None,
        embedder: Any | None = None,
        vector_size: int | None = None,
        embedding_model: str | None = None,
    ) -> None:
        config = config or AtlasConfig.from_env()
        self.path = Path(path if path is not None else config.vector_path).expanduser()
        self.table_name = table_name or config.vector_table
        self.vector_size = vector_size if vector_size is not None else config.embedding_dimensions
        self.embedding_model = embedding_model or config.embedding_model
        if not isinstance(self.vector_size, int) or self.vector_size <= 0:
            raise ConfigurationError("LanceDB vector size must be a positive integer")
        self.embedder = embedder or LocalTransformerEmbedder(
            self.embedding_model,
            dimensions=self.vector_size,
            dtype=config.embedding_dtype,
        )
        self._connection: Any | None = None
        self._table: Any | None = None
        self._field_names: set[str] | None = None

    def _schema(self, pa: Any) -> Any:
        return pa.schema(
            [
                pa.field("memory_id", pa.string(), nullable=False),
                pa.field("vector", pa.list_(pa.float32(), self.vector_size), nullable=False),
                pa.field("type", pa.string(), nullable=True),
                pa.field("title", pa.string(), nullable=True),
                pa.field("confidence", pa.float64(), nullable=True),
                pa.field("tags", pa.list_(pa.string()), nullable=False),
                pa.field("scope", pa.string(), nullable=False),
                pa.field("embedding_model", pa.string(), nullable=False),
                pa.field("source", pa.string(), nullable=False),
                pa.field("ingestion_date", pa.string(), nullable=True),
                pa.field("created_at", pa.string(), nullable=True),
                pa.field("updated_at", pa.string(), nullable=True),
                # New Python tables store ownership so retrieval can remain
                # tenant-safe. Legacy Node tables are still readable below.
                pa.field("owner_hash", pa.string(), nullable=True),
            ],
            metadata={
                b"embedding_model": self.embedding_model.encode(),
                b"embedding_dimensions": str(self.vector_size).encode(),
            },
        )

    def _get_connection(self) -> Any:
        if self._connection is None:
            lancedb, _ = _require_lancedb()
            try:
                self._connection = lancedb.connect(str(self.path))
            except Exception as error:
                raise ConfigurationError(f"Unable to open LanceDB at {self.path}: {error}") from error
        return self._connection

    @staticmethod
    def _table_schema(table: Any) -> Any:
        schema = getattr(table, "schema")
        return schema() if callable(schema) else schema

    def _validate_table(self, table: Any) -> Any:
        schema = self._table_schema(table)
        names = set(schema.names)
        missing = _REQUIRED_FIELDS - names
        if missing:
            raise ConfigurationError(
                f'LanceDB table "{self.table_name}" is missing required fields: '
                f"{', '.join(sorted(missing))}"
            )
        vector_field = schema.field("vector")
        actual_size = getattr(vector_field.type, "list_size", None)
        if actual_size != self.vector_size:
            raise ConfigurationError(
                f'LanceDB table "{self.table_name}" uses '
                f"{actual_size if actual_size is not None else 'unknown'} dimensions; "
                f"expected {self.vector_size}"
            )
        metadata = schema.metadata or {}
        actual_model = metadata.get(b"embedding_model", metadata.get("embedding_model"))
        if isinstance(actual_model, bytes):
            actual_model = actual_model.decode()
        if actual_model != self.embedding_model:
            raise ConfigurationError(
                f'LanceDB table "{self.table_name}" uses embedding model '
                f'"{actual_model or "unknown"}"; expected "{self.embedding_model}"'
            )
        self._field_names = names
        return table

    def _ensure_table(self) -> Any:
        if self._table is not None:
            return self._table
        db = self._get_connection()
        _, pa = _require_lancedb()
        try:
            names = set(db.table_names())
            table = (
                db.open_table(self.table_name)
                if self.table_name in names
                else db.create_table(self.table_name, schema=self._schema(pa), mode="create")
            )
            self._table = self._validate_table(table)
            return self._table
        except Exception:
            self._table = None
            raise

    def _embed(self, text: str) -> list[float]:
        embed = getattr(self.embedder, "embed", self.embedder)
        vector = list(embed(text))
        validate_vector(vector, self.vector_size)
        return vector

    def index_memory(self, memory: Mapping[str, object]) -> None:
        memory_id = memory.get("id")
        if not memory_id:
            raise ValueError("Memory ID is required for vector indexing")
        vector = self._embed(memory_embedding_text(memory))
        table = self._ensure_table()
        record: dict[str, object] = {
            "memory_id": str(memory_id),
            "vector": vector,
            "type": None if memory.get("type") is None else str(memory["type"]),
            "title": None if memory.get("title") is None else str(memory["title"]),
            "confidence": None if memory.get("confidence") is None else float(memory["confidence"]),
            "tags": [str(tag) for tag in (memory.get("tags") or [])],
            "scope": "agent",
            "embedding_model": self.embedding_model,
            "source": str(memory.get("source") or "ui"),
            "ingestion_date": None if memory.get("ingestion_date") is None else str(memory["ingestion_date"]),
            "created_at": None if memory.get("created_at") is None else str(memory["created_at"]),
            "updated_at": None if memory.get("updated_at") is None else str(memory["updated_at"]),
            "owner_hash": None if memory.get("owner_hash", memory.get("ownerHash")) is None else str(memory.get("owner_hash", memory.get("ownerHash"))),
        }
        # A legacy Node table has no owner_hash. Omitting only that additive
        # field lets its vectors be reused and upgraded safely.
        record = {key: value for key, value in record.items() if key in (self._field_names or set())}
        table.merge_insert("memory_id").when_matched_update_all().when_not_matched_insert_all().execute([record])

    def search_memories(
        self,
        query: str,
        *,
        limit: int = 10,
        score_threshold: float | None = None,
        owner_hash: str | None = None,
    ) -> list[dict[str, object]]:
        if limit < 0:
            raise ValueError("Search limit cannot be negative")
        vector = self._embed(query)
        table = self._ensure_table()
        if owner_hash is not None and "owner_hash" not in (self._field_names or set()):
            raise ConfigurationError(
                f'LanceDB table "{self.table_name}" has no owner_hash field; '
                "rebuild it from SQLite before owner-filtered search."
            )
        search = table.search(vector).distance_type("cosine").select(["memory_id", "_distance"])
        if owner_hash is not None:
            search = search.where(f"owner_hash = '{_escape_sql(owner_hash)}'")
        rows = search.limit(limit).to_list()
        results = [
            {"id": row.get("memory_id"), "score": 1 - float(row.get("_distance", 1.0))}
            for row in rows
        ]
        return [
            result
            for result in results
            if isinstance(result["id"], str)
            and (score_threshold is None or float(result["score"]) >= score_threshold)
        ]

    def delete_memory(self, memory_id: str) -> None:
        db = self._get_connection()
        if self.table_name not in set(db.table_names()):
            return
        self._ensure_table().delete(f"memory_id = '{_escape_sql(memory_id)}'")

    def delete_all_memories(self) -> None:
        db = self._get_connection()
        if self.table_name not in set(db.table_names()):
            return
        close = getattr(self._table, "close", None)
        if callable(close):
            close()
        db.drop_table(self.table_name)
        self._table = None
        self._field_names = None
