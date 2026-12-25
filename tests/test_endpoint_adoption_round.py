from copy import deepcopy
import pytest
from shapely.affinity import rotate,scale,translate
from shapely.geometry import LineString,box
from dwg_semantic.plan_geometry import SourceIndex,footprint,shape_of
from dwg_semantic.local_topology import endpoint_adoption_proposals,verify_endpoint_adoption


def fixture(angle=0,mirror=False,width=173,gap=73):
    def tx(p):return translate(rotate(scale(p,xfact=-1 if mirror else 1,origin=(0,0)),angle,origin=(0,0)),xoff=12453,yoff=-61821)
    entities=[]
    for n,line in enumerate([LineString([(0,0),(1700,0)]),LineString([(0,width),(1700,width)]),LineString([(1700+gap,0),(1700+gap,width)])]):
        a,b=list(tx(line).coords)
        entities.append({'entity_id':f'f::{n}','type':'LINE','layer':'wall','start_world':dict(x=a[0],y=a[1],z=0),'end_world':dict(x=b[0],y=b[1],z=0)})
    doc={'entities':entities};material={'id':'wall','source_entity_ids':['f::0','f::1'],'footprint':footprint(tx(box(0,0,1700,width)))}
    return doc,material,tx(box(1700,0,1700+gap,width))


@pytest.mark.parametrize('angle,mirror,width,gap',[(0,False,173,73),(31,True,231,99),(-113,False,87,47),(90,True,307,123)])
def test_endcap_requires_actual_matching_native_closing_line(angle,mirror,width,gap):
    doc,material,addition=fixture(angle,mirror,width,gap);before=deepcopy(doc);index=SourceIndex(doc)
    result=endpoint_adoption_proposals(index,list(index.by_id),[material],maximum_extension_mm=250)
    assert len(result['candidates'])==1,result
    evidence=result['candidates'][0]
    from shapely import set_precision
    expected=set_precision(addition,index.precision).difference(set_precision(shape_of(material),index.precision))
    assert shape_of(evidence).symmetric_difference(expected).area<.01
    assert verify_endpoint_adoption(index,evidence,material)['cap_source_id']=='f::2'
    assert doc==before and evidence['requires_review']


@pytest.mark.parametrize('change',['missing','longer','lateral','other_plane','void','changed_support'])
def test_endcap_refuses_unsupported_or_changed_evidence(change):
    doc,material,addition=fixture();index=SourceIndex(doc)
    evidence=endpoint_adoption_proposals(index,list(index.by_id),[material],maximum_extension_mm=250)['candidates'][0]
    forbidden=[]
    if change=='missing':doc['entities'].pop()
    elif change=='longer':doc['entities'][-1]['end_world']['y']+=15
    elif change=='lateral':
        for name in ['start_world','end_world']:doc['entities'][-1][name]['y']+=10
    elif change=='other_plane':
        for name in ['start_world','end_world']:doc['entities'][-1][name]['z']=30
    elif change=='void':forbidden=[{'footprint':footprint(addition)}]
    else:doc['entities'][0]['start_world']['x']+=2
    with pytest.raises(ValueError):verify_endpoint_adoption(SourceIndex(doc),evidence,material,forbidden=forbidden)


def test_sync_retains_adopted_endcap_and_tracks_its_source_dependency(tmp_path):
    from test_model_sync import case,native,poly
    from dwg_semantic.cad_model import normalized_model
    from dwg_semantic.model_sync import build_model_sync_plan
    from dwg_semantic.component_index import record_dependencies
    from dwg_semantic.live_repair import LiveRepairError
    c=case(tmp_path)
    cap={'type':'LINE','handle':'END','source_handle':'END','owner_block':'*Model_Space','layer':'A-WALL','original_layer':'A-WALL','effective_layer':'A-WALL',
        'start_world':dict(x=4073,y=0,z=0),'end_world':dict(x=4073,y=200,z=0)}
    c['raw']['entities'].append(cap);c['doc']=normalized_model(native(c),c['doc']);index=SourceIndex(c['doc'])
    wall=c['live']['entities'][0];key=wall['provenance']['source_entity_ids'][0];capkey=c['doc']['entities'][-1]['entity_id']
    candidate={'id':wall['group_id'],'source_entity_ids':[key],'footprint':wall['footprint']}
    evidence=endpoint_adoption_proposals(index,[key,capkey],[candidate],maximum_extension_mm=250)['candidates'][0]
    wall['footprint']=deepcopy(evidence['replacement_footprint']);wall['volume_mm3']=4073*200*3000
    wall['provenance'].update(outer=deepcopy(wall['footprint']['outer']),source_endpoint_evidence=evidence)
    plan=build_model_sync_plan(c['doc'],native(c),c['live']);assert plan['status']=='up_to_date'
    current={r['entity_id']:r for r in c['doc']['entities']}
    records=record_dependencies(c['live'],current,current)
    assert any(capkey in r['sources'] and wall['entity_id']in r['entity_ids']for r in records.values()if r['kind']=='family')
    rows=deepcopy(c['raw']['entities']);rows[1]=poly('W2',10000,3000)
    assert [r['group_id']for r in build_model_sync_plan(c['doc'],native(c,rows),c['live'])['targets']]==['W2']
    rows[-1]['end_world']['x']+=5
    with pytest.raises(LiveRepairError,match='牆端'):build_model_sync_plan(c['doc'],native(c,rows),c['live'])
