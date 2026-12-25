"""Configured source search range is shared; physical host guards stay separate."""
import math
import pytest
from dwg_semantic.plan_geometry import SourceIndex
from dwg_semantic.opening_recognition import _source_assemblies
from dwg_semantic.plan_recognition import recognition_settings
from dwg_semantic.network_config import source_network_config


@pytest.mark.parametrize('nested',[True,False])
@pytest.mark.parametrize('normalized_scale',[1,10,1000])
def test_large_source_assembly_uses_frozen_search_setting(nested,normalized_scale):
    # Three independently encoded units normalize to the same13000mm span.
    raw_span=13000/normalized_scale
    e={'entity_id':'leaf','handle':'leaf','type':'LINE','layer':'DOOR','original_layer':'DOOR',
       'owner_block':'*Model_Space','start_world':{'x':0,'y':0,'z':0},
       'end_world':{'x':raw_span*normalized_scale,'y':0,'z':0}}
    rows=[e]
    if nested:
        e['instance_path']='native-group'
        rows.append({'type':'INSERT','handle':'native-group','instance_path':'native-group',
                     'owner_block':'*Model_Space','block_name':'DOOR','layer':'DOOR'})
    wall={**e,'entity_id':'wall','handle':'wall','layer':'WALL','original_layer':'WALL'}
    index=SourceIndex({'entities':rows+[wall],'resolved_instances':[]})
    settings=recognition_settings({'opening':{'maximum_component_extent_mm':20000}})
    assert not list(_source_assemblies(index,{'leaf'},set(),{}))
    assembled=list(_source_assemblies(index,{'leaf'},set(),settings))
    assert len(assembled)==1 and assembled[0][2]=={'leaf'}
    cfg=source_network_config(index,{'layer_semantics':{'architectural_wall':['WALL']}},settings)
    assert cfg['maximum_opening_component_extent_mm']==20000
    assert cfg['host_face_alignment_tolerance_mm']==.1


@pytest.mark.parametrize('maximum',[True,39,float('inf'),float('nan'),-1])
def test_invalid_search_extent_is_rejected(maximum):
    index=SourceIndex({'entities':[],'resolved_instances':[]})
    with pytest.raises(ValueError,match='search extent'):
        list(_source_assemblies(index,set(),set(),{'maximum_opening_component_extent_mm':maximum}))


def test_frame_depth_search_is_explicit_and_keeps_material_contact():
    from shapely.geometry import box
    from dwg_semantic.plan_geometry import footprint
    from dwg_semantic.opening_recognition import frame_axes
    rows=[{'entity_id':str(i),'type':'LINE','layer':'DOOR','start_world':{'x':x,'y':0,'z':0},
           'end_world':{'x':x,'y':5000,'z':0}}for i,x in enumerate((0,13000))]
    index=SourceIndex({'entities':rows,'resolved_instances':[]})
    hosts=[{'footprint':footprint(box(x-500,0,x+500,5000))}for x in(0,13000)]
    assert not frame_axes(index,{'0','1'},hosts)
    assert frame_axes(index,{'0','1'},hosts,maximum_depth=6000)
    assert not frame_axes(index,{'0','1'},[],maximum_depth=6000)


@pytest.mark.parametrize('offset,expected',[(275,True),(400,False)])
def test_source_edge_search_limit_does_not_waive_fractional_leaf_match(offset,expected):
    from dwg_semantic.opening_recognition import swing_axes
    rows=[{'entity_id':'arc','type':'ARC','layer':'DOOR','center_world':{'x':0,'y':0,'z':0},
        'start_world':{'x':6500,'y':0,'z':0},'end_world':{'x':0,'y':6500,'z':0},
        'radius_mm':6500,'start_angle_deg':0,'end_angle_deg':90},
        {'entity_id':'leaf','type':'LINE','layer':'DOOR','start_world':{'x':offset,'y':0,'z':0},
         'end_world':{'x':offset,'y':6500,'z':0}}]
    index=SourceIndex({'entities':rows,'resolved_instances':[]})
    assert not swing_axes(index,{'arc','leaf'})
    assert bool(swing_axes(index,{'arc','leaf'},maximum_edge_offset=1000))is expected


def test_inserted_collinear_nodes_do_not_split_one_full_jamb_into_partial_faces():
    from dwg_semantic.opening_recognition import host_footprint
    from dwg_semantic.plan_geometry import footprint,shape_of
    from shapely.geometry import Polygon,box
    left=Polygon([(-900,0),(0,0),(0,75),(0,150),(-900,150)])
    right=Polygon([(900,0),(1400,0),(1400,150),(900,150),(900,75)])
    walls=[{'id':k,'source_entity_ids':[k],'footprint':footprint(p)}for k,p in[('left',left),('right',right)]]
    for y in(37.5,75):
        result=host_footprint([[0,y],[900,y]],walls)
        assert result['wall_thickness_mm']==150
        assert shape_of(result['footprint']).equals(box(0,0,900,150))
