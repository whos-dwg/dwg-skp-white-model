from shapely.geometry import Polygon
from shapely.ops import unary_union
from dwg_semantic.material_manifold import manifold_parts,ring_contacts,prepare_manifold_material


def test_point_touching_inner_cavity_gets_closed_parts_with_identical_material():
    polygon=Polygon([(0,0),(1000,0),(1000,200),(1800,200),(1800,1000),(0,1000)],
                    [[(1000,200),(1500,400),(1200,700)]])
    assert polygon.is_valid and ring_contacts(polygon)
    pieces=manifold_parts(polygon)
    assert len(pieces)>1
    assert all(not ring_contacts(p)for p in pieces)
    assert unary_union(pieces).equals(polygon)
    assert abs(sum(p.area for p in pieces)-polygon.area)<1e-6
    group={'id':'wall','name':'wall','category':'architectural_wall','mode':'solid_extrusion',
           'outer':list(polygon.exterior.coords)[:-1],
           'holes':[list(r.coords)[:-1]for r in polygon.interiors],'source_entity_ids':['frame']}
    payload={'groups':[group],'blockers':[]}
    prepare_manifold_material(payload)
    assert not payload['blockers']
    assert len({p['id']for p in payload['groups']})==len(pieces)
    assert payload['material_manifold_partition_audit'][0]['symmetric_difference_mm2']==0


def test_source_slab_with_a_point_contact_is_not_changed_by_wall_partitioning():
    group={'id':'slab','category':'slab','mode':'solid_extrusion'}
    payload={'groups':[group],'blockers':[]}
    prepare_manifold_material(payload)
    assert payload['groups']==[group]
    assert not payload['material_manifold_partition_audit']
