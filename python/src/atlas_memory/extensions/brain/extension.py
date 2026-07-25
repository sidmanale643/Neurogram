"""Opt-in persistence and worker hook for brain mapping."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .region_mapper import REGION_MAPPING_VERSION, map_semantic_and_cognitive_to_regions


class BrainExtension:
    """Attach deterministic brain behavior without changing core Atlas setup."""
    mapping_version = REGION_MAPPING_VERSION

    def map_regions(self, extraction: Mapping[str, Any]) -> list[dict[str, Any]]:
        # CognitiveWorker passes one combined extraction/annotation object.
        return map_semantic_and_cognitive_to_regions(extraction, extraction)

    def configure_cognitive_worker(self, worker_type: Any, repository: Any, annotate_memory: Any, **kwargs: Any) -> Any:
        return worker_type(repository, annotate_memory, map_regions=self.map_regions, mapping_version=self.mapping_version, **kwargs)

    def get_activations(self, repository: Any, memory_id: str) -> list[dict[str, Any]]:
        return repository.get_region_activations(memory_id, mapping_version=self.mapping_version)

    def backfill(self, repository: Any) -> int:
        """Fill only this mapping version, preserving historical rows."""
        rows = repository.rows("""SELECT m.id, e.extraction_json, a.annotation_json FROM memories m
          JOIN memory_extractions e ON e.id=(SELECT latest.id FROM memory_extractions latest WHERE latest.memory_id=m.id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
          LEFT JOIN cognitive_annotations a ON a.id=(SELECT latest.id FROM cognitive_annotations latest WHERE latest.memory_id=m.id ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
          WHERE NOT EXISTS (SELECT 1 FROM region_activations ra WHERE ra.memory_id=m.id AND ra.mapping_version=?)""", (self.mapping_version,))
        with repository.transaction():
            for row in rows:
                semantic = json.loads(row["extraction_json"])
                cognitive = json.loads(row["annotation_json"]) if row["annotation_json"] else {}
                repository.save_region_activations(row["id"], map_semantic_and_cognitive_to_regions(semantic, cognitive), self.mapping_version)
        return len(rows)
