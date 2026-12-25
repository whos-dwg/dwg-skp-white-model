from copy import deepcopy
import hashlib,json
from pathlib import Path
from unittest.mock import patch
import pytest
from dwg_semantic.operation_guard import blocked_diagnostic_guard,require_input_files
from dwg_semantic.workflow_io import WorkflowError


def fixture(tmp_path):
    job=tmp_path/'job';job.mkdir();source=tmp_path/'source.dwg';source.write_bytes(b'isolated source')
    for name,value in {'document':{'intake':{'source_path':str(source),'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest()}},
                       'classification':{},'decisions':{},'rules':{}}.items():
        (job/(name+'.json')).write_text(json.dumps(value),encoding='utf-8')
    return job,source


def test_unchanged_blocked_inputs_reuse_diagnostic_without_repeating_expensive_call(tmp_path):
    job,_=fixture(tmp_path);calls=[]
    @blocked_diagnostic_guard('fake_review')
    def expensive(job,*,rerun_reason=None):calls.append('executed');return {'status':'blocked','blockers':[{'code':'missing_scope'}]}
    first=expensive(job);second=expensive(job)
    assert len(calls)==1 and first['blockers']==second['blockers']
    assert second['run_guard']['action']=='reused_blocked_diagnostic'
    assert second['run_guard']['source_freshness_checked']and not second['run_guard']['native_validation_performed']
    assert not second['run_guard']['expensive_execution_started']
    expensive(job,rerun_reason='Independent reproduction requested')
    assert len(calls)==2


@pytest.mark.parametrize('change',['decision','rule','height','topology','runtime','cache_corruption','new_approval'])
def test_every_relevant_input_invalidates_blocker_reuse(tmp_path,change):
    job,_=fixture(tmp_path);calls=[]
    @blocked_diagnostic_guard('test')
    def expensive(job):calls.append(1);return {'status':'blocked'}
    expensive(job)
    if change in {'decision','height','topology'}:(job/'decisions.json').write_text(json.dumps({change:'changed'}),encoding='utf-8')
    if change=='rule':(job/'rules.json').write_text('{"new":true}',encoding='utf-8')
    if change=='cache_corruption':(job/'.blocked-diagnostics/test.json').write_text('{"key":"tampered"}',encoding='utf-8')
    if change=='new_approval':(job/'approval.json').write_text('{}',encoding='utf-8')
    if change=='runtime':
        with patch('dwg_semantic.operation_guard.runtime_fingerprint',return_value='new'):expensive(job)
    else:expensive(job)
    assert len(calls)==2


def test_source_drift_and_busy_operation_do_not_launch_again(tmp_path):
    job,source=fixture(tmp_path);calls=[]
    @blocked_diagnostic_guard('test')
    def expensive(job):calls.append(1);return {'status':'blocked'}
    expensive(job);source.write_bytes(b'changed binary')
    with pytest.raises(WorkflowError,match='改變'):expensive(job)
    assert len(calls)==1
    (job/'.blocked-diagnostics/test.lock').write_text('another operation',encoding='utf-8')
    with pytest.raises(WorkflowError,match='尚未完成'):expensive(job)


def test_success_exception_and_writes_are_not_automatically_replayed(tmp_path):
    job,_=fixture(tmp_path);calls=[]
    @blocked_diagnostic_guard('test')
    def successful(job):calls.append(1);return {'status':'ready_for_confirmation'}
    successful(job);successful(job);assert len(calls)==2
    @blocked_diagnostic_guard('failure')
    def failure(job):calls.append(1);raise RuntimeError('stop, no retry')
    with pytest.raises(RuntimeError):failure(job)
    assert len(calls)==3 and not(job/'.blocked-diagnostics/failure.lock').exists()


def test_missing_required_script_or_input_is_rejected_before_dependent_call(tmp_path):
    with pytest.raises(WorkflowError):require_input_files(tmp_path/'missing.json')
    job,_=fixture(tmp_path);calls=[]
    @blocked_diagnostic_guard('test')
    def expensive(job,*,composites=None):calls.append(1);return {'status':'blocked'}
    with pytest.raises(WorkflowError):expensive(job,composites=tmp_path/'missing.json')
    assert not calls
