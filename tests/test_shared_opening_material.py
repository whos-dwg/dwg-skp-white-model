"""Same-material derived pieces respect the union of explicit opening air."""
from copy import deepcopy

import pytest
from shapely.geometry import Polygon,box
from shapely.ops import unary_union

from dwg_semantic.modeling import prepare_model
from test_automatic_plan_recognition import rect


def scene():
    rows=[rect('bottom','W',0,-1000,200,0),rect('top','W',0,1000,200,2000),
          rect('left','W',-1000,800,0,1000),rect('right','W',800,800,2000,1000),
          rect('D','O',0,0,200,1000),rect('X','O',0,800,800,1000)]
    fp=lambda row:{'outer':[[p['x'],p['y']]for p in row['vertices']],'holes':[]}
    materials=[{'id':r['entity_id'],'category':'architectural_wall','source_layer':'W',
                'source_entity_ids':[r['entity_id']],'footprint':fp(r)}for r in rows[:4]]
    doors=[{'id':r['entity_id'],'source_layer':'O','source_entity_ids':[r['entity_id']],
        'clearance_footprint':fp(r),'lintel_footprint':fp(r),'lintel_footprint_basis':'actual_opposed_hosts',
        'host_audit':{'status':'opposite_jamb_faces_resolved','footprint':fp(r)}}for r in rows[4:]]
    doors[0]['axis_world_mm']=[[100,0],[100,1000]]
    doors[1]['axis_world_mm']=[[0,900],[800,900]]
    cls={'automatic_plan':{'stage':'source_bound_coupled_network_reconstruction','wall_materials':materials,'door_assemblies':doors}}
    dec={'layer_mapping':{'W':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
        'O':{'category':'opening','height_mm':1900,'footprint_confirmed':True}},'object_overrides':{
        'D':{'category':'opening','height_mm':1900,'host_ids':['bottom','top']},
        'X':{'category':'opening','base_z_mm':900,'height_mm':1800,'host_ids':['left','right']}}}
    return {'entities':rows},cls,dec


def occupied(groups,z):
    return unary_union([Polygon(g['outer'],g.get('holes',[]))for g in groups if g['base_z_mm']<z<g['base_z_mm']+g['height_mm']])


def test_shared_derived_material_preserves_both_clearances_and_exact_union_volume():
    doc,cls,dec=scene();before=deepcopy((doc,cls,dec));result=prepare_model(doc,cls,dec)
    assert not result['blockers'],result['blockers']
    assert before==(doc,cls,dec)
    assert {(r['id'],r['base_z_mm'],r['height_mm'])for r in result['opening_audit']}=={('D',0,1900),('X',900,1800)}
    door=box(0,0,200,1000);window=box(0,800,800,1000)
    assert occupied(result['groups'],450).intersection(door).area==0
    assert occupied(result['groups'],1400).intersection(door.union(window)).area==0
    assert occupied(result['groups'],2400).intersection(window).area==0
    derived=[g for g in result['groups']if g.get('opening_part_role')in ('sill','lintel')]
    # Independent analytic volume: sill outside door, door head outside window,
    # then one union above both opening heads. No material priority is chosen.
    expected=(160000-40000)*900+(200000-40000)*800+(200000+160000-40000)*500
    assert sum(Polygon(g['outer'],g['holes']).area*g['height_mm']for g in derived)==pytest.approx(expected)
    assert occupied(derived,2900).symmetric_difference(door.union(window)).area==0
    assert any(set(g['opening_ids'])=={'D','X'}and g.get('opening_material_union')for g in derived)
    for a,g in enumerate(result['groups']):
        for h in result['groups'][a+1:]:
            if min(g['base_z_mm']+g['height_mm'],h['base_z_mm']+h['height_mm'])>max(g['base_z_mm'],h['base_z_mm']):
                assert Polygon(g['outer'],g['holes']).intersection(Polygon(h['outer'],h['holes'])).area==0
    assert result['final_source_accounting']['all_accounted']


def test_distinct_tags_are_not_given_a_new_material_priority():
    from dwg_semantic.source_gap_material import reconcile_derived_opening_material
    def group(identity,tag):return {'id':identity,'mode':'solid_extrusion','category':'architectural_wall','tag':tag,
        'source_layer':tag,'source_entity_ids':[identity],'outer':[[0,0],[100,0],[100,100],[0,100]],'holes':[],
        'base_z_mm':2700,'height_mm':500,'opening_ids':[identity],'opening_part_role':'lintel'}
    rows=[group('A','W-A'),group('B','W-B')];original=deepcopy(rows)
    result,audit=reconcile_derived_opening_material(rows,[])
    assert result==original and not audit and rows==original


def test_real_source_solids_are_not_cut_by_a_derived_material_normalizer():
    from dwg_semantic.source_gap_material import reconcile_derived_opening_material
    row={'id':'source-wall','category':'architectural_wall','tag':'W','mode':'solid_extrusion',
        'outer':[[0,0],[100,0],[100,100],[0,100]],'holes':[],'base_z_mm':0,'height_mm':3200}
    result,audit=reconcile_derived_opening_material([row],[{'id':'unbound','shape':box(0,0,100,100),'base_z_mm':0,'top_z_mm':1900}])
    assert result==[row]and not audit


def test_subgrid_derived_neck_is_partitioned_exactly_and_still_passes_unchanged_lattice():
    from dwg_semantic.source_gap_material import reconcile_derived_opening_material
    from dwg_semantic.native_preflight import prepare_review_geometry
    window=box(0,0,500,150)
    door=Polygon([(1e-10,149.9998),(.0003,0),(175.0003,.0003),(175,150.0002)])
    row={'id':'window-sill','name':'sill','category':'architectural_wall','tag':'W','source_entity_ids':['actual-host'],
        'mode':'solid_extrusion','outer':list(window.exterior.coords),'holes':[],'base_z_mm':0,'height_mm':900,
        'opening_ids':['window'],'opening_part_role':'sill'}
    rows,audit=reconcile_derived_opening_material([row],[{'id':'door','shape':door,'base_z_mm':0,'top_z_mm':1900}])
    union=unary_union([Polygon(g['outer'],g['holes'])for g in rows])
    assert union.symmetric_difference(window.difference(door)).area<1e-9
    assert any(g.get('opening_material_exact_partition')for g in rows)
    assert all(g['source_entity_ids']==['actual-host']for g in rows)
    payload=prepare_review_geometry({'groups':rows,'blockers':[]})
    assert not payload['blockers'],payload['blockers']
    assert len(payload['groups'])==len(rows)
