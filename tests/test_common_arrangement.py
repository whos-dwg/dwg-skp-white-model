"""Independent geometry expectations and public construction regressions."""
from copy import deepcopy
from pathlib import Path
import json

import pytest
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from dwg_semantic.canonical_arrangement import (CanonicalArrangement, region_rows,
    intersection, point, finite_boundary_support, native_faces, digest)
from dwg_semantic.explicit_opening_binding import bind_native_endcap_throat_recipes
from dwg_semantic.classifier import attach_automatic_plan


def test_joint_intersection_is_labelled_before_rounding():
    rows=[{'id':'native','role':'native','coordinates':[[0,0],[.03,.02]]},
          {'id':'guide','role':'verified_guide','coordinates':[[-.01,.01],[.04,.01]]}]
    hit, t, s=intersection(*rows[0]['coordinates'],*rows[1]['coordinates'])
    assert [str(x)for x in hit]==['3/200','1/100']
    a=CanonicalArrangement(rows,.01,context={'test':'joint'})
    common=set(a.routes['native'])&set(a.routes['guide'])
    assert common and point([.02,.01])in common
    # The common node bends the source chain explicitly; it is not described
    # as still lying on the original mathematical cap.
    assert a.line('native').distance(a.line('guide'))==0


@pytest.mark.parametrize('offset',[(0,0),(1234567.891,-8765432.109)])
def test_hole_and_material_are_classified_from_same_cells(offset):
    x,y=offset
    host=Polygon([(x,y),(x+100,y),(x+100,y+40),(x,y+40)],
                 [[(x+10,y+10),(x+20,y+10),(x+20,y+20),(x+10,y+20)]])
    air=box(x+100,y,x+200,y+40)
    rows=region_rows('host',host,role='source_material',source_ids=['outer','inner'],constructor={})
    rows+=region_rows('air',air,role='verified_air',source_ids=['cap'],constructor={})
    a=CanonicalArrangement(rows,.01,context={'test':'holes'})
    h=a.region('host',host);opening=a.region('air',air)
    assert len(h.interiors)==1
    assert not set(a.cell_ids(h))&set(a.cell_ids(opening))
    assert not set(a.cell_ids(h))&set(a.cell_ids(Polygon(h.interiors[0])))


def test_precision_cannot_delete_a_native_void():
    p=Polygon([(0,0),(10,0),(10,10),(0,10)],
              [[(5.001,5.001),(5.002,5.001),(5.002,5.002),(5.001,5.002)]])
    with pytest.raises(ValueError,match='collapsed|ring|void'):
        a=CanonicalArrangement(region_rows('m',p,role='native',source_ids=['a'],constructor={}),.01,context={})
        a.region('m',p)


@pytest.mark.parametrize('a,b',[([[0,0],[1,0]],[[2,-1],[2,1]]),
                                ([[0,0],[2,0]],[[1,1],[1,2]])])
def test_partial_native_support_does_not_become_an_extension(a,b):
    with pytest.raises(ValueError,match='finite'): intersection(*a,*b)


FIXTURE=Path(__file__).parent/'fixtures/common-arrangement'


def fixture():
    return [json.loads((FIXTURE/name).read_text(encoding='utf-8'))for name in
            ('source.json','rules.json','decisions.json','recipe.json')]


def unequal_side_fixture(angle=0,*,hole=False):
    import math
    doc,rules,decisions,recipe=fixture()
    entities={e['entity_id']:e for e in doc['entities']}
    x=entities['A-cap']['start_world']['x'];y=entities['A-cap']['start_world']['y']
    left=entities['A-bottom']['start_world']['x']
    def p(a,b):return {'x':a,'y':b,'z':0}
    entities['A-top']['end_world']=p(x-150,y+350)
    entities['A-back'].update(start_world=p(x-150,y+350),end_world=p(x-150,y+150))
    for name,a,b in [('inner-cross',(x-150,y+150),(left,y+150)),
                     ('inner-end',(left,y+150),(left,y))]:
        doc['entities'].append({'entity_id':name,'handle':name,'type':'LINE','layer':'WALL',
            'owner_block':'*Model_Space','start_world':p(*a),'end_world':p(*b)})
    if hole:
        doc['entities'].append({'entity_id':'native-hole','handle':'native-hole','type':'LWPOLYLINE',
            'layer':'WALL','owner_block':'*Model_Space','closed':True,
            'vertices_world':[p(x+dx,y+dy)for dx,dy in [(-40,100),(-20,100),(-20,200),(-40,200)]]})
    c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle));cache={}
    def transform(v):
        if isinstance(v,dict):
            if 'x'in v and 'y'in v:
                key=(v['x'],v['y']);a,b=key
                cache.setdefault(key,(a*c-b*s+123456.125,a*s+b*c-765432.75))
                return {**v,'x':cache[key][0],'y':cache[key][1]}
            return {k:transform(t)for k,t in v.items()}
        if isinstance(v,list):return [transform(t)for t in v]
        return v
    return transform(doc),rules,decisions,recipe


@pytest.mark.parametrize('angle',[0,90,180,53.13010235415598])
def test_unequal_native_sides_prove_one_common_finite_material_interval(angle):
    from dwg_semantic.modeling import prepare_model
    doc,rules,decisions,recipe=unequal_side_fixture(angle)
    decisions,auto=build(doc,rules,decisions,recipe)
    door=next(r for r in auto['door_assemblies']if r.get('native_endcap_throat_evidence'))
    assert abs(Polygon(door['clearance_footprint']['outer']).area-1260*350)<.03
    choices={'source_sha256':doc['intake']['source_sha256'],'recognition':decisions,
        'object_overrides':{'native-door-container':{'category':'reference','reason':'Synthetic placed container'}},
        'layer_mapping':{'WALL':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
                         'DOOR':{'category':'opening','height_mm':1900,'footprint_confirmed':True}}}
    payload=prepare_model(doc,{'automatic_plan':auto},choices)
    assert not payload['blockers'],payload['blockers']
    from dwg_semantic.shared_geometry_contract import sync_family_profile
    keys={k for row in payload['groups']for k in row['source_entity_ids']}
    refreshed=sync_family_profile(doc,rules,choices,payload['groups'],keys,'architectural_wall','WALL')
    assert refreshed and refreshed['material'].area>0


def test_common_interval_does_not_cross_or_fill_a_native_inner_void():
    with pytest.raises(ValueError):build(*unequal_side_fixture(hole=True))


def build(doc,rules,decisions,recipe):
    decisions=bind_native_endcap_throat_recipes(doc,rules,decisions,[recipe])
    classification={'components':{},'counts':{}}
    attach_automatic_plan(classification,doc,rules,decisions=decisions)
    return decisions,classification['automatic_plan']


def test_public_builder_classifier_share_current_material_and_air():
    doc,rules,decisions,recipe=fixture()
    decisions,auto=build(doc,rules,decisions,recipe)
    door=next(d for d in auto['door_assemblies']if d.get('native_endcap_throat_evidence'))
    proof=door['native_endcap_throat_evidence']
    assert proof['schema']=='dwg-native-opening-construction-v2'
    assert abs(door['host_audit']['wall_thickness_mm']-350)<.001
    assert set(door['host_audit']['host_ids'])<=set(r['id']for r in auto['wall_materials']+auto['columns'])
    assert set(proof['air_cell_ids']).isdisjoint(proof['material_cell_ids'])
    material=unary_union([Polygon(r['footprint']['outer'],r['footprint'].get('holes',[]))for r in auto['wall_materials']+auto['columns']])
    air=Polygon(door['clearance_footprint']['outer'])
    assert material.intersection(air).area==0


@pytest.mark.parametrize('change',['geometry','decision','footprint','contract','legacy'])
def test_stale_or_forged_proposals_are_rejected(change):
    doc,rules,decisions,recipe=fixture()
    decisions=bind_native_endcap_throat_recipes(doc,rules,decisions,[recipe])
    spec=next(r['native_endcap_throat']for r in decisions['source_network']['opening_host_alignment_overrides'].values())
    if change=='geometry':doc['entities'][0]['start_world']['x']+=1
    if change=='decision':decisions['opening_height_mm']=1900
    if change=='footprint':spec['footprint']['outer'][0][0]+=.01
    if change=='contract':spec['canonical_contract_sha256']='0'*64
    if change=='legacy':spec['source_footprint_override_binding']['schema']='dwg-source-opening-override-binding-v1'
    with pytest.raises(ValueError):
        attach_automatic_plan({'components':{},'counts':{}},doc,rules,decisions=decisions)


def transformed_fixture(angle=0,offset=(0,0),rename=False):
    import math
    doc,rules,decisions,recipe=fixture()
    c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
    cache={}
    def transform(v):
        if isinstance(v,dict):
            if 'x'in v and 'y'in v:
                key=(v['x'],v['y']);x,y=key
                cache.setdefault(key,(x*c-y*s+offset[0],x*s+y*c+offset[1]))
                a,b=cache[key]
                return {**v,'x':a,'y':b}
            return {k:transform(x)for k,x in v.items()}
        if isinstance(v,list):return [transform(x)for x in v]
        return v
    doc=transform(doc)
    if rename:
        for e in doc['entities']:e['layer']={'WALL':'opaque-q','DOOR':'portal-r'}.get(e['layer'],e['layer'])
        rules['layer_semantics']['architectural_wall']=['opaque-q']
        rules['plan_recognition']['source_network_layer_terms']={'door':['portal-r']}
    return doc,rules,decisions,recipe


@pytest.mark.parametrize('angle,offset,rename',[(0,(0,0),False),(90,(0,0),True),
    (180,(1234567.125,-7654321.75),True),(53.13010235415598,(20000.25,30000.5),False)])
def test_public_cross_conditions(angle,offset,rename):
    doc,rules,decisions,recipe=transformed_fixture(angle,offset,rename)
    decisions,auto=build(doc,rules,decisions,recipe)
    bound=[r for r in auto['door_assemblies']if r.get('native_endcap_throat_evidence')]
    assert len(bound)==1
    proof=bound[0]['native_endcap_throat_evidence']
    assert set(proof['air_cell_ids']).isdisjoint(proof['material_cell_ids'])
    # Independent source truth: full 1260 by 350 band. Canonical movement is
    # measured, rather than describing rounded coordinates as original ones.
    assert abs(Polygon(bound[0]['clearance_footprint']['outer']).area-1260*350)<.02


@pytest.mark.parametrize('change',['back','side','cap','wrong_role','hole','plane'])
def test_public_native_invalid_geometry_cannot_be_repaired_by_the_contract(change):
    doc,rules,decisions,recipe=fixture()
    if change=='back':doc['entities']=[e for e in doc['entities']if e['entity_id']!='A-back']
    if change=='side':doc['entities']=[e for e in doc['entities']if e['entity_id']!='A-top']
    if change=='cap':
        e=next(e for e in doc['entities']if e['entity_id']=='A-cap')
        e['start_world']['y']+=60;e['end_world']['y']-=60
    if change=='wrong_role':recipe['opposed_face_source_entity_id']='native-leaf'
    if change=='hole':
        base=doc['entities'][0]['start_world']
        doc['entities'].append({'type':'LWPOLYLINE','layer':'WALL','owner_block':'*Model_Space',
            'entity_id':'inner','handle':'inner','closed':True,'vertices_world':[
                {'x':base['x']+dx,'y':base['y']+dy,'z':0}for dx,dy in[(500,100),(600,100),(600,200),(500,200)]]})
    if change=='plane':
        e=next(e for e in doc['entities']if e['entity_id']=='A-top')
        e['start_world']['z']=200;e['end_world']['z']=200
    with pytest.raises(ValueError):bind_native_endcap_throat_recipes(doc,rules,decisions,[recipe])


def prepared_fixture():
    from dwg_semantic.modeling import prepare_model
    doc,rules,decisions,recipe=fixture()
    for e in doc['entities']:e['source_file']='synthetic.dwg';e['source_handle']=e['handle']
    recognition,auto=build(doc,rules,decisions,recipe)
    choices={'source_sha256':doc['intake']['source_sha256'],'recognition':recognition,
        'object_overrides':{'native-door-container':{'category':'reference',
            'reason':'Synthetic assembly container; its placed native leaf and swing provide the modeled opening'}},
        'layer_mapping':{'WALL':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
                         'DOOR':{'category':'opening','height_mm':1900,'footprint_confirmed':True}}}
    classification={'automatic_plan':auto}
    payload=prepare_model(doc,classification,choices)
    return doc,rules,choices,auto,payload


def test_public_preparer_preserves_contract_and_actual_opening_clearance():
    doc,rules,choices,auto,payload=prepared_fixture()
    assert payload['blockers']==[],payload['blockers']
    assert len(payload['opening_audit'])==1
    opening=Polygon(payload['opening_audit'][0]['clearance_footprint']['outer'])
    for g in payload['groups']:
        assert g.get('source_planar_contract')
        p=Polygon(g['outer'],g['holes'])
        if g['base_z_mm']<1900:assert p.intersection(opening).area==0


def test_sync_consumes_same_current_source_constructors_and_preserves_vertical_domain():
    from dwg_semantic.shared_geometry_contract import sync_family_profile,local_scope_guard
    doc,rules,choices,auto,payload=prepared_fixture()
    proofs=payload['groups']
    keys={k for r in proofs for k in r['source_entity_ids']}
    refreshed=sync_family_profile(doc,rules,choices,proofs,keys,'architectural_wall','WALL')
    assert refreshed
    expected=unary_union([Polygon(g['outer'],g['holes'])for g in proofs])
    assert refreshed['material'].equals(expected)
    with pytest.raises(ValueError,match='scope was not expanded'):
        local_scope_guard(proofs,{'A-cap'})
    local_scope_guard(proofs,set(refreshed['current_native_entities']))


@pytest.mark.parametrize('name',['micro','compound'])
def test_previous_independent_valid_regressions_are_not_replaced_by_easy_positives(name):
    frozen=json.loads((FIXTURE/(name+'.json')).read_text(encoding='utf-8'))
    doc,rules,decisions,recipe=(frozen[k]for k in('source','rules','decisions','recipe'))
    choices,auto=build(doc,rules,decisions,recipe)
    native=[r for r in auto['door_assemblies']if r.get('native_endcap_throat_evidence')]
    assert len(native)==1
    truth=frozen['independent_truth']
    expected=Polygon(truth['expected_throat'])
    actual=Polygon(native[0]['clearance_footprint']['outer'])
    precision=decisions['settings']['precision_mm']
    assert actual.hausdorff_distance(expected)<=precision*2
    assert len(actual.interiors)==len(expected.interiors)
