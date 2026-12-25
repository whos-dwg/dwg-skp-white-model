"""Add source-bound RC slabs to a separately versioned, approved base plan.

Preparing a version does not approve it or write a native file. The ordinary
review/approval/build pipeline consumes the combined payload afterwards.
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

from dwg_semantic.core.primitives import json_sha256 as _json_hash
from dwg_semantic.core.workflow_observation import measured


def resolve_building_revisions(base_groups, slab_groups, decisions, *, document=None, opening_records=()):
    """Apply explicit vertical fits, then residual RC material cuts to a base copy."""
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    slab_groups = expand_groups(slab_groups)
    from dwg_semantic.geometry.fixed_rules import active
    from dwg_semantic.geometry.modeling_standard import filter_fixed_fire_groups
    if document is not None and active(decisions):
        groups=filter_fixed_fire_groups(document,base_groups,decisions)
    else:
        groups=copy.deepcopy(base_groups)
    result={'groups':groups,'blockers':[],'height_rules':{}}
    if decisions.get('wall_under_roof') is not None:
        from dwg_semantic.geometry.slabs.wall_under_roof import resolve_walls_under_roof
        policy=copy.deepcopy(decisions['wall_under_roof'])
        from dwg_semantic.geometry.fixed_rules import active
        from dwg_semantic.geometry.fixed_rules import CATEGORIES
        if active(decisions):
            from dwg_semantic.geometry.vertical_extent import fixed_vertical_scope
            verticals,bounded,issues=fixed_vertical_scope(groups,opening_records)
            if issues:
                result['blockers'].extend(issues)
                result['wall_under_roof_audit']={'enabled':False,'all_pass':False}
                return result
            policy['target_component_ids']=[row['id']for row in verticals]
        if active(decisions) and not policy['target_component_ids']:
            fit={'groups':groups, 'audit':{'enabled':False}, 'blockers':[], 'height_rules':{}}
        else:
            fit=measured('local_roof_height_resolution',resolve_walls_under_roof,groups,slab_groups,policy)
        groups=fit['groups']
        result['wall_under_roof_audit']=fit['audit']
        result['blockers'].extend(fit['blockers'])
        result['height_rules'].update(fit['height_rules'])
    if decisions.get('building_slab_cuts') is not None:
        from dwg_semantic.geometry.slabs.slab_contacts import resolve_building_slab_cuts, cut_policy_for_groups
        policy=cut_policy_for_groups(decisions['building_slab_cuts'],groups)
        result['pre_cut_groups']=copy.deepcopy(groups)
        cuts=measured('building_rc_contact_resolution',resolve_building_slab_cuts,groups,slab_groups,policy)
        groups=cuts['groups']
        result['base_component_cut_audit']=cuts['audit']
        result['blockers'].extend(cuts['blockers'])
        result['height_rules'].update(cuts['height_rules'])
    actual_ids={g['id']for g in groups}
    result['height_rules']={k:v for k,v in result['height_rules'].items()if k in actual_ids}
    result['groups']=groups
    return result


def slab_configuration(decisions):
    return {**copy.deepcopy(decisions.get('slabs', {})),
            'source_tag_policy': decisions.get('source_tag_policy', 'effective')}


def audit_penetrations(payload, document, classification, decisions, rules=None):
    """Require a reviewed disposition for every candidate in every slab scope."""
    config = decisions.get("slabs", {})
    systems = (payload.get("slab_audit") or {}).get("systems", [])
    if not isinstance(config, dict) or not config.get("enabled") or not systems:
        return
    from shapely import set_precision
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from dwg_semantic.core.primitives import polygon_parts
    from dwg_semantic.geometry.mesh_union import shape
    from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids
    from dwg_semantic.recognition.recognition_settings import DEFAULTS
    from dwg_semantic.recognition.rules import default_rules_path, load_rules, nonstructural_layer
    from dwg_semantic.recognition.slab_recognition import _closed_polygon, penetration_candidates, recognize_slab_openings

    rules = rules or load_rules(default_rules_path())
    automatic = classification.get("automatic_plan", {})
    settings = {**DEFAULTS, **automatic.get("settings", {})}
    index = SourceIndex(document, precision=settings["precision_mm"])
    active = {key for key in active_plan_ids(index, classification)
              if not nonstructural_layer(index.layers[key], rules)}
    recognized = automatic.get("slab_openings")
    if recognized is None:
        recognized = recognize_slab_openings(index, active, settings, slab_decisions=config)
    tolerance = index.precision
    occupied = [shape(row["footprint"]) for category in ("wall_materials", "columns", "curtain_accessories")
                for row in automatic.get(category, []) if row.get("footprint")]
    recipe = payload.get("opening_height_recipe") or {}
    known_outline_ids = {key for row in recipe.get("openings", []) for key in row["source_entity_ids"]}
    wall_openings = [*payload.get("opening_audit", []), *automatic.get("door_assemblies", [])]
    occupied.extend(shape(row["clearance_footprint"]) for row in wall_openings if row.get("clearance_footprint"))
    base_groups = (payload.get("building_replay_base") or {}).get("groups", [])
    occupied.extend(shape(row) for row in [*recipe.get("materials", []), *base_groups, *payload["groups"]]
                    if row.get("category") in {"architectural_wall", "structural_wall", "column",
                                               "curtain", "curtain_accessory"})
    occupied = unary_union(occupied).buffer(tolerance)
    by_id = {row["id"]: row for row in config.get("systems", []) if isinstance(row, dict) and "id" in row}
    outlines = []
    for system in systems:
        plan = system.get("plan_audit", {})
        if "net_extent" not in plan:
            continue
        for row in [plan, *plan.get("zones", [])]:
            outline = row.get("extent", row.get("footprint"))
            if outline and (row is plan or row.get("status") == "dimensioned"):
                outlines.extend(set_precision(Polygon(part.exterior), tolerance)
                                for part in polygon_parts(shape(outline)))
        declared = by_id.get(system["id"], {})
        for row in [declared, *(declared.get("zones") or [])]:
            source_ids = row.get("source_entity_ids") or []
            if len(source_ids) == 1 and source_ids[0] in index.by_id:
                native_outline = _closed_polygon(index, source_ids[0])
                if native_outline is not None:
                    outlines.append(native_outline)
                    known_outline_ids.add(source_ids[0])
    through_openings = [(row, shape(row)) for row in payload["slab_audit"].get("openings", [])
                        if row["status"] == "targeted_through_opening"]
    inventory = []
    blockers = payload.setdefault("blockers", [])
    for system in systems:
        plan = system.get("plan_audit", {})
        if "net_extent" not in plan:
            continue
        system_id = system["id"]
        declared = by_id.get(system_id, {})
        extent = shape(plan["extent"])
        candidates = penetration_candidates(index, active, extent, recognized, occupied=occupied,
                                            source_plane=declared.get("source_plane_z_mm"),
                                            known_outline_ids=known_outline_ids, slab_boundaries=outlines)
        dispositions = declared.get("penetration_dispositions", {})
        if not isinstance(dispositions, dict):
            blockers.append({"code": "slab_penetration_dispositions_invalid", "system_id": system_id})
            dispositions = {}
        cuts = [row for row in plan.get("openings", []) if row["status"] == "targeted_through_opening"]
        cut_shapes = {row["id"]: shape(row) for row in cuts}
        cut_union = unary_union(list(cut_shapes.values()))
        pending = []
        for row in candidates:
            polygon = shape(row)
            matching = [cut for cut in cuts if cut_shapes[cut["id"]].intersection(polygon).area > tolerance**2
                        and (not row["locator_only"] or set(cut["source_entity_ids"]) & set(row["source_entity_ids"]))]
            if row["locator_only"]:
                is_cut = bool(matching)
            else:
                is_cut = bool(matching) and polygon.difference(cut_union.buffer(tolerance)).area <= tolerance**2
                # Explicitly drawn holes in the reviewed extent are also cuts.
                is_cut = is_cut or polygon.intersection(extent).area <= tolerance**2
            other_targets = sorted({cut["system_id"] for cut, region in through_openings
                                    if cut["system_id"] != system_id
                                    and set(cut["source_entity_ids"]) & set(row["source_entity_ids"])
                                    and (row["locator_only"] and region.intersects(polygon)
                                         or polygon.difference(region.buffer(tolerance)).area <= tolerance**2)})
            choice = "cut_opening" if is_cut else "out_of_scope" if other_targets else None
            decision = dispositions.get(row["id"], choice)
            if (decision not in ("cut_opening", "keep_solid", "out_of_scope")
                    or (decision == "cut_opening" and not is_cut)
                    or (decision == "keep_solid" and (is_cut or matching))):
                pending.append(row["id"])
                row["status"] = "missing_or_inconsistent_disposition"
            else:
                row["status"] = "accounted"
            row.update(disposition=decision, opening_ids=[cut["id"] for cut in matching],
                       explicitly_targeted_other_system_ids=other_targets)
        unknown = sorted(set(dispositions) - {row["id"] for row in candidates})
        if unknown:
            blockers.append({"code": "slab_penetration_disposition_unknown",
                             "system_id": system_id, "candidate_ids": unknown})
        if pending:
            blockers.append({"code": "slab_penetration_unaccounted", "system_id": system_id,
                             "candidate_ids": pending})
        inventory.append({"system_id": system_id, "candidates": candidates})
    payload["slab_penetration_inventory"] = inventory


def revision_signature(groups, slabs, decisions, document_digest, openings):
    # finish_composition updates derived heights, which this solver never reads.
    inputs = {key: value for key, value in decisions.items() if key != 'component_height_rules'}
    return _json_hash([groups, slabs, inputs, document_digest, openings])


def compose_slab_payload(base, document, classification, decisions, *, _prepared_slabs=None, _calculation=None):
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    config=slab_configuration(decisions)
    document_digest = _json_hash(document)
    if _prepared_slabs is not None and (_prepared_slabs.get('document_digest') != document_digest
                                       or _prepared_slabs.get('config') != config):
        raise ValueError('Same-command slab preparation differs from current source/decisions')
    payload=copy.deepcopy(base)
    # Condition post-boolean material before roof fitting, so a native-lattice
    # residual cannot masquerade as an uncovered height region. Source/slab
    # outer boundaries and holes are excluded by this preparation contract.
    from dwg_semantic.geometry.material_conditioning import prepare_review_geometry
    prepare_review_geometry(payload)
    payload['building_replay_base']=copy.deepcopy({k:v for k,v in payload.items()
        if k not in ('building_replay_base','building_replay_base_ref')})
    # Only a plain building base is accepted; this prevents double attachment.
    if any(group.get('category')=='slab' for group in payload.get('groups',[])):
        raise ValueError('Base plan already contains slabs; revise slab decisions in that version instead')
    if base.get('source_manifest',{}).get('source_sha256')!=document.get('intake',{}).get('source_sha256'):
        raise ValueError('Base model and RC slab source versions differ')
    if _prepared_slabs is None:
        _prepared_slabs = {'document_digest': document_digest, 'config': config,
                           'payload': measured('rc_material_composition',prepare_slabs,document,config)}
    slabs = copy.deepcopy(_prepared_slabs['payload'])
    from dwg_semantic.geometry.slabs.slab_modeling import validate_source_material_intersection_inputs
    slabs['blockers'].extend(validate_source_material_intersection_inputs(slabs,payload['groups']))
    openings = [*base.get('opening_audit',[]), *base.get('selection_opening_audit',[])]
    revision=measured('building_rc_resolution',resolve_building_revisions,payload['groups'],slabs['groups'],decisions,
                      document=document, opening_records=openings)
    if _calculation is not None:
        signature = revision_signature(payload['groups'], slabs['groups'], decisions, document_digest, openings)
        _calculation.update(_prepared_slabs=_prepared_slabs, _slab_cuts=(signature, copy.deepcopy(revision)))
    payload['groups']=revision['groups']
    for key in ('wall_under_roof_audit','base_component_cut_audit'):
        if key in revision:payload[key]=revision[key]
        else:payload.pop(key,None)
    payload['groups'].extend(slabs['groups'])
    existing={item['tag']:item for item in payload.get('tag_mapping',[])}
    for item in slabs['tag_mapping']:
        if item['tag'] in existing and existing[item['tag']]!=item:
            raise ValueError('Derived slab tag collides with an existing DWG tag; choose a separate name')
        if item['tag'] not in existing:
            payload.setdefault('tag_mapping',[]).append(item)
            existing[item['tag']]=item
    payload['slab_audit']=slabs['slab_audit']
    if 'slab_replay_recipe'in slabs:payload['slab_replay_recipe']=copy.deepcopy(slabs['slab_replay_recipe'])
    if 'annotation_binding_audit'in slabs:
        payload['annotation_binding_audit']=slabs['annotation_binding_audit']
    else:payload.pop('annotation_binding_audit',None)
    if 'whole_slab_audit' in slabs:
        payload['whole_slab_audit']=slabs['whole_slab_audit']
    else:
        payload.pop('whole_slab_audit',None)
    payload['blockers']=[*payload.get('blockers',[]),*slabs['blockers'],*revision['blockers']]
    payload['warnings']=[*base.get('warnings',[]),*slabs['warnings']]
    payload['document_digest']=document_digest
    payload['classification_digest']=_json_hash(classification)
    payload['decisions_digest']=_json_hash(decisions)
    payload['source_manifest']=copy.deepcopy(document.get('intake',{}))
    if 'slab_join_policy' in decisions:
        payload['slab_join_policy']=copy.deepcopy(decisions['slab_join_policy'])
    else:
        payload.pop('slab_join_policy',None)
    payload['base_model_digest']=_json_hash(base)
    if 'presentation'in decisions:
        payload['presentation']=copy.deepcopy(decisions['presentation'])
    else:payload.pop('presentation',None)
    return payload
