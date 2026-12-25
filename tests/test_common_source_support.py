"""One finite native edge must have one image for all material producers."""
import math
import pytest
from shapely.geometry import Polygon
from shapely.ops import polygonize, unary_union

from dwg_semantic.canonical_arrangement import CanonicalArrangement, _producer_source_routes, rational


@pytest.mark.parametrize('angle', [0, 90, 23])
@pytest.mark.parametrize('mirror', [False, True])
@pytest.mark.parametrize('offset', [(0,0), (37000,-21000), (-820000,1900000)])
def test_native_and_source_supported_producer_keep_identical_material_cells(angle, mirror, offset):
    raw=Polygon([(900.0037,.207302298),(.0037,.207302298),
                 (.0037,900.207302298),(900.0037,900.207302298+1.8e-12)])
    produced=Polygon([(round(x/.01)*.01,round(y/.01)*.01)for x,y in raw.exterior.coords])
    c,s=math.cos(math.radians(angle)),math.sin(math.radians(angle))
    def transform(p):
        x,y=p
        if mirror:x=-x
        return x*c-y*s+offset[0],x*s+y*c+offset[1]
    native=Polygon([transform(p)for p in raw.exterior.coords])
    host=Polygon([transform(p)for p in produced.exterior.coords])
    rows=[]
    for name,shape,role in [('native',native,'native_source_line'),('host',host,'current_source_producer_material')]:
        for i,(a,b)in enumerate(zip(shape.exterior.coords,list(shape.exterior.coords)[1:])):
            rows.append({'id':f'{name}:ring:0:edge:{i}','role':role,'coordinates':[a,b],'source_entity_ids':['profile']})
    for i,x in enumerate((250,900)):
        rows.append({'id':f'near:{i}','role':'native_source_line','source_entity_ids':['near-'+str(i)],
            'coordinates':[transform((x,950.22)),transform((x,900.22))]})
    graph=CanonicalArrangement(rows,.01,context={'generated_test_only':True})
    material=graph.region('host',host)
    actual=list(polygonize(unary_union([graph.line(f'native:ring:0:edge:{i}')for i in range(4)])))
    assert len(actual)==1
    assert set(graph.cell_ids(material))==set(graph.cell_ids(actual[0]))
    assert material.symmetric_difference(actual[0]).area==0
    assert graph.receipt['producer_finite_source_edge_support']
    reverse=CanonicalArrangement(list(reversed(rows)),.01,context={'generated_test_only':True})
    assert graph.routes==reverse.routes


def test_projection_requires_unique_shared_source_and_finite_native_support():
    rows=[{'id':'native:a','role':'native_source_line','coordinates':[[0,0],[100,0]],'source_entity_ids':['a']},
          {'id':'host:a','role':'current_source_producer_material','coordinates':[[.001,.003],[99.999,.003]],'source_entity_ids':['a']},
          {'id':'host:foreign','role':'current_source_producer_material','coordinates':[[0,.003],[100,.003]],'source_entity_ids':['foreign']},
          {'id':'host:outside','role':'current_source_producer_material','coordinates':[[-1,.003],[100,.003]],'source_entity_ids':['a']}]
    routes,audit=_producer_source_routes(rows,rational('.01'))
    assert {r['producer_edge_id']for r in audit}=={'host:a'}
    assert all(p[1]==0 for p in routes['host:a'])
    assert float(routes['host:foreign'][0][1])==.003
    assert float(routes['host:outside'][0][0])==-1
