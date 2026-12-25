"""Independent physical members and reviewed, source-preserving organization."""
from copy import deepcopy
import json
import os
import ctypes as C

import pytest

from dwg_semantic.component_assembly import descriptor, container_name, container_proof, saved_parent, validate_groups
from dwg_semantic.modeling import prepare_model, write_model
from dwg_semantic.live_repair import LiveRepairError, _mesh
from dwg_semantic.model_sync import build_model_sync_plan
from test_modeling import rectangle, decisions
from test_model_sync import case, native, poly
from test_model_sync_ruby import observation
from test_local_snapshot import run_local
from shapely.geometry import Polygon


INTENT = {'schema': 'dwg-component-assembly-v1', 'id': 'screen-east', 'name': '東側格柵'}


def plan():
    # The unfilled air between these independently editable bars is intentional.
    rows = [rectangle('bar-a', width=50, depth=150),
            rectangle('bar-b', x=200, width=50, depth=150), rectangle('other', x=1000)]
    config = decisions(object_overrides={key: {'component_assembly': deepcopy(INTENT)} for key in ('bar-a', 'bar-b')})
    result = prepare_model({'entities': rows}, {}, config)
    assert not result['blockers'], result['blockers']
    return result


def assembled_case(tmp_path):
    c = case(tmp_path)
    row = c['live']['entities'][0]
    row['provenance']['component_assembly'] = deepcopy(INTENT)
    row['parent_entity_id'] = 'entity:21'
    c['live']['containers'].append({'entity_id': 'entity:21', 'parent_entity_id': c['live']['root']['entity_id'],
        'name': container_name(row['provenance']), 'component_assembly': container_proof(row['provenance']), 'locked': False})
    for item in c['live']['entities']:
        item['mesh'] = _mesh(Polygon(item['footprint']['outer']), item['base_z_mm'], item['height_mm'])
    return c


def test_initial_plan_preserves_independent_members_gaps_tags_and_sources():
    result = plan()
    bars = [g for g in result['groups'] if g['id'] in {'bar-a', 'bar-b'}]
    assert len(bars) == 2 and sum(g['area_mm2'] for g in bars) == 15000
    assert {g['tag'] for g in bars} == {'Walls'}
    assert {tuple(g['source_entity_ids']) for g in bars} == {('bar-a',), ('bar-b',)}
    assert len(validate_groups(result['groups'])) == 1
    assert 'component_assembly' not in result['groups'][-1]


@pytest.mark.parametrize('changes', [ {'id': ''}, {'id': '../scope'}, {'name': ''},
    {'schema': 'unreviewed'}, {'name': 'bad\nname'}, {'extra': True}])
def test_invalid_or_unversioned_organization_rejected(changes):
    row = deepcopy(plan()['groups'][0]); row['component_assembly'].update(changes)
    with pytest.raises(ValueError): descriptor(row)


def test_same_id_conflicting_category_or_name_and_slab_member_rejected():
    rows = plan()['groups'][:2]
    rows[1]['component_assembly']['name'] = 'another label'
    with pytest.raises(ValueError, match='conflicting'): validate_groups(rows)
    rows[0]['category'] = 'slab'
    with pytest.raises(ValueError, match='category'): descriptor(rows[0])


def test_whole_sync_preserves_actual_assembly_parent_and_unrelated_member(tmp_path):
    c = assembled_case(tmp_path)
    read = native(c, [poly('W1', 0, 4500), *c['raw']['entities'][1:]])
    p = build_model_sync_plan(c['doc'], read, c['live'])
    assert p['create'] and all(r['parent_entity_id'] == 'entity:21' for r in p['create'])
    assert all(r['provenance']['component_assembly'] == INTENT for r in p['create'])
    assert 'entity:101' in p['difference_summary']['unchanged_entity_ids']


@pytest.mark.parametrize('drift', ['missing-parent-proof', 'wrong-name', 'missing-member-intent', 'locked'])
def test_changed_organization_blocks_even_whole_noop(tmp_path, drift):
    c = assembled_case(tmp_path); parent = c['live']['containers'][-1]
    if drift == 'missing-parent-proof': parent.pop('component_assembly')
    elif drift == 'wrong-name': parent['name'] = 'renamed without review'
    elif drift == 'missing-member-intent': c['live']['entities'][0]['provenance'].pop('component_assembly')
    else: parent['locked'] = True
    with pytest.raises(LiveRepairError, match='assembly|Assembly'): build_model_sync_plan(c['doc'], native(c), c['live'])


@pytest.mark.integration
@pytest.mark.sketchup_ruby
def test_production_ruby_reads_and_updates_real_assembly_contract(tmp_path):
    c = assembled_case(tmp_path)
    observed = run_local(tmp_path, c['live'], None, mode='global')
    assert observed['accepted'], observed
    inspection = observed['inspection']
    assert any(p.get('component_assembly') for p in inspection['containers'])
    p = build_model_sync_plan(c['doc'], native(c, [poly('W1', 0, 4500), *c['raw']['entities'][1:]]), inspection)
    result = run_local(tmp_path, c['live'], None, plan=p, current_cad_model=observation(p))
    assert result['accepted'], result
    assert result['operations'] == ['start', 'commit']


@pytest.mark.integration
@pytest.mark.sketchup_ruby
@pytest.mark.parametrize('drift', [False, True])
def test_local_partial_update_preserves_assembly_and_rejects_parent_intent_drift(tmp_path, drift):
    from test_local_snapshot import case as local_case
    from dwg_semantic.live_repair import build_live_repair_plan
    doc, picked, state, query = local_case(tmp_path)
    member = state['entities'][0]
    member['provenance']['component_assembly'] = deepcopy(INTENT)
    member['parent_entity_id'] = 'entity:21'
    state['containers'].append({'entity_id':'entity:21', 'parent_entity_id':state['root']['entity_id'],
        'name':container_name(member['provenance']), 'component_assembly':container_proof(member['provenance']), 'locked':False})
    result = run_local(tmp_path, state, query)
    assert result['accepted'], result
    p = build_live_repair_plan(doc, picked, result['inspection'], action='replace_from_cad',
        live_cad_geometry=True, auto_match_position=True)
    assert all(r['parent_entity_id']=='entity:21' and r['provenance']['component_assembly']==INTENT for r in p['create'])
    if drift: state['containers'][-1]['component_assembly']['name'] = 'changed after plan'
    applied = run_local(tmp_path, state, query, plan=p)
    if drift:
        assert not applied['accepted'] and applied['operations']==[], applied
    else:
        assert applied['accepted'] and applied['operations']==['start','commit'], applied


@pytest.mark.skipif(os.environ.get('DWG_RUN_NATIVE_TESTS') != '1', reason='Native runtime opt-in')
def test_native_saved_file_retains_two_bars_in_one_assembly_and_unrelated_container(tmp_path):
    from dwg_semantic.skp_native import Native
    payload = plan(); destination = tmp_path / 'independent-bars-in-assembly.skp'
    qa = write_model(payload, destination)
    assert qa['all_pass'], qa
    with Native() as api:
        model = api.create('SUModelCreateFromFile', str(destination).encode())
        try:
            from dwg_semantic.native_revision import group_index
            _, parents, members, member_parents = group_index(api, model)
            expected = container_name(payload['groups'][0])
            assert set(members) == {'bar-a', 'bar-b', 'other'}
            assert member_parents['bar-a'] == member_parents['bar-b'] == expected
            assert member_parents['other'] == 'architectural_wall'
            proof = json.loads(api.read_metadata(api.api.SUGroupToEntity(parents[expected]), 'component_assembly'))
            assert proof == container_proof(payload['groups'][0])
        finally:
            api.call('SUModelRelease', C.byref(model))
