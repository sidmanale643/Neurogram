"""Node-compatible brain-region comparison helpers."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from .region_anchors import get_region_anchor
from .region_mapper import get_region_contributions


def diff_regions(left_regions: Iterable[Mapping[str, Any]], right_regions: Iterable[Mapping[str, Any]], left_extraction: Mapping[str, Any] | None = None, right_extraction: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return the region rows emitted by Node's structural comparison."""
    def normalize(items: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for item in items or []:
            hemispheres = item.get("hemispheres") or {}
            result[str(item.get("region"))] = {
                "weight": _finite(item.get("weight")),
                "left": _nullable(hemispheres.get("left")),
                "right": _nullable(hemispheres.get("right")),
            }
        return result

    left, right = normalize(left_regions), normalize(right_regions)
    left_reasons = _group(get_region_contributions(left_extraction or {}))
    right_reasons = _group(get_region_contributions(right_extraction or {}))
    rows = []
    for region in sorted(left.keys() | right.keys()):
        left_value, right_value = left.get(region), right.get(region)
        anchor = get_region_anchor(region) or {}
        rows.append({
            "region": region,
            "label": anchor.get("label", _humanize(region)),
            "role": anchor.get("role", ""),
            "left": left_value,
            "right": right_value,
            "leftReasons": _describe(left_reasons.get(region, [])),
            "rightReasons": _describe(right_reasons.get(region, [])),
            "delta": {
                "weight": _subtract(right_value, left_value, "weight"),
                "leftHemisphere": _subtract(right_value, left_value, "left"),
                "rightHemisphere": _subtract(right_value, left_value, "right"),
            },
        })
    return rows


def build_activation_analysis(left_extraction: Mapping[str, Any] | None, right_extraction: Mapping[str, Any] | None, regions: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    left_dominant, right_dominant = _dominant_type(left_extraction or {}), _dominant_type(right_extraction or {})
    changed = sorted((row for row in regions if abs(_finite((row.get("delta") or {}).get("weight"))) >= .005), key=lambda row: (-abs(_finite((row.get("delta") or {}).get("weight"))), str(row.get("region") or "")))
    findings = [{
        "region": row["region"], "label": row["label"], "role": row["role"],
        "leftWeight": (row.get("left") or {}).get("weight"), "rightWeight": (row.get("right") or {}).get("weight"),
        "delta": (row.get("delta") or {}).get("weight"), "explanation": _explain(row),
        "leftReasons": row["leftReasons"], "rightReasons": row["rightReasons"],
    } for row in changed]
    if left_dominant and right_dominant:
        type_comparison = f"The left memory is weighted most as {left_dominant['type']} ({_percent(left_dominant['weight'])}), while the right is weighted most as {right_dominant['type']} ({_percent(right_dominant['weight'])})."
    else:
        type_comparison = "One or both memories lack a dominant extracted memory type."
    shifts = [f"{row['label']} is {_points(abs(_finite((row.get('delta') or {}).get('weight'))))} higher on the {'right' if _finite((row.get('delta') or {}).get('weight')) > 0 else 'left'}" for row in changed[:3]]
    return {
        "summary": type_comparison + (f" The largest activation shifts are: {'; '.join(shifts)}." if shifts else " Their activation profiles are nearly the same."),
        "findings": findings,
        "notes": [
            "Region percentages preserve each area's mapped signal strength. They do not need to add up to 100%.",
            "Emotion mapping uses extracted emotional type weight plus intensity, arousal, and extraction confidence. Positive or negative valence does not by itself select a different region.",
            "These values explain Atlas's mapping heuristic; they are not measured neural activity or literal storage locations.",
        ],
    }


def _group(contributions: Iterable[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for contribution in contributions:
        grouped.setdefault(str(contribution["region"]), []).append(contribution)
    return grouped


def _describe(contributions: list[Mapping[str, Any]]) -> list[str]:
    result = []
    for item in sorted(contributions, key=lambda contribution: -_finite(contribution.get("amount"))):
        if item.get("source") == "type":
            result.append(f"{_capitalize(item.get('type'))} type at {_percent(item.get('typeWeight'))}, with {_percent(item.get('ruleWeight'))} of that signal mapped here")
        elif item.get("source") == "emotion":
            result.append(f'"{item.get("label")}" at {_percent(item.get("intensity"))} intensity and {_percent(item.get("arousal"))} arousal, with {_percent(item.get("ruleWeight"))} of that signal mapped here')
        else:
            result.append(f'Physical action "{item.get("action")}" adds a motor signal')
    return result


def _dominant_type(extraction: Mapping[str, Any]) -> Mapping[str, Any] | None:
    types = extraction.get("types") or []
    return sorted(types, key=lambda item: (-_finite(item.get("weight")), str(item.get("type") or "")))[0] if types else None


def _explain(region: Mapping[str, Any]) -> str:
    delta = (region.get("delta") or {}).get("weight")
    if delta is None:
        side = "left" if region.get("left") else "right"
        return f"{region['label']} is present only in the {side} memory's mapped profile."
    if abs(_finite(delta)) < .005:
        return f"Both memories have nearly the same activation for {region['label']}."
    side = "right" if delta > 0 else "left"
    reasons = region.get("rightReasons" if side == "right" else "leftReasons") or []
    reason = f" The strongest mapped reason on that side is {_lowercase_first(reasons[0])}." if reasons else ""
    return f"{region['label']} is {_points(abs(_finite(delta)))} higher in the {side} memory.{reason}"


def _finite(value: Any) -> float:
    try: number = float(value)
    except (TypeError, ValueError): return 0.0
    return number if math.isfinite(number) else 0.0
def _nullable(value: Any) -> float | None:
    if value is None: return None
    try: number = float(value)
    except (TypeError, ValueError): return None
    return number if math.isfinite(number) else None
def _subtract(right: Mapping[str, Any] | None, left: Mapping[str, Any] | None, key: str) -> float | None:
    return None if not right or not left or right[key] is None or left[key] is None else right[key] - left[key]
def _percent(value: Any) -> str: return f"{round(_finite(value) * 100)}%"
def _points(value: Any) -> str: return f"{round(_finite(value) * 100)} percentage points"
def _humanize(value: str) -> str: return re.sub(r"([a-z])([A-Z])", r"\1 \2", str(value or "")).capitalize()
def _capitalize(value: Any) -> str:
    text = str(value or ""); return text[:1].upper() + text[1:]
def _lowercase_first(value: Any) -> str:
    text = str(value or ""); return text[:1].lower() + text[1:]
