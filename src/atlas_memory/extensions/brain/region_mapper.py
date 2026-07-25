"""The version 3 region heuristic, ported without normalization changes."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

REGION_MAPPING_VERSION = 3
REGION_NAMES = (
    "hippocampus", "prefrontal", "associationCortex", "temporalCortex",
    "basalGanglia", "cerebellum", "motorCortex", "amygdala", "insula",
    "entorhinal", "parietalCortex",
)
MIN_REGION_ACTIVATION = 0.02
_RULES = {
    "episodic": {"hippocampus": .65, "prefrontal": .2, "associationCortex": .15},
    "semantic": {"temporalCortex": .55, "associationCortex": .35, "prefrontal": .1},
    "procedural": {"basalGanglia": .45, "cerebellum": .35, "motorCortex": .2},
    "emotional": {"amygdala": .5, "insula": .25, "prefrontal": .15, "hippocampus": .1},
    "spatial": {"hippocampus": .4, "entorhinal": .3, "parietalCortex": .3},
    "working": {"prefrontal": .6, "parietalCortex": .4},
}
_EMOTION_RULE = {"amygdala": .65, "insula": .35}
_PHYSICAL_ACTION = re.compile(r"\b(?:climb|climbed|climbing|crawl|crawled|crawling|dance|danced|dancing|drive|drove|driving|exercise|exercised|exercising|grab|grabbed|grabbing|jump|jumped|jumping|kick|kicked|kicking|lift|lifted|lifting|move|moved|moving|play|played|playing|pull|pulled|pulling|push|pushed|pushing|ride|rode|riding|run|ran|running|swim|swam|swimming|throw|threw|throwing|walk|walked|walking|write|wrote|writing)\b", re.I)


def _unit(value: Any) -> float:
    try: number = float(value)
    except (TypeError, ValueError): return 0.0
    return max(0.0, min(1.0, number)) if math.isfinite(number) else 0.0


def _items(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, Sequence) and not isinstance(value, str) else []


def merge_semantic_and_cognitive(semantic: Mapping[str, Any] | None = None, cognitive: Mapping[str, Any] | None = None) -> dict[str, Any]:
    semantic, cognitive = semantic or {}, cognitive or {}
    return {**semantic, "types": _items(semantic.get("types")), "actions": list(semantic.get("actions") or []) if isinstance(semantic.get("actions"), Sequence) and not isinstance(semantic.get("actions"), str) else [], "emotions": _items(cognitive.get("emotions")), "contentCues": _items(cognitive.get("contentCues")), "salience": _unit(cognitive.get("salience"))}


def _normalized(extraction: Mapping[str, Any] | None) -> dict[str, Any]:
    value = extraction or {}
    return {**value, "types": _items(value.get("types")), "actions": list(value.get("actions") or []) if isinstance(value.get("actions"), Sequence) and not isinstance(value.get("actions"), str) else [], "emotions": _items(value.get("emotions")), "contentCues": _items(value.get("contentCues"))}


def get_hippocampal_laterality(extraction: Mapping[str, Any] | None) -> dict[str, Any]:
    value = _normalized(extraction)
    cues = [cue for cue in value["contentCues"] if _unit(cue.get("weight")) > 0 and _unit(cue.get("confidence")) > 0]
    verbal = [cue for cue in cues if cue.get("kind") == "verbal"]
    spatial = [cue for cue in cues if cue.get("kind") == "spatial"]
    signal = lambda entries: max((_unit(item.get("weight")) * _unit(item.get("confidence")) for item in entries), default=0.0)
    verbal_signal = signal(verbal)
    spatial_signal = max(max((_unit(item.get("weight")) for item in value["types"] if item.get("type") == "spatial"), default=0.0), signal(spatial))
    bias = max(-.15, min(.15, .15 * (spatial_signal - verbal_signal)))
    return {"leftShare": .5 - bias, "rightShare": .5 + bias, "verbalSignal": verbal_signal, "spatialSignal": spatial_signal, "cues": [*verbal, *spatial]}


def get_region_contributions(extraction: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    value, contributions = _normalized(extraction), []
    for item in value["types"]:
        kind, weight = item.get("type"), _unit(item.get("weight")); rule = _RULES.get(kind)
        if not rule or weight <= 0: continue
        contributions.extend({"region": region, "source": "type", "type": kind, "typeWeight": weight, "ruleWeight": rule_weight, "amount": weight * rule_weight} for region, rule_weight in rule.items())
    for emotion in value["emotions"]:
        intensity, arousal = _unit(emotion.get("intensity")), _unit(emotion.get("arousal")); confidence = 1.0 if emotion.get("confidence") is None else _unit(emotion.get("confidence"))
        activation = intensity * confidence * (.35 + arousal * .65)
        if activation > 0: contributions.extend({"region": region, "source": "emotion", "label": emotion.get("label"), "intensity": intensity, "arousal": arousal, "confidence": confidence, "ruleWeight": rule_weight, "amount": activation * rule_weight} for region, rule_weight in _EMOTION_RULE.items())
    action = next((item for item in value["actions"] if isinstance(item, str) and _PHYSICAL_ACTION.search(item)), None)
    if action: contributions.append({"region": "motorCortex", "source": "action", "action": action, "amount": .2})
    return contributions


def map_extraction_to_regions(extraction: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    value, totals = _normalized(extraction), {}
    for item in get_region_contributions(value):
        region, amount = item["region"], _unit(item["amount"])
        if amount > 0: totals[region] = 1 - (1 - totals.get(region, 0.0)) * (1 - amount)
    laterality = get_hippocampal_laterality(value)
    result = []
    for region, weight in totals.items():
        if weight < MIN_REGION_ACTIVATION: continue
        activation: dict[str, Any] = {"region": region, "weight": weight}
        if region == "hippocampus":
            left = weight * laterality["leftShare"]; activation["hemispheres"] = {"left": left, "right": weight - left}
        result.append(activation)
    return sorted(result, key=lambda item: (-item["weight"], item["region"]))


def map_semantic_to_regions(semantic: Mapping[str, Any] | None) -> list[dict[str, Any]]: return map_extraction_to_regions(semantic)
def map_semantic_and_cognitive_to_regions(semantic: Mapping[str, Any] | None, cognitive: Mapping[str, Any] | None) -> list[dict[str, Any]]: return map_extraction_to_regions(merge_semantic_and_cognitive(semantic, cognitive))
