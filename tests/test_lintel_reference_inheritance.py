"""Reference/material roles survive real lintel construction and accounting."""
from copy import deepcopy

import pytest

from dwg_semantic.modeling import prepare_model
from dwg_semantic.source_accounting import final_source_accounting
from test_automatic_plan_recognition import rect, line


def fixture(*, coupled=False):
    left = rect('left', 'A-WALL', -2000, 0, 0, 200)
    right = rect('right', 'A-STRUCT', 1000, 0, 3000, 200)
    door = rect('door', 'OPENING', 0, 0, 1000, 200)
    reference = line('R', 'REF', (8000, 0), (10500, 0))
    def candidate(row, category, sources):
        return {'id': 'candidate-' + row['entity_id'], 'category': category,
                'source_entity_ids': sources, 'source_layer': row['layer'],
                'source_layers': [row['layer']],
                'footprint': {'outer': [[p['x'], p['y']] for p in row['vertices']], 'holes': []}}
    automatic = {'wall_materials': [candidate(left, 'architectural_wall', ['left', 'R']),
                                    candidate(right, 'structural_wall', ['right'])],
                 'columns': [], 'facade_systems': [], 'door_assemblies': []}
    if coupled:
        fp = {'outer': [[0, 0], [1000, 0], [1000, 200], [0, 200]], 'holes': []}
        automatic.update(stage='source_bound_coupled_network_reconstruction', door_assemblies=[{
            'id': 'door', 'source_entity_ids': ['door'], 'source_layer': 'OPENING',
            'clearance_footprint': fp, 'lintel_footprint': fp,
            'lintel_footprint_basis': 'measured_opposite_host_faces',
            'axis_world_mm': [[0, 100], [1000, 100]],
            'host_audit': {'status': 'opposite_jamb_faces_resolved', 'footprint': fp}}])
    decisions = {'layer_mapping': {
        'A-WALL': {'category': 'architectural_wall', 'height_mm': 3200, 'footprint_confirmed': True},
        'A-STRUCT': {'category': 'structural_wall', 'height_mm': 3200, 'footprint_confirmed': True},
        'OPENING': {'category': 'opening', 'height_mm': 2000, 'footprint_confirmed': True,
                    'lintel_primary_source_layer': 'A-STRUCT'},
        'REF': {'category': 'reference'}},
        'object_overrides': {'R': {'category': 'reference', 'reason': 'Retained 2D construction evidence'},
            'candidate-left': {'category': 'architectural_wall', 'height_mm': 3200,
                               'footprint_confirmed': True, 'primary_source_layer': 'A-WALL'}}}
    return {'entities': [left, right, door, reference]}, {'automatic_plan': automatic}, decisions


def physical(payload):
    return {g['id']: {k: g[k] for k in ('outer', 'holes', 'category', 'tag', 'base_z_mm', 'height_mm')}
            for g in payload['groups']}


@pytest.mark.parametrize('coupled', [False, True])
def test_reference_only_host_source_survives_derived_lintel_and_does_not_become_pending(coupled):
    doc, cls, decisions = fixture(coupled=coupled)
    result = prepare_model(doc, cls, decisions)
    lintel = next(g for g in result['groups'] if g.get('opening_part_role') == 'lintel')
    assert 'R' in lintel['source_entity_ids']
    account = next(r for r in result['final_source_accounting']['records'] if r['source_entity_id'] == 'R')
    assert account['status'] == 'reference', account
    assert 'R' in lintel['reference_source_entity_ids']
    assert {'left', 'right'} <= set(lintel['source_entity_ids'])
    assert not {'left', 'right'} & set(lintel['reference_source_entity_ids'])
    assert result['final_source_accounting']['all_accounted'], result['blockers']
    assert not result['blockers']
    baseline_doc, baseline_cls, baseline_decisions = deepcopy((doc, cls, decisions))
    baseline_doc['entities'] = [e for e in baseline_doc['entities'] if e['entity_id'] != 'R']
    baseline_cls['automatic_plan']['wall_materials'][0]['source_entity_ids'].remove('R')
    baseline_decisions['object_overrides'].pop('R')
    baseline = prepare_model(baseline_doc, baseline_cls, baseline_decisions)
    assert physical(result) == physical(baseline)
    assert result['opening_audit'] == baseline['opening_audit']


@pytest.mark.parametrize('roles', ['material_only', 'mixed'])
def test_actual_parent_material_role_is_not_hidden_by_raw_reference_or_another_parent(roles):
    doc, cls, decisions = fixture()
    parents_doc = deepcopy(doc)
    parents_doc['entities'] = [e for e in parents_doc['entities'] if e['entity_id'] != 'door']
    parents = prepare_model(parents_doc, cls, decisions)['groups']
    left = next(g for g in parents if g['id'] == 'candidate-left')
    right = next(g for g in parents if g['id'] == 'candidate-right')
    if roles == 'material_only':
        left['reference_source_entity_ids'] = []
    else:
        # Saved parent roles are authoritative inputs of the existing opening replay.
        # One parent uses R as 2D evidence; the other really claims it as material.
        right['source_entity_ids'].append('R')
        right['source_handles'].append('R')
    decisions['layer_mapping']['OPENING']['lintel_primary_source_layer'] = 'A-WALL'
    result = prepare_model(doc, cls, decisions,
        _opening_replay={'materials': parents, 'opening_ids': ['door'], 'opening_source_ids': ['door']})
    lintel = next(g for g in result['groups'] if g.get('opening_part_role') == 'lintel')
    assert 'R' in lintel['source_entity_ids']
    assert 'R' not in lintel.get('reference_source_entity_ids', [])
    account = final_source_accounting(doc, result, decisions, cls)
    row = next(r for r in account['records'] if r['source_entity_id'] == 'R')
    assert row['status'] == 'pending'
    assert row['geometry_validation']['uncovered_length_mm'] == 2500
    assert lintel['id'] in row['component_or_boundary_ids']
