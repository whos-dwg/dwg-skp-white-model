"""Shared geometry checks for edge-aligned slab contacts."""
from __future__ import annotations

import math
from collections import Counter, defaultdict

from dwg_semantic.core.primitives import as_finite_number as _number, polygon_parts as _parts
from dwg_semantic.geometry.geometry_support import _audit_footprint
from dwg_semantic.recognition.source_footprints import _geometry


def _slab_role(group):
    return group.get("slab_role") or group.get("semantic_role")


def _edge_aligned(group):
    return group.get("profile") == "edge_aligned_full_depth"


def _optional_audit_footprint(value):
    """An explicit empty parts array represents no required material in a slice."""
    if isinstance(value, dict) and value.get("parts") == []:
        from shapely.geometry import GeometryCollection
        return GeometryCollection()
    return _audit_footprint(value)


def _precision_overlay_regions(record, slab_audit, stage="edge_overlay"):
    """Independently rebuild the single noded graph and its material owners."""
    from shapely import set_precision, union_all
    from shapely.geometry import MultiLineString
    from shapely.ops import linemerge
    _, _, polygonize, unary_union, _ = _geometry()
    overlay = record.get(stage)
    source_key = "normalized_original_groups" if stage == "source_overlay" else "source_noded_original_groups"
    originals = {group["id"]: group for group in record.get(source_key, record["normalized_original_groups"])}
    if overlay is None:
        return {identity: _audit_footprint(group) for identity, group in originals.items()}, {}
    if (overlay.get("algorithm") != "common_noded_planar_faces"
            or overlay.get("source_owner_rule") != "max_intersection_area_strictly_over_half_face_area_then_lexical_original_id"
            or overlay.get("band_attribution_rule") != "matching_lower_source_owner_and_intersection_area_strictly_over_half_face_area"
            or overlay.get("grid_size_mm") != record["grid_size_mm"]):
        raise ValueError("Unsupported common precision graph or attribution rule")
    if {group["id"]: group for group in overlay["input_original_groups"]} != originals:
        raise ValueError("Precision graph does not begin with the independently normalized original hosts")
    grid = record["grid_size_mm"]
    hosts = {identity: _audit_footprint(group) for identity, group in originals.items()}

    def shared_line_parts(geometry):
        if geometry.is_empty:
            return []
        if geometry.geom_type in {"LineString", "LinearRing"}:
            return [geometry] if geometry.length > 1e-6 else []
        return [line for child in getattr(geometry, "geoms", []) for line in shared_line_parts(child)]

    links = ({row["id"]: row for row in slab_audit["step_risers"] if row["system_id"] == record["system_id"] and _edge_aligned(row)}
             if stage == "edge_overlay" else {})
    inputs = overlay["input_requested_bands"]
    if len(inputs) != len(links) or {row["connection_id"] for row in inputs} != set(links):
        raise ValueError("Common precision graph must include every approved original edge band")
    bands, lower_ids = {}, {}
    for row in inputs:
        identity = row["connection_id"]
        link = links[identity]
        low, high = row["original_lower_component_id"], row["original_upper_component_id"]
        if link["original_lower_horizontal_component_ids"] != [low] or link["original_upper_horizontal_component_ids"] != [high]:
            raise ValueError("Precision input band changed its original lower or upper host")
        lower, upper = hosts[low], hosts[high]
        # A point touching the same two regions is not a shared panel edge.
        shared = unary_union(shared_line_parts(lower.boundary.intersection(upper.boundary)))
        if shared.geom_type == "MultiLineString":
            shared = linemerge(shared)
        raw_line = MultiLineString(link["raw_shared_boundary"]["lines"])
        # Compare without imposing a precision model on the QA predicate.
        if not set_precision(shared, 0).equals(raw_line):
            raise ValueError("Precision raw shared boundary does not match the original grid-normalized hosts")
        # Requested bands precede the one common graph. They are analytic
        # double-precision buffers of the already grid-normalized source line;
        # only the subsequent shared noding rounds their new intersections.
        expected = set_precision(shared, 0).buffer(link["horizontal_thickness_mm"], cap_style=2, join_style=2).intersection(lower)
        # Polygonal footprints encode RC material. A full-width buffer may
        # also touch an isolated point/line of the lower host; those contacts
        # carry no material and cannot be serialized as prism footprints.
        # Keep strict geometric equality for every polygon, including holes.
        expected = unary_union(_parts(expected))
        if not _audit_footprint(row["footprint"]).equals(expected) or not _audit_footprint(link["raw_requested_footprint"]).equals(expected):
            raise ValueError("Precision raw requested band differs from the full-width LOWER-side source band")
        bands[identity], lower_ids[identity] = _audit_footprint(row["footprint"]), low
    graph = union_all([region.boundary for region in [*hosts.values(), *bands.values()]], grid_size=grid)
    host_faces, band_faces = defaultdict(list), defaultdict(list)
    expected_faces = []
    for face in polygonize(graph):
        if face.area <= 1e-6:
            continue
        scores = sorted(((face.intersection(region).area, identity) for identity, region in hosts.items()), key=lambda item: (-item[0], item[1]))
        if not scores or scores[0][0] <= face.area / 2:
            continue
        owner = scores[0][1]
        active = sorted(identity for identity, region in bands.items() if lower_ids[identity] == owner and face.intersection(region).area > face.area / 2)
        expected_faces.append((face, owner, active))
        host_faces[owner].append(face)
        for identity in active:
            band_faces[identity].append(face)
    recorded = overlay["atomic_faces"]
    if len(recorded) != len(expected_faces):
        raise ValueError("Common precision graph atomic face count was altered")
    # Geometry normalization creates an orientation-independent key and avoids
    # accepting an area-equivalent face assigned to the wrong original host.
    actual_faces = {(_audit_footprint(row["footprint"]).normalize().wkb_hex, row["original_component_id"],
                     tuple(row["requested_connection_ids"])) for row in recorded}
    expected_keys = {(face.normalize().wkb_hex, owner, tuple(active)) for face, owner, active in expected_faces}
    if len(actual_faces) != len(recorded) or actual_faces != expected_keys:
        raise ValueError("Common precision graph material owners or band assignments are not reproducible")
    canonical_hosts = {identity: unary_union(host_faces[identity]) for identity in hosts}
    canonical_bands = {identity: unary_union(band_faces[identity]) for identity in bands}
    for name, key, expected in (("normalized_host_regions", "original_component_id", canonical_hosts),
                                ("normalized_requested_bands", "connection_id", canonical_bands)):
        rows = overlay[name]
        if len(rows) != len(expected) or {row[key] for row in rows} != set(expected):
            raise ValueError("Common precision graph lost a canonical host or band mapping")
        if any(not _optional_audit_footprint(row["footprint"]).equals(expected[row[key]]) for row in rows):
            raise ValueError("Common precision graph canonical regions do not equal the assigned atomic faces")
    return canonical_hosts, canonical_bands


def _slab_geometry_precision_audit(payload):
    """Recompute a declared precision model without altering saved geometry.

    A precision model is a reviewed preparation operation, never a tolerance
    used to excuse a native failure. Raw snapshots, normalized snapshots and
    every topology change remain available in the saved slab audit.
    """
    from shapely import set_precision
    from shapely.errors import GEOSException
    _, Polygon, _, unary_union, _ = _geometry()
    audit = payload.get("slab_audit", {})
    report = {"checks": [], "systems": []}

    def check(name, passed, detail):
        report["checks"].append({"check": name, "pass": bool(passed), "detail": detail})

    def exact(actual, expected):
        return actual.equals(expected)

    def number_matches(value, expected):
        return abs(_number(value, "precision evidence") - expected) <= max(1e-8, abs(expected) * 1e-10)

    def hole_changes_match(rows, raw_shape, clean):
        expected = []
        for part in _parts(raw_shape):
            for ring in part.interiors:
                hole = Polygon(ring)
                filled = hole.intersection(clean).area
                if filled > 0:
                    expected.append((hole, hole.area, filled))
        if len(rows) != len(expected):
            return False
        actual = {Polygon(row["ring"]).normalize().wkb_hex: row for row in rows}
        return len(actual) == len(expected) and all(hole.normalize().wkb_hex in actual
               and number_matches(actual[hole.normalize().wkb_hex]["area_mm2"], area)
               and number_matches(actual[hole.normalize().wkb_hex]["filled_area_mm2"], filled)
               for hole, area, filled in expected)

    try:
        records = audit.get("geometry_precision", [])
        if not isinstance(records, list):
            raise ValueError("Geometry precision records must be a list")
        by_system = {row["system_id"]: row for row in records}
        if len(by_system) != len(records):
            raise ValueError("A slab system requires exactly one precision record")
        replacements = {row["system_id"]: row for row in audit.get("edge_aligned_replacements", [])}
        declared = {group["slab_system_id"] for group in payload.get("groups", [])
                    if group.get("category") == "slab" and group.get("geometry_precision_mm") is not None}
        declared.update(row["system_id"] for row in replacements.values() if row.get("geometry_precision_mm") is not None)
        check("all normalized slab systems retain their raw precision evidence", declared <= set(by_system), sorted(declared - set(by_system)))
        for system, record in by_system.items():
            grid = _number(record["grid_size_mm"], "geometry precision grid", positive=True)
            # This opt-in operation is deliberately limited to submillimetre
            # cleanup. Larger dimensional changes need a separate operation.
            if grid > .1:
                raise ValueError("Geometry precision grid cannot exceed 0.1 mm")
            if (record.get("algorithm") != "shapely.set_precision" or record.get("mode") != "valid_output"
                    or record.get("overlay_precision_propagation") is not True):
                raise ValueError("Unsupported or unpropagated slab precision algorithm")
            bound = grid / math.sqrt(2)
            check("precision displacement bound is the declared XY grid rounding bound",
                  number_matches(record["max_allowed_vertex_displacement_mm"], bound)
                  and number_matches(record["max_boundary_change_mm"], grid), system)
            raw_list, normalized_list = record["raw_original_groups"], record["normalized_original_groups"]
            raw = {group["id"]: group for group in raw_list}
            normalized = {group["id"]: group for group in normalized_list}
            if len(raw) != len(raw_list) or not raw or len(normalized) != len(normalized_list):
                raise ValueError("Precision snapshots require distinct raw and normalized component IDs")
            if any(group.get("category") != "slab" or group.get("slab_system_id") != system
                   or _slab_role(group) not in {"floor_slab", "overhead_slab"} for group in [*raw_list, *normalized_list]):
                raise ValueError("Precision snapshots must be horizontal slabs in their declared system")
            rows = record["components"]
            if len(rows) != len(raw) or {row["raw_component_id"] for row in rows} != set(raw):
                raise ValueError("Every raw slab requires one precision transformation record")
            raw_shapes = {identity: _audit_footprint(group) for identity, group in raw.items()}
            raw_envelope = unary_union(list(raw_shapes.values()))
            check("precision raw assembly binds the complete original material domain",
                  exact(raw_envelope, _audit_footprint(record["raw_assembly"]["footprint"]))
                  and set(record["raw_assembly"]["component_ids"]) == set(raw), system)
            source_domain_error = raw_envelope.symmetric_difference(_audit_footprint(record["source_assembly"]["footprint"])).area
            check("precision source assembly difference remains explicit and numerically bounded",
                  source_domain_error <= 1e-6 and number_matches(record["source_domain_difference_area_mm2"], source_domain_error),
                  {"system_id": system, "source_domain_difference_area_mm2": source_domain_error})
            zone_ids = []
            for zone in record["raw_zones"]:
                ids = zone["component_ids"]
                if any(identity not in raw for identity in ids):
                    raise ValueError("Raw precision zone references an unknown source host")
                zone_ids.extend(ids)
                check("precision raw zones preserve original footprint and vertical section",
                      exact(unary_union([raw_shapes[identity] for identity in ids]), _audit_footprint(zone["footprint"]))
                      and all(raw[identity]["slab_zone_id"] == zone["id"]
                              and abs(raw[identity]["base_z_mm"] - zone["base_z_mm"]) < 1e-6
                              and abs(raw[identity]["height_mm"] - zone["thickness_mm"]) < 1e-6 for identity in ids), zone["id"])
            check("precision raw zone coverage is complete and unique", Counter(zone_ids) == Counter(raw.keys()), system)
            seen, movements = set(), []
            for row in rows:
                identity = row["raw_component_id"]
                original, polygon = raw[identity], raw_shapes[identity]
                expected = set_precision(polygon, grid, mode="valid_output")
                ids = row["normalized_component_ids"]
                if len(set(ids)) != len(ids) or seen & set(ids) or any(key not in normalized for key in ids):
                    raise ValueError("Normalized precision components are missing or multiply assigned")
                seen.update(ids)
                actual = unary_union([_audit_footprint(normalized[key]) for key in ids])
                check("precision normalized hosts equal an independent raw grid transformation", exact(actual, expected), identity)
                check("precision transformation footprints retain both exact raw and normalized geometry",
                      exact(_audit_footprint(row["raw_footprint"]), polygon)
                      and exact(_optional_audit_footprint(row["normalized_footprint"]), expected), identity)
                allowed = {"id", "name", "outer", "holes", "area_mm2", "volume_mm3",
                           "original_before_precision_component_id", "geometry_precision_mm"}
                for key in ids:
                    clean = normalized[key]
                    check("precision preserves original Tag, source provenance and vertical section",
                          {field: value for field, value in original.items() if field not in allowed}
                          == {field: value for field, value in clean.items() if field not in allowed}
                          and clean.get("original_before_precision_component_id") == identity
                          and clean.get("geometry_precision_mm") == grid
                          and number_matches(clean["area_mm2"], _audit_footprint(clean).area)
                          and number_matches(clean["volume_mm3"], _audit_footprint(clean).area * original["height_mm"]), key)
                movement = max(math.hypot(round(x / grid) * grid - x, round(y / grid) * grid - y)
                               for ring in [polygon.exterior, *polygon.interiors] for x, y in ring.coords)
                movements.append(movement)
                axis_movement = max(max(abs(round(x / grid) * grid - x), abs(round(y / grid) * grid - y))
                                    for ring in [polygon.exterior, *polygon.interiors] for x, y in ring.coords)
                changes = polygon.symmetric_difference(expected)
                outside = changes.difference(polygon.boundary.buffer(bound + 1e-6)).area
                hausdorff = None if expected.is_empty else polygon.hausdorff_distance(expected)
                metrics = {"raw_area_mm2": polygon.area, "normalized_area_mm2": expected.area,
                           "symmetric_difference_area_mm2": changes.area, "max_vertex_displacement_mm": movement,
                           "max_axis_vertex_displacement_mm": axis_movement,
                           "boundary_change_outside_limit_area_mm2": outside}
                check("precision movement and material changes stay within the explicit boundary bound",
                      movement <= bound + 1e-6 and outside <= 1e-6,
                      {"id": identity, "grid_size_mm": grid, "hausdorff_distance_mm": hausdorff, **metrics})
                check("precision change metrics are independently reproducible",
                      all(number_matches(row[field], value) for field, value in metrics.items())
                      and row["raw_hole_count"] == len(polygon.interiors)
                      and row["normalized_hole_count"] == sum(len(part.interiors) for part in _parts(expected))
                      and (row["hausdorff_distance_mm"] is None if hausdorff is None else number_matches(row["hausdorff_distance_mm"], hausdorff))
                      and hole_changes_match(row["removed_raw_holes"], polygon, expected), identity)
            check("precision snapshots contain exactly the independently transformed hosts", seen == set(normalized), system)
            check("precision overall displacement metric matches all raw hosts",
                  number_matches(record["max_vertex_displacement_mm"], max(movements, default=0)), system)
            source_regions, _ = _precision_overlay_regions(record, audit, "source_overlay")
            source_noded_list = record["source_noded_original_groups"]
            source_noded = {group["id"]: group for group in source_noded_list}
            if len(source_noded) != len(source_noded_list):
                raise ValueError("Precision source graph component IDs must be unique")
            source_mappings = defaultdict(list)
            source_fields = {"id", "name", "outer", "holes", "parts", "area_mm2", "volume_mm3", "source_noded_from_component_id"}
            for identity, group in source_noded.items():
                original = normalized[group["source_noded_from_component_id"]]
                source_mappings[original["id"]].append(_audit_footprint(group))
                check("precision source graph preserves each original Tag, source and vertical section",
                      {key: value for key, value in group.items() if key not in source_fields}
                      == {key: value for key, value in original.items() if key not in source_fields}
                      and number_matches(group["area_mm2"], _audit_footprint(group).area)
                      and number_matches(group["volume_mm3"], _audit_footprint(group).area * group["height_mm"]), identity)
            for identity, region in source_regions.items():
                check("precision source graph snapshots equal independently owned atomic faces",
                      unary_union(source_mappings[identity]).equals(region), identity)
            canonical, canonical_hosts = source_noded, {key: _audit_footprint(group) for key, group in source_noded.items()}
            replacement = replacements.get(system)
            if replacement is not None:
                canonical_hosts, _ = _precision_overlay_regions(record, audit)
                canonical = {group["id"]: group for group in replacement["original_groups"]}
                check("edge replacement uses the exact raw and normalized precision snapshots",
                      {group["id"]: group for group in replacement.get("raw_original_groups", [])} == raw
                      and set(canonical) == set(source_noded)
                      and replacement.get("geometry_precision_mm") == grid, system)
                for identity, original in source_noded.items():
                    clean = canonical[identity]
                    fields = {"outer", "holes", "parts", "area_mm2", "volume_mm3"}
                    check("common precision graph preserves canonical host geometry, Tag, sources and height",
                          _audit_footprint(clean).equals(canonical_hosts[identity])
                          and {key: value for key, value in clean.items() if key not in fields}
                          == {key: value for key, value in original.items() if key not in fields}
                          and number_matches(clean["area_mm2"], canonical_hosts[identity].area)
                          and number_matches(clean["volume_mm3"], canonical_hosts[identity].area * original["height_mm"]), identity)
            if record.get("source_overlay") is not None:
                check("precision final canonical snapshots are bound to the edge replacements",
                      {group["id"]: group for group in record["canonical_original_groups"]} == canonical, system)
                final_rows = record["final_components"]
                if len(final_rows) != len(raw) or {row["raw_component_id"] for row in final_rows} != set(raw):
                    raise ValueError("Every raw slab requires one final canonical precision record")
                for row in final_rows:
                    identity = row["raw_component_id"]
                    polygon = raw_shapes[identity]
                    ids = sorted(key for key, group in canonical.items() if group["original_before_precision_component_id"] == identity)
                    clean = unary_union([canonical_hosts[key] for key in ids])
                    changes = polygon.symmetric_difference(clean)
                    outside = changes.difference(polygon.boundary.buffer(grid + 1e-6)).area
                    raw_outer = unary_union([part.exterior for part in _parts(polygon)])
                    clean_outer = unary_union([part.exterior for part in _parts(clean)])
                    hausdorff = None if clean.is_empty else polygon.hausdorff_distance(clean)
                    exterior_error = None if clean.is_empty else raw_outer.hausdorff_distance(clean_outer)
                    metrics = {"raw_area_mm2": polygon.area, "canonical_area_mm2": clean.area,
                               "symmetric_difference_area_mm2": changes.area, "boundary_change_outside_limit_area_mm2": outside}
                    check("precision final source to canonical material changes stay inside the total approved bound",
                          outside <= 1e-6 and row["canonical_component_ids"] == ids
                          and _audit_footprint(row["raw_footprint"]).equals(polygon)
                          and _optional_audit_footprint(row["canonical_footprint"]).equals(clean),
                          {"id": identity, "bound_mm": grid, **metrics})
                    check("precision final area, topology and removed-hole evidence are reproducible",
                          all(number_matches(row[field], value) for field, value in metrics.items())
                          and row["raw_hole_count"] == sum(len(part.interiors) for part in _parts(polygon))
                          and row["canonical_hole_count"] == sum(len(part.interiors) for part in _parts(clean))
                          and (row["hausdorff_distance_mm"] is None if hausdorff is None else number_matches(row["hausdorff_distance_mm"], hausdorff))
                          and (row["exterior_hausdorff_distance_mm"] is None if exterior_error is None else number_matches(row["exterior_hausdorff_distance_mm"], exterior_error))
                          and hole_changes_match(row["removed_raw_holes"], polygon, clean), identity)
                final_envelope = unary_union(list(canonical_hosts.values()))
                check("precision final projected domain and changed holes remain fully auditable",
                      _audit_footprint(record["raw_projected_footprint"]).equals(raw_envelope)
                      and _audit_footprint(record["canonical_projected_footprint"]).equals(final_envelope)
                      and number_matches(record["projected_symmetric_difference_area_mm2"], raw_envelope.symmetric_difference(final_envelope).area)
                      and hole_changes_match(record["removed_projected_holes"], raw_envelope, final_envelope), system)
            report["systems"].append({"system_id": system, "grid_size_mm": grid,
                                       "raw_component_count": len(raw), "normalized_component_count": len(normalized),
                                       "max_vertex_displacement_mm": max(movements, default=0)})
    except (KeyError, TypeError, ValueError, AttributeError, GEOSException) as error:
        check("slab precision audit has complete reproducible raw source evidence", False, str(error))
    report["all_pass"] = all(row["pass"] for row in report["checks"])
    return report
