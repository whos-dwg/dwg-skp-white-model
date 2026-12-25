"""Physical Z separation and explicit accessory dimensions share one contract."""
from copy import deepcopy
import math

import pytest
from shapely.ops import unary_union

from dwg_semantic.material_partition import partition_materials
from dwg_semantic.plan_geometry import shape_of
from dwg_semantic.vertical_extent import FIELD,SCHEMA,bounded_extent
from dwg_semantic.modeling_standard import FIXED,enforce_standard_payload
from dwg_semantic.fixed_standard_validation import validate_fixed_payload
from dwg_semantic.pipeline import _draft_payload
from test_modeling import rectangle
from test_fixed_modeling_standard import fixture as standard_fixture

POLICY={'enabled':True,'priority_categories':['column','architectural_wall','curtain_accessory'],
        'reason':'Reviewed source material ownership, preserving every physical Z section'}


def row(identity='a',base=0,height=3000,x=0,category='architectural_wall'):
    return {'id':identity,'category':category,'source_id':'S','source_entity_ids':[identity],
        'source_layers':['SRC'],'source_handles':[identity],'base_z_mm':base,'height_mm':height,
        'footprint':{'outer':[[x,0],[x+100,0],[x+100,100],[x,100]],'holes':[]}}


def extent(identity='trim',base=-20,top=0):
    return {'schema':SCHEMA,'basis':'explicit_job_dimensions','source_entity_ids':[identity],
            'base_z_mm':base,'top_z_mm':top,'reason':'Explicit source accessory dimensions in this reviewed job proposal'}


@pytest.mark.parametrize('base,height,x', [(-20,20,0),(-500,20,0),(0,2000,200),(1500,500,200)])
def test_separate_physical_intervals_never_erase_other_material(base,height,x):
    before=[row(),row('b',base,height,x,'curtain_accessory')]
    frozen=deepcopy(before)
    after,audit,issues=partition_materials(before,POLICY)
    assert not issues and before==frozen
    assert {(r['id'],r['base_z_mm'],r['height_mm'])for r in after}=={(r['id'],r['base_z_mm'],r['height_mm'])for r in before}
    levels=sorted({z for r in before for z in (r['base_z_mm'],r['base_z_mm']+r['height_mm'])})
    for lo,hi in zip(levels,levels[1:]):
        mid=(lo+hi)/2
        def section(rows):return unary_union([shape_of(r)for r in rows if r['base_z_mm']<mid<r['base_z_mm']+r['height_mm']])
        assert section(before).symmetric_difference(section(after)).area==0
    assert audit['original_union_volume_mm3']==audit['final_union_volume_mm3']


def test_real_mixed_height_overlap_still_requires_explicit_vertical_partition():
    rows=[row(),row('b',1500,2000,0,'column')]
    after,audit,issues=partition_materials(rows,POLICY)
    assert after==rows and audit is None
    assert 'reviewed Z partitions'in issues[0]['detail']


@pytest.mark.parametrize('base,height',[(True,20),(math.nan,20),(0,math.inf),(0,0),(0,-20)])
def test_invalid_vertical_numbers_fail_closed(base,height):
    rows=[row(base=base,height=height)]
    after,audit,issues=partition_materials(rows,POLICY)
    assert after is rows and audit is None and issues


def bounded_fixture():
    doc,config=standard_fixture()
    doc['entities'].append(rectangle('trim','TRIM',x=100,y=500,width=1000,depth=20))
    config['layer_mapping']['TRIM']={'category':'curtain_accessory','height_mm':20,'base_z_mm':-20,
        'footprint_confirmed':True,'semantic_subrole':'bottom_filler'}
    config['object_overrides']['trim']={FIELD:extent()}
    return doc,config


def prepared(doc,config):
    return enforce_standard_payload(doc,_draft_payload(doc,{},config),config,{})


def test_explicit_source_accessory_keeps_its_height_while_walls_fit_actual_soffit():
    doc,config=bounded_fixture();payload=prepared(doc,config)
    assert not payload['blockers'],payload['blockers']
    trim=next(g for g in payload['groups']if g['id']=='trim')
    assert (trim['base_z_mm'],trim['height_mm'])==(-20,20)
    assert bounded_extent(trim)==extent()
    assert all(g['base_z_mm']+g['height_mm']==3200 for g in payload['groups']if g['category']=='architectural_wall')
    assert not validate_fixed_payload(payload)
    assert payload['fixed_standard_audit']['bounded_accessory_extents']==[{'component_id':'trim',**extent()}]


def test_a_role_label_alone_does_not_bypass_full_height_policy():
    doc,config=bounded_fixture();config['object_overrides']['trim'].pop(FIELD)
    payload=prepared(doc,config)
    trims=[g for g in payload['groups']if 'trim'in g.get('source_entity_ids',[])]
    assert trims and all(g['base_z_mm']+g['height_mm']==3200 for g in trims)


def test_recognized_composite_transfer_and_partition_preserve_touching_low_material():
    from test_material_partition import fixture
    from test_automatic_plan_recognition import rect
    from dwg_semantic.modeling import prepare_model
    doc,classification,config=fixture()
    low=rect('trim','TRIM',0,0,1000,20);doc['entities'].append(low)
    candidate={'id':'native-trim','category':'curtain_accessory','source_entity_ids':['trim'],
        'source_layer':'TRIM','source_layers':['TRIM'],
        'footprint':{'outer':[[p['x'],p['y']]for p in low['vertices']],'holes':[]}}
    classification['automatic_plan']['source_composite_materials']=[candidate]
    config['layer_mapping']['TRIM']={'category':'curtain_accessory','base_z_mm':-20,'height_mm':20,'footprint_confirmed':True}
    config['object_overrides']={'native-trim':{FIELD:extent()}}
    payload=prepare_model(doc,classification,config)
    assert not payload['blockers'],payload['blockers']
    trim=next(g for g in payload['groups']if g['id']=='native-trim')
    assert trim['base_z_mm']==-20 and trim['height_mm']==20 and bounded_extent(trim)==extent()
    assert len(payload['source_material_partition_audit']['vertical_sections'])==2


@pytest.mark.parametrize('change',[{'source_entity_ids':['other']},{'top_z_mm':100},
    {'reason':''},{'basis':'trust_me'},{'base_z_mm':False}])
def test_false_or_unbound_extent_cannot_enter_prepared_material(change):
    doc,config=bounded_fixture();config['object_overrides']['trim'][FIELD].update(change)
    payload=prepared(doc,config)
    assert any(b['code']=='bounded_accessory_extent_invalid'for b in payload['blockers'])


def test_fixed_readback_rejects_forged_wall_role_or_missing_extent_audit():
    doc,config=bounded_fixture();payload=prepared(doc,config)
    original=deepcopy(payload)
    trim=next(g for g in payload['groups']if g['id']=='trim')
    trim['category']='architectural_wall'
    assert any(b['code']=='fixed_standard_bounded_accessory_extent_invalid'for b in validate_fixed_payload(payload))
    original['fixed_standard_audit'].pop('bounded_accessory_extents')
    assert any(b['code']=='fixed_standard_bounded_accessory_audit_differs_from_actual_groups'for b in validate_fixed_payload(original))


def live_bounded_fixture():
    from dwg_semantic.live_repair import _create_row
    from test_fixed_live_standard import fixed_snapshot
    group={**row('trim',-20,20,category='curtain_accessory'),'name':'trim','tag':'TRIM',
        'outer':[[0,0],[100,0],[100,100],[0,100]],'holes':[],FIELD:extent()}
    group.pop('footprint')
    target=_create_row(group,None,'entity:20');target.update(entity_id='entity:101',signature='readback')
    live=fixed_snapshot(entities=[target])
    group.update(id='updated-trim',live_repair_replaced_group_ids=['trim'])
    return _create_row(group,target,'category:accessory'),live


def test_live_replace_preserves_actual_existing_bounded_height():
    from dwg_semantic.live_repair import _fit_fixed_live_create
    update,live=live_bounded_fixture()
    result=_fit_fixed_live_create([update],live,FIXED,'replace_from_cad',{'entities':[]})
    assert result==[update] and result[0]['base_z_mm']==-20 and result[0]['height_mm']==20


@pytest.mark.parametrize('mutation',['source','height','new','strip_binding'])
def test_live_cannot_invent_or_change_bounded_height_authority(mutation):
    from dwg_semantic.live_repair import _fit_fixed_live_create,LiveRepairError
    update,live=live_bounded_fixture()
    action='replace_from_cad'
    if mutation=='source':update['provenance'][FIELD]['source_entity_ids']=['other']
    elif mutation=='height':
        update['height_mm']=10;update['provenance']['height_mm']=10
    elif mutation=='new':action='add_missing'
    else:update['provenance'].pop(FIELD)
    with pytest.raises(LiveRepairError):_fit_fixed_live_create([update],live,FIXED,action,{'entities':[]})


def test_public_whole_sync_keeps_bounded_accessory_interval_after_native_xy_edit(tmp_path):
    from test_model_sync import native,poly
    from test_slab_sync import slab_case
    from dwg_semantic.model_sync import build_model_sync_plan
    c=slab_case(tmp_path,roof=True,hole=False);rows=c['live']['entities']
    for r in rows:
        r['height_mm']=3200;r['provenance']['height_mm']=3200
        r['volume_mm3']=shape_of(r['footprint']).area*3200
    r=rows[0];source_id=c['doc']['entities'][0]['entity_id']
    spec=extent(source_id)
    r.update(category='curtain_accessory',base_z_mm=-20,height_mm=20,
             parent_entity_id='entity:50',volume_mm3=shape_of(r['footprint']).area*20)
    r['provenance'].update(category='curtain_accessory',base_z_mm=-20,height_mm=20,**{FIELD:spec})
    c['live']['root'].update(modeling_standard=deepcopy(FIXED),fixed_standard_audit={
        'standard':deepcopy(FIXED),'all_pass':True,'issues':[],'fire_body_source_entity_ids':[]})
    c['live']['containers'].append({'entity_id':'entity:50','parent_entity_id':'entity:10','name':'curtain_accessory'})
    current=[poly('W1',0,3000),*c['raw']['entities'][1:]]
    plan=build_model_sync_plan(c['doc'],native(c,current),c['live'])
    assert plan['status']=='ready_to_apply'
    assert {t['group_id']for t in plan['targets']}=={'W1'}
    assert len(plan['create'])==1
    result=plan['create'][0]
    assert (result['base_z_mm'],result['height_mm'])==(-20,20)
    assert result['provenance'][FIELD]==spec


@pytest.mark.parametrize('mutation',[None,'source','height','mesh','new','strip_binding','forged_wall'])
def test_production_ruby_checks_same_actual_bounded_source_and_interval(mutation):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parent/'native_safety'))
    from test_native_safety_contract import run_ruby
    update,live=live_bounded_fixture()
    plan={'action':'synchronize_model','modeling_standard':deepcopy(FIXED),
          'fixed_standard_audit':deepcopy(live['root']['fixed_standard_audit']),
          'targets':[],'create':[update]}
    if mutation=='source':update['provenance'][FIELD]['source_entity_ids']=['other']
    elif mutation=='height':update['height_mm']=10
    elif mutation=='mesh':update['mesh']['vertices'][0][2]-=1
    elif mutation=='new':plan['action']='add_missing'
    elif mutation=='strip_binding':update['provenance'].pop(FIELD)
    elif mutation=='forged_wall':
        update['category']='architectural_wall';update['provenance']['category']='architectural_wall'
    result=run_ruby({'mode':'fixed_height','snapshot':live,'plan':plan})
    assert result['operations']==[]
    if mutation is None:assert result['accepted']is True,result
    else:
        assert result['accepted']is False,result
        assert result['code'].startswith('FIXED_BOUNDED'),result


@pytest.mark.parametrize('category',['architectural_wall','curtain_accessory','column','slab'])
def test_production_creation_honors_reviewed_winding_for_every_solid_category(category):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parent/'native_safety'))
    from test_native_safety_contract import run_ruby
    update,live=live_bounded_fixture();update['category']=category
    update['parent_entity_id']=live['containers'][0]['entity_id']
    plan={'create':[update],'plan_sha256':'synthetic-geometry-test'}
    result=run_ruby({'mode':'creation_winding','snapshot':live,'plan':plan,
                     'production_create':True,'reverse_created_faces':True})
    assert result['accepted']and result['normal_alignment']and all(result['normal_alignment']),result
