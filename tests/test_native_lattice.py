from shapely.geometry import Polygon
from dwg_semantic.native_lattice import prepare_material_lattice
from dwg_semantic.modeling import _extrusion


def test_boolean_micro_edges_are_resolved_before_native_serialization():
    ring=[[52688.90999998825,22910.210000000003],
          [52688.90999998825,22910.21],[52688.91,22910.21],
          [52688.91,22850.191418395792],[52688.91000001175,22790.210000000003],
          [53588.91,22790.210000176237],[53588.91,22850.191418572027],
          [53588.90999998825,22910.210000176237]]
    group={'id':'lintel','category':'architectural_wall','mode':'solid_extrusion',
           'outer':ring,'holes':[],'source_entity_ids':['source-frame'],
           'base_z_mm':2000,'height_mm':1200}
    payload={'groups':[group],'blockers':[]}
    prepare_material_lattice(payload)
    assert not payload['blockers']
    assert payload['native_lattice_preparation_audit']
    assert Polygon(group['outer']).is_valid
    for outer,holes in _extrusion(group):
        for loop in [outer,*holes]:
            points=[tuple(round(v,6)for v in point)for point in loop]
            assert len(points)==len(set(points))


def test_slab_boundaries_are_never_conditioned():
    group={'id':'slab','category':'slab','mode':'solid_extrusion',
           'outer':[[0,0],[1000.00000001,0],[1000,1000],[0,1000]],'holes':[]}
    original=repr(group)
    payload={'groups':[group],'blockers':[]}
    prepare_material_lattice(payload)
    assert repr(group)==original
    assert not payload['native_lattice_preparation_audit']
