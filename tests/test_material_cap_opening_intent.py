"""A bound interpretation separates the wall hole from reference inner frames."""
from copy import deepcopy
import math
import pytest
from shapely.geometry import Polygon
from dwg_semantic.classifier import attach_automatic_plan
from dwg_semantic.explicit_opening_binding import bind_native_endcap_throat_recipes
from dwg_semantic.modeling import prepare_model
from test_common_arrangement import fixture


def framed_fixture():
    doc,rules,recognition,recipe=fixture();rows={e['entity_id']:e for e in doc['entities']}
    old=rows['native-swing']['center_world'];ox,oy=old['x'],old['y'];new_x=ox+50;radius=1160
    leaf=rows['native-leaf']
    for p in leaf['vertices_world']:
        p['x']+=50;p['y']=oy+(p['y']-oy)*radius/1260
    swing=rows['native-swing']
    for field in ('center_world','start_world','end_world'):
        p=swing[field];p['x']=new_x+(p['x']-ox)*radius/1260;p['y']=oy+(p['y']-oy)*radius/1260
    for p in swing['curve_points_world']:
        p['x']=new_x+(p['x']-ox)*radius/1260;p['y']=oy+(p['y']-oy)*radius/1260
    swing['radius']=swing['radius_mm']=radius
    y0,y1=rows['A-cap']['start_world']['y'],rows['A-cap']['end_world']['y']
    cap_a=rows['A-cap']['start_world']['x'];cap_b=rows['T-face']['start_world']['x']
    for identity,x,inner in [('reference-a',cap_a,cap_a+50),('reference-b',cap_b,cap_b-50)]:
        doc['entities'].append({'entity_id':identity,'handle':identity,'type':'LWPOLYLINE','closed':False,'layer':'A-BEAM',
            'owner_block':'*Model_Space','vertices_world':[{'x':a,'y':b,'z':0}for a,b in [(x,y0),(inner,y0),(inner,y1),(x,y1)]],
            'bulges':[0]*4})
    c={'components':{},'counts':{}};attach_automatic_plan(c,doc,rules,recognition)
    target=next(r['id']for r in c['automatic_plan']['door_assemblies']if 'native-leaf'in r['source_entity_ids'])
    recipe['wall_opening_extent']={'schema':'dwg-material-cap-opening-extent-v1','candidate_id':target,
        'material_source_entity_ids':['A-cap','A-bottom','A-top','T-face'],
        'inner_frame_source_entity_ids':['reference-a','reference-b'],'inner_frame_span_mm':1160,
        'interpretation':'material_caps_define_wall_opening_inner_frames_are_reference',
        'intent_reference':'generic-job/intent.json#one-opening','reason':'Wall-end envelope is the wall opening; the smaller inner frames remain 2D reference.'}
    job={'source_sha256':doc['intake']['source_sha256'],'recognition':recognition,
        'object_overrides':{'native-door-container':{'category':'reference','reason':'Placed source container.'}},
        'layer_mapping':{'WALL':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
            'DOOR':{'category':'opening','height_mm':1900,'footprint_confirmed':True},
            'A-BEAM':{'category':'reference','reason':'Source inner frames only.'}}}
    return doc,rules,job,recipe,target


def test_explicit_material_cap_intent_preserves_inner_frame_span_and_full_air_without_larger_tolerance():
    doc,rules,job,recipe,target=framed_fixture();before=deepcopy((doc,job,recipe))
    legacy=deepcopy(recipe);legacy.pop('wall_opening_extent')
    with pytest.raises(ValueError):bind_native_endcap_throat_recipes(doc,rules,job,[legacy])
    bound=bind_native_endcap_throat_recipes(doc,rules,job,[recipe])
    assert 'source_network'not in bound and 'source_network'in bound['recognition']
    override=bound['recognition']['source_network']['opening_host_alignment_overrides'][target]
    assert override['tolerance_mm']==recipe['tolerance_mm']
    classification={'components':{},'counts':{}};attach_automatic_plan(classification,doc,rules,bound['recognition'])
    door=next(r for r in classification['automatic_plan']['door_assemblies']if r['id']==target)
    assert door['leaf_span_mm']==pytest.approx(1160)
    assert Polygon(door['clearance_footprint']['outer']).area==pytest.approx(1260*350)
    intent=door['native_endcap_throat_evidence']['wall_opening_extent']
    assert intent['measured_inner_frame_span_mm']==pytest.approx(1160)
    assert intent['material_from_reference_frames']is False
    payload=prepare_model(doc,classification,bound)
    assert not payload['blockers'],payload['blockers']
    assert payload['opening_audit'][0]['height_mm']==1900
    assert before==(doc,job,recipe)
    stale=deepcopy(doc);frame=next(e for e in stale['entities']if e['entity_id']=='reference-a')
    for n in (1,2):frame['vertices_world'][n]['x']+=1
    with pytest.raises(ValueError):attach_automatic_plan({'components':{},'counts':{}},stale,rules,bound['recognition'])


@pytest.mark.parametrize('change',['candidate','material_sources','inner_span','missing_intent','wrong_frame','frame_context','frame_curve','frame_z'])
def test_material_cap_extent_rejects_unbound_wrong_or_changed_interpretations(change):
    doc,rules,job,recipe,target=framed_fixture();intent=recipe['wall_opening_extent']
    if change=='candidate':intent['candidate_id']='another-opening'
    elif change=='material_sources':intent['material_source_entity_ids']=['A-cap']
    elif change=='inner_span':intent['inner_frame_span_mm']+=20
    elif change=='missing_intent':intent['intent_reference']=''
    elif change=='wrong_frame':intent['inner_frame_source_entity_ids'][1]='A-back'
    elif change=='frame_context':next(e for e in doc['entities']if e['entity_id']=='reference-a')['instance_path']='other-instance'
    elif change=='frame_curve':next(e for e in doc['entities']if e['entity_id']=='reference-a')['bulges'][1]=.2
    else:next(e for e in doc['entities']if e['entity_id']=='reference-a')['vertices_world'][1]['z']=1
    before=deepcopy((doc,job,recipe))
    with pytest.raises(ValueError):bind_native_endcap_throat_recipes(doc,rules,job,[recipe])
    assert before==(doc,job,recipe)
