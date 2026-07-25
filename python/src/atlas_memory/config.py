"""Explicit, environment-compatible configuration for Atlas."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .exceptions import ConfigurationError

ProviderName = Literal["tokenrouter", "openrouter"]

_PROVIDER_DEFAULTS = {
    "tokenrouter": {
        "base_url": "https://api.tokenrouter.com/v1/chat/completions",
        "model": "MiniMax-M3",
        "api_key_env": "TOKENROUTER_API_KEY",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "model": "deepseek/deepseek-v4-flash",
        "api_key_env": "OPENROUTER_API_KEY",
    },
}


class AtlasConfig(BaseModel):
    """Configuration passed explicitly to an Atlas client.

    Values are intentionally evaluated at client construction time, never when
    this module is imported. Adapter-specific behavior remains outside this
    foundational package slice.
    """

    model_config = ConfigDict(frozen=True)

    database_path: Path = Path("./engram.db")
    vector_store: str = "lancedb"
    vector_path: Path = Path("./lancedb")
    vector_table: str = "atlas_memories"
    embedding_model: str = "Xenova/all-MiniLM-L6-v2"
    embedding_dimensions: int = Field(default=384, gt=0)
    embedding_dtype: str = "q8"
    llm_provider: ProviderName = "tokenrouter"
    llm_model: str | None = None
    tokenrouter_api_key: str | None = None
    openrouter_api_key: str | None = None

    @field_validator("database_path", "vector_path", mode="before")
    @classmethod
    def _coerce_path(cls, value: str | Path) -> Path:
        return Path(value).expanduser()

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _validate_provider(cls, value: str) -> str:
        if value not in _PROVIDER_DEFAULTS:
            supported = ", ".join(_PROVIDER_DEFAULTS)
            raise ConfigurationError(
                f'Unknown LLM_PROVIDER "{value}". Valid: {supported}'
            )
        return value

    @property
    def resolved_database_path(self) -> Path:
        """Database path resolved relative to the caller's current directory."""
        return self.database_path.resolve()

    @property
    def resolved_vector_path(self) -> Path:
        """Vector index path resolved relative to the caller's current directory."""
        return self.vector_path.resolve()

    @property
    def llm_base_url(self) -> str:
        """Current provider endpoint, without constructing a provider client."""
        return _PROVIDER_DEFAULTS[self.llm_provider]["base_url"]

    @property
    def resolved_llm_model(self) -> str:
        """The explicit model or the current provider's compatibility default."""
        return self.llm_model or _PROVIDER_DEFAULTS[self.llm_provider]["model"]

    @property
    def api_key(self) -> str | None:
        """The selected provider key; no key is required to construct config."""
        if self.llm_provider == "tokenrouter":
            return self.tokenrouter_api_key
        return self.openrouter_api_key

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "AtlasConfig":
        """Create configuration from the JavaScript implementation's env names."""
        env = os.environ if environ is None else environ
        values: dict[str, object] = {}
        env_fields = {
            "ENGRAM_DB_PATH": "database_path",
            "LANCEDB_PATH": "vector_path",
            "LANCEDB_TABLE": "vector_table",
            "EMBEDDING_MODEL": "embedding_model",
            "EMBEDDING_DIMENSIONS": "embedding_dimensions",
            "EMBEDDING_DTYPE": "embedding_dtype",
            "LLM_PROVIDER": "llm_provider",
            "LLM_MODEL": "llm_model",
            "TOKENROUTER_API_KEY": "tokenrouter_api_key",
            "OPENROUTER_API_KEY": "openrouter_api_key",
        }
        for environment_name, field_name in env_fields.items():
            if value := env.get(environment_name):
                values[field_name] = value
        return cls(**values)
