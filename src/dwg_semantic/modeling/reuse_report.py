"""Publish reuse assessment diagnostics."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.core.workflow_observation import stage_counts
from dwg_semantic.geometry.intent_impact import impact_matrix


def write_report(job, review, assessment, *, reused=False, cache=None, rejected=False, _publication=None):
    from collections import Counter
    from dwg_semantic.core.workflow_observation import work_items
    calculations=[*assessment.get('prior_work_items',[]),*work_items()]
    counts = dict(Counter(stage_counts()) + Counter(assessment.get('prior_stage_counts', {})))
    geometry_stages = ('building_and_slab_recipe', 'building_recipe', 'independent_building_recipe_replay',
        'base_validation', 'rc_composition', 'prepared_validation', 'geometry_preparation', 'geometry_canonicalization',
        'standard_decisions', 'standard_geometry_validation', 'rc_material_composition',
        'building_rc_resolution', 'local_roof_height_resolution', 'building_rc_contact_resolution',
        'opening_material_replay','local_geometry_preparation','opening_height_resolution',
        'prepared_opening_material_replay','independent_local_building_recipe_replay',
        'source_material_rebuild','independent_local_source_recipe','local_slab_system_construction',
        'local_slab_material_source_rebuild','independent_local_slab_replay','independent_local_slab_building_replay',
        'full_rc_target_binding_recipe','full_rc_target_binding_conditioning','full_source_rc_target_binding')
    actual = {'recognition': counts.get('recognition', 0)+counts.get('local_source_recognition',0),
              'recognition_source_entries':sum(r['stage']=='source_recognition'for r in calculations),
              'recognition_candidate_entries':sum(r['stage']=='candidate_recognition'for r in calculations),
              'material_geometry_stage_calls': sum(counts.get(name, 0) for name in geometry_stages),
              'geometry_replay': counts.get('independent_building_recipe_replay', 0) + counts.get('opening_material_replay', 0)
                                 + counts.get('prepared_opening_material_replay',0)+counts.get('independent_local_building_recipe_replay',0)
                                 + counts.get('independent_local_source_recipe',0)+counts.get('independent_local_slab_replay',0)
                                 + counts.get('independent_local_slab_building_replay',0),
              'slab_system_construction_entries':sum(r['stage']=='slab_system_generation'for r in calculations),
              'slab_shell_construction_entries':sum(r['stage']=='slab_shell_generation'for r in calculations),
              'rc_material_cut_entries':sum(r['stage']=='rc_material_cut'for r in calculations),
              'rc_global_validation_entries':sum(r['stage']=='rc_cut_validation'for r in calculations),
              'slab_dependency_metadata_rebindings':sum(r['stage']=='slab_dependency_rebinding'for r in calculations),
              'rc_target_metadata_rebindings':sum(r['stage']=='rc_target_rebinding'for r in calculations),
              'sdk_preflight': counts.get('native_preflight', 0),
              'sdk_component_probe': counts.get('sdk_component_probe', 0),
              'presentation_render': counts.get('review_presentation', 0),
              'presentation_coordinate_draw': counts.get('presentation_coordinate_draw', 0),
              'native_state_observation': 0}
    physical = ['source_recognition', 'material_domains', 'opening_boundaries', 'height_host_lintel', 'native_geometry_preflight']
    summary = {'mode': 'reuse_rejected' if rejected else ('authenticated_physical_reuse' if reused else 'full_review_fallback'),
        'change_kinds': sorted({r['kind'] for r in assessment['changes']}),
        'reasons': (['certified_physical_identities_and_actual_artifacts_match'] if reused else assessment['reasons']),
        'reused': physical if reused else [], 'invalidated': [] if reused else physical,
        'recomputed': ['presentation'] if actual['presentation_render'] else [],
        'not_performed': [k for k, v in actual.items() if v == 0], 'actual_calls': actual,
        'native_state': assessment['native_state'], 'previous_approval_transferred': False,
        'report_file': str(Path(job).resolve() / 'change-impact.json')}
    if assessment.get('authentication'):
        summary['authentication'] = assessment['authentication']
    summary['next_action'] = (
        '展示當版預覽，取得新 review SHA 的適用核定後才 build。' if reused or review.get('status') == 'ready_for_confirmation' else
        assessment.get('authentication', {}).get('next_action') or
        '先處理來源／參照、輸入或原生基底漂移，再執行 review <job> --force-full --summary；新方案仍需當版預覽核定。')
    if (Path(job) / 'model.plan.json').is_file():
        preflight = _read(Path(job) / 'model.plan.json').get('native_preflight', {})
        summary['native_preflight_evidence'] = {key: preflight.get(key) for key in ('status', 'available')}
    if not reused:
        summary['recomputed'] += [key for key in ('recognition', 'material_geometry_stage_calls', 'geometry_replay',
                                                'sdk_preflight', 'sdk_component_probe') if actual[key]]
    report = {**assessment, 'summary': summary, 'stage_counts': counts,
              'cache_computations': cache.report() if cache else None,
              'counter_scope': 'actual_measured_function_entries_nested_stages_not_unique_geometries',
              'matrix_contract': impact_matrix(), 'new_review_requires_confirmation': True}
    report['component_calculations'] = calculations
    summary['component_calculation_counts'] = {stage:sum(r['stage'] == stage for r in report['component_calculations'])
                                              for stage in sorted({r['stage'] for r in report['component_calculations']})}
    if assessment.get('reuse_scope') == 'opening_height' and reused:
        scope = assessment['opening_height']
        summary.update(mode='local_opening_height',
            reasons=[scope['reason']], reused=['source_recognition', *scope['reused_component_ids']],
            invalidated=scope['invalidated_component_ids'], recomputed=scope['recomputed_component_ids'],
            opening_height={key:scope[key] for key in ('target_opening_id','opening_ids','host_material_ids',
                'lintel_component_ids','recomputed_component_ids','native_preflight_component_ids','global_validation_reasons')})
        if 'prepared_base'in scope:summary['opening_height']['prepared_base']=scope['prepared_base']
        for key in ('rc_cut_replay','native_geometry_inheritance','removed_component_ids'):
            if key in scope:summary['opening_height'][key]=deepcopy(scope[key])
    if assessment.get('reuse_scope') == 'source_junction' and reused:
        scope=assessment['source_revision']
        summary.update(mode='local_source_junction',reasons=['authenticated_old_and_fresh_new_source_closure'],
            invalidated=scope['invalidated_component_ids'],recomputed=scope['recomputed_component_ids'],
            reused=scope['reused_component_ids'],source_revision=deepcopy(scope))
    if assessment.get('reuse_scope')=='slab_change'and reused:
        scope=assessment['slab_change']
        summary.update(mode='local_slab_change',reasons=[scope['reason']],
            invalidated=scope['invalidated_component_ids'],recomputed=scope['recomputed_component_ids'],
            reused=scope['reused_component_ids'],slab_change=deepcopy(scope))
    if reused:
        report['calculation_provenance'] = {
            'certified_review_sha256': assessment['previous_review_sha256'],
            'calculation_audit_input_digests': 'preserved_as_historical_not_recomputed_or_relabelled',
            'current_trace_binding': 'decisions_digest_decision_context_and_new_review',
            'native_state_validated': False}
    if _publication is None:
        _write(Path(job) / 'change-impact.json', report)
    else:
        _publication.json('change-impact.json', report)
    review['change_impact'] = summary
    review['approval_granted'] = False
    return summary
