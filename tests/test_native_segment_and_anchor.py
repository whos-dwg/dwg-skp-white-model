"""Source-only material and subsegment choices; no CAD/SKP or native writer."""
from copy import deepcopy

import pytest
from shapely.geometry import Polygon
from shapely.ops import unary_union

from dwg_semantic.modeling import prepare_model
from test_automatic_plan_recognition import line,rect
from test_common_arrangement import fixture,build


def anchor_case():
    rows=[line('outer-h','W',(1000,0),(0,0)),line('inner-h','W',(1000,120),(120,120)),
          line('end','W',(1000,0),(1000,120)),line('outer-v','W',(0,1000),(0,0)),
          line('inner-v','W',(120,1000),(120,120)),rect('far','W',5000,0,5500,120)]
    doc={'intake':{'units':'mm','scale_to_mm':1,'source_path':'synthetic.dwg','source_sha256':'a'*64},'entities':rows}
    def candidate(key,sources,outer):return {'id':key,'category':'architectural_wall','source_layer':'W',
        'source_entity_ids':sources,'footprint':{'outer':outer,'holes':[]}}
    cls={'automatic_plan':{'wall_materials':[
        candidate('H',['outer-h','inner-h','end','inner-v'],[[120,0],[1000,0],[1000,120],[120,120]]),
        candidate('V',['inner-h','outer-v','inner-v'],[[0,120],[120,120],[120,1000],[0,1000]])]}}
    decisions={'layer_mapping':{'W':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True}},
        'object_overrides':{k:{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True,
            'reason':'Retain this exact source-bound host; replace its material constructor.'}for k in ('H','V')}}
    for key,anchor in [('H','outer-h'),('V','inner-v')]:
        decisions['object_overrides'][key]['source_construction']={'method':'directed_line_strip_v1',
            'source_entity_id':anchor,'side':'right','thickness_mm':120,'precision_mm':.01}
    decisions['object_overrides']['H']['source_construction']['boundary_source_entity_ids']=['outer-v']
    return doc,cls,decisions


def test_candidate_anchor_replaces_material_without_retiring_host_or_sources():
    doc,cls,decisions=anchor_case();before=deepcopy((doc,cls,decisions))
    result=prepare_model(doc,cls,decisions)
    assert not result['blockers'],result['blockers']
    groups={g['id']:g for g in result['groups']}
    assert {'H','V','far'}==set(groups)
    material=unary_union([Polygon(groups[k]['outer'])for k in ('H','V')])
    assert material.area==pytest.approx(1000*120+880*120)
    assert Polygon(groups['H']['outer']).intersection(Polygon(groups['V']['outer'])).area==0
    assert groups['H']['source_entity_ids']==[*cls['automatic_plan']['wall_materials'][0]['source_entity_ids'],'outer-v']
    assert groups['V']['source_entity_ids']==cls['automatic_plan']['wall_materials'][1]['source_entity_ids']
    assert before==(doc,cls,decisions)
    changed=deepcopy(doc);changed['entities'][0]['start']['x']+=200
    refreshed=prepare_model(changed,cls,decisions)
    assert not refreshed['blockers'],refreshed['blockers']
    assert next(g for g in refreshed['groups']if g['id']=='H')['area_mm2']==pytest.approx(1200*120)
    assert next(g for g in refreshed['groups']if g['id']=='far')==groups['far']


@pytest.mark.parametrize('mutation',['wrong_anchor','missing_reason','layer_choice','missing_source','invalid_spec'])
def test_candidate_anchor_requires_its_own_native_source_and_exact_intent(mutation):
    doc,cls,decisions=anchor_case()
    if mutation=='wrong_anchor':decisions['object_overrides']['H']['source_construction']['source_entity_id']='far'
    elif mutation=='missing_reason':decisions['object_overrides']['H']['reason']=' '
    elif mutation=='layer_choice':
        decisions['layer_mapping']['W']['source_construction']=decisions['object_overrides']['H'].pop('source_construction')
    elif mutation=='missing_source':doc['entities']=[e for e in doc['entities']if e['entity_id']!='outer-h']
    else:decisions['object_overrides']['H']['source_construction']=[]
    before=deepcopy((doc,cls,decisions));result=prepare_model(doc,cls,decisions)
    assert result['blockers']
    assert not any(g['id']=='H'for g in result['groups'])
    assert before==(doc,cls,decisions)


@pytest.mark.parametrize('missing_host',[False,True])
def test_two_openings_keep_exact_host_after_first_cut_without_inventing_a_missing_host(missing_host):
    doc,cls,decisions=anchor_case()
    doc['entities'] += [rect('D1','O',100,0,200,120),rect('D2','O',600,0,700,120)]
    decisions['layer_mapping']['O']={'category':'opening','height_mm':1900,'footprint_confirmed':True}
    decisions['object_overrides'].update({'D1':{'host_ids':['H']},'D2':{'host_ids':['absent'if missing_host else'H']}})
    result=prepare_model(doc,cls,decisions)
    if missing_host:
        assert any(r['code']=='opening_hosts_unresolved'and r['entity_id']=='D2'for r in result['blockers'])
        return
    assert not result['blockers'],result['blockers']
    assert {o['id']for o in result['opening_audit']}=={'D1','D2'}
    hosts=[g for g in result['groups']if g.get('automatic_recognition_id')=='H']
    assert all('H'in g['host_lineage_ids']for g in hosts)
    assert sum(g['area_mm2']*g['height_mm']for g in hosts)==pytest.approx(120000*3200-2*100*120*1900)
    assert result['final_source_accounting']['all_accounted']


def polyline_fixture():
    from dwg_semantic.explicit_opening_binding import native_polyline_segment_selector
    doc,rules,decisions,recipe=fixture()
    by_id={e['entity_id']:e for e in doc['entities']}
    # One original U polyline replaces three fixture source LINEs. It remains
    # one parent in the document and in every binding/dependency proof.
    route=[by_id['A-bottom']['start_world'],by_id['A-cap']['start_world'],
           by_id['A-cap']['end_world'],by_id['A-top']['end_world']]
    parent={k:deepcopy(v)for k,v in by_id['A-cap'].items()if k not in ('start_world','end_world','start','end')}
    parent.update(entity_id='native-U',handle='native-U',type='LWPOLYLINE',closed=False,
        vertices_world=deepcopy(route),bulges=[0]*4,instance_path='fixture-placement',transform_world=[1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1])
    doc['entities']=[e for e in doc['entities']if e['entity_id']not in ('A-bottom','A-cap','A-top')]+[parent]
    recipe['anchor_cap_source_entity_id']=native_polyline_segment_selector(doc,'native-U',1)
    recipe['anchor_side_source_entity_ids']=[native_polyline_segment_selector(doc,'native-U',n)for n in (0,2)]
    return doc,rules,decisions,recipe


def test_native_polyline_segments_bind_parent_and_recompute_from_changed_coordinates():
    doc,rules,decisions,recipe=polyline_fixture();before=deepcopy((doc,decisions,recipe))
    bound,automatic=build(doc,rules,decisions,recipe)
    door=next(d for d in automatic['door_assemblies']if d.get('native_endcap_throat_evidence'))
    proof=door['native_endcap_throat_evidence']
    segments=proof['native_segment_selectors']
    assert len([s for s in segments if s['source_entity_id']=='native-U'])==3
    assert 'native-U'in proof['native_source_entity_ids']
    assert not any(e['type']=='LINE'and e['entity_id'].startswith('native-U')for e in doc['entities'])
    assert before==(doc,decisions,recipe)
    changed=deepcopy(doc)
    parent=next(e for e in changed['entities']if e['entity_id']=='native-U')
    for n in (0,3):parent['vertices_world'][n]['x']-=100
    back=next(e for e in changed['entities']if e['entity_id']=='A-back')
    for key in ('start_world','end_world'):back[key]['x']-=100
    new_bound,new_auto=build(changed,rules,decisions,recipe)
    new_door=next(d for d in new_auto['door_assemblies']if d.get('native_endcap_throat_evidence'))
    assert Polygon(new_door['clearance_footprint']['outer']).equals(Polygon(door['clearance_footprint']['outer']))
    assert new_bound!=bound
    from dwg_semantic.classifier import attach_automatic_plan
    with pytest.raises(ValueError):attach_automatic_plan({'components':{},'counts':{}},changed,rules,decisions=bound)


@pytest.mark.parametrize('mutation',['index','curve','vertices','instance','transform','duplicate','nonplanar','ambiguous_parent'])
def test_wrong_curved_or_changed_segment_sources_are_rejected(mutation):
    doc,rules,decisions,recipe=polyline_fixture()
    parent=next(e for e in doc['entities']if e['entity_id']=='native-U')
    if mutation=='index':recipe['anchor_cap_source_entity_id']['segment_index']=99
    elif mutation=='curve':parent['bulges'][1]=.5
    elif mutation=='vertices':parent['vertices_world'].insert(1,deepcopy(parent['vertices_world'][1]))
    elif mutation=='instance':parent['instance_path']='other-placement'
    elif mutation=='transform':parent['transform_world'][-2]=10
    elif mutation=='duplicate':recipe['anchor_side_source_entity_ids'][0]=deepcopy(recipe['anchor_cap_source_entity_id'])
    elif mutation=='nonplanar':parent['vertices_world'][1]['z']+=10
    else:
        other=deepcopy(parent);other['vertices_world'][0]['x']-=1
        doc['entities'].append(other)
    before=deepcopy((doc,decisions,recipe))
    with pytest.raises(ValueError):build(doc,rules,decisions,recipe)
    assert before==(doc,decisions,recipe)
