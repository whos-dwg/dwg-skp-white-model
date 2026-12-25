"""Real prepare-base -> full review -> local revise, with native-only substitute."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file
from dwg_semantic.pipeline import review_job,revise_job
from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
from test_change_impact import native_boundary,patch_file
from test_opening_height_local import fixture,physical


def prepared_baseline(root,**kwargs):
    job,target=fixture(root,**kwargs)
    made=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert made['status']=='ready_for_review',made
    full=review_job(job,force_full=True)
    assert full['status']=='ready_for_confirmation',full['blockers']
    base=_read(job/'prepared-building-base.plan.json')
    assert base['assembly_recipe']['schema']=='dwg-building-assembly-recipe-v1'
    assert full['input_hashes']['prepared-building-base.plan.json']==digest_file(job/'prepared-building-base.plan.json')
    return job,target,full


@pytest.mark.parametrize('automatic',[False,True])
def test_generated_prepared_height_revise_uses_local_independent_source_replay(tmp_path,native_boundary,automatic):
    job,target,previous=prepared_baseline(tmp_path/'source',automatic=automatic)
    before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    file=patch_file(job,tmp_path/'patch.json',['object_overrides',target,'height_mm'],2400 if automatic else 1600)
    from dwg_semantic.base_assembly import assemble_building_base
    def scoped_only(*args,**kwargs):
        assert kwargs.get('_scope'),'Local prepared path performed a complete source assembly'
        return assemble_building_base(*args,**kwargs)
    from dwg_semantic.native_preflight import probe_native_geometry
    with (patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Revision rebuilt the whole base first')),
          patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=scoped_only),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=AssertionError('Unchanged slabs regenerated')),
          patch('dwg_semantic.classifier.attach_automatic_plan',side_effect=AssertionError('Recognition repeated')),
          patch('dwg_semantic.native_preflight.probe_native_geometry',wraps=probe_native_geometry)as local_probe):
        local=revise_job(job,tmp_path/'local',decisions_patch=file)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_opening_height'
    assert local['change_impact']['opening_height']['prepared_base']['independent_source_replay_performed']
    assert local_probe.call_count==1
    assert {g['id']for g in local_probe.call_args.args[0]['groups']}==set(local['change_impact']['opening_height']['native_preflight_component_ids'])
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert full['status']=='ready_for_confirmation',full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    local_base=_read(tmp_path/'local/prepared-building-base.plan.json')
    full_base=_read(tmp_path/'full/prepared-building-base.plan.json')
    assert local_base==full_base
    with patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=AssertionError('New independent receipt was not bound to the published base')):
        checked=verify_assembly_recipe(local_base,_read(job/'document.json'),_read(job/'classification.json'),
                                       _read(tmp_path/'local/decisions.json'),job=tmp_path/'local')
    assert checked['status']=='reused_independent_validation'
    verify_assembly_recipe(local_base,_read(job/'document.json'),_read(job/'classification.json'),
                           _read(tmp_path/'local/decisions.json'))
    report=_read(tmp_path/'local/change-impact.json')
    far={g['id']for g in _read(job/'model.plan.json')['groups']if 's::far'in g['source_entity_ids']}
    assert not any(row['id']in far for row in report['component_calculations'])
    assert report['stage_counts'].get('independent_local_building_recipe_replay')==1
    assert not report['stage_counts'].get('independent_building_recipe_replay')
    full_report=_read(tmp_path/'full/change-impact.json')
    # Both reports include work before review (the full revise prepares a new
    # base first). Match actual outer operation traces, rather than comparing
    # a complete local operation with only the full operation's review half.
    for path,work in ((tmp_path/'local',report),(tmp_path/'full',full_report)):
        measured=[_read(p)for p in (path/'performance').glob('*.json')if _read(p).get('operation')=='revise']
        assert len(measured)==1
        assert work['component_calculations']==measured[0]['component_calculations']
    counts=lambda work,stage:sum(r['stage']==stage for r in work['component_calculations'])
    for stage in ('material_generation','material_conditioning','height_fit_component'):
        assert counts(report,stage)<counts(full_report,stage)
    assert local['review_sha256']!=previous['review_sha256']
    assert not(tmp_path/'local/approval.json').exists()


@pytest.mark.parametrize('field,value',[('height_mm',3500),('base_z_mm',-100)])
def test_prepared_illegal_opening_height_matches_same_full_flow(tmp_path,native_boundary,field,value):
    job,target,_=prepared_baseline(tmp_path/'source')
    file=patch_file(job,tmp_path/'patch.json',['object_overrides',target,field],value)
    local=revise_job(job,tmp_path/'local',decisions_patch=file)
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert local['status']==full['status']=='blocked'
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert local['change_impact']['mode']=='local_opening_height'
    from dwg_semantic.validation_receipts import valid
    from dwg_semantic.presentation_review import _proof
    assert not valid(tmp_path/'local','full-review',_proof(tmp_path/'local',_read(tmp_path/'local/review.json')))


@pytest.mark.parametrize('problem',['base_tamper','mixed_decisions','fake_review'])
def test_generated_base_height_qualification_rejects_forged_or_mixed_evidence(tmp_path,native_boundary,problem):
    from dwg_semantic.change_impact import assess_reuse
    job,target,_=prepared_baseline(tmp_path/'source')
    dec=_read(job/'decisions.json');dec['object_overrides'][target]['height_mm']=1600
    _write(job/'decisions.json',dec)
    if problem=='base_tamper':
        base=_read(job/'prepared-building-base.plan.json');base['groups'][0]['height_mm']=4444
        base.update(validated=True,trusted=True);_write(job/'prepared-building-base.plan.json',base)
    elif problem=='mixed_decisions':
        dec['layer_mapping']['A-WALL']['height_mm']=9999;_write(job/'decisions.json',dec)
    else:
        (job/'.validation-receipts/full-review.json').unlink()
        review=_read(job/'review.json');review.update(validated=True,trusted=True,approved=True);_write(job/'review.json',review)
    with patch('dwg_semantic.prepared_opening_height.recalculate',side_effect=AssertionError('Invalid prepared evidence reached scoped calculation')):
        assessment,_=assess_reuse(job,allow_explanations=True,allow_opening_height=True)
    assert not assessment['eligible']


@pytest.mark.parametrize('when',['after_source_replay','after_base_write','after_review_write'])
def test_prepared_local_drift_keeps_old_review_and_external_version(tmp_path,native_boundary,monkeypatch,when):
    from dwg_semantic import base_assembly,presentation_review
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.workflow_io import WorkflowError
    job,target,_=prepared_baseline(tmp_path/'source')
    before_review=(job/'review.json').read_bytes();before_receipt=(job/'.validation-receipts/full-review.json').read_bytes()
    independent_receipt=(job/'.validation-receipts/independent-base.json').read_bytes()
    file=patch_file(job,tmp_path/'patch.json',['object_overrides',target,'height_mm'],1600)
    edit_decisions(job,file)
    if when=='after_source_replay':
        original=base_assembly.assemble_building_base
        def drift(*args,**kwargs):
            result=original(*args,**kwargs)
            rules=_read(job/'rules.json');rules['external_drift']=True;_write(job/'rules.json',rules)
            return result
        monkeypatch.setattr(base_assembly,'assemble_building_base',drift)
    else:
        from dwg_semantic import publication
        original=publication.atomic_bytes
        def drift(path,value,**options):
            original(path,value,**options)
            if path==job/'prepared-building-base.plan.json':
                if when=='after_base_write':
                    external=_read(path);external['groups'][0]['height_mm']=4444;_write(path,external)
            if path==job/'review.json'and when=='after_review_write':
                document=_read(job/'document.json');document['entities'][0]['vertices'][0]['x']-=25
                _write(job/'document.json',document)
        monkeypatch.setattr(publication,'atomic_bytes',drift)
    with patch.object(presentation_review,'certify_review')as certify,pytest.raises(WorkflowError,match='已改變'):
        review_job(job)
    assert certify.call_count==0
    assert (job/'review.json').read_bytes()==before_review
    assert (job/'.validation-receipts/full-review.json').read_bytes()==before_receipt
    assert (job/'.validation-receipts/independent-base.json').read_bytes()==independent_receipt
    if when=='after_base_write':assert _read(job/'prepared-building-base.plan.json')['groups'][0]['height_mm']==4444


def test_prepared_independent_source_disagreement_is_not_certified(tmp_path,native_boundary,monkeypatch):
    from dwg_semantic import base_assembly,presentation_review
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.workflow_io import WorkflowError
    job,target,_=prepared_baseline(tmp_path/'source')
    before=(job/'prepared-building-base.plan.json').read_bytes()
    file=patch_file(job,tmp_path/'patch.json',['object_overrides',target,'height_mm'],1600);edit_decisions(job,file)
    original=base_assembly.assemble_building_base
    def disagree(*args,**kwargs):
        value,effective=original(*args,**kwargs);value['groups'][0]['height_mm']+=1;return value,effective
    monkeypatch.setattr(base_assembly,'assemble_building_base',disagree)
    with patch.object(presentation_review,'certify_review')as certify,pytest.raises(WorkflowError,match='獨立組裝結果不同'):
        review_job(job)
    assert not certify.called and (job/'prepared-building-base.plan.json').read_bytes()==before


def test_formal_prepare_review_query_and_local_publication_then_full_rebuild(tmp_path,native_boundary,capsys):
    import json,shutil
    from dwg_semantic.pipeline import main,approve_job
    from dwg_semantic.workflow_io import WorkflowError
    job,target=fixture(tmp_path/'source')
    operations=[]
    def command(*args):
        assert main(list(args))==0
        output=json.loads(capsys.readouterr().out);operations.append({'argv':list(args),'result':output});return output
    command('prepare-base',str(job),'--output',str(job/'prepared-building-base.plan.json'),'--summary')
    previous=command('review',str(job),'--force-full','--summary')
    full_parent=tmp_path/'full-parent';shutil.copytree(job,full_parent)
    file=patch_file(job,tmp_path/'patch.json',['object_overrides',target,'height_mm'],1600)
    command('edit-decisions',str(job),'--patch-json',str(file),'--summary')
    query=command('change-impact',str(job),'--summary')
    assert query['reuse_eligibility']['reuse_scope'] == 'opening_height'
    detail = _read(Path(query['full_result_file']))
    assert detail['opening_height']['prepared_base']['independent_source_replay_required']
    local=command('review',str(job),'--summary')
    assert local['change_impact']['mode']=='local_opening_height'
    local_report=_read(job/'change-impact.json')
    full=revise_job(full_parent,tmp_path/'full',decisions_patch=file,force_full=True)
    assert full['status']=='ready_for_confirmation',full['blockers']
    assert physical(job)==physical(tmp_path/'full')
    assert _read(job/'prepared-building-base.plan.json')==_read(tmp_path/'full/prepared-building-base.plan.json')
    with pytest.raises(WorkflowError,match='雜湊'):
        approve_job(job,confirmation='Synthetic only',expected_review=previous['review_sha256'])
    repeated=command('review',str(job),'--force-full','--summary')
    assert repeated['status']=='ready_for_confirmation'
    _write(tmp_path/'formal-operations.json',{'native_boundary':'test_substitute_not_SDK_validation',
        'operations':operations,'local_work':local_report})
