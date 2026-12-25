"""Validate solid intersections and slab construction."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from copy import deepcopy

from dwg_semantic.core.primitives import _point, as_finite_number as _number, json_sha256 as digest
from dwg_semantic.geometry.geometry_support import _audit_footprint
from dwg_semantic.geometry.mesh_union import boundaries, interval_rows, shape, topology
from dwg_semantic.geometry.slabs.saved_slab_geometry import _saved_edge_aligned_slab_audit
from dwg_semantic.geometry.slabs.slab_audit_geometry import (
    _edge_aligned,
    _optional_audit_footprint,
    _slab_geometry_precision_audit,
    _slab_role,
)
from dwg_semantic.geometry.slabs.whole_slabs import (
    AUDIT_SCHEMA,
    LEGACY_AUDIT_SCHEMA,
    _section_digest,
    _sections,
    source_prism_groups,
    uniform_sections,
)
from dwg_semantic.recognition.source_footprints import _geometry


def _solid_overlaps(groups, footprints=None):
    if footprints is not None:
        return _calculate_solid_overlaps(groups, footprints)
    from dwg_semantic.core.review_cache import command_calculation
    return command_calculation('solid_overlaps', groups, lambda: _calculate_solid_overlaps(groups))


def _calculate_solid_overlaps(groups, footprints=None):
    """Positive-volume intersections, using a spatial index for large plans.

    Contact at a face/edge is permitted. Tiny coordinate noise is ignored using
    the same 0.01 mm vertical and 0.1 mm² area tolerances as opening QA.
    """
    if any(group.get("mode") == "boundary_mesh" for group in groups):
        from dwg_semantic.geometry.slabs.whole_slabs import cells_of
        flat, owners = [], {}
        originals = {group["id"]: group for group in groups}
        from dwg_semantic.geometry.mesh_union import encoded
        for group_number,group in enumerate(groups):
            for number, cell in enumerate(cells_of(group)):
                key = group["id"] + ":overlap-cell:" + str(number)
                if footprints is not None and group.get('mode')!='boundary_mesh':
                    cell={**cell,**encoded(footprints[group_number])}
                flat.append({**cell, "id": key})
                owners[key] = group["id"]
        combined = {}
        for overlap in _calculate_solid_overlaps(flat):
            pair = tuple(sorted({owners[key] for key in overlap["component_ids"]}))
            if len(pair) != 2:
                continue
            if pair not in combined:
                combined[pair] = {"component_ids": list(pair), "categories": [originals[key]["category"] for key in pair],
                                  "source_layers": [originals[key]["source_layer"] for key in pair],
                                  "overlap_area_mm2": 0, "overlap_height_mm": 0, "overlap_volume_mm3": 0,
                                  "intersection_slices":[]}
            row = combined[pair]
            row["overlap_area_mm2"] = max(row["overlap_area_mm2"], overlap["overlap_area_mm2"])
            row["overlap_height_mm"] = max(row["overlap_height_mm"], overlap["overlap_height_mm"])
            row["overlap_volume_mm3"] += overlap["overlap_volume_mm3"]
            row['intersection_slices'].extend(overlap['intersection_slices'])
        return list(combined.values())
    from shapely.strtree import STRtree
    _, Polygon, *_ = _geometry()
    footprints = footprints if footprints is not None else [Polygon(group["outer"], group.get("holes", [])) for group in groups]
    if not footprints:
        return []
    tree = STRtree(footprints)
    result = []
    for first_index, footprint in enumerate(footprints):
        first = groups[first_index]
        for second_index in sorted(int(index) for index in tree.query(footprint)):
            if second_index <= first_index:
                continue
            second = groups[second_index]
            overlap_height = min(first["base_z_mm"] + first["height_mm"], second["base_z_mm"] + second["height_mm"]) - max(first["base_z_mm"], second["base_z_mm"])
            if overlap_height <= .01:
                continue
            intersection = footprint.intersection(footprints[second_index])
            overlap_area = intersection.area
            from dwg_semantic.geometry.geometry_support import area_tolerance
            if overlap_area <= area_tolerance(footprint,footprints[second_index]):
                continue
            from dwg_semantic.geometry.mesh_union import encoded
            bottom=max(first['base_z_mm'],second['base_z_mm'])
            top=min(first['base_z_mm']+first['height_mm'],second['base_z_mm']+second['height_mm'])
            result.append({"component_ids": [first["id"], second["id"]], "categories": [first["category"], second["category"]], "source_layers": [first["source_layer"], second["source_layer"]], "overlap_area_mm2": round(overlap_area, 6), "overlap_height_mm": round(overlap_height, 6), "overlap_volume_mm3": round(overlap_area * overlap_height, 6),
                           'intersection_slices':[{'base_z_mm':bottom,'top_z_mm':top,
                                                  'footprint':encoded(intersection)}]})
    return result


def evaluate_slab_joins(groups, footprints=None, policy=None, *, _overlaps=None):
    """Strict overlaps with narrowly bounded, source-backed slab join exceptions.

    The baseline overlap detector is never weakened. Each permitted pair must
    have exactly one slab and one wall/column, a finite XYZ overlap envelope,
    an explicit volume cap, and source evidence belonging to both components.
    """
    overlaps = _solid_overlaps(groups, footprints) if _overlaps is None else deepcopy(_overlaps)
    result = {"unresolved_overlaps": [], "accepted_joins": [], "invalid_policy": []}
    if policy is None:
        result["unresolved_overlaps"] = overlaps
        return result
    if not isinstance(policy, dict) or policy.get("schema") != "dwg-slab-join-policy-v1" or not isinstance(policy.get("joins"), list):
        result.update(unresolved_overlaps=overlaps, invalid_policy=[{"code": "invalid_slab_join_policy_schema"}])
        return result
    lookup = {group["id"]: group for group in groups}
    permitted = {}
    for entry in policy["joins"]:
        try:
            ids = entry["component_ids"]
            if not isinstance(ids, list) or len(ids) != 2 or len(set(ids)) != 2 or any(key not in lookup for key in ids):
                raise ValueError("Join requires two distinct actual component IDs")
            pair = tuple(sorted(ids))
            if pair in permitted:
                raise ValueError("Duplicate join pair")
            components = [lookup[key] for key in ids]
            categories = {group["category"] for group in components}
            if "slab" not in categories or len(categories) != 2 or not categories <= {"slab", "architectural_wall", "structural_wall", "column"}:
                raise ValueError("Only a slab-to-wall/column pair may use an exception")
            evidence_ids = entry.get("source_entity_ids")
            component_sources = [set(group.get("source_entity_ids", [])) for group in components]
            if not isinstance(evidence_ids, list) or not evidence_ids or not isinstance(entry.get("evidence"), str) or not entry["evidence"].strip():
                raise ValueError("Join requires source IDs and an explicit evidence description")
            if not set(evidence_ids) <= set.union(*component_sources) or any(not set(evidence_ids) & sources for sources in component_sources):
                raise ValueError("Join evidence must identify verified sources from both components")
            contact = entry["allowed_contact"]
            shape = _audit_footprint(contact["footprint"])
            bottom, top = _number(contact["base_z_mm"], "join bottom"), _number(contact["top_z_mm"], "join top")
            cap = _number(contact["max_overlap_volume_mm3"], "join volume cap")
            if top <= bottom or cap < 0:
                raise ValueError("Join envelope must have positive height and a nonnegative volume cap")
            permitted[pair] = (entry, shape, bottom, top, cap)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            result["invalid_policy"].append({"code": "invalid_slab_join", "entry": entry, "detail": str(error)})
    for overlap in overlaps:
        pair = tuple(sorted(overlap["component_ids"]))
        rule = permitted.get(pair)
        accepted = False
        if rule:
            entry, shape, bottom, top, cap = rule
            accepted = all(_optional_audit_footprint(section['footprint']).difference(shape.buffer(.01)).area <= .1
                           and section['base_z_mm'] >= bottom-.01 and section['top_z_mm'] <= top+.01
                           for section in overlap['intersection_slices'])
            accepted = accepted and overlap["overlap_volume_mm3"] <= cap + max(.1, cap * 1e-6)
            if accepted:
                result["accepted_joins"].append({**overlap, "allowed_contact": entry["allowed_contact"],
                                                   "source_entity_ids": entry["source_entity_ids"], "evidence": entry["evidence"]})
        if not accepted:
            result["unresolved_overlaps"].append(overlap)
    return result


def validate_slab_payload(payload):
    """Return blocking slab-schema errors without opening the native library."""
    if payload.get("whole_slab_audit") is not None or any(group.get("mode") == "boundary_mesh" for group in payload.get("groups", [])):
        return validate_whole_payload(payload)
    all_slabs = {group["id"]: group for group in payload.get("groups", []) if group.get("category") == "slab"}
    if not all_slabs:
        return []
    slabs = {key: group for key, group in all_slabs.items() if _slab_role(group) != "slab_step_riser"}
    risers = {key: group for key, group in all_slabs.items() if _slab_role(group) == "slab_step_riser"}
    audit = payload.get("slab_audit")
    if not isinstance(audit, dict) or audit.get("schema") != "dwg-slab-audit-v1":
        return [{"code": "slab_audit_required"}]
    errors, assembly_seen, zone_seen = [], Counter(), Counter()
    edge_systems = {entry.get("system_id") for entry in audit.get("edge_aligned_replacements", [])}
    for key, group in all_slabs.items():
        role = _slab_role(group)
        if role not in {"floor_slab", "overhead_slab", "slab_step_riser"}:
            errors.append({"code": "invalid_slab_role", "component_id": key})
        if not group.get("slab_zone_id") or not group.get("slab_system_id") or not group.get("source_entity_ids"):
            errors.append({"code": "slab_zone_and_source_identity_required", "component_id": key})
        if group.get("slab_role") and group.get("semantic_role") and group["slab_role"] != group["semantic_role"]:
            errors.append({"code": "conflicting_slab_roles", "component_id": key})
        try:
            base, height = _number(group["base_z_mm"], "slab base"), _number(group["height_mm"], "slab thickness", positive=True)
            if group.get("top_z_mm") is not None and abs(_number(group["top_z_mm"], "slab top") - base - height) > .01:
                raise ValueError("top_z_mm differs from base_z_mm + height_mm")
        except (KeyError, ValueError, TypeError) as error:
            errors.append({"code": "invalid_slab_dimensions", "component_id": key, "detail": str(error)})
        if role == "slab_step_riser":
            try:
                _number(group["horizontal_thickness_mm"], "riser horizontal thickness", positive=True)
            except (KeyError, ValueError, TypeError) as error:
                errors.append({"code": "invalid_slab_step_riser_dimensions", "component_id": key, "detail": str(error)})
    for kind, seen in (("assemblies", assembly_seen), ("zones", zone_seen)):
        entries = audit.get(kind)
        if not isinstance(entries, list) or (not entries and not (edge_systems and not slabs)):
            errors.append({"code": "slab_audit_entries_required", "kind": kind})
            continue
        entry_ids = set()
        for entry in entries:
            try:
                if not entry.get("id") or entry["id"] in entry_ids:
                    raise ValueError("Audit entry IDs must be nonempty and unique")
                entry_ids.add(entry["id"])
                ids = entry["component_ids"]
                empty_edge = kind == "assemblies" and entry["id"] in edge_systems and ids == []
                if (not ids and not empty_edge) or len(set(ids)) != len(ids) or any(key not in slabs for key in ids):
                    raise ValueError("Audit entry requires distinct actual slab component IDs")
                seen.update(ids)
                footprint = _optional_audit_footprint(entry["footprint"]) if empty_edge else _audit_footprint(entry["footprint"])
                if not entry.get("source_entity_ids"):
                    raise ValueError("Audit entry requires source provenance")
                if kind == "assemblies":
                    if entry.get("role") not in {"floor_slab", "overhead_slab"}:
                        raise ValueError("Assembly role is required")
                    if any((slabs[key].get("slab_role") or slabs[key].get("semantic_role")) != entry["role"] for key in ids):
                        raise ValueError("Assembly role differs from slab component role")
                    if any(slabs[key].get("slab_system_id") != entry["id"] for key in ids):
                        raise ValueError("Assembly system identity differs from its slab components")
                    area = _number(entry["expected_area_mm2"], "slab area", positive=not empty_edge)
                    volume = _number(entry["expected_volume_mm3"], "slab volume", positive=not empty_edge)
                    if empty_edge and (area != 0 or volume != 0):
                        raise ValueError("An absorbed horizontal assembly must have zero area and volume")
                    if abs(area - footprint.area) > max(.1, area * 1e-5):
                        raise ValueError("Assembly expected area differs from approved footprint")
                else:
                    base, top = _number(entry["base_z_mm"], "zone bottom"), _number(entry["top_z_mm"], "zone top")
                    thickness = _number(entry["thickness_mm"], "zone thickness", positive=True)
                    if abs(top - base - thickness) > .01:
                        raise ValueError("Zone top/bottom/thickness are inconsistent")
                    if any(slabs[key].get("slab_zone_id") != entry["id"] or slabs[key].get("slab_system_id") != entry.get("system_id") for key in ids):
                        raise ValueError("Zone/system identity differs from slab components")
                    if any(abs(slabs[key]["base_z_mm"] - base) > .01 or abs(slabs[key]["height_mm"] - thickness) > .01 for key in ids):
                        raise ValueError("Unresolved zone dimensions differ from slab components")
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                errors.append({"code": "invalid_slab_audit_entry", "kind": kind, "entry_id": entry.get("id") if isinstance(entry, dict) else None, "detail": str(error)})
    for key in slabs:
        if assembly_seen[key] != 1 or zone_seen[key] != 1:
            errors.append({"code": "slab_component_audit_coverage", "component_id": key, "assemblies": assembly_seen[key], "zones": zone_seen[key]})
    for opening in audit.get("openings", []):
        try:
            _audit_footprint(opening["footprint"])
            if not opening.get("source_entity_ids") or not opening.get("system_id"):
                raise ValueError("Slab opening requires system identity and source evidence")
        except (KeyError, TypeError, ValueError) as error:
            errors.append({"code": "invalid_slab_opening_audit", "detail": str(error)})
    riser_seen, entry_ids = defaultdict(set), set()
    entries = audit.get("step_risers", [])
    if not isinstance(entries, list):
        return [*errors, {"code": "invalid_slab_step_riser_audit"}]
    for entry in entries:
        if _edge_aligned(entry):
            continue
        try:
            if not entry.get("id") or entry["id"] in entry_ids:
                raise ValueError("Riser audit requires unique entry IDs")
            entry_ids.add(entry["id"])
            status = entry["status"]
            if status not in {"bridged_gap", "already_continuous"}:
                raise ValueError("Riser gap is not completely resolved")
            ids = entry["component_ids"]
            if not isinstance(ids, list) or len(set(ids)) != len(ids) or any(key not in risers for key in ids):
                raise ValueError("Riser audit components must identify actual step-riser groups")
            if bool(ids) != (status == "bridged_gap"):
                raise ValueError("Only a bridged positive gap may contain riser solids")
            for key in ids:
                riser_seen[key].add(entry["id"])
            lower = entry["lower_horizontal_component_ids"]
            upper = entry["upper_horizontal_component_ids"]
            if not lower or not upper or set(lower) & set(upper) or any(key not in slabs for key in [*lower, *upper]):
                raise ValueError("Riser audit requires distinct actual horizontal hosts on both sides")
            if any(slabs[key].get("slab_system_id") != entry["system_id"] for key in [*lower, *upper]):
                raise ValueError("Riser and horizontal host systems differ")
            from shapely.geometry import MultiLineString
            lines = MultiLineString([[_point(point) for point in line] for line in entry["shared_boundary"]["lines"]])
            if lines.is_empty or lines.length <= .01 or not entry.get("source_entity_ids"):
                raise ValueError("Riser requires nonempty shared boundary and source provenance")
            width = _number(entry["horizontal_thickness_mm"], "riser horizontal thickness", positive=True)
            bottom, top = _number(entry["base_z_mm"], "riser base"), _number(entry["top_z_mm"], "riser top")
            if abs(_number(entry["gap_height_mm"], "riser gap") - top + bottom) > .01:
                raise ValueError("Riser gap dimensions are inconsistent")
            if status == "bridged_gap":
                if top - bottom <= .01:
                    raise ValueError("Bridged riser gap must have positive height")
                shape = _audit_footprint(entry["footprint"])
                _audit_footprint(entry["requested_footprint"])
                _audit_footprint(entry["lower_contact_footprint"])
                _audit_footprint(entry["upper_contact_footprint"])
                expected_area = _number(entry.get("expected_area_mm2", entry.get("requested_area_mm2")), "riser area", positive=True)
                expected_volume = _number(entry["expected_volume_mm3"], "riser volume", positive=True)
                if abs(shape.area - expected_area) > max(.1, expected_area * 1e-5):
                    raise ValueError("Riser audit area disagrees with its approved footprint")
                slices = entry.get("coverage_slices")
                if not isinstance(slices, list) or not slices:
                    raise ValueError("A positive gap requires explicit vertical coverage slices")
                cursor, slice_volume, slice_ids = bottom, 0., set()
                for section in slices:
                    lo = _number(section["base_z_mm"], "riser slice base")
                    hi = _number(section["top_z_mm"], "riser slice top")
                    if abs(lo - cursor) > .01 or hi - lo <= .01 or hi > top + .01:
                        raise ValueError("Riser slices must continuously partition the complete vertical gap")
                    cursor = hi
                    section_shape = _optional_audit_footprint(section["footprint"])
                    _optional_audit_footprint(section["existing_horizontal_footprint"])
                    section_ids = section["component_ids"]
                    if any(key not in ids for key in section_ids):
                        raise ValueError("Riser slice component is outside the audited connection")
                    slice_ids.update(section_ids)
                    slice_volume += section_shape.area * (hi - lo)
                    if any(abs(risers[key]["base_z_mm"] - lo) > .01 or abs(risers[key]["height_mm"] - hi + lo) > .01 for key in section_ids):
                        raise ValueError("Riser component does not match its vertical event slice")
                if abs(cursor - top) > .01 or slice_ids != set(ids) or abs(expected_volume - slice_volume) > max(.1, expected_volume * 1e-5):
                    raise ValueError("Riser slice coverage or volume is inconsistent")
                for key in ids:
                    group = risers[key]
                    if (group.get("slab_system_id") != entry["system_id"]
                            or group.get("host_slab_role") != _slab_role(slabs[lower[0]])
                            or abs(group["horizontal_thickness_mm"] - width) > .01):
                        raise ValueError("Riser group dimensions or host identities disagree with its audit")
            elif top - bottom > .01:
                raise ValueError("A positive vertical gap cannot be marked already continuous")
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            errors.append({"code": "invalid_slab_step_riser_audit", "entry_id": entry.get("id") if isinstance(entry, dict) else None, "detail": str(error)})
    for key in risers:
        if _edge_aligned(risers[key]):
            continue
        references = risers[key].get("riser_audit_ids")
        declared = set(references) if isinstance(references, list) else set()
        if not riser_seen[key] or declared != riser_seen[key] or len(declared) != len(references or []):
            errors.append({"code": "slab_step_riser_audit_coverage", "component_id": key, "audit_entries": sorted(riser_seen[key])})
        host_rows = [entry for entry in entries if isinstance(entry, dict) and entry.get("id") in riser_seen[key]]
        lower = {identity for entry in host_rows for identity in entry.get("lower_horizontal_component_ids", [])}
        upper = {identity for entry in host_rows for identity in entry.get("upper_horizontal_component_ids", [])}
        group = risers[key]
        if (set(group.get("lower_horizontal_component_ids", [])) != lower
                or set(group.get("upper_horizontal_component_ids", [])) != upper
                or group.get("host_system_id", group.get("slab_system_id")) != group.get("slab_system_id")):
            errors.append({"code": "slab_step_riser_host_provenance_mismatch", "component_id": key})
        host_sources = {identity for host in lower | upper if host in slabs for identity in slabs[host].get("source_entity_ids", [])}
        if not host_sources.issubset(set(group.get("source_entity_ids", []))):
            errors.append({"code": "slab_step_riser_source_provenance_incomplete", "component_id": key})
    precision = _slab_geometry_precision_audit(payload)
    errors.extend({"code": "invalid_slab_geometry_precision", "detail": check}
                  for check in precision["checks"] if not check["pass"])
    if not errors and (edge_systems or any(_edge_aligned(group) for group in risers.values())):
        rows = [{"id": key, "category": group["category"], "tag": group.get("tag"), "footprint": _audit_footprint(group),
                 "base_z_mm": group["base_z_mm"], "top_z_mm": group["base_z_mm"] + group["height_mm"],
                 "volume_mm3": _audit_footprint(group).area * group["height_mm"]} for key, group in all_slabs.items()]
        checked = _saved_edge_aligned_slab_audit(payload, rows)
        errors.extend({"code": "invalid_edge_aligned_slab_audit", "detail": check} for check in checked["checks"] if not check["pass"])
    return errors


def validate_building_cut_payload(payload):
    """Check an explicit RC subtraction audit; no material is repaired here."""
    if any(group.get("mode") == "boundary_mesh" for group in payload.get("groups", [])):
        from dwg_semantic.geometry.slabs.whole_slabs import expanded_payload
        payload = expanded_payload(payload)
    groups = {group["id"]: group for group in payload.get("groups", [])}
    cut_parts = {key for key, group in groups.items() if group.get("original_component_id")}
    audit = payload.get("base_component_cut_audit")
    if audit is None:
        return [{"code": "building_cut_audit_required"}] if cut_parts else []
    if not isinstance(audit, dict) or audit.get("schema") != "dwg-building-slab-cuts-v1":
        return [{"code": "invalid_building_cut_audit_schema"}]
    if not audit.get("enabled"):
        return [{"code": "disabled_building_cut_has_modified_parts"}] if cut_parts else []
    errors, seen_parts = [], set()
    try:
        originals = {group["id"]: group for group in audit["original_groups"]}
        targets = audit["target_component_ids"]
        if len(originals) != len(audit["original_groups"]) or set(targets) != set(originals) or len(set(targets)) != len(targets):
            raise ValueError("Cut original snapshots must exactly identify the distinct target IDs")
        from dwg_semantic.geometry.slabs.slab_contacts import TARGET_CATEGORIES
        if any(group["category"] not in TARGET_CATEGORIES for group in originals.values()):
            raise ValueError("RC subtraction requires explicit source-bound vertical components")
        cutters = {group["id"]: group for group in audit["cutters"]}
        if len(cutters) != len(audit["cutters"]) or any(groups.get(key) != group or group.get("category") != "slab" for key, group in cutters.items()):
            raise ValueError("Cutters must be exact actual approved RC solid snapshots")
        if {row["original_component_id"] for row in audit["cuts"]} != set(targets) or len(audit["cuts"]) != len(targets):
            raise ValueError("Every target requires exactly one material subtraction audit")
        for row in audit["cuts"]:
            original = originals[row["original_component_id"]]
            ids = row["result_component_ids"]
            if len(set(ids)) != len(ids) or any(key not in groups or key in seen_parts for key in ids):
                raise ValueError("Cut remaining parts must identify distinct actual saved components")
            seen_parts.update(ids)
            if any(key not in cutters for key in row["rc_cutter_component_ids"]):
                raise ValueError("Cut connection contains an unapproved RC cutter")
            for key in ids:
                group = groups[key]
                if group.get("original_component_id", key) != original["id"]:
                    raise ValueError("Remaining material lost its original component identity")
                for field in ("category", "tag", "source_layer", "source_layers", "source_entity_ids", "source_handles"):
                    if group.get(field) != original.get(field):
                        raise ValueError("Subtraction changed original category, Tag or primary source provenance")
            if (abs(row["nominal_base_z_mm"] - original["base_z_mm"]) > .01
                    or abs(row["nominal_top_z_mm"] - original["base_z_mm"] - original["height_mm"]) > .01):
                raise ValueError("Subtraction audit changed the original nominal height range")
            slices = row["z_slices"]
            if row.get("status") == "untouched_no_positive_intersection":
                if row["rc_cutter_component_ids"] or ids != [original["id"]] or groups.get(original["id"]) != original:
                    raise ValueError("A nonintersecting target must remain exactly unchanged")
                if not slices:
                    continue
            cursor = original["base_z_mm"]
            for section in slices:
                lo, hi = _number(section["base_z_mm"], "cut slice base"), _number(section["top_z_mm"], "cut slice top")
                if abs(cursor - lo) > 1e-6 or hi - lo <= 1e-6 or any(key not in row["rc_cutter_component_ids"] for key in section["active_cutter_ids"]):
                    raise ValueError("Subtraction event slices are incomplete or use a foreign cutter")
                _optional_audit_footprint(section["remaining_footprint"])
                cursor = hi
            if not slices or abs(cursor - original["base_z_mm"] - original["height_mm"]) > 1e-6:
                raise ValueError("Subtraction slices do not cover the complete original height")
        if cut_parts - seen_parts:
            raise ValueError("A cut component has no original snapshot audit")
        if not audit.get("all_pass"):
            raise ValueError("RC material subtraction has unresolved preparation checks")
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        errors.append({"code": "invalid_building_cut_audit", "detail": str(error)})
    return errors


def validate_whole_payload(payload):
    """Independently bind faces, actual cells and source audit before writing."""
    mesh_groups = [row for row in payload.get("groups", []) if row.get("mode") == "boundary_mesh"]
    audit = payload.get("whole_slab_audit")
    if not mesh_groups:
        return [] if audit is None else [{"code": "whole_slab_audit_without_material"}]
    errors = []
    try:
        if not isinstance(audit, dict) or audit.get("schema") not in (AUDIT_SCHEMA, LEGACY_AUDIT_SCHEMA):
            raise ValueError("Whole material requires its complete source-bound audit")
        legacy = audit["schema"] == LEGACY_AUDIT_SCHEMA
        records = {row["component_id"]: row for row in audit["systems"]}
        if len(records) != len(audit["systems"]) or set(records) != {row["id"] for row in mesh_groups}:
            raise ValueError("Whole source records must match every actual whole component")
        original = audit["source_prism_payload"] if legacy else {
            "groups": source_prism_groups(payload), "slab_audit": payload["slab_audit"]}
        if len({row["id"] for row in original["groups"]}) != len(original["groups"]):
            raise ValueError("Original source prism component IDs must be unique")
        legacy_errors = validate_slab_payload(original)
        if legacy_errors:
            raise ValueError("Original source prism audit is invalid: " + str(legacy_errors))
        whole_systems = {row["slab_system_id"] for row in mesh_groups}
        remaining = [row for row in payload.get("groups", []) if row.get("category") == "slab" and row.get("mode") != "boundary_mesh"]
        expected_remaining = [row for row in original["groups"] if row.get("slab_system_id") not in whole_systems]
        if legacy and digest(sorted(remaining, key=lambda row:row["id"])) != digest(sorted(expected_remaining, key=lambda row:row["id"])):
            raise ValueError("Unselected prism systems changed during whole assembly")
        for group in mesh_groups:
            record = records[group["id"]]
            cells = group["construction_cells"]
            if group["category"] != "slab" or group["tag"] != record["primary_tag"]:
                raise ValueError("Whole assembly category or primary source Tag changed")
            if digest(cells) != record["construction_cells_sha256"] or digest(group["faces"]) != record["boundary_sha256"]:
                raise ValueError("Whole material changed after review")
            recipe = record["recipe"] if legacy and record["mode"] == "whole_uniform_thickness" else group["evidence"]["construction_recipe"]
            shared_xy = recipe.get("boundary_control") == "top"
            intervals, expected = boundaries(cells, shared_xy=shared_xy)
            if digest(expected) != digest(group["faces"]):
                raise ValueError("Boundary faces are not the exterior union of reviewed cells")
            if legacy:
                if digest(_sections(intervals)) != digest(record["z_slices"]):
                    raise ValueError("Whole material intervals differ from the reviewed cells")
            elif _section_digest(intervals) != record["sections_sha256"]:
                raise ValueError("Whole material intervals changed after review")
            closed = topology(group["faces"])
            if not closed["all_closed"] or closed["shell_count"] != 1:
                raise ValueError("Whole material is not one closed shell")
            volume = sum(row["geometry"].area*(row["top_z_mm"]-row["base_z_mm"]) for row in intervals)
            if abs(volume-group["volume_mm3"]) > max(.1, volume*1e-8):
                raise ValueError("Whole volume differs from independently unioned source intervals")
            if not legacy and (
                record["system_id"] != group["slab_system_id"] or record["mode"] != group["assembly_mode"]
                or record["source_tags"] != group["original_zone_tags"] or digest(record["topology"]) != digest(closed)
                or abs(volume - record["expected_volume_mm3"]) > max(.1, volume * 1e-8)
            ):
                raise ValueError("Whole material audit differs from the actual component")
            if record["mode"] == "whole_union":
                if legacy and digest(_sections(interval_rows(record["source_prisms"]))) != digest(record["z_slices"]):
                    raise ValueError("Whole source material intervals changed")
            elif record["mode"] == "whole_uniform_thickness":
                if not legacy and digest(record["original_prisms"]) != record["original_prisms_sha256"]:
                    raise ValueError("Original source prism evidence changed")
                thickness = recipe["nominal_thickness_mm"]
                gross = recipe["gross_source_prisms"]
                if validate_slab_payload({"groups": gross, "slab_audit": recipe["gross_source_audit"]}):
                    raise ValueError("Whole thickness has invalid gross source sections")
                rebuilt = uniform_sections(gross, recipe["source_openings"], thickness,
                                           recipe.get("local_side_changes", []),
                                           control=recipe.get("boundary_control", "bottom"),
                                           corner_relief_mm=recipe.get("corner_relief_mm", 0))
                if len(rebuilt)!=len(intervals):
                    raise ValueError('Whole thickness lost a source Z interval')
                for section,expected_section in zip(intervals,rebuilt):
                    if (section['base_z_mm'],section['top_z_mm'])!=(expected_section['base_z_mm'],expected_section['top_z_mm']):
                        raise ValueError('Whole thickness source Z events changed')
                    expected_slice=shape(expected_section['footprint'])
                    if shared_xy:
                        from dwg_semantic.geometry.mesh_union import WELD_MM
                        actual = section["geometry"]
                        mismatch = (expected_slice.difference(actual.buffer(2 * WELD_MM)).area
                                    + actual.difference(expected_slice.buffer(2 * WELD_MM)).area)
                    else:
                        mismatch = expected_slice.symmetric_difference(section["geometry"]).area
                    if mismatch > .001:
                        raise ValueError("Whole thickness geometry differs from the source heightfield and openings")
            else:
                raise ValueError("Unknown whole slab construction mode")
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        errors.append({"code": "invalid_whole_slab_material", "detail": str(error)})
    return errors
