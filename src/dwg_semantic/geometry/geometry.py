"""Prepare and validate source-bound solids."""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from itertools import count

from shapely.geometry import box
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import (
    _point,
    _source_layers,
    _source_plane,
    as_finite_number as _number,
    json_sha256 as _json_hash,
    polygon_parts as _parts,
    raw_layer as _raw_layer,
)
from dwg_semantic.geometry.geometry_support import area_tolerance
from dwg_semantic.geometry.slabs.slab_validation import (
    _solid_overlaps,
    evaluate_slab_joins,
    validate_slab_payload,
)
from dwg_semantic.recognition.source_entities import _entities, _source, entity_key
from dwg_semantic.recognition.source_footprints import _footprint, _geometry, _linework


SOLID_CATEGORIES = {"architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory", "slab"}

CATEGORIES = SOLID_CATEGORIES | {"opening", "reference", "exclude"}


def _opening_order(item, sources):
    """Cut order follows actual source scope, never a revision's candidate SHA.

    Child IDs/host lineage encode the sequence of cuts. Rebinding an unchanged
    source instance must therefore preserve that sequence in a full replay too.
    Geometry and role distinguish multiple openings supported by the same leaf.
    """
    import ntpath
    shape, record = item
    anchors = []
    for identity in record.get('source_entity_ids', []):
        source = sources.get(identity, {})
        anchors.append((ntpath.normcase(ntpath.normpath(str(source.get('source_file') or record.get('source_id') or ''))),
                        str(source.get('instance_path') or ''),
                        str(source.get('source_handle') or source.get('handle') or '')))
    return (tuple(sorted(anchors)), str(record.get('source_layer') or ''),
            str(record.get('semantic_subrole') or ''), shape.normalize().wkb_hex,
            float(record['base_z_mm']), float(record['height_mm']))


def _opening_axis(opening, record):
    axis=record.get("opening_assembly_audit",{}).get("axis_world_mm")
    if axis:
        return axis
    corners=list(opening.minimum_rotated_rectangle.exterior.coords)
    first,second=max(zip(corners,corners[1:]),key=lambda edge:math.dist(*edge))
    length=math.dist(first,second)
    ux,uy=(second[0]-first[0])/length,(second[1]-first[1])/length
    center=opening.centroid
    return [[center.x-ux*length/2,center.y-uy*length/2],[center.x+ux*length/2,center.y+uy*length/2]]


def _nested_accessory_decision_audit(classification, decisions, entities, payload=None):
    """Resolve only explicit nested-metal requests against exact object choices.

    Classification remains immutable source evidence. Layer defaults and global
    heights cannot acknowledge an independently discovered nested metal leaf.
    """
    requests = classification.get("audits", {}).get("nested_accessory_decision_requests", [])
    if not requests:
        return None, set()
    available = {entity_key(entity) for entity in entities}
    overrides = decisions.get("object_overrides", {})
    audit = {"schema": "dwg-nested-accessory-review-v1", "requests": [], "resolved_request_ids": [], "unresolved_request_ids": []}
    unresolved_sources = set()
    for request in requests:
        source_ids = request.get("source_entity_ids", [])
        source_rows = []
        if not isinstance(source_ids, list) or not source_ids or any(not isinstance(key, str) or not key for key in source_ids):
            source_ids = []
        for identity in source_ids:
            override = overrides.get(identity)
            issues = []
            if identity not in available:
                issues.append("source_entity_not_available")
            if not isinstance(override, dict):
                override = {}
                issues.append("exact_source_entity_id_object_override_required")
            category = override.get("category")
            if category in {"reference", "exclude"}:
                if not isinstance(override.get("reason"), str) or not override["reason"].strip():
                    issues.append("explicit_reference_or_exclusion_reason_required")
            elif category == "curtain_accessory":
                for field, positive in (("base_z_mm", False), ("height_mm", True)):
                    try:
                        if field not in override or isinstance(override[field], bool):
                            raise ValueError("explicit numeric field required")
                        _number(override[field], field, positive=positive)
                    except (TypeError, ValueError, OverflowError):
                        issues.append("explicit_finite_" + field + ("_positive_required" if positive else "_required"))
                if override.get("footprint_confirmed") is not True and not override.get("footprint"):
                    issues.append("explicit_footprint_or_footprint_confirmation_required")
            else:
                issues.append("explicit_curtain_accessory_reference_or_exclude_category_required")
            if payload is not None and not issues:
                field = "groups" if category == "curtain_accessory" else "references" if category == "reference" else "excluded"
                matches = [row for row in payload.get(field, []) if identity in row.get("source_entity_ids", [row.get("id")])]
                if not matches or (category == "curtain_accessory" and any(row.get("category") != category for row in matches)):
                    issues.append("confirmed_source_not_materialized_in_its_selected_disposition")
            status = "unresolved" if issues else "resolved" if payload is not None else "decision_complete_pending_geometry"
            if issues:
                unresolved_sources.add(identity)
            source_rows.append({"source_entity_id": identity, "category": category, "status": status,
                                "reason": override.get("reason"), "semantic_subrole": override.get("semantic_subrole"), "base_z_mm": override.get("base_z_mm"),
                                "height_mm": override.get("height_mm"), "issues": issues})
        resolved = bool(source_rows) and all(not row["issues"] for row in source_rows)
        request_id = request.get("id")
        audit["requests"].append({"request_id": request_id, "source_entity_ids": source_ids,
                                  "source_layer": request.get("source_layer"), "bbox": request.get("bbox"),
                                  "status": "resolved" if resolved and payload is not None else "decision_complete_pending_geometry" if resolved else "unresolved",
                                  "source_decisions": source_rows,
                                  "issues": [] if source_rows else ["request_has_no_valid_source_entity_ids"]})
        audit["resolved_request_ids" if resolved else "unresolved_request_ids"].append(request_id)
    return audit, unresolved_sources


class _OpeningFootprints:
    """Ordered footprint queries with incremental changes between opening cuts."""

    def __init__(self, groups, polygon, *, categories=None, skip_invalid=False):
        self.polygon = polygon
        self.categories = categories
        self.skip_invalid = skip_invalid
        self.rows = {}
        self.positions = {}
        self.sequence = count()
        self.pending = []
        self.changes = 0
        self.add(groups)
        self._rebuild()

    def _rebuild(self):
        self.indexed = list(self.rows)
        self.tree = STRtree([footprint for _, footprint in self.rows.values()])
        self.pending.clear()
        self.changes = 0

    def add(self, groups):
        for group in groups:
            if self.categories is not None and group.get("category") not in self.categories:
                continue
            try:
                footprint = self.polygon(group["outer"], group.get("holes", []))
            except (KeyError, TypeError, ValueError, OverflowError):
                if self.skip_invalid:
                    continue
                raise
            position = next(self.sequence)
            self.positions[id(group)] = position
            self.rows[position] = (group, footprint)
            self.pending.append(position)
            self.changes += 1

    def remove(self, group):
        del self.rows[self.positions.pop(id(group))]
        self.changes += 1

    def query(self, opening, padding=0.):
        if self.changes >= max(32, math.isqrt(len(self.rows))):
            self._rebuild()
        if opening.is_empty:
            return iter(())
        xmin, ymin, xmax, ymax = opening.bounds
        xmin, ymin, xmax, ymax = xmin - padding, ymin - padding, xmax + padding, ymax + padding
        envelope = box(xmin, ymin, xmax, ymax)
        candidates = [self.indexed[index] for index in self.tree.query(envelope)]
        for position in self.pending:
            row = self.rows.get(position)
            if row is not None:
                x0, y0, x1, y1 = row[1].bounds
                if x0 <= xmax and xmin <= x1 and y0 <= ymax and ymin <= y1:
                    candidates.append(position)
        return (self.rows[position] for position in sorted(candidates) if position in self.rows)


def _clearance_conflicts(groups, opening, bottom, height):
    conflicts = []
    for group, material in groups.query(opening):
        overlap_z = min(bottom + height, group["base_z_mm"] + group["height_mm"]) - max(bottom, group["base_z_mm"])
        if overlap_z > .01 and opening.intersection(material).area > area_tolerance(opening, material):
            conflicts.append(group["id"])
    return conflicts


def apply_selection_opening_patches(payload: dict, decisions: dict) -> dict:
    """Apply reviewed CAD-selection openings to any prepared model payload.

    This runs after ordinary, prepared-plan, or slab composition so a local
    correction does not require replacing the established model generator.
    Each patch is still part of ``decisions.json`` and therefore covered by the
    normal review hash and explicit approval gate.
    """
    _, Polygon, _, _, orient = _geometry()
    result = json.loads(json.dumps(payload))
    proposal_reviews = decisions.get("opening_selection_reviews") or []
    for review in proposal_reviews:
        for issue in review.get("blockers") or []:
            result.setdefault("blockers", []).append({
                "code": "cad_selection_opening_proposal_blocked",
                "proposal_sha256": review.get("proposal_sha256"),
                "detail": issue,
            })
    patches = decisions.get("opening_patches") or []
    if not patches:
        return result
    if not isinstance(patches, list):
        result.setdefault("blockers", []).append({"code": "invalid_opening_patches_collection"})
        return result

    audit = result.setdefault("selection_opening_audit", [])
    ordinary_audit = result.setdefault("opening_audit", [])
    applied_ids = {str(item.get("id")) for item in audit}
    source_sha = str(decisions.get("source_sha256") or "")

    def identifiers(group):
        return {
            str(group.get("id") or ""),
            *[str(value) for value in group.get("host_lineage_ids", [])],
            *[str(value) for value in group.get("source_entity_ids", [])],
            *[str(value) for value in group.get("source_handles", [])],
        } - {""}

    def patch_block(code, patch, **extra):
        result.setdefault("blockers", []).append({
            "code": code,
            "opening_patch_id": patch.get("id"),
            "selection_handle": patch.get("selection_handle"),
            **extra,
        })

    hosts = None
    for patch in patches:
        if not isinstance(patch, dict) or patch.get("schema") != "dwg-cad-selection-opening-patch-v1":
            patch_block("invalid_selection_opening_patch_schema", patch if isinstance(patch, dict) else {})
            continue
        identity = str(patch.get("id") or "")
        if not identity or identity in applied_ids:
            patch_block("duplicate_or_missing_selection_opening_patch_id", patch)
            continue
        applied_ids.add(identity)
        if not source_sha or patch.get("source_sha256") != source_sha:
            patch_block("selection_opening_source_mismatch", patch)
            continue
        try:
            footprint = patch["footprint"]
            opening = Polygon([_point(point) for point in footprint["outer"]],
                              [[_point(point) for point in ring] for ring in footprint.get("holes", [])])
            if not opening.is_valid or opening.area <= .1:
                raise ValueError("opening footprint must be a valid positive-area polygon")
            bottom = _number(patch.get("base_z_mm", 0), "base_z_mm")
            height = _number(patch.get("height_mm"), "height_mm", positive=True)
            lintel = bottom + height
            requested_hosts = {str(value) for value in patch.get("host_ids") or [] if str(value)}
            if not requested_hosts:
                raise ValueError("selection opening requires explicit host_ids")
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            patch_block("invalid_selection_opening_geometry", patch, detail=str(error))
            continue

        if hosts is None:
            hosts = _OpeningFootprints(result.get("groups", []), Polygon,
                                       categories={"architectural_wall", "structural_wall", "curtain"},
                                       skip_invalid=True)
        possible = []
        for group, host in hosts.query(opening, padding=.6):
            if not (identifiers(group) & requested_hosts):
                continue
            try:
                host_bottom = _number(group.get("base_z_mm", 0), "host base_z_mm")
                host_height = _number(group.get("height_mm"), "host height_mm", positive=True)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            host_top = host_bottom + host_height
            if min(lintel, host_top) - max(bottom, host_bottom) <= .001:
                continue
            if host.distance(opening) <= .6:
                possible.append((group, host))
        matched = {value for group, _ in possible for value in identifiers(group)}
        if not possible or not requested_hosts.issubset(matched):
            patch_block("selection_opening_requested_host_missing", patch,
                        host_ids=sorted(requested_hosts - matched))
            continue

        replacements = []
        affected = []
        failed_height = False
        for group, host in possible:
            host_bottom = float(group.get("base_z_mm", 0))
            host_top = host_bottom + float(group["height_mm"])
            cut = host.intersection(opening)
            if cut.area <= area_tolerance(host,opening):
                continue
            if lintel > host_top + .001 or bottom < host_bottom - .001:
                patch_block("selection_opening_outside_host_height", patch, host_id=group.get("id"))
                failed_height = True
                continue
            affected.append(group)
            lineage = sorted({*group.get("host_lineage_ids", []), str(group.get("id"))})
            regions = [(part, host_bottom, host_top - host_bottom, "side")
                       for part in _parts(host.difference(opening))]
            if bottom > host_bottom:
                regions.extend((part, host_bottom, bottom - host_bottom, "sill")
                               for part in _parts(cut))
            if host_top > lintel:
                regions.extend((part, lintel, host_top - lintel, "lintel")
                               for part in _parts(cut))
            for index, (part, z_value, part_height, role) in enumerate(regions):
                part = orient(part, sign=1.0)
                child = dict(group)
                child.update({
                    "id": f"{group['id']}/{identity}/{role}/{index}",
                    "name": f"{group.get('name', group['id'])} {role} {index + 1}",
                    "outer": [list(point) for point in part.exterior.coords][:-1],
                    "holes": [[list(point) for point in ring.coords][:-1] for ring in part.interiors],
                    "base_z_mm": z_value,
                    "height_mm": part_height,
                    "area_mm2": part.area,
                    "host_lineage_ids": lineage,
                    "opening_ids": sorted({*group.get("opening_ids", []), identity}),
                    "opening_part_role": role,
                    "selection_opening_source_entity_ids": list(patch.get("source_entity_ids") or []),
                    "evidence": [*group.get("evidence", []), "reviewed_cad_selection_opening_subtraction"],
                })
                if "volume_mm3" in child:
                    child["volume_mm3"] = part.area * part_height
                replacements.append(child)
        if failed_height:
            continue
        if not affected:
            patch_block("selection_opening_does_not_cut_requested_host", patch)
            continue
        affected_ids = {id(group) for group in affected}
        result["groups"] = [group for group in result.get("groups", []) if id(group) not in affected_ids]
        result["groups"].extend(replacements)
        for group in affected:
            hosts.remove(group)
        hosts.add(replacements)
        opening_record = {
            "id": identity,
            "source": "autocad_pickfirst_selection",
            "selection_handle": patch.get("selection_handle"),
            "selection_snapshot_sha256": patch.get("selection_snapshot_sha256"),
            "source_entity_ids": list(patch.get("source_entity_ids") or []),
            "host_ids": sorted(requested_hosts),
            "cut_host_ids": [str(group.get("id")) for group in affected],
            "result_component_ids": [str(group.get("id")) for group in replacements],
            "clearance_footprint": patch["footprint"],
            "base_z_mm": bottom,
            "height_mm": height,
            "footprint_basis": patch.get("footprint_basis"),
        }
        audit.append(opening_record)
        ordinary_audit.append({key: value for key, value in opening_record.items()
                               if key in {"id", "host_ids", "cut_host_ids", "clearance_footprint",
                                          "base_z_mm", "height_mm"}})

    final_footprints = None
    for opening_record in audit:
        try:
            footprint = opening_record["clearance_footprint"]
            opening = Polygon(footprint["outer"], footprint.get("holes", []))
        except (KeyError, TypeError, ValueError):
            continue
        if final_footprints is None:
            final_footprints = _OpeningFootprints(result.get("groups", []), Polygon)
        conflicts = _clearance_conflicts(final_footprints, opening, opening_record["base_z_mm"],
                                         opening_record["height_mm"])
        if conflicts:
            result.setdefault("blockers", []).append({
                "code": "selection_opening_conflicting_solids",
                "opening_patch_id": opening_record["id"],
                "conflicting_solids": conflicts,
            })
    result["overlap_audit"] = _solid_overlaps(result.get("groups", []))
    result["decisions_digest"] = _json_hash(decisions)
    return result


def validate_opening_clearance(payload):
    from shapely.geometry import Polygon
    issues = []
    footprints = None
    for opening in payload.get('opening_audit', []):
        footprint = Polygon(opening['clearance_footprint']['outer'], opening['clearance_footprint'].get('holes', []))
        if footprints is None:
            footprints = _OpeningFootprints(payload['groups'], Polygon)
        conflicts = _clearance_conflicts(footprints, footprint, opening['base_z_mm'], opening['height_mm'])
        if conflicts:
            issues.append({'code':'opening_conflicting_solids','entity_id':opening['id'],'conflicting_solids':conflicts})
    return issues


def _normalize_candidates(document, classification, decisions, entities, Polygon, payload, tag_lookup, pending, paired, represented, block, reference, make_group, overrides, handles, mapping, unresolved_nested_sources, _source_scope, _opening_scope, _opening_replay):
    from dwg_semantic.geometry.recognized_model import recognized_records
    from dwg_semantic.recognition.source_composites import inherited_leaf_dispositions
    inherited = inherited_leaf_dispositions(classification, {entity_key(row): row for row in entities}, decisions)
    from dwg_semantic.recognition.mixed_roles import facade_reference_by_source
    facade_references = facade_reference_by_source(classification, decisions)
    partition_audit={};construction_inputs={}
    recognized_materials, recognized_openings, recognized_sources, recognition_blockers = recognized_records(
        document, classification, decisions, tag_lookup,partition_audit=partition_audit,
        opening_scope=set(_opening_replay['opening_ids']) if _opening_replay else _opening_scope,
        include_materials=_opening_replay is None, source_scope=_source_scope,construction_inputs=construction_inputs,
        inherited_dispositions=inherited)
    if partition_audit:payload['source_material_partition_audit']=partition_audit
    payload["blockers"].extend(recognition_blockers)
    recognition_pending_sources={key for row in recognition_blockers for key in row.get("source_entity_ids",[])}
    payload["automatic_recognition_transfer"] = {
        "material_candidate_ids": [row["id"] for row in recognized_materials],
        "opening_candidate_ids": [row["id"] for row in recognized_openings],
        "source_entity_ids": sorted(recognized_sources)}
    for row in recognized_materials:
        make_group(Polygon(row["footprint"]["outer"], row["footprint"].get("holes", [])), row,
                   ["source_bound_automatic_plan_topology", "confirmed_category_height_and_footprint"])
    for row in recognized_openings:
        pending.append((Polygon(row["footprint"]["outer"], row["footprint"].get("holes", [])), row))

    for entity in entities:
        key = entity_key(entity)
        if _opening_replay is not None and key not in _opening_replay['opening_source_ids']:
            continue
        if _source_scope is not None and key not in _source_scope:
            continue
        if key in recognized_sources:
            continue
        raw = _raw_layer(entity, payload["source_tag_policy"])
        config = dict(mapping.get(raw) or {})
        override = overrides.get(key)
        handle = str(entity.get("handle") or entity.get("source_handle") or "")
        if override is None and handles[handle] == 1:
            override = overrides.get(handle)
        if override:
            config.update({key: value for key, value in override.items() if value is not None})
        if key in inherited:
            config.update(inherited[key])
        source = _source(entity)
        layers = list(dict.fromkeys(_source_layers(entity, payload["source_tag_policy"])))
        primary = config.get("primary_source_layer")
        if len(layers) > 1 and primary not in layers and key not in inherited:
            payload["blockers"].append({"code": "ambiguous_primary_source_layer", "entity_id": key, "source_layers": layers})
            continue
        raw = str(primary) if primary else raw
        category = config.get("category")
        record = {"id": key, "name": str(config.get("name") or key), "category": category, "source_layer": raw, "source_layers": layers, "source_handles": list(entity.get("source_handles") or ([handle] if handle else [])), "source_entity_ids": [key], "source_id": source, "tag": tag_lookup.get((source, raw), raw), "original_layer": entity.get("original_layer", entity.get("layer")), "effective_layer": entity.get("effective_layer", entity.get("layer")), "block_layer": entity.get("block_layer"), "instance_path": entity.get("instance_path"), "config": config}
        if config.get('opening_height_binding'):record['opening_height_binding']=config['opening_height_binding']
        if isinstance(override, dict) and override.get("semantic_subrole") is not None:
            record["semantic_subrole"] = override["semantic_subrole"]
        try:
            lines = _linework(entity)
            record["segments"] = [{"start": list(line.coords[0]), "end": list(line.coords[-1])} for line in lines]
            if key in facade_references and key not in inherited:
                record.update(category="reference", facade_reference_candidate_id=facade_references[key]["id"])
                reference(record, "geometric_facade_reference_candidate")
                continue
            if key in recognition_pending_sources and key not in inherited:
                reference(record,"automatic_material_or_opening_assembly_requires_decision")
                continue
            if key in unresolved_nested_sources and key not in inherited:
                reference(record, "nested_accessory_requires_exact_object_semantic_and_dimension_confirmation")
                continue
            if category not in CATEGORIES:
                block("missing_or_invalid_category", record)
                reference(record, "category_requires_confirmation")
                continue
            if category == "exclude":
                if not str(config.get("reason") or "").strip():
                    block("source_exclusion_requires_explicit_reason",record)
                    reference(record,"exclusion_reason_requires_confirmation")
                    continue
                payload["excluded"].append({"id": key, "source_layer": raw, "source_handles": record["source_handles"], "reason": config["reason"]})
                continue
            if category == "reference":
                record["base_z_mm"] = _number(config.get("base_z_mm", 0), "base_z_mm")
                reference(record, "user_confirmed_reference")
                continue
            record.update(_source_plane(entity))
            if record["source_nonplanar"] and not (config.get("project_to_xy") is True or config.get("footprint")):
                block("nonhorizontal_source_requires_projection_confirmation", record, source_z_range_mm=record["source_z_range_mm"])
                reference(record, "nonhorizontal_source")
                continue
            if record["source_nonplanar"]:
                record["projection_authority"] = "user_explicit_footprint" if config.get("footprint") else "user_confirmed_project_to_xy"
            base = _number(config.get("base_z_mm", 0), "base_z_mm")
            height_value = config.get("height_mm")
            if category == "slab":
                role = config.get("slab_role") or config.get("semantic_role")
                if role not in {"floor_slab", "overhead_slab"}:
                    block("slab_role_requires_confirmation", record)
                    reference(record, "slab_role_requires_confirmation")
                    continue
                record.update(slab_role=role, semantic_role=role, slab_zone_id=config.get("slab_zone_id") or key,
                              slab_system_id=config.get("slab_system_id") or role)
                if height_value is None:
                    height_value = config.get("thickness_mm")
            if height_value is None:
                height_value = decisions.get("opening_height_mm") if category == "opening" else decisions.get("default_height_mm") if category != "slab" else None
            if height_value is None:
                block("height_requires_confirmation", record)
                reference(record, "height_requires_confirmation")
                continue
            record.update(base_z_mm=base, height_mm=_number(height_value, "height_mm", positive=True))
            if category == "slab":
                record["top_z_mm"] = base + record["height_mm"]
            if config.get('source_construction') is not None:
                if config.get('footprint') or config.get('endpoint_evidence'):
                    raise ValueError('Source construction cannot be combined with a baked footprint or endpoint override')
                from dwg_semantic.recognition.source_construction import reconstruct_line_strip
                polygon, record['source_construction'] = reconstruct_line_strip(document, [key],
                    config['source_construction'], base, record['height_mm'], decision_id=key)
                basis = 'replayed_directed_native_source_line_strip'
            else:
                polygon, basis = _footprint(entity, config)
            if polygon is not None:
                if not polygon.is_valid or polygon.area <= 0:
                    block("invalid_source_footprint", record)
                    reference(record, "invalid_source_footprint")
                    continue
                if category in {"architectural_wall", "structural_wall", "curtain"} and basis != "explicit_footprint" and not config.get("footprint_confirmed"):
                    thickness = config.get("thickness_mm")
                    if thickness is None or not polygon.buffer(-_number(thickness, "thickness_mm", positive=True) * 0.55).is_empty:
                        block("closed_contour_may_be_room", record, required="footprint_confirmed or measured thickness_mm")
                        reference(record, "footprint_requires_confirmation")
                        continue
                if category == "opening":
                    pending.append((polygon, record))
                else:
                    make_group(polygon, record, [basis, "approved_category", "approved_height"])
            elif category in {"architectural_wall", "structural_wall", "curtain"} and lines and config.get("thickness_mm"):
                width = _number(config["thickness_mm"], "thickness_mm", positive=True)
                bucket = (source, raw, category, base, record["height_mm"], width)
                paired[bucket].append((record, lines))
            else:
                block("unresolved_footprint", record, source_type=entity.get("type"))
                reference(record, "unsupported_or_open_footprint")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            block("invalid_geometry_or_decision", record, detail=str(exc))
            reference(record, "invalid_geometry_or_decision")

    # Pair only measured sides at the explicitly approved thickness. A side with
    # several possible partners is ambiguous, not a license to fill all strips.
    return construction_inputs


def _assemble_paired_contours(paired, polygonize, unary_union, LineString, Polygon, make_group, block, reference):
    for bucket, items in paired.items():
        width = bucket[-1]
        lines = [(record, line) for record, paths in items for line in paths]
        candidates = defaultdict(list)
        for i, (_, first) in enumerate(lines):
            length = first.length
            if length <= 1e-12:
                continue
            a, b = first.coords[0], first.coords[-1]
            ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
            nx, ny = -uy, ux
            for j in range(i + 1, len(lines)):
                second = lines[j][1]
                second_length = second.length
                if second_length <= 1e-12:
                    continue
                c, d = second.coords[0], second.coords[-1]
                if abs(ux * (d[1] - c[1]) - uy * (d[0] - c[0])) / second_length > 1e-6:
                    continue
                offset = (c[0] - a[0]) * nx + (c[1] - a[1]) * ny
                if abs(abs(offset) - width) > max(0.5, width * .005):
                    continue
                c0, c1 = sorted(((c[0] - a[0]) * ux + (c[1] - a[1]) * uy, (d[0] - a[0]) * ux + (d[1] - a[1]) * uy))
                lo, hi = max(0.0, c0), min(length, c1)
                if hi - lo <= 0.5:
                    continue
                vertices = [(a[0] + ux * lo, a[1] + uy * lo), (a[0] + ux * hi, a[1] + uy * hi), (a[0] + ux * hi + nx * offset, a[1] + uy * hi + ny * offset), (a[0] + ux * lo + nx * offset, a[1] + uy * lo + ny * offset)]
                polygon = Polygon(vertices)
                candidates[i].append((j, polygon))
                candidates[j].append((i, polygon))
        strips = []
        contributors = []
        for i in sorted(candidates):
            if len(candidates[i]) != 1:
                continue
            j, polygon = candidates[i][0]
            if i < j and len(candidates[j]) == 1:
                strips.append(polygon)
                contributors.extend((lines[i][0], lines[j][0]))
        solid = unary_union(strips)
        coverage = solid.buffer(0.6)
        for record, paths in items:
            missing = sum(line.difference(coverage).length for line in paths)
            if missing > 0.6:
                block("unpaired_boundary", record, uncovered_length_mm=round(missing, 3))
                reference(record, "unpaired_boundary")
        for index, polygon in enumerate(_parts(solid)):
            nearby = [record for record, paths in items if any(path.intersection(polygon.buffer(.6)).length > .1 for path in paths)]
            if not nearby:
                continue
            record = dict(nearby[0])
            record.update(id=f"pair:{_json_hash([r['id'] for r in nearby])[:16]}:{index}", name=f"{bucket[1]} [{index + 1}]", source_handles=sorted({h for r in nearby for h in r["source_handles"]}), source_entity_ids=sorted({r["id"] for r in nearby}))
            make_group(polygon, record, ["paired_observed_boundaries", {"approved_thickness_mm": width}])

    # Opening footprints are a separate user decision. They must intersect a
    # named host or connect hosts at both jambs; a free-floating symbol blocks.


def _cut_and_bind_openings(payload, pending, entities, classification, Polygon, make_group, block, reference, record_work):
    from dwg_semantic.geometry.openings.opening_height import capture_recipe
    from dwg_semantic.geometry.openings.host_reconciliation import capture_unit, overtrim_failures
    opening_sources = {entity_key(e):e for e in entities}
    pending.sort(key=lambda item:_opening_order(item,opening_sources))
    opening_recipe = capture_recipe(payload['groups'], pending, classification)
    opening_audit = []
    host_units = []
    coupled_network = classification.get('automatic_plan',{}).get('stage') == 'source_bound_coupled_network_reconstruction'
    host_categories = {"architectural_wall", "structural_wall", "curtain"}
    if coupled_network:
        host_categories.add("column")
    hosts = _OpeningFootprints(payload["groups"], Polygon, categories=host_categories) if pending else None
    for opening, record in pending:
        record_work('opening_geometry', record['id'])
        host_ids = set(record["config"].get("host_ids") or [])
        possible = []
        for group, footprint in hosts.query(opening, padding=.6):
            if host_ids and not ({group["id"], *group.get('host_lineage_ids',[]), *group["source_entity_ids"], *group["source_handles"]} & host_ids):
                continue
            opening_top = record["base_z_mm"] + record["height_mm"]
            host_top = group["base_z_mm"] + group["height_mm"]
            if min(opening_top, host_top) - max(record["base_z_mm"], group["base_z_mm"]) <= .001:
                continue
            if footprint.distance(opening) <= .6:
                possible.append((group, footprint))
        from dwg_semantic.recognition.opening_recognition import host_footprint
        recognition_settings=classification.get('automatic_plan',{}).get('settings',{})
        measured_frame=record.get('opening_assembly_audit',{}).get('host_audit',{}).get('status')=='opposite_jamb_faces_resolved'
        axis = _opening_axis(opening, record)
        gap_hosts=host_footprint(axis,[group for group,_ in possible],
            search=recognition_settings.get('door_host_search_mm',450),
            recess=recognition_settings.get('maximum_frame_recess_mm',150),
            tolerance=recognition_settings.get('host_face_alignment_tolerance_mm',.1),
            allow_frame_bearing=measured_frame)if possible else{}
        if coupled_network:
            from dwg_semantic.geometry.source_gap_material import verified_bearing
            gap_hosts=verified_bearing(opening,record,possible,
                recognition_settings.get('host_face_alignment_tolerance_mm',.1))
        unit = capture_unit(record, opening, axis, gap_hosts, possible)
        if unit:
            host_units.append(unit)
            if overtrim_failures(unit):
                reference(record, "clearance_extends_past_measured_throat")
                continue
        if not possible or (not host_ids and not any(p.intersection(opening).area > .1 for _, p in possible)
                            and gap_hosts.get("status")!="opposite_jamb_faces_resolved"):
            block("opening_hosts_unresolved", record)
            reference(record, "opening_hosts_unresolved")
            continue
        if host_ids:
            matched = {value for group, _ in possible for value in [group["id"], *group.get('host_lineage_ids',[]), *group["source_entity_ids"], *group["source_handles"]]}
            if not host_ids.issubset(matched):
                block("opening_requested_host_missing", record, host_ids=sorted(host_ids - matched))
                reference(record, "opening_requested_host_missing")
                continue
        replacements = []
        affected = []
        for group, footprint in possible:
            record_work('opening_host_cut', group['id'])
            base, top = group["base_z_mm"], group["base_z_mm"] + group["height_mm"]
            bottom, lintel = record["base_z_mm"], record["base_z_mm"] + record["height_mm"]
            cut = footprint.intersection(opening)
            original_base,original_top=group.get('source_host_vertical_extent_mm',[base,top])
            if lintel > original_top + .001 or bottom < original_base - .001:
                block("opening_outside_host_height", record, host_id=group["id"])
                continue
            bottom,lintel=max(bottom,base),min(lintel,top)
            if cut.area <= area_tolerance(footprint,opening):
                continue
            payload["groups"].remove(group)
            hosts.remove(group)
            affected.append(group["id"])
            regions = [(part, base, top - base, "side") for part in _parts(footprint.difference(opening))]
            if bottom > base:
                regions += [(part, base, bottom - base, "sill") for part in _parts(cut)]
            if top > lintel:
                regions += [(part, lintel, top - lintel, "lintel") for part in _parts(cut)]
            for index, (part, z, height, role) in enumerate(regions):
                # GEOS difference can leave a triangle with machine-epsilon
                # width. Remove only a sub-square-micrometre residual that
                # actually collapses on the writer's existing 1e-6 mm lattice;
                # retain its lineage/area audit instead of creating a false
                # host component that fails the roof/native checks later.
                if part.area <= 1e-12:
                    from shapely import set_precision
                    if set_precision(part,1e-6).is_empty:
                        payload.setdefault('collapsed_boolean_residual_audit',[]).append({
                            'host_id':group['id'],'opening_id':record['id'],'role':role,
                            'source_entity_ids':group['source_entity_ids'],'area_mm2':part.area,
                            'footprint':{'outer':list(map(list,part.exterior.coords)),
                                         'holes':[list(map(list,r.coords))for r in part.interiors]},
                            'native_grid_mm':1e-6,'reason':'sub_square_micrometre_boolean_residual_collapses_on_native_lattice'})
                        continue
                child = dict(group)
                child.update(id=f"{group['id']}/{record['id']}/{role}/{index}", name=f"{group['name']} {role} {index + 1}", base_z_mm=z, height_mm=height, opening_part_role=role, opening_ids=sorted(set(group.get("opening_ids", []) + [record["id"]])),source_host_vertical_extent_mm=[original_base,original_top],
                    host_lineage_ids=sorted(set(group.get('host_lineage_ids',[]))|{group['id']}))
                replacements.append((part, child))
        first_added = len(payload["groups"])
        for part, child in replacements:
            make_group(part, child, child["evidence"] + ["approved_opening_subtraction"])
        if coupled_network:
            from dwg_semantic.geometry.source_gap_material import complete_gap
            if gap_hosts.get('status')!='opposite_jamb_faces_resolved':
                block('source_opening_actual_jamb_bearing_unresolved',record)
            else:
                bridge,error=complete_gap(record,possible,gap_hosts)
                if error:payload['blockers'].append(error)
                for part,child in bridge:
                    make_group(part,child,['independently_measured_model_jamb_bearing','source_bound_gap_material_completion'])
        elif not affected:
            # Existing plan gaps need an explicit bridge between two touching
            # jamb hosts. Geometry and heights must agree. Different source
            # materials need an explicit, source-supported primary-layer choice.
            contacts = [(group, footprint.intersection(opening.boundary)) for group, footprint in possible]
            signatures = {(group["category"], group["tag"], group["base_z_mm"], group["height_mm"]) for group, _ in possible}
            farthest = max((first.distance(second) for _, first in contacts for _, second in contacts if not first.is_empty and not second.is_empty), default=0)
            extent = max(opening.bounds[2] - opening.bounds[0], opening.bounds[3] - opening.bounds[1])
            chosen_host=possible[0][0]
            if len(signatures)!=1:
                primary=record['config'].get('lintel_primary_source_layer')
                choices=[g for g,_ in possible if g['source_layer']==primary]
                verticals={(g['base_z_mm'],g['height_mm'])for g,_ in possible}
                choices_valid=choices and len({(g['category'],g['tag'])for g in choices})==1
                chosen_host=choices[0]if choices_valid and len(verticals)==1 else None
            if chosen_host is None or gap_hosts.get("status")!="opposite_jamb_faces_resolved":
                block("opening_jambs_or_lintel_ambiguous", record)
            else:
                host = chosen_host
                top = host["base_z_mm"] + host["height_mm"]
                lintel = record["base_z_mm"] + record["height_mm"]
                if lintel > top:
                    block("opening_outside_host_height", record)
                elif top > lintel:
                    measured = gap_hosts
                    if measured.get("status") != "opposite_jamb_faces_resolved":
                        block("lintel_host_faces_unresolved", record, host_face_audit=measured)
                    else:
                        lintel_shape = Polygon(measured["footprint"]["outer"], measured["footprint"].get("holes", []))
                        child = dict(host)
                        child.update(id=f"lintel:{record['id']}", name=f"{record['name']} lintel", base_z_mm=lintel, height_mm=top - lintel, source_handles=sorted({handle for g, _ in possible for handle in g["source_handles"]}), source_entity_ids=sorted({key for g, _ in possible for key in g["source_entity_ids"]}), opening_ids=[record["id"]], lintel_host_face_audit=measured,
                            source_layers=sorted({layer for g,_ in possible for layer in g['source_layers']}),
                            semantic_role='door_lintel',opening_part_role='lintel')
                        from dwg_semantic.geometry.source_gap_material import inherited_reference_sources
                        references=inherited_reference_sources(g for g,_ in possible)
                        if references or 'reference_source_entity_ids'in child:
                            child['reference_source_entity_ids']=references
                        if len(signatures)!=1:
                            child['lintel_primary_source_layer_decision']=record['config']['lintel_primary_source_layer']
                        traces={p['entity_id']:p for g,_ in possible for p in g.get('source_provenance',[])}
                        if traces:child['source_provenance']=[traces[key]for key in sorted(traces)]
                        make_group(lintel_shape, child, ["measured_opposite_jamb_and_wall_side_faces", "host_category_and_tag_inherited"])
        hosts.add(payload["groups"][first_added:])
        reference(record, "approved_opening_reference")
        opening_audit.append({"id": record["id"], "host_ids": [g["id"] for g, _ in possible], "cut_host_ids": affected, "clearance_footprint": {"outer": [list(p) for p in opening.exterior.coords][:-1], "holes": [[list(p) for p in ring.coords][:-1] for ring in opening.interiors]}, "base_z_mm": record["base_z_mm"], "height_mm": record["height_mm"]})
    return opening_recipe, opening_audit, host_units


def _audit_model_geometry(payload, pending, opening_audit, host_units, classification, decisions, entities, document, _opening_replay, _source_scope):
    if not payload["groups"]:
        payload["blockers"].append({"code": "no_solid_components"})
    payload["opening_audit"] = opening_audit
    from dwg_semantic.geometry.source_gap_material import reconcile_derived_opening_material
    valid_openings={o['id']for o in opening_audit}-{r.get('entity_id')for r in payload['blockers']if isinstance(r,dict)}
    accepted=[{'id':record['id'],'shape':shape,'base_z_mm':record['base_z_mm'],
               'top_z_mm':record['base_z_mm']+record['height_mm']}for shape,record in pending if record['id']in valid_openings]
    payload['groups'],derived_audit=reconcile_derived_opening_material(payload['groups'],accepted)
    if derived_audit:payload['opening_material_reconciliation_audit']=derived_audit
    if host_units:
        from dwg_semantic.geometry.openings.host_reconciliation import audit_units
        units = audit_units(host_units, payload["groups"])
        audit_by_id = {row["id"]: row for row in opening_audit}
        for unit in units:
            if unit["opening_id"] in audit_by_id:
                audit_by_id[unit["opening_id"]]["wall_unit"] = unit
        payload["blockers"].extend({"code": "opening_wall_unit_incomplete", "entity_id": row["opening_id"],
                                    "source_entity_ids": row["opening_source_entity_ids"], **row}
                                   for row in units if row["status"] == "blocked")
    payload['blockers'].extend(validate_opening_clearance(payload))
    height_bindings={r['id']:r['opening_height_binding']for r in payload['references']if r.get('opening_height_binding')}
    for group in payload['groups']:
        local={key:height_bindings[key]for key in group.get('opening_ids',[])if key in height_bindings}
        if local:group['opening_height_bindings']=local
    payload["overlap_audit"] = _solid_overlaps(payload["groups"])
    join_result = evaluate_slab_joins(payload["groups"], policy=payload.get("slab_join_policy"),
                                      _overlaps=payload["overlap_audit"])
    if payload.get("slab_join_policy") is not None:
        payload["slab_join_audit"] = join_result
    payload["blockers"].extend(join_result["invalid_policy"])
    payload["blockers"].extend(validate_slab_payload(payload))
    for conflict in join_result["unresolved_overlaps"]:
        payload["blockers"].append({"code": "overlapping_solid_components", **conflict})
    semantic_audit, _ = (_nested_accessory_decision_audit(classification, decisions, entities, payload)
                         if _opening_replay is None and _source_scope is None else (None, set()))
    if semantic_audit is not None:
        payload["semantic_review_audit"] = semantic_audit
        for request in semantic_audit["requests"]:
            if request["status"] != "resolved":
                issue = {"code": "nested_accessory_decision_requires_confirmation", **request}
                payload["blockers"].append(issue)
                payload["warnings"].append({"code": "nested_accessory_not_modeled_pending_confirmation",
                                            "request_id": request["request_id"], "source_entity_ids": request["source_entity_ids"]})
    # Config is provenance, but storing large inline footprint copies in every
    # reference makes the review unnecessarily heavy. Decisions digest binds it.
    for reference_record in payload["references"]:
        reference_record.pop("config", None)
    from dwg_semantic.geometry.source_accounting import attach_final_source_accounting
    if _opening_replay is None and _source_scope is None:
        payload["blockers"].extend(attach_final_source_accounting(document, payload, decisions, classification))
    from dwg_semantic.geometry.component_assembly import validate_groups as validate_assemblies
    try:validate_assemblies(payload['groups'])
    except (TypeError,ValueError)as error:
        payload['blockers'].append({'code':'component_assembly_invalid','detail':str(error)})
    payload["counts"] = {"source_entities": len(entities), "solids": len(payload["groups"]), "references": len(payload["references"]), "excluded": len(payload["excluded"]), "blockers": len(payload["blockers"])}


def prepare_model(document: dict, classification: dict, decisions: dict, *, _opening_replay=None,
                  _source_scope=None, _opening_scope=None, _source_replay_decisions=None) -> dict:
    """Create a deterministic, fully reviewable geometry payload in millimeters.

    A layer decision is required for every considered source object, unless an
    object override supplies its category. `footprint_confirmed` acknowledges a
    closed wall/curtain contour; alternatively `thickness_mm` verifies a narrow
    region against a user supplied width. Open wall sides are paired only at
    that width and ambiguous or uncovered sides remain blocking references.
    """
    LineString, Polygon, polygonize, unary_union, orient = _geometry()
    from copy import deepcopy
    source_replay_decisions=deepcopy(decisions if _source_replay_decisions is None else _source_replay_decisions)
    from dwg_semantic.core.workflow_observation import record_work
    payload = {"schema": "dwg-skp-model-v2", "units": "mm", "groups": [], "references": [], "blockers": [], "warnings": [], "excluded": [], "tag_mapping": [], "coordinate_policy": "source XY in mm retained; Z per approved base_z_mm", "source_tag_policy": decisions.get("source_tag_policy", "effective"), "source_manifest": document.get("intake", document.get("metadata", {})), "document_digest": _json_hash(document), "decisions_digest": _json_hash(decisions), "classification_digest": _json_hash(classification)}
    from dwg_semantic.recognition.annotation_bindings import resolve_opening_heights, opening_height_targets
    targets=opening_height_targets(document,classification,decisions)if decisions.get('opening_annotation_bindings')is not None else []
    decisions,height_audit=resolve_opening_heights(document,targets,decisions)
    if height_audit is not None:
        payload['opening_height_binding_audit']=height_audit
        payload['blockers'].extend(height_audit['issues'])
    for field in ("slab_audit", "slab_join_policy"):
        if field in decisions:
            payload[field] = json.loads(json.dumps(decisions[field]))
    floor_datum = decisions.get("floor_datum_m")
    if floor_datum is not None:
        try:
            payload["floor_datum_m"] = _number(floor_datum, "floor_datum_m")
            payload["coordinate_policy"] = f"source XY in mm retained; model Z=0 corresponds to floor H={payload['floor_datum_m']:g} m; Z per approved base_z_mm"
        except (TypeError, ValueError) as exc:
            payload["blockers"].append({"code": "invalid_floor_datum", "detail": str(exc)})
    if payload["source_tag_policy"] not in {"effective", "original"}:
        payload["blockers"].append({"code": "invalid_source_tag_policy"})
        return payload
    entities = _entities(document)
    from dwg_semantic.core.primitives import plan_projection_warning
    projection = plan_projection_warning(entities)
    if projection:
        payload["warnings"].append(projection)
    _, unresolved_nested_sources = _nested_accessory_decision_audit(classification, decisions, entities)
    mapping = decisions.get("layer_mapping", {})
    overrides = decisions.get("object_overrides", {})
    handles = Counter(str(e.get("handle") or e.get("source_handle") or "") for e in entities)
    tag_sources = defaultdict(set)
    for entity in entities:
        for layer in _source_layers(entity, payload["source_tag_policy"]):
            tag_sources[layer].add(_source(entity))
    from dwg_semantic.geometry.slabs.slab_modeling import allocate_source_tags
    payload['tag_mapping']=allocate_source_tags(tag_sources)
    tag_lookup = {}
    for binding in payload['tag_mapping']:
        tag_lookup[(binding['source_id'],binding['source_layer'])]=binding['tag']
    pending = []
    paired = defaultdict(list)
    represented = set()

    def block(code, record, **extra):
        payload["blockers"].append({"code": code, "entity_id": record["id"], "source_layer": record["source_layer"], **extra})

    def reference(record, reason):
        if record["id"] in represented:
            return
        represented.add(record["id"])
        payload["references"].append({**record, "mode": "reference_edges", "reason": reason,
                                      **({"anchor_only": True} if record.get("segments") == [] else {})})

    def make_group(polygon, record, evidence):
        record_work('material_generation', record['id'])
        polygon = orient(polygon.normalize(), sign=1.0)
        # The solid's current outer/holes are authoritative. A recognized
        # source footprint must not survive as stale geometry after slicing
        # a host or creating its door lintel.
        group = {key: value for key, value in record.items() if key not in {"segments", "config", "footprint"}}
        group.update({"mode": "solid_extrusion", "outer": [list(p) for p in polygon.exterior.coords][:-1], "holes": [[list(p) for p in ring.coords][:-1] for ring in polygon.interiors], "evidence": evidence, "area_mm2": polygon.area})
        from dwg_semantic.geometry.vertical_extent import attach_bounded_extent
        try:attach_bounded_extent(group,record.get('config',{}))
        except (TypeError,ValueError)as error:
            payload['blockers'].append({'code':'bounded_accessory_extent_invalid','component_id':record['id'],'detail':str(error)})
            return None
        from dwg_semantic.geometry.component_assembly import attach as attach_assembly
        try:attach_assembly(group,record.get('config',{}))
        except (TypeError,ValueError)as error:
            payload['blockers'].append({'code':'component_assembly_invalid','component_id':record['id'],'detail':str(error)})
            return None
        payload["groups"].append(group)
        represented.update(record.get("source_entity_ids", [record["id"]]))
        return group

    construction_inputs = _normalize_candidates(document, classification, decisions, entities, Polygon, payload, tag_lookup, pending, paired, represented, block, reference, make_group, overrides, handles, mapping, unresolved_nested_sources, _source_scope, _opening_scope, _opening_replay)
    _assemble_paired_contours(paired, polygonize, unary_union, LineString, Polygon, make_group, block, reference)
    if _opening_replay is not None:
        payload['groups'] = deepcopy(_opening_replay['materials'])
    opening_recipe, opening_audit, host_units = _cut_and_bind_openings(payload, pending, entities, classification, Polygon, make_group, block, reference, record_work)
    _audit_model_geometry(payload, pending, opening_audit, host_units, classification, decisions, entities, document, _opening_replay, _source_scope)
    from dwg_semantic.recognition.decision_binding import initial_binding
    from dwg_semantic.geometry.initial_index import initial_seed
    payload['decision_context'] = initial_binding(document, decisions)
    payload['initial_component_index'] = initial_seed(document, payload)
    payload['opening_height_recipe'] = opening_recipe
    if _opening_replay is None:
        from dwg_semantic.geometry.material_catalog import bind
        try:bind(payload,document,classification,source_replay_decisions,construction_inputs)
        except (KeyError,TypeError,ValueError)as error:
            payload['blockers'].append({'code':'native_material_family_construction_invalid','detail':str(error)})
    return payload
