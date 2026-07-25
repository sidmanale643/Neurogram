"""Conservative entity resolution and memory relationship graph persistence.

Identity is deliberately not inferred here.  A name resolves automatically only
when exactly one entity of the same kind has that canonical name or alias;
partial name overlap creates a reviewable suggestion instead.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any


ENTITY_KINDS = frozenset({"person", "place", "object", "concept", "organization"})
GENERIC_ENTITY_ALIASES = frozenset({
    "agent", "he", "her", "hers", "herself", "him", "himself", "i", "it", "itself",
    "colleague", "company", "concept", "coworker", "friend", "girl", "guy", "man",
    "main agent", "me", "myself", "object", "organization", "person", "place",
    "someone", "somebody", "something", "she", "them", "themselves", "they",
    "this person", "we", "who", "whom", "woman", "you", "yourself",
})


def normalize_entity_name(value: object) -> str:
    """Mirror JavaScript's NFKC, trim, and collapsed-whitespace display form."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or "")).strip())


def normalize_entity_key(value: object) -> str:
    """Create the punctuation-insensitive key used only for identity lookup."""
    normalized = normalize_entity_name(value).lower()
    normalized = "".join(" " if unicodedata.category(char)[0] in {"P", "S"} else char for char in normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EntityGraphService:
    """Owns entity aliases, review decisions, and relationship graph writes."""

    def __init__(self, repository: Any, *, user_name: str | None = None, user_aliases: Iterable[str] | None = None) -> None:
        self.repository = repository
        self.user_name = normalize_entity_name(user_name if user_name is not None else os.getenv("NEUROGRAM_USER_NAME", "User")) or "User"
        aliases = user_aliases
        if aliases is None:
            aliases = (os.getenv("NEUROGRAM_USER_ALIASES") or "").split(",")
        self.first_person_keys = frozenset({normalize_entity_key(self.user_name), "user", "self", "i", "me", "myself", "mine", "owner", "operator", *(normalize_entity_key(alias) for alias in aliases)} - {""})

    def upsert_entity(self, canonical_name: object, kind: str) -> int:
        canonical = normalize_entity_name(canonical_name)
        self._validate_entity(canonical, kind)
        matches = self.repository.find_exact_entity_matches(canonical, kind)
        if len(matches) == 1:
            entity_id = int(matches[0]["id"])
            self.repository.add_entity_alias(entity_id, canonical, canonical=True)
            return entity_id
        entity_id = self.repository.create_entity(canonical, kind)
        self.repository.add_entity_alias(entity_id, canonical, canonical=True)
        return entity_id

    def resolve_entity(self, *, canonical_name: object, mention: object | None, kind: str) -> int | None:
        canonical = normalize_entity_name(canonical_name or mention)
        display_mention = normalize_entity_name(mention)
        self._validate_entity(canonical, kind)
        if normalize_entity_key(canonical) in self.first_person_keys or normalize_entity_key(display_mention) in self.first_person_keys:
            entity_id = self._resolve_user_entity()
            for alias in (canonical, display_mention):
                if self._useful_alias(alias) and normalize_entity_key(alias) not in self.first_person_keys:
                    self.repository.add_entity_alias(entity_id, alias, canonical=False)
            return entity_id
        if not self._useful_alias(canonical) and not self._useful_alias(display_mention):
            return None

        canonical_matches = self.repository.find_exact_entity_matches(canonical, kind)
        if len(canonical_matches) == 1:
            entity_id = int(canonical_matches[0]["id"])
            self.repository.add_entity_alias(entity_id, canonical, canonical=True)
            self._record_mention_alias_or_suggestions(entity_id, display_mention, kind)
            return entity_id
        mention_matches = self.repository.find_exact_entity_matches(display_mention, kind) if self._useful_alias(display_mention) else []
        if not canonical_matches and len(mention_matches) == 1:
            entity_id = int(mention_matches[0]["id"])
            self.repository.add_entity_alias(entity_id, canonical, canonical=False)
            self.repository.add_entity_alias(entity_id, display_mention, canonical=False)
            return entity_id

        entity_id = self.repository.create_entity(canonical, kind)
        self.repository.add_entity_alias(entity_id, canonical, canonical=True)
        if self._useful_alias(display_mention):
            self.repository.add_entity_alias(entity_id, display_mention, canonical=False)
        candidates = {int(row["id"]): row for row in [*canonical_matches, *mention_matches]}
        for row in self.repository.find_fuzzy_entity_candidates((canonical, display_mention), kind, entity_id):
            candidates[int(row["id"])] = row
        for candidate in candidates.values():
            self._create_suggestion(entity_id, int(candidate["id"]), display_mention if self._useful_alias(display_mention) else canonical)
        return entity_id

    def persist_memory_graph(self, memory_id: str, extraction: Mapping[str, Any]) -> None:
        """Persist extraction entities and edges, retaining uncertain endpoints separately."""
        entity_ids: dict[str, int] = {}
        with self.repository.transaction():
            for entity in extraction.get("entities") or []:
                name = entity.get("canonicalName") or entity.get("canonical_name") or entity.get("mention")
                entity_id = self.resolve_entity(canonical_name=name, mention=entity.get("mention"), kind=str(entity.get("kind") or "concept"))
                if entity_id is None:
                    continue
                for alias in (name, entity.get("mention"), entity.get("canonicalName"), entity.get("canonical_name")):
                    key = normalize_entity_key(alias)
                    if key:
                        entity_ids[key] = entity_id
                self.repository.link_memory_entity(memory_id, entity_id, normalize_entity_name(entity.get("mention")), entity.get("role"), float(entity.get("confidence", 1.0)))
            for relationship in extraction.get("relationships") or []:
                subject, object_ = normalize_entity_name(relationship.get("subject")), normalize_entity_name(relationship.get("object"))
                source_id = entity_ids.get(normalize_entity_key(subject)) or self.resolve_entity(canonical_name=subject, mention=subject, kind="concept")
                target_id = entity_ids.get(normalize_entity_key(object_)) or self.resolve_entity(canonical_name=object_, mention=object_, kind="concept")
                if source_id is None or target_id is None:
                    continue
                evidence = relationship.get("evidence")
                if evidence is None:
                    spans = extraction.get("evidenceSpans") or extraction.get("evidence_spans") or []
                    evidence = " … ".join(str(spans[index].get("text", "")) for index in relationship.get("evidenceSpanIndexes", relationship.get("evidence_span_indexes", [])) if isinstance(index, int) and 0 <= index < len(spans))
                self.repository.add_relationship(source_id, target_id, normalize_entity_name(relationship.get("predicate")), memory_id, float(relationship.get("confidence", 1.0)), evidence or None)
            self.prune_orphans()
            self.merge_duplicate_entities()

    def resolve_suggestion(self, suggestion_id: int, decision: str) -> dict[str, Any] | None:
        if decision not in {"merge", "reject"}:
            raise ValueError(f"Invalid entity resolution decision: {decision}")
        with self.repository.transaction():
            suggestion = self.repository.get_resolution_suggestion(suggestion_id)
            if suggestion is None:
                return None
            desired = "merged" if decision == "merge" else "rejected"
            if suggestion["status"] != "pending":
                if suggestion["status"] == desired:
                    return self.repository.get_resolution_suggestion(suggestion_id)
                raise ValueError(f"Entity resolution suggestion {suggestion_id} is already {suggestion['status']}")
            if decision == "reject":
                self.repository.set_resolution_status(suggestion_id, "rejected", _now())
            else:
                self._merge_entity_into_target(int(suggestion["source_entity_id"]), int(suggestion["target_entity_id"]), suggestion_id, _now())
            return self.repository.get_resolution_suggestion(suggestion_id)

    def merge_duplicate_entities(self) -> int:
        entities = self.repository.list_entities()
        canonical: dict[str, int] = {}
        merged = 0
        with self.repository.transaction():
            for entity in entities:
                key_name = normalize_entity_key(entity["canonical_name"])
                key = "person:" + normalize_entity_key(self.user_name) if key_name in self.first_person_keys else f"{entity['kind']}:{key_name}"
                target_id = canonical.get(key)
                if target_id is None:
                    canonical[key] = int(entity["id"])
                else:
                    self._merge_entity_into_target(int(entity["id"]), target_id, None, _now())
                    merged += 1
            user_id = canonical.get("person:" + normalize_entity_key(self.user_name))
            if user_id is not None:
                self.repository.update_entity(user_id, self.user_name, "person")
                self.repository.add_entity_alias(user_id, self.user_name, canonical=True)
        return merged

    def prune_orphans(self) -> int:
        return self.repository.prune_orphan_entities()

    def get_graph(self, entity_id: int) -> dict[str, Any] | None:
        entity = self.repository.get_entity(entity_id)
        if entity is None:
            return None
        return {"entity": entity, "aliases": self.repository.get_entity_aliases(entity_id), "memories": self.repository.get_memories_for_entity(entity_id), "relationships": self.repository.get_relationships_for_entity(entity_id), "suggestions": self.repository.get_resolution_suggestions_for_entity(entity_id)}

    def _resolve_user_entity(self) -> int:
        matches = self.repository.find_exact_entity_matches(self.user_name, "person")
        if matches:
            entity_id = int(matches[0]["id"])
        else:
            entity_id = self.repository.create_entity(self.user_name, "person")
        self.repository.add_entity_alias(entity_id, self.user_name, canonical=True)
        return entity_id

    def _record_mention_alias_or_suggestions(self, entity_id: int, mention: str, kind: str) -> None:
        if not self._useful_alias(mention):
            return
        conflicting = [row for row in self.repository.find_exact_entity_matches(mention, kind) if int(row["id"]) != entity_id]
        if not conflicting:
            self.repository.add_entity_alias(entity_id, mention, canonical=False)
        for candidate in conflicting:
            self._create_suggestion(entity_id, int(candidate["id"]), mention)

    def _create_suggestion(self, source_id: int, target_id: int, observed_alias: str) -> None:
        if source_id == target_id:
            return
        source, target = self.repository.get_entity(source_id), self.repository.get_entity(target_id)
        if not source or not target or source["kind"] != target["kind"]:
            return
        self.repository.create_resolution_suggestion(source_id, target_id, source["canonical_name"], target["canonical_name"], source["kind"], normalize_entity_name(observed_alias), normalize_entity_key(observed_alias))

    def _merge_entity_into_target(self, source_id: int, target_id: int, suggestion_id: int | None, resolved_at: str) -> None:
        source, target = self.repository.get_entity(source_id), self.repository.get_entity(target_id)
        if not source or not target:
            raise ValueError("Entity resolution merge endpoint no longer exists")
        if source["kind"] != target["kind"]:
            raise ValueError("Cannot merge entities of different kinds")
        self.repository.copy_entity_graph(source_id, target_id)
        self.repository.delete_entity_graph(source_id)
        self.repository.reject_pending_suggestions_for_entity(source_id, resolved_at, except_id=suggestion_id)
        self.repository.delete_entity(source_id)
        if suggestion_id is not None:
            self.repository.set_resolution_status(suggestion_id, "merged", resolved_at)

    @staticmethod
    def _useful_alias(value: object) -> bool:
        key = normalize_entity_key(value)
        return bool(key) and key not in GENERIC_ENTITY_ALIASES

    @staticmethod
    def _validate_entity(canonical: str, kind: str) -> None:
        if not canonical:
            raise ValueError("Entity name is required")
        if kind not in ENTITY_KINDS:
            raise ValueError(f"Unsupported entity kind: {kind}")
