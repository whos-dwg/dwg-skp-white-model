"""Plan graphic evidence for swing leaves, frames and repeated opening symbols."""
from __future__ import annotations

import math
import re
from collections import defaultdict

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import polygon_parts as parts, source_plane, xy
from dwg_semantic.recognition.plan_geometry import geometry_in_axis_frame as _local, shape_of, stable_id
from dwg_semantic.recognition.source_entities import _source


def quarter_swing(arc):
    center = arc.get("center_world") or arc.get("center")
    start = arc.get("start_world") or arc.get("start")
    end = arc.get("end_world") or arc.get("end")
    samples = arc.get("curve_points_world") or arc.get("curve_points") or []
    if samples:
        start, end = start or samples[0], end or samples[-1]
    if center is None or start is None or end is None:
        return None
    try:
        hinge, first, last = map(xy, (center, start, end))
        sample_points = [xy(sample) for sample in samples]
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for point in (hinge, first, last, *sample_points) for value in point):
        return None
    radius, other = math.dist(hinge, first), math.dist(hinge, last)
    if radius < 100 or abs(radius - other) > radius * .04:
        return None
    unit_dot = sum((a - h) * (b - h) for h, a, b in zip(hinge, first, last)) / (radius * other)
    if abs(unit_dot) > math.sin(math.radians(8)):
        return None
    if "start_angle" in arc and "end_angle" in arc and not samples:
        sweep = (arc["end_angle"] - arc["start_angle"]) % math.tau
        if abs(sweep - math.pi / 2) > math.radians(8):
            return None
    # Orthogonal endpoints can also belong to a 270-degree arc.
    if any(math.dist(p, first) > radius * 1.47 or math.dist(p, last) > radius * 1.47 for p in sample_points):
        return None
    return hinge, (first, last), radius


def graphic_scope(index, key, *, tag_position=None):
    plane = index.planes[key] if tag_position is None else source_plane({"vertices_world": [tag_position]})
    elevation = plane["plane_z_mm"]
    return _source(index.by_id[key]), round(elevation, 6) if elevation is not None else None


def graphic_groups(index, active, walls, settings):
    """Find local connected symbols on any layer, around real wall material."""
    if not walls:
        return
    host_shapes = [shape_of(row) for row in walls]
    hosts = STRtree(host_shapes)
    host_ids = {key for row in walls for key in row["source_entity_ids"]}
    limit = settings.get("maximum_opening_component_extent_mm", 12000)
    recess = settings["maximum_frame_recess_mm"]
    groups = defaultdict(list)
    for key in sorted(active - host_ids):
        entity = index.by_id[key]
        if entity.get("type") not in {"LINE", "POLYLINE", "LWPOLYLINE", "ARC"}:
            continue
        lines = index.lines_by_id[key]
        if not lines or index.planes[key]["nonplanar"]:
            continue
        swing = quarter_swing(entity) if entity["type"] == "ARC" else None
        # A CAD swing arc may omit the radial leaf line. Its measured center
        # still connects the arc to the hinge jamb for source grouping.
        links = [LineString([swing[0], end]) for end in swing[1]] if swing else []
        shape = unary_union([*lines, *links])
        x0, y0, x1, y1 = shape.bounds
        if max(x1 - x0, y1 - y0) > limit or not len(hosts.query(
                shape, predicate="dwithin", distance=max(recess, min(limit / 2, 2400)))):
            continue
        groups[graphic_scope(index, key)].append((key, shape))
    connection = settings.get("door_assembly_connection_mm", 150) / 2
    for entries in groups.values():
        tree = STRtree([shape for _, shape in entries])
        for zone in parts(unary_union([shape.buffer(connection) for _, shape in entries])):
            ids = {entries[i][0] for i in tree.query(zone, predicate="intersects")}
            x0, y0, x1, y1 = zone.bounds
            if ids and max(x1 - x0, y1 - y0) <= limit + 2 * connection:
                yield ids


def straight_graphics(index, ids):
    for key in sorted(ids):
        entity = index.by_id[key]
        vertices = entity.get("vertices_world") or entity.get("vertices") or []
        if (entity.get("type") in {"LINE", "LWPOLYLINE", "POLYLINE"}
                and not any(entity.get("bulges") or [])
                and not any(isinstance(vertex, dict) and vertex.get("bulge") for vertex in vertices)):
            yield from ((key, line) for line in index.lines_by_id[key])


def frame_evidence(lines, axis, tolerance):
    """Measure full-span parallel tracks and transverse jambs/mullions."""
    span = math.dist(*axis)
    tracks = defaultdict(list)
    crosspieces = []
    grid = max(tolerance, 2)
    for key, line in lines:
        a, b = _local(line, axis).coords
        dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
        if dx >= 10 and dy <= grid and max(abs(a[1]), abs(b[1])) <= 300:
            tracks[round((a[1] + b[1]) / (2 * grid))].append((min(a[0], b[0]), max(a[0], b[0]), key))
        elif dy >= 5 and dx <= grid and min(abs(a[1]), abs(b[1])) <= 300:
            crosspieces.append(((a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1]), key))
    full = {}
    for offset, intervals in tracks.items():
        end = max(10, span * .04)
        ids = set()
        for lo, hi, key in sorted(intervals):
            if lo > end + grid * 2:
                break
            if hi >= 0 and lo <= span and hi >= end - grid * 2:
                ids.add(key)
                end = max(end, hi)
        if ids and end >= span - max(10, span * .04):
            full[offset * grid] = ids
    stations = sorted(full)
    spanning = len(stations) >= 2 and stations[-1] - stations[0] >= 4
    mullions = set()
    if spanning:
        for station, low, high, _ in crosspieces:
            if span * .04 < station < span * .96 and sum(low - grid <= p <= high + grid for p in stations) >= 2:
                mullions.add(round(station / grid) * grid)
    jamb_ids = sorted({key for station, _, _, key in crosspieces
                       if min(abs(station), abs(span - station)) <= max(20, span * .04)})
    # One thick mullion often has two drawn faces.
    sorted_mullions = sorted(mullions)
    panels = 1 + bool(sorted_mullions) + sum(b - a > 35 for a, b in zip(sorted_mullions, sorted_mullions[1:]))
    return {"continuous_frame": spanning, "track_offsets_mm": stations,
            "track_source_entity_ids": sorted(set().union(*full.values())),
            "jamb_source_entity_ids": jamb_ids, "mullion_stations_mm": sorted_mullions,
            "panel_count": panels if spanning else 0}


def _tag_type(raw):
    text = raw.strip().casefold()
    if re.search(r"(?:full[\s-]*height|floor[\s-]*to[\s-]*ceiling)\s*(?:glaz\w*|window)|落地窗", text):
        return "full_height_glazing"
    if re.fullmatch(r"(?:window|win|w|窗)\s*[-–]?\s*\d+[a-z]?", text) or text in {"window", "窗"}:
        return "window"
    if re.fullmatch(r"(?:door|d|門|门)\s*[-–]?\s*\d+[a-z]?", text) or text in {"door", "門", "门"}:
        return "door"
    schedule_mark = re.fullmatch(r"[a-z]{1,2}([dw])\s*[-–]?\s*\d+[a-z]?", text)
    if schedule_mark:
        return {"d": "door", "w": "window"}[schedule_mark[1]]
    return None


def _signature(index, row):
    axis = row["axis_world_mm"]
    span = math.dist(*axis)
    if span <= 0:
        return None
    # Keep actual dimensions and subdivision positions, but allow mirrored symbols.
    segments = [tuple(_local(line, axis).coords) for _, line in straight_graphics(index, row["source_entity_ids"])]
    if not segments:
        return None
    return min(tuple(sorted({tuple(sorted((round((span - x if reflect else x) / 2),
                                          round(y * normal / 2)) for x, y in points))
                             for points in segments}))
               for reflect in (False, True) for normal in (-1, 1))


def apply_opening_tags(index, active, rows, settings):
    """Associate unique nearby labels and propagate only unambiguous templates."""
    candidates = [row for row in rows if row.get("axis_world_mm") and row.get("clearance_footprint")]
    if not candidates:
        return
    shapes = [shape_of(row["clearance_footprint"]) for row in candidates]
    tree = STRtree(shapes)
    scopes = [graphic_scope(index, row["source_entity_ids"][0]) for row in candidates]
    labels = defaultdict(list)
    for key in sorted(active):
        entity = index.by_id[key]
        if entity.get("type") not in {"TEXT", "MTEXT", "ATTRIB", "ATTRIBUTE"}:
            continue
        tag = str(entity.get("text") or entity.get("text_string") or "")
        kind = _tag_type(tag)
        position = entity.get("position_world") or entity.get("position") or entity.get("insertion_point")
        if not kind or position is None:
            continue
        point = Point(xy(position))
        search = settings["door_host_search_mm"]
        hits = sorted((shapes[i].distance(point), int(i)) for i in tree.query(point, predicate="dwithin", distance=search)
                      if scopes[i] == graphic_scope(index, key, tag_position=position))
        if hits and (len(hits) == 1 or hits[1][0] - hits[0][0] > 20):
            labels[hits[0][1]].append((kind, key, tag))
    templates = defaultdict(list)
    signatures = {}
    for i, row in enumerate(candidates):
        choices = labels[i]
        kinds = {kind for kind, _, _ in choices}
        signature = _signature(index, row)
        if not choices and (signature is None or len(signature) < 3):
            continue
        signatures[i] = (scopes[i], signature)
        if len(kinds) != 1:
            continue
        kind = next(iter(kinds))
        if row.get("graphic_evidence", {}).get("casement_swing_in_frame") and kind == "door":
            continue
        row["opening_type"] = kind
        row.setdefault("graphic_evidence", {})["explicit_tags"] = [
            {"source_entity_id": key, "text": tag} for _, key, tag in choices]
        if signatures[i][1] is not None:
            templates[signatures[i]].append((kind, row))
    for i, row in enumerate(candidates):
        matches = templates.get(signatures.get(i), [])
        kinds = {kind for kind, _ in matches}
        if labels[i] or len(kinds) != 1:
            continue
        kind = next(iter(kinds))
        if kind == "door" and row.get("graphic_evidence", {}).get("casement_swing_in_frame"):
            continue
        row["opening_type"] = kind
        row.setdefault("graphic_evidence", {})["matched_tagged_template"] = {
            "opening_ids": sorted(other["id"] for _, other in matches),
            "tag_source_entity_ids": sorted({tag["source_entity_id"] for _, other in matches
                                             for tag in other["graphic_evidence"]["explicit_tags"]})}
    for row in candidates:
        if row["opening_type"] == "window" and row.get("graphic_evidence", {}).get("panel_count", 0) > 1:
            row["semantic_subrole"] = "multi_panel_window"
        elif row.get("semantic_subrole") == "multi_panel_window":
            row.pop("semantic_subrole")


def bind_graphic_opening_evidence(source_rows, assemblies, facade_references):
    """Keep source inventory traceable while distinguishing reference roles."""
    references = {key: row["id"] for row in facade_references for key in row["source_entity_ids"]}
    by_source = defaultdict(list)
    for row in assemblies:
        if row["opening_type"] == "door_or_window" or not row.get("graphic_evidence"):
            continue
        for key in [*row["source_entity_ids"], row.get("source_container_entity_id"),
                    *row.get("source_container_entity_ids", [])]:
            if key:
                by_source[key].append(row)
    for row in source_rows:
        keys = set(row.get("source_entity_ids", []))
        matches = {candidate["id"]: candidate for key in keys for candidate in by_source[key]}
        if keys and keys <= references.keys():
            row.update(opening_type="reference", opening_role_status="facade_reference_candidate",
                       facade_reference_candidate_ids=sorted({references[key] for key in keys}))
        elif matches and len({candidate["opening_type"] for candidate in matches.values()}) == 1:
            row.update(opening_type=next(iter(matches.values()))["opening_type"],
                       opening_role_status="graphic_evidence", opening_assembly_ids=sorted(matches))
