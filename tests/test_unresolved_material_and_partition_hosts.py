"""Finite current-material ownership and host-safe mixed-grid partition."""
from copy import deepcopy
import pytest
from shapely.geometry import Polygon,box
from shapely.ops import unary_union
from dwg_semantic.plan_geometry import SourceIndex,shape_of
from dwg_semantic.modeling import prepare_model
from dwg_semantic.native_preflight import prepare_review_geometry
from test_automatic_plan_recognition import line,rect
from test_common_arrangement import fixture,build


def unresolved_scene():
    from dwg_semantic.source_network import wall_network,opening_network
    doc,rules,decisions,recipe=fixture();bound,auto=build(doc,rules,decisions,recipe)
    cfg=deepcopy(bound['source_network']);index=SourceIndex(doc,precision=decisions['settings']['precision_mm'])
    walls,columns,_,segments=wall_network(index,cfg);candidates=[]
    opening_network(index,walls,columns,segments,cfg,initial_candidates=candidates)
    c=next(c for c in auto['door_assemblies']if c.get('native_endcap_throat_evidence'))
    # Unresolved recognition is an input, never a claimed host proof. The
    # constructor must independently prove current material and the full air.
    c=deepcopy(c);c['status']='host_review_required'
    c['host_audit']={'status':'host_faces_unresolved','nearby_host_ids':['irrelevant-decoy']}
    for key in ('clearance_footprint','lintel_footprint','lintel_footprint_basis','native_endcap_throat_evidence'):
        c.pop(key,None)
    return doc,index,c,recipe,walls+columns,cfg,bound


def test_unresolved_opening_uses_positive_current_material_and_full_common_geometry():
    from dwg_semantic.explicit_opening_binding import common_network
    doc,index,c,recipe,hosts,cfg,bound=unresolved_scene();before=deepcopy((doc,c,hosts,bound))
    material,proofs,_=common_network(index,hosts,{c['id']:c},{c['id']:recipe},bound)
    evidence=proofs[c['id']]['proof']['unresolved_material_host_construction']
    assert len(evidence['host_ids'])==2
    assert all(r['current_boundary_contribution_mm']>0 for r in evidence['source_boundary_contributions'])
    assert 'irrelevant-decoy'not in evidence['host_ids']
    air=shape_of(proofs[c['id']]['footprint'])
    assert air.area==pytest.approx(1260*350)
    assert unary_union([shape_of(h)for h in material]).intersection(air).area==0
    assert before==(doc,c,hosts,bound)
    changed=deepcopy(doc);by_id={e['entity_id']:e for e in changed['entities']}
    for key,field in [('A-bottom','start_world'),('A-top','end_world'),('A-back','start_world'),('A-back','end_world')]:
        by_id[key][field]['x']-=100
    from dwg_semantic.source_network import wall_network
    fresh=SourceIndex(changed,precision=index.precision);walls,columns,_,_=wall_network(fresh,cfg)
    _,new_proofs,_=common_network(fresh,walls+columns,{c['id']:c},{c['id']:recipe},bound)
    new_evidence=new_proofs[c['id']]['proof']['unresolved_material_host_construction']
    assert new_evidence['current_material_sha256']!=evidence['current_material_sha256']
    assert shape_of(new_proofs[c['id']]['footprint']).equals(air)
    from dwg_semantic.explicit_opening_binding import verify_common_network
    with pytest.raises(ValueError):verify_common_network(changed,fresh,walls+columns,{c['id']:c},bound)


@pytest.mark.parametrize('mutation',['no_contribution','multiple_owners','wrong_source','file','instance','reference'])
def test_unresolved_ownership_cannot_promote_nearby_or_unqualified_sources(mutation):
    from dwg_semantic.explicit_opening_binding import common_network
    doc,index,c,recipe,hosts,cfg,bound=unresolved_scene()
    parent=recipe['anchor_cap_source_entity_id'];host=next(h for h in hosts if parent in h['source_entity_ids'])
    if mutation=='no_contribution':
        for p in host['footprint']['outer']:p[0]+=10000
    elif mutation=='multiple_owners':
        other=deepcopy(host);other['id']='ambiguous-second-owner';hosts.append(other)
    elif mutation=='wrong_source':host['source_entity_ids'].remove(parent)
    elif mutation in ('file','instance'):
        source=next(e for e in doc['entities']if e['entity_id']==parent)
        source['source_file'if mutation=='file'else'instance_path']='different-native-context'
        index=SourceIndex(doc,precision=index.precision)
    else:bound.setdefault('object_overrides',{})[parent]={'category':'reference','reason':'Not physical wall material.'}
    before=deepcopy((doc,c,hosts,bound))
    with pytest.raises(ValueError):common_network(index,hosts,{c['id']:c},{c['id']:recipe},bound)
    assert before==(doc,c,hosts,bound)


def mixed_grid_scene():
    anchor=line('bw-anchor','BW',(0,150.0027),(1000,150.0027))
    dw=rect('dw-native','DW',900,-1000,1020,.01)
    opening=rect('door','O',900,-600,1020,-500)
    far=rect('far','BW',5000,0,5500,150)
    doc={'intake':{'units':'mm','scale_to_mm':1,'source_path':'generic.dwg','source_sha256':'a'*64},'entities':[anchor,dw,opening,far]}
    rows=[{'id':'A-BW','category':'architectural_wall','source_layer':'BW','source_entity_ids':['bw-anchor'],
           'footprint':{'outer':[[0,.01],[1000,.01],[1000,150.01],[0,150.01]],'holes':[]}},
          {'id':'Z-DW','category':'architectural_wall','source_layer':'DW','source_entity_ids':['dw-native'],
           'footprint':{'outer':[[p['x'],p['y']]for p in dw['vertices']],'holes':[]}}]
    cls={'automatic_plan':{'wall_materials':rows}}
    dec={'layer_mapping':{key:{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True}for key in ('BW','DW')},
        'object_overrides':{'A-BW':{'source_construction':{'method':'directed_line_strip_v1','side':'right','thickness_mm':150,'precision_mm':.01}},
            'door':{'category':'opening','height_mm':1900,'footprint_confirmed':True,'host_ids':['Z-DW']}},
        'material_partition':{'enabled':True,'priority_categories':['architectural_wall'],'reason':'Retain the complete material union with distinct source Tags.'}}
    dec['layer_mapping']['O']={'category':'opening','height_mm':1900,'footprint_confirmed':True}
    return doc,cls,dec


def test_mixed_grid_partition_keeps_union_tags_sources_exact_host_and_opening_air():
    doc,cls,dec=mixed_grid_scene();before=deepcopy((doc,cls,dec))
    payload=prepare_review_geometry(prepare_model(doc,cls,dec))
    assert not payload['blockers'],payload['blockers']
    material=unary_union([shape_of(g)for g in payload['groups']if g['base_z_mm']<2000<g['base_z_mm']+g['height_mm']])
    expected=box(0,.0027,1000,150.0027).union(box(900,-1000,1020,.01)).union(box(5000,0,5500,150))
    assert material.symmetric_difference(expected).area<1e-9
    assert payload['opening_audit'][0]['id']=='door'
    assert payload['opening_height_recipe']['openings'][0]['host_material_ids']==['Z-DW/partition/0']
    at_air=unary_union([shape_of(g)for g in payload['groups']if g['base_z_mm']<1000<g['base_z_mm']+g['height_mm']])
    assert at_air.intersection(box(900,-600,1020,-500)).area==0
    assert {'BW','DW'}<={g['tag']for g in payload['groups']}
    assert {'bw-anchor','dw-native'}<={s for g in payload['groups']for s in g['source_entity_ids']}
    for i,g in enumerate(payload['groups']):
        for h in payload['groups'][i+1:]:
            dz=min(g['base_z_mm']+g['height_mm'],h['base_z_mm']+h['height_mm'])-max(g['base_z_mm'],h['base_z_mm'])
            if dz>0:assert shape_of(g).intersection(shape_of(h)).area==0
    assert payload['final_source_accounting']['all_accounted']
    assert before==(doc,cls,dec)


def test_partition_lineage_still_rejects_a_truly_missing_opening_host():
    doc,cls,dec=mixed_grid_scene();dec['object_overrides']['door']['host_ids']=['missing-host']
    payload=prepare_model(doc,cls,dec)
    assert any(b['code']=='opening_hosts_unresolved'and b['entity_id']=='door'for b in payload['blockers'])


@pytest.mark.parametrize('angle',[31.123,89.999])
def test_mixed_grid_skewed_partition_keeps_existing_writer_bounds_material_and_tags(angle):
    from shapely.affinity import rotate,translate
    from dwg_semantic.material_partition import partition_materials
    def placed(p):return translate(rotate(p,angle,origin=(0,0)),123456.789123,-87654.321234)
    native=placed(box(0,0,2500,150))
    source_dw=placed(box(1600,-1800,1720,.0047))
    coarse=Polygon([(round(x,2),round(y,2))for x,y in source_dw.exterior.coords])
    far=box(150000,0,150500,150)
    def row(identity,tag,p):return {'id':identity,'category':'architectural_wall','source_id':'same-current-file',
        'source_layer':tag,'source_layers':[tag],'tag':tag,'source_entity_ids':[identity+'-source'],'source_handles':[identity],
        'footprint':{'outer':list(map(list,p.exterior.coords)),'holes':[]},'base_z_mm':0,'height_mm':3200}
    rows=[row('A','BW',native),row('Z','DW',coarse),row('far','BW',far)]
    original=deepcopy(rows);partitioned,audit,issues=partition_materials(rows,{
        'enabled':True,'priority_categories':['architectural_wall'],'reason':'Same physical union, separate original source Tags.'})
    assert not issues,issues
    groups=[]
    for r in partitioned:
        g=deepcopy(r);g.update(g.pop('footprint'));g['mode']='solid_extrusion';groups.append(g)
    payload=prepare_review_geometry({'groups':groups,'blockers':[],'source_material_partition_audit':audit})
    assert not payload['blockers'],payload['blockers']
    assert payload['native_lattice_preparation_audit']
    assert all(r['grid_mm']==1e-6 for r in payload['native_lattice_preparation_audit'])
    actual=unary_union([shape_of(g)for g in payload['groups']]);expected=native.union(coarse).union(far)
    assert actual.symmetric_difference(expected).area<=max(.01,expected.length*1e-6)
    assert {g['tag']for g in payload['groups']}=={'BW','DW'}
    assert {'A-source','Z-source','far-source'}=={s for g in payload['groups']for s in g['source_entity_ids']}
    assert shape_of(next(g for g in payload['groups']if g['id']=='far')).equals(far)
    from dwg_semantic.geometry_limits import area_tolerance
    from dwg_semantic.modeling import _solid_overlaps
    for i,g in enumerate(payload['groups']):
        for h in payload['groups'][i+1:]:assert shape_of(g).intersection(shape_of(h)).area<=area_tolerance(shape_of(g),shape_of(h))
    assert not _solid_overlaps(payload['groups'])
    assert rows==original
