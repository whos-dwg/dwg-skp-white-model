"""Capture pre-cut geometry and source evidence for openings."""
from __future__ import annotations

import math

from copy import deepcopy


SCHEMA = 'dwg-opening-height-replay-v1'


def capture_recipe(materials, pending, classification):
    if not pending and not materials:
        return None
    from shapely.geometry import Polygon
    categories = {'architectural_wall', 'structural_wall', 'curtain'}
    if classification.get('automatic_plan', {}).get('stage') == 'source_bound_coupled_network_reconstruction':
        categories.add('column')
    shapes = {row['id']: Polygon(row['outer'], row.get('holes', [])) for row in materials}
    openings = []
    for shape, row in pending:
        requested = set(row['config'].get('host_ids') or [])
        neighbors = [g['id'] for g in materials if shapes[g['id']].distance(shape) <= .6]
        hosts = [g['id'] for g in materials if g['id'] in neighbors and g['category'] in categories
                 and (not requested or requested & {g['id'], *g.get('host_lineage_ids',[]), *g.get('source_entity_ids', []), *g.get('source_handles', [])})]
        openings.append({'id':row['id'], 'source_entity_ids':list(row['source_entity_ids']),
            'source_handles':list(row.get('source_handles', [])), 'source_layer':row['source_layer'],
            'host_material_ids':hosts, 'neighbor_material_ids':neighbors,
            'base_z_mm':row['base_z_mm'], 'height_mm':row['height_mm'],
            'uses_default_height':row['config'].get('height_mm') is None})
    return {'schema':SCHEMA,'materials':sorted(deepcopy(materials),key=lambda r:r['id']),'openings':sorted(openings,key=lambda r:r['id']),
            'dependency_basis':'actual_pre_cut_material_XY_and_exact_source_candidate_host_links_without_Z_pruning'}


_MISSING = object()


def _differences(old, new, path=()):
    if old is _MISSING and isinstance(new, dict) and new:
        old = {}
    if new is _MISSING and isinstance(old, dict) and old:
        new = {}
    if isinstance(old, dict) and isinstance(new, dict):
        return [p for key in sorted(set(old) | set(new))
                for p in _differences(old.get(key, _MISSING), new.get(key, _MISSING), (*path, key))]
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        return [p for i, (a, b) in enumerate(zip(old, new)) for p in _differences(a, b, (*path, i))]
    return [] if old == new else [list(path)]


def qualifies(binding, decisions, payload, files, *, prepared_base=None):
    """Prove exactly one opening's vertical input changed; never strip unknowns."""
    from dwg_semantic.geometry.intent_impact import decision_projection
    recipe = payload.get('opening_height_recipe')
    def no(reason):
        return {'eligible':False, 'reason':reason}
    if not isinstance(recipe, dict) or recipe.get('schema') != SCHEMA:
        return no('certified_pre_cut_opening_recipe_required')
    if any(name in files for name in ('prepared-plan.json','base-model.plan.json','opening-base-model.plan.json')):
        return no('prepared_or_parent_snapshot_requires_existing_full_review_protection')
    generated = 'prepared-building-base.plan.json' in files
    if generated:
        from dwg_semantic.geometry.assembly_contract import RECIPE_SCHEMA
        link=payload.get('prepared_base_binding',{})
        if (not isinstance(prepared_base,dict) or prepared_base.get('assembly_recipe',{}).get('schema')!=RECIPE_SCHEMA
            or link.get('file')!='prepared-building-base.plan.json'
            or link.get('file_sha256')!=files['prepared-building-base.plan.json']
            or link.get('validation',{}).get('blocker_count')!=0
            or not prepared_base.get('opening_height_recipe')):
            return no('certified_generated_prepared_base_and_independent_recipe_evidence_required')
    if decisions.get('opening_patches') or decisions.get('opening_selection_reviews'):
        return no('selection_opening_append_contract_requires_full_review')
    from dwg_semantic.geometry.slabs.slab_cut_evidence import cut_replay_evidence
    cut_replay,cut_reason=cut_replay_evidence(payload,decisions)
    if cut_reason:return no(cut_reason)
    old = binding.get('decision_snapshot')
    if not isinstance(old, dict):
        return no('certified_physical_decision_snapshot_required')
    new, trace = decision_projection(decisions)
    if trace != binding['trace']:
        return no('mixed_trace_and_opening_height_changes_require_full_review')
    differences = _differences(old, new)
    targets = set()
    for path in differences:
        choices = []
        if len(path) == 3 and path[0] == 'object_overrides' and path[2] in ('height_mm', 'base_z_mm'):
            choices = [o['id'] for o in recipe['openings'] if path[1] in
                       {o['id'], *o['source_entity_ids'], *o['source_handles']}]
        elif path == ['opening_height_mm']:
            choices = [o['id'] for o in recipe['openings'] if o['uses_default_height']]
        elif (len(path) == 4 and path[:2] == ['opening_annotation_bindings', 'bindings']
              and isinstance(path[2], int) and path[3] == 'reference_z_mm'):
            choices = new['opening_annotation_bindings']['bindings'][path[2]].get('target_ids', [])
        else:
            return no('change_is_not_a_single_source_bound_opening_vertical_input')
        if len(choices) != 1:
            return no('height_input_target_is_missing_or_shared_by_multiple_openings')
        value = new
        try:
            for part in path:
                value = value[part]
        except (KeyError, IndexError, TypeError):
            return no('removed_opening_height_input_requires_full_review')
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or path[-1] in ('height_mm','opening_height_mm') and value <= 0):
            return no('opening_height_input_invalid_basic_preflight_required')
        targets.update(choices)
    if len(targets) != 1:
        return no('exactly_one_opening_height_target_required')
    target = next(iter(targets))
    by_opening = {o['id']:o for o in recipe['openings']}
    if target not in by_opening or not by_opening[target]['host_material_ids']:
        return no('opening_has_no_certified_source_host_dependencies')
    materials = {g['id']:g for g in recipe['materials']}
    selected_openings, selected_materials = {target}, set()
    while True:
        before = (len(selected_openings), len(selected_materials))
        selected_materials.update(m for o in selected_openings for m in by_opening[o]['neighbor_material_ids'])
        source_ids = {s for m in selected_materials for s in materials[m]['source_entity_ids']}
        selected_materials.update(m for m, row in materials.items() if source_ids & set(row['source_entity_ids']))
        selected_openings.update(o['id'] for o in by_opening.values()
                                 if selected_materials & set(o['neighbor_material_ids']))
        if before == (len(selected_openings), len(selected_materials)):
            break
    if not selected_materials or len(selected_materials) == len(materials):
        return no('no_material_outside_dependency_closure_local_savings_not_proven')
    source_ids = sorted({s for m in selected_materials for s in materials[m]['source_entity_ids']})
    opening_sources = sorted({s for o in selected_openings for s in by_opening[o]['source_entity_ids']})
    def affected(group):
        return bool(set(group.get('source_entity_ids', [])) & set(source_ids) or
                    set(group.get('opening_ids', [])) & selected_openings)
    old_affected = [g for g in payload['groups'] if g['category'] != 'slab' and affected(g)]
    result={'eligible':True, 'reason':'one_opening_vertical_change_with_certified_complete_XY_source_closure',
        'target_opening_id':target, 'changed_paths':differences, 'opening_ids':sorted(selected_openings),
        'host_material_ids':sorted(selected_materials), 'material_source_ids':source_ids,
        'opening_source_ids':opening_sources, 'invalidated_component_ids':[g['id'] for g in old_affected],
        'lintel_component_ids':[g['id'] for g in old_affected if g.get('opening_part_role') == 'lintel'],
        'reused_component_ids':[g['id'] for g in payload['groups'] if g not in old_affected],
        'closure_edges':[deepcopy(by_opening[o]) for o in sorted(selected_openings)]}
    if generated:
        result['prepared_base']={'file':'prepared-building-base.plan.json','prior_file_sha256':files['prepared-building-base.plan.json'],
                                'independent_source_replay_required':True}
    if cut_replay is not None:result['rc_cut_replay']=cut_replay
    return result
