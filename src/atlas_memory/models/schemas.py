"""Pydantic representations of Atlas's versioned JavaScript schema contract.

The public field names deliberately retain their persisted/provider JSON casing.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

SEMANTIC_EXTRACTION_SCHEMA_VERSION = 4
COGNITIVE_ANNOTATION_SCHEMA_VERSION = 1
SEMANTIC_SCHEMA_VERSION = SEMANTIC_EXTRACTION_SCHEMA_VERSION
COGNITIVE_SCHEMA_VERSION = COGNITIVE_ANNOTATION_SCHEMA_VERSION
EXTRACTION_SCHEMA_VERSION = SEMANTIC_EXTRACTION_SCHEMA_VERSION
MEMORY_COMPARISON_SCHEMA_VERSION = 1

Category = Literal["relationship", "preference", "fact", "decision", "learning", "event", "instruction", "observation", "error"]
MemoryKind = Literal["episodic", "semantic", "procedural", "emotional", "spatial", "working"]
EntityKind = Literal["person", "place", "object", "concept", "organization"]
# Public compatibility names for the original Zod enum contracts.
MemoryCategorySchema = Category


class SchemaModel(BaseModel):
    """Zod object default: reject coercion but discard unknown object keys."""

    model_config = ConfigDict(strict=True, extra="ignore")


class StrictSchemaModel(SchemaModel):
    """Zod ``.strict()`` object: reject unknown object keys."""

    model_config = ConfigDict(strict=True, extra="forbid")


Text = Annotated[str, Field(min_length=1)]
Probability = Annotated[float, Field(ge=0, le=1)]
SafeNonNegativeInteger = Annotated[int, Field(ge=0, le=9_007_199_254_740_991)]


def _trimmed(value: str) -> str:
    return value.strip()


def _valid_iso_date(value: str) -> bool:
    match = re.fullmatch(
        r"(\d{4})-(\d{2})-(\d{2})(?:T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d))?",
        value,
    )
    if not match:
        return False
    try:
        date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return False
    return True


class MemoryRequest(SchemaModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    ingestionDate: str = None  # type: ignore[assignment]

    @field_validator("ingestionDate")
    @classmethod
    def _ingestion_date_is_datetime(cls, value: str) -> str:
        # Zod's datetime() accepts an ISO timestamp, not a date-only string.
        if not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?Z", value
        ):
            raise ValueError("ingestionDate must be an ISO-8601 datetime")
        return value


class AddMemorySchema(SchemaModel):
    text: Annotated[str, Field(min_length=1, max_length=2000, description="Conversational text containing one or more durable memories")]
    type: Category = Field(default=None, description="Fallback classification for the submitted source")  # type: ignore[assignment]
    title: Annotated[str, Field(min_length=1, max_length=50, description="Fallback title for the submitted source")] = Field(default=None)  # type: ignore[assignment]
    confidence: Probability = Field(default=0.6, description="Confidence in the memory")
    tags: list[Text] = Field(default_factory=list, description="Tags used to organize the memory")


class SummaryRequest(SchemaModel):
    summary: str


class MemoryComparisonRequest(StrictSchemaModel):
    leftMemoryId: str
    rightMemoryId: str
    regenerate: bool = False

    @field_validator("leftMemoryId", "rightMemoryId", mode="before")
    @classmethod
    def _trim_ids(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _different_ids(self) -> "MemoryComparisonRequest":
        if not self.leftMemoryId or not self.rightMemoryId:
            raise ValueError("memory IDs are required")
        if self.leftMemoryId == self.rightMemoryId:
            raise ValueError("Memory IDs must be different")
        return self


class OccurredAtSchema(SchemaModel):
    text: str
    normalized: str | None
    confidence: Probability


class MemoryTypeSchema(SchemaModel):
    type: MemoryKind
    weight: Probability


class ContentCueSchema(SchemaModel):
    kind: Literal["verbal", "spatial"]
    weight: Probability
    confidence: Probability
    evidence: Text


class EmotionSchema(SchemaModel):
    label: str
    valence: Annotated[float, Field(ge=-1, le=1)]
    arousal: Probability
    intensity: Probability
    confidence: Probability
    evidence: str


class EntitySchema(SchemaModel):
    mention: str
    kind: EntityKind
    canonicalName: str | None
    confidence: Probability


class RelationshipSchema(SchemaModel):
    subject: str
    predicate: str
    object: str
    confidence: Probability
    evidence: str


class LegacyAtomicMemorySchema(StrictSchemaModel):
    text: Text
    summary: Text
    types: list[MemoryTypeSchema]
    occurredAt: OccurredAtSchema
    entities: list[EntitySchema]
    relationships: list[RelationshipSchema]
    actions: list[Text]
    topics: list[Text]

    @field_validator("text", "summary", mode="before")
    @classmethod
    def _trim_required_text(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _weights_do_not_exceed_one(self) -> "LegacyAtomicMemorySchema":
        if sum(item.weight for item in self.types) > 1.0001:
            raise ValueError("Type weights sum exceeds 1.0")
        return self


class LegacySemanticExtractionSchema(StrictSchemaModel):
    memories: list[LegacyAtomicMemorySchema]


class EvidenceSpanSchema(StrictSchemaModel):
    start: SafeNonNegativeInteger
    end: Annotated[int, Field(gt=0, le=9_007_199_254_740_991)]
    text: Text

    @model_validator(mode="after")
    def _end_follows_start(self) -> "EvidenceSpanSchema":
        if self.end <= self.start:
            raise ValueError("evidence span end must be greater than start")
        return self


class DurabilitySchema(StrictSchemaModel):
    durable: bool
    confidence: Probability
    reason: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("reason", mode="before")
    @classmethod
    def _trim_reason(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value


class V3OccurredAtSchema(StrictSchemaModel):
    text: Annotated[str, Field(max_length=200)]
    normalized: str | None
    confidence: Probability

    @model_validator(mode="after")
    def _normalized_is_iso_date(self) -> "V3OccurredAtSchema":
        if self.normalized is not None and not _valid_iso_date(self.normalized):
            raise ValueError("normalized must be a valid ISO-8601 date or timestamp")
        return self


class V3MemoryTypeSchema(StrictSchemaModel):
    type: MemoryKind
    weight: Annotated[float, Field(gt=0, le=1)]


class EvidenceSpanIndexesSchema(RootModel[Annotated[list[SafeNonNegativeInteger], Field(min_length=1, max_length=5)]]):
    """The validated number array used by entity and relationship references."""

    model_config = ConfigDict(strict=True)

    @model_validator(mode="after")
    def _unique(self) -> "EvidenceSpanIndexesSchema":
        if len(set(self.root)) != len(self.root):
            raise ValueError("evidence span indexes must be unique")
        return self


class V3EntitySchema(StrictSchemaModel):
    mention: Annotated[str, Field(min_length=1, max_length=200)]
    kind: EntityKind
    canonicalName: Annotated[str, Field(min_length=1, max_length=200)] | None
    confidence: Probability
    evidenceSpanIndexes: Annotated[list[SafeNonNegativeInteger], Field(min_length=1, max_length=5)]

    @field_validator("mention", "canonicalName", mode="before")
    @classmethod
    def _trim_text(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _unique_evidence_indexes(self) -> "V3EntitySchema":
        if len(set(self.evidenceSpanIndexes)) != len(self.evidenceSpanIndexes):
            raise ValueError("evidence span indexes must be unique")
        return self


class V3RelationshipSchema(StrictSchemaModel):
    subject: Annotated[str, Field(min_length=1, max_length=200)]
    predicate: Annotated[str, Field(min_length=1, max_length=120)]
    object: Annotated[str, Field(min_length=1, max_length=200)]
    confidence: Probability
    evidenceSpanIndexes: Annotated[list[SafeNonNegativeInteger], Field(min_length=1, max_length=5)]

    @field_validator("subject", "predicate", "object", mode="before")
    @classmethod
    def _trim_text(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _unique_evidence_indexes(self) -> "V3RelationshipSchema":
        if len(set(self.evidenceSpanIndexes)) != len(self.evidenceSpanIndexes):
            raise ValueError("evidence span indexes must be unique")
        return self


class AtomicMemorySchema(StrictSchemaModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    summary: Annotated[str, Field(min_length=1, max_length=500)]
    category: Category = None  # type: ignore[assignment]
    evidenceSpans: Annotated[list[EvidenceSpanSchema], Field(min_length=1, max_length=5)]
    durability: DurabilitySchema
    boundaryReason: Annotated[str, Field(min_length=1, max_length=500)]
    types: Annotated[list[V3MemoryTypeSchema], Field(max_length=6)]
    occurredAt: V3OccurredAtSchema
    entities: Annotated[list[V3EntitySchema], Field(max_length=12)]
    relationships: Annotated[list[V3RelationshipSchema], Field(max_length=12)]
    actions: Annotated[list[Annotated[str, Field(min_length=1, max_length=120)]], Field(max_length=8)]
    topics: Annotated[list[Annotated[str, Field(min_length=1, max_length=100)]], Field(max_length=8)]

    @field_validator("text", "summary", "boundaryReason", mode="before")
    @classmethod
    def _trim_required_text(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @field_validator("actions", "topics", mode="before")
    @classmethod
    def _trim_required_items(cls, values: object) -> object:
        return [_trimmed(value) if isinstance(value, str) else value for value in values] if isinstance(values, list) else values

    @model_validator(mode="after")
    def _validate_memory(self) -> "AtomicMemorySchema":
        seen: set[str] = set()
        for item in self.types:
            if item.type in seen:
                raise ValueError(f"duplicate memory type: {item.type}")
            seen.add(item.type)
        if sum(item.weight for item in self.types) > 1.0001:
            raise ValueError("Type weights sum exceeds 1.0")
        for previous, current in zip(self.evidenceSpans, self.evidenceSpans[1:]):
            if current.start < previous.end:
                raise ValueError("evidence spans must be ordered and non-overlapping")
        return self


class SemanticExtractionSchema(StrictSchemaModel):
    memories: Annotated[list[AtomicMemorySchema], Field(max_length=25)]


class LlmEvidenceSpanSchema(StrictSchemaModel):
    text: Text


class LlmAtomicMemorySchema(StrictSchemaModel):
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    summary: Annotated[str, Field(min_length=1, max_length=500)]
    category: Category
    evidenceSpans: Annotated[list[LlmEvidenceSpanSchema], Field(min_length=1, max_length=5)]
    durability: DurabilitySchema
    boundaryReason: Annotated[str, Field(min_length=1, max_length=500)]
    types: Annotated[list[V3MemoryTypeSchema], Field(max_length=6)]
    occurredAt: V3OccurredAtSchema
    entities: Annotated[list[V3EntitySchema], Field(max_length=12)]
    relationships: Annotated[list[V3RelationshipSchema], Field(max_length=12)]
    actions: Annotated[list[Annotated[str, Field(min_length=1, max_length=120)]], Field(max_length=8)]
    topics: Annotated[list[Annotated[str, Field(min_length=1, max_length=100)]], Field(max_length=8)]

    @field_validator("text", "summary", "boundaryReason", mode="before")
    @classmethod
    def _trim_required_text(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @field_validator("actions", "topics", mode="before")
    @classmethod
    def _trim_required_items(cls, values: object) -> object:
        return [_trimmed(value) if isinstance(value, str) else value for value in values] if isinstance(values, list) else values

    @model_validator(mode="after")
    def _validate_types(self) -> "LlmAtomicMemorySchema":
        if len({item.type for item in self.types}) != len(self.types):
            raise ValueError("duplicate memory type")
        if sum(item.weight for item in self.types) > 1.0001:
            raise ValueError("Type weights sum exceeds 1.0")
        return self


class LlmSemanticExtractionSchema(StrictSchemaModel):
    memories: Annotated[list[LlmAtomicMemorySchema], Field(max_length=25)]


class CognitiveAnnotationSchema(StrictSchemaModel):
    emotions: list[EmotionSchema]
    salience: Probability
    contentCues: list[ContentCueSchema]


class ExtractionSchema(SchemaModel):
    occurredAt: OccurredAtSchema
    types: list[MemoryTypeSchema]
    emotions: list[EmotionSchema]
    entities: list[EntitySchema]
    relationships: list[RelationshipSchema]
    actions: list[str]
    topics: list[str]
    contentCues: list[ContentCueSchema]
    salience: Probability
    summary: str

    @model_validator(mode="after")
    def _weights_do_not_exceed_one(self) -> "ExtractionSchema":
        if sum(item.weight for item in self.types) > 1.0001:
            raise ValueError("Type weights sum exceeds 1.0")
        return self


class ComparisonFindingSchema(StrictSchemaModel):
    statement: Text
    leftEvidence: Text | None
    rightEvidence: Text | None
    confidence: Probability


class TwoSidedComparisonFindingSchema(ComparisonFindingSchema):
    @model_validator(mode="after")
    def _both_evidence_fields_are_present(self) -> "TwoSidedComparisonFindingSchema":
        if not self.leftEvidence:
            raise ValueError("leftEvidence is required")
        if not self.rightEvidence:
            raise ValueError("rightEvidence is required")
        return self


class MemoryComparisonSchema(StrictSchemaModel):
    relationship: Literal["duplicate", "overlapping", "complementary", "contradictory", "unrelated", "uncertain"]
    confidence: Probability
    overview: Text
    sharedFacts: list[TwoSidedComparisonFindingSchema]
    differences: list[ComparisonFindingSchema]
    contradictions: list[TwoSidedComparisonFindingSchema]
    caveats: list[Text]

    @model_validator(mode="after")
    def _differences_have_evidence(self) -> "MemoryComparisonSchema":
        if any(not finding.leftEvidence and not finding.rightEvidence for finding in self.differences):
            raise ValueError("At least one evidence field is required")
        return self


class MemoryWriteDecisionSchema(StrictSchemaModel):
    action: Literal["create", "update", "unchanged"]
    matchedMemoryId: Text | None
    confidence: Probability
    reason: Text
    replacementText: Text

    @field_validator("matchedMemoryId", "reason", "replacementText", mode="before")
    @classmethod
    def _trim_required_text(cls, value: object) -> object:
        return _trimmed(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _validate_decision(self) -> "MemoryWriteDecisionSchema":
        if self.action == "create" and self.matchedMemoryId is not None:
            raise ValueError("matchedMemoryId must be null when action is create")
        if self.action != "create" and self.matchedMemoryId is None:
            raise ValueError("matchedMemoryId is required for update and unchanged actions")
        if self.action != "create" and self.confidence < 0.85:
            raise ValueError("update and unchanged actions require confidence of at least 0.85")
        return self


# Provider-compatible JSON schemas.  Pydantic emits standard JSON Schema with
# the same required field/default/constraint information as Zod's generator.
SemanticExtractionJsonSchema = SemanticExtractionSchema.model_json_schema()
LlmSemanticExtractionJsonSchema = LlmSemanticExtractionSchema.model_json_schema()
CognitiveAnnotationJsonSchema = CognitiveAnnotationSchema.model_json_schema()
ExtractionJsonSchema = ExtractionSchema.model_json_schema()
MemoryComparisonJsonSchema = MemoryComparisonSchema.model_json_schema()
MemoryWriteDecisionJsonSchema = MemoryWriteDecisionSchema.model_json_schema()
