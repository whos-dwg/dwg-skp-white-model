"""Fixed slab systems and original geometry engines; native boundary mocked."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file
from test_change_impact import native_boundary,patch_file
from test_opening_height_local import fixture,physical


def slab_case(root):
    from test_automatic_plan_recognition import rect
    job,_=fixture(root)
    document=_read(job/'document.json');dec=_read(job/'decisions.json')
    # Replace the broad roof with an independent same-layer far system.
    a=dec['slabs']['systems'][0];a['extent']={'outer':[[-500,-500],[7000,-500],[7000,3000],[-500,3000]],'holes':[]}
    original=next(r for r in document['entities']if r['entity_id']=='s::roof-boundary')
    original['vertices']=[{'x':x,'y':y}for x,y in a['extent']['outer']]
    b=deepcopy(a);b.update(id='far-roof',source_entity_ids=['s::far-roof-boundary'],
        extent={'outer':[[10000,-500],[15000,-500],[15000,3000],[10000,3000]],'holes':[]})
    dec['slabs']['systems'].append(b)
    row=rect('s::far-roof-boundary','A-OUTLINE',10000,-500,15000,3000);row['source_file']=document['intake']['source_path']
    document['entities'].append(row)
    _write(job/'document.json',document);_write(job/'decisions.json',dec)
    return job


def complex_case(root,*,cuts=True):
    from test_automatic_plan_recognition import rect
    job=slab_case(root);document=_read(job/'document.json');dec=_read(job/'decisions.json')
    source=document['intake']['source_path']
    def add(identity,layer,x1,y1,x2,y2):
        row=rect(identity,layer,x1,y1,x2,y2);row['source_file']=source;document['entities'].append(row)
        return {'outer':[[x1,y1],[x2,y1],[x2,y2],[x1,y2]],'holes':[]}
    add('s::column','COLUMNS',3350,1200,3550,1500)
    add('s::curtain','CURTAINS',2200,600,3600,700)
    add('s::accessory','ACCESSORIES',2200,800,3500,850)
    add('s::cut-wall','A-WALL',2200,1000,3600,1100)
    add('s::future','A-WALL',7500,0,8500,200)
    dec['layer_mapping'].update({key:{'category':cat,'base_z_mm':0,'height_mm':3200,'footprint_confirmed':True}
        for key,cat in [('COLUMNS','column'),('CURTAINS','curtain'),('ACCESSORIES','curtain_accessory')]})
    from dwg_semantic.vertical_extent import FIELD,SCHEMA
    dec['object_overrides']['s::accessory']={'category':'curtain_accessory','base_z_mm':0,'height_mm':1200,
        'footprint_confirmed':True,FIELD:{'schema':SCHEMA,'basis':'explicit_job_dimensions','source_entity_ids':['s::accessory'],
            'base_z_mm':0,'top_z_mm':1200,'reason':'Explicit source accessory extent'}}
    backdrop=add('s::backdrop','A-OUTLINE',-1000,-1000,16000,4000)
    dec['slabs']['systems'].append({'id':'backdrop','role':'overhead','extent':backdrop,'source_entity_ids':['s::backdrop'],
        'default_top_z_mm':4600,'default_thickness_mm':200,'zones':[],'openings':[],'evidence':'Actual fallback high roof'})
    floor=add('s::floor','A-OUTLINE',2000,500,4000,1800)
    drop=add('s::drop','A-OUTLINE',3000,500,4000,1800)
    hole=add('s::hole','A-OUTLINE',3600,1300,3850,1550)
    dec['slabs']['systems'].append({'id':'floor','role':'floor','extent':floor,'source_entity_ids':['s::floor'],
        'default_top_z_mm':800,'default_thickness_mm':200,
        'step_risers':{'enabled':True,'thickness_mm':200,'profile':'edge_aligned_full_depth'},
        'zones':[{'id':'drop','footprint':drop,'method':'explicit','top_z_mm':500,'thickness_mm':200,'source_entity_ids':['s::drop']}],
        'openings':[{'id':'hole','footprint':hole,'applies_to_system_id':'floor','source_entity_ids':['s::hole'],'evidence':{'method':'confirmed_source_opening'}}]})
    dec['building_slab_cuts']={'enabled':cuts,'operation':'subtract_rc_material_only',
        'target_component_ids':['s::column','s::curtain','s::accessory','s::cut-wall'],
        'target_categories':['architectural_wall','column','curtain','curtain_accessory']}
    _write(job/'document.json',document);_write(job/'decisions.json',dec)
    return job


def test_scoped_slab_engine_merges_exact_full_shell_recipe(tmp_path):
    from dwg_semantic.slab_modeling import prepare_slabs
    from dwg_semantic.slab_replay import merge_results
    job=slab_case(tmp_path/'source');doc=_read(job/'document.json');cfg=_read(job/'decisions.json')['slabs']
    old=prepare_slabs(doc,cfg);assert not old['blockers'],old['blockers']
    cfg['systems'][0]['default_top_z_mm']=3600
    delta=prepare_slabs(doc,cfg,_system_scope={'roof'})
    merged=merge_results(old,delta,{'roof'},delta['slab_replay_recipe']['config'])
    full=prepare_slabs(doc,cfg)
    assert merged==full


@pytest.mark.parametrize('prepared',[False,True])
def test_slab_thickness_without_openings_is_still_local(tmp_path,native_boundary,prepared):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    job=slab_case(tmp_path/'source');doc=_read(job/'document.json');dec=_read(job/'decisions.json')
    doc['entities']=[r for r in doc['entities']if r['entity_id']not in {'s::door','s::window'}]
    dec['object_overrides']={}
    dec['building_slab_cuts']={'enabled':False}
    _write(job/'document.json',doc);_write(job/'decisions.json',dec)
    if prepared:assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    file=patch_file(job,tmp_path/'patch.json',['slabs','systems',0,'default_thickness_mm'],300)
    local=revise_job(job,tmp_path/'local',decisions_patch=file)
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change'
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),doc,
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('prepared',[False,True])
def test_source_bound_stair_owner_changes_rebuild_real_holes(tmp_path,native_boundary,prepared):
    from test_change_impact import make_job
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    job,stair=make_job(tmp_path/'source')
    if prepared:assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    file=patch_file(job,tmp_path/'patch.json',['slabs','stair_opening_bindings',stair,'applies_to_system_ids'],['roof'])
    local=revise_job(job,tmp_path/'local',decisions_patch=file)
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change',local['change_impact']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    decisions=_read(tmp_path/'local/decisions.json')
    assert not decisions['slabs']['systems'][0]['openings']
    assert decisions['slabs']['systems'][1]['openings'][0]['applies_to_system_id']=='roof'
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),_read(job/'document.json'),
            _read(tmp_path/'local/classification.json'),decisions)


def test_draft_stair_owner_review_uses_authenticated_mirrors(tmp_path,native_boundary):
    import shutil
    from test_change_impact import make_job
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.source_review import edit_decisions
    job,stair=make_job(tmp_path/'source');assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    copied=tmp_path/'copied';shutil.copytree(job,copied)
    file=patch_file(job,tmp_path/'patch.json',['slabs','stair_opening_bindings',stair,'applies_to_system_ids'],['roof'])
    edit_decisions(job,file);local=review_job(job)
    full=revise_job(copied,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change'
    assert physical(job)==physical(tmp_path/'full')


def test_prepared_fully_removed_accessory_recovers_from_original_source_recipe(tmp_path,native_boundary):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    from dwg_semantic.vertical_extent import FIELD
    job=complex_case(tmp_path/'source');doc=_read(job/'document.json');dec=_read(job/'decisions.json')
    row=next(r for r in doc['entities']if r['entity_id']=='s::accessory')
    row['vertices']=[{'x':x,'y':y}for x,y in [(3350,800),(3550,800),(3550,850),(3350,850)]]
    cfg=dec['object_overrides']['s::accessory'];cfg.update(base_z_mm=350,height_mm=100)
    cfg[FIELD].update(base_z_mm=350,top_z_mm=450)
    _write(job/'document.json',doc);_write(job/'decisions.json',dec)
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    old=_read(job/'model.plan.json')
    assert not any('s::accessory'in g['source_entity_ids']for g in old['groups'])
    assert any(r['status']=='fully_removed_by_confirmed_rc_material'for r in old['base_component_cut_audit']['cuts'])
    file=patch_file(job,tmp_path/'patch.json',['slabs','systems',3,'zones',0,'top_z_mm'],700)
    local=revise_job(job,tmp_path/'local',decisions_patch=file)
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change'
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    final=_read(tmp_path/'local/model.plan.json')
    assert any('s::accessory'in g['source_entity_ids']for g in final['groups'])
    assert final['base_component_cut_audit']==_read(tmp_path/'full/model.plan.json')['base_component_cut_audit']
    verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),doc,
        _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('route',['opening','source'])
def test_disabled_cut_policy_keeps_prior_local_routes(tmp_path,native_boundary,route):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job
    from dwg_semantic.source_revision import revise_source_job
    from test_source_revision_local import observe
    job=slab_case(tmp_path/'source');dec=_read(job/'decisions.json')
    dec['building_slab_cuts']={'enabled':False};_write(job/'decisions.json',dec)
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    if route=='opening':
        file=patch_file(job,tmp_path/'patch.json',['object_overrides','s::window','height_mm'],1600)
        local=revise_job(job,tmp_path/'local',decisions_patch=file)
        full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    else:
        source,current=observe(job,'detach')
        with patch('dwg_semantic.intake.extract_document',return_value=current):
            local=revise_source_job(job,tmp_path/'local',source)
            full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']==('local_opening_height'if route=='opening'else'local_source_junction'),local['change_impact']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')


def test_cut_policy_can_select_actual_height_fit_descendants(tmp_path,native_boundary):
    from dwg_semantic.pipeline import review_job,revise_job
    job=complex_case(tmp_path/'source');dec=_read(job/'decisions.json')
    dec['slabs']['systems'][0]['default_top_z_mm']=3600;_write(job/'decisions.json',dec)
    assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    old=_read(job/'model.plan.json');targets=[]
    for root in _read(job/'decisions.json')['building_slab_cuts']['target_component_ids']:
        matches=[g['id']for g in old['base_component_cut_audit']['original_groups']
            if g['id']==root or g.get('wall_under_roof_original_component_id')==root]
        assert matches;targets.extend(matches)
    file=patch_file(job,tmp_path/'patch.json',['building_slab_cuts','target_component_ids'],targets)
    local=revise_job(job,tmp_path/'local',decisions_patch=file)
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change'
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert _read(tmp_path/'local/model.plan.json')['base_component_cut_audit']==_read(tmp_path/'full/model.plan.json')['base_component_cut_audit']


@pytest.mark.parametrize('route',['review','source'])
def test_formal_slab_commands_publish_eligibility_and_rebuildable_results(tmp_path,native_boundary,capsys,route):
    import json
    from dwg_semantic.pipeline import main,review_job,approve_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    from dwg_semantic.workflow_io import WorkflowError
    job=complex_case(tmp_path/'source')
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    old=review_job(job,force_full=True);assert old['status']=='ready_for_confirmation'
    operations=[]
    if route=='review':
        file=patch_file(job,tmp_path/'patch.json',['slabs','systems',3,'zones',0,'top_z_mm'],600)
        for args in (['edit-decisions',str(job),'--patch-json',str(file),'--summary'],
            ['change-impact',str(job),'--summary'],['review',str(job),'--summary']):
            assert main(args)==0
            operations.append({'argv':args,'result':json.loads(capsys.readouterr().out)})
        assert operations[1]['result']['reuse_eligibility']['reuse_scope']=='slab_change'
        assert operations[1]['result']['reuse_eligibility']['slab_change']['slab_system_ids'] == {'count': 1}
        details = _read(Path(operations[1]['result']['full_result_file']))
        assert details['slab_change']['slab_system_ids'] == ['floor']
        destination=job
    else:
        current=_read(job/'document.json');source=Path(current['intake']['source_path'])
        row=next(r for r in current['entities']if r['entity_id']=='s::hole')
        row['vertices']=[{'x':x,'y':y}for x,y in [[3200,1200],[3850,1200],[3850,1550],[3200,1550]]]
        source.write_bytes(b'Fixed current hole contour from extractor substitute');current['intake']['source_sha256']=digest_file(source)
        destination=tmp_path/'local'
        args=['revise-source',str(job),'--to',str(destination),'--source',str(source),'--summary']
        with patch('dwg_semantic.intake.extract_document',return_value=current):assert main(args)==0
        operations.append({'argv':args,'result':json.loads(capsys.readouterr().out)})
    assert operations[-1]['result']['change_impact']['mode']=='local_slab_change'
    before=physical(destination)
    verify_assembly_recipe(_read(destination/'prepared-building-base.plan.json'),_read(destination/'document.json'),
        _read(destination/'classification.json'),_read(destination/'decisions.json'))
    later=review_job(destination,force_full=True);assert later['status']=='ready_for_confirmation',later['blockers']
    assert physical(destination)==before
    with pytest.raises(WorkflowError,match='雜湊'):approve_job(destination,confirmation='Synthetic boundary only',expected_review=old['review_sha256'])
    assert main(['change-impact-matrix'])==0
    matrix=json.loads(capsys.readouterr().out);assert'slab_change'in matrix['implemented_local_paths']
    _write(tmp_path/'formal-operations.json',{'native_boundary':'substitute_not_native_SDK_or_live_CAD',
        'source_observation':'substitute'if route=='source'else'fixed_normalized_source','operations':operations,'matrix':matrix})


@pytest.mark.parametrize('problem',['unknown_slab_field','mixed_notes','forged_model','source_drift','rules_drift'])
def test_slab_local_qualification_never_overrides_other_authority_guards(tmp_path,native_boundary,problem):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.change_impact import assess_reuse
    job=slab_case(tmp_path/'source');assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    dec=_read(job/'decisions.json');dec['slabs']['systems'][0]['default_top_z_mm']=3600
    if problem=='unknown_slab_field':dec['slabs']['systems'][0]['unknown_physical']=True
    elif problem=='mixed_notes':dec['notes']='Unrelated trace edit'
    elif problem=='forged_model':
        value=_read(job/'model.plan.json');value['groups'][0]['height_mm']=9999;value.update(validated=True,trusted=True)
        _write(job/'model.plan.json',value)
    elif problem=='source_drift':Path(_read(job/'document.json')['intake']['source_path']).write_bytes(b'Unobserved current source drift')
    else:
        rules=_read(job/'rules.json');rules['geometry']['max_curve_error_mm']=2;_write(job/'rules.json',rules)
    _write(job/'decisions.json',dec)
    with patch('dwg_semantic.slab_local.recalculate',side_effect=AssertionError('Invalid authority reached local engine')):
        assessment,_=assess_reuse(job,allow_explanations=True,allow_slab_changes=True)
    assert not assessment['eligible'],assessment


@pytest.mark.parametrize('when',['independent_slab','independent_material','source_after_calculation','base_after_write'])
def test_slab_replay_and_publication_drift_cannot_issue_authority(tmp_path,native_boundary,monkeypatch,when):
    from dwg_semantic import slab_modeling,base_assembly,presentation_review,slab_local
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.workflow_io import WorkflowError
    job=complex_case(tmp_path/'source')
    assert base_assembly.prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    file=patch_file(job,tmp_path/'patch.json',['slabs','systems',0,'default_top_z_mm'],3600)
    destination=tmp_path/'local';calls=[]
    if when=='independent_slab':
        original=slab_modeling.prepare_slabs
        def disagree(*args,**kwargs):
            result=original(*args,**kwargs)
            if kwargs.get('_system_scope')is not None:
                calls.append(True)
                if len(calls)==2:result['groups'][0]['faces'][0]['outer'][0][2]+=1
            return result
        monkeypatch.setattr(slab_modeling,'prepare_slabs',disagree)
    elif when=='independent_material':
        original=base_assembly.assemble_building_base
        def disagree(*args,**kwargs):
            result,effective=original(*args,**kwargs)
            if kwargs.get('_scope'):
                calls.append(True)
                if len(calls)==2:result['groups'][0]['height_mm']+=1
            return result,effective
        monkeypatch.setattr(base_assembly,'assemble_building_base',disagree)
    elif when=='source_after_calculation':
        original=slab_local.recalculate
        def drift(*args,**kwargs):
            result=original(*args,**kwargs)
            Path(_read(job/'document.json')['intake']['source_path']).write_bytes(b'Actual source changed during slab revision')
            return result
        monkeypatch.setattr(slab_local,'recalculate',drift)
    else:
        from dwg_semantic import publication
        original=publication.atomic_bytes
        def drift(path,value,**options):
            original(path,value,**options)
            if path==destination/'prepared-building-base.plan.json':
                external=_read(path);external['groups'][0]['height_mm']=4444;_write(path,external)
        monkeypatch.setattr(publication,'atomic_bytes',drift)
    with patch.object(presentation_review,'certify_review')as certify,pytest.raises(WorkflowError,match='不同|已改變'):
        revise_job(job,destination,decisions_patch=file)
    assert not certify.called and not(destination/'.validation-receipts/full-review.json').exists()
    if when.startswith('independent'):assert len(calls)==2
    if when=='base_after_write':assert _read(destination/'prepared-building-base.plan.json')['groups'][0]['height_mm']==4444


@pytest.mark.parametrize('prepared',[False,True])
@pytest.mark.parametrize('kind',['invalid_thickness','uncovered_roof','contradictory_owner'])
def test_invalid_slab_inputs_keep_full_failure_semantics(tmp_path,native_boundary,prepared,kind):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job
    job=complex_case(tmp_path/'source')
    if prepared:assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    choices={'invalid_thickness':(['slabs','systems',0,'default_thickness_mm'],-1),
        'uncovered_roof':(['slabs','systems',0,'default_top_z_mm'],100),
        'contradictory_owner':(['slabs','systems',3,'openings',0,'applies_to_system_id'],'nonexistent-system')}
    path,value=choices[kind];file=patch_file(job,tmp_path/'patch.json',path,value)
    if kind!='uncovered_roof':
        from dwg_semantic.workflow_io import WorkflowError
        failures=[]
        for force in (False,True):
            with pytest.raises(WorkflowError,match='前置檢查')as failure:
                revise_job(job,tmp_path/('full'if force else'local'),decisions_patch=file,force_full=force)
            failures.append(failure.value.issues)
        assert failures[0]==failures[1]
        assert not(tmp_path/'local').exists()and not(tmp_path/'full').exists()
        return
    local=revise_job(job,tmp_path/'local',decisions_patch=file)
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']==full['status']=='blocked'
    assert local['change_impact']['mode']=='full_review_fallback',local['change_impact']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert not(tmp_path/'local/.validation-receipts/full-review.json').exists()


@pytest.mark.parametrize('prepared',[False,True])
def test_real_slab_height_revision_keeps_far_system_and_material(tmp_path,native_boundary,prepared):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    job=slab_case(tmp_path/'source')
    if prepared:assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    file=patch_file(job,tmp_path/'patch.json',['slabs','systems',0,'default_top_z_mm'],3600)
    with patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Full base before local slab')):
        local=revise_job(job,tmp_path/'local',decisions_patch=file)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change',local['change_impact']
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert full['status']==local['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    report=_read(tmp_path/'local/change-impact.json')
    assert not any(r['id']in {'s::far','far-roof'}and r['stage']in {'material_generation','height_fit_component','material_conditioning','slab_system_generation','slab_shell_generation'}for r in report['component_calculations'])
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),_read(job/'document.json'),
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('prepared',[False,True])
@pytest.mark.parametrize('kind',['extent_move','hole_move'])
def test_current_source_slab_contours_use_actual_local_dependency_engines(tmp_path,native_boundary,prepared,kind):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    from dwg_semantic.source_revision import revise_source_job
    from dwg_semantic.slab_modeling import prepare_slabs
    from dwg_semantic.base_assembly import assemble_building_base
    from dwg_semantic.plan_recognition import recognize_plan
    job=complex_case(tmp_path/'source')
    if prepared:assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    initial=review_job(job,force_full=True);assert initial['status']=='ready_for_confirmation',initial['blockers']
    current=_read(job/'document.json');source=Path(current['intake']['source_path'])
    target='s::roof-boundary'if kind=='extent_move'else's::hole'
    row=next(r for r in current['entities']if r['entity_id']==target)
    points=([[2200,-500],[9000,-500],[9000,3000],[2200,3000]]if kind=='extent_move'else
        [[3200,1200],[3850,1200],[3850,1550],[3200,1550]])
    row['vertices']=[{'x':x,'y':y}for x,y in points]
    source.write_bytes(('Fresh synthetic source contour '+kind).encode());current['intake']['source_sha256']=digest_file(source)
    # Exercise the source-hash ID replacement while preserving original handles.
    for item in current['entities']:
        item['entity_id']=digest_file(item['source_file'])[:16]+'::'+item['handle']
    far_source=next(r['entity_id']for r in current['entities']if r['handle']=='far')
    calls={'slabs':[],'materials':[],'recognition':[]}
    def plates(*args,**kwargs):
        assert kwargs.get('_system_scope')is not None,'Full slab construction ran before filtering'
        calls['slabs'].append(sorted(kwargs['_system_scope']));return prepare_slabs(*args,**kwargs)
    def materials(*args,**kwargs):
        scope=kwargs.get('_scope');assert scope and far_source not in scope['material_source_ids']
        calls['materials'].append(deepcopy(scope));return assemble_building_base(*args,**kwargs)
    def recognize(document,*args,**kwargs):
        ids=[r['entity_id']for r in document['entities']];assert far_source not in ids
        calls['recognition'].append(ids);return recognize_plan(document,*args,**kwargs)
    with (patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=plates),
          patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=materials),
          patch('dwg_semantic.plan_recognition.recognize_plan',side_effect=recognize),
          patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Full prepare before local source slab'))):
        local=revise_source_job(job,tmp_path/'local',source)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change',local['change_impact']
    assert len(calls['slabs'])==(2 if prepared else 1)and calls['recognition']
    assert all('far-roof'not in ids for ids in calls['slabs'])
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert 'slab_physical'in full['change_impact']['change_kinds']
    assert local['status']==full['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    for key in ('base_component_cut_audit','wall_under_roof_audit','whole_slab_audit','slab_audit'):
        assert _read(tmp_path/'local/model.plan.json').get(key)==_read(tmp_path/'full/model.plan.json').get(key),key
    assert _read(tmp_path/'local/classification.json')==_read(tmp_path/'full/classification.json')
    scope=local['change_impact']['slab_change']
    assert scope['source_contour_rebindings']and scope['source_delta']['modified']
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('prepared',[False,True])
@pytest.mark.parametrize('kind',['height','extent','hole','owner','drop'])
def test_complex_slab_change_rebuilds_exact_material_and_residual_audits(tmp_path,native_boundary,prepared,kind):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    job=complex_case(tmp_path/'source')
    if prepared:
        made=prepare_base_job(job,job/'prepared-building-base.plan.json');assert made['status']=='ready_for_review',made
    initial=review_job(job,force_full=True);assert initial['status']=='ready_for_confirmation',initial['blockers']
    edits={'height':(['slabs','systems',0,'default_top_z_mm'],3600),
        'extent':(['slabs','systems',0,'extent'],{'outer':[[-500,-500],[9000,-500],[9000,3000],[-500,3000]],'holes':[]}),
        'hole':(['slabs','systems',3,'openings',0,'footprint'],{'outer':[[3200,1200],[3850,1200],[3850,1550],[3200,1550]],'holes':[]}),
        'owner':(['slabs','systems',3,'openings',0,'applies_to_system_id'],'backdrop'),
        'drop':(['slabs','systems',3,'zones',0,'top_z_mm'],600)}
    path,value=edits[kind];file=patch_file(job,tmp_path/'patch.json',path,value)
    from dwg_semantic.native_preflight import probe_native_geometry,probe_geometry_identity
    old={g['id']:g for g in _read(job/'model.plan.json')['groups']}
    with patch('dwg_semantic.native_preflight.probe_native_geometry',wraps=probe_native_geometry)as probe:
        local=revise_job(job,tmp_path/'local',decisions_patch=file)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_slab_change',local['change_impact']
    actual=_read(tmp_path/'local/model.plan.json')['groups']
    changed={g['id']for g in actual if g['id']not in old or probe_geometry_identity(g)!=probe_geometry_identity(old[g['id']])}
    assert probe.call_count==1 and {g['id']for g in probe.call_args.args[0]['groups']}==changed
    assert set(local['change_impact']['slab_change']['native_preflight_component_ids'])==changed
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert full['status']==local['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    for key in ('base_component_cut_audit','wall_under_roof_audit','whole_slab_audit','slab_audit'):
        assert _read(tmp_path/'local/model.plan.json').get(key)==_read(tmp_path/'full/model.plan.json').get(key),key
    report=_read(tmp_path/'local/change-impact.json')
    assert not any(r['id']in {'s::far','far-roof'}and r['stage']in {'material_generation','height_fit_component','material_conditioning','rc_material_cut','slab_system_generation','slab_shell_generation'}for r in report['component_calculations'])
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),_read(job/'document.json'),
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))
