"""Three sequential L2/L3 regression groups; no native app or apply receipt.

Contracts and local plans are real producers. The native-write substitute uses
the existing create/remove/reuse adapter and preserves reused proof bytes.
"""
from copy import deepcopy

import pytest
from shapely.geometry import Polygon

from dwg_semantic.base_assembly import assemble_building_base
from dwg_semantic.canonical_arrangement import digest
from dwg_semantic.plan_recognition import recognize_plan
from test_closed_opening_source_contract import fixture,selection,whole,occupancy
from test_closed_opening_local_without_references import local_without_references
from test_model_sync import applied_snapshot


def extend(doc,wall,opening):
    result=deepcopy(doc)
    for row in result['entities']:
        amount={'host':wall,'opening':opening}.get(row['handle'],0)
        right=max(p['x']for p in row['vertices_world'])
        for p in row['vertices_world']:
            if p['x']==right:p['x']+=amount
    return result


def post_local(root,capsys,*,window=False):
    c=fixture(root,window=window,opening_right=2150)
    before=deepcopy(c['state']);doc=extend(c['doc'],180,200)
    code,message,plan,_,calls=local_without_references(c,selection(doc),root/'local.json',capsys)
    assert code==0 and calls==['health','inspect_white_model_local'],message
    c['state']=applied_snapshot({'live':c['state']},plan)
    removed={t['entity_id']for t in plan['targets']}
    assert all(r in c['state']['entities']for r in before['entities']if r['entity_id']not in removed)
    contracts=[r['provenance']['source_planar_contract']for r in c['state']['entities']if r['provenance'].get('source_planar_contract')]
    assert len({c['source_geometry_sha256']for c in contracts})==2
    return c,doc,plan,before


def assert_full_rebuild(c,doc):
    full,_=assemble_building_base(doc,{'automatic_plan':recognize_plan(doc,c['rules'])},c['decisions'])
    assert not full['blockers'],full['blockers']
    actual=c['state']['entities'];expected=full['groups']
    levels=sorted({z for r in actual+expected for z in (r['base_z_mm'],r['base_z_mm']+r['height_mm'])})
    def label(row):
        proof=row.get('provenance',row)
        return row['category'],row['tag'],tuple(sorted(proof['source_entity_ids']))
    labels={label(r)for r in actual+expected}
    for lo,hi in zip(levels,levels[1:]):
        for key in labels:
            a=occupancy([r for r in actual if label(r)==key],(lo+hi)/2)
            b=occupancy([r for r in expected if label(r)==key],(lo+hi)/2)
            assert a.symmetric_difference(b).area<1e-6,(key,lo,hi)
    assert sum(r['volume_mm3']for r in actual)==pytest.approx(sum(Polygon(r['outer'],r['holes']).area*r['height_mm']for r in expected))
    assert all(r['parent_entity_id']=='entity:20'and r['provenance']['component_assembly']['id']=='test-wing'for r in actual)
    bindings=[r['provenance']['source_planar_contract']['opening_bindings']for r in actual if r['provenance'].get('source_planar_contract')]
    assert all(b==bindings[0]for b in bindings)


def test_applied_local_mixed_contracts_then_whole_is_noop(tmp_path,capsys):
    c,doc,local,before=post_local(tmp_path,capsys)
    assert len(local['create'])==len(local['targets'])==2
    family=[r for r in c['state']['entities']if r['provenance'].get('source_planar_contract')]
    assert len(family)==3 and sum(r in before['entities']for r in family)==1
    untouched=deepcopy(c['state'])
    code,message,plan=whole(c,doc,tmp_path/'whole.json',capsys)
    assert code==0,message
    assert plan['status']=='up_to_date'and not plan['create']and not plan['targets']
    assert c['state']==untouched
    assert_full_rebuild(c,doc)


def test_applied_local_then_new_whole_change_matches_full_and_repeats_noop(tmp_path,capsys):
    c,doc,_,_=post_local(tmp_path,capsys,window=True)
    changed=extend(doc,120,70)
    code,message,plan=whole(c,changed,tmp_path/'whole-change.json',capsys)
    assert code==0 and plan['status']=='ready_to_apply'and plan['create'],message
    c['state']=applied_snapshot({'live':c['state']},plan)
    assert_full_rebuild(c,changed)
    code,message,repeat=whole(c,changed,tmp_path/'whole-repeat.json',capsys)
    assert code==0 and repeat['status']=='up_to_date'and not repeat['targets']and not repeat['create'],message


@pytest.mark.parametrize('fault,reason',[
    ('unproved','non-original history lacks'),
    ('forged_latest','applied material/opening/plane state'),
    ('manifest','source manifest/units'),
    ('generator','generator identity'),
    ('host','historical host/source layer'),
    ('opening_Z','Conflicting closed-profile approved opening bindings'),
    ('actual_Z','actual leaf disagrees'),
    ('plane_bool','applied material/opening/plane state'),
])
def test_unproved_or_conflicting_applied_history_refuses(tmp_path,capsys,fault,reason):
    c,doc,_,_=post_local(tmp_path,capsys)
    row=next(r for r in c['state']['entities']if r['provenance'].get('model_sync_source_state'))
    p=row['provenance'];contract=p['source_planar_contract']
    if fault=='unproved':p.pop('model_sync_source_state')
    elif fault=='forged_latest':
        state=p['model_sync_source_state'];state['observed_at_utc']='2099-01-01T00:00:00+00:00'
        state['material'][0]['outer'][0][0]-=10
    elif fault=='manifest':contract['source_manifest']['source_sha256']='f'*64
    elif fault=='generator':contract['generator_sha256']='f'*64
    elif fault=='host':contract['host_id']='foreign-host'
    elif fault=='opening_Z':
        contract['opening_bindings'][0]['top_z_mm']+=11
        contract['decision_bindings_sha256']=digest([contract['material_vertical_intent'],contract['opening_bindings']])
    elif fault=='actual_Z':row['base_z_mm']+=1
    elif fault=='plane_bool':p['model_sync_source_state']['plane_z_mm']=False
    untouched=deepcopy(c['state'])
    code,message,plan=whole(c,doc,tmp_path/'refuse.json',capsys)
    assert code==2 and plan is None and reason in message['message'],message
    assert c['state']==untouched
