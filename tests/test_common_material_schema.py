"""Shared material ownership preserves unique and reviewed composite layers."""
from copy import deepcopy
import pytest
from shapely.geometry import Polygon,box
from test_common_arrangement import fixture,build
from dwg_semantic.modeling import prepare_model


def test_native_arrangement_column_has_source_primary_and_reaches_preparer_sync():
    from dwg_semantic.shared_geometry_contract import sync_family_profile
    doc,rules,recognition,recipe=fixture()
    doc['entities'].append({'type':'LWPOLYLINE','entity_id':'column-source','handle':'column-source',
        'layer':'COL-NATIVE','closed':True,'owner_block':'*Model_Space',
        'vertices_world':[{'x':x,'y':y,'z':0}for x,y in[(100,1000),(400,1000),(400,1300),(100,1300)]]})
    recognition,auto=build(doc,rules,recognition,recipe)
    column=next(r for r in auto['columns']if r['source_entity_ids']==['column-source'])
    assert column['source_layer']=='COL-NATIVE'
    choices={'source_sha256':doc['intake']['source_sha256'],'recognition':recognition,
        'object_overrides':{'native-door-container':{'category':'reference','reason':'Synthetic placed container'}},
        'layer_mapping':{'WALL':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
            'DOOR':{'category':'opening','height_mm':1900,'footprint_confirmed':True},
            'COL-NATIVE':{'category':'column','height_mm':3200,'footprint_confirmed':True}}}
    payload=prepare_model(doc,{'automatic_plan':auto},choices)
    assert not payload['blockers'],payload['blockers']
    proof=next(g for g in payload['groups']if g['category']=='column')
    assert proof['source_planar_contract']['primary_source_layer']=='COL-NATIVE'
    current=sync_family_profile(doc,rules,choices,[proof],{'column-source'},'column','COL-NATIVE')
    assert abs(current['material'].area-90000)<.01
    assert current['contract']['primary_source_layer']=='COL-NATIVE'


def test_multi_layer_receipt_preserves_unresolved_choice_then_explicit_primary():
    from dwg_semantic.canonical_arrangement import CanonicalArrangement,region_rows
    from dwg_semantic.plan_geometry import SourceIndex
    from dwg_semantic.source_network import _row
    from dwg_semantic.arrangement_validation import finalize
    doc={'entities':[{'entity_id':k,'type':'LWPOLYLINE','layer':layer,'source_file':'synthetic.dwg',
        'closed':True,'vertices_world':[{'x':x,'y':y,'z':0}for x,y in[(0,0),(300,0),(300,300),(0,300)]]}
        for k,layer in[('a','COL-Z'),('b','COL-A')]],'resolved_instances':[]}
    index=SourceIndex(doc);shape=box(0,0,300,300)
    row=_row(index,shape,['a','b'],'column','COLUMN')
    assert not row.get('source_layer')
    row['source_planar_contract']={'schema':'dwg-common-planar-arrangement-v1','source_entity_ids':['a','b'],'precision_mm':.01}
    index._common_arrangement=CanonicalArrangement(region_rows('c',shape,role='current_source_producer_material',
        source_ids=['a','b'],constructor={}),.01,context={})
    index._common_arrangement.region('c',shape)
    audit={'canonical_arrangement':index._common_arrangement.receipt}
    finalize(index,[],[row],[],audit)
    ownership=audit['canonical_arrangement']['final_material_ownership'][0]
    assert ownership['source_layer']is None and ownership['primary_layer_status']=='review_required'
    assert ownership['source_layers']==['COL-A','COL-Z']
    choices={'object_overrides':{row['id']:{'primary_source_layer':'COL-Z'}},
        'layer_mapping':{layer:{'category':'column','height_mm':3200,'footprint_confirmed':True}for layer in('COL-A','COL-Z')}}
    payload=prepare_model(doc,{'automatic_plan':{'columns':[row]}},choices)
    assert not payload['blockers'],payload['blockers']
    assert len(payload['groups'])==1 and payload['groups'][0]['source_layer']=='COL-Z'
    assert payload['groups'][0]['source_planar_contract']['primary_source_layer']=='COL-Z'
