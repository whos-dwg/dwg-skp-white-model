"""Compare reopened native surface geometry directly with placed CAD evidence."""
from collections import defaultdict

from shapely import set_precision
from shapely.geometry import Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import polygon_parts
from dwg_semantic.geometry.geometry_support import area_tolerance
from dwg_semantic.geometry.mesh_union import shape
from dwg_semantic.geometry.slabs.slab_audit_geometry import _slab_role
from dwg_semantic.modeling.plan_plot import render_plan
from dwg_semantic.modeling.slab_proposal import VERTICAL_CATEGORIES, prepare_proposal, source_verticals
from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids
from dwg_semantic.recognition.recognition_settings import DEFAULTS
from dwg_semantic.recognition.rules import nonstructural_layer


def _top_surfaces(triangles):
    """Positive-Z horizontal triangles use the native face winding."""
    by_z = defaultdict(list)
    for a, b, c in triangles:
        if max(a[2], b[2], c[2]) - min(a[2], b[2], c[2]) > .001:
            continue
        if (b[0] - a[0]) * (c[1] - a[1]) <= (b[1] - a[1]) * (c[0] - a[0]):
            continue
        by_z[round(a[2], 5)].append(Polygon([a[:2], b[:2], c[:2]]))
    return {z: set_precision(unary_union(rows), 1e-5) for z, rows in by_z.items()}


def _exposed_tops(rows):
    by_z = defaultdict(list)
    for z, polygon in rows:
        by_z[z].append(polygon)
    covered = unary_union([])
    result = {}
    for z in sorted(by_z, reverse=True):
        polygon = unary_union(by_z[z])
        result[z] = polygon.difference(covered)
        covered = covered.union(polygon)
    return result, covered


def _material_cells(saved_solids):
    for group, polygon in saved_solids:
        if group.get("mode") == "boundary_mesh":
            for cell in group["construction_cells"]:
                yield group, shape(cell), cell["base_z_mm"], cell["top_z_mm"]
        else:
            z = group["base_z_mm"]
            yield group, polygon, z, z + group["height_mm"]


def render_delivery_overlay(inputs, payload, mesh, saved_solids, destination):
    document, classification, decisions, rules = inputs
    automatic = classification.get("automatic_plan") or {}
    precision = automatic.get("settings", {}).get("precision_mm", DEFAULTS["precision_mm"])
    index = SourceIndex(document, precision=precision)
    active = {key for key in active_plan_ids(index, classification)
              if not nonstructural_layer(index.layers[key], rules)}
    proposal = prepare_proposal(document, classification, decisions, rules, index=index)
    sections = defaultdict(list)
    risers = defaultdict(list)
    triangles = {row["id"]: row["triangles"] for row in mesh}
    verticals = defaultdict(list)
    for group, polygon in saved_solids:
        category = group["category"]
        if category == "slab":
            key = group.get("slab_system_id") or group["id"]
            if _slab_role(group) == "slab_step_riser":
                risers[key].append(polygon)
            else:
                sections[key].extend(_top_surfaces(triangles[group["id"]]).items())
        elif category in VERTICAL_CATEGORIES:
            role = "wall" if category.endswith("_wall") else category
            verticals[role].append(polygon)
    tops, material, extents, holes, drops = {}, {}, {}, {}, {}
    for key, rows in sections.items():
        tops[key], area = _exposed_tops(rows)
        material[key] = unary_union([area, *risers[key]])
        extents[key] = unary_union([Polygon(part.exterior) for part in polygon_parts(material[key])])
        holes[key] = list(polygon_parts(extents[key].difference(material[key])))
        high = max(tops[key], default=None)
        drops[key] = [part for z, region in tops[key].items() if high is not None and z < high - .001
                      for part in polygon_parts(region)]

    coverage = defaultdict(list)
    difference_counts = defaultdict(int)
    gaps = []
    source_outlines = []
    counts = {key: 0 for key in ("slabs", "drop_zones", "holes", "walls", "columns", "hosted_openings")}
    source_counts = counts.copy()
    counts.update(slabs=sum(len(list(polygon_parts(row))) for row in extents.values()),
                  drop_zones=sum(map(len, drops.values())), holes=sum(map(len, holes.values())),
                  walls=len(verticals["wall"]), columns=len(verticals["column"]))

    def compare(kind, row, source, actual, **details):
        delta = source.difference(actual)
        if delta.area > area_tolerance(source):
            gaps.append(delta)
            difference_counts[kind] += 1
        source_counts[kind] += 1
        coverage[kind].append({"id": row["id"], "source_entity_ids": row.get("source_entity_ids", []),
                               "source_area_mm2": source.area, "covered_area_mm2": source.area - delta.area,
                               "uncovered_area_mm2": delta.area, **details})

    systems = {row["id"]: row for row in (decisions.get("slabs") or {}).get("systems", [])}
    dispositions = {(system["system_id"], row["id"]): row.get("disposition")
                    for system in payload.get("slab_penetration_inventory", []) for row in system["candidates"]}
    source_slabs = proposal["slabs"]
    active_slabs = [shape(row["footprint"]) for row in source_slabs if row["origin"] == "decision"]
    checked_holes = set()
    hole_labels = {}
    for row in source_slabs:
        outline = shape(row["footprint"])
        key = row.get("system_id")
        if not key:
            if any(other.equals(outline) for other in active_slabs):
                continue
            key = max(extents, key=lambda key: extents[key].intersection(outline).area, default=None)
        system = systems.get(key, {})
        gross = extents.get(key, unary_union([]))
        compare("slabs", row, outline, gross, native_system_id=key, basis=row["origin"])
        source_outlines.append(outline)
        declared_zones = [zone for zone in system.get("zones", []) if zone.get("footprint")]
        zone_shapes = [shape(zone["footprint"]) for zone in declared_zones]
        for zone in [*declared_zones, *(drop for drop in row["drop_zones"] if drop.get("footprint")
                                       and not any(shape(drop["footprint"]).equals(other) for other in zone_shapes))]:
            expected = shape(zone["footprint"])
            top_z = zone.get("top_z_mm")
            lowered = unary_union([region for z, region in tops.get(key, {}).items()
                                   if top_z is not None and abs(z - top_z) <= .001]) if top_z is not None else unary_union(drops.get(key, []))
            # Through openings are compared separately and should not hide a displaced zone edge.
            zone_domain = expected.difference(unary_union(holes.get(key, [])))
            compare("drop_zones", zone, zone_domain, lowered, native_system_id=key, expected_top_z_mm=top_z)
        known_cuts = [(cut, shape(cut["footprint"])) for cut in system.get("openings", []) if cut.get("footprint")]
        candidates = [(cut, shape(cut["footprint"])) for cut in row["penetrations"] if not cut["locator_only"]]
        for cut, penetration in [*known_cuts, *candidates]:
            source_id = cut.get("candidate_id", cut["id"])
            signature = (key, penetration.normalize().wkb_hex)
            if signature in checked_holes:
                continue
            checked_holes.add(signature)
            choice = dispositions.get((key, source_id), system.get("penetration_dispositions", {}).get(source_id))
            if choice in {"keep_solid", "out_of_scope"}:
                continue
            match = next((candidate for candidate, polygon in candidates if penetration.equals(polygon)), None)
            number = match["id"] if match else None
            if number:
                hole_labels[number] = penetration.representative_point()
            available = unary_union(holes.get(key, []))
            compare("holes", cut, penetration, available, native_system_id=key,
                    number=number, source_candidate_id=source_id, host_present=not gross.is_empty,
                    filled_area_mm2=penetration.intersection(material.get(key, unary_union([]))).area)

    actual_columns_and_walls = {role: unary_union(verticals[role]) for role in ("wall", "column")}
    for role, row in source_verticals(automatic, index, decisions, active):
        if role in {"wall", "column"}:
            compare(role + "s", row, shape(row["footprint"]), actual_columns_and_walls[role])

    clear_openings = []
    unique_openings = {row["id"]: row for row in [*payload.get("selection_opening_audit", []), *payload.get("opening_audit", [])]
                       if row.get("clearance_footprint")}
    cells = list(_material_cells(saved_solids))
    tree = STRtree([cell[1] for cell in cells])
    for row in unique_openings.values():
        requested = shape(row["clearance_footprint"])
        low, high = row["base_z_mm"], row["base_z_mm"] + row["height_mm"]
        candidates = [cells[i] for i in tree.query(requested, predicate="dwithin", distance=.01)]
        host_present = any(group["category"] in VERTICAL_CATEGORIES and min(high, top) >= max(low, bottom) - .01
                           for group, _, bottom, top in candidates)
        blocked = unary_union([polygon for _, polygon, bottom, top in candidates
                               if min(high, top) - max(low, bottom) > .01])
        clear = requested.difference(blocked) if host_present else Polygon()
        clear_openings.append(clear)
        fully_clear = host_present and requested.intersection(blocked).area <= area_tolerance(requested)
        counts["hosted_openings"] += fully_clear
        compare("hosted_openings", row, requested, clear, clear_through_design_height=fully_clear,
                host_present=host_present, z_range_mm=[low, high])

    path = destination.with_suffix(".delivery_overlay.png")
    render_plan(path, index, [
        ("CAD perimeter evidence", source_outlines, "#647891", "none", "--"),
        ("Reopened slab tops", [polygon for levels in tops.values() for polygon in levels.values()],
         "#2863a1", "#458ac91e", "-"),
        ("Reopened lower tops", [polygon for rows in drops.values() for polygon in rows], "#a66209", "#e3aa4930", "-"),
        ("Reopened through hole", [polygon for rows in holes.values() for polygon in rows], "#9e2141", "none", "--"),
        ("Reopened wall / column", [polygon for rows in verticals.values() for polygon in rows],
         "#465462", "#64768933", "-"),
        ("Clear over opening height", clear_openings, "#07816d", "#17826b30", "-"),
        ("Uncovered source evidence", gaps, "#bf0942", "#d1145026", ":"),
    ], title="Reopened SKP over original CAD | mm", labels=hole_labels.items())
    return {"view": "delivery_overlay", "format": "png", "path": str(path), "source": "reopened_skp_and_original_cad",
            "source_sha256": document["intake"].get("source_sha256"), "source_line_count": len(index.lines),
            "source_geometry_error_count": len(index.geometry_errors),
            "source_counts": source_counts, "reopened_counts": counts, "coverage": dict(coverage),
            "difference_counts": {key: difference_counts[key] for key in counts},
            "reopened_slab_top_sections": [{"system_id": key, "top_z_mm": z, "area_mm2": region.area}
                                          for key, levels in tops.items() for z, region in levels.items()],
            "comparison_basis": "Source candidates and declared scopes compared to reopened geometry; candidate differences require interpretation."}
