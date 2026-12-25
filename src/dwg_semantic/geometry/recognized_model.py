"""Transfer reviewed automatic footprints into the normal solid planner.

Recognition proposes XY geometry. Category, primary source Tag and Z continue
to come from the job decisions and are checked by the existing review/build
contract. This prevents the writer from reverting to individual filled loops
or the first leaf after an assembly has been recognized.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from copy import deepcopy

from dwg_semantic.recognition.candidate_config import candidate_config
from dwg_semantic.recognition.plan_geometry import shape_of


def recognized_records(document, classification, decisions, tag_lookup, *, partition_audit=None,
                       opening_scope=None, include_materials=True, source_scope=None, construction_inputs=None,
                       inherited_dispositions=None):
    from dwg_semantic.recognition.source_entities import entity_key, model_entities, _source
    from dwg_semantic.core.primitives import raw_layer as _raw_layer, _source_plane
    automatic=classification.get("automatic_plan")
    if not automatic or decisions.get("use_automatic_plan_recognition",True)is False:
        return [],[],set(),[]
    by_id={entity_key(e):e for e in model_entities(document)}
    if inherited_dispositions is None:
        from dwg_semantic.recognition.source_composites import inherited_leaf_dispositions
        inherited_dispositions = inherited_leaf_dispositions(classification, by_id, decisions)
    mapping=decisions.get("layer_mapping",{})
    overrides=decisions.get("object_overrides",{})
    policy=decisions.get("source_tag_policy","effective")
    blocked_sources={key for request in automatic.get("layer_conflict_requests",[])
                     if request["status"]=="user_confirmation_required"for key in request["source_entity_ids"]
                     if key not in inherited_dispositions
                     if not (isinstance(overrides.get(key),dict)and overrides[key].get("category")and overrides[key].get("reason"))}
    blockers=[{"code":"parent_child_layer_semantics_require_confirmation","source_entity_ids":sorted(blocked_sources)}]if blocked_sources else[]
    if decisions.get("slabs",{}).get("enabled"):
        blockers.extend(automatic.get("slab_openings",{}).get("decision_issues",[]))
    for system in automatic.get("facade_systems",[]):
        if system.get("status","").startswith("source_bound_system_"):
            continue
        if system.get("perimeter_audit",{}).get("status") == "closed_source_perimeter_found":
            continue
        choice=automatic.get("settings",{}).get("system_decisions",{}).get(system["instance_path"],{})
        if choice.get("perimeter_closure")=="accepted_open_system" and choice.get("reason"):
            continue
        modeled=[key for key in system["source_entity_ids"] if key in by_id and key not in inherited_dispositions
                 and overrides.get(key,mapping.get(_raw_layer(by_id[key],policy),{})).get("category") not in {None,"reference","exclude"}]
        if modeled:
            blockers.append({"code":"facade_perimeter_closure_requires_confirmation","source_entity_ids":modeled,
                             "system_instance_path":system["instance_path"]})
            blocked_sources.update(modeled)
    candidates=[*automatic.get("wall_materials",[]),*automatic.get("columns",[]),*automatic.get("curtain_accessories",[])]
    candidates += [section for system in automatic.get("facade_systems",[])for section in system["sections"]]
    candidates += automatic.get("source_composite_materials",[])
    if not include_materials:
        candidates=[]
    elif source_scope is not None:
        candidates=[c for c in candidates if set(c['source_entity_ids']) & set(source_scope)]
    materials=[];openings=[];consumed=set()
    endpoint_index=None
    def record(candidate,category,footprint):
        nonlocal endpoint_index
        source_ids=[key for key in candidate["source_entity_ids"]if key in by_id]
        if not source_ids or blocked_sources&set(source_ids):
            return None
        if candidate.get("exact_entity_role_confirmation") and not all(
                overrides.get(key, {}).get("category") == category and str(overrides[key].get("reason") or "").strip()
                for key in source_ids):
            return None
        config, primary, source_ids, layers, reference_sources, choice_issues = candidate_config(candidate, by_id, decisions)
        if primary not in layers:
            return None
        if choice_issues:
            blockers.extend(choice_issues)
            blocked_sources.update(source_ids)
            return None
        local = overrides.get(candidate['id'], {})
        endpoint_evidence=None
        if config.get('endpoint_evidence')is not None:
            from dwg_semantic.recognition.local_topology import verify_endpoint_adoption, topology_forbidden
            from dwg_semantic.recognition.plan_geometry import SourceIndex
            try:
                if endpoint_index is None:endpoint_index=SourceIndex(document)
                endpoint_evidence=verify_endpoint_adoption(endpoint_index,config['endpoint_evidence'],candidate,forbidden=topology_forbidden(automatic))
                if not config.get('footprint')or shape_of(config['footprint']).symmetric_difference(shape_of(endpoint_evidence['replacement_footprint'])).area>endpoint_index.precision**2:
                    raise ValueError('adopted footprint differs from original native endpoint evidence')
            except (KeyError,TypeError,ValueError)as error:
                blockers.append({'code':'source_endpoint_adoption_unresolved','candidate_id':candidate['id'],'detail':str(error)})
                return None
        if config.get("footprint"):
            if len(source_ids)>1 and not local.get("footprint"):
                blockers.append({"code":"composite_source_footprint_requires_assembly_override","candidate_id":candidate["id"],
                                 "source_entity_ids":source_ids})
                blocked_sources.update(source_ids)
                return None
            from dwg_semantic.core.primitives import encode_polygon as encode_footprint
            explicit=shape_of(config["footprint"])
            if not explicit.is_valid or explicit.area<=0:
                blockers.append({"code":"invalid_explicit_recognition_footprint","candidate_id":candidate["id"],"source_entity_ids":source_ids})
                blocked_sources.update(source_ids)
                return None
            footprint=encode_footprint(explicit)
        if config.get("category")!=category or not config.get("footprint_confirmed"):
            return None
        if category!='opening' and set(source_ids)<=set(reference_sources):
            blockers.append({'code':'automatic_material_has_only_reference_sources','candidate_id':candidate['id'],
                             'source_entity_ids':source_ids})
            return None
        height=config.get("height_mm",decisions.get("opening_height_mm")if category=="opening"else decisions.get("default_height_mm"))
        if height is None:
            height=decisions.get("opening_height_mm")if category=="opening"else decisions.get("default_height_mm")
        if not isinstance(height,(int,float))or isinstance(height,bool)or not math.isfinite(height)or height<=0:
            return None
        source_set={_source(by_id[key])for key in source_ids}
        if len(source_set)!=1:
            return None
        source=next(iter(source_set))
        base=config.get("base_z_mm",0)
        if not isinstance(base,(int,float))or isinstance(base,bool)or not math.isfinite(base):
            return None
        construction = None
        face_construction=candidate.get('source_face_construction')
        if face_construction is not None:
            from dwg_semantic.recognition.source_faces import replay
            try:
                if config.get('footprint') or config.get('source_construction'):
                    raise ValueError('Native face cannot be replaced by another footprint/constructor')
                rebuilt,face_construction=replay(document,face_construction)
                if rebuilt.symmetric_difference(shape_of(footprint)).area>face_construction['precision_mm']**2:
                    raise ValueError('Native face current constructor and selected material differ')
                from dwg_semantic.core.primitives import encode_polygon as encode_footprint
                footprint=encode_footprint(rebuilt)
            except (KeyError,TypeError,ValueError)as error:
                blockers.append({'code':'source_face_construction_invalid','candidate_id':candidate['id'],'detail':str(error)})
                return None
        if config.get('source_construction') is not None:
            from dwg_semantic.recognition.source_construction import reconstruct_line_strip
            from dwg_semantic.core.primitives import encode_polygon as encode_footprint
            try:
                if not isinstance(config['source_construction'],dict):
                    raise ValueError('Source construction must be an explicit recipe object')
                explicit_anchor=config['source_construction'].get('source_entity_id')
                if explicit_anchor is not None and (local.get('source_construction')!=config['source_construction']
                        or not isinstance(local.get('reason'),str)or not local['reason'].strip()):
                    raise ValueError('Candidate anchor replacement requires this exact candidate decision and reason')
                if config.get('footprint') or endpoint_evidence or candidate.get('topology_evidence') or (candidate.get('source_planar_contract')and explicit_anchor is None):
                    raise ValueError('Source construction cannot replace another adopted geometry contract')
                polygon, construction = reconstruct_line_strip(document, source_ids, config['source_construction'],
                    base, height, decision_id=candidate['id'])
                footprint = encode_footprint(polygon)
                source_ids=construction['source_entity_ids']
            except (KeyError, TypeError, ValueError) as error:
                blockers.append({'code':'source_construction_invalid','candidate_id':candidate['id'],
                                 'source_entity_ids':source_ids,'detail':str(error)})
                blocked_sources.update(source_ids)
                return None
        provenance=[{"entity_id":key,"original_layer":by_id[key].get("original_layer",by_id[key].get("layer")),
                     "effective_layer":by_id[key].get("effective_layer",by_id[key].get("layer")),
                     "block_layer":by_id[key].get("block_layer"),"instance_path":by_id[key].get("instance_path"),
                     **_source_plane(by_id[key])}for key in source_ids]
        low=min(row["source_z_range_mm"][0]for row in provenance)
        high=max(row["source_z_range_mm"][1]for row in provenance)
        if any(row["source_nonplanar"]for row in provenance)or high-low>.01:
            return None
        return {"id":candidate["id"],"name":str(config.get("name")or candidate["id"]),
                "category":category,"source_layer":primary,"source_layers":layers,
                "source_entity_ids":source_ids,"source_handles":sorted({str(by_id[key].get("source_handle")or by_id[key].get("handle")or"")for key in source_ids}),
                "source_id":source,"tag":tag_lookup.get((source,primary),primary),
                "base_z_mm":base,"height_mm":height,"config":config,
                "footprint":footprint,"segments":[],"automatic_recognition_id":candidate["id"],
                "source_plane_z_mm":low,"source_z_range_mm":[low,high],"source_nonplanar":False,
                "source_provenance":provenance,
                **({'source_construction':construction} if construction is not None else {}),
                **({'source_face_construction':face_construction}if face_construction is not None else {}),
                **({'source_composite_evidence':candidate['geometry_evidence']}
                   if candidate.get('geometry_origin')=='explicit_job_source_composites' else {}),
                **({'source_topology_evidence':candidate['topology_evidence']}if candidate.get('topology_evidence')else{}),
                **({'source_endpoint_evidence':endpoint_evidence}if endpoint_evidence else{}),
                'reference_source_entity_ids':reference_sources,
                **({'source_planar_contract':{**deepcopy(candidate['source_planar_contract']),
                    'primary_source_layer':primary}}if candidate.get('source_planar_contract')and not(construction or{}).get('source_entity_id')else{}),
                "geometry_basis":"source_bound_automatic_plan_topology",
                "semantic_subrole":config.get("semantic_subrole",candidate.get("semantic_subrole"))}
    prepared={}
    associated=defaultdict(set)
    for candidate in candidates:
        for key in candidate["source_entity_ids"]:
            associated[key].add(candidate["id"])
        item=record(candidate,candidate["category"],candidate["footprint"])
        if item:
            prepared[candidate["id"]]=item
    # One CAD polyline may support several pieces. Its original full polygon
    # must not be emitted beside a partly transferred material network.
    changed=True
    while changed:
        changed=False
        for identity,item in list(prepared.items()):
            if any(not associated[key]<=prepared.keys()for key in item["source_entity_ids"]):
                del prepared[identity];changed=True
    materials=list(prepared.values())
    from dwg_semantic.geometry.material_catalog import qualify_materials
    try:materials=qualify_materials(document,materials,decisions.get('material_partition'))
    except (KeyError,TypeError,ValueError)as error:
        blockers.append({'code':'native_material_family_construction_invalid','detail':str(error)})
    if construction_inputs is not None and any(m.get('source_face_construction')for m in materials):
        construction_inputs['materials']=deepcopy(materials)
    from dwg_semantic.geometry.material_partition import partition_materials
    from dwg_semantic.geometry.material_catalog import partition_config
    config=partition_config(materials,decisions.get('material_partition'))
    if decisions.get('additive_revision'):
        config={**(config if isinstance(config,dict) else {}),'additive_scope':decisions['additive_revision']['material_scope']}
    materials,audit,issues=partition_materials(materials,config) if include_materials else ([],None,[])
    blockers.extend(issues)
    if partition_audit is not None and audit is not None:partition_audit.update(audit)
    for item in materials:
        consumed.update(set(item["source_entity_ids"])-set(item.get('reference_source_entity_ids',[])))
        for covered in item.get('partition_source_coverage',[]):
            consumed.update(set(covered['source_entity_ids'])-set(covered.get('reference_source_entity_ids',[])))
    for candidate in candidates:
        if candidate["id"]in prepared or not candidate["footprint"].get("holes"):
            continue
        unresolved=[key for key in candidate["source_entity_ids"]if key in by_id and key not in consumed
                    and not overrides.get(key,{}).get("footprint")
                    and mapping.get(_raw_layer(by_id[key],policy),{}).get("category")not in{"reference","exclude"}]
        if unresolved:
            blockers.append({"code":"automatic_material_topology_requires_candidate_decision",
                             "candidate_id":candidate["id"],"source_entity_ids":unresolved})
    for door in automatic.get("door_assemblies",[]):
        if opening_scope is not None and door['id'] not in opening_scope:
            continue
        if not door.get("clearance_footprint"):
            continue
        candidate={**door,"id":door["id"]}
        item=record(candidate,"opening",door["clearance_footprint"])
        if not item:
            continue
        if item['config'].get('opening_height_binding'):
            item['opening_height_binding']=item['config']['opening_height_binding']
        item["config"]["lintel_footprint"]=door["lintel_footprint"]
        item["config"]["lintel_footprint_basis"]=door["lintel_footprint_basis"]
        item["opening_assembly_audit"]={k:door[k]for k in("axis_world_mm","leaf_span_mm","leaf_count","host_audit","graphic_evidence")if k in door}
        item["opening_type"] = door.get("opening_type")
        if door.get('native_endcap_throat_evidence'):
            item['opening_assembly_audit']['native_endcap_throat_evidence']=door['native_endcap_throat_evidence']
            item['config']['native_endcap_throat_evidence']=door['native_endcap_throat_evidence']
        openings.append(item)
        consumed.update(item["source_entity_ids"])
    prepared_doors={row["id"]for row in openings}
    for door in automatic.get("door_assemblies",[]):
        if opening_scope is not None and door['id'] not in opening_scope:
            continue
        if door["id"]in prepared_doors:
            continue
        choice=overrides.get(door['id'],{})
        if (choice.get('category') in {'reference', 'exclude'} and isinstance(choice.get('reason'),str)
                and choice['reason'].strip()):
            continue
        layer=door.get("source_layer")
        if mapping.get(layer,{}).get("category")=="opening":
            # A reasoned, exact source reference supersedes its opening layer.
            unresolved=[key for key in door["source_entity_ids"]if key in by_id and key not in consumed
                        and key not in inherited_dispositions
                        and not overrides.get(key,{}).get("footprint")
                        and not (overrides.get(key,{}).get("category")=="reference"
                                 and isinstance(overrides.get(key,{}).get("reason"),str)
                                 and overrides[key]["reason"].strip())]
            if unresolved:
                blockers.append({"code":"complete_door_assembly_requires_candidate_decision",
                                 "candidate_id":door["id"],"source_entity_ids":unresolved})
    from dwg_semantic.recognition.closed_profile_evidence import bind_closed_profile_vertical
    bind_closed_profile_vertical(materials,openings)
    return materials,openings,consumed,blockers
