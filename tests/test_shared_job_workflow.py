"""Synthetic contracts across heterogeneous sources; no historical CAD answers."""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon

from dwg_semantic import default_rules_path
from dwg_semantic.job_context import load_job_context, digest
from dwg_semantic.base_assembly import (prepare_base_job, assemble_building_base,
    verify_assembly_recipe, apply_source_composites, COMPOSITE_SCHEMA)
from dwg_semantic.workflow_observation import diagnose_job, issue_summary, workflow_scope, measured
from dwg_semantic.workflow_io import _read, _write, digest_file, WorkflowError
from dwg_semantic.pipeline import review_job, inventory_layers, approve_job, revise_job
from dwg_semantic.modeling import prepare_model


def fixture(root, *, angle=0, offset=(0,0), height=2875, base=-135, layer='供應者材料甲', input_units='mm'):
    root.mkdir(parents=True,exist_ok=True);source=root/'source.dwg';source.write_bytes(str((angle,offset,height,layer,input_units)).encode())
    polygon=translate(rotate(Polygon([(0,0),(1800,0),(1800,175),(0,175)]),angle,origin=(0,0)),*offset)
    points=list(polygon.exterior.coords)[:-1]
    d={'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm',
         'input_units':input_units,'scale_to_mm':10 if input_units=='cm'else 1,'blockers':[],'dependencies':[]},
       'entities':[{'type':'LWPOLYLINE','entity_id':'material:a','handle':'a','layer':layer,'original_layer':layer,
          'owner_block':'*Model_Space','closed':True,'vertices':[{'x':x,'y':y}for x,y in points]}]}
    dec={'source_sha256':d['intake']['source_sha256'],'layer_mapping':{layer:{'category':'architectural_wall',
         'height_mm':height,'base_z_mm':base,'footprint_confirmed':True}}}
    rules=json.loads(default_rules_path().read_text(encoding='utf-8'))
    job=root/'job';job.mkdir()
    for name,value in [('document.json',d),('classification.json',{}),('rules.json',rules),
                       ('decisions.json',dec),('layers.json',inventory_layers(d,{})),('job.json',{})]:_write(job/name,value)
    return job,d,dec,polygon


@pytest.mark.parametrize('angle,offset,height,base,layer,units',[
    (0,(0,0),2875,-135,'供應者材料甲','mm'),
    (37,(12000,-8000),4050,175,'other consultant envelope','cm'),
    (90,(-500000,700000),1635,620,'X$0$甲_框料','mm'),
    (-123,(20000000,-30000000),5100,-450,'Κέλυφος','cm')])
def test_formal_base_preserves_source_geometry_and_case_dimensions(tmp_path,angle,offset,height,base,layer,units):
    job,d,dec,polygon=fixture(tmp_path,angle=angle,offset=offset,height=height,base=base,layer=layer,input_units=units)
    original=prepare_model(d,{},dec);output=job/'prepared-building-base.plan.json'
    result=prepare_base_job(job,output)
    assert result['status']=='ready_for_review' and not result['approval_granted']
    candidate=_read(output);g=candidate['groups'][0]
    assert Polygon(g['outer'],g['holes']).symmetric_difference(polygon).area<.01
    assert (g['base_z_mm'],g['height_mm'],g['tag'])==(base,height,layer)
    assert g['source_entity_ids']==original['groups'][0]['source_entity_ids']
    verify_assembly_recipe(candidate,d,_read(job/'classification.json'),_read(job/'decisions.json'))
    assert not (job/'approval.json').exists() and not list(job.glob('*.skp'))


def test_base_replay_rejects_geometry_and_height_rule_tampering(tmp_path):
    job,d,dec,_=fixture(tmp_path);out=job/'prepared-building-base.plan.json';prepare_base_job(job,out)
    c=_read(job/'classification.json');effective=_read(job/'decisions.json');base=_read(out)
    altered=deepcopy(base);altered['groups'][0]['outer'][0][0]+=7
    with pytest.raises(WorkflowError,match='獨立組裝'):verify_assembly_recipe(altered,d,c,effective)
    effective['prepared_base_height_rules'][base['groups'][0]['id']]['height_mm']+=1
    with pytest.raises(WorkflowError,match='衍生規則'):verify_assembly_recipe(base,d,c,effective)


def test_unknown_height_stays_blocked_without_writing_derived_decisions(tmp_path):
    job,d,dec,_=fixture(tmp_path);dec['layer_mapping']['供應者材料甲']['height_mm']=None;_write(job/'decisions.json',dec)
    before={p.name:digest_file(p)for p in job.iterdir()if p.is_file()}
    result=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert result['status']=='blocked' and not result['base_written']
    assert before=={p.name:digest_file(p)for p in job.iterdir()if p.is_file()}


def test_readonly_context_and_diagnostics_do_not_migrate_or_approve(tmp_path):
    job,d,dec,_=fixture(tmp_path);before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    view=load_job_context(job)
    assert view['view']['decision_state']=='draft'
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model',side_effect=AssertionError('no app reads')):
        report=diagnose_job(job,workflow='sync')
    assert report['context']['applied_state']=='requires_fresh_native_observation'
    assert not report['geometry_recomputed'] and not report['approval_granted']
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}


def test_initial_and_sync_resolve_same_approved_job_and_reject_draft_change(tmp_path):
    from test_sync_decisions import job_case
    from dwg_semantic.sync_decisions import resolve_job_context
    c=job_case(tmp_path);loaded=load_job_context(c['job']);resolved=resolve_job_context(c['job'],c['doc'],c['live'])
    assert loaded['approved'] and loaded['decisions']==resolved['decisions']
    assert loaded['view']['decisions_sha256']==resolved['intent']['decisions_sha256']
    c['decisions']['notes']='new draft';_write(c['job']/'decisions.json',c['decisions'])
    assert load_job_context(c['job'])['view']['decision_state']=='draft'
    assert resolve_job_context(c['job'],c['doc'],c['live'])['status']=='review_required'


def test_prepare_base_review_and_approval_bind_same_exact_recipe(tmp_path):
    job,d,dec,_=fixture(tmp_path);out=job/'prepared-building-base.plan.json';prepare_base_job(job,out)
    review=review_job(job)
    assert review['status']=='ready_for_confirmation'
    assert 'prepared-building-base.plan.json' in review['input_hashes']
    assert review['diagnostics']['issue_count']==0
    approve_job(job,confirmation='Synthetic test approval, not a user model',expected_review=review['review_sha256'])
    assert load_job_context(job)['approved']
    with pytest.raises(WorkflowError,match='核定'):prepare_base_job(job,tmp_path/'other.json')


def composite_fixture(root):
    job,d,dec,polygon=fixture(root,layer='來源材線')
    points=list(polygon.exterior.coords);d['entities']=[{'entity_id':f'edge:{i}','handle':str(i),'owner_block':'*Model_Space',
      'type':'LINE','layer':'來源材線','start':{'x':a[0],'y':a[1]},'end':{'x':b[0],'y':b[1]}}
      for i,(a,b)in enumerate(zip(points,points[1:]))]
    ids=[e['entity_id']for e in d['entities']]
    recipe={'schema':COMPOSITE_SCHEMA,'source_sha256':d['intake']['source_sha256'],'components':[{
      'id':'explicit-material','category':'architectural_wall','source_entity_ids':ids,'source_layer':'來源材線',
      'footprint':{'outer':points[:-1],'holes':[]},'reason':'Four observed material boundaries; explicit candidate only'}]}
    dec['object_overrides']={'explicit-material':{'category':'architectural_wall','primary_source_layer':'來源材線',
        'base_z_mm':-135,'height_mm':2875,'footprint_confirmed':True}}
    _write(job/'document.json',d);_write(job/'decisions.json',dec);_write(job/'layers.json',inventory_layers(d,{}))
    file=root/'composites.json';_write(file,recipe);return job,d,dec,recipe,file


@pytest.mark.parametrize('mutation',['wrong_source','unknown_id','duplicate','height','invalid_polygon'])
def test_composite_input_cannot_smuggle_case_rules_or_foreign_sources(tmp_path,mutation):
    job,d,dec,r,file=composite_fixture(tmp_path)
    if mutation=='wrong_source':r['source_sha256']='other'
    elif mutation=='unknown_id':r['components'][0]['source_entity_ids']=['unobserved']
    elif mutation=='duplicate':r['components'].append(deepcopy(r['components'][0]))
    elif mutation=='height':r['components'][0]['height_mm']=9999
    else:r['components'][0]['footprint']['outer']=[[0,0],[1,1],[0,1],[1,0]]
    with pytest.raises(WorkflowError):apply_source_composites(d,{},r)


def test_composite_recipe_survives_recognition_refresh_and_is_approval_bound(tmp_path):
    job,d,dec,r,file=composite_fixture(tmp_path);out=job/'prepared-building-base.plan.json'
    result=prepare_base_job(job,out,composites=file)
    assert result['status']=='ready_for_review',result
    review=review_job(job)
    assert review['status']=='ready_for_confirmation',review['blockers']
    assert review['input_hashes']['source-composites.json']==digest_file(job/'source-composites.json')
    child=tmp_path/'revised';revise_job(job,child)
    assert (child/'source-composites.json').read_bytes()==(job/'source-composites.json').read_bytes()


def test_issue_groups_keep_individual_evidence_and_do_not_claim_causality():
    issues=[{'code':'missing_role','source_entity_ids':['one']},{'code':'missing_role','source_entity_ids':['two']},'message']
    summary=issue_summary(issues)
    assert summary['issue_count']==3 and summary['group_count']==2
    assert summary['groups'][0]['issue_indices']==[0,1]
    assert summary['groups'][0]['source_entity_ids']==['one','two']
    assert not summary['groups'][0]['common_cause_inferred']


def test_measurement_nested_spans_are_not_summed_twice(tmp_path):
    job=tmp_path/'job';job.mkdir()
    @workflow_scope('initial','test')
    def action(job):
        return measured('outer',lambda:measured('inner',lambda:{'status':'pass'}))
    assert action(job)=={'status':'pass'}
    report=_read(next((job/'performance').glob('*.json')))
    assert {s['depth']for s in report['stages']}=={0,1}
    top=sum(s['duration_seconds']for s in report['stages']if s['depth']==0)
    assert abs(report['total_seconds']-top-report['unattributed_seconds'])<1e-6


def test_context_detects_files_changed_during_read(tmp_path):
    job,d,dec,_=fixture(tmp_path)
    from dwg_semantic import job_context
    original=job_context.load_job_rule_context
    def changed(path,**kwargs):
        result=original(path,**kwargs);dec['notes']='concurrent edit';_write(job/'decisions.json',dec);return result
    with patch('dwg_semantic.job_context.load_job_rule_context',side_effect=changed):
        with pytest.raises(WorkflowError,match='讀取期間'):load_job_context(job)


def test_measured_keyword_calls_and_persistence_failure_do_not_retry(tmp_path):
    job=tmp_path/'job';job.mkdir();calls=[]
    @workflow_scope('initial','keyword')
    def operation(job):calls.append(job);return {'status':'pass'}
    assert operation(job=job)=={'status':'pass'}
    with patch('pathlib.Path.mkdir',side_effect=PermissionError('isolated observation failure')):
        assert operation(job=job)=={'status':'pass'}
    assert calls==[job,job]


def test_base_preserves_window_sill_opening_head_and_independent_railing(tmp_path):
    job,d,dec,_=fixture(tmp_path,height=3650,base=0)
    def rect(identity,layer,x0,y0,x1,y1):
        return {'entity_id':identity,'handle':identity,'type':'LWPOLYLINE','owner_block':'*Model_Space',
         'layer':layer,'closed':True,'vertices':[{'x':x,'y':y}for x,y in[(x0,y0),(x1,y0),(x1,y1),(x0,y1)]]}
    d['entities'] += [rect('window','不同供應者開口',400,0,1200,175),rect('rail','獨立配件',0,1000,1800,1100)]
    dec['layer_mapping'].update({'不同供應者開口':{'category':'opening','base_z_mm':815,'height_mm':925,'footprint_confirmed':True},
       '獨立配件':{'category':'curtain_accessory','base_z_mm':235,'height_mm':1035,'footprint_confirmed':True,'semantic_subrole':'railing_independent'}})
    _write(job/'document.json',d);_write(job/'decisions.json',dec);_write(job/'layers.json',inventory_layers(d,{}))
    out=job/'prepared-building-base.plan.json';result=prepare_base_job(job,out)
    assert result['status']=='ready_for_review',result
    base=_read(out);opening=base['opening_audit'][0]
    assert (opening['base_z_mm'],opening['height_mm'])==(815,925)
    assert any(g.get('opening_part_role')=='sill' and g['height_mm']==815 for g in base['groups'])
    rail=next(g for g in base['groups']if g['source_layer']=='獨立配件')
    assert (rail['base_z_mm'],rail['height_mm'])==(235,1035)
    verify_assembly_recipe(base,d,_read(job/'classification.json'),_read(job/'decisions.json'))


def test_unresolved_stair_locator_is_presentation_only():
    from dwg_semantic.source_network import source_regions
    from dwg_semantic.plan_geometry import SourceIndex
    from dwg_semantic.recognition_review import _records
    d={'entities':[{'entity_id':'stair-mark','type':'LINE','owner_block':'*Model_Space','layer':'階梯定位',
       'start':{'x':21,'y':37,'z':0},'end':{'x':271,'y':137,'z':0}}],'resolved_instances':[]}
    cfg={'boundary_layers':[],'symbol_layers':[],'minimum_region_area_mm2':1,'stair_layers':['階梯定位'],
      'wall_layers':[],'column_layers':[],'window_layers':[],'door_layers':[],'elevator_layers':[],
      'minimum_stair_mark_length_mm':10,'stair_mark_membership_mm':0,'minimum_opening_span_mm':50,
      'minimum_diagonal_projection_mm':10,'minimum_cross_inside_ratio':.9,'cross_endpoint_membership_mm':.1}
    result=source_regions(SourceIndex(d),[],[],[],cfg);pending=result['stair_boundary_review_requests'][0]
    assert pending['locator_bounds_mm']==[21,37,271,137] and 'footprint'not in pending
    assert pending['status']=='exact_stair_enclosure_boundary_requires_review' and not result['staircase_openings']
    records=_records({'wall_materials':[],'columns':[],'facade_systems':[],'door_assemblies':[],
                     'slab_openings':result,'counts':result['counts']})
    assert records[0]['group']=='stair_review' and records[0]['outline']


def source_report_fixture(root, *, unresolved=None):
    """Small saved mixed candidates; generated here, never from a CAD case."""
    root.mkdir(parents=True,exist_ok=True)
    source=root/'synthetic-source.txt'
    source.write_bytes(b'Synthetic selector contract input; not a DWG.\n')
    def entity(key,layer,y):
        return {'type':'LINE','entity_id':key,'layer':layer,'original_layer':layer,
                'owner_block':'*Model_Space','start':{'x':0,'y':y},'end':{'x':6,'y':y}}
    entities=[entity('source:alpha','Layer Alpha',0),entity('source:beta','Layer Beta',3),
              {**entity('source:placed','0',6),'effective_layer':'Layer Gamma'}]
    profiles=[{'loop_index':i,'loop_type':'outer','inner_loop_indices':[],
               'source_entity_ids':ids,'footprint':{'outer':[[0,i],[2,i],[2,i+1],[0,i+1]],'holes':[]}}
              for i,ids in enumerate([['source:alpha'],['source:alpha','source:beta'],['source:placed']])]
    if unresolved=='unknown':profiles[0]['source_entity_ids']=['source:not-present']
    elif unresolved=='missing':profiles[0].pop('source_entity_ids')
    elif unresolved=='missing-layer':
        entities[0]['layer']='';entities[0]['original_layer']=''
    elif unresolved=='conflict':entities.append(entity('source:alpha','Layer Beta',9))
    elif unresolved=='partial-unknown':profiles[0]['source_entity_ids'].append('source:not-present')
    elif unresolved is not None:raise ValueError('Unknown synthetic fixture variant: '+unresolved)
    document={'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm',
                       'input_units':'mm','scale_to_mm':1,'blockers':[],'dependencies':[]},'entities':entities}
    automatic={'wall_materials':[{'id':'candidate:alpha','source_entity_ids':['source:alpha'],
                                 'source_layer':'Layer Alpha','purpose':'synthetic material'}],
               'columns':[{'id':'candidate:beta','source_entity_ids':['source:beta'],
                           'source_layers':['Layer Beta'],'purpose':'synthetic column'}],
               'facade_systems':[{'id':'system:panels','hatch_profiles':profiles}]}
    rules=json.loads(default_rules_path().read_text(encoding='utf-8'))
    job=root/'job';job.mkdir()
    for name,value in [('document.json',document),('classification.json',{'automatic_plan':automatic}),
                       ('decisions.json',{'source_sha256':document['intake']['source_sha256'],'layer_mapping':{}}),
                       ('rules.json',rules),('job.json',{}),('review.json',{'status':'blocked','blockers':[]})]:
        _write(job/name,value)
    return job,automatic
