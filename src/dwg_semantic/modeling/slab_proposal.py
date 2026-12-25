"""Source-bound slab review candidates and draft decision edits."""
from collections import defaultdict
from copy import deepcopy
from math import atan, atan2, dist, pi, remainder
from pathlib import Path
from statistics import median

from shapely import line_merge, shortest_line
from shapely.geometry import Point, Polygon
from shapely.ops import polygonize, polygonize_full, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.decision_edit import PATCH_SCHEMA
from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, encode_polygon, polygon_parts, xy
from dwg_semantic.core.workflow_io import _read, _source_freshness, _write, _write_bytes_if_changed
from dwg_semantic.geometry.mesh_union import shape
from dwg_semantic.recognition.network_config import source_role_layers
from dwg_semantic.recognition.plan_geometry import (
    SourceIndex, active_plan_ids, hatch_profiles, matches, node_linework, stable_id,
)
from dwg_semantic.recognition.recognition_settings import DEFAULTS
from dwg_semantic.recognition.rules import nonstructural_layer
from dwg_semantic.recognition.slab_recognition import (
    _closed_polygon, _same_source_plane, penetration_candidates, recognize_slab_openings,
)
from dwg_semantic.recognition.slab_rules import SLAB_REGION_LAYER
from dwg_semantic.recognition.slabs import prepare_slab_review


VERTICAL_CATEGORIES = {"architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory"}


def _scalloped_polyline(entity):
    if entity.get("type") not in {"LWPOLYLINE", "POLYLINE"}:
        return False
    vertices = entity.get("vertices") or entity.get("vertices_world") or []
    if len(vertices) < 6:
        return False
    bulges = entity.get("bulges") or []
    ends = vertices[1:] + (vertices[:1] if entity.get("closed") else [])
    segments = []
    for i, (v, w) in enumerate(zip(vertices, ends)):
        a, b = xy(v), xy(w)
        bulge = bulges[i] if i < len(bulges) else 0
        if isinstance(v, dict):
            bulge = v.get("bulge", bulge)
        segments.append((bulge, dist(a, b), atan2(b[1] - a[1], b[0] - a[0])))
    arcs = [(b, chord) for b, chord, _ in segments if abs(b) > 1e-6 and chord > 0]
    if len(arcs) < max(6, len(ends) * .8) or any(b * arcs[0][0] < 0 for b, _ in arcs):
        return False
    chord_scale = median(chord for _, chord in arcs)
    repetitive = sum(abs(b) >= .25 and .5 * chord_scale <= chord <= 2 * chord_scale for b, chord in arcs)
    if repetitive < max(6, len(arcs) * .75):
        return False
    # Tangent circular arcs meet smoothly. Scallops reverse direction sharply
    # at a majority of their joins, including those of an open cloud chain.
    successors = segments[1:] + (segments[:1] if entity.get("closed") else [])
    corners = sum(abs(remainder(next_angle - angle - 2 * (atan(b) + atan(next_b)), 2 * pi)) >= pi / 6
                  for (b, _, angle), (next_b, _, next_angle) in zip(segments, successors)
                  if b * next_b > 0)
    return corners >= len(arcs) / 2


def _revision_cloud_ids(index, active):
    clouds = {key for key in active if _scalloped_polyline(index.by_id[key])}
    # Exploded clouds use independent native arcs. Follow same-radius arcs
    # end to start and require a cusp at each join, rather than a tangent.
    start = defaultdict(list)
    end = {}
    for key in sorted(active):
        entity = index.by_id[key]
        lines = index.lines_by_id[key]
        radius = entity.get("radius") or 0
        if entity.get("type") != "ARC" or not lines or radius <= 0:
            continue
        a, b = lines[0].coords
        c, d = lines[-1].coords
        z = _plane(index, [key])
        if dist(a, d) < .65 * radius or z is None:
            continue
        start[z].append((key, radius, Point(a), atan2(b[1] - a[1], b[0] - a[0])))
        end[key] = (radius, Point(d), atan2(d[1] - c[1], d[0] - c[0]))
    for arcs in start.values():
        tree = STRtree([point for _, _, point, _ in arcs])
        neighbors = defaultdict(set)
        for key, _, _, _ in arcs:
            radius, point, angle = end[key]
            for i in tree.query(point, predicate="dwithin", distance=index.precision):
                other, other_radius, _, other_angle = arcs[i]
                if (key != other and .8 <= radius / other_radius <= 1.25
                        and abs(remainder(other_angle - angle, 2 * pi)) >= pi / 6):
                    neighbors[key].add(other)
                    neighbors[other].add(key)
        remaining = set(neighbors)
        while remaining:
            chain = set()
            pending = [remaining.pop()]
            while pending:
                key = pending.pop()
                chain.add(key)
                fresh = neighbors[key] & remaining
                pending.extend(fresh)
                remaining -= fresh
            if len(chain) >= 6 and all(len(neighbors[key]) <= 2 for key in chain):
                clouds.update(chain)
    return clouds


def read_preview_inputs(job, document_path=None):
    job = Path(job).resolve()
    document = _read(job / "document.json")
    if document_path is not None:
        fresh = _read(document_path)
        if fresh.get("intake", {}).get("source_sha256") != document.get("intake", {}).get("source_sha256"):
            raise WorkflowError("樓板註記與平面分類必須來自相同版本的來源。")
        document = fresh
    issues = _source_freshness(document)
    if issues:
        raise WorkflowError("；".join(issues))
    if document["intake"].get("blockers") or document["intake"].get("units") != "mm":
        raise WorkflowError("樓板提案及預覽需要完整且已正規化為 mm 的來源。")
    from dwg_semantic.recognition.source_profiles import load_job_rules
    rules = load_job_rules(job)
    return document, _read(job / "classification.json"), _read(job / "decisions.json"), rules


def source_verticals(automatic, index, decisions, active):
    rows = [(category, row) for category, records in (
        ("wall", automatic.get("wall_materials", [])), ("column", automatic.get("columns", [])),
        ("curtain", [section for system in automatic.get("facade_systems", [])
                     for section in system.get("sections", [])]))
            for row in records if row.get("footprint") and set(row.get("source_entity_ids", [])) & active]
    recognized = {key for _, row in rows for key in row["source_entity_ids"]}
    for key in sorted(active - recognized):
        layer = decisions.get("layer_mapping", {}).get(index.layers[key], {})
        decision = {**layer, **decisions.get("object_overrides", {}).get(key, {})}
        category = decision.get("category")
        if category not in VERTICAL_CATEGORIES or not decision.get("footprint_confirmed"):
            continue
        polygon = _closed_polygon(index, key)
        if polygon is not None:
            role = "wall" if category.endswith("_wall") else category
            rows.append((role, {"id": key, "source_entity_ids": [key], "footprint": encode_polygon(polygon)}))
    return rows


def _plane(index, ids):
    planes = {round(index.planes[key]["plane_z_mm"], 6) for key in ids
              if key in index.planes and not index.planes[key]["nonplanar"]}
    return next(iter(planes)) if len(planes) == 1 else None


def _penetration_sources(index, active, rules, automatic, verticals):
    config = automatic.get("source_network_config", {})
    roles = source_role_layers(sorted({index.layers[key] for key in active}), rules)
    columns = set(config.get("column_layers", roles["column_layers"]))
    graphic_layers = set().union(*(config.get(f"{role}_layers", roles[f"{role}_layers"])
                                   for role in ("window", "door", "railing", "elevator", "stair")))
    semantics = rules.get("layer_semantics", {})
    wall_terms = semantics.get("architectural_wall", []) + semantics.get("structural", [])
    block_terms = semantics.get("opening", []) + semantics.get("curtain", []) + semantics.get("sanitary", [])
    occupied_ids = {key for _, row in verticals for key in row["source_entity_ids"]}
    profile_rows = [(row.get("source_plane_z_mm", _plane(index, row["source_entity_ids"])), shape(row["footprint"]))
                    for role, row in verticals if role == "column"]
    inserts = defaultdict(list)
    for key in active:
        path = index.by_id[key].get("instance_path")
        if path:
            inserts[path].append(key)
    graphic_inserts = set()
    for path, keys in inserts.items():
        types = {index.by_id[key]["type"] for key in keys}
        if ("CIRCLE" in types and types & {"ATTRIB", "ATTDEF"}
                and types <= {"CIRCLE", "ATTRIB", "ATTDEF", "TEXT", "MTEXT"}):
            graphic_inserts.add(path)
            continue
        curved = [key for key in keys if index.by_id[key]["type"] in {"ARC", "ELLIPSE", "SPLINE"}
                  or any(index.by_id[key].get("bulges") or [])]
        if len(curved) < 3 or 2 * len(curved) < len(keys):
            continue
        geometry = unary_union([line for key in keys for line in index.lines_by_id[key]])
        if not geometry.is_empty:
            x0, y0, x1, y1 = geometry.bounds
            if max(x1 - x0, y1 - y0) <= 2 * DEFAULTS["maximum_wall_hydraulic_width_mm"]:
                graphic_inserts.add(path)
    outlines = set()
    for key in sorted(active):
        entity = index.by_id[key]
        layer = index.layers[key]
        if layer in columns:
            polygon = _closed_polygon(index, key)
            if polygon is not None:
                profile_rows.append((_plane(index, [key]), polygon))
        if entity.get("type") == "HATCH" and (entity.get("solid_fill") or entity.get("pattern_name") == "SOLID"):
            polygons, _ = hatch_profiles(entity, index.precision)
            profile_rows.extend((_plane(index, [key]), shape(profile["footprint"])) for profile in polygons)
        if (layer in columns or layer in graphic_layers or key in occupied_ids
                or matches(layer, wall_terms) or matches(layer, semantics.get("wall_finish", []))):
            continue
        if entity.get("instance_path") in graphic_inserts or index.named_system(entity, block_terms):
            continue
        outlines.add(key)
    return outlines, profile_rows


def _contact_bridges(network, precision, reach):
    """Connect short gaps between measured perimeter segments on one plane."""
    segments = [edge for edge in polygon_parts(network, "LineString") if edge.length >= reach]
    spatial = STRtree(segments)
    for i, edge in enumerate(segments):
        for j in spatial.query(edge, predicate="dwithin", distance=reach):
            if j <= i:
                continue
            bridge = shortest_line(edge, segments[j])
            if bridge.length > precision:
                yield bridge


def _paired_edge_bridges(lines, precision, gap_limit, spacing_limit):
    """Bridge a wider break when both sides of a boundary show the same gap."""
    segments = [line for line in lines if line.length >= gap_limit]
    spatial = STRtree(segments)
    gaps = []
    for i, edge in enumerate(segments):
        for j in spatial.query(edge, predicate="dwithin", distance=gap_limit):
            if j <= i:
                continue
            other = segments[j]
            bridge = shortest_line(edge, other)
            if bridge.length <= spacing_limit:
                continue
            # A narrow oriented rectangle proves the two edges are collinear,
            # rather than merely separated by the width of a profile.
            span = edge.length + other.length + bridge.length
            if unary_union([edge, other]).convex_hull.area > 2 * precision * span:
                continue
            gaps.append(bridge.normalize())
    spatial = STRtree(gaps)
    for i, gap in enumerate(gaps):
        a, b = gap.coords
        for j in spatial.query(gap, predicate="dwithin", distance=spacing_limit):
            c, d = gaps[j].coords
            if j != i and 4 * precision < gap.distance(gaps[j]) and max(dist(a, c), dist(b, d)) <= spacing_limit:
                if abs(gap.length - gaps[j].length) <= 4 * precision:
                    yield gap
                    break


def _perimeters(index, classification, decisions, rules, automatic, active, verticals, openings, boundary_layers):
    components = classification.get("components", {})
    config = automatic.get("source_network_config", {})
    recognized_layers = source_role_layers(sorted({index.layers[key] for key in active}), rules)
    layers = set(boundary_layers)
    layers.update(config.get("boundary_layers", recognized_layers["boundary_layers"]))
    layers.update(config.get("railing_layers", recognized_layers["railing_layers"]))
    boundary_ids = {key for key in active if index.layers[key] in layers}
    layers.update(config.get("window_layers", recognized_layers["window_layers"]))
    layers.update(config.get("column_layers", recognized_layers["column_layers"]))
    semantics = rules.get("layer_semantics", {})
    wall_terms = semantics.get("architectural_wall", []) + semantics.get("structural", [])
    layers.update(layer for layer in set(index.layers.values())
                  if matches(layer, wall_terms) and not matches(layer, semantics.get("wall_finish", []))
                  and not SLAB_REGION_LAYER.search(layer))
    layers.update(layer for layer, row in decisions.get("layer_mapping", {}).items()
                  if row.get("footprint_confirmed") is True and row.get("category") in VERTICAL_CATEGORIES | {"slab"})
    ids = {key for key in active if index.layers[key] in layers
           and index.by_id[key].get("type") in {"LINE", "LWPOLYLINE", "POLYLINE"}}
    boundary_ids.update(key for row in components.get("curtain_envelopes", []) for key in row.get("source_entity_ids", []))
    for row in [*classification.get("audits", {}).get("source_profile_review_requests", []),
                *automatic.get("layer_conflict_requests", [])]:
        if row.get("boundary_source_entity_id"):
            boundary_ids.add(row["boundary_source_entity_id"])
        if row.get("suggested_role") == "slab_boundary":
            boundary_ids.update(row["source_entity_ids"])
    ids.update(boundary_ids)
    settings = {**DEFAULTS, **automatic.get("settings", {})}
    wall_radius = settings["maximum_wall_inradius_mm"]
    by_plane = defaultdict(set)
    for key in sorted(ids & active):
        z = _plane(index, [key])
        if z is not None:
            by_plane[z].add(key)
    material = defaultdict(list)
    for row in [*(row for _, row in verticals), *automatic.get("curtain_accessories", []), *openings]:
        outline = row.get("footprint") or row.get("clearance_footprint")
        refs = set(row.get("source_entity_ids", [])) & active
        z = row.get("source_plane_z_mm")
        if z is None:
            z = _plane(index, refs)
        if outline and refs and z is not None:
            material[round(z, 6)].append((shape(outline), refs))
    perimeters, unclosed = [], []
    plane_context = {}
    for z in sorted(set(by_plane) | set(material)):
        native_ids = by_plane[z]
        footprints = material[z]
        lines = [line for key in sorted(native_ids) for line in index.lines_by_id[key]]
        lines.extend(ring for polygon, _ in footprints for part in polygon_parts(polygon)
                     for ring in (part.exterior, *part.interiors))
        material_polygons = [polygon for polygon, _ in footprints]
        occupied = unary_union(material_polygons).buffer(index.precision)
        material_index = STRtree(material_polygons)
        network = node_linework(lines, index.precision)
        recess = settings["maximum_frame_recess_mm"]
        paired_lines = [line for key in sorted(native_ids & boundary_ids) for line in index.lines_by_id[key]]
        bridges = [
            *_contact_bridges(network, index.precision, recess),
            *_paired_edge_bridges(paired_lines, index.precision, settings["door_host_search_mm"] + 2 * recess, recess),
        ]
        noded = node_linework([*polygon_parts(network, "LineString"), *bridges], index.precision)
        faces, cuts, dangles, _ = polygonize_full(polygon_parts(noded, "LineString"))
        faces = polygon_parts(faces)
        free_cells = [face for face in faces if face.intersection(occupied).area < .1 * face.area]
        plane_context[z] = (occupied, free_cells)
        gross = unary_union([Polygon(face.exterior) for face in faces])
        gross_margin = gross.buffer(index.precision)
        open_edges = [line for geometry in (cuts, dangles) for line in polygon_parts(geometry, "LineString")
                      if line.length >= wall_radius and not gross_margin.covers(line)]
        open_ids = index.refs(unary_union(open_edges), boundary_ids & native_ids)
        if open_ids:
            unclosed.append({"source_plane_z_mm": z, "source_entity_ids": open_ids})
        for part in sorted(polygon_parts(gross), key=lambda p: p.bounds):
            outline = Polygon(part.exterior).normalize()
            # An isolated wall or column closes on itself but encloses no slab domain.
            interior = outline.difference(occupied)
            if interior.area <= index.precision**2:
                continue
            refs = set(index.refs(outline.boundary, native_ids))
            # An enclosure derived from material must have room-scale clear
            # space. Explicit boundary roles also support narrow slab edges.
            if not any(index.layers[key] in boundary_layers for key in refs) and interior.buffer(-wall_radius).is_empty:
                continue
            support = outline.boundary.buffer(index.precision)
            for candidate in material_index.query(outline.boundary, predicate="dwithin", distance=index.precision):
                polygon, keys = footprints[candidate]
                if polygon.boundary.intersection(support).length > index.precision:
                    refs.update(keys)
            if refs:
                region = _region(outline, refs, z, "SLAB-PROPOSAL")
                trace_bridges = [bridge for bridge in bridges if bridge.intersection(support).length > .5 * bridge.length]
                new_edges = line_merge(unary_union(trace_bridges).difference(network))
                region["perimeter_gap_bridges_mm"] = [
                    list(bridge.coords) for bridge in polygon_parts(new_edges, "LineString")
                    if bridge.length > index.precision]
                perimeters.append(region)
    return perimeters, plane_context, unclosed


def _region(polygon, ids, z, prefix):
    return {"id": stable_id(prefix, [str(z), *ids], polygon), "footprint": encode_polygon(polygon),
            "bounds_mm": list(polygon.bounds), "area_mm2": polygon.area,
            "source_plane_z_mm": z, "source_entity_ids": sorted(ids)}


def _drop_candidates(index, active, perimeter, annotation_rows, occupied):
    polygon = shape(perimeter["footprint"])
    z = perimeter["source_plane_z_mm"]
    locations = []
    for note in annotation_rows:
        if (note["excluded_from_slab_parameters"] or not {"level_change_note", "level_change_candidate"}.intersection(note["roles"])
                or _plane(index, [note["entity_id"]]) not in (None, z)):
            continue
        tips = [Point(xy(line["start_world"])) for line in note["leader_lines"] if line.get("start_world")]
        positions = tips or ([Point(note["position_mm"])] if note["position_mm"] else [])
        locations.extend((note, point) for point in positions if polygon.covers(point))
    if not locations:
        return []
    tolerance = index.precision
    ids = {index.line_ids[i] for i in index.tree.query(polygon, predicate="intersects")
           if index.line_ids[i] in active and _plane(index, [index.line_ids[i]]) == z}
    # Explicit closed contours and multi-entity rings both enter the same noded network.
    rings = {}
    for face in polygonize(node_linework([line for key in sorted(ids) for line in index.lines_by_id[key]], tolerance)):
        for ring in (face.exterior, *face.interiors):
            region = Polygon(ring).simplify(0).normalize()
            if (polygon.covers(region) and region.boundary.intersection(polygon.boundary).length <= tolerance
                    and not occupied.covers(region)):
                rings[region.wkb_hex] = region
    candidates = {}
    for note, point in locations:
        enclosures = [region for region in rings.values() if region.covers(point)]
        region = min(enclosures, key=lambda region: (region.area, region.wkb_hex), default=None)
        signature = region.wkb_hex if region is not None else point.wkb_hex
        if signature not in candidates:
            refs = index.refs(region.boundary, ids) if region is not None else []
            candidates[signature] = _region(region, refs, z, "SLAB-DROP") if region is not None else {
                "id": stable_id("SLAB-DROP-LOCATOR", [str(z)], point), "position_mm": list(point.coords[0]),
                "source_plane_z_mm": z, "source_entity_ids": []}
            candidates[signature].update(locator_only=region is None, annotation_source_ids=[], annotations=[])
        row = candidates[signature]
        if note["entity_id"] not in row["annotation_source_ids"]:
            row["annotation_source_ids"].append(note["entity_id"])
            row["annotations"].append({k: note[k] for k in ("entity_id", "roles", "levels")})
    return sorted(candidates.values(), key=lambda row: row["id"])


def prepare_proposal(document, classification, decisions, rules, *, elevation_unit=None, boundary_layers=(), index=None):
    automatic = classification.get("automatic_plan") or {}
    settings = {**DEFAULTS, **automatic.get("settings", {})}
    index = index if index is not None else SourceIndex(document, precision=settings["precision_mm"])
    active = {key for key in active_plan_ids(index, classification)
              if not nonstructural_layer(index.layers[key], rules)}
    annotations = _revision_cloud_ids(index, active)
    active -= annotations
    slabs = decisions.get("slabs") or {}
    if slabs.get("source_sha256") not in (None, document["intake"].get("source_sha256")):
        raise WorkflowError("樓板草稿與目前的 DWG 來源版本不符。")
    recognized = automatic.get("slab_openings")
    needs_recognition = recognized is None or bool(slabs.get("region_overrides"))
    evidence = prepare_slab_review(document, classification, elevation_unit=elevation_unit, slab_decisions=slabs,
                                   include_automatic_recognition=False, _recognition_index=index,
                                   rules=rules, _annotations_only=not needs_recognition)
    if needs_recognition:
        recognized = recognize_slab_openings(index, active, settings, evidence, slab_decisions=slabs)
    verticals = [(role, row) for role, row in source_verticals(automatic, index, decisions, active)
                 if not annotations.intersection(row["source_entity_ids"]) and not (
                     role == "wall" and all(SLAB_REGION_LAYER.search(index.layers.get(key, ""))
                                            for key in row["source_entity_ids"]))]
    openings = [row for row in automatic.get("door_assemblies", []) if row.get("clearance_footprint")
                and not annotations.intersection(row.get("host_audit", {}).get("host_source_entity_ids", []))]
    outline_ids, column_profiles = _penetration_sources(index, active, rules, automatic, verticals)
    perimeters, plane_context, unclosed = _perimeters(
        index, classification, decisions, rules, automatic, active, verticals, openings, boundary_layers)
    for row in perimeters:
        row["origin"] = "traced"
    for system in slabs.get("systems", []):
        if not system.get("extent"):
            continue
        for part in polygon_parts(shape(system["extent"])):
            ids = system.get("source_entity_ids", [])
            z = system.get("source_plane_z_mm", _plane(index, ids))
            region = _region(Polygon(part.exterior), ids, z, "ACTIVE-SLAB")
            region.update(origin="decision", system_id=system["id"])
            perimeters.append(region)
    outlines = [shape(row["footprint"]) for row in perimeters]
    declared_zones = [(system.get("source_plane_z_mm", _plane(index, system.get("source_entity_ids", []))),
                       shape(zone["footprint"])) for system in slabs.get("systems", [])
                      for zone in system.get("zones", []) if zone.get("footprint")]
    slab_boundaries = [(row["source_plane_z_mm"], extent) for row, extent in zip(perimeters, outlines)]
    scoped_candidates = {}
    for slab, extent in zip(perimeters, outlines):
        z = slab["source_plane_z_mm"]
        scope = (z, extent.normalize().wkb_hex)
        if scope not in scoped_candidates:
            occupied, cells = plane_context.get(z, (Polygon(), ()))
            boundaries = [polygon for plane, polygon in (*slab_boundaries, *declared_zones)
                          if z is None or plane is None or _same_source_plane(z, plane)]
            drops = _drop_candidates(index, active, slab, evidence["annotations"], occupied) if z is not None else []
            drop_shapes = [shape(row["footprint"]) for row in drops if not row["locator_only"]]
            candidates = penetration_candidates(index, active, extent, recognized, source_plane=z, occupied=occupied,
                                                slab_boundaries=[*boundaries, *drop_shapes],
                                                outline_ids=outline_ids, column_profiles=column_profiles,
                                                minimum_stair_width=settings["maximum_wall_inradius_mm"],
                                                boundary_cells=cells,
                                                mark_search=settings["symbol_boundary_search_mm"],
                                                excluded_source_ids=annotations)
            scoped_candidates[scope] = drops, candidates
        drops, candidates = scoped_candidates[scope]
        candidates = [dict(row) for row in candidates]
        for hole in candidates:
            polygon = shape(hole["footprint"])
            hole["area_mm2"] = polygon.area
            hole["area_basis"] = "locator_bounds" if hole["locator_only"] else "source_boundary"
            hole["drop_conflict_ids"] = [drop["id"] for drop in drops if drop.get("footprint")
                                         and shape(drop["footprint"]).intersection(polygon).area > index.precision**2]
        slab.update(penetrations=sorted(candidates, key=lambda row: (row["bounds_mm"], row["id"])), drop_zones=drops,
                    boundary_source_layers=sorted({index.layers[key] for key in slab["source_entity_ids"] if key in index.layers}))
    unique = {hole["id"]: hole for slab in perimeters for hole in slab["penetrations"]}
    numbers = {row["id"]: f"H{i:02d}" for i, row in enumerate(
        sorted(unique.values(), key=lambda row: (row["bounds_mm"], row["id"])), 1)}
    for slab in perimeters:
        for hole in slab["penetrations"]:
            hole["candidate_id"] = hole["id"]
            hole["id"] = numbers[hole["candidate_id"]]
    unclosed_envelopes = [row["id"] for row in automatic.get("facade_systems", [])
                          if row.get("perimeter_audit", {}).get("status") == "perimeter_closure_requires_review"]
    return {"schema": "dwg-slab-proposal-v1", "status": "proposal_ready" if perimeters else "no_closed_perimeter",
            "source_sha256": document["intake"].get("source_sha256"), "units": "mm", "approval_granted": False,
            "unclosed_envelope_ids": unclosed_envelopes,
            "unclosed_boundary_sources": unclosed,
            "revision_cloud_source_entity_ids": sorted(annotations),
            "slabs": perimeters, "counts": {"perimeters": len(perimeters), "penetrations": len(numbers),
                                           "drop_zones": len({row["id"] for slab in perimeters for row in slab["drop_zones"]})}}


def _draft_patch(proposal, decisions, expected_decisions_file_sha256):
    config = deepcopy(decisions.get("slabs") or {})
    systems = {row["id"]: row for row in config.get("systems", [])}
    existing = [(row["source_plane_z_mm"], shape(row["footprint"])) for row in proposal["slabs"]
                if row["origin"] == "decision"]
    changed = False
    for slab in proposal["slabs"]:
        target = slab.get("system_id", slab["id"])
        if target not in systems:
            if any(z in (None, slab["source_plane_z_mm"]) and shape(slab["footprint"]).intersection(part).area > 0
                   for z, part in existing):
                continue
            systems[target] = {"id": target, "role": None, "extent": slab["footprint"],
                               **{key: slab[key] for key in ("source_entity_ids", "source_plane_z_mm", "boundary_source_layers")},
                               "assembly_mode": "whole_uniform_thickness", "default_top_z_mm": None,
                               "default_thickness_mm": 200, "annotation_source_ids": [], "openings": [], "zones": [],
                               "evidence": "Source-supported perimeter proposal pending scope and datum confirmation."}
            changed = True
        system = systems[target]
        existing_footprint = shape(system["extent"])
        cuts = [Polygon(ring) for part in polygon_parts(existing_footprint) for ring in part.interiors]
        openings = system.get("openings", [])
        cuts.extend(shape(row["footprint"]) for row in openings if row.get("footprint"))
        dispositions = system.get("penetration_dispositions", {})
        for row in slab["penetrations"]:
            if row["locator_only"] or row["drop_conflict_ids"] or row["candidate_id"] in dispositions:
                continue
            polygon = shape(row["footprint"])
            if any(cut.intersection(polygon).area > 0 for cut in cuts):
                continue
            identity = row["id"]
            if any(opening["id"] == identity for opening in openings):
                identity = row["candidate_id"]
            openings.append({"id": identity, "applies_to_system_id": target,
                             "source_entity_ids": row["source_entity_ids"], "footprint": row["footprint"]})
            cuts.append(polygon)
            system["openings"] = openings
            changed = True
        zones = system.get("zones", [])
        zone_shapes = [shape(row["footprint"]) for row in zones if row.get("footprint")]
        for row in slab["drop_zones"]:
            if row["locator_only"]:
                continue
            polygon = shape(row["footprint"])
            if any(other.intersection(polygon).area > 0 for other in zone_shapes):
                continue
            zones.append({**{key: row[key] for key in ("id", "footprint", "source_entity_ids", "annotation_source_ids")},
                          "method": "constant_thickness", "top_z_mm": None})
            zone_shapes.append(polygon)
            system["zones"] = zones
            changed = True
    if not changed:
        return None
    config.update(enabled=True, confirmed_scope=False, source_sha256=proposal["source_sha256"],
                  systems=list(systems.values()))
    return {"schema": PATCH_SCHEMA, "source_sha256": proposal["source_sha256"],
            "expected_decisions_file_sha256": expected_decisions_file_sha256,
            "reason": "Draft slab and penetration candidates for scope and elevation review.",
            "edits": [{"op": "set", "path": ["slabs"], "value": config}]}


def propose_slab_job(job, output, *, document_path=None, elevation_unit=None, boundary_layers=()):
    decisions_path = Path(job) / "decisions.json"
    expected_decisions_file_sha256 = digest_file(decisions_path)
    document, classification, decisions, rules = read_preview_inputs(job, document_path)
    if digest_file(decisions_path) != expected_decisions_file_sha256:
        raise WorkflowError("讀取期間決策已變更，請重新產生樓板提案。")
    proposal = prepare_proposal(document, classification, decisions, rules, elevation_unit=elevation_unit,
                                boundary_layers=boundary_layers)
    output = Path(output).resolve()
    json_path, md_path, patch_path = (output / name for name in
                                     ("slab-proposal.json", "slab-proposal.md", "slab-proposal.decisions.json"))
    patch = _draft_patch(proposal, decisions, expected_decisions_file_sha256)
    files = {"proposal": str(json_path), "checklist": str(md_path)}
    if patch:
        _write(patch_path, patch)
        files["decision_patch"] = str(patch_path)
    _write(json_path, {**proposal, "decisions": patch})
    lines = ["# 樓板外緣、留洞及降板提案", "",
             "核對作用板、標高、板厚、Tag、留洞及降板範圍後，再更新草稿決策。", ""]
    for number, row in enumerate(proposal["slabs"], 1):
        lines += [f"## {number}. {row['id']}", "",
                  f"- [ ] 外緣 {row['area_mm2'] / 1e6:.3f} m² · 來源 {', '.join(row['source_entity_ids'])}"]
        for hole in row["penetrations"]:
            check = " · 須確認完整邊界" if hole["locator_only"] else ""
            check += " · 與降板重疊" if hole["drop_conflict_ids"] else ""
            lines.append(f"- [ ] {hole['id']} · {', '.join(hole['kinds'])} · {hole['area_mm2'] / 1e6:.3f} m²"
                         f" · 來源 {', '.join(hole['source_entity_ids'])}{check}")
        for drop in row["drop_zones"]:
            check = " · 待確認封閉邊界" if drop["locator_only"] else f" · {drop['area_mm2'] / 1e6:.3f} m²"
            lines.append(f"- [ ] 降板{check} · 註記 {', '.join(drop['annotation_source_ids'])}")
        lines.append("")
    if not proposal["slabs"]:
        lines.append("目前的來源角色與實體線條無法形成封閉外緣。")
    if proposal["unclosed_envelope_ids"]:
        lines.append("仍待確認的未閉合包絡：" + "、".join(proposal["unclosed_envelope_ids"]))
    for row in proposal["unclosed_boundary_sources"]:
        lines.append(f"待核對的外緣線段（Z = {row['source_plane_z_mm']:g} mm）"
                     + " · " + "、".join(row["source_entity_ids"]))
    _write_bytes_if_changed(md_path, ("\n".join(lines) + "\n").encode("utf-8"))
    return {key: value for key, value in proposal.items() if key != "slabs"} | {"files": files}
