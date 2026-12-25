"""Inventory source layers before model preparation."""
from __future__ import annotations

from collections import Counter, defaultdict


def _model_entities(document: dict) -> list[dict]:
    from dwg_semantic.recognition.source_entities import model_entities
    return model_entities(document)


def inventory_layers(document: dict, classification: dict) -> list[dict]:
    suggestions: dict[str, set[str]] = defaultdict(set)
    names = {"architectural_walls": "architectural_wall", "structural_walls": "structural_wall", "columns": "column", "curtain_envelopes": "curtain", "curtain_accessories": "curtain_accessory", "openings": "opening"}
    for name, category in names.items():
        for component in classification.get("components", {}).get(name, []):
            layers = component.get("source_layers") or [component.get("source_layer")]
            for layer in layers:
                if layer is not None:
                    suggestions[str(layer)].add(category)
    for component in classification.get("components", {}).get("material_footprints", []):
        for layer in component.get("source_layers", []):
            suggestions[str(layer)].add(component["category"])
    for item in classification.get("audits", {}).get("ignored_fire_protection_objects", []):
        layer = item.get("source_layer")
        if layer is not None:
            suggestions[str(layer)].add("exclude")
    inventory: dict[str, dict] = {}
    for entity in _model_entities(document):
        original = str(entity.get("original_layer", entity.get("layer", "0")))
        effective = str(entity.get("effective_layer") or entity.get("layer") or "0")
        layer = effective if original in {"0", "Layer0"} else original
        item = inventory.setdefault(layer, {"layer": layer, "count": 0, "types": Counter(), "original_layers": set(), "sample_ids": [], "source_files": set()})
        item["count"] += 1
        item["types"][str(entity.get("type") or "UNKNOWN")] += 1
        item["original_layers"].add(str(entity.get("original_layer", entity.get("layer", "0"))))
        item["source_files"].add(str(entity.get("source_file") or document.get("intake", {}).get("source_path") or ""))
        if len(item["sample_ids"]) < 8:
            item["sample_ids"].append(str(entity.get("entity_id") or entity.get("source_id") or entity.get("id") or entity.get("handle") or entity.get("source_handle") or ""))
    result = []
    for layer, item in sorted(inventory.items()):
        options = sorted(suggestions[layer])
        if not options and set(item["types"]) <= {"TEXT", "MTEXT", "DIMENSION", "HATCH", "LEADER", "MLEADER", "POINT"}:
            options = ["reference"]
        item.update(types=dict(item["types"]), original_layers=sorted(item["original_layers"]), source_files=sorted(item["source_files"]), suggested_categories=options, mixed=len(options) > 1)
        result.append(item)
    return result
