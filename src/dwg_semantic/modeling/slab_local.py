"""Authenticated slab-system closures through the existing construction engines."""

from dwg_semantic.geometry.slabs.slab_local import building_scope, changed_stair_targets, refresh_stair_owner_mirrors

from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as fingerprint
from dwg_semantic.core.workflow_io import _read, compact_json_bytes
from dwg_semantic.core.workflow_observation import measured
from dwg_semantic.geometry.slabs.slab_cut_evidence import refresh_roof_snapshots


def qualifies(binding,decisions,payload,files,*,prepared_base=None,job_dir=None):
    from dwg_semantic.geometry.intent_impact import decision_projection
    from dwg_semantic.geometry.openings.opening_height import _differences
    def no(reason):return {'eligible':False,'reason':reason}
    if any(name in files for name in ('prepared-plan.json','base-model.plan.json','opening-base-model.plan.json')):
        return no('historical_or_selection_slab_revision_requires_existing_full_protection')
    from dwg_semantic.modeling.replay_base import resolve_building_replay_base
    if (payload.get('slab_replay_recipe',{}).get('schema')!='dwg-slab-replay-v1'
        or not resolve_building_replay_base(payload, job_dir)):
        return no('certified_building_base_and_slab_recipe_required')
    old=binding.get('decision_snapshot');new,trace=decision_projection(decisions)
    def direct_trace(rows):
        return [r for r in rows if not(r['path'][0]=='slabs'and r['path'][-1]=='slab_owner_binding_reason')]
    if not isinstance(old,dict)or direct_trace(trace)!=direct_trace(binding['trace']):return no('mixed_trace_and_slab_changes_require_full_review')
    changes=_differences(old,new)
    if not changes or any(p[0]not in ('slabs','building_slab_cuts')for p in changes):return no('change_is_not_a_scoped_slab_or_cut_input')
    policy=new.get('building_slab_cuts')
    if policy is not None and(not isinstance(policy,dict)or not isinstance(policy.get('enabled'),bool)or
        set(policy)-{'enabled','operation','target_component_ids','target_categories'}):return no('invalid_or_unknown_slab_cut_policy_requires_full_review')
    old_sys={s['id']:s for s in old.get('slabs',{}).get('systems',[])}
    new_sys={s['id']:s for s in new.get('slabs',{}).get('systems',[])}
    if old_sys.keys()!=new_sys.keys():return no('slab_system_inventory_change_requires_full_review')
    allowed={'extent','default_top_z_mm','default_thickness_mm','zones','openings','source_entity_ids','annotation_source_ids','step_risers'}
    zone_fields={'id','footprint','method','top_z_mm','bottom_z_mm','thickness_mm','shift_z_mm','thickness_policy','source_entity_ids','annotation_source_ids','evidence','derived_tag','tag_binding'}
    opening_fields={'id','footprint','applies_to_system_id','source_entity_ids','annotation_source_ids','evidence'}
    for path in changes:
        if path[0]=='building_slab_cuts':continue
        if len(path)<2:return no('whole_slab_config_replacement_requires_full_review')
        if path[1]in ('stair_opening_bindings','annotation_bindings'):continue
        if len(path)<4 or path[1]!='systems'or not isinstance(path[2],int)or path[3]not in allowed:
            return no('unproved_slab_field_requires_full_review')
    for system in new_sys.values():
        if any(set(r)-zone_fields for r in system.get('zones',[]))or any(set(r)-opening_fields for r in system.get('openings',[])):
            return no('unknown_slab_region_or_opening_field_requires_full_review')
    changed={k for k in old_sys if old_sys[k]!=new_sys[k]}
    if any(p[1]=='stair_opening_bindings'for p in changes if p[0]=='slabs'):
        for cfg in (old.get('slabs',{}),new.get('slabs',{})):
            for row in cfg.get('stair_opening_bindings',{}).values():
                changed.update(row.get('applies_to_system_ids',[])or[row.get('applies_to_system_id')])
    if any(p[1]=='annotation_bindings'for p in changes if p[0]=='slabs'):changed.update(old_sys)
    while True:
        prior=set(changed)
        for system in [*old_sys.values(),*new_sys.values()]:
            for opening in system.get('openings',[]):
                if system['id']in changed or opening.get('applies_to_system_id')in changed:
                    changed.update((system['id'],opening.get('applies_to_system_id')))
        if prior==changed:break
    changed.discard(None)
    if not changed and old.get('building_slab_cuts')==new.get('building_slab_cuts'):return no('no_slab_geometry_dependency_change_proven')
    result={'eligible':True,'reason':'certified_slab_system_delta_and_source_building_recipe',
        'changed_paths':changes,'slab_system_ids':sorted(changed),'cut_policy_changed':old.get('building_slab_cuts')!=new.get('building_slab_cuts')}
    if 'prepared-building-base.plan.json'in files:
        link=payload.get('prepared_base_binding',{})
        if (not isinstance(prepared_base,dict)or prepared_base.get('assembly_recipe',{}).get('schema')!='dwg-building-assembly-recipe-v1'
            or link.get('file_sha256')!=files['prepared-building-base.plan.json']or link.get('validation',{}).get('blocker_count')!=0):
            return no('certified_generated_prepared_slab_base_required')
        result['prepared_base']={'file':'prepared-building-base.plan.json','independent_source_replay_required':True}
    return result


def rebind_slab_dependencies(payload,slabs,scope):
    """Rebind changed cutter identities outside proved material-delta regions.

    Footprints and Z remain certified. Only existing audit sections and their
    identities are repartitioned at current cutter events; no solid is rebuilt.
    """
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.geometry.slabs.wall_under_roof import _projection_shape
    from dwg_semantic.core.workflow_observation import record_work
    current=expand_groups(slabs)
    roofs=[g for g in current if g.get('slab_role')=='overhead_slab'or g.get('host_slab_role')=='overhead_slab']
    selected=set(scope['material_source_ids'])
    def affected(g):return bool(selected&set(g.get('source_entity_ids',[])))
    def roof_refs(shape,cap):
        return [g for g in roofs if abs(g['base_z_mm']-cap)<.001 and shape.intersection(shape_of(g)).area>.001]
    def roof_trace(trace,shape):
        if not isinstance(trace,dict):return
        if trace.get('schema')=='dwg-wall-under-roof-provenance-v1':
            refs=roof_refs(shape,trace['effective_top_z_mm'])
            trace['roof_component_ids']=sorted(g['id']for g in refs)
            trace['modifier_source_entity_ids']=sorted({s for g in refs for s in g['source_entity_ids']})
            trace['typed_sources']=[{'entity_id':s,'role':'roof_underside_height_constraint',
                'rc_component_ids':sorted(g['id']for g in refs if s in g['source_entity_ids'])}for s in trace['modifier_source_entity_ids']]
    cut=payload.get('base_component_cut_audit')or{}
    originals={g['id']:g for g in cut.get('original_groups',[])}
    by_original={}
    for row in cut.get('cuts',[]):
        original=originals[row['original_component_id']]
        if affected(original):continue
        shape=shape_of(original);bottom=original['base_z_mm'];top=bottom+original['height_mm']
        active=[g for g in current if min(top,g['top_z_mm'])-max(bottom,g['base_z_mm'])>1e-6 and shape.intersection(shape_of(g)).area>.001]
        old_sections=deepcopy(row['z_slices'])
        cuts=sorted({bottom,top}|{max(bottom,g['base_z_mm'])for g in active}|{min(top,g['top_z_mm'])for g in active})
        sections=[]
        for low,high in zip(cuts,cuts[1:]):
            z=(low+high)/2
            old=next(r for r in old_sections if r['base_z_mm']<=z<=r['top_z_mm'])
            remaining=old['remaining_area_mm2'];removed=old['removed_area_mm2']
            sections.append({**deepcopy(old),'base_z_mm':low,'top_z_mm':high,
                'active_cutter_ids':sorted(g['id']for g in active if g['base_z_mm']<z<g['top_z_mm']),
                'remaining_volume_mm3':remaining*(high-low),'removed_volume_mm3':removed*(high-low)})
        row['z_slices']=sections;row['rc_cutter_component_ids']=sorted(g['id']for g in active)
        if 'modifier_source_entity_ids'in row:row['modifier_source_entity_ids']=sorted({s for g in active for s in g['source_entity_ids']})
        by_original[original['id']]=(active,sections)
        roof_trace(original.get('geometry_modifier_provenance'),shape)
    for group in payload['groups']:
        if group['category']=='slab'or affected(group):continue
        before=fingerprint(group)
        trace=group.get('geometry_modifier_provenance')
        if isinstance(trace,dict)and trace.get('schema')=='dwg-rc-material-subtraction-v1'and trace['original_component_id']in by_original:
            active,sections=by_original[trace['original_component_id']]
            trace['rc_cutter_component_ids']=sorted(g['id']for g in active)
            trace['modifier_source_entity_ids']=sorted({s for g in active for s in g['source_entity_ids']})
            trace['slice_active_cutter_ids']=sorted({k for r in sections if min(group['base_z_mm']+group['height_mm'],r['top_z_mm'])-max(group['base_z_mm'],r['base_z_mm'])>1e-6 for k in r['active_cutter_ids']})
            trace['typed_sources']=[{'entity_id':s,'role':'rc_material_subtraction',
                'rc_cutter_component_ids':sorted(g['id']for g in active if s in g['source_entity_ids'])}for s in trace['modifier_source_entity_ids']]
            group['modifier_source_entity_ids']=deepcopy(trace['modifier_source_entity_ids'])
            roof_trace(trace.get('prior_geometry_modifier_provenance'),shape_of(originals[trace['original_component_id']]))
        else:
            roof_trace(trace,shape_of(group))
            if isinstance(trace,dict)and trace.get('schema')=='dwg-wall-under-roof-provenance-v1':group['modifier_source_entity_ids']=deepcopy(trace['modifier_source_entity_ids'])
        if fingerprint(group)!=before:record_work('slab_dependency_rebinding',group['id'])
    fit=payload.get('wall_under_roof_audit')or{}
    fit_originals={g['id']:g for g in fit.get('original_groups',[])}
    for row in fit.get('changes',[]):
        if affected(fit_originals[row['original_component_id']]):continue
        for region in row['cap_regions']:
            if region['coverage']!='covered':continue
            refs=roof_refs(_projection_shape(region['footprint']),region['cap_z_mm'])
            region['roof_component_ids']=sorted(g['id']for g in refs)
            region['modifier_source_entity_ids']=sorted({s for g in refs for s in g['source_entity_ids']})
    refresh_roof_snapshots(fit,slabs)
    keep={g['id']:g for g in slabs if g.get('slab_system_id')not in scope['slab_system_ids']}
    for i,g in enumerate(payload['groups']):
        if g['id']in keep:payload['groups'][i]=deepcopy(keep[g['id']])


def recalculate(job,document,classification,decisions,previous,scope,cache,*,parent_base=None):
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    from dwg_semantic.geometry.slabs.slab_replay import from_payload, merge_results
    from dwg_semantic.geometry.building_geometry import assemble_building_base
    from dwg_semantic.modeling.prepared_opening_height import merge_base
    from dwg_semantic.modeling.local_validation import LocalValidation
    from dwg_semantic.modeling.opening_height import recalculate as calculate_building
    from dwg_semantic.modeling.prepared import validate_prepared_building_base, validate_prepared
    from dwg_semantic.modeling.replay_base import resolve_building_replay_base
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
    standard=apply_standard_decisions(decisions,classification,document=document)
    if standard:return None,None,'slab_standard_inputs_require_full_review'
    config=deepcopy(decisions['slabs']);config['source_tag_policy']=decisions.get('source_tag_policy','effective')
    old_slab=from_payload(previous)
    def plates(stage):
        delta=measured(stage,prepare_slabs,document,config,_system_scope=set(scope['slab_system_ids']))
        return merge_results(old_slab,delta,scope['slab_system_ids'],delta['slab_replay_recipe']['config'])
    slabs=plates('local_slab_system_construction')
    if slabs['blockers']:return None,None,'slab_construction_failure_requires_whole_failure_semantics'
    base=deepcopy(parent_base)if parent_base is not None else _read(job/'prepared-building-base.plan.json')if scope.get('prepared_base')else deepcopy(resolve_building_replay_base(previous, job))
    building_scope(base,previous,old_slab['groups'],slabs['groups'],scope,decisions)
    def raw(stage):
        if not scope['material_source_ids']and not scope.get('reference_source_ids'):
            delta=deepcopy(base);delta.update(groups=[],references=[],opening_audit=[],blockers=[],
                opening_height_recipe={'schema':'dwg-opening-height-replay-v1','materials':[],'openings':[]})
        else:
            delta,_=measured(stage,assemble_building_base,document,classification,decisions,_scope=scope,_slab_groups=slabs['groups'])
        return delta
    candidate=raw('local_slab_material_source_rebuild')
    new_base,effective=merge_base(base,candidate,document,classification,decisions,scope)
    decisions.clear();decisions.update(effective)
    verification=deepcopy(decisions)
    projection=deepcopy(previous)
    projection.update(opening_height_recipe=deepcopy(new_base['opening_height_recipe']),source_manifest=deepcopy(document['intake']),
        document_digest=fingerprint(document),classification_digest=fingerprint(classification))
    rebind_slab_dependencies(projection,slabs['groups'],scope)
    final,fallback=calculate_building(document,classification,decisions,projection,scope,cache,rebuilt_base=candidate,slab_result=slabs,job_dir=job)
    if final is None:return None,None,fallback
    final['building_replay_base']=deepcopy(new_base)
    final['opening_height_recipe']=deepcopy(new_base['opening_height_recipe'])
    if scope.get('prepared_base'):
        independent_slabs=plates('independent_local_slab_replay')
        independent=raw('independent_local_slab_building_replay')
        expected,_=merge_base(base,independent,document,classification,verification,scope)
        if fingerprint(new_base)!=fingerprint(expected)or fingerprint(slabs)!=fingerprint(independent_slabs):
            raise WorkflowError('局部樓板／基底與獨立來源組裝不同。')
        checked=measured('base_validation',validate_prepared_building_base,new_base,document,classification,verification)
        # The independent source builders above remain an integrity check.
        # Their exact same inputs and products need only one final composition.
        verified = final
        if fingerprint(candidate) != fingerprint(independent):
            verified,fallback=calculate_building(document,classification,verification,projection,deepcopy(scope),cache,
                rebuilt_base=independent,slab_result=independent_slabs,native_probe=False,job_dir=job)
            if verified is None:return None,None,fallback
        final['base_model_digest']=fingerprint(checked)
        context=LocalValidation(document,classification,decisions,checked,slabs,verified)
        final=measured('prepared_validation',validate_prepared,final,document,classification,decisions,base_payload=checked,_local_validation=context)
        import hashlib
        final['prepared_base_binding']={'schema':'dwg-prepared-building-base-binding-v1','file':'prepared-building-base.plan.json',
            'file_sha256':hashlib.sha256(compact_json_bytes(new_base)).hexdigest(),'validated_base_digest':fingerprint(checked),'validation':checked['prepared_base_validation']}
    selected=set(scope['slab_system_ids'])
    scope['invalidated_component_ids']=sorted(set(scope['invalidated_component_ids'])|{g['id']for g in old_slab['groups']if g['slab_system_id']in selected})
    scope['recomputed_component_ids']=sorted(set(scope['recomputed_component_ids'])|{g['id']for g in slabs['groups']if g['slab_system_id']in selected})
    scope['reused_component_ids']=sorted(set(scope['reused_component_ids'])|{g['id']for g in slabs['groups']if g['slab_system_id']not in selected})
    scope['removed_component_ids']=sorted(set(scope['invalidated_component_ids'])-{g['id']for g in final['groups']})
    if scope.get('prepared_base'):scope['prepared_base']['independent_source_replay_performed']=True
    return final,new_base if scope.get('prepared_base')else None,None
