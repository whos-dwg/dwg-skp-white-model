"""Current native accessory intersections and actual derived material stacks."""
from copy import deepcopy
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from dwg_semantic.base_assembly import assemble_building_base
from dwg_semantic.modeling import _solid_overlaps
from dwg_semantic.modeling_standard import seed_standard, apply_standard_decisions, finish_composition, enforce_standard_payload
from dwg_semantic.prepared import validate_prepared, validate_prepared_building_base
from dwg_semantic.plan_geometry import shape_of
from dwg_semantic.slab_modeling import prepare_slabs
from dwg_semantic.slab_workflow import compose_slab_payload
from dwg_semantic.whole_slabs import expand_groups
from test_automatic_plan_recognition import rect
from test_shared_opening_material import scene


def fixture():
    doc, cls, dec = scene()
    doc['intake'] = {'units': 'mm', 'source_path': 'self-authored.dwg', 'source_sha256': 'a' * 64}
    doc['entities'] += [rect('bar', 'BAR', 1000, 2500, 1150, 2550),
                        rect('domain', 'REF', -1500, -1500, 3000, 4000),
                        rect('old-hole', 'REF', 2400, 2500, 2600, 2700)]
    dec.update(source_sha256='a' * 64)
    dec['layer_mapping'].update({'REF': {'category': 'reference', 'reason': 'Source board and old opening boundaries.'},
        'BAR': {'category': 'curtain_accessory', 'base_z_mm': -200, 'height_mm': 3600, 'footprint_confirmed': True,
                'semantic_subrole': 'decorative_grille_independent',
                'component_assembly': {'schema': 'dwg-component-assembly-v1', 'id': 'generic-bars', 'name': 'Generic bars'},
                'bounded_vertical_extent': {'schema': 'dwg-bounded-source-accessory-extent-v1', 'basis': 'explicit_job_dimensions',
                    'source_entity_ids': ['bar'], 'base_z_mm': -200, 'top_z_mm': 3400, 'reason': 'This exact bounded source accessory.'}}})
    fp = lambda x0, y0, x1, y1: {'outer': [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], 'holes': []}
    dec['slabs'] = {'enabled': True, 'confirmed_scope': True, 'source_sha256': 'a' * 64,
        'floor_datum_m': 0, 'assembly_mode': 'whole_uniform_thickness',
        'derived_tag': {'tag': 'RC', 'source_layer': 'RC', 'kind': 'derived'}, 'systems': []}
    for identity, role, top in [('F', 'floor', 0), ('R', 'overhead', 3400)]:
        dec['slabs']['systems'].append({'id': identity, 'role': role, 'extent': fp(-1500, -1500, 3000, 4000),
            'source_entity_ids': ['domain'], 'default_top_z_mm': top, 'default_thickness_mm': 200, 'zones': [],
            'evidence': ['Actual source-bound board'], 'openings': [{'id': 'old-' + identity,
                'source_entity_ids': ['old-hole'], 'applies_to_system_id': identity, 'footprint': fp(2400, 2500, 2600, 2700)}]})
    dec['slabs']['source_material_intersections'] = [{'id': 'bounded-bar-contact',
        'method': 'bounded_accessory_through_intersections_v1', 'source_entity_ids': ['bar'],
        'base_z_mm': -200, 'top_z_mm': 3400, 'applies_to_system_ids': ['F', 'R'],
        'reason': 'Retain this accessory and subtract only its actual intersection from these boards.',
        'intent_reference': 'self-authored-intent/one-scope'}]
    seed_standard(dec)
    assert apply_standard_decisions(dec, cls) == []
    return doc, cls, dec


def original_slabs(doc, dec):
    original = deepcopy(dec['slabs'])
    original.pop('source_material_intersections')
    return prepare_slabs(doc, original)


def test_source_material_intersections_recompute_from_native_profile_and_keep_old_holes():
    doc, cls, dec = fixture()
    before = deepcopy((doc, dec))
    result = prepare_slabs(doc, dec['slabs'])
    assert not result['blockers'], result['blockers']
    old = {g['slab_system_id']: g for g in original_slabs(doc, dec)['groups']}
    for g in result['groups']:
        assert shape_of(g).equals(shape_of(old[g['slab_system_id']]).difference(box(1000, 2500, 1150, 2550)))
        assert shape_of(g).intersection(box(2400, 2500, 2600, 2700)).area == 0
    moved = deepcopy(doc)
    for p in next(e for e in moved['entities'] if e['entity_id'] == 'bar')['vertices']:
        p['x'] += 100
    fresh = prepare_slabs(moved, dec['slabs'])
    assert not fresh['blockers'], fresh['blockers']
    for g in fresh['groups']:
        assert shape_of(g).equals(shape_of(old[g['slab_system_id']]).difference(box(1100, 2500, 1250, 2550)))
    assert before == (doc, dec)


@pytest.mark.parametrize('projected', [False, True])
def test_complete_rc_keeps_opening_z_partitions_and_actual_material_union(projected):
    doc, cls, dec = fixture()
    if projected:
        hole = {'outer': [[-1100, -1100], [2100, -1100], [2100, 2100], [-1100, 2100]], 'holes': []}
        dec['slabs']['systems'][1]['openings'].append({'id': 'projection-air', 'source_entity_ids': ['domain'],
            'applies_to_system_id': 'R', 'footprint': hole})
        roofs = [g for g in expand_groups(prepare_slabs(doc, dec['slabs'])['groups']) if g['slab_role'] == 'overhead_slab']
        dec['wall_under_roof'].update(uncovered_policy='height_projection_regions', require_projected_coverage=True,
            height_projection_regions=[{'id': 'source-height-only', 'footprint': hole, 'cap_z_mm': 3200,
                'roof_component_ids': [g['id'] for g in roofs], 'source_entity_ids': ['domain']}])
    base, effective = assemble_building_base(doc, cls, dec)
    assert not base['blockers'], base['blockers']
    checked = validate_prepared_building_base(base, doc, cls, effective)
    assert not checked['blockers'], checked['blockers']
    composed = finish_composition(compose_slab_payload(checked, doc, cls, effective), effective)
    payload = validate_prepared(composed, doc, cls, effective, base_payload=checked)
    payload = enforce_standard_payload(doc, payload, effective, cls)
    assert not payload['blockers'], payload['blockers']
    assert not _solid_overlaps(payload['groups'])
    old_material = base['groups'] + original_slabs(doc, dec)['groups']
    a, b = expand_groups(old_material), expand_groups(payload['groups'])
    levels = sorted({z for g in a + b for z in (g['base_z_mm'], g['base_z_mm'] + g['height_mm'])})
    for lo, hi in zip(levels, levels[1:]):
        at = lambda rows: unary_union([shape_of(g) for g in rows if g['base_z_mm'] < hi and g['base_z_mm'] + g['height_mm'] > lo])
        assert at(a).equals(at(b)), (lo, hi)
    original_bar = next(g for g in base['groups'] if g['id'] == 'bar')
    assert next(g for g in payload['groups'] if g['id'] == 'bar') == original_bar
    assert payload['final_source_accounting']['all_accounted']
    assert payload['opening_audit'] == base['opening_audit']


@pytest.mark.parametrize('case', ['different_z', 'outside_xy'])
def test_no_positive_intersection_does_not_change_slab_material(case):
    doc, cls, dec = fixture()
    if case == 'different_z':
        dec['slabs']['source_material_intersections'][0].update(base_z_mm=5000, top_z_mm=6000)
    else:
        for p in next(e for e in doc['entities'] if e['entity_id'] == 'bar')['vertices']:
            p['x'] += 10000
    result = prepare_slabs(doc, dec['slabs'])
    assert not result['blockers'], result['blockers']
    fields = ('id', 'outer', 'holes', 'faces', 'base_z_mm', 'top_z_mm', 'height_mm', 'volume_mm3',
              'tag', 'source_layer', 'source_entity_ids', 'source_layers', 'sources')
    before = {g['id']: g for g in original_slabs(doc, dec)['groups']}
    assert all({k: g.get(k) for k in fields} == {k: before[g['id']].get(k) for k in fields} for g in result['groups'])


@pytest.mark.parametrize('case', ['partial_z', 'missing_source', 'curve', 'tilted', 'forged_footprint', 'wrong_source_sha'])
def test_invalid_or_partial_source_intersections_are_rejected(case):
    doc, cls, dec = fixture()
    choice = dec['slabs']['source_material_intersections'][0]
    source = next(e for e in doc['entities'] if e['entity_id'] == 'bar')
    if case == 'partial_z': choice['base_z_mm'] = -100
    elif case == 'missing_source': choice['source_entity_ids'] = ['gone']
    elif case == 'curve': source['bulges'] = [.1, 0, 0, 0]
    elif case == 'tilted': source['vertices'][0]['z'] = 50
    elif case == 'forged_footprint': choice['footprint'] = {'outer': [[0, 0], [1, 0], [1, 1]]}
    else: dec['slabs']['source_sha256'] = 'f' * 64
    assert any(r['code'] == 'slab_source_material_intersection_invalid' for r in prepare_slabs(doc, dec['slabs'])['blockers'])


def test_current_source_cuts_cannot_use_stale_or_missing_actual_accessory_material():
    doc, cls, dec = fixture()
    base, effective = assemble_building_base(doc, cls, dec)
    changed = deepcopy(doc)
    for p in next(e for e in changed['entities'] if e['entity_id'] == 'bar')['vertices']: p['x'] += 100
    result = compose_slab_payload(base, changed, cls, effective)
    assert any(r['code'] == 'slab_intersection_material_input_mismatch' for r in result['blockers'])


@pytest.mark.parametrize('case', ['missing_above', 'different_tag', 'different_material', 'z_gap', 'unknown_opening'])
def test_partition_labels_alone_do_not_exempt_a_vertical_from_roof_fitting(case):
    from dwg_semantic.vertical_extent import fixed_vertical_scope
    doc, cls, dec = fixture()
    base, _ = assemble_building_base(doc, cls, dec)
    lower = next(g for g in base['groups'] if g.get('opening_air_clip') and g['base_z_mm'] == 1900 and g['height_mm'] == 800)
    rows = deepcopy(base['groups'])
    upper = next(g for g in rows if g.get('opening_material_union'))
    if case == 'missing_above': rows.remove(upper)
    elif case == 'different_tag': upper['tag'] = 'OTHER'
    elif case == 'different_material': upper['material'] = 'OTHER'
    elif case == 'z_gap': upper['base_z_mm'] += 10
    else: next(g for g in rows if g['id'] == lower['id'])['opening_ids'] = ['not-an-actual-opening']
    verticals, _, issues = fixed_vertical_scope(rows, base['opening_audit'])
    assert not issues
    assert lower['id'] in {g['id'] for g in verticals}
