"""Automatic, reviewable material/opening recognition from placed CAD leaves.

All algorithms operate on source layers, topology and assembly geometry. Case
decisions may authorize a bounded repair, but never supply expected counts or
precomputed candidate shapes to the recognizer.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

from shapely import set_precision
from shapely.geometry import GeometryCollection, LineString, MultiPoint, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import (
    encode_polygon as footprint,
    layer_of,
    polygon_parts as parts,
)
from dwg_semantic.recognition.plan_geometry import (
    SourceIndex,
    active_plan_ids,
    collinear_gap_repairs,
    dangling_endpoints,
    dimensions,
    hatch_profiles,
    matches,
    node_linework,
    shape_of,
    stable_id,
    topology_faces,
)
from dwg_semantic.recognition.recognition_settings import DEFAULTS, recognition_settings
from dwg_semantic.recognition.rules import nonstructural_layer
from dwg_semantic.recognition.source_entities import entity_key


def canonical_plan_rows(result):
    """Stable polygon serialization and row order across independent domains."""
    def ring(points):
        if not points:return points
        candidates=[]
        for seq in (points,list(reversed(points))):
            minimum=min(seq)
            candidates.extend(seq[i:]+seq[:i]for i,p in enumerate(seq)if p==minimum)
        return min(candidates)
    def visit(value):
        if isinstance(value,dict):
            if isinstance(value.get('source_entity_ids'),list):value['source_entity_ids'].sort()
            if isinstance(value.get('outer'),list):
                value['outer']=ring(value['outer'])
                if 'holes'in value:value['holes']=sorted(ring(r)for r in value['holes'])
            for item in value.values():visit(item)
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(result)
    from dwg_semantic.core.primitives import json_sha256 as fingerprint
    for value in result.values():
        if isinstance(value,list)and all(isinstance(r,dict)for r in value):value.sort(key=lambda r:(str(r.get('id','')),fingerprint(r)))
    for value in result.get('slab_openings',{}).values():
        if isinstance(value,list)and all(isinstance(r,dict)for r in value):value.sort(key=lambda r:(str(r.get('id','')),fingerprint(r)))
    return result


def _roles(value, rules):
    semantics = rules.get("layer_semantics", {})
    result = set()
    for key, role in (("architectural_wall", "wall"), ("structural", "structural"),
                      ("opening", "opening"), ("curtain", "curtain")):
        if matches(value, semantics.get(key, [])):
            result.add(role)
    if matches(value, semantics.get("wall_finish", [])):
        result.discard("wall")
        result.add("finish")
    if matches(value,semantics.get("reference",["reference","ref","參考","参考"])):
        result.add("reference")
    # Windows and curtain systems overlap lexically; this alone is no conflict.
    if result == {"opening", "curtain"}:
        return {"opening", "curtain"}
    return result


def _candidate(index, shape, category, source_ids, *, prefix="MATERIAL", **extra):
    source_ids = sorted(set(source_ids))
    layers = sorted({index.layers[key] for key in source_ids})
    return {"id": stable_id(prefix, source_ids, shape), "category": category,
            "source_entity_ids": source_ids, "source_layers": layers,
            "footprint": footprint(shape), "area_mm2": shape.area,
            "status": "automatic_plan_candidate_requires_review", **extra}


def layer_conflicts(index, active, rules, settings):
    requests = []
    decisions = settings.get("system_decisions", {})
    for key in sorted(active):
        e = index.by_id[key]
        original = str(e.get("original_layer", e.get("layer", "0")))
        if original in {"0", "Layer0"} or not index.lines_by_id[key]:
            continue
        child = _roles(original, rules)
        if not child:
            continue
        for path, ancestor in reversed(index.ancestors(e)):
            parent_layer = layer_of(ancestor)
            parent = _roles(parent_layer, rules)
            if not parent or child & parent:
                continue
            decision = decisions.get(path)
            requests.append({"id": stable_id("LAYER-CONFLICT", [key, path]), "source_entity_ids": [key],
                             "instance_path": path, "child_original_layer": original,
                             "parent_layer": parent_layer, "child_role_candidates": sorted(child),
                             "parent_role_candidates": sorted(parent),
                             "status": "resolved_by_source_bound_system_decision" if decision else "user_confirmation_required",
                             "decision": decision, "reason": "explicit_parent_child_semantics_conflict"})
            break
    return requests


def _wall_materials(index, active, facade_ids, rules, settings):
    groups = defaultdict(list)
    planes = []
    solid_hatches=[]
    for key in sorted(active-facade_ids):
        entity=index.by_id[key]
        if entity.get('type')!='HATCH' or not entity.get('solid_fill') or index.planes[key]['nonplanar']:
            continue
        profiles,failures=hatch_profiles(entity,index.precision)
        if not failures:
            solid_hatches.extend((key,shape_of(row))for row in profiles)
    for key in sorted(active-facade_ids):
        e = index.by_id[key]
        layer = index.layers[key]
        role = _roles(layer, rules)
        if not index.lines_by_id[key] or not role & {"wall", "structural"} or "finish" in role:
            continue
        if index.planes[key]["nonplanar"]:
            planes.append({"source_entity_ids": [key], "status": "projection_confirmation_required", **index.planes[key]})
            continue
        category = "structural_wall" if "structural" in role else "architectural_wall"
        groups[(category, layer, round(index.planes[key]["plane_z_mm"], 2))].append(key)
    walls, columns, voids, unresolved = [], [], [], []
    for (category, layer, z), ids in sorted(groups.items()):
        if category == "structural_wall":
            faces = [f for f in index.polygons(ids) if f.is_valid and f.area >= settings["minimum_material_area_mm2"]]
            # Nested detail contours belong to one structural material profile.
            # Classify its exterior once instead of counting the inner rectangle
            # as a column and its surrounding strip as an extra wall.
            faces = parts(unary_union([Polygon(f.exterior) for f in faces]))
            gross=unary_union(faces)
            span=max(gross.bounds[2]-gross.bounds[0],gross.bounds[3]-gross.bounds[1])if not gross.is_empty else 1
            material,cavities,pending=topology_faces(index,ids,max_inradius=span*2,
                max_hydraulic_width=span*4,min_area=settings["minimum_material_area_mm2"])
            column_shapes = []
            for face in faces:
                short, long = dimensions(face)
                explicit_column = matches(layer, ["column", "col", "柱"])
                cfg = rules.get("column", {})
                min_width = 100 if explicit_column else cfg.get("minimum_width_mm", 250)
                fill = face.area/(short*long)
                similar = sum(abs(dimensions(other)[0]-short) <= cfg.get("similar_size_tolerance_mm",120)
                              and abs(dimensions(other)[1]-long) <= cfg.get("similar_size_tolerance_mm",120) for other in faces)
                if (min_width <= short <= cfg.get("maximum_width_mm", 1800)
                        and long <= cfg.get("maximum_width_mm", 1800)
                        and long/max(short, 1e-9) <= cfg.get("maximum_aspect_ratio", 2.2)
                        and (explicit_column or (fill >= .7 and similar >= cfg.get("minimum_repetition_count",2)))):
                    section_material=material.intersection(face)
                    fill_ids=set()
                    profile_ids={key for key in ids if index.lines_by_id[key]
                                 and all(face.buffer(index.precision).covers(line)for line in index.lines_by_id[key])}
                    contexts={(str(index.by_id[key].get('source_file','')),str(index.by_id[key].get('instance_path','')))for key in profile_ids}
                    for cavity_row in cavities:
                        cavity=shape_of(cavity_row)
                        if not face.buffer(index.precision).covers(cavity):
                            continue
                        for hatch_id,hatch_shape in solid_hatches:
                            entity=index.by_id[hatch_id]
                            if (str(entity.get('source_file','')),str(entity.get('instance_path','')))not in contexts:
                                continue
                            if abs(index.planes[hatch_id]['plane_z_mm']-z)>1e-6:
                                continue
                            # Only a complete matching material fill resolves a
                            # nested column contour as solid. A hollow column
                            # without this source evidence keeps its void.
                            if hatch_shape.symmetric_difference(cavity).area<=index.precision*max(cavity.length,1):
                                section_material=section_material.union(cavity)
                                fill_ids.add(hatch_id)
                    for section in parts(section_material):
                        refs = sorted(set(index.refs(section.boundary, set(ids)))|profile_ids|fill_ids)
                        columns.append(_candidate(index, section, "column", refs, prefix="COLUMN",
                                                  source_plane_z_mm=z, geometry_evidence="complete_structural_profile_including_curves_and_inner_voids",
                                                  source_solid_fill_entity_ids=sorted(fill_ids),
                                                  inner_profile_material_basis="matching_same_placement_solid_hatch"if fill_ids else "outer_minus_unfilled_inner_contours"))
                        column_shapes.append(section)
            column_union = unary_union(column_shapes)
            for part in parts(material.difference(column_union)):
                refs=index.refs(part.boundary,set(ids))
                walls.append(_candidate(index,part,category,refs,source_plane_z_mm=z,
                                        geometry_evidence="structural_outer_minus_inner_material_profile"))
            for row in cavities:
                cavity=shape_of(row)
                if cavity.intersection(column_union).area>=cavity.area*.99:
                    continue
                voids.append({**row,"id":stable_id("WALL-VOID",row["source_entity_ids"],cavity),
                              "source_layer":layer,"semantic_subrole":"structural_wall_void","source_plane_z_mm":z})
            unresolved.extend(pending)
        else:
            material, cavities, pending = topology_faces(index, ids,
                max_inradius=settings["maximum_wall_inradius_mm"],
                max_hydraulic_width=settings["maximum_wall_hydraulic_width_mm"],
                min_area=settings["minimum_material_area_mm2"])
            subtype = "pipe_shaft_wall" if matches(layer, ["parapet", "shaft", "管井"]) else "partition_wall"
            for part in parts(material):
                refs = index.refs(part.boundary, set(ids))
                walls.append(_candidate(index, part, category, refs, semantic_subrole=subtype,
                                        source_plane_z_mm=z, geometry_evidence="wall_network_outer_minus_inner"))
            for row in cavities:
                voids.append({**row, "id": stable_id("WALL-VOID", row["source_entity_ids"], shape_of(row)),
                              "source_layer": layer, "semantic_subrole": subtype, "source_plane_z_mm": z})
            unresolved.extend(pending)
    # Wall-detail contours nested inside a complete column are accounted for
    # as supporting source, not a second overlapping wall.
    column_union = unary_union([shape_of(row) for row in columns])
    covered = []
    kept = []
    for wall in walls:
        shape = shape_of(wall)
        if not shape.is_empty and shape.intersection(column_union).area >= shape.area*.98:
            covered.append({"source_entity_ids": wall["source_entity_ids"], "reason": "wall_detail_covered_by_complete_column"})
        else:
            kept.append(wall)
    return sorted(kept,key=lambda r:r["id"]),sorted(columns,key=lambda r:r["id"]),sorted(voids,key=lambda r:r["id"]),unresolved,planes,covered


def facade_extent(lines, precision):
    extent = MultiPoint([point for line in lines for point in line.coords]).minimum_rotated_rectangle
    if not extent.is_empty and extent.area <= precision**2:
        extent = extent.buffer(precision)
    return extent


def facade_extents_compete(first, second):
    # A shared joint or a corner where rotated panels meet is insufficient.
    return first.intersection(second).area > 0.5 * max(first.area, second.area)


def _facade_assemblies(index, groups, domains, decisions):
    by_source = {key: domain["id"] for domain in domains for key in domain.get("source_entity_ids", [])}
    by_scope = defaultdict(list)
    members = []
    for path, ids in sorted(groups.items()):
        owners = {by_source[key] for key in ids if key in by_source}
        scope = ("domain", next(iter(owners))) if len(owners) == 1 else ("root", path.partition("/")[0])
        extent = facade_extent((line for key in sorted(ids) for line in index.lines_by_id[key]), index.precision)
        by_scope[scope].append(len(members))
        members.append((path, ids, extent))

    extents = [extent for _, _, extent in members]
    tree = STRtree(extents)
    competing = defaultdict(set)
    for i, extent in enumerate(extents):
        for j in tree.query(extent):
            if j <= i:
                continue
            if facade_extents_compete(extent, extents[j]):
                competing[i].add(j)
                competing[j].add(i)

    assemblies = []
    for indices in by_scope.values():
        mergeable = []
        for i in indices:
            if members[i][0] in decisions or extents[i].is_empty:
                assemblies.append([i])
                continue
            compatible = next((assembly for assembly in mergeable if not competing[i].intersection(assembly)), None)
            if compatible is None:
                mergeable.append([i])
            else:
                compatible.append(i)
        assemblies.extend(mergeable)

    assemblies.sort(key=lambda assembly: assembly[0])
    ids_by_assembly = [set().union(*(members[i][1] for i in assembly)) for assembly in assemblies]
    system_ids = [stable_id("FACADE-SYSTEM", ids) for ids in ids_by_assembly]
    system_by_member = {i: system_id for assembly, system_id in zip(assemblies, system_ids) for i in assembly}
    for n, assembly in enumerate(assemblies):
        alternatives = sorted({system_by_member[j] for i in assembly for j in competing[i]})
        yield system_ids[n], [members[i][0] for i in assembly], ids_by_assembly[n], alternatives


def _facades(index, active, settings, domains=()):
    groups = defaultdict(set)
    for key in active:
        system = index.named_system(index.by_id[key], settings["facade_terms"])
        if system:
            groups[system].add(key)
    systems, source_ids = [], set()
    decisions = settings.get("system_decisions", {})
    for system_id, paths, ids, alternatives in _facade_assemblies(index, groups, domains, decisions):
        path = paths[0]
        identity = {"id": system_id, "instance_path": path, "instance_paths": paths,
                    "alternative_scheme_ids": alternatives}
        system_decision = decisions.get(path, {})
        if system_decision.get("action") in {"reference", "exclude"}:
            systems.append({**identity,
                            "source_entity_ids": sorted(ids), "sections": [], "unresolved_faces": [],
                            "hatch_profiles": [], "hatch_boundary_failures": [], "repairs": [],
                            "open_source_endpoints_mm": [], "nonplanar_source_entity_ids": [], "counts": {},
                            "status": "source_bound_system_"+system_decision["action"], "decision": system_decision})
            continue
        nonplanar = [key for key in ids if index.lines_by_id[key] and index.planes[key]["nonplanar"]]
        planar = ids-set(nonplanar)
        by_layer = defaultdict(set)
        for key in planar:
            if index.lines_by_id[key]:
                by_layer[(index.layers[key],round(index.planes[key]["plane_z_mm"],2))].add(key)
        sections, other_faces, repairs, profiles, failures = [], [], [], [], []
        all_lines = []
        networks_by_plane=defaultdict(list)
        for (layer,plane_z), layer_ids in sorted(by_layer.items()):
            lines = [line for key in sorted(layer_ids) for line in index.lines_by_id[key]]
            all_lines += lines
            fixes = collinear_gap_repairs(lines, settings["collinear_gap_repair_mm"], index.precision,
                                         minimum_source_length=settings["collinear_gap_minimum_source_length_mm"])
            networks_by_plane[plane_z]+=lines+fixes
            for fix in fixes:
                repairs.append({"segment_mm": [list(p) for p in fix.coords], "length_mm": fix.length,
                                "source_entity_ids": index.repair_refs(fix, layer_ids),
                                "authority": "source_bound_collinear_gap_repair_setting"})
            faces = index.polygons(layer_ids, repairs=fixes)
            frame_min, frame_max = settings["frame_thickness_range_mm"]
            frame_modes = Counter(round(dimensions(f)[0]) for f in faces if f.is_valid and f.area >= 1
                                  and frame_min <= dimensions(f)[0] <= frame_max)
            primary_frame_width = max(frame_modes,key=lambda width:(frame_modes[width],-width)) if frame_modes else None
            for face in faces:
                if not face.is_valid or face.area < 1:
                    continue
                short, long = dimensions(face)
                gmin, gmax = settings["glazing_thickness_range_mm"]
                fmin, fmax = settings["frame_thickness_range_mm"]
                lmin, lmax = settings["facade_section_length_range_mm"]
                role = "opaque_return" if matches(layer, ["wall", "牆", "墙"]) else (
                    "glazing" if gmin <= short <= gmax and lmin <= long <= lmax else
                    "frame" if fmin <= short <= fmax and lmin <= long <= lmax
                    and (matches(layer,["frame","mullion","transom","metal","框料","豎框","横框"])
                         or(primary_frame_width is not None and abs(short-primary_frame_width) <= max(index.precision*2,primary_frame_width*.1))) else None)
                refs = index.refs(face.boundary, layer_ids)
                row = _candidate(index, face, "curtain" if role == "glazing" else "curtain_accessory", refs,
                                 prefix="FACADE", semantic_subrole=role, system_instance_path=path,
                                 source_plane_z_mm=plane_z,
                                 short_dimension_mm=short, long_dimension_mm=long)
                if role:
                    row["closure_basis"] = "shared_source_network_and_authorized_local_repair" if any(face.boundary.distance(LineString(r["segment_mm"])) < index.precision for r in repairs) else "complete_shared_source_network"
                    sections.append(row)
                else:
                    other_faces.append({**row, "reason": "enclosed_facade_air_or_unresolved_detail"})
        returns = unary_union([shape_of(s) for s in sections if s["semantic_subrole"] == "opaque_return"])
        for section in sections:
            if section["semantic_subrole"] != "frame":
                continue
            raw = shape_of(section)
            overlap = raw.intersection(returns).area
            if overlap > index.precision**2:
                trimmed = raw.difference(returns)
                if trimmed.geom_type == "Polygon" and not trimmed.is_empty:
                    raw_refs = section["source_entity_ids"]
                    plane_z = section["source_plane_z_mm"]
                    frame_sources = {key for layer in section["source_layers"] for key in by_layer[(layer, plane_z)]}
                    refs = index.refs(trimmed.boundary, frame_sources)
                    short, long = dimensions(trimmed)
                    section.update(id=stable_id("FACADE", refs, trimmed),
                                   raw_closed_footprint=section["footprint"], raw_source_entity_ids=raw_refs,
                                   footprint=footprint(trimmed), source_entity_ids=refs,
                                   source_layers=sorted({index.layers[key] for key in refs}),
                                   short_dimension_mm=short, long_dimension_mm=long,
                                   area_mm2=trimmed.area, return_interface_trim_mm2=overlap)
        for key in sorted(ids):
            e = index.by_id[key]
            if e.get("type") == "HATCH":
                found, missing = hatch_profiles(e, index.precision)
                profiles.extend({**row, "source_entity_ids": [key]} for row in found)
                failures.extend({**row, "source_entity_ids": [key]} for row in missing)
        glass_union=unary_union([shape_of(s)for s in sections if s["semantic_subrole"]=="glazing"])
        frame_union=unary_union([shape_of(s)for s in sections if s["semantic_subrole"]=="frame"])
        hatch_union=unary_union([shape_of(p)for p in profiles])
        bay_air=[];still_unresolved=[]
        for row in other_faces:
            shape=shape_of(row);short,long=dimensions(shape)
            glass_shared=0.0 if glass_union.is_empty else shape.boundary.intersection(glass_union.boundary).length
            frame_shared=0.0 if frame_union.is_empty else shape.boundary.intersection(frame_union.boundary).length
            if long>=short*1.5 and glass_shared>=long*.65 and frame_shared>=short*.75 and shape.intersection(hatch_union).area<=index.precision**2:
                bay_air.append({**row,"semantic_subrole":"facade_bay_air",
                                "reason":"bounded_bay_between_glazing_and_transverse_frames_without_material_hatch",
                                "shared_glazing_boundary_mm":glass_shared,"shared_frame_boundary_mm":frame_shared,
                                "status":"non_material_source_bay_preserved"})
            else:
                still_unresolved.append(row)
        other_faces=still_unresolved
        for row in sections:
            source_ids.update(row["source_entity_ids"])
        from shapely.ops import polygonize
        perimeter_networks = [node_linework(lines, index.precision) for lines in networks_by_plane.values()]
        perimeter_faces = [face for network in perimeter_networks for face in polygonize(network)]
        endpoint_network = perimeter_networks[0] if len(perimeter_networks) == 1 and not repairs else None
        network_bounds=unary_union(all_lines).bounds if all_lines else(0,0,0,0)
        network_area=(network_bounds[2]-network_bounds[0])*(network_bounds[3]-network_bounds[1])
        large_perimeters=[p for p in perimeter_faces if p.area>=network_area*.3
                          and (p.bounds[2]-p.bounds[0])>=.8*(network_bounds[2]-network_bounds[0])
                          and (p.bounds[3]-p.bounds[1])>=.8*(network_bounds[3]-network_bounds[1])]
        perimeter={"status":"closed_source_perimeter_found"if large_perimeters else"perimeter_closure_requires_review",
                   "closed_face_count":len(large_perimeters),
                   "source_planes_mm":sorted(networks_by_plane),
                   "candidate_outer":footprint(Polygon(max(large_perimeters,key=lambda p:p.area).exterior))if large_perimeters else None}
        systems.append({**identity,
                        "source_entity_ids": sorted(ids), "sections": sorted(sections,key=lambda row:row["id"]),
                        "unresolved_faces": other_faces, "hatch_profiles": profiles,
                        "bay_air_regions":bay_air,
                        "hatch_boundary_failures": failures, "repairs": repairs,
                        "open_source_endpoints_mm": dangling_endpoints(all_lines, index.precision, graph=endpoint_network),
                        "perimeter_audit":perimeter,
                        "nonplanar_source_entity_ids": nonplanar,
                        "counts": dict(Counter(s["semantic_subrole"] for s in sections)),
                        "status": "automatic_facade_plan_review"})
    return systems, set().union(*(set(s["source_entity_ids"]) for s in systems)) if systems else set()


def _clear_void_interfaces(voids,walls,columns):
    """Retain original inner contours and the actual clear domain separately.

    A wall from another source family can enter a shaft contour. It remains
    material; the clear cavity follows the difference, preserving both sources
    instead of either erasing the crossing wall or claiming that it is air.
    """
    audit=[]
    for row in voids:
        source=shape_of(row)
        intruders=[]
        for material in walls+columns:
            if row["source_layer"]in material["source_layers"]:
                continue
            shape=shape_of(material)
            overlap=source.intersection(shape).area
            if overlap>.1:
                intruders.append((material,shape,overlap))
        if not intruders:
            continue
        clear=source.difference(unary_union([shape for _,shape,_ in intruders]))
        evidence=[{"component_id":material["id"],"source_entity_ids":material["source_entity_ids"],"overlap_area_mm2":area}
                  for material,_,area in intruders]
        row["source_inner_footprint"]=row["footprint"]
        row["source_inner_area_mm2"]=source.area
        row["material_intrusions"]=evidence
        if clear.geom_type=="Polygon"and not clear.is_empty:
            row.update(footprint=footprint(clear),area_mm2=clear.area,status="clear_domain_excludes_other_source_material")
        else:
            row["status"]="split_or_filled_cavity_requires_material_interface_review"
        audit.append({"void_id":row["id"],"source_inner_area_mm2":source.area,"clear_area_mm2":clear.area,
                      "intruders":evidence,"status":row["status"]})
    return voids,audit


def recognize_plan(document, rules, classification=None, *, decisions=None, slab_decisions=None):
    settings = recognition_settings(rules)
    if decisions:
        expected = decisions.get("source_sha256")
        actual = document.get("intake", {}).get("source_sha256")
        if not expected or expected != actual:
            raise ValueError("Recognition decisions must match the exact DWG source SHA256")
        supplied=decisions.get("settings",{})
        if not isinstance(supplied,dict)or set(supplied)-set(DEFAULTS):
            raise ValueError("Unknown or invalid recognition settings")
        settings.update(supplied)
        settings["system_decisions"] = decisions.get("system_decisions", {})
        if not isinstance(settings["system_decisions"],dict)or any(not isinstance(row,dict)or row.get("action")not in{"reference","exclude","facade"}or not str(row.get("reason","")).strip()for row in settings["system_decisions"].values()):
            raise ValueError("System choices require an exact instance path, action and reason")
    for key in ("minimum_material_area_mm2","maximum_wall_inradius_mm","maximum_wall_hydraulic_width_mm",
                "symbol_boundary_search_mm","door_host_search_mm","maximum_frame_recess_mm","door_assembly_connection_mm",
                "maximum_opening_component_extent_mm","maximum_swing_edge_offset_mm"):
        if isinstance(settings[key],bool)or not isinstance(settings[key],(int,float))or not math.isfinite(settings[key])or settings[key]<=0:
            raise ValueError(key+" must be positive and finite")
    for key in("collinear_gap_repair_mm","collinear_gap_minimum_source_length_mm","stair_mark_boundary_tolerance_mm"):
        if isinstance(settings[key],bool)or not isinstance(settings[key],(int,float))or not math.isfinite(settings[key])or settings[key]<0:
            raise ValueError(key+" must be nonnegative and finite")
    precision = float(settings["precision_mm"])
    if not math.isfinite(precision) or precision <= 0:
        raise ValueError("Recognition precision must be positive and finite")
    index = SourceIndex(document, precision=precision, curve_error=rules.get("geometry", {}).get("max_curve_error_mm", 1.0))
    from dwg_semantic.core.workflow_observation import record_work
    for identity in index.by_id:record_work('source_recognition',identity)
    active = active_plan_ids(index,classification)
    modeling_ids = {key for key in active if not nonstructural_layer(index.layers[key], rules)}
    from dwg_semantic.recognition.mixed_roles import geometric_roles
    roles, facade_references = geometric_roles(document, rules)
    reference_ids = {key for row in facade_references for key in row["source_entity_ids"]}
    column_profiles = [row for key, row in roles.items() if key in active and row["role"] == "decorative_column"]
    column_ids = {key for key, row in roles.items() if row["role"] == "decorative_column"}
    slab_boundary_ids = {key for key, row in roles.items() if row["role"] == "slab_boundary"}
    modeling_ids -= reference_ids | column_ids
    wall_source_ids = modeling_ids - slab_boundary_ids
    role_columns = [_candidate(index, shape_of(row["source_footprint_mm"]), "column",
                               [entity_key(row["entity"])], prefix="COLUMN",
                               geometry_evidence="standalone_closed_contour_on_opening_hint_layer",
                               exact_entity_role_confirmation=True)
                    for row in column_profiles]
    domains = (classification or {}).get("audits", {}).get("plan_domains", [])
    facades, facade_ids = _facades(index, wall_source_ids, settings, domains)
    supplied=(decisions or {}).get('source_network')
    mode=settings['coupled_wall_network_mode']
    if mode not in {'auto','off','coupled'}:
        raise ValueError('coupled_wall_network_mode must be auto, off or coupled')
    from dwg_semantic.recognition.network_config import source_network_config
    # Explicit source-bound roles also support unfamiliar studio layer names.
    # Automatic routing is conservative: nested wall/column systems without a
    # separately recognized facade use the coupled solver, ordinary plans keep
    # their existing topology/curtain route.
    cfg=None
    if mode!='off' or supplied:
        try:
            cfg=source_network_config(index,rules,settings,supplied)
        except ValueError:
            if supplied or mode=='coupled':raise
    nested_wall_columns=bool(cfg and cfg['column_layers'] and any(
        index.by_id[k].get('instance_path') and index.layers[k] in cfg['column_layers']
        and any(layer_of(ancestor) in cfg['wall_layers'] for _,ancestor in index.ancestors(index.by_id[k]))
        for k in wall_source_ids))
    coupled_ids={k for k in wall_source_ids if cfg and index.layers[k] in set(
        cfg['wall_layers']+cfg['column_layers']+cfg['window_layers']+cfg['door_layers'])}
    single_plane=bool(coupled_ids) and not any(index.planes[k]['nonplanar'] for k in coupled_ids) and len({
        round(index.planes[k]['plane_z_mm'],6) for k in coupled_ids})==1
    if cfg and (supplied or mode=='coupled' or (mode=='auto' and single_plane and nested_wall_columns and not any(s.get('sections')for s in facades))):
        from dwg_semantic.recognition.network_scopes import reconstruct_scopes
        network=reconstruct_scopes(index,cfg,wall_source_ids,source_document=document,decisions=decisions)
        from dwg_semantic.recognition.source_evidence import local_symbol_audit, merge_crossed_regions
        from dwg_semantic.recognition.network_scopes import _subset
        independent_symbols=local_symbol_audit(_subset(index,modeling_ids),cfg)
        independent_marks=independent_symbols['regions']
        slab_marks=network['slab_openings']
        merged=merge_crossed_regions(slab_marks['canonical_symbol_cut_regions'],independent_marks,index.precision)
        slab_marks['canonical_symbol_cut_regions']=merged
        slab_marks['bounded_marks']=merged
        slab_marks['counts']['bounded_symbol_marks']=len(merged)
        slab_marks['counts']['canonical_symbol_cut_regions']=len(merged)
        slab_marks['source_symbol_review_requests']=independent_symbols['review_requests']
        native_bound_ids={row['host_audit'].get('alignment_candidate_id',row['id'])for row in network['openings']
            if row.get('native_endcap_throat_evidence')}
        unknown_host_overrides=set(cfg['opening_host_alignment_overrides'])-({row['id'] for row in network['openings']}|native_bound_ids)
        if unknown_host_overrides:
            raise ValueError('Opening host overrides reference absent candidate IDs: '+str(sorted(unknown_host_overrides)))
        settings['host_face_alignment_tolerance_mm']=cfg['host_face_alignment_tolerance_mm']
        walls,columns,doors=network['walls'],network['columns'] + role_columns,network['openings']
        from dwg_semantic.recognition.opening_recognition import cut_wall_plan
        cut_walls,door_cuts=cut_wall_plan(walls,doors)
        slab=network['slab_openings'];conflicts=layer_conflicts(index,active,rules,settings)
        result={'schema':'dwg-automatic-plan-recognition-v1','source_sha256':document.get('intake',{}).get('source_sha256'),
            'stage':'source_bound_coupled_network_reconstruction','settings':settings,'source_network_config':cfg,
            'wall_materials':walls,'columns':columns,'curtain_accessories':network['railings'],
            'wall_voids':[],'unresolved_wall_faces':[],'nonplanar_wall_sources':[],
            'column_covered_wall_details':[],'facade_systems':[], 'wall_void_material_interfaces':[],
            'facade_reference_candidates':facade_references,
            'layer_conflict_requests':conflicts,'source_geometry_errors':index.geometry_errors,
            'precision_audits':index.normalization_audits,'source_network_audit':network['audit'],
            'source_network_unresolved_openings':network['unresolved_openings'],
            'door_assemblies':doors,'source_door_assemblies':doors,'wall_materials_at_door_level':cut_walls,
            'door_wall_cut_audit':door_cuts,'slab_openings':slab,
            'source_accounting':{'placed_leaf_objects':len(index.by_id),'active_plan_objects':len(active),
                                 'outside_plan_domain_objects':len(index.by_id)-len(active)},
            'counts':{'wall_materials':len(walls),'columns':len(columns),'wall_voids':0,'facade_sections':0,
                'facade_bay_air_regions':0,'door_assemblies':len(doors),
                'door_plan_resolved':sum(d.get('status')=='plan_geometry_resolved'for d in doors),
                'source_door_assemblies':len(doors),
                'double_or_multi_leaf_doors':sum(d.get('leaf_count',0)>1 for d in doors),
                **slab['counts'],'layer_conflicts':len(conflicts),'nonplanar_wall_sources':0}}
        from dwg_semantic.recognition.recognition_review import audit_recognition
        canonical_plan_rows(result)
        result['qa']=audit_recognition(result,index,active)
        for row in [*walls,*columns,*network['railings'],*doors]:record_work('candidate_recognition',row['id'])
        from dwg_semantic.recognition.closed_profile_evidence import attach_closed_profile_contracts
        attach_closed_profile_contracts(document,index,result,rules,decisions)
        return result
    walls, columns, voids, unresolved, planes, covered = _wall_materials(index, wall_source_ids, facade_ids, rules, settings)
    columns += role_columns
    voids,void_interfaces=_clear_void_interfaces(voids,walls,columns)
    conflicts = layer_conflicts(index, active, rules, settings)
    from dwg_semantic.recognition.opening_recognition import canonical_door_assemblies, cut_wall_plan, recognize_doors
    source_doors = recognize_doors(index, wall_source_ids, walls, facade_ids, settings)
    doors = canonical_door_assemblies(source_doors,tolerance=max(.1,index.precision*2))
    cut_walls, door_cuts = cut_wall_plan(walls, doors)
    from dwg_semantic.recognition.slab_recognition import recognize_slab_openings
    from dwg_semantic.recognition.slabs import prepare_slab_review
    slab_review = prepare_slab_review(document, classification or {}, slab_decisions=slab_decisions,
                                      include_automatic_recognition=False, rules=rules, _recognition_index=index)
    slab_openings = recognize_slab_openings(index, modeling_ids, settings, slab_review,slab_decisions=slab_decisions,
                                           wall_context=walls, door_context=doors)
    for door in doors:
        if door["opening_type"] in {"window", "full_height_glazing"} or door["geometry_method"]!="opposite_frame_crosspieces"or not door.get("clearance_footprint"):
            continue
        shape=shape_of(door["clearance_footprint"])
        shafts=[row for row in slab_openings["elevator_shafts"]if shape.distance(shape_of(row).boundary)<=settings["maximum_frame_recess_mm"]]
        if shafts:
            shaft=min(shafts,key=lambda row:shape.distance(shape_of(row).boundary))
            door["semantic_subrole"]="elevator_portal"
            door["associated_shaft_id"]=shaft["id"]
    result = {"schema": "dwg-automatic-plan-recognition-v1", "source_sha256": document.get("intake", {}).get("source_sha256"),
              "stage": "automatic_source_bound_plan_review", "settings": settings,
              "wall_materials": walls, "columns": columns, "wall_voids": voids,
              "unresolved_wall_faces": unresolved, "nonplanar_wall_sources": planes,
              "column_covered_wall_details": covered, "facade_systems": facades,
              "facade_reference_candidates": facade_references,
              "wall_void_material_interfaces":void_interfaces,
              "layer_conflict_requests": conflicts,
              "source_geometry_errors": index.geometry_errors,
              "precision_audits":index.normalization_audits,
              "door_assemblies": doors, "wall_materials_at_door_level": cut_walls, "door_wall_cut_audit": door_cuts,
              "source_door_assemblies": source_doors,
              "slab_openings": slab_openings,
              "source_accounting": {"placed_leaf_objects": len(index.by_id), "active_plan_objects": len(active),
                                    "outside_plan_domain_objects": len(index.by_id)-len(active)},
              "counts": {"wall_materials": len(walls), "columns": len(columns), "wall_voids": len(voids),
                         "facade_sections": sum(len(s["sections"]) for s in facades),
                         "facade_bay_air_regions":sum(len(s.get("bay_air_regions",[]))for s in facades),
                         "door_assemblies": len(doors), "door_plan_resolved": sum(d["status"]=="plan_geometry_resolved"for d in doors),
                         "source_door_assemblies":len(source_doors),
                         "double_or_multi_leaf_doors": sum(d.get("leaf_count",0)>1 for d in doors),
                         **slab_openings["counts"],
                         "layer_conflicts": len(conflicts), "nonplanar_wall_sources": len(planes)}}
    from dwg_semantic.recognition.recognition_review import audit_recognition
    canonical_plan_rows(result)
    result["qa"]=audit_recognition(result,index,active)
    for row in [*walls,*columns,*doors,*[s for f in facades for s in f['sections']]]:record_work('candidate_recognition',row['id'])
    from dwg_semantic.recognition.closed_profile_evidence import attach_closed_profile_contracts
    attach_closed_profile_contracts(document,index,result,rules,decisions)
    return result
