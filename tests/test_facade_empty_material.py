"""Missing material classes remain unresolved instead of crashing intake."""
import pytest
from dwg_semantic.plan_geometry import SourceIndex
from dwg_semantic.plan_recognition import _facades,DEFAULTS


@pytest.mark.parametrize('widths',[(600,),(20,600),(70,600),(20,70,600)])
def test_facade_can_have_no_glass_or_no_frame_without_fabricating_bay_air(widths):
    entities=[]
    for i,width in enumerate(widths):
        x=i*3000
        entities.append({'entity_id':str(i),'handle':str(i),'type':'LWPOLYLINE',
            'layer':'detail','original_layer':'detail','source_block':'curtain-anonymous',
            'instance_path':'system','closed':True,
            'vertices_world':[{'x':a,'y':b,'z':0}for a,b in
                [(x,0),(x+2000,0),(x+2000,width),(x,width)]]})
    index=SourceIndex({'entities':entities,'resolved_instances':[]})
    systems,_=_facades(index,set(index.by_id),DEFAULTS)
    assert len(systems)==1
    system=systems[0]
    assert system['unresolved_faces']
    # Disjoint anonymous strips have no transverse support around the wide
    # face. Absence of a class cannot turn that face into approved empty air.
    assert not system['bay_air_regions']
    assert all(row.get('semantic_subrole')!='facade_bay_air'for row in system['unresolved_faces'])
    assert system['counts'].get('glazing',0)==int(20 in widths)
    assert system['counts'].get('frame',0)==int(70 in widths)
