"""Reviewed pair ownership through the solid planner, accounting and sync domains."""
from copy import deepcopy

import pytest
from shapely.geometry import Polygon

from dwg_semantic.modeling import prepare_model
from dwg_semantic.model_sync import _families, _desired
from dwg_semantic.source_accounting import final_source_accounting
from dwg_semantic.wall_under_roof import resolve_walls_under_roof
from test_material_partition import fixture
from test_wall_under_roof import wall, roof, rectangle, projection, config


PRIMARY = ('source_entity_ids', 'source_handles', 'source_layers', 'source_provenance',
           'reference_source_entity_ids')


def reviewed_pair(cfg):
    cfg['material_partition']['preserve_owner_source_bindings'] = [{
        'owner_component_id': 'candidate-column', 'candidate_id': 'candidate-wall',
        'reason': 'Only subtract the new wall; retain the existing column source bindings.'}]


def prepared():
    doc, cls, cfg = fixture()
    reviewed_pair(cfg)
    payload = prepare_model(doc, cls, cfg)
    return doc, cls, cfg, payload


def test_selected_owner_keeps_primary_sources_geometry_tag_and_true_covered_edges():
    doc, cls, cfg = fixture()
    unpartitioned = deepcopy(cfg)
    unpartitioned.pop('material_partition')
    original = next(g for g in prepare_model(doc, cls, unpartitioned)['groups'] if g['category'] == 'column')
    reviewed_pair(cfg)
    payload = prepare_model(doc, cls, cfg)
    column = next(g for g in payload['groups'] if g['category'] == 'column')
    assert {k: column.get(k) for k in PRIMARY} == {k: original.get(k) for k in PRIMARY}
    for key in ('outer', 'holes', 'tag', 'source_layer', 'category', 'base_z_mm', 'height_mm'):
        assert column[key] == original[key]
    assert not payload['blockers'], payload['blockers']
    assert payload['final_source_accounting']['all_accounted']
    relation = column['partition_source_coverage'][0]
    assert relation['source_entity_ids'] == ['wall']
    assert relation['source_candidate_id'] == 'candidate-wall'
    assert sum(Polygon(p['outer'], p['holes']).area for p in relation['overlap_footprints']) == 40000
    assert payload['source_material_partition_audit']['union_symmetric_difference_mm2'] == 0


def test_omitted_policy_and_unselected_legacy_pairs_keep_the_existing_merge():
    from test_automatic_plan_recognition import rect
    doc, cls, cfg = fixture()
    for key, category, layer, shape in [
        ('wall-two', 'architectural_wall', 'A-WALL', (10000, 0, 13000, 200)),
        ('column-two', 'column', 'A-COLUMN', (11400, -100, 11600, 300))]:
        source = rect(key, layer, *shape)
        doc['entities'].append(source)
        cls['automatic_plan']['columns' if category == 'column' else 'wall_materials'].append({
            'id': 'candidate-' + key, 'category': category, 'source_entity_ids': [key],
            'source_layer': layer, 'source_layers': [layer],
            'footprint': {'outer': [[p['x'], p['y']] for p in source['vertices']], 'holes': []}})
    baseline = prepare_model(doc, cls, cfg)
    assert set(next(g for g in baseline['groups'] if g['id'] == 'candidate-column')['source_entity_ids']) == {'column', 'wall'}
    reviewed_pair(cfg)
    result = prepare_model(doc, cls, cfg)
    old = {g['id']: g for g in baseline['groups'] if any(s.endswith('-two') for s in g['source_entity_ids'])}
    actual = {g['id']: g for g in result['groups'] if any(s.endswith('-two') for s in g['source_entity_ids'])}
    assert actual == old
    assert not result['blockers']


def test_fully_subtracted_source_keeps_independent_verified_material_coverage():
    doc, cls, cfg = fixture()
    candidate = cls['automatic_plan']['wall_materials'][0]
    candidate['footprint'] = {'outer': [[1420, 0], [1580, 0], [1580, 200], [1420, 200]], 'holes': []}
    doc['entities'][0]['vertices'] = [{'x': x, 'y': y, 'z': 0} for x, y in candidate['footprint']['outer']]
    reviewed_pair(cfg)
    result = prepare_model(doc, cls, cfg)
    assert len(result['groups']) == 1
    assert result['groups'][0]['source_entity_ids'] == ['column']
    assert result['final_source_accounting']['all_accounted'], result['blockers']
    wall_row = next(r for r in result['final_source_accounting']['records'] if r['source_entity_id'] == 'wall')
    assert wall_row['component_or_boundary_ids'] == ['candidate-column']
    assert wall_row['geometry_validation']['uncovered_length_mm'] == 0


@pytest.mark.parametrize('tamper', ['hole', 'unrelated_source'])
def test_holes_and_unrelated_sources_cannot_be_claimed_as_partition_coverage(tamper):
    from test_automatic_plan_recognition import line
    doc, cls, cfg, payload = prepared()
    assert not payload['blockers']
    column = next(g for g in payload['groups'] if g['category'] == 'column')
    if tamper == 'hole':
        column['holes'].append([[1410, 20], [1590, 20], [1590, 180], [1410, 180]])
    else:
        doc['entities'].append(line('unrelated', 'A-WALL', (9000, 0), (9000, 200)))
        column['partition_source_coverage'][0]['source_entity_ids'].append('unrelated')
    audit = final_source_accounting(doc, payload, cfg, cls)
    assert not audit['all_accounted']
    assert any(r['code'] == 'invalid_partition_source_coverage' for r in audit['invalid_declarations'])
    if tamper == 'unrelated_source':
        cfg['material_partition']['preserve_owner_source_bindings'][0]['candidate_id'] = 'unrelated'
        refused = prepare_model(doc, cls, cfg)
        assert any(r['code'] == 'source_material_partition_invalid' for r in refused['blockers'])


def test_live_sync_family_consumes_the_separate_dependency_without_relabelling_sources():
    from dwg_semantic.live_repair import build_live_repair_plan, LiveRepairError
    from test_live_repair import document, selection, snapshot as live_snapshot, live_entity
    doc, cls, cfg, payload = prepared()
    column = next(g for g in payload['groups'] if g['category'] == 'column')
    assert column['source_entity_ids'] == ['column']
    donor = next(g for g in payload['groups'] if g['category'] == 'architectural_wall')
    for proof in [column, donor]:
        actual = live_entity(selected=True)
        actual['provenance'].update({key: deepcopy(proof[key]) for key in
            ('partition_source_coverage', 'material_partition_evidence') if key in proof})
        with pytest.raises(LiveRepairError, match='完整來源綁定重審'):
            build_live_repair_plan(document(exact_door=True), selection(), live_snapshot([actual], selection=['entity:101']),
                                   action='replace_from_cad')
    snapshot = {'entities': [{'provenance': g, 'group_id': g['id'], 'category': g['category']}
                             for g in payload['groups']]}
    index = {e['entity_id']: e for e in doc['entities']}
    families = _families(snapshot, index, index)
    assert len(families) == 1
    assert families[0][1] == {'column', 'wall'}
    assert {m['group_id'] for m in families[0][0]} == {g['id'] for g in payload['groups']}
    with pytest.raises(LiveRepairError, match='完整來源綁定重審'):
        _desired(families[0][0], families[0][1], index, index, snapshot, doc, None, 'synthetic-observation')
    assert column['source_entity_ids'] == ['column']


def test_add_missing_unrelated_source_does_not_modify_a_partitioned_stale_selection():
    from dwg_semantic.live_repair import build_live_repair_plan
    from test_live_repair import document, selection, snapshot, live_entity
    _, _, _, payload = prepared()
    column = next(g for g in payload['groups'] if g['category'] == 'column')
    old = live_entity('unrelated-old', source_handle='OTHER', selected=True,
                      outer=[[10000, 0], [14000, 0], [14000, 200], [10000, 200]])
    old['provenance']['partition_source_coverage'] = deepcopy(column['partition_source_coverage'])
    live = snapshot([old], selection=['entity:101'])
    before = deepcopy(live)
    plan = build_live_repair_plan(document(exact_door=True), selection(), live, action='add_missing',
                                  category='architectural_wall', height_mm=3200)
    assert plan['targets'] == []
    assert len(plan['create']) == 1
    assert plan['create'][0]['group_id'] != old['group_id']
    assert live == before


def projected_case(epsilon=1e-7):
    actual = {'outer': [[0, 0], [1000, 100 + epsilon], [0, 100]], 'holes': []}
    material = wall(shape=actual)
    rc = roof(shape=rectangle(x=-5000))
    recipe = config(uncovered_policy='height_projection_regions', require_projected_coverage=True,
                    height_projection_regions=[projection(footprint=rectangle())])
    return material, rc, recipe


def test_actual_post_partition_projection_resolves_a_subprecision_diagnostic_without_a_core_change():
    material, rc, recipe = projected_case()
    original = deepcopy(material)
    before = resolve_walls_under_roof([material], [rc], recipe)
    assert any(b['code'] == 'wall_under_roof_projected_coverage_incomplete' for b in before['blockers'])
    recipe['height_projection_regions'][0]['footprint'] = {k: deepcopy(material[k]) for k in ('outer', 'holes')}
    after = resolve_walls_under_roof([material], [rc], recipe)
    assert not after['blockers'], after['blockers']
    assert Polygon(after['groups'][0]['outer']).equals(Polygon(material['outer']))
    assert material == original


def test_real_gap_resolvable_small_material_and_roof_binding_guards_remain():
    material, rc, recipe = projected_case(.02)
    missing = resolve_walls_under_roof([material], [rc], recipe)
    assert any(b['code'] == 'wall_under_roof_projected_coverage_incomplete' for b in missing['blockers'])
    tiny = wall(shape=rectangle(width=.02))
    recipe['height_projection_regions'][0]['footprint'] = deepcopy({k: tiny[k] for k in ('outer', 'holes')})
    kept = resolve_walls_under_roof([tiny], [rc], recipe)
    assert not kept['blockers']
    assert sum(Polygon(g['outer']).area for g in kept['groups']) == 2
    recipe['height_projection_regions'][0]['source_entity_ids'] = ['not-the-roof-source']
    invalid = resolve_walls_under_roof([tiny], [rc], recipe)
    assert any(b['code'] == 'wall_under_roof_projection_invalid' for b in invalid['blockers'])
