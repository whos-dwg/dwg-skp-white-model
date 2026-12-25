"""Three bounded regressions for native local's intentionally empty references.

The initial contracts come from prepare-base, RPC/CAD are substitutes, and the
local producer omits both references and distant material just as native does.
No app, real approval, apply, new model, or successful evidence injection.
"""
from copy import deepcopy
from unittest.mock import patch

import pytest
from shapely.geometry import Polygon,box

from dwg_semantic.base_assembly import assemble_building_base
from dwg_semantic.plan_recognition import recognize_plan
from dwg_semantic.shared_geometry_contract import validate_closed_opening_clearances
from dwg_semantic.model_sync import _recipe
from dwg_semantic.workflow_io import _write
from test_closed_opening_source_contract import fixture,changed,selection,whole,occupancy,after_rows
from test_common_arrangement_sync import selected_native
from test_source_construction_partial import plan_cli


def local_without_references(c,observed,out,capsys):
    produced=[]
    def producer(case,query,**kwargs):
        state=deepcopy(case['state'])
        state['entities']=[r for r in state['entities']if r['provenance'].get('source_planar_contract')]
        state['references']=[]
        points=[p for r in state['entities']for p in r['footprint']['outer']]
        q=query['bounds_xy_mm'];points += [[q[0],q[1]],[q[2],q[3]]]
        state['local_read']={'schema':'dwg-skp-local-read-v1','query':deepcopy(query),
            'bounds_xy_mm':[min(p[0]for p in points),min(p[1]for p in points),max(p[0]for p in points),max(p[1]for p in points)],
            'inventory_sha256':'a'*64,'entity_ids':sorted(r['entity_id']for r in state['entities']),
            'protected_entity_ids':sorted(r['entity_id']for r in state.get('protected_entities',[]))}
        state['read_stats']={'geometry_scope':'local','inventory_mode':'fresh_hierarchy_bounds_and_revisions',
            'geometry_groups':len(state['entities'])+len(state.get('protected_entities',[])),
            'reference_groups':len(case['state']['references']),'local_entities':len(state['entities'])}
        produced.append(deepcopy(state));return state
    with patch('test_source_construction_partial.partial_state',side_effect=producer):
        result=plan_cli(c,observed,out,capsys)
    assert produced and all(s['references']==[] for s in produced)
    _write(out.with_suffix('.producer.json'),produced[0])
    return result


def assert_equivalent(c,doc,plan,out,capsys):
    code,message,full_plan=whole(c,doc,out,capsys);assert code==0,message
    full,_=assemble_building_base(doc,{'automatic_plan':recognize_plan(doc,c['rules'])},c['decisions'])
    assert not full['blockers'],full['blockers']
    rows=after_rows(c,plan);others=after_rows(c,full_plan)
    levels=sorted({z for g in rows+others+full['groups']for z in (g['base_z_mm'],g['base_z_mm']+g['height_mm'])})
    volume=0
    for a,b in zip(levels,levels[1:]):
        sample=(a+b)/2;material=occupancy(rows,sample)
        assert material.symmetric_difference(occupancy(others,sample)).area<1e-6
        assert material.symmetric_difference(occupancy(full['groups'],sample)).area<1e-6
        volume+=material.area*(b-a)
    assert volume==pytest.approx(sum(Polygon(g['outer'],g.get('holes',[])).area*g['height_mm']for g in full['groups']))
    assert all(r['parent_entity_id']=='entity:20'and r['tag']=='A-WALL'and r['provenance']['component_assembly']['id']=='test-wing'for r in plan['create'])
    removed={t['entity_id']for t in plan['targets']}
    far=next(m for m in c['state']['entities']if not m['provenance'].get('source_planar_contract'))
    assert far['entity_id']not in removed and far in rows
    return rows


def test_native_empty_references_door_980_to1180_matches_whole_and_full(tmp_path,capsys):
    c=fixture(tmp_path,opening_right=2150);doc=deepcopy(c['doc'])
    for r in doc['entities']:
        if r['handle']not in ('host','opening'):continue
        right=max(p['x']for p in r['vertices_world'])
        for p in r['vertices_world']:
            if p['x']==right:p['x']+=180 if r['handle']=='host'else 200
    code,message,plan,requests,calls=local_without_references(c,selection(doc),tmp_path/'door.json',capsys)
    assert code==0 and calls==['health','inspect_white_model_local']and len(requests)==1,message
    assert plan['model']['local_read']and plan['planar_geometry_contract']
    rows=assert_equivalent(c,doc,plan,tmp_path/'whole-door.json',capsys)
    cut=box(1170,310,2350,490);assert cut.bounds[2]-cut.bounds[0]==1180
    assert occupancy(rows,100).intersection(cut).area<1e-6
    assert occupancy(rows,2129).intersection(cut).area<1e-6
    assert occupancy(rows,2130).intersection(cut).area==pytest.approx(cut.area)
    # The unchanged left jamb is reused; physical equality, not target count.
    assert any(r['provenance'].get('opening_part_role')=='side' and Polygon(r['footprint']['outer']).bounds[2]==1170
        and r['entity_id']not in {t['entity_id']for t in plan['targets']}for r in c['state']['entities'])


def test_native_empty_references_multi_host_window_preserves_sill_and_head(tmp_path,capsys):
    c=fixture(tmp_path,window=True,extra_host=True);doc=changed(c)
    selected=deepcopy(doc);selected['entities']=[r for r in selected['entities']if r['handle']!='far']
    observed=selected_native(selected);observed['context']['insertion_units_code']=4
    code,message,plan,_,calls=local_without_references(c,observed,tmp_path/'window.json',capsys)
    assert code==0 and calls==['health','inspect_white_model_local'],message
    rows=assert_equivalent(c,doc,plan,tmp_path/'whole-window.json',capsys)
    host_ids={e['entity_id']for e in c['doc']['entities']if e['handle']in ('host','host-return')}
    bindings=[g['source_planar_contract']['opening_bindings'][0]for g in c['base']['groups']if g.get('source_planar_contract')]
    assert bindings and all(set(b['host_source_entity_ids'])==host_ids for b in bindings)
    cut=box(1170,310,2165,490)
    for z,area in ((829,cut.area),(830,0),(2299,0),(2300,cut.area)):
        assert occupancy(rows,z).intersection(cut).area==pytest.approx(area)


def test_missing_or_conflicting_closed_bindings_and_missing_source_refuse(tmp_path,capsys):
    c=fixture(tmp_path/'missing-source');doc=changed(c)
    code,message,plan,_,_=local_without_references(c,selection(doc,missing=True),c['job']/'missing-source.json',capsys)
    opening=next(e['entity_id']for e in doc['entities']if e['handle']=='opening')
    assert code==2 and plan is None and opening in message['message'],message
    family = [m for m in c['state']['entities'] if m['provenance'].get('source_planar_contract')]
    proofs = [m['provenance'] for m in family]
    with pytest.raises(ValueError,match='opening pairs are incomplete'):
        validate_closed_opening_clearances(proofs, [], [_recipe(m) for m in family], box(170,310,4670,490))
    c=fixture(tmp_path/'missing-binding')
    for m in c['state']['entities']:
        if m['provenance'].get('source_planar_contract'):m['provenance']['source_planar_contract']['opening_bindings']=[]
    code,message,plan,_,_=local_without_references(c,selection(changed(c)),c['job']/'missing-binding.json',capsys)
    assert code==2 and plan is None and 'binding'in message['message'],message
    c=fixture(tmp_path/'reference-conflict')
    ref=next(r for r in c['state']['references']if r['provenance'].get('opening_assembly_audit'))
    ref['provenance']['opening_assembly_audit']['host_audit']['host_source_entity_ids']=['foreign-host']
    code,message,plan=whole(c,changed(c),c['job']/'conflict.json',capsys)
    assert code==2 and plan is None and 'reference conflicts'in message['message'],message
