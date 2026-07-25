"""Behavior-compatible Fade memory lifecycle policy.

The calculations in this module intentionally mirror ``src/fade`` in the
JavaScript implementation.  Times are accepted explicitly at every stateful
boundary so callers and tests can provide a single clock.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

MILLISECONDS_PER_DAY = 86_400_000


def _number_setting(environment: Mapping[str, str], name: str, fallback: float) -> float:
    raw = environment.get(name)
    if raw is None or raw == "":
        return fallback
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be a finite number") from error
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


@dataclass(frozen=True, slots=True)
class FadeConfig:
    enabled: bool = True
    relevance_weight: float = 0.55
    access_weight: float = 0.25
    recency_weight: float = 0.20
    recency_decay_per_day: float = 0.08
    access_decay_per_day: float = 0.10
    promote_threshold: float = 0.80
    demote_threshold: float = 0.35
    prune_threshold: float = 0.10
    base_decay_rate: float = 0.08
    importance_sensitivity: float = 2.0
    short_term_shape: float = 1.20
    long_term_shape: float = 0.80
    reinforcement_amount: float = 0.25
    reinforcement_window_days: float = 7
    reinforcement_saturation: float = 5

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "FadeConfig":
        environment = os.environ if environ is None else environ
        return cls(
            enabled=str(environment.get("FADE_ENABLED", "true")).lower() != "false",
            relevance_weight=_number_setting(environment, "FADE_RELEVANCE_WEIGHT", 0.55),
            access_weight=_number_setting(environment, "FADE_ACCESS_WEIGHT", 0.25),
            recency_weight=_number_setting(environment, "FADE_RECENCY_WEIGHT", 0.20),
            recency_decay_per_day=_number_setting(environment, "FADE_RECENCY_DECAY_PER_DAY", 0.08),
            access_decay_per_day=_number_setting(environment, "FADE_ACCESS_DECAY_PER_DAY", 0.10),
            promote_threshold=_number_setting(environment, "FADE_PROMOTE_THRESHOLD", 0.80),
            demote_threshold=_number_setting(environment, "FADE_DEMOTE_THRESHOLD", 0.35),
            prune_threshold=_number_setting(environment, "FADE_PRUNE_THRESHOLD", 0.10),
            base_decay_rate=_number_setting(environment, "FADE_BASE_DECAY_RATE", 0.08),
            importance_sensitivity=_number_setting(environment, "FADE_IMPORTANCE_SENSITIVITY", 2.0),
            short_term_shape=_number_setting(environment, "FADE_SHORT_TERM_SHAPE", 1.20),
            long_term_shape=_number_setting(environment, "FADE_LONG_TERM_SHAPE", 0.80),
            reinforcement_amount=_number_setting(environment, "FADE_REINFORCEMENT_AMOUNT", 0.25),
            reinforcement_window_days=_number_setting(environment, "FADE_REINFORCEMENT_WINDOW_DAYS", 7),
            reinforcement_saturation=_number_setting(environment, "FADE_REINFORCEMENT_SATURATION", 5),
        )


def _timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value: str | datetime) -> str:
    if isinstance(value, str):
        return value
    parsed = _timestamp(value)
    return parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _unit(value: float) -> float:
    # JavaScript's ``Number(value) || 0`` treats NaN and zero equivalently.
    return max(0.0, min(1.0, value if math.isfinite(value) else 0.0))


def days_between(newer: str | datetime, older: str | datetime) -> float:
    return max(0.0, (_timestamp(newer) - _timestamp(older)).total_seconds() * 1000 / MILLISECONDS_PER_DAY)


def weighted_access_count(access_times: Sequence[str | datetime], now: str | datetime, decay_per_day: float) -> float:
    return sum(math.exp(-decay_per_day * days_between(now, accessed_at)) for accessed_at in access_times)


def memory_importance(memory: Mapping[str, Any], *, relevance: float, weighted_accesses: float, now: str | datetime, config: FadeConfig) -> float:
    recency = math.exp(-config.recency_decay_per_day * days_between(now, memory["created_at"]))
    frequency = weighted_accesses / (1 + weighted_accesses)
    raw = config.relevance_weight * _unit(float(relevance)) + config.access_weight * frequency + config.recency_weight * recency
    return _unit(raw * float(memory["importance_bias"]))


def decayed_strength(memory: Mapping[str, Any], *, importance: float, now: str | datetime, config: FadeConfig) -> float:
    elapsed_days = days_between(now, memory["strength_updated_at"])
    if elapsed_days <= 0:
        return float(memory["strength"])
    fusion_discount = 1 / (1 + math.log(max(1, float(memory["source_count"]))))
    decay_rate = config.base_decay_rate * fusion_discount * math.exp(-config.importance_sensitivity * importance)
    shape = config.long_term_shape if memory["memory_layer"] == "long_term" else config.short_term_shape
    return _unit(float(memory["strength"]) * math.exp(-decay_rate * elapsed_days**shape))


def reinforced_strength(current_strength: float, recent_access_count: int, config: FadeConfig) -> float:
    gain = config.reinforcement_amount * (1 - current_strength) * math.exp(-recent_access_count / config.reinforcement_saturation)
    return _unit(current_strength + gain)


def choose_memory_layer(current_layer: str, importance: float, config: FadeConfig) -> str:
    if current_layer == "short_term" and importance >= config.promote_threshold:
        return "long_term"
    if current_layer == "long_term" and importance < config.demote_threshold:
        return "short_term"
    return current_layer


class LifecycleRepository(Protocol):
    def get_memory(self, memory_id: str) -> dict[str, Any] | None: ...
    def get_memory_access_times(self, memory_id: str) -> list[str]: ...
    def record_memory_access(self, memory_id: str, accessed_at: str) -> Any: ...
    def update_memory_lifecycle(self, memory_id: str, **values: Any) -> dict[str, Any] | None: ...
    def get_memories_for_lifecycle(self) -> list[dict[str, Any]]: ...


class FadeMemoryService:
    def __init__(self, repository: LifecycleRepository, *, config: FadeConfig | None = None, clock: Callable[[], str | datetime] | None = None) -> None:
        self.repository = repository
        self.config = config or FadeConfig.from_env()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def reinforce(self, memory_id: str, *, now: str | datetime | None = None, source_increment: bool = False) -> dict[str, Any] | None:
        memory = self.repository.get_memory(memory_id)
        if not self.config.enabled or not _is_active(memory) or not _has_lifecycle_state(memory):
            return memory
        instant = _iso(now or self.clock())
        access_times = self.repository.get_memory_access_times(memory_id)
        cutoff = _timestamp(instant).timestamp() * 1000 - self.config.reinforcement_window_days * MILLISECONDS_PER_DAY
        recent_access_count = sum(_timestamp(value).timestamp() * 1000 >= cutoff for value in access_times)
        importance = memory_importance(memory, relevance=1, weighted_accesses=weighted_access_count(access_times, instant, self.config.access_decay_per_day), now=instant, config=self.config)
        strength = reinforced_strength(decayed_strength(memory, importance=importance, now=instant, config=self.config), recent_access_count, self.config)
        self.repository.update_memory_lifecycle(memory_id, strength=strength, memory_layer=choose_memory_layer(memory["memory_layer"], importance, self.config), source_count=int(memory["source_count"]) + int(source_increment), now=instant)
        self.repository.record_memory_access(memory_id, instant)
        return self.repository.get_memory(memory_id)

    def rank_search_hits(self, hits: Sequence[Mapping[str, Any]], *, limit: int | None = None, reinforce: bool = True, now: str | datetime | None = None) -> list[dict[str, Any]]:
        selected_limit = len(hits) if limit is None else limit
        if not self.config.enabled:
            return [dict(hit) for hit in hits[:selected_limit]]
        instant = _iso(now or self.clock())
        active: list[dict[str, Any]] = []
        for index, hit in enumerate(hits):
            memory = self.repository.get_memory(str(hit["id"]))
            if not _is_active(memory):
                continue
            relevance = 1 if len(hits) <= 1 else 1 - index / len(hits)
            if not _has_lifecycle_state(memory):
                active.append({**hit, "fadeScore": relevance, "fadeStrength": None, "fadeImportance": None})
                continue
            access_times = self.repository.get_memory_access_times(memory["id"])
            importance = memory_importance(memory, relevance=relevance, weighted_accesses=weighted_access_count(access_times, instant, self.config.access_decay_per_day), now=instant, config=self.config)
            strength = decayed_strength(memory, importance=importance, now=instant, config=self.config)
            active.append({**hit, "fadeScore": 0.60 * relevance + 0.25 * strength + 0.15 * importance, "fadeStrength": strength, "fadeImportance": importance})
        active.sort(key=lambda hit: (-hit["fadeScore"], -hit["score"]))
        selected = active[:selected_limit]
        if reinforce:
            for hit in selected:
                self.reinforce(str(hit["id"]), now=instant)
        return selected

    def maintain(self, *, now: str | datetime | None = None, delete_memory_vector: Callable[[str], Any] | None = None) -> dict[str, int]:
        result = {"decayed": 0, "promoted": 0, "demoted": 0, "pruned": 0}
        if not self.config.enabled:
            return result
        instant = _iso(now or self.clock())
        for memory in self.repository.get_memories_for_lifecycle():
            access_times = self.repository.get_memory_access_times(memory["id"])
            importance = memory_importance(memory, relevance=0, weighted_accesses=weighted_access_count(access_times, instant, self.config.access_decay_per_day), now=instant, config=self.config)
            strength = decayed_strength(memory, importance=importance, now=instant, config=self.config)
            layer = choose_memory_layer(memory["memory_layer"], importance, self.config)
            status = "pruned" if strength < self.config.prune_threshold else "active"
            self.repository.update_memory_lifecycle(memory["id"], strength=strength, memory_layer=layer, status=status, now=instant)
            result["decayed"] += 1
            if layer != memory["memory_layer"]:
                result["promoted" if layer == "long_term" else "demoted"] += 1
            if status == "pruned":
                result["pruned"] += 1
                if delete_memory_vector:
                    delete_memory_vector(memory["id"])
        return result


def _is_active(memory: Mapping[str, Any] | None) -> bool:
    return bool(memory) and (memory.get("lifecycle_status") is None or memory.get("lifecycle_status") == "active")


def _has_lifecycle_state(memory: Mapping[str, Any] | None) -> bool:
    if not memory:
        return False
    return all(isinstance(memory.get(field), (int, float)) and not isinstance(memory.get(field), bool) and math.isfinite(memory[field]) for field in ("strength", "importance_bias", "source_count")) and isinstance(memory.get("memory_layer"), str) and bool(memory.get("strength_updated_at"))
