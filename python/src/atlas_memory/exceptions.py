"""Stable exception hierarchy for Atlas public APIs."""


class AtlasError(Exception):
    """Base exception for Atlas framework failures."""


class ConfigurationError(AtlasError, ValueError):
    """Raised when an Atlas configuration is invalid."""


class FeatureUnavailableError(AtlasError, NotImplementedError):
    """Raised when a migration-phase API has not been implemented yet."""


class LLMError(AtlasError):
    """Base error for an LLM provider call."""


class LLMConfigurationError(LLMError, ConfigurationError):
    """Raised when the selected provider has no usable API key."""


class LLMResponseError(LLMError):
    """Raised when a provider response is empty, invalid, or rejected."""
