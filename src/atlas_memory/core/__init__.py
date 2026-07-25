"""Framework core behavior."""

from .lifecycle import FadeConfig, FadeMemoryService
from .cognitive import annotate_memory
from .entities import EntityGraphService, normalize_entity_key, normalize_entity_name
from .ingestion import IngestionService, retrieve_extraction_context
from .extraction import add_evidence_offsets, decide_memory_write, extract_atomic_memories
from .semantic_validation import assert_valid_semantic_extraction, validate_semantic_extraction
from .comparison import ComparisonService, build_memory_structural_diff, compare_memories, create_memory_comparison_input, hash_memory_comparison_input
from .related import combine_signals, get_related_memories

__all__ = ["ComparisonService", "EntityGraphService", "FadeConfig", "FadeMemoryService", "IngestionService", "add_evidence_offsets", "annotate_memory", "assert_valid_semantic_extraction", "build_memory_structural_diff", "combine_signals", "compare_memories", "create_memory_comparison_input", "decide_memory_write", "extract_atomic_memories", "get_related_memories", "hash_memory_comparison_input", "normalize_entity_key", "normalize_entity_name", "retrieve_extraction_context", "validate_semantic_extraction"]
