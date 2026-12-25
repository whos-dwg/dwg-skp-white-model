"""Source-bound opening-height closures replayed through the existing engines.

The recipe is calculation data, not authority. Only an authenticated review and
unchanged real artifacts may authorize its use through change_impact.
"""

from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256 as fingerprint
from dwg_semantic.geometry.openings.opening_height import SCHEMA, qualifies


def _merge_fit(previous, current, affected):
    """Merge independently calculated local height evidence, preserving its IDs."""
    result = deepcopy(previous)
    for name, key in (('original_groups', 'id'), ('changes', 'original_component_id')):
        rows = {row[key]:deepcopy(row) for row in previous.get(name, []) if row[key] not in affected}
        rows.update({row[key]:deepcopy(row) for row in current.get(name, [])})
        result[name] = [rows[k] for k in sorted(rows)]
    for name in ('target_component_ids', 'untouched_component_ids'):
        result[name] = sorted((set(previous.get(name, [])) - affected) | set(current.get(name, [])))
    old_result_ids={key for row in previous.get('changes',[])if row['original_component_id']in affected for key in row.get('result_component_ids',[])}
    result['height_rules'] = {k:deepcopy(v) for k,v in previous.get('height_rules', {}).items() if k not in affected|old_result_ids}
    result['height_rules'].update(deepcopy(current.get('height_rules', {})))
    roofs = {g['id']:deepcopy(g) for g in [*previous.get('roofs', []), *current.get('roofs', [])]}
    result['roofs'] = [roofs[k] for k in sorted(roofs)]
    result['all_pass'] = bool(previous.get('all_pass',True) and current.get('all_pass',not current.get('enabled')))
    result['enabled'] = bool(result['target_component_ids'])
    for name in ('trimmed_volume_mm3', 'extended_volume_mm3'):
        result[name] = sum(row.get(name, 0) for row in result['changes'])
    return result


def prepare_full_cut_targets(document,classification,decisions,previous,scope):
    """Use the same authenticated target binding before an explicit full run."""
    from dwg_semantic.geometry.geometry import prepare_model
    from dwg_semantic.geometry.material_conditioning import prepare_review_geometry
    from dwg_semantic.core.workflow_observation import measured
    from dwg_semantic.geometry.rc_target_binding import rebind_targets
    recipe=previous['opening_height_recipe']
    raw=[g for g in recipe['materials']if g['id']in scope['host_material_ids']]
    candidate=measured('full_rc_target_binding_recipe',prepare_model,document,classification,decisions,
        _opening_replay={'materials':raw,'opening_ids':scope['opening_ids'],'opening_source_ids':scope['opening_source_ids']})
    candidate=measured('full_rc_target_binding_conditioning',prepare_review_geometry,candidate)
    rebind_targets(decisions,previous,candidate,scope)


def recalculate(document, classification, decisions, previous, scope, cache, *, rebuilt_base=None, native_probe=True, job_dir=None,
                slab_result=None):
    """Replay only the certified closure, then run named global consistency checks."""
    from dwg_semantic.core.workflow_observation import measured
    from dwg_semantic.geometry.geometry import prepare_model, validate_opening_clearance
    from dwg_semantic.geometry.slabs.slab_validation import _solid_overlaps, evaluate_slab_joins, validate_slab_payload
    from dwg_semantic.geometry.material_conditioning import prepare_review_geometry
    from dwg_semantic.native.native_preflight import probe_native_geometry, probe_geometry_identity
    from dwg_semantic.modeling.slab_workflow import resolve_building_revisions
    from dwg_semantic.geometry.modeling_standard import enforce_standard_payload, finish_composition
    from dwg_semantic.geometry.fixed_standard_validation import validate_fixed_payload
    from dwg_semantic.recognition.source_evidence import symbol_disposition_audit
    recipe = previous['opening_height_recipe']
    raw = [g for g in recipe['materials'] if g['id'] in scope['host_material_ids']]
    if rebuilt_base is None:
        local = measured('opening_material_replay', prepare_model, document, classification, decisions,
            _opening_replay={'materials':raw, 'opening_ids':scope['opening_ids'],
                             'opening_source_ids':scope['opening_source_ids']})
        local = measured('local_geometry_preparation', prepare_review_geometry, local)
    else:
        local=deepcopy(rebuilt_base)
    from dwg_semantic.geometry.rc_target_binding import rebind_targets
    rebind_targets(decisions,previous,local,scope)
    slabs = [g for g in previous['groups'] if g['category'] == 'slab']if slab_result is None else slab_result['groups']
    local_decisions=deepcopy(decisions)
    cut_policy=local_decisions.get('building_slab_cuts')
    if isinstance(cut_policy,dict)and cut_policy.get('enabled')is True:
        raw_ids={g['id']for g in local['groups']}
        old_local_targets={g['id']for g in previous.get('base_component_cut_audit',{}).get('original_groups',[])
            if set(g.get('source_entity_ids',[]))&set(scope['material_source_ids'])}
        cut_policy['target_component_ids']=[key for key in cut_policy.get('target_component_ids',[])
            if key in raw_ids or key in old_local_targets or any(key.startswith(root+'-under-roof-')for root in raw_ids)]
        if not cut_policy['target_component_ids']:local_decisions.pop('building_slab_cuts',None)
    from dwg_semantic.core.review_cache import command_calculation
    opening_records = local.get('opening_audit', [])
    revision = command_calculation('opening_height_building_revisions',
        [local['groups'], slabs, local_decisions, document, opening_records],
        lambda: measured('opening_height_resolution', resolve_building_revisions, local['groups'], slabs,
                         local_decisions, document=document, opening_records=opening_records),
        cache=cache)
    if revision['blockers']:
        return None, 'local_height_resolution_failure_requires_whole_failure_semantics'
    local['groups'] = revision['groups']
    local['blockers'].extend(revision['blockers'])
    local = measured('local_geometry_preparation', prepare_review_geometry, local)
    old_ids = set(scope['invalidated_component_ids'])
    result = deepcopy(previous)
    unaffected = [g for g in previous['groups'] if g['id'] not in old_ids and(slab_result is None or g['category']!='slab')]
    result['groups'] = [*deepcopy(local['groups']), *deepcopy(unaffected),*(deepcopy(slabs)if slab_result is not None else[])]
    if slab_result is not None:
        for name in ('slab_audit','whole_slab_audit','annotation_binding_audit','slab_replay_recipe'):
            if name in slab_result:result[name]=deepcopy(slab_result[name])
            else:result.pop(name,None)
        source_tags=[r for r in result['tag_mapping']if r.get('kind')!='derived']
        result['tag_mapping']=source_tags+[deepcopy(r)for r in slab_result['tag_mapping']if r not in source_tags]
    globally_rechecked = {'opening_conflicting_solids','overlapping_solid_components','no_solid_components'}
    result['blockers'] = [row for row in local['blockers']
                          if not isinstance(row, dict) or row.get('code') not in globally_rechecked]
    opens = set(scope['opening_ids'])
    refs = {r['id']:deepcopy(r) for r in previous.get('references', []) if r['id'] not in opens}
    refs.update({r['id']:deepcopy(r) for r in local.get('references', [])})
    result['references'] = list(refs.values())
    audit = {r['id']:deepcopy(r) for r in previous.get('opening_audit', []) if r['id'] not in opens}
    audit.update({r['id']:deepcopy(r) for r in local.get('opening_audit', [])})
    result['opening_audit'] = [audit[o['id']] for o in recipe['openings'] if o['id'] in audit]
    from dwg_semantic.geometry.geometry import _nested_accessory_decision_audit
    from dwg_semantic.recognition.source_entities import _entities
    semantic, _ = measured('global_semantic_validation', _nested_accessory_decision_audit,
                           classification, decisions, _entities(document), result)
    if semantic is not None:
        result['semantic_review_audit'] = semantic
    def touched(value):
        if isinstance(value, dict):
            return any(touched(v) for v in value.values())
        if isinstance(value, list):
            return any(touched(v) for v in value)
        return isinstance(value, str) and (value in old_ids or value in scope['host_material_ids']
            or value in scope['material_source_ids'] or any(value.startswith(key + '/') for key in scope['host_material_ids']))
    for key in ('native_lattice_preparation_audit','material_manifold_partition_audit','collapsed_boolean_residual_audit'):
        if key in previous or key in local:
            result[key] = [deepcopy(row) for row in previous.get(key, []) if not touched(row)] + deepcopy(local.get(key, []))
    if 'opening_height_binding_audit' in local:
        result['opening_height_binding_audit'] = local['opening_height_binding_audit']
    if 'wall_under_roof_audit' in revision:
        from dwg_semantic.modeling.replay_base import resolve_building_replay_base
        replay_base = resolve_building_replay_base(previous, job_dir) or {}
        old_fit_inputs=[*previous.get('wall_under_roof_audit',{}).get('original_groups',[]),
            *previous.get('base_component_cut_audit',{}).get('original_groups',[]),
            *replay_base.get('groups',[]),*previous['groups']]
        affected_fit = {r['id'] for r in old_fit_inputs
                        if set(r.get('source_entity_ids', [])) & set(scope['material_source_ids'])
                        or set(r.get('opening_ids', [])) & opens}
        result['wall_under_roof_audit'] = _merge_fit(previous.get('wall_under_roof_audit', {}),
                                                    revision['wall_under_roof_audit'], affected_fit)
        result['wall_under_roof_audit']['result_component_count'] = sum(g['category'] != 'slab' for g in result['groups'])
        if slab_result is not None:
            from dwg_semantic.geometry.slabs.slab_cut_evidence import refresh_roof_snapshots
            refresh_roof_snapshots(result['wall_under_roof_audit'],slabs)
    if decisions.get('building_slab_cuts')is not None:
        from dwg_semantic.geometry.slabs.slab_cut_evidence import merge_cut_audit
        result['base_component_cut_audit']=merge_cut_audit(previous,revision,result,scope,slabs,decisions['building_slab_cuts'])
        if 'wall_under_roof_audit'in result:
            result['wall_under_roof_audit']['result_component_count']=sum(g['category']!='slab'for g in result['groups'])-sum(
                len(r['result_component_ids'])-1 for r in result['base_component_cut_audit'].get('cuts',[]))
    # These reads/checks see every actual final component. They do not generate
    # or replay unaffected material; their global scope is reported separately.
    result['overlap_audit'] = measured('global_overlap_validation', _solid_overlaps, result['groups'])
    join = measured('global_join_validation', evaluate_slab_joins, result['groups'], policy=result.get('slab_join_policy'))
    if result.get('slab_join_policy') is not None:
        result['slab_join_audit'] = join
    result['blockers'].extend(join['invalid_policy'])
    result['blockers'].extend({'code':'overlapping_solid_components', **row} for row in join['unresolved_overlaps'])
    result['blockers'].extend(measured('global_opening_clearance_validation', validate_opening_clearance,
        {**result, 'groups':[g for g in result['groups'] if g['category'] != 'slab']}))
    result['blockers'].extend(measured('global_slab_validation', validate_slab_payload, result))
    from dwg_semantic.geometry.slabs.slab_validation import validate_building_cut_payload
    result['blockers'].extend(measured('global_cut_validation',validate_building_cut_payload,result))
    result = measured('global_standard_validation', enforce_standard_payload, document, result, decisions, classification)
    result['source_symbol_dispositions'] = measured('source_symbol_accounting', symbol_disposition_audit,
                                                    classification, result, decisions)
    result['blockers'].extend(result['source_symbol_dispositions']['blockers'])
    result['blockers'].extend(measured('global_fixed_validation', validate_fixed_payload, result))
    result = finish_composition(result, decisions)
    if slab_result is not None:result['groups'].sort(key=lambda g:(g['category']=='slab',g['id']))
    # Probe only actual changed outputs; exactly unchanged certified components
    # keep their prior checks under the same authenticated kernel identity.
    by_old = {g['id']:g for g in previous['groups']}
    changed = [g for g in result['groups'] if g['id']not in by_old or probe_geometry_identity(g)!=probe_geometry_identity(by_old[g['id']])]
    metadata_only=[g['id']for g in result['groups']if g not in changed and fingerprint(g)!=fingerprint(by_old[g['id']])]
    probe_input = {'groups':changed, 'blockers':[]}
    probe = measured('native_preflight', probe_native_geometry, probe_input, cache) if native_probe else deepcopy(previous['native_preflight'])
    result['blockers'].extend(probe_input['blockers'])
    unchanged_ids = {g['id'] for g in result['groups'] if g not in changed}
    checks = {r['component_id']:r for r in previous.get('native_preflight', {}).get('checks', [])
              if r['component_id'] in unchanged_ids}
    checks.update({r['component_id']:r for r in probe.get('checks', [])})
    probe['checks'] = [checks[g['id']] for g in result['groups'] if g['id'] in checks]
    result['native_preflight'] = probe
    result['decisions_digest'] = fingerprint(decisions)
    result['counts'] = {**previous.get('counts', {}), 'solids':len(result['groups']),
                        'references':len(result['references']), 'blockers':len(result['blockers'])}
    updated_recipe = deepcopy(recipe)
    new_openings = {o['id']:o for o in local['opening_height_recipe']['openings']}
    updated_recipe['openings'] = [new_openings.get(o['id'], o) for o in recipe['openings']]
    result['opening_height_recipe'] = updated_recipe
    scope['recomputed_component_ids'] = [g['id'] for g in local['groups']]
    scope['removed_component_ids']=sorted(set(scope['invalidated_component_ids'])-{g['id']for g in result['groups']})
    scope['native_preflight_component_ids'] = [g['id'] for g in changed]
    scope['native_geometry_inheritance']={'component_ids':sorted(unchanged_ids),
        'basis':'authenticated_parent_same_kernel_and_equal_actual_native_probe_geometry_inputs',
        'metadata_only_component_ids':metadata_only,'historical_checks_preserved_without_relabelling':True}
    scope['reused_component_ids'] = [g['id'] for g in unaffected]
    scope['global_validation_reasons'] = {'overlap_and_join':'cross-closure solid intersections',
        'opening_clearance':'unchanged or newly exposed solids in the complete clearance volume',
        'source_and_standard':'complete reverse source coverage, slab boundaries and actual local soffit checks'}
    return result, None
