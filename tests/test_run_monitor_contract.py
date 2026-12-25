"""CMD-03 boundary contracts. All QA fixtures are synthetic metadata, never native QA."""
import hashlib
import importlib.util
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

if os.environ.get('CMD03_MONITOR_PATH'):
    spec=importlib.util.spec_from_file_location('cmd03_baseline_monitor',os.environ['CMD03_MONITOR_PATH'])
    mon=importlib.util.module_from_spec(spec);spec.loader.exec_module(mon)
else:
    from dwg_semantic import run_monitor as mon


class Clock:
    tick=0
    domain='synthetic-boot'
    drift=0
    def stamp(self):
        return {'utc':(datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(seconds=self.tick+self.drift)).isoformat(),
                'monotonic_seconds':self.tick,'clock_domain':self.domain,'clock_quality':'synthetic_unit_clock',
                'host':'synthetic','pid':123,'process_instance':'synthetic-process'}


def new_run(tmp_path, monkeypatch, kind='development_regression'):
    c=Clock()
    monkeypatch.setattr(mon,'clock_stamp',c.stamp,raising=False)
    e=tmp_path/'events'
    run=mon.start_run(e,case='public-synthetic',version='v1',test_kind=kind)
    return e,run,c


def test_T0_pending_precedes_first_source_read_and_binds_hash(tmp_path,monkeypatch):
    source=tmp_path/'fixture.txt';source.write_bytes(b'public fixture')
    original=Path.read_bytes
    reads=[]
    def checked_read(path):
        if path==source:
            rows=mon.events(tmp_path/'events')
            assert any(r.get('kind')=='run_start' and r['source_sha256'] is None for r in rows)
            assert any(r.get('kind')=='source_access_begin' for r in rows)
            reads.append(True)
        return original(path)
    monkeypatch.setattr(Path,'read_bytes',checked_read)
    e,run,c=new_run(tmp_path,monkeypatch)
    assert not reads and run['source_sha256'] is None
    c.tick=1
    bound=mon.bind_source(e,run['run_id'],source)
    assert reads==[True] and bound['source_sha256']==hashlib.sha256(b'public fixture').hexdigest()
    assert bound['T0_event_id']==run['event_id']
    assert bound['access_event_id']!=run['event_id']
    with pytest.raises(ValueError,match='already bound'):
        mon.bind_source(e,run['run_id'],source)


def test_source_cannot_be_read_without_T0(tmp_path,monkeypatch):
    source=tmp_path/'must-not-read'
    with pytest.raises(ValueError,match='T0'):
        mon.bind_source(tmp_path/'events','missing-run',source)
    e,run,c=new_run(tmp_path,monkeypatch)
    with pytest.raises(OSError):
        mon.bind_source(e,run['run_id'],source)
    before=mon.events(e)
    with pytest.raises(ValueError,match='unfinished source access'):
        mon.bind_source(e,run['run_id'],source)
    assert mon.events(e)==before


@pytest.mark.parametrize('status',['failed','stopped','partial','development_complete'])
def test_non_model_endings_have_no_full_T1(tmp_path,monkeypatch,status):
    e,run,c=new_run(tmp_path,monkeypatch)
    c.tick=5
    result=mon.finish_run(e,run['run_id'],status=status)
    assert result['status']==status and not result['T1_full_modeling']
    assert result['elapsed']['seconds']==5
    with pytest.raises(ValueError,match='ended'):
        mon.finish_run(e,run['run_id'],status=status)


def test_generic_complete_rejects_development_and_missing_QA(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    with pytest.raises(ValueError,match='cannot claim'):
        mon.finish_run(e,run['run_id'],status='complete')
    assert not any(r.get('kind')=='run_finish' for r in mon.events(e))
    full=mon.start_run(e,case=run['case'],version='v1',test_kind='full_modeling')
    with pytest.raises(ValueError,match='source identity'):
        mon.finish_run(e,full['run_id'],status='complete')


def test_environment_and_reporting_are_separate_from_source_window(tmp_path,monkeypatch):
    c=Clock();monkeypatch.setattr(mon,'clock_stamp',c.stamp,raising=False)
    e=tmp_path/'events'
    prep=mon.begin(e,case='case',category='tool',label='environment',scope='environment_preparation')
    c.tick=5;mon.end(e,prep['span_id'])
    c.tick=10;run=mon.start_run(e,case='case',version='v1',test_kind='partial_test')
    c.tick=12;work=mon.begin(e,case='case',category='tool',label='work',run_id=run['run_id'])
    c.tick=16;mon.end(e,work['span_id'])
    c.tick=20;mon.finish_run(e,run['run_id'],status='partial')
    c.tick=25;report=mon.begin(e,case='case',category='agent_processing',label='report',scope='report_preparation',run_id=run['run_id'])
    c.tick=30;mon.end(e,report['span_id'])
    summary=mon.summarize(e);r=summary['runs'][run['run_id']]
    assert r['observed_elapsed_seconds']==10 and r['classified_seconds']==4 and r['unattributed_seconds']==6
    assert {r['scope']:r['seconds'] for r in summary['separate_scopes']}=={'environment_preparation':5,'report_preparation':5}


def test_nested_coverage_and_unclosed_are_separate_and_reconcile(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    def begin(cat,t,parent=None):
        c.tick=t
        return mon.begin(e,case=run['case'],run_id=run['run_id'],category=cat,label=cat,parent_span_id=parent)['span_id']
    def end(span,t):
        c.tick=t;mon.end(e,span)
    wait=begin('answer_wait',0);agent=begin('agent_processing',1)
    tool=begin('tool',2,agent);check=begin('checking',3,tool)
    end(check,4);end(tool,6);end(agent,9);end(wait,10)
    program=begin('program_wait',10);end(program,12)
    other=begin('unattributed',12);end(other,13)
    open_id=begin('agent_processing',14)
    c.tick=20;mon.finish_run(e,run['run_id'],status='stopped')
    report=mon.summarize(e);r=report['runs'][run['run_id']]
    assert r['activity_seconds']=={'agent_processing':4,'tool':4,'checking':0,'answer_wait':2,'program_wait':2,'unattributed':2}
    assert r['unknown_unclosed_seconds']==6 and r['unclosed_span_ids']==[open_id]
    assert r['classified_seconds']+r['unattributed_seconds']+r['unknown_unclosed_seconds']==r['observed_elapsed_seconds']==20
    assert report['cases'][run['case']]['checking_inclusive_seconds']==1
    assert sum(s['seconds'] for s in report['spans'])>20
    assert not report['pure_LLM_time_measured']


def test_backward_UTC_uses_monotonic_and_reports_clock_shift(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    s=mon.begin(e,case=run['case'],run_id=run['run_id'],category='tool',label='clock test')
    c.tick=4;c.drift=-3600
    mon.end(e,s['span_id'])
    mon.finish_run(e,run['run_id'],status='development_complete')
    report=mon.summarize(e)
    assert report['spans'][0]['seconds']==4
    assert report['spans'][0]['timing']['wall_clock_shift']
    assert report['runs'][run['run_id']]['observed_elapsed_seconds']==4


def test_unattributed_dispatch_does_not_hide_unknown_open_tool_time(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    background=mon.begin(e,case=run['case'],run_id=run['run_id'],category='unattributed',label='dispatch')
    c.tick=2
    mon.begin(e,case=run['case'],run_id=run['run_id'],category='tool',label='unknown child')
    c.tick=8;mon.end(e,background['span_id'])
    mon.finish_run(e,run['run_id'],status='failed')
    r=mon.summarize(e)['runs'][run['run_id']]
    assert r['unattributed_seconds']==2 and r['unknown_unclosed_seconds']==6


def test_different_clock_domains_never_silently_subtract_UTC(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    c.tick=1
    s=mon.begin(e,case=run['case'],run_id=run['run_id'],category='checking',label='different boot')
    c.tick=2;c.domain='other-machine-or-boot'
    mon.end(e,s['span_id'])
    stop=mon.finish_run(e,run['run_id'],status='failed')
    report=mon.summarize(e)
    assert stop['elapsed']['seconds'] is None
    assert s['span_id'] in report['invalid_spans']
    assert report['runs'][run['run_id']]['observed_elapsed_seconds'] is None


def test_three_count_layers_and_internal_wrapper_are_not_conflated(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    first=mon.count_attempt(e,run['run_id'],operation='review',attempt_kind='formal_command',execution_id='formal-1')
    second=mon.count_attempt(e,run['run_id'],operation='review',attempt_kind='formal_command',execution_id='formal-2')
    assert (first['attempt'],second['attempt'])==(1,2)
    for identity in ['helper-1','helper-2']:
        mon.count_attempt(e,run['run_id'],operation='extract',attempt_kind='auxiliary',execution_id=identity)
    span=mon.begin(e,case=run['case'],run_id=run['run_id'],category='tool',label='inner wrapper',operation='review')
    c.tick=1;mon.end(e,span['span_id'])
    mon.finish_run(e,run['run_id'],status='development_complete')
    newer=mon.start_run(e,case=run['case'],version='v2',test_kind='development_regression',parent_run_id=run['run_id'])
    one=mon.count_attempt(e,newer['run_id'],operation='review',attempt_kind='formal_command',execution_id='v2-formal-1')
    assert one['attempt']==1
    r=mon.summarize(e)['cases'][run['case']]['attempt_counts']
    assert r['formal_command']['attempts']==3 and r['formal_command']['reruns']==1
    assert r['auxiliary']['attempts']==2 and r['auxiliary']['reruns']==1
    assert r['version_retest']['count']==1
    with pytest.raises(ValueError,match='already counted'):
        mon.count_attempt(e,newer['run_id'],operation='review',attempt_kind='formal_command',execution_id='v2-formal-1')


def test_wrong_parent_and_foreign_case_are_rejected(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    with pytest.raises(ValueError,match='another case'):
        mon.start_run(e,case='foreign',version='v2',test_kind='partial_test',parent_run_id=run['run_id'])
    with pytest.raises(ValueError,match='parent'):
        mon.begin(e,case=run['case'],run_id=run['run_id'],category='tool',label='foreign parent',parent_span_id='missing')
    s=mon.begin(e,case=run['case'],run_id=run['run_id'],category='tool',label='closed parent')
    mon.end(e,s['span_id'])
    with pytest.raises(ValueError,match='parent'):
        mon.begin(e,case=run['case'],run_id=run['run_id'],category='checking',label='child after end',parent_span_id=s['span_id'])
    with pytest.raises(ValueError,match='parent'):
        mon.count_attempt(e,run['run_id'],operation='helper',attempt_kind='auxiliary',execution_id='child',parent_id='foreign')
    parent=mon.count_attempt(e,run['run_id'],operation='review',attempt_kind='formal_command',execution_id='parent')
    child=mon.count_attempt(e,run['run_id'],operation='helper',attempt_kind='auxiliary',execution_id='child',parent_id=parent['execution_id'])
    assert child['parent_id']=='parent'


def test_foreign_clock_unclosed_span_is_listed_without_guessing_duration(tmp_path,monkeypatch):
    e,run,c=new_run(tmp_path,monkeypatch)
    c.domain='foreign';c.tick=2
    span=mon.begin(e,case=run['case'],run_id=run['run_id'],category='tool',label='unknown clock')
    c.domain='synthetic-boot';c.tick=5;mon.finish_run(e,run['run_id'],status='failed')
    report=mon.summarize(e)['runs'][run['run_id']]
    assert report['unclosed_span_ids']==[span['span_id']]
    assert report['unquantified_clock_unclosed_span_ids']==[span['span_id']]


def synthetic_delivery(tmp_path,monkeypatch):
    """Only metadata validation. No native process, SKP, human approval or image QA is asserted."""
    e,run,c=new_run(tmp_path,monkeypatch,kind='full_modeling')
    source=tmp_path/'public-source.txt';source.write_bytes(b'public synthetic fixture')
    binding=mon.bind_source(e,run['run_id'],source)
    job=tmp_path/'job';job.mkdir()
    skp=job/'synthetic.skp';skp.write_bytes(b'NOT A NATIVE SKP - UNIT METADATA ONLY')
    image=job/'synthetic.svg';image.write_text('<svg><!-- UNIT ONLY --></svg>')
    def write(p,v):p.write_bytes(json.dumps(v).encode())
    def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
    write(job/'document.json',{'intake':{'source_sha256':binding['source_sha256']}})
    approval={'review_sha256':'synthetic-review','confirmation':'synthetic unit text only','input_hashes':{'document.json':digest(job/'document.json')}}
    write(job/'approval.json',approval)
    stages=[]
    for tick,stage in enumerate(['saved','released_written_model','reopened','reopen_qa_completed','released_reopened_model','published'],1):
        c.tick=tick;stages.append({'stage':stage,**c.stamp()})
    qa={'schema':'dwg-skp-delivery-v2','status':'pass','source_freshness_issues':[],
        'review_sha256':approval['review_sha256'],'approval_sha256':digest(job/'approval.json'),
        'output':str(skp),'output_sha256':digest(skp),'qa':{'schema':'dwg-skp-qa-v2','all_pass':True,
        'checks':[{'check':'synthetic metadata only','pass':True}],'native_lifecycle':stages,
        'monitor_run_id':run['run_id'],'monitor_version':run['version'],
        'previews':[{'path':str(image),'view':'synthetic','source':'reopened_skp'}]}}
    write(job/'delivery_qa.json',qa)
    c.tick=7
    visual=mon.visual_check(e,run['run_id'],job=job,skp=skp,reviewer='unit fixture, not actual native review')
    return e,run,c,job,skp,visual,qa,image


def test_metadata_gate_accepts_complete_chain_without_emitting_real_T1(tmp_path,monkeypatch):
    e,run,c,job,skp,visual,qa,image=synthetic_delivery(tmp_path,monkeypatch)
    proof=mon.validate_completion(e,run,job=job,skp=skp,visual_event_id=visual['event_id'])
    assert proof['visual_event_id']==visual['event_id']
    assert not any(r.get('kind')=='run_finish' for r in mon.events(e))


@pytest.mark.parametrize('defect',['release','image','wrong-run','wrong-version','qa','source','missing-visual'])
def test_full_completion_rejects_missing_or_changed_evidence(tmp_path,monkeypatch,defect):
    e,run,c,job,skp,visual,qa,image=synthetic_delivery(tmp_path,monkeypatch)
    if defect=='release':qa['qa']['native_lifecycle'].pop(1)
    if defect=='wrong-run':qa['qa']['monitor_run_id']='other'
    if defect=='wrong-version':qa['qa']['monitor_version']='other'
    if defect=='qa':qa['status']='fail'
    if defect in {'release','wrong-run','wrong-version','qa'}:
        (job/'delivery_qa.json').write_bytes(json.dumps(qa).encode())
    if defect=='image':image.write_bytes(b'changed')
    if defect=='source':(tmp_path/'public-source.txt').write_bytes(b'changed')
    event='missing' if defect=='missing-visual' else visual['event_id']
    with pytest.raises(ValueError):
        mon.finish_run(e,run['run_id'],status='complete',job=job,skp=skp,visual_event_id=event)
    assert not any(r.get('kind')=='run_finish' for r in mon.events(e))


def test_unclosed_span_is_not_closed_to_force_complete(tmp_path,monkeypatch):
    e,run,c,job,skp,visual,qa,image=synthetic_delivery(tmp_path,monkeypatch)
    s=mon.begin(e,case=run['case'],run_id=run['run_id'],category='checking',label='interrupted QA')
    with pytest.raises(ValueError,match='Unclosed'):
        mon.finish_run(e,run['run_id'],status='complete',job=job,skp=skp,visual_event_id=visual['event_id'])
    assert mon.summarize(e)['incomplete_spans'][0]['span_id']==s['span_id']


@pytest.mark.parametrize('defect',['pending','orphan','failed-state'])
def test_direct_monitor_finish_cannot_bypass_observer_guard(tmp_path,monkeypatch,defect):
    e,run,c,job,skp,visual,qa,image=synthetic_delivery(tmp_path,monkeypatch)
    state={'run_id':run['run_id'],'status':'active','commands':[],'pending_command':None}
    if defect=='pending':state['pending_command']={'id':'unfinished'}
    if defect=='failed-state':state['status']='failed'
    if defect=='orphan':
        commands=tmp_path/'commands';commands.mkdir();(commands/'unrecorded.started.json').write_text('{}')
    (tmp_path/'source-run.json').write_bytes(json.dumps(state).encode())
    with pytest.raises(ValueError,match='pending/orphan'):
        mon.finish_run(e,run['run_id'],status='complete',job=job,skp=skp,visual_event_id=visual['event_id'])
    assert not any(r.get('kind')=='run_finish' for r in mon.events(e))


def test_observer_boolean_visual_flag_cannot_bypass_completion(tmp_path):
    from test_frozen_source_observer import fixture
    obs,args,work,_=fixture(tmp_path)
    with pytest.raises(ValueError,match='image review event'):
        obs.main(args+['finish','--status','complete','--visual-checked'])
    state=obs.read(work/'source-run.json')
    assert state['status']=='active' and state['T1_full_modeling'] is False


def test_source_IO_failure_seals_run_and_refuses_retry(tmp_path):
    from test_frozen_source_observer import fixture
    obs,args,work,_=fixture(tmp_path)
    assert obs.main(args+['source',str(tmp_path/'missing-public-fixture')])==2
    state=obs.read(work/'source-run.json')
    assert state['status']=='failed' and state['source_sha256'] is None
    assert not state['T1_full_modeling'] and state['failure']['stage']=='source_binding'
    with pytest.raises(ValueError,match='has ended'):
        obs.main(args+['source',str(tmp_path/'missing-public-fixture')])


def test_orphan_source_access_blocks_next_command_without_launch(tmp_path):
    from test_frozen_source_observer import fixture
    obs,args,work,_=fixture(tmp_path)
    state=obs.read(work/'source-run.json')
    mon.record(work/'events',{'kind':'source_access_begin','run_id':state['run_id'],'case':state['case']})
    with pytest.raises(ValueError,match='unfinished source access'):
        obs.main(args+['run','--phase','must-not-launch','--',sys.executable,'-c','print("must not run")'])
    assert not (work/'commands').exists()
