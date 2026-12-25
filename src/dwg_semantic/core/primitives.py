"""Deterministic encodings and low-level CAD/geometry values."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      allow_nan=False, separators=(",", ":"))


def json_sha256(value) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def entity_key(entity):
    """Stable per-instance identity; repeated INSERT handles never collapse."""
    explicit = entity.get("entity_id") or entity.get("id")
    if explicit:
        return str(explicit)
    identity = [entity.get("source_file") or entity.get("source_id") or "source",
                entity.get("instance_path") or "", entity.get("source_handle") or entity.get("handle") or ""]
    return "entity:" + json_sha256(identity)[:24]


def is_number(value) -> bool:
    return isinstance(value, (float, int)) and not isinstance(value, bool)


def finite_number(value) -> bool:
    try:
        return is_number(value) and math.isfinite(value)
    except OverflowError:
        return False


def coerce_number(value, label="value") -> float:
    """Convert numeric input, including strings accepted by existing schemas."""
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a number")
    return float(value)


def as_finite_number(value, label="value", *, positive=False) -> float:
    result = coerce_number(value, label)
    if not finite_number(result) or (positive and result <= 0):
        requirement = "positive " if positive else ""
        raise ValueError(f"{label} must be a finite {requirement}number")
    return result


def polygon_parts(shape, kind="Polygon", *, recursive=True):
    """Flatten nonempty components of the requested Shapely geometry type."""
    if shape is None or shape.is_empty:
        return []
    if shape.geom_type == kind:
        return [shape]
    children = getattr(shape, "geoms", ())
    if not recursive:
        return [child for child in children if child.geom_type == kind and not child.is_empty]
    return [part for child in children for part in polygon_parts(child, kind)]


def encode_polygon(polygon, *, ring_coordinates=None) -> dict:
    """Serialize open rings while preserving the supplied ring order."""
    def coordinates(ring):
        return [list(point) for point in ring.coords[:-1]]

    ring_coordinates = ring_coordinates or coordinates
    return {"outer": ring_coordinates(polygon.exterior),
            "holes": [ring_coordinates(ring) for ring in polygon.interiors]}


def encode_polygon_parts(geometry):
    from shapely.geometry.polygon import orient

    rows = []
    for polygon in sorted(polygon_parts(geometry), key=lambda part: part.normalize().wkb_hex):
        rows.append(encode_polygon(orient(polygon.normalize(), sign=1)))
    return rows[0] if len(rows) == 1 else {"parts": rows}


def digest_file(path: Path | str) -> str:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def xy(point):
    point = point.get("point", point) if isinstance(point, dict) else point
    return (float(point["x"]), float(point["y"])) if isinstance(point, dict) else (float(point[0]), float(point[1]))


def layer_of(entity, policy="effective", *, use_original_fallback=False):
    original = str(entity.get("original_layer", entity.get("layer", "0")))
    if original in {"0", "Layer0"} and policy == "effective":
        fallback = original if use_original_fallback else "0"
        return str(entity.get("effective_layer", entity.get("layer", fallback)))
    return original


def raw_layer(entity, policy):
    """Resolve layers using the model payload's historical fallback."""
    return layer_of(entity, policy, use_original_fallback=True)


def _plane_elevations(points, default_z, normal):
    elevations = []
    for point in points or ():
        point = point.get("point", point) if isinstance(point, dict) else point
        if isinstance(point, dict):
            z = point.get("z", default_z)
        else:
            z = point[2] if len(point) > 2 else default_z
        elevations.append(as_finite_number(z, "source Z"))
    low, high = (min(elevations), max(elevations)) if elevations else (default_z, default_z)
    tilted = bool(normal) and any(abs(coordinate) > 1e-8 for coordinate in _point(normal))
    nonplanar = high - low > .01 or tilted
    return low, high, nonplanar


MAX_AUTO_PROJECT_Z_MM = .2
_PLAN_LINE_TYPES = {"LINE", "LWPOLYLINE", "POLYLINE", "ARC"}


def _micro_z_projection(entity, low, high):
    deviation = max(abs(low), abs(high))
    if (entity.get("type") in _PLAN_LINE_TYPES and not entity.get("boundary_truncated")
            and 0 < deviation <= MAX_AUTO_PROJECT_Z_MM):
        return {"original_z_range_mm": [low, high], "max_deviation_mm": deviation,
                "projected_z_mm": 0}
    return None


def plan_projection_warning(entities):
    rows = []
    for entity in entities:
        if entity.get("type") not in _PLAN_LINE_TYPES:
            continue
        try:
            projection = source_plane(entity).get("source_z_projection")
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if projection:
            rows.append({"entity_id": entity_key(entity), **projection})
    if rows:
        rows.sort(key=lambda row: row["entity_id"])
        return {"code": "plan_micro_z_auto_projected", "max_auto_project_z_mm": MAX_AUTO_PROJECT_Z_MM,
                "max_deviation_mm": max(row["max_deviation_mm"] for row in rows),
                "source_entity_ids": [row["entity_id"] for row in rows], "entities": rows}
    return None


def source_plane(entity):
    fields = ("curve_points_world", "vertices_world", "curve_points", "vertices")
    points = next((entity[key] for key in fields if entity.get(key)), None)
    if not points:
        points = ([entity[key] for key in ("start_world", "end_world", "center_world") if entity.get(key)]
                  or [entity[key] for key in ("start", "end", "center") if entity.get(key)])
    if entity.get("boundary_truncated"):
        extents = entity.get("world_extents") or entity.get("local_extents") or {}
        points = [extents[key] for key in ("min", "max") if key in extents]
    elif not points and entity.get("boundary_loops"):
        points = [p for loop in entity["boundary_loops"] for p in loop.get("vertices_world", loop.get("vertices", []))]
        points += [p for loop in entity["boundary_loops"] for curve in loop.get("curves", [])
                   for p in curve.get("curve_points_world", curve.get("curve_points", []))]
    if not points and entity.get("segments"):
        points = [p for segment in entity["segments"] for key in ("start", "end")
                  if (p := segment.get(f"{key}_world") or segment.get(key)) is not None]
    normal = entity.get("normal_world") or entity.get("normal") or entity.get("extrusion")
    elevation = entity.get("elevation", 0) if points else 0
    if isinstance(elevation, dict):
        elevation = elevation.get("z", 0)
    low, high, nonplanar = _plane_elevations(points, as_finite_number(elevation, "source elevation"), normal)
    projection = _micro_z_projection(entity, low, high) if points and len(points) > 1 else None
    if projection is not None:
        return {"z_range_mm": [0, 0], "plane_z_mm": 0, "nonplanar": False,
                "polyline_kind": entity.get("polyline_kind"), "source_z_projection": projection}
    return {"z_range_mm": [low, high], "plane_z_mm": None if nonplanar else low,
            "nonplanar": nonplanar, "polyline_kind": entity.get("polyline_kind")}


def _point(value):
    value = value.get("point", value) if isinstance(value, dict) else value
    point = [float(value["x"]), float(value["y"])] if isinstance(value, dict) else [float(value[0]), float(value[1])]
    if not all(math.isfinite(number) for number in point):
        raise ValueError("Nonfinite source coordinate")
    return point


def _source_layers(entity, policy):
    layers = entity.get("source_layers")
    # A single source layer must follow the original/effective policy even when
    # a normalization backend also emits an effective-layer array.
    return [str(layer) for layer in layers] if layers and len(layers) > 1 else [raw_layer(entity, policy)]


def _source_plane(entity):
    """Describe horizontal CAD elevation without silently flattening 3D plans."""
    if entity.get("type") in _PLAN_LINE_TYPES:
        plane = source_plane(entity)
        provenance = {"source_plane_z_mm": plane["plane_z_mm"], "source_z_range_mm": plane["z_range_mm"],
                      "source_nonplanar": plane["nonplanar"]}
        if "source_z_projection" in plane:
            provenance["source_z_projection"] = plane["source_z_projection"]
        return provenance
    default_z = entity.get("elevation", 0)
    if isinstance(default_z, dict):
        default_z = default_z.get("z", 0)
    default_z = as_finite_number(default_z, "source elevation")
    points = entity.get("curve_points_world") or entity.get("vertices_world") or entity.get("curve_points") or entity.get("vertices")
    if not points:
        points = [entity[key] for key in ["start_world", "end_world"] if entity.get(key)]
    if not points:
        points = [entity[key] for key in ["start", "end", "center_world", "center", "position_world", "position"] if entity.get(key)]
    normal = entity.get("normal_world") or entity.get("normal") or entity.get("extrusion")
    low, high, nonplanar = _plane_elevations(points, default_z, normal)
    return {"source_plane_z_mm": None if nonplanar else low,
            "source_z_range_mm": [low, high], "source_nonplanar": nonplanar}
