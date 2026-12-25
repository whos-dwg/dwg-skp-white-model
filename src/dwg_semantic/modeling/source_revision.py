"""Fresh source revisions against authenticated historical calculations.

The old file need not still exist at its historical hash. Its normalized data
and outputs must still be exactly authenticated. Current data comes only from
the ordinary extractor and must match the current source and references.
"""

import hashlib
import ntpath
import re
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as fingerprint
from dwg_semantic.core.workflow_observation import measured, record_work
from dwg_semantic.geometry.source_delta import LocalUnavailable, source_changes, source_rows, stable_key
from dwg_semantic.geometry.source_identity import candidate_rows


def recognize_scope(document,classification,rules,decisions,scope):
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.recognition.plan_recognition import recognize_plan, canonical_plan_rows
    from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids
    from dwg_semantic.recognition.recognition_review import audit_recognition
    selected=set(scope.get('recognition_scope_source_ids',scope['scope_source_ids']))
    recognition_sources=set(selected)|set(scope.get('candidate_context_source_ids',[]))
    if classification.get('automatic_plan',{}).get('stage')=='source_bound_coupled_network_reconstruction':
        from dwg_semantic.recognition.network_scopes import source_domain_indices
        context_index=measured('recognition_dependency_index',SourceIndex,document)
        config=classification['automatic_plan']['source_network_config']
        for domain,_ in source_domain_indices(context_index,config,set(context_index.by_id)):
            if selected & set(domain.by_id):recognition_sources.update(domain.by_id)
    scope['recognition_context_source_ids']=sorted(recognition_sources-selected)
    subset=deepcopy(document)
    paths={(stable_key(r)[0],'/'.join(str(r.get('instance_path')or'').split('/')[:i]))
        for r in source_rows(document).values()if entity_key(r)in recognition_sources
        for i in range(1,len(str(r.get('instance_path')or'').split('/'))+1)}
    for name in ('entities','resolved_instances'):
        subset[name]=[r for r in document.get(name,[])if entity_key(r)in recognition_sources or(r.get('type')in ('INSERT','BLOCK_REFERENCE')and
            (stable_key(r)[0],str(r.get('instance_path')or r.get('handle')or''))in paths)]
    try:
        local=measured('local_source_recognition',recognize_plan,subset,rules,classification,decisions=decisions.get('recognition'))
    except ValueError as error:
        raise LocalUnavailable('local_source_recognition_requires_full_review:'+str(error))from error
    result=deepcopy(classification);old=result.get('automatic_plan',{})
    from dwg_semantic.geometry.source_identity import dependency_domain, candidate_references
    invalidated,_=dependency_domain(old,selected,scope['old_candidate_ids'])
    scope['invalidated_recognition_candidate_ids']=sorted(invalidated)
    def touched(row):return bool(set(row.get('source_entity_ids',[]))&selected or row.get('id')in invalidated or candidate_references(row)&invalidated)
    def merge_rows(prior,current,relation_key='id'):
        def key(row):return row.get('id',row.get(relation_key))if isinstance(row,dict)else None
        current_ids={key(r)for r in current if isinstance(key(r),str)}
        return [deepcopy(r)for r in prior if not isinstance(r,dict)or not(touched(r)or key(r)in current_ids or
            key(r)is None and r in current)]+deepcopy(current)
    plan=deepcopy(old)
    for key,value in local.items():
        if isinstance(value,list):plan[key]=merge_rows(old.get(key,[]),value,
            'wall_id'if key=='door_wall_cut_audit'else'void_id'if key=='wall_void_material_interfaces'else'id')
    plan['source_sha256']=document['intake']['source_sha256']
    plan['settings']=local['settings']
    scope['current_candidate_ids']=sorted({r['id']for r in candidate_rows(local)if set(r['source_entity_ids'])&selected})
    if 'slab_openings'in local:
        slab=deepcopy(old.get('slab_openings',{}))
        for key,value in local['slab_openings'].items():
            if isinstance(value,list):slab[key]=merge_rows(slab.get(key,[]),value)
        slab['counts']={k:len(slab.get({'bounded_symbol_marks':'bounded_marks'}.get(k,k),[]))
            for k in local['slab_openings'].get('counts',{})}
        plan['slab_openings']=slab
    scope['opening_ids']=sorted(set(scope['opening_ids'])|{r['id']for r in local.get('door_assemblies',[])})
    scope['opening_source_ids']=sorted(set(scope['opening_source_ids'])|{s for r in local.get('door_assemblies',[])for s in r['source_entity_ids']})
    # Slab geometry/annotation sources were proved unchanged. Its recognition
    # evidence is a dependency, not a reason to recognize the complete building.
    if 'source_network_audit'in local:
        prior=old.get('source_network_audit',{});current=local['source_network_audit']
        audit=deepcopy(current)
        for key in ('regions','spatial_dependency_scopes','repairs','source_symbol_voids'):
            audit[key]=merge_rows(prior.get(key,[]),current.get(key,[]))
        audit['source_entity_ids']=sorted((set(prior.get('source_entity_ids',[]))-selected)|set(current.get('source_entity_ids',[])))
        for key in ('wall_area_mm2','column_area_mm2'):
            audit[key]=sum(r.get(key,0)for r in audit['regions'])
        if 'spatial_dependency_scopes'in audit:
            order=sorted(range(len(audit['spatial_dependency_scopes'])),key=lambda i:audit['spatial_dependency_scopes'][i]['bounds_mm'])
            if len(audit['regions'])==len(order):audit['regions']=[audit['regions'][i]for i in order]
            audit['spatial_dependency_scopes']=[audit['spatial_dependency_scopes'][i]for i in order]
        plan['source_network_audit']=audit
    index=measured('global_recognition_source_index',SourceIndex,document)
    # Precision is checked globally without polygonizing or recognizing far
    # sources. Reconstruct only the normalization audit, not material faces.
    from dwg_semantic.recognition.plan_geometry import node_linework
    from shapely.ops import unary_union
    def precision_audits():
        audits=[]
        for row in local.get('precision_audits',[]):
            ids=set(row['source_entity_ids'])
            for prior in old.get('precision_audits',[]):
                if ids&set(prior['source_entity_ids']):ids.update(set(prior['source_entity_ids'])-selected)
            ids &= set(index.by_id)
            lines=[line for k in sorted(ids)for line in index.lines_by_id[k]]
            normalized=node_linework(lines,row['precision_mm'])
            audits.append({**row,'source_entity_ids':sorted(ids),'line_count':len(lines),
                'measured_hausdorff_mm':unary_union(lines).hausdorff_distance(normalized)if lines and not normalized.is_empty else 0.0})
        covered={key for row in audits for key in row['source_entity_ids']}
        for row in old.get('precision_audits',[]):
            ids=(set(row['source_entity_ids'])&set(index.by_id))-selected-covered
            if not ids:continue
            if ids==set(row['source_entity_ids']):audits.append(row)
            else:
                # A wholly deleted local bucket may still contain untouched
                # far sources. Keep their global precision evidence without
                # recognizing or constructing those materials again.
                lines=[line for key in sorted(ids)for line in index.lines_by_id[key]]
                normalized=node_linework(lines,row['precision_mm'])
                audits.append({**row,'source_entity_ids':sorted(ids),'line_count':len(lines),
                    'measured_hausdorff_mm':unary_union(lines).hausdorff_distance(normalized)if lines and not normalized.is_empty else 0.0})
        return audits
    plan['precision_audits']=measured('global_source_precision_validation',precision_audits)
    canonical_plan_rows(plan)
    active=measured('global_primary_plan_membership',active_plan_ids,index,result)
    plan['qa']=measured('global_recognition_validation',audit_recognition,plan,index,active)
    plan['source_accounting']={'placed_leaf_objects':len(index.by_id),'active_plan_objects':len(active),
        'outside_plan_domain_objects':len(index.by_id)-len(active)}
    plan['counts']={**old.get('counts',{}),**{k:len(plan.get(k,[]))for k in ('wall_materials','columns','wall_voids','door_assemblies','source_door_assemblies')},
        **plan.get('slab_openings',{}).get('counts',{}),
        'facade_sections':sum(len(s.get('sections',[]))for s in plan.get('facade_systems',[])),
        'facade_bay_air_regions':sum(len(s.get('bay_air_regions',[]))for s in plan.get('facade_systems',[])),
        'double_or_multi_leaf_doors':sum(d.get('leaf_count',0)>1 for d in plan.get('door_assemblies',[])),
        'layer_conflicts':len(plan.get('layer_conflict_requests',[])),
        'nonplanar_wall_sources':len(plan.get('nonplanar_wall_sources',[])),
        'door_plan_resolved':sum(r.get('status')=='plan_geometry_resolved'for r in plan.get('door_assemblies',[]))}
    from dwg_semantic.recognition.classifier import bind_automatic_plan
    bind_automatic_plan(result, document, rules, plan)
    return result


def rebind_source_hashes(value,old,new):
    if isinstance(value,dict):return {k:(new if k=='source_sha256'and v==old else rebind_source_hashes(v,old,new))for k,v in value.items()}
    if isinstance(value,list):return [rebind_source_hashes(v,old,new)for v in value]
    return value


def calculate(document,classification,decisions,previous,parent_base,scope,cache):
    from dwg_semantic.geometry.building_geometry import assemble_building_base
    from dwg_semantic.modeling.prepared_opening_height import merge_base
    from dwg_semantic.modeling.local_validation import LocalValidation
    from dwg_semantic.modeling.opening_height import recalculate
    from dwg_semantic.modeling.prepared import validate_prepared_building_base, validate_prepared
    slabs=[g for g in previous['groups']if g['category']=='slab']
    candidate,_=measured('source_material_rebuild',assemble_building_base,document,classification,decisions,_scope=scope,_slab_groups=slabs)
    from dwg_semantic.geometry.rc_target_binding import rebind_targets
    rebind_targets(decisions,previous,candidate,scope)
    lookup={(r.get('source_id'),r['source_layer']):r['tag']for r in candidate['tag_mapping']}
    def tags(value):
        if isinstance(value,dict):
            key=(value.get('source_id')or value.get('source_file'),value.get('source_layer'))
            if 'tag'in value and key in lookup and value['tag']!=lookup[key]:
                record_work('source_tag_rebinding',value.get('id','source_metadata'));value['tag']=lookup[key]
            for item in value.values():tags(item)
        elif isinstance(value,list):
            for item in value:tags(item)
    tags(previous);tags(parent_base)
    base,effective=merge_base(parent_base,candidate,document,classification,decisions,scope)
    scope['opening_ids']=sorted(set(scope['opening_ids'])|{r['id']for r in candidate['opening_height_recipe']['openings']})
    scope['opening_source_ids']=sorted(set(scope['opening_source_ids'])|{s for r in candidate['opening_height_recipe']['openings']for s in r['source_entity_ids']})
    projection=deepcopy(previous)
    tags=deepcopy(base['tag_mapping'])
    tags.extend(deepcopy(r)for r in previous['tag_mapping']if r.get('kind')=='derived'and r not in tags)
    projection.update(opening_height_recipe=deepcopy(base['opening_height_recipe']),source_manifest=deepcopy(document['intake']),
        document_digest=fingerprint(document),classification_digest=fingerprint(classification),tag_mapping=tags)
    projection['references']=[r for r in projection.get('references',[])if not set(r.get('source_entity_ids',[]))&set(scope['scope_source_ids'])]
    decisions.clear();decisions.update(effective)
    verification_decisions=deepcopy(decisions)
    final,fallback=recalculate(document,classification,decisions,projection,scope,cache,rebuilt_base=candidate)
    if final is None:raise LocalUnavailable(fallback)
    final['groups'].sort(key=lambda g:(g['category']=='slab',g['id']))
    final['opening_height_recipe']=deepcopy(base['opening_height_recipe'])
    final['building_replay_base']=deepcopy(base)
    final['removed_component_ids']=sorted(set(scope['invalidated_component_ids'])-{g['id']for g in final['groups']})
    if parent_base.get('assembly_recipe'):
        independent,_=measured('independent_local_source_recipe',assemble_building_base,document,classification,verification_decisions,_scope=scope,_slab_groups=slabs)
        expected,_=merge_base(parent_base,independent,document,classification,verification_decisions,scope)
        if fingerprint(base)!=fingerprint(expected):raise WorkflowError('來源局部基底與獨立來源組裝不同。')
        checked=measured('base_validation',validate_prepared_building_base,base,document,classification,verification_decisions)
        independent_final,fallback=measured('independent_local_source_height',recalculate,document,classification,verification_decisions,projection,deepcopy(scope),cache,rebuilt_base=independent,native_probe=False)
        if independent_final is None:raise LocalUnavailable(fallback)
        independent_final['groups'].sort(key=lambda g:(g['category']=='slab',g['id']))
        slab_result={k:deepcopy(previous[k])for k in ('slab_audit','whole_slab_audit','annotation_binding_audit')if k in previous}
        slab_tags=[r for r in previous['tag_mapping']if r.get('kind')=='derived'or r.get('source_id')=='derived:slabs']
        slab_result.update(groups=deepcopy(slabs),tag_mapping=deepcopy(slab_tags),blockers=[])
        final['base_model_digest']=fingerprint(checked)
        context=LocalValidation(document,classification,decisions,checked,slab_result,independent_final)
        final=measured('prepared_validation',validate_prepared,final,document,classification,decisions,base_payload=checked,_local_validation=context)
        from dwg_semantic.core.workflow_io import compact_json_bytes
        final['prepared_base_binding']={'schema':'dwg-prepared-building-base-binding-v1','file':'prepared-building-base.plan.json',
            'file_sha256':hashlib.sha256(compact_json_bytes(base)).hexdigest(),'validated_base_digest':fingerprint(checked),'validation':checked['prepared_base_validation']}
    scope.update(removed_component_ids=final['removed_component_ids'],independent_source_replay_performed=bool(parent_base.get('assembly_recipe')))
    return final,base


def revise_contours(old,new,previous,decisions,classification):
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.recognition.source_footprints import _footprint
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.core.primitives import encode_polygon as footprint
    before,after,changed,delta,old_ids,new_ids=source_changes(old,new)
    registered={s for system in decisions.get('slabs',{}).get('systems',[])
        for region in [system,*system.get('zones',[]),*system.get('openings',[])]
        for s in region.get('source_entity_ids',[])}
    if not (old_ids|new_ids)&registered:return None
    if not (old_ids|new_ids)<=registered:
        raise LocalUnavailable('mixed_slab_and_unbound_source_changes_require_full_review')
    body_sources={s for name in ('materials','openings')for row in previous.get('opening_height_recipe',{}).get(name,[])
        for s in row.get('source_entity_ids',[])}
    if (old_ids|new_ids)&body_sources:
        raise LocalUnavailable('shared_slab_and_building_material_source_requires_full_review')
    result=deepcopy(decisions);rebindings=[];bound=set()
    geometry={'vertices','vertices_world','curve_points','curve_points_world','bulges','footprint','footprint_world'}
    rows={entity_key(before[k]):(before[k],after.get(k))for k in changed if k in before}
    for system in result['slabs']['systems']:
        regions=[(system,'extent','system'),*[(r,'footprint','zone')for r in system.get('zones',[])],
            *[(r,'footprint','opening')for r in system.get('openings',[])]]
        for region,field,kind in regions:
            refs=region.get('source_entity_ids',[])
            if not set(refs)&(old_ids|new_ids):continue
            if len(refs)!=1 or refs[0]not in rows:
                raise LocalUnavailable('single_historical_source_contour_binding_required')
            old_row,new_row=rows[refs[0]]
            if new_row is None:raise LocalUnavailable('deleted_bound_slab_contour_requires_new_owner_evidence')
            ignored=geometry|{'entity_id','source_id'}
            if {k:v for k,v in old_row.items()if k not in ignored}!={k:v for k,v in new_row.items()if k not in ignored}:
                raise LocalUnavailable('slab_contour_non_geometry_source_change_requires_full_review')
            old_shape,_=_footprint(old_row,{})
            new_shape,_=_footprint(new_row,{})
            if (old_shape is None or new_shape is None or not old_shape.is_valid or not new_shape.is_valid
                or old_shape.is_empty or new_shape.is_empty or not old_shape.equals(shape_of(region[field]))):
                raise LocalUnavailable('slab_region_does_not_equal_authenticated_source_contour')
            region[field]=footprint(new_shape);bound.add(refs[0])
            rebindings.append({'system_id':system['id'],'region_id':region.get('id'),'region_kind':kind,
                'source_entity_id':refs[0],'old_bounds_mm':list(old_shape.bounds),'new_bounds_mm':list(new_shape.bounds)})
    if bound!=old_ids|new_ids:raise LocalUnavailable('unbound_changed_slab_source_requires_full_review')
    scope={'source_change':True,'source_contour_rebindings':rebindings,
        'source_delta':{kind:[entity_key((after if kind!='deleted'else before)[k])for k in sorted(changed)if str(k)in keys]for kind,keys in delta.items()},
        'source_influence':[{'old_source_id':entity_key(before[k]),'new_source_id':entity_key(after[k]),'stable_instance':list(k),
            'old_bounds_mm':list(_footprint(before[k],{})[0].bounds),'new_bounds_mm':list(_footprint(after[k],{})[0].bounds)}for k in sorted(changed)],
        'scope_source_ids':sorted(old_ids|new_ids),'reference_source_ids':sorted(old_ids|new_ids),
        'material_source_ids':[],'opening_source_ids':[],'opening_ids':[],
        'old_candidate_ids':sorted({r['id']for r in candidate_rows(classification.get('automatic_plan',{}))if set(r['source_entity_ids'])&(old_ids|new_ids)}),
        'invalidated_component_ids':[],'dependency_reason':'authenticated_source_contours_then_old_and_new_actual_slab_material_delta'}
    return result,scope
