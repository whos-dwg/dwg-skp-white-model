from copy import deepcopy
from unittest.mock import patch

import pytest

from dwg_semantic.source_review import edit_decisions
from dwg_semantic.decision_audit import decision_history
from dwg_semantic.workflow_io import _read,_write,digest_file,WorkflowError
from test_shared_job_workflow import fixture


def make_patch(root,job,doc,edits=None,**overrides):
    value={'schema':'dwg-job-decision-patch-v1','source_sha256':doc['intake']['source_sha256'],
        'expected_decisions_file_sha256':digest_file(job/'decisions.json'),'reason':'Synthetic observed decision change',
        'edits':edits or[{'op':'set','path':['notes'],'value':'new note'}],**overrides}
    file=root/'patch.json';_write(file,value);return file


def test_multi_edit_records_exact_before_after_missing_and_remove(tmp_path):
    job,doc,dec,_=fixture(tmp_path/'f');dec.update(delete_me={'nested':[1,2]},typed_value=1);_write(job/'decisions.json',dec)
    original=digest_file(job/'decisions.json')
    file=make_patch(tmp_path,job,doc,[{'op':'set','path':['notes'],'value':'first'},
        {'op':'set','path':['review_choices','label'],'value':'observed'},
        {'op':'remove','path':['delete_me']},{'op':'set','path':['notes'],'value':'final'},
        {'op':'set','path':['typed_value'],'value':True}])
    result=edit_decisions(job,file);history=decision_history(job,edit_id=result['edit_id']);row=history['records'][0]
    assert row['prior_decisions_file_sha256']==original
    assert row['result_decisions_file_sha256']==digest_file(job/'decisions.json')
    assert row['changes'][0]['before']=={'exists':False}and row['changes'][0]['after']['value']=='first'
    assert row['changes'][2]['before']['value']=={'nested':[1,2]}and row['changes'][2]['after']=={'exists':False}
    assert row['changes'][3]['before']['value']=='first'and row['changes'][3]['after']['value']=='final'
    assert row['changes'][4]['changed']is True
    assert _read(job/'decisions.json')['notes']=='final'
    assert row['apply_state']=='current_result'and row['publication']=='committed'
    assert not row['approval_granted']and not(job/'approval.json').exists()


@pytest.mark.parametrize('error',['source','version','reason','protected','invalid','approved'])
def test_invalid_or_unauthorized_edits_never_write_decisions(tmp_path,error):
    job,doc,dec,_=fixture(tmp_path/'f')
    changes={}
    if error=='source':changes['source_sha256']='other'
    elif error=='version':changes['expected_decisions_file_sha256']='old'
    elif error=='reason':changes['reason']=' '
    elif error=='protected':changes['edits']=[{'op':'set','path':['confirmation'],'value':'invented approval'}]
    elif error=='invalid':changes['edits']=[{'op':'set','path':['layer_mapping','供應者材料甲','height_mm'],'value':False}]
    else:_write(job/'approval.json',{'schema':'existing-approval'})
    file=make_patch(tmp_path,job,doc,**changes);before=(job/'decisions.json').read_bytes()
    with pytest.raises(WorkflowError):edit_decisions(job,file)
    assert(job/'decisions.json').read_bytes()==before
    assert not(job/'decision-edits').exists()


def test_decision_replace_failure_retains_not_applied_audit_and_original(tmp_path):
    from dwg_semantic import decision_audit
    job,doc,_,_=fixture(tmp_path/'f');before=(job/'decisions.json').read_bytes();file=make_patch(tmp_path,job,doc)
    real=decision_audit.os.replace
    def fail(source,target):
        if str(target)==str(job/'decisions.json'):raise PermissionError('forced decision publication failure')
        return real(source,target)
    with patch.object(decision_audit.os,'replace',side_effect=fail):
        with pytest.raises(PermissionError):edit_decisions(job,file)
    assert(job/'decisions.json').read_bytes()==before
    row=decision_history(job)['records'][0]
    assert row['publication']=='not_applied'and row['apply_state']=='current_matches_before'
    assert not(job/'.decision-edit.lock').exists()


def test_audit_failure_before_publication_preserves_decisions(tmp_path):
    job,doc,_,_=fixture(tmp_path/'f');before=(job/'decisions.json').read_bytes();file=make_patch(tmp_path,job,doc)
    with patch('dwg_semantic.decision_audit.begin_record',side_effect=PermissionError('forced audit storage failure')):
        with pytest.raises(PermissionError):edit_decisions(job,file)
    assert(job/'decisions.json').read_bytes()==before
    assert not(job/'.decision-edit.lock').exists()


def test_marker_failure_still_has_durable_delta_and_correct_actual_version(tmp_path):
    job,doc,_,_=fixture(tmp_path/'f');file=make_patch(tmp_path,job,doc)
    with patch('dwg_semantic.decision_audit.finish_record',side_effect=PermissionError('forced final marker failure')):
        result=edit_decisions(job,file)
    row=decision_history(job,edit_id=result['edit_id'])['records'][0]
    assert result['audit_state']=='applied_from_prepared_record'
    assert row['apply_state']=='current_result_from_prepared_record'
    assert row['result_decisions_file_sha256']==digest_file(job/'decisions.json')
    assert row['changes'][0]['after']['value']==_read(job/'decisions.json')['notes']


@pytest.mark.parametrize('drift',['decisions','source','approval'])
def test_drift_before_swap_does_not_overwrite_external_state(tmp_path,drift):
    from dwg_semantic import decision_audit
    job,doc,_,_=fixture(tmp_path/'f');file=make_patch(tmp_path,job,doc);before=(job/'decisions.json').read_bytes()
    real=decision_audit.begin_record
    def changed(path,record):
        result=real(path,record)
        if drift=='decisions':
            data=_read(job/'decisions.json');data['notes']='concurrent edit';_write(job/'decisions.json',data)
        elif drift=='source':__import__('pathlib').Path(doc['intake']['source_path']).write_bytes(b'changed source')
        else:_write(job/'approval.json',{'existing':True})
        return result
    with patch.object(decision_audit,'begin_record',side_effect=changed):
        with pytest.raises(WorkflowError):edit_decisions(job,file)
    if drift=='decisions':assert _read(job/'decisions.json')['notes']=='concurrent edit'
    else:assert(job/'decisions.json').read_bytes()==before
    assert decision_history(job)['records'][0]['publication']=='not_applied'


def test_revise_tracks_parent_and_final_child_version_without_approval(tmp_path):
    from dwg_semantic.pipeline import revise_job
    job,doc,dec,_=fixture(tmp_path/'f',height=None);_write(job/'approval.json',{'legacy':True})
    before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()};file=make_patch(tmp_path,job,doc)
    child=tmp_path/'child';result=revise_job(job,child,decisions_patch=file)
    row=decision_history(child,edit_id=result['edit_id'])['records'][0]
    assert row['operation']=='revise'and row['parent_job']==str(job.resolve())
    assert row['result_decisions_file_sha256']==digest_file(child/'decisions.json')
    assert row['changes'][0]['after']['value']=='new note'
    assert row['final_path_states'][0]['state']['value']==_read(child/'decisions.json')['notes']
    assert result['status']=='blocked'and not(child/'approval.json').exists()
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}


def test_revise_invalid_patch_stops_before_creating_child(tmp_path):
    from dwg_semantic.pipeline import revise_job
    job,doc,_,_=fixture(tmp_path/'f');file=make_patch(tmp_path,job,doc,
        edits=[{'op':'set','path':['layer_mapping','供應者材料甲','height_mm'],'value':-2}])
    with pytest.raises(WorkflowError):revise_job(job,tmp_path/'child',decisions_patch=file)
    assert not(tmp_path/'child').exists()and not list(tmp_path.glob('.child.staging-*'))


def test_revise_failure_preserves_failed_trace_without_marking_success(tmp_path):
    from dwg_semantic.pipeline import revise_job
    job,doc,_,_=fixture(tmp_path/'f',height=None);file=make_patch(tmp_path,job,doc)
    with patch('dwg_semantic.pipeline.review_job',side_effect=WorkflowError('forced review failure')):
        with pytest.raises(WorkflowError):revise_job(job,tmp_path/'child',decisions_patch=file)
    row=decision_history(tmp_path/'child')['records'][0]
    assert row['publication']=='revision_failed'and 'forced review failure'in row['error']


def test_external_change_after_marker_is_reported_and_not_overwritten(tmp_path):
    from dwg_semantic import decision_audit
    job,doc,_,_=fixture(tmp_path/'f');file=make_patch(tmp_path,job,doc)
    real=decision_audit.finish_record
    def changed(path,record,**kwargs):
        result=real(path,record,**kwargs)
        data=_read(job/'decisions.json');data['notes']='later external change';_write(job/'decisions.json',data)
        return result
    with patch.object(decision_audit,'finish_record',side_effect=changed):
        with pytest.raises(WorkflowError)as error:edit_decisions(job,file)
    assert error.value.issues[0]['edit_id']
    assert _read(job/'decisions.json')['notes']=='later external change'
    assert decision_history(job)['records'][0]['apply_state']=='historical_result'
