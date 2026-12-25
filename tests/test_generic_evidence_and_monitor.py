"""Heterogeneous synthetic sources, independent of the two private drawings."""
from copy import deepcopy
import json
from datetime import datetime, timezone, timedelta
import pytest
from shapely import affinity
from shapely.geometry import box, LineString
from dwg_semantic.plan_geometry import SourceIndex, footprint, shape_of
from dwg_semantic.source_evidence import local_crossed_regions, local_symbol_audit, symbol_disposition_audit
from dwg_semantic.run_monitor import begin, end, summarize
from dwg_semantic.decision_edit import apply_patch
from dwg_semantic.workflow_io import WorkflowError
from dwg_semantic.evidence_proposals import host_alignment_proposal, equivalent_candidate_mapping, junction_proposals


def source_case(angle=0, mirrored=False, z=0, offset=(0,0), width=1777, depth=643):
    p=box(0,0,width,depth)
    transform=lambda s:affinity.translate(affinity.rotate(affinity.scale(s,xfact=-1 if mirrored else 1,origin=(0,0)),angle,origin=(0,0)),*offset)
    p=transform(p); rows=[]
    lines=[('edge:'+str(i),'vendor-outline',LineString([a,b])) for i,(a,b) in enumerate(zip(p.exterior.coords,list(p.exterior.coords)[1:]))]
    lines += [('mark:'+str(i),'vendor-symbol',transform(l)) for i,l in enumerate([
        LineString([(0,0),(width,depth)]),LineString([(0,depth),(width,0)])])]
    for key,layer,l in lines:
        a,b=l.coords[0],l.coords[-1]
        rows.append({'entity_id':key,'handle':key,'type':'LINE','layer':layer,'owner_block':'*Model_Space',
          'start':{'x':a[0],'y':a[1],'z':z},'end':{'x':b[0],'y':b[1],'z':z}})
    cfg={'wall_layers':['vendor-outline'],'column_layers':[], 'boundary_layers':[], 'window_layers':[],
         'door_layers':[],'perimeter_support_layers':[],'symbol_layers':['vendor-symbol'],
         'minimum_diagonal_projection_mm':20,'minimum_region_area_mm2':1000,
         'minimum_cross_inside_ratio':.9,'cross_endpoint_membership_mm':5}
    return rows,cfg,p


@pytest.mark.parametrize('angle',[0,29,90,137])
@pytest.mark.parametrize('mirrored',[False,True])
@pytest.mark.parametrize('offset',[(0,0),(23456,-76543)])
def test_local_cells_preserve_rotated_mirrored_original_source_boundaries(angle,mirrored,offset):
    rows,cfg,p=source_case(angle,mirrored,offset=offset)
    candidates=local_crossed_regions(SourceIndex({'entities':rows}),cfg)
    assert len(candidates)==1
    assert shape_of(candidates[0]).symmetric_difference(p).area <= .01*p.length
    assert candidates[0]['source_normalization_audit']['maximum_boundary_displacement_mm'] <= .015
    assert candidates[0]['mark_source_entity_ids']==['mark:0','mark:1']
    assert set(candidates[0]['boundary_source_entity_ids'])=={f'edge:{i}' for i in range(4)}


def test_cross_on_another_plane_or_an_open_boundary_never_makes_a_hole():
    rows,cfg,_=source_case()
    other=deepcopy(rows)
    for e in other[-2:]:
        for side in ('start','end'):e[side]['z']=450
    assert not local_crossed_regions(SourceIndex({'entities':other}),cfg)
    assert not local_crossed_regions(SourceIndex({'entities':rows[1:]}),cfg)
    nonplanar=deepcopy(rows);nonplanar[0]['end']['z']=100
    assert not local_crossed_regions(SourceIndex({'entities':nonplanar}),cfg)


def test_whole_layer_reference_does_not_hide_a_recognized_hole():
    rows,cfg,_=source_case(); candidate=local_crossed_regions(SourceIndex({'entities':rows}),cfg)[0]
    classification={'automatic_plan':{'slab_openings':{'canonical_symbol_cut_regions':[candidate]}}}
    decisions={'layer_mapping':{'vendor-symbol':{'category':'reference'}},'slabs':{'systems':[{'id':'floor','openings':[]}]}}
    missing=symbol_disposition_audit(classification,{},decisions)
    assert missing['blockers'][0]['code']=='source_symbol_missing_model_disposition'
    decisions['slabs']['region_overrides']={'mark:0':{'action':'retain','reason':'Explicit retained slab region'}}
    assert not symbol_disposition_audit(classification,{},decisions)['blockers']


def test_disposition_needs_actual_subtraction_and_original_extent_not_a_small_matching_id():
    rows,cfg,p=source_case(); candidate=local_crossed_regions(SourceIndex({'entities':rows}),cfg)[0]
    classification={'automatic_plan':{'slab_openings':{'canonical_symbol_cut_regions':[candidate]}}}
    hole={'id':'cut','footprint':footprint(p),'source_entity_ids':candidate['source_entity_ids']}
    decisions={'slabs':{'systems':[{'id':'floor','openings':[hole]}]}}
    payload={'slab_audit':{'openings':[{'id':'cut','system_id':'floor','status':'targeted_through_opening'}]}}
    assert not symbol_disposition_audit(classification,payload,decisions)['blockers']
    decisions['slabs']['systems'][0]['openings'][0]['footprint']=footprint(box(0,0,20,20))
    assert symbol_disposition_audit(classification,payload,decisions)['blockers']


def test_monitor_retains_attempts_failures_open_spans_and_does_not_invent_manual_time(tmp_path):
    a=begin(tmp_path,case='unknown',category='execution',label='first',operator='tool',operation='review')
    end(tmp_path,a['span_id'],status='blocked')
    b=begin(tmp_path,case='unknown',category='execution',label='second',operator='tool',operation='review',reason='decision change')
    end(tmp_path,b['span_id'],status='completed')
    begin(tmp_path,case='unknown',category='manual',label='unfinished')
    result=summarize(tmp_path)
    assert result['cases']['unknown']['reruns_by_operation']=={'review':1}
    assert result['cases']['unknown']['operation_statuses']=={'blocked':1,'completed':1}
    assert len(result['incomplete_spans'])==1
    assert result['cases']['unknown']['exclusive_seconds']['manual']==0
    assert not result['pure_LLM_time_measured']


def test_monitor_nested_checks_and_user_wait_overlap_count_once(tmp_path):
    origin=datetime(2026,1,1,tzinfo=timezone.utc)
    def span(identity,category,a,b):
        for kind,seconds in [('begin',a),('end',b)]:
            row={'event_id':identity+kind,'kind':kind,'span_id':identity,'utc':(origin+timedelta(seconds=seconds)).isoformat(),
                 'case':'case','category':category,'status':'pass','label':identity}
            (tmp_path/(identity+kind+'.json')).write_text(json.dumps(row))
    span('manual','manual',0,20);span('command','execution',5,15);span('check','checking',8,12);span('wait','user_wait',0,25)
    r=summarize(tmp_path)['cases']['case']
    assert r['exclusive_seconds']=={'manual':10,'execution':10,'checking':0,'user_wait':5,'other':0}
    assert r['checking_inclusive_seconds']==4
    assert r['unattributed_seconds']==0


def test_version_bound_decision_edits_preserve_parent_and_reject_stale_or_derived_edits():
    old={'source_sha256':'source','object_overrides':{}}
    patch={'schema':'dwg-job-decision-patch-v1','source_sha256':'source','expected_decisions_file_sha256':'version',
           'reason':'Measured actual source host','edits':[{'op':'set','path':['object_overrides','candidate/with/slash','primary_source_layer'],'value':'vendor'}]}
    updated=apply_patch(old,patch,source_sha256='source',decisions_file_sha256='version')
    assert not old['object_overrides']
    assert updated['object_overrides']['candidate/with/slash']['primary_source_layer']=='vendor'
    with pytest.raises(WorkflowError):apply_patch(old,patch,source_sha256='source',decisions_file_sha256='new')
    patch['edits'][0]['path']=['prepared_base_height_rules','fake']
    with pytest.raises(WorkflowError):apply_patch(old,patch,source_sha256='source',decisions_file_sha256='version')


@pytest.mark.parametrize('width,drift,limit',[(173,.23,.3),(265,.51,.6),(91,.12,.2)])
def test_host_proposals_measure_local_drift_and_do_not_change_source_hosts(width,drift,limit):
    from shapely.geometry import Polygon
    a=Polygon([(-700,0),(0,0),(drift,width),(-700,width)])
    b=box(1100,0,1700,width)
    hosts=[{'id':str(i),'category':'architectural_wall','source_entity_ids':[str(i)],'footprint':footprint(p)}for i,p in enumerate([a,b])]
    original=deepcopy(hosts)
    result=host_alignment_proposal([[0,0],[1100,0]],hosts,maximum_deviation_mm=limit,
        search_mm=450,recess_mm=150,current_tolerance_mm=.1)
    assert result['status']=='measured_local_host_proposal_requires_review'
    assert result['proposed_alignment_tolerance_mm']==pytest.approx(drift)
    assert result['host_audit']['wall_thickness_mm']==pytest.approx(width)
    assert result['host_audit']['span_mm']==pytest.approx(1100-drift/2)
    assert hosts==original
    too_small=host_alignment_proposal([[0,0],[1100,0]],hosts,maximum_deviation_mm=.11,
        search_mm=450,recess_mm=150,current_tolerance_mm=.1)
    assert too_small['status']=='no_supported_micro_skew_proposal'


def test_equivalent_candidate_mapping_does_not_transfer_approval_or_map_real_changes():
    a={'id':'old','source_entity_ids':['one'],'source_plane_z_mm':0,'footprint':{'outer':[[0,0],[100,0],[100,50],[0,50]],'holes':[]}}
    b=deepcopy(a);b['id']='new';b['footprint']['outer'].insert(1,[50,0])
    result=equivalent_candidate_mapping([a],[b])
    assert result[0]['current_id']=='new' and not result[0]['approval_transferred']
    b['footprint']['outer'][1][1]=1
    assert not equivalent_candidate_mapping([a],[b])


@pytest.mark.parametrize('angle',[0,37,90])
def test_junction_proposals_only_add_source_supported_bounded_material(angle):
    p=box(0,0,2100,179); coords=list(p.exterior.coords)
    lines=[LineString([a,b])for a,b in zip(coords,coords[1:])]
    # One known short source gap, no supplied model patch or expected location.
    long=max(lines,key=lambda l:l.length);lines.remove(long)
    a,b=long.coords[0],long.coords[-1];t=.42
    first=(a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t)
    second=(first[0]+(b[0]-a[0])/long.length*2,first[1]+(b[1]-a[1])/long.length*2)
    lines += [LineString([a,first]),LineString([second,b])]
    lines=[affinity.rotate(l,angle,origin=(0,0))for l in lines]
    rows=[{'entity_id':str(i),'handle':str(i),'type':'LINE','owner_block':'*Model_Space','layer':'custom',
      'start':{'x':l.coords[0][0],'y':l.coords[0][1]},'end':{'x':l.coords[-1][0],'y':l.coords[-1][1]}}for i,l in enumerate(lines)]
    cfg={'wall_layers':['custom'],'maximum_material_hydraulic_width_mm':500,'maximum_material_inradius_mm':300}
    proposed=junction_proposals(SourceIndex({'entities':rows}),cfg,[],maximum_extension_mm=3)
    assert proposed['candidates']
    actual=shape_of(proposed['candidates'][0]);expected=affinity.rotate(p,angle,origin=(0,0))
    assert actual.symmetric_difference(expected).area<.0001
    assert not junction_proposals(SourceIndex({'entities':rows}),cfg,[],maximum_extension_mm=1)['candidates']


def test_structured_revision_applies_before_recipe_and_preserves_frozen_rules(tmp_path):
    from test_shared_job_workflow import fixture
    from dwg_semantic.base_assembly import prepare_base_job
    from dwg_semantic.pipeline import revise_job
    from dwg_semantic.workflow_io import digest_file, _read, _write
    job,d,dec,_=fixture(tmp_path/'original', base=0)
    roof_boundary = deepcopy(d['entities'][0])
    roof_boundary.update(entity_id='roof-boundary', handle='roof', layer='Roof evidence',
                         original_layer='Roof evidence')
    d['entities'].append(roof_boundary)
    dec['layer_mapping']['Roof evidence'] = {'category': 'reference', 'reason': 'Roof slab source contour'}
    dec['slabs'] = {
        'enabled': True, 'confirmed_scope': True, 'floor_datum_m': 0,
        'derived_tag': {'tag': 'Roof slab', 'source_layer': 'Roof slab', 'kind': 'derived'},
        'systems': [{
            'id': 'roof', 'role': 'overhead', 'extent': footprint(box(0, 0, 1800, 175)),
            'source_entity_ids': ['roof-boundary'], 'default_top_z_mm': 3991, 'default_thickness_mm': 200,
            'zones': [], 'openings': [], 'evidence': 'Exact source roof boundary',
        }],
    }
    _write(job/'document.json', d)
    _write(job/'decisions.json', dec)
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status'] == 'ready_for_review'
    patch={'schema':'dwg-job-decision-patch-v1','source_sha256':d['intake']['source_sha256'],
      'expected_decisions_file_sha256':digest_file(job/'decisions.json'),'reason':'New measured source height',
      'edits':[{'op':'set','path':['layer_mapping','供應者材料甲','height_mm'],'value':3791}]}
    path=tmp_path/'patch.json';_write(path,patch);before={p.name:p.read_bytes() for p in job.glob('*.json')}
    child=tmp_path/'child';result=revise_job(job,child,decisions_patch=path)
    base=_read(child/'prepared-building-base.plan.json')
    assert base['groups'][0]['height_mm']==3791
    assert (child/'rules.json').read_bytes()==(job/'rules.json').read_bytes()
    assert before=={p.name:p.read_bytes() for p in job.glob('*.json')}
    assert not (child/'approval.json').exists()
    assert result['input_hashes']['decision-edit.json']==digest_file(child/'decision-edit.json')
    assert not list(tmp_path.glob('.child.staging-*'))


@pytest.mark.parametrize('angle',[0,31,90,-113])
def test_internal_projection_cannot_split_one_source_cross_into_missing_cells(angle):
    rows,cfg,p=source_case(angle=angle,width=2200,depth=1170,offset=(123000,-78000))
    line=affinity.translate(affinity.rotate(LineString([(1496,0),(1496,1170)]),angle,origin=(0,0)),123000,-78000)
    rows.append({'entity_id':'internal-projection','handle':'internal-projection','type':'LINE','layer':'vendor-projection',
       'owner_block':'*Model_Space','start':{'x':line.coords[0][0],'y':line.coords[0][1]},
       'end':{'x':line.coords[-1][0],'y':line.coords[-1][1]}})
    cfg['boundary_layers']=['vendor-projection']
    result=local_symbol_audit(SourceIndex({'entities':rows}),cfg)
    assert not result['review_requests'] and len(result['regions'])==1
    r=result['regions'][0]
    assert shape_of(r).symmetric_difference(p).area<=.01*p.length
    assert r['boundary_role_view']=='material_defining_source_boundaries'
    assert 'internal-projection' in r['ignored_internal_projection_source_entity_ids']
    # A material-role partition is not silently ignored as a projection.
    rows[-1]['layer']='vendor-outline'
    result=local_symbol_audit(SourceIndex({'entities':rows}),cfg)
    assert not result['regions'] and result['review_requests']


def test_source_precision_closes_only_measured_noise_and_does_not_snap_a_real_gap():
    rows,cfg,p=source_case(width=2360,depth=880)
    rows[0]['end']['x']+=.003
    r=local_symbol_audit(SourceIndex({'entities':rows}),cfg)
    assert len(r['regions'])==1
    assert r['regions'][0]['source_normalization_audit']['maximum_boundary_displacement_mm']<=.015
    rows[0]['end']['x']+=2
    r=local_symbol_audit(SourceIndex({'entities':rows}),cfg)
    assert not r['regions'] and r['review_requests']


def test_unresolved_strong_cross_blocks_even_when_source_layer_is_reference():
    rows,cfg,_=source_case();r=local_symbol_audit(SourceIndex({'entities':rows[1:]}),cfg)
    assert r['review_requests']
    c={'automatic_plan':{'slab_openings':{'source_symbol_review_requests':r['review_requests']}}}
    d={'layer_mapping':{'vendor-symbol':{'category':'reference'}},'slabs':{'systems':[{'id':'floor','openings':[]}]}}
    checked=symbol_disposition_audit(c,{},d)
    assert checked['blockers'][0]['code']=='source_symbol_boundary_requires_review'
    d['slabs']['region_overrides']={'mark:0':{'action':'retain','reason':'Source legend explicitly identifies this as retained slab'}}
    assert not symbol_disposition_audit(c,{},d)['blockers']


def test_large_coordinate_projection_parts_use_actual_intersections_and_preserve_real_overlap_block():
    from dwg_semantic.wall_under_roof import _projection_shape
    from shapely.ops import unary_union
    shapes=[box(190000.003, -173000.007, 228000.003, -137000.007),
            box(228000.005,-149000.001,228113.119,-148887.889),
            box(189884.557,-169000.113,189999.999,-168900.997)]
    result=_projection_shape({'parts':[footprint(p)for p in shapes]})
    assert result.equals(unary_union(shapes))
    shapes.append(box(227999,-149000,228002,-148900))
    with pytest.raises(ValueError,match='overlap'):_projection_shape({'parts':[footprint(p)for p in shapes]})


@pytest.mark.parametrize('angle',[0,39,-90])
def test_final_actual_jamb_bearing_consumes_only_this_openings_measured_tolerance(angle):
    from shapely.geometry import Polygon
    from dwg_semantic.source_gap_material import verified_bearing
    from dwg_semantic.opening_recognition import host_footprint
    transform=lambda p:affinity.translate(affinity.rotate(p,angle,origin=(0,0)),123000,-87000)
    shapes=[transform(Polygon([(-700,0),(0,0),(.34,200),(-700,200)])),transform(box(1100,0,1700,200))]
    axis=list(transform(LineString([(0,0),(1100,0)])).coords)
    hosts=[{'id':str(i),'category':'architectural_wall','source_entity_ids':[str(i)],'footprint':footprint(p)}for i,p in enumerate(shapes)]
    h=host_footprint(axis,hosts,tolerance=.35,allow_frame_bearing=True)
    opening=shape_of(h['footprint']);r={'id':'opening-a','opening_assembly_audit':{'axis_world_mm':axis,'host_audit':h}}
    possible=list(zip(hosts,shapes))
    assert not verified_bearing(opening,r,possible,.1)
    h['source_bound_local_alignment_decision']={'tolerance_mm':.35,'reason':'Measured current native jamb drift'}
    h['alignment_candidate_id']='opening-a'
    actual=verified_bearing(opening,r,possible,.1)
    assert actual['actual_model_bearing_tolerance_mm']==.35
    h['alignment_candidate_id']='other-opening'
    assert not verified_bearing(opening,r,possible,.1)
