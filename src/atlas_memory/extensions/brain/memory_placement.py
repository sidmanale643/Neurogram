"""Deterministic, renderer-neutral memory-node placement."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

from .region_anchors import get_region_anchor

_BRAIN_RADIUS, _MIN_INSET, _INSET_RANGE, _MIN_TANGENT, _TANGENT_RANGE = 1.95, .34, .14, .04, .14


def get_dominant_region(regions: Iterable[Mapping[str, Any]] | None) -> str | None:
    valid = [item for item in regions or [] if get_region_anchor(str(item.get("region"))) and isinstance(item.get("weight"), (int, float)) and math.isfinite(item["weight"])]
    return min(valid, key=lambda item: (-item["weight"], str(item["region"]))) ["region"] if valid else None


def calculate_memory_position(memory_id: str, regions: Iterable[Mapping[str, Any]] | None) -> tuple[float, float, float] | None:
    entries = list(regions or []); region = get_dominant_region(entries)
    activation = next((item for item in entries if item.get("region") == region), None)
    return calculate_region_position(memory_id, region, _activation_anchor(activation)) if region else None


def calculate_region_position(memory_id: str, region: str, position_override: tuple[float, float, float] | None = None) -> tuple[float, float, float] | None:
    anchor = get_region_anchor(region)
    if not anchor: return None
    origin = tuple(position_override or anchor["position"]); outward = _normalize(origin)
    reference = (0., 1., 0.) if abs(outward[1]) < .9 else (1., 0., 0.)
    tangent_a, tangent_b = _normalize(_cross(outward, reference)), _cross(outward, _normalize(_cross(outward, reference)))
    angle = _hash_unit(f"{memory_id}:{region}:angle") * math.tau
    tangent_distance = _MIN_TANGENT + _hash_unit(f"{memory_id}:{region}:distance") * _TANGENT_RANGE
    inset = _MIN_INSET + _hash_unit(f"{memory_id}:{region}:inset") * _INSET_RANGE
    point = tuple(origin[i] - outward[i] * inset + tangent_a[i] * math.cos(angle) * tangent_distance + tangent_b[i] * math.sin(angle) * tangent_distance for i in range(3))
    length = math.hypot(*point)
    return point if length <= _BRAIN_RADIUS else tuple(value * _BRAIN_RADIUS / length for value in point)


def create_memory_node_state(memories: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    state = {}
    for memory in memories:
        activations = sorted((item for item in memory.get("regions", []) if get_region_anchor(str(item.get("region"))) and isinstance(item.get("weight"), (int, float)) and math.isfinite(item["weight"]) and item["weight"] > 0), key=lambda item: (-item["weight"], str(item["region"])))
        if activations:
            core = dict(activations[0]); core["position"] = calculate_memory_position(str(memory["id"]), activations)
            state[str(memory["id"])] = {"core": core, "activations": [{**item, "isDominant": index == 0} for index, item in enumerate(activations)]}
    return state


def _activation_anchor(activation: Mapping[str, Any] | None) -> tuple[float, float, float] | None:
    if not activation or activation.get("region") != "hippocampus": return None
    anchor = get_region_anchor("hippocampus"); hemispheres = activation.get("hemispheres") or {}; left, right = hemispheres.get("left"), hemispheres.get("right")
    if not isinstance(left, (int, float)) or not isinstance(right, (int, float)) or left + right <= 0: return anchor["position"]
    return tuple(anchor["hemispherePositions"]["left"][i] * left / (left + right) + anchor["hemispherePositions"]["right"][i] * right / (left + right) for i in range(3))
def _hash_unit(value: str) -> float:
    hash_value = 2166136261
    for char in value:
        hash_value ^= ord(char); hash_value = (hash_value * 16777619) & 0xFFFFFFFF
    return hash_value / 4294967296
def _normalize(value: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.hypot(*value); return tuple(item / length for item in value)
def _cross(left: tuple[float, float, float], right: tuple[float, float, float]) -> tuple[float, float, float]: return (left[1]*right[2]-left[2]*right[1], left[2]*right[0]-left[0]*right[2], left[0]*right[1]-left[1]*right[0])
