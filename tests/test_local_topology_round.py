from copy import deepcopy
import math
import pytest
from shapely.affinity import rotate,scale,translate
from shapely.geometry import LineString,box
from dwg_semantic.plan_geometry import SourceIndex,footprint,shape_of
from dwg_semantic.local_topology import local_topology_proposals,verify_local_topology_witness


def fixture(kind,angle=0,mirror=False,width=137):
    def tx(p):return translate(rotate(scale(p,xfact=-1 if mirror else 1,origin=(0,0)),angle,origin=(0,0)),xoff=17234,yoff=-26123)
    if kind=='L':
        lines=[[(0,0),(1700,0)],[(width,width),(1700,width)],[(0,0),(0,2100)],[(width,width),(width,2100)]]
        material=[box(width,0,1700,width),box(0,width,width,2100)];expected=box(0,0,width,width)
    else:
        lines=[[(0,0),(0,1200)],[(width,0),(width,400)],[(width,621),(width,1200)],[(width,400),(950,400)],[(width,573),(1100,573)]]
        material=[box(0,0,width,400),box(0,621,width,1200),box(width,400,950,573)];expected=box(0,400,width,621)
    entities=[]
    for n,coords in enumerate(lines):
        a,b=list(tx(LineString(coords)).coords);entities.append({'entity_id':f'fixture::{n}','type':'LINE','layer':'顧問-材料界',
            'start_world':{'x':a[0],'y':a[1],'z':0},'end_world':{'x':b[0],'y':b[1],'z':0}})
    doc={'entities':entities};index=SourceIndex(doc)
    return doc,index,[{'footprint':footprint(tx(p))}for p in material],tx(expected)


@pytest.mark.parametrize('kind',['L','T'])
@pytest.mark.parametrize('angle,mirror,width',[(0,False,137),(27,True,193),(-109,False,91),(90,True,267)])
def test_local_junctions_derive_source_geometry_across_conditions(kind,angle,mirror,width):
    from shapely import set_precision
    doc,index,materials,expected=fixture(kind,angle,mirror,width);before=deepcopy(doc)
    result=local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=500)
    matches=[r for r in result['candidates']if r['kind'].startswith(kind)]
    assert len(matches)==1,result
    candidate=matches[0]
    from shapely.ops import unary_union
    expected_addition=set_precision(expected,index.precision).difference(set_precision(unary_union([shape_of(r)for r in materials]),index.precision))
    assert shape_of(candidate).symmetric_difference(expected_addition).area<.01
    assert candidate['requires_review']and doc==before and not result['source_coordinates_modified']
    assert verify_local_topology_witness(index,candidate,materials)['id']==candidate['id']


@pytest.mark.parametrize('kind',['L','T'])
def test_openings_and_voids_prevent_source_junction_material_fill(kind):
    _,index,materials,expected=fixture(kind)
    result=local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=500,forbidden=[{'footprint':footprint(expected)}])
    assert not result['candidates']and any(r['status']=='rejected_opening_or_void_conflict'for r in result['rejected'])


def test_a_gap_alone_and_another_source_plane_never_prove_a_T_join():
    doc,index,materials,_=fixture('T');doc['entities']=doc['entities'][1:3];index=SourceIndex(doc)
    assert not local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=500)['candidates']
    doc,index,materials,_=fixture('T');doc['entities'][0]['end_world']['z']=30;index=SourceIndex(doc)
    assert local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=500)['status']=='coplanar_source_evidence_required'


def test_changed_source_witness_cannot_replay_previous_patch():
    doc,index,materials,_=fixture('L');candidate=local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=500)['candidates'][0]
    doc['entities'][0]['start_world']['x']+=2
    with pytest.raises(ValueError):verify_local_topology_witness(SourceIndex(doc),candidate,materials)


@pytest.mark.parametrize('limit',[0,-1,float('nan'),True])
def test_local_scope_must_be_explicit_positive_finite(limit):
    _,index,materials,_=fixture('L')
    with pytest.raises(ValueError):local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=limit)


def test_formal_composite_replays_the_same_source_witness_and_rejects_changed_footprint():
    from dwg_semantic.base_assembly import apply_source_composites
    from dwg_semantic.workflow_io import WorkflowError
    doc,index,materials,_=fixture('L');doc['intake']={'source_sha256':'fixture'}
    witness=local_topology_proposals(index,list(index.by_id),materials,maximum_extension_mm=500)['candidates'][0]
    row={k:deepcopy(witness[k])for k in ['id','category','footprint','source_entity_ids','source_layers']}
    row.update(reason='Current source native inner/outer joint',topology_evidence=witness)
    recipe={'schema':'dwg-source-composites-v1','source_sha256':'fixture','components':[row]}
    c={'automatic_plan':{'wall_materials':[{'id':f'wall-{n}',**r}for n,r in enumerate(materials)]}}
    out=apply_source_composites(doc,deepcopy(c),recipe)
    assert out['automatic_plan']['source_composite_materials'][0]['topology_evidence']==witness
    row['footprint']['outer'][0][0]+=3
    with pytest.raises(WorkflowError):apply_source_composites(doc,deepcopy(c),recipe)


def test_sync_revalidates_adopted_topology_without_filling_changed_gap(tmp_path):
    from test_model_sync import case,native
    from dwg_semantic.cad_model import normalized_model
    from dwg_semantic.live_repair import LiveRepairError
    from dwg_semantic.model_sync import build_model_sync_plan
    c=case(tmp_path);doc,index,materials,_=fixture('L')
    for n,e in enumerate(doc['entities']):
        e.pop('entity_id');e.update(handle='J'+str(n),source_handle='J'+str(n),owner_block='*Model_Space',original_layer=e['layer'],effective_layer=e['layer'])
    c['raw']['entities']+=doc['entities'];c['doc']=normalized_model(native(c),c['doc']);index=SourceIndex(c['doc'])
    keys=[e['entity_id']for e in c['doc']['entities']if e['source_handle'].startswith('J')]
    witness=local_topology_proposals(index,keys,materials,maximum_extension_mm=500)['candidates'][0]
    row=deepcopy(c['live']['entities'][0]);row.update(entity_id='entity:250',group_id='joint',footprint=witness['footprint'],volume_mm3=shape_of(witness).area*3000,tag='顧問-材料界')
    row['provenance'].update(id='joint',outer=deepcopy(witness['footprint']['outer']),source_entity_ids=keys,source_handles=['J'+str(n)for n in range(4)],
        source_layer='顧問-材料界',source_layers=['顧問-材料界'],source_topology_evidence=witness)
    c['live']['entities'].append(row)
    assert build_model_sync_plan(c['doc'],native(c),c['live'])['status']=='up_to_date'
    rows=deepcopy(c['raw']['entities']);rows[-4]['end_world']['x']+=50
    assert build_model_sync_plan(c['doc'],native(c,rows),c['live'])['status']=='up_to_date'
    rows[-4]['start_world']['x']+=2
    with pytest.raises(LiveRepairError,match='拓撲'):build_model_sync_plan(c['doc'],native(c,rows),c['live'])
