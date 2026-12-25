"""An approved partition is multiple owners, not a single-category template."""
from copy import deepcopy
import json

import pytest
from shapely.geometry import Polygon

from dwg_semantic.cad_model import normalized_model
from dwg_semantic.live_repair import LiveRepairError,_digest
from dwg_semantic.modeling import prepare_model
from dwg_semantic.model_sync import build_model_sync_plan,_approved_unchanged_family,_families,_index
from dwg_semantic.sync_decisions import initial_binding
from test_live_repair import snapshot
from test_model_sync import case,native,poly


def scene(tmp_path,*,open_other=False,with_reference=False):
    c=case(tmp_path)
    c['raw']['entities']=[poly('W1',0),poly('C1',1400,200,'A-COLUMN'),poly('U',10000)]
    if open_other:
        c['raw']['entities'][-1]={'type':'LINE','handle':'U','source_handle':'U','layer':'A-WALL',
            'original_layer':'A-WALL','effective_layer':'A-WALL','start_world':[10000,0,0],'end_world':[14000,0,0]}
        c['raw']['entities'].append(poly('V',20000))
    if with_reference:
        c['raw']['entities'].append({'type':'LINE','handle':'R','source_handle':'R','layer':'A-WALL',
            'original_layer':'A-WALL','effective_layer':'A-WALL','start_world':[30000,0,0],'end_world':[34000,0,0]})
    doc=normalized_model(native(c),c['doc']);c['doc']=doc
    automatic={'wall_materials':[],'columns':[],'facade_systems':[],'door_assemblies':[]}
    for e in doc['entities']:
        if e['handle']=='R':continue
        column=e['handle']=='C1';category='column'if column else'architectural_wall'
        points=([[10000,0],[14000,0],[14000,200],[10000,200]]if e['type']=='LINE'else[[p['x'],p['y']]for p in e['vertices_world']])
        automatic['columns'if column else'wall_materials'].append({'id':'candidate-'+e['handle'],
            'category':category,'source_entity_ids':[e['entity_id']],'source_layer':e['layer'],
            'source_layers':[e['layer']],'footprint':{'outer':points,'holes':[]}})
    decisions={'source_sha256':doc['intake']['source_sha256'],'layer_mapping':{
        'A-WALL':{'category':'architectural_wall','height_mm':3000,'footprint_confirmed':True},
        'A-COLUMN':{'category':'column','height_mm':3000,'footprint_confirmed':True}},
        'material_partition':{'enabled':True,'priority_categories':['column','architectural_wall'],
            'reason':'Synthetic reviewed column priority, preserving the source material union'}}
    if with_reference:
        key=next(e['entity_id']for e in doc['entities']if e['handle']=='R')
        decisions['object_overrides']={key:{'category':'reference','reason':'Synthetic approved reference on the same material layer'}}
    payload=prepare_model(doc,{'automatic_plan':automatic},decisions)
    assert not payload['blockers'],payload['blockers']
    payload['decision_context']=initial_binding(doc,decisions)
    rows=[]
    for i,g in enumerate(payload['groups']):
        rows.append({'entity_id':'entity:'+str(100+i),'group_id':g['id'],'name':g['name'],
            'category':g['category'],'material':'DWG white model','tag':g['tag'],
            'parent_entity_id':'entity:30'if g['category']=='column'else'entity:20',
            'base_z_mm':g['base_z_mm'],'height_mm':g['height_mm'],'volume_mm3':Polygon(g['outer'],g['holes']).area*g['height_mm'],
            'footprint':{'outer':g['outer'],'holes':g['holes']},'manifold':True,
            'hidden':False,'locked':False,'signature':'synthetic-'+str(i),'provenance':deepcopy(g)})
    live=snapshot(rows);live['root'].update(source_manifest=deepcopy(doc['intake']),payload_sha256=_digest(payload),decision_context=deepcopy(payload['decision_context']))
    live['containers'].append({'entity_id':'entity:30','parent_entity_id':'entity:10','name':'column'})
    live['global_read']={'schema':'dwg-skp-global-read-v1','inventory_sha256':'a'*64}
    live['references']=[{'entity_id':'reference:'+str(i),'group_id':r['id'],'category':'reference','provenance':deepcopy(r)}for i,r in enumerate(payload['references'])]
    job=tmp_path/'job';job.mkdir();(job/'model.plan.json').write_text(json.dumps(payload),encoding='utf-8')
    c.update(live=live,payload=payload,context={'status':'aligned','approval_sha256':'a'*64,
        'job':str(job),'rules':{'layer_semantics':{}},'decisions':decisions,'intent':{},'applied':payload['decision_context']})
    return c


def mixed(c):
    old=_index(c['doc'])
    return next((rows,keys)for rows,keys in _families(c['live'],old,old)if len({r['category']for r in rows})>1)


def test_normal_partition_keeps_every_approved_owner_when_only_an_unrelated_source_moves(tmp_path):
    c=scene(tmp_path);members,keys=mixed(c)
    assert {m['category']for m in members}=={'column','architectural_wall'}and len(members)==3
    baseline=deepcopy(c['live']);changed=deepcopy(c['raw']['entities'])
    changed[-1]=poly('U',10000,3800)
    plan=build_model_sync_plan(c['doc'],native(c,changed),c['live'],decision_context=c['context'])
    assert {t['group_id']for t in plan['targets']}=={'candidate-U'}
    assert len(plan['create'])==1
    assert {m['entity_id']for m in members}<=set(plan['difference_summary']['unchanged_entity_ids'])
    assert c['live']==baseline


def test_approved_static_single_owner_does_not_require_a_new_closed_source_profile(tmp_path):
    c=scene(tmp_path,open_other=True)
    changed=deepcopy(c['raw']['entities']);changed[-1]=poly('V',20000,3800)
    plan=build_model_sync_plan(c['doc'],native(c,changed),c['live'],decision_context=c['context'])
    assert {t['group_id']for t in plan['targets']}=={'candidate-V'}
    owner=next(m for m in c['live']['entities']if m['group_id']=='candidate-U')
    assert owner['entity_id']in plan['difference_summary']['unchanged_entity_ids']


@pytest.mark.parametrize('tamper',['category','material','primary_source','missing_member','tag','parent','geometry','source_layer','source_geometry','deleted_source','missing_approval','unbound_plan','source_role','constructor'])
def test_conflicting_or_unproved_mixed_families_still_refuse(tmp_path,tamper):
    c=scene(tmp_path);members,keys=mixed(c);member=members[0];read=native(c)
    if tamper=='category':member['category']='curtain'
    elif tamper=='material':member['material']='Different actual material'
    elif tamper=='primary_source':member['provenance']['source_entity_ids'].append(next(iter(keys)))
    elif tamper=='missing_member':c['live']['entities'].remove(member)
    elif tamper=='tag':member['tag']='Other actual Tag'
    elif tamper=='parent':member['parent_entity_id']='entity:99'
    elif tamper=='geometry':member['footprint']['outer'][0][0]+=25
    elif tamper=='source_layer':
        for field in ('layer','original_layer','effective_layer'):read['native_extract']['entities'][0][field]='OTHER'
    elif tamper=='source_geometry':read['native_extract']['entities'][0]['vertices_world'][1][0]+=25
    elif tamper=='deleted_source':read['native_extract']['entities'].pop(0);read['entity_count']-=1
    elif tamper=='missing_approval':c['context']['approval_sha256']=None
    elif tamper=='unbound_plan':(tmp_path/'job/model.plan.json').write_text('{}')
    elif tamper=='source_role':member['provenance']['reference_source_entity_ids']=['invented-dependency']
    elif tamper=='constructor':member['provenance']['source_construction']={'schema':'unqualified'}
    with pytest.raises(LiveRepairError):
        build_model_sync_plan(c['doc'],read,c['live'],decision_context=c['context'])


def test_approved_unchanged_reference_is_not_reclassified_from_other_materials_on_its_layer(tmp_path):
    c=scene(tmp_path,with_reference=True)
    plan=build_model_sync_plan(c['doc'],native(c),c['live'],decision_context=c['context'])
    assert plan['status']=='up_to_date'and not plan['create']
    key=next(e['entity_id']for e in c['doc']['entities']if e['handle']=='R')
    assert key in plan['difference_summary']['reference_only_source_ids']


@pytest.mark.parametrize('tamper',['missing_reference','reference_proof','changed_reference','new_unbound_source'])
def test_reference_retention_cannot_hide_a_missing_role_or_source_change(tmp_path,tamper):
    c=scene(tmp_path,with_reference=True);read=native(c)
    if tamper=='missing_reference':c['live']['references']=[]
    elif tamper=='reference_proof':c['live']['references'][0]['provenance']['category']='architectural_wall'
    elif tamper=='changed_reference':read['native_extract']['entities'][-1]['end_world'][0]+=25
    else:
        extra=deepcopy(read['native_extract']['entities'][-1]);extra.update(handle='NEW',source_handle='NEW')
        read['native_extract']['entities'].append(extra);read['entity_count']+=1
    with pytest.raises(LiveRepairError):
        build_model_sync_plan(c['doc'],read,c['live'],decision_context=c['context'])


def roof(z,x=0):
    a,b,c,d=[x,-1000,z],[x+5000,-1000,z],[x+5000,1000,z],[x,1000,z]
    upper=[[p[0],p[1],p[2]+200]for p in (a,b,c,d)];points=[a,b,c,d,*upper]
    faces=[(0,2,1),(0,3,2),(4,5,6),(4,6,7),(0,1,5),(0,5,4),(1,2,6),(1,6,5),(2,3,7),(2,7,6),(3,0,4),(3,4,7)]
    return {'entity_id':'roof','group_id':'roof','category':'slab','provenance':{'slab_role':'overhead_slab'},'manifold':True,'triangles_mm':[[points[i]for i in f]for f in faces]}


def test_roof_projection_changes_under_any_owner_invalidate_retention(tmp_path):
    c=scene(tmp_path);members,keys=mixed(c);old=_index(c['doc'])
    c['live']['protected_entities']=[roof(3000)]
    c['live']['protected_entities'][0]['provenance']['source_entity_ids']=sorted(keys)
    working=deepcopy(c['live']);working['protected_entities']=[roof(3100)]
    assert _approved_unchanged_family(members,keys,old,old,c['live'],working,c['doc'],c['context'],{})is None


def test_unchanged_local_soffit_can_retain_a_family_despite_remote_roof_changes(tmp_path):
    c=scene(tmp_path);members,keys=mixed(c);old=_index(c['doc'])
    c['live']['protected_entities']=[roof(3000)]
    c['live']['protected_entities'][0]['provenance']['source_entity_ids']=sorted(keys)
    working=deepcopy(c['live']);working['protected_entities'].append(roof(2900,x=20000))
    rows=_approved_unchanged_family(members,keys,old,old,c['live'],working,c['doc'],c['context'],{})
    assert rows is not None and len(rows)==len(members)
