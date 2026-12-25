"""One source-bound construction changes material end and aperture together."""
from copy import deepcopy
import math
import pytest
from shapely.geometry import Polygon
from test_common_arrangement import fixture,build


def source(gap=.97,angle=0):
    doc,rules,decisions,recipe=fixture()
    cap=next(e for e in doc['entities']if e['entity_id']=='A-cap')
    for name in('start_world','end_world'):cap[name]['x']+=gap
    recipe.update(mode='extended_t_jamb',maximum_extension_mm=1.1,tolerance_mm=1.2,
                  reason='Anonymous paired-side gap to actual source endcap; jointly reconstructed material and air')
    if angle:
        c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle));cache={}
        def transform(v):
            if isinstance(v,dict):
                if'x'in v and'y'in v:
                    key=(v['x'],v['y']);x,y=key
                    cache.setdefault(key,(x*c-y*s+123456.125,x*s+y*c-654321.75))
                    return{**v,'x':cache[key][0],'y':cache[key][1]}
                return{k:transform(t)for k,t in v.items()}
            if isinstance(v,list):return[transform(t)for t in v]
            return v
        doc=transform(doc)
    return doc,rules,decisions,recipe


@pytest.mark.parametrize('angle',[0,90,180,53.13010235415598])
def test_material_and_aperture_share_native_cap_without_old_air_conflict(angle):
    from dwg_semantic.modeling import prepare_model
    doc,rules,decisions,recipe=source(angle=angle)
    recognition,auto=build(doc,rules,decisions,recipe)
    door=next(r for r in auto['door_assemblies']if r.get('native_endcap_throat_evidence'))
    evidence=door['native_endcap_throat_evidence']
    assert evidence['source_material_constructions'][0]['kind']=='finite_source_endcap_extension'
    assert evidence['source_material_constructions'][0]['source_coordinates_modified']is False
    assert abs(Polygon(door['clearance_footprint']['outer']).area-(1260-.97)*350)<.08
    choices={'source_sha256':doc['intake']['source_sha256'],'recognition':recognition,
        'object_overrides':{'native-door-container':{'category':'reference','reason':'Synthetic placed container'}},
        'layer_mapping':{'WALL':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
                         'DOOR':{'category':'opening','height_mm':1900,'footprint_confirmed':True}}}
    payload=prepare_model(doc,{'automatic_plan':auto},choices)
    assert not payload['blockers'],payload['blockers']
    from dwg_semantic.shared_geometry_contract import sync_family_profile
    keys={k for row in payload['groups']for k in row['source_entity_ids']}
    assert sync_family_profile(doc,rules,choices,payload['groups'],keys,'architectural_wall','WALL')


@pytest.mark.parametrize('change',['bound','partial_cap','deleted_cap','wrong_role','plane','inner_void','remote_void'])
def test_extension_cannot_waive_native_geometry_or_inner_void(change):
    doc,rules,decisions,recipe=source()
    cap=next(e for e in doc['entities']if e['entity_id']=='A-cap')
    if change=='bound':recipe['maximum_extension_mm']=.5
    if change=='partial_cap':cap['start_world']['y']+=50
    if change=='deleted_cap':doc['entities'].remove(cap)
    if change=='wrong_role':cap['layer']='DOOR'
    if change=='plane':
        for key in('start_world','end_world'):cap[key]['z']=200
    if change in('inner_void','remote_void'):
        x=cap['start_world']['x']-(40 if change=='inner_void'else 700);y=cap['start_world']['y']+100
        doc['entities'].append({'type':'LWPOLYLINE','layer':'WALL','entity_id':'void','handle':'void',
            'closed':True,'owner_block':'*Model_Space','vertices_world':[
                {'x':x+dx,'y':y+dy,'z':0}for dx,dy in[(0,0),(20,0),(20,100),(0,100)]]})
    with pytest.raises(ValueError):build(doc,rules,decisions,recipe)


def test_joint_reconstruction_keeps_other_current_opening_protection():
    from shapely.geometry import box
    from dwg_semantic.plan_geometry import SourceIndex,footprint
    from dwg_semantic.plan_recognition import recognition_settings
    from dwg_semantic.network_config import source_network_config
    from dwg_semantic.source_network import wall_network,opening_network
    from dwg_semantic.explicit_opening_binding import common_network
    doc,rules,decisions,recipe=source()
    index=SourceIndex(doc,precision=decisions['settings']['precision_mm'])
    cfg=source_network_config(index,rules,recognition_settings(rules,decisions))
    cfg['host_face_alignment_tolerance_mm']=recipe['tolerance_mm']
    walls,columns,_,segments=wall_network(index,cfg);rows=[]
    opening_network(index,walls,columns,segments,cfg,initial_candidates=rows)
    candidate=rows[0];identity=candidate['id']
    cfg['opening_host_alignment_overrides']={identity:{'tolerance_mm':recipe['tolerance_mm'],'reason':recipe['reason']}}
    x=next(e for e in doc['entities']if e['entity_id']=='A-cap')['start_world']['x']
    y=next(e for e in doc['entities']if e['entity_id']=='A-cap')['start_world']['y']
    other={'id':'independent-aperture','source_entity_ids':['native-leaf'],
           'clearance_footprint':footprint(box(x-200,y+100,x+100,y+200))}
    with pytest.raises(ValueError,match='another source opening'):
        common_network(index,walls+columns,{identity:candidate},{identity:recipe},
                       {**decisions,'source_network':cfg},rows+[other])


def test_derived_material_binding_rejects_current_source_change():
    from dwg_semantic.classifier import attach_automatic_plan
    doc,rules,decisions,recipe=source()
    recognition,_=build(doc,rules,decisions,recipe)
    cap=next(e for e in doc['entities']if e['entity_id']=='A-cap')
    for key in('start_world','end_world'):cap[key]['x']+=.01
    with pytest.raises(ValueError):
        attach_automatic_plan({'components':{},'counts':{}},doc,rules,decisions=recognition)


@pytest.mark.parametrize('mode',['native_t_jamb','extended_t_jamb'])
@pytest.mark.parametrize('offset',[1e-8,-1e-8])
def test_complete_opposed_cap_uses_original_endpoints_instead_of_outside_intersection(mode,offset):
    doc,rules,decisions,recipe=source(gap=.97 if mode=='extended_t_jamb'else 0)
    if mode=='native_t_jamb':recipe.pop('maximum_extension_mm');recipe['mode']=mode
    base=next(e for e in doc['entities']if e['entity_id']=='A-cap')['start_world']['y']
    for e in doc['entities']:
        if not e.get('entity_id','').startswith('T-'):continue
        for key in('start_world','end_world'):
            p=e[key];p['y']=base+(0 if p['y']<base else 350)+offset
    _,auto=build(doc,rules,decisions,recipe)
    door=next(r for r in auto['door_assemblies']if r.get('native_endcap_throat_evidence'))
    proof=door['native_endcap_throat_evidence']['opposed_source_constructor']
    assert proof['kind']=='complete_finite_source_cap_endpoints'
    assert set(proof['endpoint_parameters'])=={0,1}
    assert proof['source_coordinates_modified']is False


def test_full_opposed_cap_cannot_adopt_a_physically_shifted_normal_band():
    doc,rules,decisions,recipe=source()
    base=next(e for e in doc['entities']if e['entity_id']=='A-cap')['start_world']['y']
    for e in doc['entities']:
        if not e.get('entity_id','').startswith('T-'):continue
        for key in('start_world','end_world'):
            p=e[key];p['y']=base+(0 if p['y']<base else 350)+10
    with pytest.raises(ValueError):build(doc,rules,decisions,recipe)


@pytest.mark.parametrize('angle',[0,90,53.13010235415598])
def test_finite_material_interval_does_not_need_a_remote_native_closing_edge(angle):
    doc,rules,decisions,recipe=source(angle=angle)
    doc['entities']=[e for e in doc['entities']if e.get('entity_id')!='A-back']
    _,auto=build(doc,rules,decisions,recipe)
    door=next(r for r in auto['door_assemblies']if r.get('native_endcap_throat_evidence'))
    construction=door['native_endcap_throat_evidence']['source_material_constructions'][0]
    assert construction['finite_interval_cutback']['role']=='internal_proof_limit_not_physical_model_boundary'
    assert abs(Polygon(door['clearance_footprint']['outer']).area-(1260-.97)*350)<.08


@pytest.mark.parametrize('near,size',[(True,20),(False,20),(False,.002)])
def test_remote_open_source_cannot_hide_any_closed_native_inner_contour(near,size):
    doc,rules,decisions,recipe=source()
    cap=next(e for e in doc['entities']if e.get('entity_id')=='A-cap')
    x=cap['start_world']['x']-(40 if near else 700);y=cap['start_world']['y']+100
    doc['entities']=[e for e in doc['entities']if e.get('entity_id')!='A-back']
    doc['entities'].append({'type':'LWPOLYLINE','layer':'WALL','entity_id':'native-inner','handle':'native-inner',
        'owner_block':'*Model_Space','closed':True,'vertices_world':[
            {'x':x+dx,'y':y+dy,'z':0}for dx,dy in[(0,0),(size,0),(size,size),(0,size)]]})
    with pytest.raises(ValueError):build(doc,rules,decisions,recipe)
