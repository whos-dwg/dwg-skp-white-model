"""Source-bound single-shell RC assemblies, connected to the normal planner.

Prisms are retained only as audit/CSG cells. The exported leaf contains the
exterior boundary, not nested slab groups or coincident internal faces.
"""
from __future__ import annotations

import copy
import json

from shapely.ops import unary_union

from dwg_semantic.core.primitives import json_sha256 as digest, polygon_parts as parts
from dwg_semantic.geometry.mesh_union import WELD_MM, boundaries, encoded, shape, topology


MODES = {"prisms", "whole_union", "whole_uniform_thickness"}
CORNER_RELIEF_MM = .1
AUDIT_SCHEMA = "dwg-whole-slab-audit-v2"
LEGACY_AUDIT_SCHEMA = "dwg-whole-slab-audit-v1"


def merged_provenance(rows):
    """Keep complete per-source original/effective layer, placement and roles."""
    traces={}
    for row in rows:
        for source in row.get('sources',[]):
            identity=source['entity_id']
            previous=traces.get(identity)
            if previous is not None:
                if {key:value for key,value in previous.items()if key!='roles'}!={key:value for key,value in source.items()if key!='roles'}:
                    raise ValueError('Conflicting source provenance cannot be merged into one whole slab')
                previous['roles']=sorted(set(previous.get('roles',[]))|set(source.get('roles',[])))
            else:
                traces[identity]=copy.deepcopy(source)
    fields=('source_entity_ids','annotation_source_ids','source_layers','source_handles','unresolved_source_entity_ids')
    return {**{field:sorted({value for row in rows for value in row.get(field,[])})for field in fields},
            'sources':[traces[key]for key in sorted(traces)]}


def cells_of(group):
    return group.get("construction_cells", []) if group.get("mode") == "boundary_mesh" else [group]


def expand_groups(groups):
    return [copy.deepcopy(cell) for group in groups for cell in cells_of(group)]


def expanded_payload(payload):
    result = dict(payload)
    result["groups"] = expand_groups(payload.get("groups", []))
    return result


def source_prism_groups(payload):
    """Recover the source prism inventory shared with the original slab audit."""
    audit = payload.get("whole_slab_audit")
    if not audit:
        return payload["groups"]
    if audit["schema"] == LEGACY_AUDIT_SCHEMA:
        return audit["source_prism_payload"]["groups"]
    records = {row["component_id"]: row for row in audit["systems"]}
    return [prism for group in payload["groups"] if group.get("category") == "slab"
            for prism in records.get(group["id"], {}).get("original_prisms", cells_of(group))]


def _sections(intervals):
    return [{key: value for key, value in row.items() if key != "geometry"}
            | {"footprint": encoded(row["geometry"])} for row in intervals]


def _section_digest(intervals):
    return digest([{key: value for key, value in row.items() if key != "source_cell_ids"}
                   for row in _sections(intervals)])


def _audit_record(group, originals, intervals, closure, volume, *, section_sha256=None):
    cells = group["construction_cells"]
    record = {"system_id": group["slab_system_id"], "component_id": group["id"],
              "mode": group["assembly_mode"], "construction_cells_sha256": digest(cells),
              "boundary_sha256": digest(group["faces"]), "source_tags": group["original_zone_tags"],
              "primary_tag": group["tag"], "topology": closure, "expected_volume_mm3": volume,
              "sections_sha256": section_sha256 or _section_digest(intervals)}
    if record["mode"] == "whole_uniform_thickness":
        record.update(original_prisms=originals, original_prisms_sha256=digest(originals))
    return record


def compact_whole_audit(payload):
    """Migrate an already checked legacy payload in memory."""
    audit = payload.get("whole_slab_audit")
    if not audit or audit["schema"] != LEGACY_AUDIT_SCHEMA:
        return
    groups = {group["id"]: group for group in payload["groups"]}
    records = []
    for row in audit["systems"]:
        group = groups[row["component_id"]]
        group["evidence"]["construction_recipe"].pop("slices", None)
        records.append(_audit_record(group, row["source_prisms"], None, row["topology"], row["expected_volume_mm3"],
            section_sha256=digest([{key: value for key, value in section.items() if key != "source_cell_ids"}
                                   for section in row["z_slices"]])))
    payload["whole_slab_audit"] = {"schema": AUDIT_SCHEMA, "systems": records, "all_pass": audit["all_pass"]}


def prism_only_payload(payload):
    """Keep legacy saved-prism QA only for systems not exported as meshes."""
    whole_ids = {row["slab_system_id"] for row in payload.get("groups", []) if row.get("mode") == "boundary_mesh"}
    result = copy.deepcopy(payload)
    result["groups"] = [row for row in result.get("groups", []) if row.get("mode") != "boundary_mesh"]
    audit = result.get("slab_audit", {})
    for key in ("systems", "assemblies", "zones", "openings", "step_risers", "step_riser_slices",
                "edge_aligned_replacements", "geometry_precision", "step_riser_joins"):
        if isinstance(audit.get(key), list):
            audit[key] = [row for row in audit[key] if row.get("system_id", row.get("id")) not in whole_ids]
    result.pop("whole_slab_audit", None)
    return result


def _mode(config, system):
    mode = system.get("assembly_mode", config.get("assembly_mode", "prisms"))
    if mode not in MODES:
        raise ValueError("assembly_mode must be prisms, whole_union, or whole_uniform_thickness")
    return mode


def boundary_control(config, system):
    control = system.get("boundary_control", config.get("boundary_control", "top"))
    if control not in ("top", "bottom"):
        raise ValueError("boundary_control must be top or bottom")
    return control


def uniform_sections(gross, openings, thickness, side_changes=(), *, control="bottom", corner_relief_mm=0):
    """Offset a source heightfield toward its uncontrolled surface."""
    if (control not in ("top", "bottom") or (control == "top" and side_changes)
            or corner_relief_mm not in (0, CORNER_RELIEF_MM) or (corner_relief_mm and control != "top")):
        raise ValueError("Invalid whole slab boundary control or local side change")
    regions=[(row,shape(row))for row in gross]
    domain=unary_union([p for _,p in regions])
    cutter=unary_union([shape(row)for row in openings])
    source={row['id']:row for row in gross}
    events=sorted({row['base_z_mm']+offset for row in gross for offset in(0,thickness)})
    sections=[]
    for low,high in zip(events,events[1:]):
        z=(low+high)/2
        if control == "top":
            # Offset the union of lower regions, including complete mitered
            # returns. Above each source top, exclude its polygon entirely.
            active = unary_union([p for row, p in regions if row["base_z_mm"] < z])
            excluded = unary_union([p for row, p in regions if row["base_z_mm"] + thickness < z])
        else:
            active = unary_union([p for row, p in regions if row["base_z_mm"] + thickness > z])
            excluded = unary_union([p for row, p in regions if row["base_z_mm"] > z])
        material = active.buffer(thickness + corner_relief_mm, join_style="mitre").intersection(domain).difference(excluded)
        for change in side_changes:
            lower,upper=[source[key]for key in change['source_component_ids']]
            shared=shape(lower).boundary.intersection(shape(upper).boundary)
            lines=[shared]if shared.geom_type=='LineString'else[p for p in getattr(shared,'geoms',[])if p.geom_type=='LineString']
            if not lines or upper['base_z_mm']<=lower['base_z_mm']:
                raise ValueError('Local side change must bind a genuine higher/lower source shared edge')
            # Only this source pair's shared edge is changed. Source holes,
            # outer domain and role-specific cutters remain untouched.
            band=unary_union([line.buffer(thickness,cap_style='flat',join_style='mitre')for line in lines])
            low_band=band.intersection(shape(lower));high_band=band.intersection(shape(upper))
            if z>lower['base_z_mm']+thickness:
                material=material.difference(low_band)
            if lower['base_z_mm']<z<upper['base_z_mm']+thickness:
                material=material.union(high_band)
        material=material.intersection(domain).difference(cutter)
        sections.append({'base_z_mm':low,'top_z_mm':high,'footprint':encoded(material)})
    return sections


def gross_configuration(config,system):
    # These fields are replaced below. Copying all sibling systems here is
    # quadratic in the system count and none of those copies is consumed.
    gross_config = copy.deepcopy({key:value for key,value in config.items()
                                  if key not in {'systems','step_risers','assembly_mode'}})
    gross_system = copy.deepcopy(system)
    gross_policy=copy.deepcopy(system.get('step_risers',config.get('step_risers',{})))
    gross_policy['enabled']=False
    # Both controls retain the reviewed source grid without intermediate riser solids.
    gross_system.update(openings=[], step_risers=gross_policy, assembly_mode="prisms")
    gross_config.update(systems=[gross_system], step_risers=gross_policy, assembly_mode="prisms")
    return gross_config


def _uniform_cells(document, config, system, original, prism_prepare, *, corner_relief_mm=0):
    control = boundary_control(config, system)
    gross_config=gross_configuration(config,system)
    gross = prism_prepare(document, gross_config)
    if gross["blockers"]:
        raise ValueError("Whole thickness needs resolved gross source sections: " + str(gross["blockers"]))
    source = gross["groups"]
    thicknesses = {round(row["height_mm"], 8) for row in source}
    if len(thicknesses) != 1:
        raise ValueError("Whole uniform mode needs one explicit nominal thickness; conflicting sections are not averaged")
    thickness = thicknesses.pop()
    regions = [(row, shape(row)) for row in source]
    domain = unary_union([polygon for _, polygon in regions])
    if abs(sum(p.area for _, p in regions) - domain.area) > .001:
        raise ValueError("Gross source regions overlap: the source heightfield must be unambiguous")
    openings = [row for row in original["slab_audit"]["openings"]
                if row["system_id"] == system["id"] and row["status"] == "targeted_through_opening"]
    cutter = unary_union([shape(row) for row in openings])
    template = source[0]
    provenance=merged_provenance(source+openings)
    base_recipe = {"mode": "whole_uniform_thickness", "gross_source_prisms": source,
                   "nominal_thickness_mm": thickness, "boundary_control": control,
                   "source_openings": openings, "source_domain": encoded(domain)}
    if corner_relief_mm:
        base_recipe["corner_relief_mm"] = corner_relief_mm
    slices = uniform_sections(source, openings, thickness, control=control, corner_relief_mm=corner_relief_mm)
    from dwg_semantic.geometry.slabs.whole_slab_qa import nominal_step_probes
    failed=[row for row in nominal_step_probes(base_recipe,slices)if not row['pass']]
    pairs = sorted({tuple(row["source_component_ids"]) for row in failed}) if control == "bottom" else []
    side_changes=[]
    for pair in pairs:
        evidence=[row for row in failed if tuple(row['source_component_ids'])==pair]
        side_changes.append({'source_component_ids':list(pair),'side':'higher_source_region',
            'reason':'default_lower_side_is_narrowed_by_actual_source_hole_or_domain; use_the_source_bound_higher_side',
            'minimum_default_available_width_mm':min(row['actual_transverse_material_mm']for row in evidence),
            'source_edges_mm':[row['source_edge_mm']for row in evidence],
            'hole_and_outer_boundaries_preserved':True})
    if side_changes:
        repaired=uniform_sections(source,openings,thickness,side_changes)
        remaining=[row for row in nominal_step_probes(base_recipe,repaired)if not row['pass']]
        if remaining:
            raise ValueError('Neither source-bound side can preserve nominal thickness without changing a hole or outer edge: '+str(remaining[:5]))
        slices=repaired
    original_sections = uniform_sections(source, openings, thickness, control=control)
    additions=[];removals=[]
    for old,new in zip(original_sections,slices):
        before,after=shape(old['footprint']),shape(new['footprint'])
        dz=new['top_z_mm']-new['base_z_mm']
        additions.append(after.difference(before).area*dz)
        removals.append(before.difference(after).area*dz)
    cells=[]
    for section in slices:
        low,high=section['base_z_mm'],section['top_z_mm']
        material=shape(section['footprint'])
        for polygon in parts(material):
            identity = "uniform-cell:" + digest([system["id"], low, high, encoded(polygon)])[:24]
            cell = {**copy.deepcopy(template), "id": identity, "name": identity,
                    **encoded(polygon), "base_z_mm": low, "top_z_mm": high,
                    "height_mm": high-low, "area_mm2": polygon.area, "volume_mm3": polygon.area*(high-low),
                    "slab_zone_id": system["id"] + ":uniform_material", "mode": "solid_extrusion",
                    "evidence": {"method": "source_heightfield_offset_shell_then_role_specific_through_cuts",
                                 "nominal_thickness_mm": thickness}}
            cell.update(copy.deepcopy(provenance))
            cells.append(cell)
    gross_audit = copy.deepcopy(gross["slab_audit"])
    # This is an input heightfield, not a disconnected final slab delivery.
    # Disabled-riser gap diagnostics remain as evidence but are not material
    # connections required of the intermediate reference surface.
    gross_audit["source_disabled_step_riser_audit"] = gross_audit.get("step_risers", [])
    gross_audit["step_risers"] = []
    return cells, {**base_recipe, "gross_source_audit": gross_audit,
                   "construction_rule": "heightfield_miter_shell_clipped_to_original_domain_then_whole_z_openings",
                   "local_side_changes":side_changes,
                   "material_change_ledger":{"baseline":"raw_source_heightfield_shell_minus_current_role_openings",
                       "added_volume_mm3":sum(additions),"removed_volume_mm3":sum(removals),
                       "net_volume_change_mm3":sum(additions)-sum(removals)},
                   "nominal_thickness_status": "requires_saved_surface_normal_verification"}


def assemble_whole_slabs(document, config, result, prism_prepare):
    """Transform selected systems, preserving all original decision evidence."""
    choices = []
    for system in config.get("systems", []):
        try:
            mode = _mode(config, system)
        except (ValueError, TypeError) as error:
            result["blockers"].append({"code": "whole_slab_mode_invalid", "system_id": system.get("id"), "detail": str(error)})
            continue
        if mode != "prisms":
            choices.append((system, mode))
    if not choices:
        return result
    source_snapshot = {key: copy.deepcopy(result[key]) for key in ("groups", "tag_mapping", "slab_audit", "blockers", "warnings")}
    records = []
    for system, mode in choices:
        identity = system.get("id")
        originals = [row for row in source_snapshot["groups"] if row.get("slab_system_id") == identity]
        if not originals or result["blockers"]:
            continue
        from dwg_semantic.core.workflow_observation import record_work
        record_work('slab_shell_generation',identity)
        try:
            cells = copy.deepcopy(originals)
            system_audit = next(row for row in source_snapshot["slab_audit"]["systems"] if row["id"] == identity)
            recipe = {"mode": mode, "source_prism_ids": sorted(row["id"] for row in originals),
                      "source_domain": system_audit["plan_audit"]["extent"],
                      "source_openings": [row for row in source_snapshot["slab_audit"]["openings"]
                                          if row["system_id"] == identity and row["status"] == "targeted_through_opening"]}
            if mode == "whole_uniform_thickness":
                cells, recipe = _uniform_cells(document, config, system, source_snapshot, prism_prepare)
            top_controlled = recipe.get("boundary_control") == "top"
            intervals, faces = boundaries(cells, shared_xy=top_controlled)
            closure = topology(faces)
            tangent = top_controlled and any(row["geometry"].minimum_clearance <= WELD_MM
                                             for row in intervals)
            if top_controlled and (tangent or any(int(n) > 2 for n in closure["edge_incidence_counts"])):
                # Move the uncontrolled offset past an exact point contact.
                # A sub-millimetre widening keeps the through cut and the
                # source top fixed and gives the native kernel a real edge.
                cells, recipe = _uniform_cells(document, config, system, source_snapshot, prism_prepare,
                                               corner_relief_mm=CORNER_RELIEF_MM)
                intervals, faces = boundaries(cells, shared_xy=True)
                closure = topology(faces)
                if any(row["geometry"].minimum_clearance <= WELD_MM for row in intervals):
                    raise ValueError("Whole slab has a point contact at an immutable source boundary")
            if mode == "whole_uniform_thickness":
                from dwg_semantic.geometry.slabs.whole_slab_qa import nominal_step_probes
                probes = nominal_step_probes(recipe, [{"base_z_mm":row["base_z_mm"],"top_z_mm":row["top_z_mm"],
                                                       "footprint":encoded(row["geometry"])} for row in intervals])
                recipe["planned_normal_probes"] = probes
                if any(not row["pass"] for row in probes):
                    raise ValueError("Source holes or return geometry cannot preserve nominal transverse thickness on the current side; review a local source-bound side change")
            if not closure["all_closed"] or closure["shell_count"] != 1:
                raise ValueError("Whole slab must be one closed connected material shell; split disconnected source systems explicitly")
            projection = unary_union([shape(row) for row in cells])
            if projection.geom_type != "Polygon":
                raise ValueError("One connected whole slab requires a connected XY projection")
            tags = sorted({row["tag"] for row in originals})
            primary = system.get("whole_primary_tag") or (tags[0] if len(tags) == 1 else None)
            if primary not in tags:
                raise ValueError("Multiple original Tags require whole_primary_tag from actual source Tags")
            template = next(row for row in originals if row["tag"] == primary)
            low = min(row["base_z_mm"] for row in cells)
            high = max(row["base_z_mm"]+row["height_mm"] for row in cells)
            volume = sum(row["geometry"].area*(row["top_z_mm"]-row["base_z_mm"]) for row in intervals)
            key = "whole-slab:" + identity + ":" + digest([faces, primary])[:24]
            group = {**copy.deepcopy(template), "id": key, "name": key, "mode": "boundary_mesh",
                     "slab_zone_id": identity + ":whole_material", **encoded(projection),
                     "base_z_mm": low, "top_z_mm": high, "height_mm": high-low,
                     "area_mm2": projection.area, "volume_mm3": volume,
                     "faces": faces, "construction_cells": cells, "assembly_mode": mode,
                     "source_component_ids": sorted(row["id"] for row in originals),
                     **merged_provenance(cells),
                     "original_zone_tags": tags, "tag": primary,
                     "evidence": {"method": "true_exterior_boundary_union", "construction_recipe": recipe,
                                  "primary_tag_rule": "explicit_source_tag" if len(tags)>1 else "single_original_tag",
                                  "internal_partition_faces_removed": True, "child_group_count": 0}}
            if template["evidence"].get("opening_evidence"):
                group["evidence"]["opening_evidence"] = copy.deepcopy(template["evidence"]["opening_evidence"])
            record = _audit_record(group, originals, intervals, closure, volume)
            result["groups"] = [row for row in result["groups"] if row.get("slab_system_id") != identity] + [group]
            records.append(record)
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            result["blockers"].append({"code": "whole_slab_assembly_invalid", "system_id": identity, "detail": str(error)})
    result["whole_slab_audit"] = {"schema": AUDIT_SCHEMA, "systems": records, "all_pass": not result["blockers"]}
    result["groups"].sort(key=lambda row: row["id"])
    # Reviews and native metadata use JSON value types, not tuple/int-key
    # implementation details that would change on a save/reopen roundtrip.
    return json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
