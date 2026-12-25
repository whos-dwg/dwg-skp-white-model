import unittest
from shapely.geometry import box,LineString
from dwg_semantic.plan_geometry import SourceIndex,footprint,shape_of
from dwg_semantic.source_network import rectangle_leaf_axes,wall_network,source_symbol_voids
from dwg_semantic.opening_recognition import _axis_clusters,host_footprint
from dwg_semantic.source_gap_material import verified_bearing,complete_gap


def point(x,y,z=0):return {'x':x,'y':y,'z':z}
def entity(k,kind,**data):return {'entity_id':k,'handle':k,'source_file':'synthetic.dwg','owner_block':'*Model_Space',
                               'layer':'A-DOOR','type':kind,**data}
def host(k,p):return {'id':k,'name':k,'category':'architectural_wall','source_entity_ids':[k],
                    'source_handles':[k],'source_layer':'A-WALL','source_layers':['A-WALL'],'tag':'A-WALL',
                    'base_z_mm':0,'height_mm':3200,'footprint':footprint(p)}


class NetworkRegression(unittest.TestCase):
    def test_nonquarter_arc_uses_rectangle_hinge_and_true_length(self):
        rows=[entity('leaf','LWPOLYLINE',closed=True,vertices=[point(0,0),point(-1000,0),point(-1000,50),point(0,50)]),
              entity('arc','ARC',center_world=point(1,-3),start_world=point(0,1000),end_world=point(-1000,50))]
        index=SourceIndex({'entities':rows,'resolved_instances':[]})
        axes=rectangle_leaf_axes(index,{'leaf','arc'},[('wall',LineString([(0,0),(0,1500)]))],
            {'minimum_opening_span_mm':300,'maximum_leaf_span_mm':3000,'host_search_mm':450,'maximum_axis_alignment_degrees':2})
        self.assertEqual(len(axes),1)
        self.assertAlmostEqual(axes[0]['length_mm'],1000)
        self.assertEqual(axes[0]['axis'],[[0.,0.],[0.,1000.]])

    def test_touching_double_leaves_merge_but_separated_doors_do_not(self):
        def leaf(a,b):return {'axis':[a,b],'length_mm':LineString([a,b]).length,'hinge':a,'source_entity_ids':[str(a)]}
        axes=_axis_clusters([leaf([0,0],[1000,0]),leaf([1500,0],[1000,0]),leaf([2000,0],[2500,0])],.1)
        self.assertEqual(sorted(round(a['length_mm'])for a in axes),[500,1500])
        self.assertEqual(max(a['hinge_count']for a in axes),2)

    def test_long_t_junction_endcap_can_support_a_thinner_opposite_wall(self):
        walls=[host('left',box(-500,-3000,0,150)),host('right',box(1000,0,1500,150))]
        measured=host_footprint([[0,0],[1000,0]],walls)
        self.assertEqual(measured['status'],'opposite_jamb_faces_resolved')
        self.assertAlmostEqual(measured['wall_thickness_mm'],150)

    def test_opposite_room_wide_caps_do_not_invent_a_wall_band(self):
        walls=[host('left',box(-500,-2600,0,0)),host('right',box(1000,-2600,1500,0))]
        measured=host_footprint([[0,50],[1000,50]],walls,allow_frame_bearing=True)
        self.assertNotEqual(measured['status'],'opposite_jamb_faces_resolved')

    def test_existing_window_gap_gets_sill_and_head_without_filling_clearance(self):
        possible=[(host('left',box(-500,0,0,150)),box(-500,0,0,150)),
                  (host('right',box(1000,0,1500,150)),box(1000,0,1500,150))]
        opening=box(0,0,1000,150)
        measured=host_footprint([[0,0],[1000,0]],[g for g,p in possible])
        record={'id':'window','name':'window','base_z_mm':900,'height_mm':1500,
            'config':{'lintel_primary_source_layer':'A-WALL'},
            'opening_assembly_audit':{'axis_world_mm':[[0,0],[1000,0]],'host_audit':measured}}
        verified=verified_bearing(opening,record,possible,.1)
        self.assertTrue(verified)
        pieces,error=complete_gap(record,possible,verified)
        self.assertIsNone(error)
        self.assertEqual({r['opening_part_role']:(r['base_z_mm'],r['height_mm'])for p,r in pieces},
                         {'sill':(0,900),'lintel':(2400,800)})
        self.assertTrue(all(abs(p.area-150000)<.001 for p,r in pieces))

    def test_invented_host_or_unborne_frame_is_rejected(self):
        record={'opening_assembly_audit':{'axis_world_mm':[[0,0],[1000,0]],
            'host_audit':{'status':'opposite_jamb_faces_resolved','footprint':footprint(box(0,0,1000,150))}}}
        self.assertFalse(verified_bearing(box(0,0,1000,150),record,[],.1))

    def test_narrow_crossed_shaft_stays_a_void_despite_wall_like_width(self):
        frame=entity('frame','LWPOLYLINE',closed=True,vertices=[point(0,0),point(2000,0),point(2000,300),point(0,300)])
        frame['layer']='A-WALL'
        a=entity('diagonal-a','LINE',start=point(0,0),end=point(2000,300));a['layer']='0'
        b=entity('diagonal-b','LINE',start=point(0,300),end=point(2000,0));b['layer']='0'
        cfg={'wall_layers':['A-WALL'],'column_layers':['A-COL'],'boundary_layers':[], 'window_layers':[],
            'door_layers':[],'perimeter_support_layers':['0'],'symbol_layers':['0'],'minimum_diagonal_projection_mm':20,
            'minimum_region_area_mm2':5000,'minimum_cross_inside_ratio':.7,'cross_endpoint_membership_mm':160}
        marks=source_symbol_voids(SourceIndex({'entities':[frame,a,b],'resolved_instances':[]}),cfg)
        self.assertEqual(len(marks),1)
        self.assertAlmostEqual(shape_of(marks[0]).area,600000)
        self.assertTrue(shape_of(marks[0]).equals(box(0,0,2000,300)))
        self.assertEqual(source_symbol_voids(SourceIndex({'entities':[frame],'resolved_instances':[]}),cfg),[])

    def test_window_can_cut_a_previously_created_door_head_without_new_height(self):
        left=host('left',box(-500,0,0,150));right=host('right',box(1000,0,1500,150))
        right.update(base_z_mm=2000,height_mm=1200,opening_ids=['other-door'],opening_part_role='lintel')
        measured={'footprint':footprint(box(0,0,1000,150))}
        record={'id':'window','name':'window','base_z_mm':900,'height_mm':1500,
                'config':{'lintel_primary_source_layer':'A-WALL'}}
        pieces,error=complete_gap(record,[(left,shape_of(left)),(right,shape_of(right))],measured)
        self.assertIsNone(error)
        self.assertEqual(max(row['base_z_mm']+row['height_mm']for p,row in pieces),3200)


if __name__=='__main__':unittest.main()
