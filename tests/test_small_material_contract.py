"""Positive post-boolean source material survives initial/live/native paths."""
from copy import deepcopy
import os
from pathlib import Path
import pytest
from shapely.geometry import Polygon, MultiPolygon

from dwg_semantic.geometry_limits import area_tolerance, volume_tolerance
from dwg_semantic.live_repair import (_parts,_mesh,_payload_polygon,_actual_footprint,_group_from_entity,
    _overlap_blockers,LiveRepairError)
from dwg_semantic.modeling import _signed_area,_volume,_solid_overlaps,_json_hash,write_model
from dwg_semantic.prepared import validate_prepared
from test_model_sync import case,native
from dwg_semantic.cad_model import normalized_model
from dwg_semantic.model_sync import build_model_sync_plan
from test_local_snapshot import run_local
from test_model_sync_ruby import observation


def tiny(x=0,y=0,width=.03,depth=.01):
    return Polygon([(x,y),(x+width,y),(x+width,y+depth),(x,y+depth)])


def fixture(x=0,y=0):
    from test_prepared import PreparedContourTests
    f=PreparedContourTests();f.setUp();p=tiny(x,y)
    f.payload['coordinate_policy']='Generated isolated native capacity fixture; world millimeters retained'
    f.payload['groups'][0].update(name='Positive source fragment',outer=list(map(list,list(p.exterior.coords)[:-1])),
        holes=[],height_mm=3000)
    f.decisions['default_height_mm']=3000;f.payload['decisions_digest']=_json_hash(f.decisions)
    return f


@pytest.mark.parametrize('origin',[(0,0),(1000000,-2000000),(-900000,1700000),(.12345637,-.23456789)])
def test_valid_tiny_material_is_not_an_area_noise_threshold(origin):
    f=fixture(*origin);assert not f.validate()['blockers']
    p=tiny(*origin);assert len(_parts(p))==1 and _payload_polygon(f.payload['groups'][0]).area==p.area
    assert abs(_signed_area(f.payload['groups'][0]['outer'])-p.area)<p.area*1e-12
    mesh=_mesh(p,0,3000)
    triangles=[[mesh['vertices'][i]for i in face]for face in mesh['faces']if len(face)==3]
    assert mesh['faces'] and len(triangles)==4
    assert mesh['expected_volume_mm3']==p.area*3000


def test_tiny_overlap_is_not_hidden_by_general_absolute_comparison_floor():
    f=fixture();row=deepcopy(f.payload['groups'][0]);other=deepcopy(row);other['id']='overlap'
    assert _solid_overlaps([row,other])
    mesh=_mesh(tiny(),0,3000)
    first={'group_id':'first','footprint':{'outer':row['outer'],'holes':[]},'base_z_mm':0,'height_mm':3000,'mesh':mesh}
    second={**deepcopy(first),'group_id':'second'}
    assert _overlap_blockers([first,second],{'entities':[],'protected_entities':[]},set())
    assert area_tolerance(tiny())<1e-8 and volume_tolerance(.9,.0003)<1e-5
    assert area_tolerance(Polygon([(0,0),(1000000,0),(1000000,1000000),(0,1000000)]))==.1


def test_micro_mesh_rejects_loss_outside_declared_coordinate_precision():
    with pytest.raises(LiveRepairError,match='精度'):
        _mesh(tiny(width=.0000003,depth=.0000001),0,3000)


def test_rotated_grid_representable_micro_mesh_preserves_material():
    from shapely.affinity import rotate
    import math
    p=rotate(tiny(1000000,-2000000),math.degrees(math.atan2(4,3)),origin=(1000000,-2000000))
    mesh=_mesh(p,0,3000)
    bottom=[Polygon([mesh['vertices'][i][:2] for i in f]) for f in mesh['faces']
            if len(f)==3 and all(mesh['vertices'][i][2]==0 for i in f)]
    from shapely.ops import unary_union
    assert unary_union(bottom).symmetric_difference(p).area<area_tolerance(p)


def small_case(tmp_path):
    c=case(tmp_path);raw=c['raw']['entities'][0]
    raw['vertices_world']=[[*p,0]for p in list(tiny().exterior.coords)[:-1]]
    raw.update(area=.0003,length=.08)
    c['doc']=normalized_model(native(c),{'intake':c['doc']['intake']})
    row=c['live']['entities'][0];points=list(map(list,list(tiny().exterior.coords)[:-1]))
    source=next(e for e in c['doc']['entities']if e['source_handle']=='W1')
    row.update(footprint={'outer':points,'holes':[]},volume_mm3=.9,mesh=_mesh(tiny(),0,3000))
    row['provenance'].update(outer=points,holes=[],source_entity_ids=[source['entity_id']])
    for other in c['live']['entities'][1:]:other['mesh']=_mesh(Polygon(other['footprint']['outer']),0,3000)
    c['live']['native_mesh_conditioning_version']='1.0'
    return c


def test_whole_noop_and_tiny_source_growth_are_distinguished(tmp_path):
    c=small_case(tmp_path)
    assert build_model_sync_plan(c['doc'],native(c),c['live'])['status']=='up_to_date'
    changed=deepcopy(c['raw']['entities']);changed[0]['vertices_world'][1][0]=.04;changed[0]['vertices_world'][2][0]=.04
    p=build_model_sync_plan(c['doc'],native(c,changed),c['live'])
    assert p['status']=='ready_to_apply' and p['create']
    assert sum(r['mesh']['expected_volume_mm3']for r in p['create'])>0
    legacy=deepcopy(c['live']);legacy.pop('native_mesh_conditioning_version')
    with pytest.raises(LiveRepairError,match='橋接'):build_model_sync_plan(c['doc'],native(c,changed),legacy)


@pytest.mark.integration
@pytest.mark.sketchup_ruby
def test_production_ruby_conditioned_tiny_growth_keeps_world_volume(tmp_path):
    c=small_case(tmp_path)
    observed=run_local(tmp_path,c['live'],None,mode='global');assert observed['accepted'],observed
    changed=deepcopy(c['raw']['entities']);changed[0]['vertices_world'][1][0]=.04;changed[0]['vertices_world'][2][0]=.04
    p=build_model_sync_plan(c['doc'],native(c,changed),observed['inspection'])
    r=run_local(tmp_path,c['live'],None,plan=p,current_cad_model=observation(p))
    assert r['accepted'],r
    assert r['operations']==['start','commit']


def test_reviewed_material_lattice_is_shared_before_preserved_void_inference(tmp_path):
    from dwg_semantic.native_lattice import prepare_material_lattice
    from shapely.affinity import translate
    c=small_case(tmp_path)
    source_shape=translate(tiny(),xoff=.12345637,yoff=-.23456789)
    c['raw']['entities'][0]['vertices_world']=[[*p,0]for p in list(source_shape.exterior.coords)[:-1]]
    c['doc']=normalized_model(native(c),c['doc'])
    row=c['live']['entities'][0]
    group=deepcopy(row['provenance']);group.update(outer=list(source_shape.exterior.coords)[:-1],holes=[],mode='solid_extrusion')
    payload={'groups':[group],'blockers':[]};prepare_material_lattice(payload);assert not payload['blockers']
    p=Polygon(group['outer']);row.update(footprint={'outer':group['outer'],'holes':[]},mesh=_mesh(p,0,3000),volume_mm3=p.area*3000)
    row['provenance']=group
    assert build_model_sync_plan(c['doc'],native(c),c['live'])['status']=='up_to_date'
    changed=deepcopy(c['raw']['entities'])
    changed[0]['vertices_world'][1][0]+=.01;changed[0]['vertices_world'][2][0]+=.01
    plan=build_model_sync_plan(c['doc'],native(c,changed),c['live'])
    actual=sum(r['mesh']['expected_volume_mm3']for r in plan['create'])
    assert plan['targets'] and abs(actual-.04*.01*3000)<1e-8
    assert plan['create'][0]['provenance']['model_sync_source_state']['native_lattice_source_preparation']


def test_tiny_material_roof_fit_and_rc_subtraction_keep_real_volume():
    from test_wall_under_roof import wall,roof,config
    from dwg_semantic.wall_under_roof import resolve_walls_under_roof
    from test_slab_contacts import material,rc_material,cut_config,footprint
    from dwg_semantic.slab_contacts import resolve_building_slab_cuts
    shape={'outer':list(map(list,list(tiny(10,10).exterior.coords)[:-1])),'holes':[]}
    w=wall('tiny',base=0,top=3000,shape=shape)
    r=roof(bottom=3200,shape=footprint(0,0,100,100))
    fitted=resolve_walls_under_roof([w],[r],config('tiny'))
    assert not fitted['blockers'],fitted['blockers']
    assert len(fitted['groups'])==1 and fitted['groups'][0]['height_mm']==3200
    lower=material('tiny',base=-50,height=3250,shape=shape)
    floor=rc_material('floor','floor_slab',base=-200,height=200,shape=footprint(0,0,100,100))
    cut=resolve_building_slab_cuts([lower],[floor],cut_config('tiny'))
    assert not cut['blockers'],cut['blockers']
    assert len(cut['groups'])==1 and cut['groups'][0]['base_z_mm']==0 and cut['groups'][0]['height_mm']==3200


@pytest.mark.integration
@pytest.mark.sketchup_ruby
@pytest.mark.parametrize('drift',[False,True])
def test_fixed_roof_micro_cap_cannot_pass_with_missing_coverage(tmp_path,drift):
    from test_fixed_live_standard import fixed_snapshot,roof
    from test_model_sync import poly
    c=small_case(tmp_path)
    raw_roof=poly('R1',0,30000,'S-SLAB')
    raw_roof['vertices_world']=[[0,-1000,0],[30000,-1000,0],[30000,1000,0],[0,1000,0]]
    c['raw']['entities'].append(raw_roof)
    c['doc']=normalized_model(native(c),c['doc'])
    state=deepcopy(c['live'])
    fixed=fixed_snapshot()
    for key in ('modeling_standard','fixed_standard_audit'):
        state['root'][key]=deepcopy(fixed['root'][key])
    cap=roof(cap=3000,x1=30000,identity='entity:301')
    cap['parent_entity_id']='entity:40'
    cap['mesh']=_mesh(Polygon([[0,-1000],[30000,-1000],[30000,1000],[0,1000]]),3000,200)
    cap['provenance']['source_entity_ids']=[c['doc']['entities'][-1]['entity_id']]
    state['containers'].append({'entity_id':'entity:40','parent_entity_id':'entity:10','name':'slab'})
    state['protected_entities']=[cap]
    observed=run_local(tmp_path,state,None,mode='global');assert observed['accepted'],observed
    changed=deepcopy(c['raw']['entities'])
    if drift:
        changed[0]['vertices_world']=[[*p,0]for p in list(tiny(-1,0).exterior.coords)[:-1]]
        with pytest.raises(LiveRepairError,match='板底|板孔'):
            build_model_sync_plan(c['doc'],native(c,changed),observed['inspection'])
    else:
        changed[0]['vertices_world'][1][0]=.04;changed[0]['vertices_world'][2][0]=.04
        p=build_model_sync_plan(c['doc'],native(c,changed),observed['inspection'])
        actual=run_local(tmp_path,state,None,plan=p,current_cad_model=observation(p))
        assert actual['accepted'],actual
        assert actual['operations']==['start','commit']


@pytest.mark.skipif(os.environ.get('DWG_RUN_NATIVE_TESTS')!='1',reason='Native runtime opt-in')
@pytest.mark.parametrize('origin',[(0,0),(1000000,-2000000)])
def test_actual_sdk_tiny_fragment_saved_released_reopened(tmp_path,origin):
    f=fixture(*origin)
    result=write_model(f.payload,tmp_path/'positive-native-fragment.skp')
    assert result['all_pass'] and len(result['groups'])==1,result
    assert abs(result['groups'][0]['volume_mm3']-.9)<1e-6
