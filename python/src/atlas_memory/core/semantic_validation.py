"""Deterministic acceptance and normalization for semantic extraction output.

This is deliberately separate from Pydantic schema validation: the provider
returns evidence text, and the ingestion pipeline supplies its source offsets.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from pydantic import ValidationError

from ..models.schemas import SemanticExtractionSchema

SEMANTIC_ACCEPTANCE_THRESHOLDS = {"durability": .70, "entity": .70, "relationship": .75, "secondaryType": .15}
SEMANTIC_VALIDATION_CODES = {
    "SCHEMA_INVALID": "schema_invalid", "EVIDENCE_OUT_OF_BOUNDS": "evidence_out_of_bounds",
    "EVIDENCE_TEXT_MISMATCH": "evidence_text_mismatch", "DURABILITY_REJECTED": "durability_rejected",
    "USER_FACING_FIRST_PERSON": "user_facing_first_person", "USER_FACING_USER_MISSING": "user_facing_user_missing",
    "OCCURRED_AT_TEXT_MISSING": "occurred_at_text_missing", "OCCURRED_AT_TEXT_MISMATCH": "occurred_at_text_mismatch",
    "EVIDENCE_INDEX_OUT_OF_BOUNDS": "evidence_index_out_of_bounds", "ENTITY_MENTION_UNSUPPORTED": "entity_mention_unsupported",
    "DUPLICATE_ENTITY": "duplicate_entity", "RELATIONSHIP_ENDPOINT_UNSUPPORTED": "relationship_endpoint_unsupported",
    "DUPLICATE_RELATIONSHIP": "duplicate_relationship", "DUPLICATE_ATOM": "duplicate_atom",
}
_FIRST_PERSON = re.compile(r"\b(?:I|[Mm]e|[Mm]y|[Mm]ine|[Mm]yself|[Ww]e|[Uu]s|[Oo]ur|[Oo]urs|[Oo]urselves|[Ss]elf|[Tt]he speaker)\b")
_SOURCE_AUTHOR = re.compile(r"\b(?:I|[Mm]e|[Mm]y|[Mm]ine|[Mm]yself|[Ww]e|[Uu]s|[Oo]ur|[Oo]urs|[Oo]urselves)\b")

class SemanticValidationError(ValueError):
    code = "SEMANTIC_EXTRACTION_INVALID"
    def __init__(self, result: dict[str, Any]) -> None:
        detail = "; ".join(f"{i['code']}{' at ' + '.'.join(map(str, i['path'])) if i['path'] else ''}: {i['message']}" for i in result["issues"])
        super().__init__(f"Semantic extraction failed deterministic validation: {detail}")
        self.issues, self.warnings, self.drop_counts, self.extraction = result["issues"], result["warnings"], result["dropCounts"], result["extraction"]

def _key(value: Any) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value)).strip().split()).lower()

def _issue(code: str, path: list[Any], message: str) -> dict[str, Any]:
    return {"code": code, "path": path, "message": message}

def _literal(texts: list[str], value: Any) -> str | None:
    needle = str(value).strip()
    if not needle: return None
    for text in texts:
        at = text.find(needle)
        if at < 0: at = text.lower().find(needle.lower())
        if at >= 0: return text[at:at + len(needle)]
    return None

def _unique(values: list[str], field: str, drops: dict[str, int]) -> list[str]:
    result, seen = [], set()
    for value in values:
        value = value.strip(); key = _key(value)
        if key in seen: drops[field] += 1
        else: seen.add(key); result.append(value)
    return result

def _normalize(memory: dict[str, Any], source: str, path: list[Any], warnings: list[dict[str, Any]], drops: dict[str, int]) -> dict[str, Any]:
    types = memory["types"]; dominant = max(range(len(types)), key=lambda i: types[i]["weight"], default=-1)
    kept_types = []
    for i, item in enumerate(types):
        if i == dominant or item["weight"] >= SEMANTIC_ACCEPTANCE_THRESHOLDS["secondaryType"]: kept_types.append(item)
        else: drops["types"] += 1; warnings.append(_issue("schema_invalid", path + ["types", i], "dropped weak secondary memory type"))
    entities, seen = [], set()
    for i, entity in enumerate(memory["entities"]):
        if entity["confidence"] < .70: drops["entities"] += 1; continue
        evidence = [memory["evidenceSpans"][n] for n in entity["evidenceSpanIndexes"] if n < len(memory["evidenceSpans"])]
        mention = _literal([e["text"] for e in evidence], entity["mention"])
        if not mention: drops["entities"] += 1; warnings.append(_issue("entity_mention_unsupported", path + ["entities", i, "mention"], "dropped entity whose mention was not present in cited evidence")); continue
        entity = {**entity, "mention": mention}; key = "\0".join(_key(entity.get(k) or "") for k in ("mention", "kind", "canonicalName"))
        if key in seen: drops["entities"] += 1; warnings.append(_issue("duplicate_entity", path + ["entities", i], "dropped duplicate entity")); continue
        seen.add(key); entities.append(entity)
    names = {_key(v): v for entity in entities for v in (entity["mention"], entity.get("canonicalName")) if v}
    relationships, seen = [], set()
    for i, relation in enumerate(memory["relationships"]):
        if relation["confidence"] < .75: drops["relationships"] += 1; continue
        indexes = relation["evidenceSpanIndexes"]
        if any(n >= len(memory["evidenceSpans"]) for n in indexes): drops["relationships"] += 1; warnings.append(_issue("evidence_index_out_of_bounds", path + ["relationships", i, "evidenceSpanIndexes"], "dropped relationship with invalid evidence indexes")); continue
        evidence = [memory["evidenceSpans"][n]["text"] for n in indexes]
        endpoints = []
        for endpoint in (relation["subject"], relation["object"]):
            normalized = _key(endpoint)
            endpoints.append("self" if normalized in {"self", "user", "the user", "user's"} else names.get(normalized) or _literal(evidence, endpoint))
        if not all(endpoints): drops["relationships"] += 1; warnings.append(_issue("relationship_endpoint_unsupported", path + ["relationships", i], "dropped relationship with an unsupported endpoint")); continue
        relation = {**relation, "subject": endpoints[0], "object": endpoints[1]}; key = "\0".join(_key(relation[k]) for k in ("subject", "predicate", "object"))
        if key in seen: drops["relationships"] += 1; warnings.append(_issue("duplicate_relationship", path + ["relationships", i], "dropped duplicate relationship")); continue
        seen.add(key); relationships.append(relation)
    occurred = memory["occurredAt"]
    if not occurred["text"] and occurred["normalized"] is not None:
        warnings.append(_issue("occurred_at_text_missing", path + ["occurredAt"], "cleared occurrence date without source text evidence")); occurred = {"text": "", "normalized": None, "confidence": 0}
    elif occurred["text"]:
        literal = _literal([source], occurred["text"])
        if literal: occurred = {**occurred, "text": literal}
        else: warnings.append(_issue("occurred_at_text_mismatch", path + ["occurredAt"], "cleared occurrence date not found in source text")); occurred = {"text": "", "normalized": None, "confidence": 0}
    summary = memory["text"] if _FIRST_PERSON.search(memory["summary"]) else memory["summary"]
    if summary != memory["summary"]: warnings.append(_issue("user_facing_first_person", path + ["summary"], "replaced non-third-person summary with memory text"))
    return {**memory, "summary": summary, "types": kept_types, "entities": entities, "relationships": relationships, "actions": _unique(memory["actions"], "actions", drops), "topics": _unique(memory["topics"], "topics", drops), "occurredAt": occurred}

def validate_semantic_extraction(source_text: str, candidate: Any) -> dict[str, Any]:
    if not isinstance(source_text, str): raise TypeError("sourceText must be a string")
    drops = {"entities": 0, "relationships": 0, "types": 0, "actions": 0, "topics": 0}
    try: parsed = SemanticExtractionSchema.model_validate(candidate)
    except ValidationError as error:
        return {"success": False, "extraction": None, "issues": [_issue("schema_invalid", list(e["loc"]), e["msg"]) for e in error.errors()], "warnings": [], "dropCounts": drops}
    warnings, rejected, accepted = [], [], []
    for index, model in enumerate(parsed.memories):
        path = ["memories", index]; memory = _normalize(model.model_dump(), source_text, path, warnings, drops)
        if not memory["durability"]["durable"] or memory["durability"]["confidence"] < .70:
            warnings.append(_issue("durability_rejected", path + ["durability"], "dropped atom below the durable-memory acceptance threshold")); continue
        for span_index, span in enumerate(memory["evidenceSpans"]):
            if span["end"] > len(source_text): rejected.append(_issue("evidence_out_of_bounds", path + ["evidenceSpans", span_index], f"span end {span['end']} exceeds source length {len(source_text)}"))
            if source_text[span["start"]:span["end"]] != span["text"]: rejected.append(_issue("evidence_text_mismatch", path + ["evidenceSpans", span_index, "text"], "span text must exactly equal the source slice"))
        if _FIRST_PERSON.search(memory["text"]): rejected.append(_issue("user_facing_first_person", path + ["text"], "text must refer to the memory owner in third person as user or user's"))
        if any(_SOURCE_AUTHOR.search(s["text"]) for s in memory["evidenceSpans"]) and not re.search(r"\buser\b", memory["text"], re.I): rejected.append(_issue("user_facing_user_missing", path + ["text"], "text must identify the first-person source author as user"))
        accepted.append(memory)
    unique, seen = [], set()
    for i, memory in enumerate(accepted):
        if _key(memory["text"]) in seen: warnings.append(_issue("duplicate_atom", ["memories", i, "text"], "dropped duplicate atom"))
        else: seen.add(_key(memory["text"])); unique.append(memory)
    unusable = bool(parsed.memories and not unique and rejected)
    return {"success": not unusable, "extraction": {"memories": unique}, "issues": rejected if unusable else [], "warnings": warnings + ([] if unusable else rejected), "dropCounts": drops}

def assert_valid_semantic_extraction(source_text: str, candidate: Any) -> dict[str, Any]:
    result = validate_semantic_extraction(source_text, candidate)
    if not result["success"]: raise SemanticValidationError(result)
    return result
