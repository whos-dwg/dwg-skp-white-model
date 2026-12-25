"""Classify decision edits without recomputing geometry."""
from __future__ import annotations


from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.primitives import json_sha256 as fingerprint


def _row(reason, *actions, fallback=None):
    return {'reason': reason, 'domains': dict(zip(DOMAINS, actions)), 'fallback': fallback}


def impact_matrix():
    return {'schema': SCHEMA, 'domains': list(DOMAINS), 'changes': deepcopy(IMPACT_MATRIX),
            'local_physical_paths_implemented': True,
            'implemented_local_paths':['opening_height','source_junction','slab_change'],
            'stage4_acceptance':'pending_new_independent_L3_L4_and_controller_acceptance',
            'native_state_authority': 'fresh_observation_required_never_cache_or_recipe'}


def _targets(binding):
    if not isinstance(binding, dict):
        return []
    targets = binding.get('applies_to_system_ids')
    if targets is None and binding.get('applies_to_system_id') is not None:
        targets = [binding['applies_to_system_id']]
    return targets if isinstance(targets, list) and targets and all(isinstance(x, str) and x for x in targets) else []


def decision_projection(decisions):
    """Do not recursively strip strings, reasons, evidence or unknown fields."""
    result = deepcopy(decisions)
    trace = []
    if isinstance(result.get('notes'), str):
        trace.append({'path': ['notes'], 'value': result.pop('notes')})
    slabs = result.get('slabs', {})
    if isinstance(result.get('modeling_standard'), dict) and isinstance(slabs, dict) and slabs.get('enabled'):
        bindings = slabs.get('stair_opening_bindings', {})
        if not isinstance(bindings, dict):
            return result, trace
        safe = {}
        for identity, binding in bindings.items():
            reason = binding.get('reason') if isinstance(binding, dict) else None
            if _targets(binding) and isinstance(reason, str) and reason.strip():
                safe[identity] = binding.pop('reason')
                trace.append({'path': ['slabs', 'stair_opening_bindings', identity, 'reason'], 'value': reason})
        for index, system in enumerate(slabs.get('systems', [])):
            for offset, opening in enumerate(system.get('openings', [])):
                evidence = opening.get('evidence', {})
                candidate = evidence.get('source_candidate_id')
                if (candidate in safe and evidence.get('method') == 'fixed_standard_entire_source_bound_stair_enclosure'
                    and evidence.get('includes_landings') is True
                    and opening.get('id') == 'standard-stair:' + str(system.get('id')) + ':' + candidate
                    and opening.get('applies_to_system_id') == system.get('id')
                    and system.get('id') in _targets(bindings[candidate])
                    and isinstance(evidence.get('slab_owner_binding_reason'), str)
                    and evidence['slab_owner_binding_reason'].strip()):
                    trace.append({'path': ['slabs', 'systems', index, 'openings', offset, 'evidence',
                                           'slab_owner_binding_reason'],
                                  'value': evidence.pop('slab_owner_binding_reason')})
    return result, trace


def refresh_explanations(decisions):
    """Refresh only generated trace strings; no shape/intersection/recognition."""
    result = deepcopy(decisions)
    _, trace = decision_projection(result)
    safe_paths = {tuple(row['path']) for row in trace}
    slabs = result.get('slabs', {})
    for index, system in enumerate(slabs.get('systems', [])):
        for offset, opening in enumerate(system.get('openings', [])):
            path = ('slabs', 'systems', index, 'openings', offset, 'evidence', 'slab_owner_binding_reason')
            if path in safe_paths:
                evidence = opening['evidence']
                evidence['slab_owner_binding_reason'] = slabs['stair_opening_bindings'][evidence['source_candidate_id']]['reason']
    return result


def _classify_path(path, decisions=None):
    words = '.'.join(map(str, path))
    if any(term in words for term in ('precision', 'tolerance', 'generator')):
        return 'rules_precision_generator'
    if len(path) >= 2 and path[0] in ('layer_mapping', 'object_overrides'):
        config = (decisions or {}).get(path[0], {}).get(path[1], {})
        if config.get('category') == 'opening' or config.get('opening_type') in ('door', 'window', 'opening'):
            return 'opening_height'
    if path and path[0] in ('slabs', 'wall_under_roof'):
        return 'slab_physical'
    if any(term in words for term in ('endpoint', 'junction', 'source_network', 'alignment')):
        return 'wall_junction'
    if any(term in words for term in ('opening', 'sill', 'lintel', 'window', 'door')):
        return 'opening_height'
    if any(term in words for term in ('unit', 'source_sha', 'coordinate')):
        return 'source_units'
    return 'unclassified_physical'


def patch_impact(job, before, after, changes):
    """Pre-execution explanation only; never grants old base/review eligibility."""
    from dwg_semantic.geometry.assembly_contract import DERIVED_FIELDS
    def clean(value):
        return {k:v for k,v in value.items() if k not in DERIVED_FIELDS}
    changed = [r for r in changes if r.get('changed')]
    physical_before, _ = decision_projection(before)
    physical_after, _ = decision_projection(after)
    recipe_changed = fingerprint(clean(before)) != fingerprint(clean(after))
    base = Path(job) / 'prepared-building-base.plan.json'
    rows = [{'path':r['path'], 'kind':_classify_path(r['path'], after),
             'impact':deepcopy(IMPACT_MATRIX[_classify_path(r['path'], after)])} for r in changed]
    return {'schema':SCHEMA, 'assessment':'patch_preview_not_qualification', 'changes':rows,
            'physical_projection_changed':physical_before != physical_after,
            'prepared_base':{'present':base.is_file(),
                'state':'invalidated_by_recipe_input_change' if recipe_changed else 'unchanged_candidate_requires_original_guards',
                'reason':'independent assembly recipe binds all nonderived decisions' if recipe_changed else 'no nonderived decision changed',
                'reuse_authorized':False},
            'required_next_steps':['complete decisions', 'prepare-base in new revision when base invalidated',
                'full review and required independent replay', 'current preview confirmation'],
            'approval_transferred':False, 'geometry_recomputed':False, 'native_validation_performed':False}


SCHEMA = 'dwg-change-impact-v1'

DOMAINS = ('source_recognition', 'material_domains', 'opening_boundaries',
           'height_host_lintel', 'presentation_approval', 'native_observation')

IMPACT_MATRIX = {
    'explanation': _row('Exact allowlisted explanation; all physical identities must match',
        'reuse', 'reuse', 'reuse', 'reuse', 'rebind_new_confirmation', 'fresh_if_live_state_is_requested'),
    'preview': _row('Typed display strings or visual attachments; structured evidence stays bound',
        'reuse', 'reuse', 'reuse', 'reuse', 'render_or_rebind_new_confirmation', 'fresh_if_live_state_is_requested'),
    'opening_height': _row('Opening, host, lintel and vertical constraints depend on the edited height',
        'check_source_dependencies', 'invalidate_hosts', 'invalidate_related_openings',
        'invalidate_opening_host_lintel', 'rebuild_new_confirmation', 'probe_changed_geometry_and_fresh_live_state',
        fallback='full_review_when_certified_single_opening_height_closure_is_not_available'),
    'wall_junction': _row('Endpoint/junction changes affect adjacent material domains and openings',
        'invalidate_related_recognition', 'invalidate_neighbors', 'invalidate_related_openings',
        'invalidate_neighbors', 'rebuild_new_confirmation', 'probe_changed_geometry_and_fresh_live_state',
        fallback='full_review_when_authenticated_old_new_source_closure_is_not_available'),
    'slab_physical': _row('Slab boundary/Z/owner/source affect walls, columns, curtains, cuts and height projections',
        'invalidate_related_recognition', 'invalidate_slab_and_verticals', 'invalidate_cuts',
        'invalidate_height_projections', 'rebuild_new_confirmation', 'probe_changed_geometry_and_fresh_live_state',
        fallback='full_review_when_authenticated_slab_and_building_source_closure_is_not_available'),
    'source_units': _row('Source content, dependency, units or coordinates changed',
        'invalidate', 'invalidate', 'invalidate', 'invalidate', 'rebuild_new_confirmation',
        'fresh_CAD_and_SKP_observation', fallback='fresh_extraction_then_qualified_source_revision_or_full_review'),
    'rules_precision_generator': _row('Rules, physical decisions, precision, runtime or dependencies differ',
        'invalidate_dependent_recognition', 'invalidate', 'invalidate', 'invalidate',
        'rebuild_new_confirmation', 'probe_new_kernel_and_fresh_live_state', fallback='full_review'),
    'native_state': _row('A recipe, cache or prior snapshot cannot authenticate current native state/deletions',
        'fresh_CAD_observation', 'compare_fresh_snapshot', 'compare_fresh_snapshot',
        'compare_fresh_snapshot', 'new_confirmation_if_changed', 'required_fresh_CAD_and_SKP_observation',
        fallback='existing_sync_observation_drift_and_deletion_guards'),
    'unclassified_physical': _row('Unproved or unknown field is conservatively physical',
        'check_or_recompute', 'invalidate', 'invalidate', 'invalidate', 'rebuild_new_confirmation',
        'probe_and_fresh_live_state', fallback='full_review'),
}

PHYSICAL_FILES = frozenset((
    'document.json', 'classification.json', 'decisions.json', 'rules.json', 'rules.base.json',
    'rules-binding.json', 'source-profile.json', 'job.json', 'source-composites.json',
    'prepared-plan.json', 'prepared-building-base.plan.json', 'prepared-building-base.validated.json',
    'base-model.plan.json', 'base-origin.json',
    'opening-base-model.plan.json', 'opening-base-origin.json', 'opening-selection.json', 'model.plan.json',
    'layers.json','source-revision.json',
))

VISUAL_SUFFIXES = frozenset(('.html', '.htm', '.svg', '.png', '.jpg', '.jpeg', '.webp', '.pdf', '.css', '.md', '.txt'))
