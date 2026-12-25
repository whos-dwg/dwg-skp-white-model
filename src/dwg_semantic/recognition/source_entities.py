"""Normalized CAD model rows and stable source identities."""
from __future__ import annotations

from collections import defaultdict

from dwg_semantic.core.primitives import entity_key


def _entities(document):
    direct = [e for e in document.get("entities", []) if e.get("owner_block", e.get("space", "*Model_Space")) in ("*Model_Space", "Model", "model", "MODEL_SPACE")]
    resolved = [e for e in document.get("resolved_instances", []) if e.get("root_space", "*Model_Space") == "*Model_Space"]
    # INSERT is a container when resolved children exist, not another footprint.
    prefixes = {(_source(e), str(e.get("instance_path", "")).split("/")[0]) for e in resolved}
    container_types = {"INSERT", "BLOCK_REFERENCE"}
    direct = [e for e in direct if not (str(e.get("type", "")).upper() in container_types and (_source(e), str(e.get("handle"))) in prefixes)]
    leaf_paths = defaultdict(set)
    all_paths = defaultdict(set)
    for entity in resolved:
        source, path = _source(entity), str(entity.get("instance_path") or "")
        all_paths[source].add(path)
        if str(entity.get("type", "")).upper() not in container_types:
            leaf_paths[source].add(path)
    materialized = []
    for entity in resolved:
        if str(entity.get("type", "")).upper() in container_types:
            source, path = _source(entity), str(entity.get("instance_path") or "")
            # Native extraction includes the container at its own full path,
            # while its primitive children share that path. Deeper containers
            # add another /handle. Unresolved empty containers stay reviewable.
            has_descendants = path in leaf_paths[source] or (bool(path) and any(candidate.startswith(path + "/") for candidate in all_paths[source]))
            if has_descendants:
                continue
        materialized.append(entity)
    seen = set()
    output = []
    for entity in direct + materialized:
        key = entity_key(entity)
        if key in seen:
            continue
        seen.add(key)
        output.append(entity)
    return output


def model_entities(document: dict) -> list[dict]:
    """Source primitives and unresolved containers considered for model review.

    Inventory, preview and preparation share this function so resolved block
    containers cannot accidentally become duplicate solids or false blockers.
    """
    return _entities(document)


def _source(entity):
    return str(entity.get("source_file") or entity.get("source_document_id") or entity.get("source_id") or "source")
