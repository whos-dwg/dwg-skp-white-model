"""Incremental generated-base assembly with an independent source replay.

Unchanged domains come from the authenticated parent. The changed domain is
constructed twice, once from its certified pre-cut geometry and independently
from the actual source/classification. No saved-plan flags authorize this path.
"""

from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as fingerprint
from dwg_semantic.core.workflow_io import _read, compact_json_bytes
from dwg_semantic.core.workflow_observation import measured
from dwg_semantic.modeling.local_validation import LocalValidation


def _affected(row, scope):
    return bool(set(row.get('source_entity_ids', [])) & set(scope['material_source_ids']) or
                set(row.get('opening_ids', [])) & set(scope['opening_ids']))


def merge_base(parent, delta, document, classification, decisions, scope):
    from dwg_semantic.geometry.building_geometry import finalize_building_base
    result=deepcopy(parent)
    result['groups']=[g for g in result['groups']if not _affected(g,scope)]+deepcopy(delta['groups'])
    for name in ('references','opening_audit'):
        rows={r['id']:deepcopy(r)for r in parent.get(name,[])if r['id']not in scope['opening_ids']}
        rows.update({r['id']:deepcopy(r)for r in delta.get(name,[])})
        result[name]=list(rows.values())
    result['blockers']=deepcopy(delta['blockers'])
    if 'opening_height_binding_audit'in delta:result['opening_height_binding_audit']=deepcopy(delta['opening_height_binding_audit'])
    old_ids={g['id']for g in parent['groups']if _affected(g,scope)}|set(scope['host_material_ids'])|set(scope['material_source_ids'])
    def touched(value):
        if isinstance(value,dict):return any(touched(v)for v in value.values())
        if isinstance(value,list):return any(touched(v)for v in value)
        return isinstance(value,str)and(value in old_ids or any(value.startswith(key+'/')for key in scope['host_material_ids']))
    for name in ('native_lattice_preparation_audit','material_manifold_partition_audit','collapsed_boolean_residual_audit'):
        if name in parent or name in delta:
            result[name]=[deepcopy(r)for r in parent.get(name,[])if not touched(r)]+deepcopy(delta.get(name,[]))
    recipe=deepcopy(parent['opening_height_recipe'])
    for name in ('materials','openings'):
        updated={r['id']:r for r in delta['opening_height_recipe'][name]}
        recipe[name]=[deepcopy(updated.get(r['id'],r))for r in recipe[name]]
    if scope.get('source_change'):
        for name in ('materials','openings'):
            recipe[name]=[deepcopy(r)for r in parent['opening_height_recipe'][name]
                if not (set(r.get('source_entity_ids',[])) & set(scope['material_source_ids']+scope['opening_source_ids']))]
            recipe[name].extend(deepcopy(delta['opening_height_recipe'][name]))
            recipe[name].sort(key=lambda r:r['id'])
        result['source_manifest']=deepcopy(document['intake'])
        result['tag_mapping']=deepcopy(delta['tag_mapping'])
        result['automatic_recognition_transfer']={name:sorted(set(parent.get('automatic_recognition_transfer',{}).get(name,[]))-
            set(scope.get('old_candidate_ids',[])+scope['material_source_ids']+scope['opening_source_ids']) |
            set(delta.get('automatic_recognition_transfer',{}).get(name,[])))
            for name in ('material_candidate_ids','opening_candidate_ids','source_entity_ids')}
    result['opening_height_recipe']=recipe
    return finalize_building_base(result,document,classification,decisions)


def recalculate(job,document,classification,decisions,previous,scope,cache):
    from dwg_semantic.geometry.geometry import prepare_model
    from dwg_semantic.geometry.material_conditioning import prepare_review_geometry
    from dwg_semantic.geometry.building_geometry import assemble_building_base
    from dwg_semantic.modeling.prepared import validate_prepared_building_base, validate_prepared
    from dwg_semantic.modeling.opening_height import recalculate as calculate_final
    parent=_read(job/'prepared-building-base.plan.json')
    recipe=parent['opening_height_recipe']
    raw=[g for g in recipe['materials']if g['id']in scope['host_material_ids']]
    candidate=measured('prepared_opening_material_replay',prepare_model,document,classification,decisions,
        _opening_replay={'materials':raw,'opening_ids':scope['opening_ids'],'opening_source_ids':scope['opening_source_ids']})
    candidate=measured('local_geometry_preparation',prepare_review_geometry,candidate)
    from dwg_semantic.geometry.rc_target_binding import rebind_targets
    rebind_targets(decisions,previous,candidate,scope)
    slabs=[g for g in previous['groups']if g['category']=='slab']
    independent,_=measured('independent_local_building_recipe_replay',assemble_building_base,
        document,classification,decisions,_scope=scope,_slab_groups=slabs)
    base,effective=merge_base(parent,candidate,document,classification,decisions,scope)
    expected,expected_effective=merge_base(parent,independent,document,classification,decisions,scope)
    if fingerprint(base)!=fingerprint(expected)or fingerprint(effective)!=fingerprint(expected_effective):
        raise WorkflowError('局部基底與實際來源的獨立組裝結果不同。')
    # Use the original prepared category/source/height/global contracts. Only
    # construction work is scoped; neither validation nor the base is trusted
    # because it carries a declared prepared/validated marker.
    checked=measured('base_validation',validate_prepared_building_base,base,document,classification,effective)
    verification_decisions=deepcopy(effective)
    decisions.clear();decisions.update(effective)
    final,fallback=calculate_final(document,classification,decisions,previous,scope,cache,rebuilt_base=candidate,job_dir=job)
    if final is None:return None,None,fallback
    final['building_replay_base']=deepcopy(base)
    verification_scope=deepcopy(scope)
    verified,fallback=measured('independent_local_height_validation',calculate_final,
        document,classification,verification_decisions,previous,verification_scope,cache,
        rebuilt_base=independent,native_probe=False,job_dir=job)
    if verified is None:return None,None,fallback
    # The independent base + independent height calculation form the original
    # prepared validator's expected building. Unchanged slabs were authenticated
    # as part of the exact parent inputs, physical decisions and actual output.
    slab_result={key:deepcopy(previous[key])for key in ('slab_audit','whole_slab_audit','annotation_binding_audit')if key in previous}
    slab_result.update(groups=deepcopy(slabs),tag_mapping=deepcopy(previous['tag_mapping']),blockers=[])
    final['base_model_digest']=fingerprint(checked)
    context=LocalValidation(document,classification,decisions,checked,slab_result,verified)
    # A failed raw assembly uses the same ordinary draft failure semantics as
    # the full prepare-base operation (which does not publish a usable base).
    if not checked['blockers']:
        final=measured('prepared_validation',validate_prepared,final,document,classification,decisions,
                       base_payload=checked,_local_validation=context)
    import hashlib
    file_sha=hashlib.sha256(compact_json_bytes(base)).hexdigest()
    final['prepared_base_binding']={'schema':'dwg-prepared-building-base-binding-v1',
        'file':'prepared-building-base.plan.json','file_sha256':file_sha,
        'validated_base_digest':fingerprint(checked),'validation':checked['prepared_base_validation']}
    scope['prepared_base'].update(independent_source_replay_performed=True,
        independently_rebuilt_component_ids=[g['id']for g in independent['groups']],
        new_base_sha256=file_sha,base_reconstructable=True,
        validation='independent_source_closure_plus_authenticated_unchanged_domains_then_original_prepared_checks')
    return final,base,None
