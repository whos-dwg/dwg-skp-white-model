from copy import deepcopy
import pytest
from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.ops import unary_union
from dwg_semantic import default_rules_path
from dwg_semantic.classifier import load_rules
from dwg_semantic.plan_geometry import SourceIndex, shape_of
from dwg_semantic.plan_recognition import DEFAULTS, recognize_plan
from dwg_semantic.network_config import source_network_config
from dwg_semantic.network_scopes import reconstruct_scopes
from dwg_semantic.review_cache import ReviewCache, _active_cache


def source_document(angle=0):
    rows=[]
    for building,x in [('west',0),('east',20000)]:
        for role,shape in [('outer',box(x,0,x+5000,4000)),('inner',box(x+150,150,x+4850,3850))]:
            shape=affinity.translate(affinity.rotate(shape,angle,origin=(0,0)),xoff=123456,yoff=-654321)
            identity=building+'-'+role
            rows.append({'entity_id':identity,'handle':identity,'source_file':'synthetic.dwg',
                'owner_block':'*Model_Space','layer':'vendor-opaque-17','type':'LWPOLYLINE','closed':True,
                'vertices':[{'x':x,'y':y,'z':0}for x,y in list(shape.exterior.coords)[:-1]]})
    return {'entities':rows,'resolved_instances':[]}


def config(index):
    rules=load_rules(default_rules_path())
    cfg=source_network_config(index,rules,DEFAULTS,{'wall_layers':['vendor-opaque-17']})
    return cfg


def run(document,directory,configuration=None,curve_error=1):
    cache=ReviewCache(directory,runtime='scope-regression')
    token=_active_cache.set(cache)
    try:
        index=SourceIndex(document,curve_error=curve_error)
        return reconstruct_scopes(index,configuration or config(index),set(index.by_id)),cache
    finally:
        _active_cache.reset(token)


@pytest.mark.parametrize('angle',[0,27,90])
def test_renamed_translated_rotated_domains_preserve_inner_void_and_only_rebuild_changed_scope(tmp_path,angle):
    document=source_document(angle)
    first,cold=run(document,tmp_path)
    assert len(first['audit']['spatial_dependency_scopes'])==2
    assert len([e for e in cold.events if e['stage']=='coupled_source_domain' and not e['reused']])==2
    material=unary_union([shape_of(row)for row in first['walls']])
    assert material.area==pytest.approx(2*(5000*4000-4700*3700),abs=1000)
    inner=Polygon([(p['x'],p['y'])for p in document['entities'][1]['vertices']])
    assert material.intersection(inner.buffer(-.2)).area==0
    changed=deepcopy(document)
    # Same source ID, actual changed geometry: one building, not a new filename.
    for entity in changed['entities'][:2]:
        for p in entity['vertices']:p['x']+=20
    updated,warm=run(changed,tmp_path)
    scope_events=[e for e in warm.events if e['stage']=='coupled_source_domain']
    assert sum(e['reused']for e in scope_events)==1
    assert sum(not e['reused']for e in scope_events)==1
    forced,_=run(changed,None)
    assert updated==forced
    assert unary_union([shape_of(row)for row in updated['walls']]).symmetric_difference(material).area>0
    modified_config=config(SourceIndex(changed));modified_config['maximum_material_inradius_mm']+=10
    _,invalidated=run(changed,tmp_path,modified_config)
    assert not any(e['reused']for e in invalidated.events if e['stage']=='coupled_source_domain')


def test_explicit_coupled_mixed_planes_reject_but_auto_keeps_plane_aware_route():
    document=source_document()
    document['intake']={'source_sha256':'synthetic-source'}
    for p in document['entities'][2]['vertices']:p['z']=100
    rules=load_rules(default_rules_path())
    rules['layer_semantics']['architectural_wall']=['vendor-opaque-17']
    automatic=recognize_plan(document,rules,{})
    assert automatic['stage']!='source_bound_coupled_network_reconstruction'
    with pytest.raises(ValueError,match='plane'):
        recognize_plan(document,rules,{},decisions={'source_sha256':'synthetic-source','settings':{'coupled_wall_network_mode':'coupled'}})


def test_changed_curve_tessellation_invalidates_domain_with_unchanged_raw_source(tmp_path):
    rows=[{'entity_id':str(radius),'handle':str(radius),'type':'CIRCLE','radius':radius,
           'center':{'x':0,'y':0,'z':0},'layer':'vendor-opaque-17','owner_block':'*Model_Space',
           'source_file':'synthetic.dwg'}for radius in (2000,1850)]
    document={'entities':rows,'resolved_instances':[]}
    coarse,_=run(document,tmp_path,curve_error=10)
    fine,cache=run(document,tmp_path,curve_error=.5)
    assert not any(e['reused']for e in cache.events if e['stage']=='coupled_source_domain')
    assert unary_union([shape_of(r)for r in coarse['walls']]).symmetric_difference(
        unary_union([shape_of(r)for r in fine['walls']])).area>1
    forced,_=run(document,None,curve_error=.5)
    assert fine==forced


@pytest.mark.parametrize('field,value',[('host_search_mm',0),('maximum_leaf_span_mm',1),('maximum_axis_alignment_degrees',90)])
def test_invalid_network_configuration_fails_closed(field,value):
    index=SourceIndex(source_document())
    rules=load_rules(default_rules_path())
    with pytest.raises(ValueError):
        source_network_config(index,rules,DEFAULTS,{'wall_layers':['vendor-opaque-17'],field:value})
