"""Verify jamb returns and head material against a measured opening throat."""
from __future__ import annotations

from shapely.geometry import box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.recognition.opening_recognition import _local, _world
from dwg_semantic.recognition.plan_geometry import shape_of


def capture_unit(record, opening, axis, measured, hosts):
    """Capture both wall flanks before subtraction, using the host throat."""
    original = record.get("opening_assembly_audit", {}).get("host_audit") or {}
    if (record.get("opening_type") or record.get("config", {}).get("opening_type")) not in {
            "door", "sliding_door", "folding_door"}:
        return None
    # Prefer the source throat. A later cut cannot establish a narrower
    # replacement bearing just by making the original wall disappear.
    proof = measured if measured.get("native_common_arrangement_evidence") else original if original.get("footprint") else measured
    if not proof.get("footprint") or not proof.get("host_source_entity_ids"):
        return None
    throat = shape_of(proof["footprint"])
    x0, y0, x1, y1 = _local(throat, axis).bounds
    depth = y1 - y0
    tolerance = max(.1, (proof.get("source_bound_local_alignment_decision") or {}).get("tolerance_mm", 0))
    head = record["base_z_mm"] + record["height_mm"]
    original_ids = set(proof["host_source_entity_ids"])
    adjacent = []
    for group, shape in hosts:
        low, high = group.get("source_host_vertical_extent_mm",
                              (group["base_z_mm"], group["base_z_mm"] + group["height_mm"]))
        if shape.distance(throat) <= .6:
            adjacent.append((group, shape, low, high))
    flanks = []
    for side, near, far in (("left", x0, x0 - depth * 2), ("right", x1, x1 + depth * 2)):
        region = _world(box(min(near, far), y0 - depth, max(near, far), y1 + depth), axis)
        bearing = _world(box(min(near, far), y0, max(near, far), y1), axis)
        members = [(group, shape.intersection(region), low, high) for group, shape, low, high in adjacent]
        members = [(group, shape, low, high) for group, shape, low, high in members if shape.area > .1]
        flanks.append((side, bearing, members))
    top = min((high for _, _, _, high in adjacent), default=head)
    return {"opening_id": record["id"], "opening_source_entity_ids": record["source_entity_ids"],
            "adjacent_wall_source_entity_ids": sorted(original_ids | {
                key for _, _, members in flanks for group, _, _, _ in members for key in group["source_entity_ids"]}),
            "clearance": opening, "throat": throat, "flanks": flanks,
            "horizontal_tolerance_mm": tolerance,
            "base": record["base_z_mm"], "head": head, "top": top}


def overtrim_failures(unit):
    excess = unit["clearance"].difference(unit["throat"].buffer(unit["horizontal_tolerance_mm"]))
    return [{"role": "jamb", "side": side, "reason": "clearance_extends_past_measured_throat"}
            for side, bearing, members in unit["flanks"]
            if excess.intersection(bearing).area > .1 or any(excess.intersection(shape).area > .1
                                                              for _, shape, _, _ in members)]


def audit_units(units, groups):
    """Check final XY coverage throughout each required Z interval."""
    if not units:
        return []
    materials = [row for row in groups if row["category"] in {"architectural_wall", "structural_wall", "column", "curtain"}]
    shapes = [shape_of(row) for row in materials]
    tree = STRtree(shapes)

    def loss(shape, bottom, top):
        if shape.is_empty or top - bottom <= .001:
            return 0
        candidates = []
        levels = {bottom, top}
        for i in tree.query(shape, predicate="intersects"):
            row = materials[i]
            lo = max(bottom, row["base_z_mm"])
            hi = min(top, row["base_z_mm"] + row["height_mm"])
            if hi - lo > .001:
                candidates.append((lo, hi, shapes[i]))
                levels.update((lo, hi))
        levels = sorted(levels)
        return max((shape.difference(unary_union([p for lo, hi, p in candidates
                                                 if lo <= a + .001 and hi >= b - .001])).area
                    for a, b in zip(levels, levels[1:]) if b - a > .001), default=0)

    audits = []
    for unit in units:
        failures = overtrim_failures(unit)
        for side, bearing, members in unit["flanks"]:
            if not any(shape.intersection(bearing).area > .1 for _, shape, _, _ in members):
                failures.append({"role": "jamb", "side": side, "reason": "source_wall_bearing_missing"})
            for group, shape, low, high in members:
                # The snapshot is already sliced by any earlier opening. Use
                # that member's real Z extent for preservation checks.
                low = max(low, unit["base"], group["base_z_mm"])
                high = min(high, unit["head"], group["base_z_mm"] + group["height_mm"])
                missing = loss(shape, low, high)
                if missing > .1:
                    failures.append({"role": "jamb_or_return", "side": side, "missing_area_mm2": missing,
                                     "wall_source_entity_ids": group["source_entity_ids"]})
        missing = loss(unit["throat"], unit["head"], unit["top"])
        if missing > .1:
            failures.append({"role": "lintel", "reason": "missing_head_wall_material", "missing_area_mm2": missing})
        audits.append({key: unit[key] for key in ("opening_id", "opening_source_entity_ids",
                                                  "adjacent_wall_source_entity_ids")} |
                      {"status": "blocked" if failures else "preserved", "failures": failures})
    return audits
