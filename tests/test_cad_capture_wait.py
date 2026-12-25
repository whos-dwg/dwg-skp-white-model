"""L2 real child-process substitutes; no AutoCAD submission or native proof."""
import json,subprocess,sys,time
from pathlib import Path
from types import SimpleNamespace
import pytest
from dwg_semantic import cad_model as cm
from dwg_semantic.workflow_io import WorkflowError
from test_model_sync import case,native

REAL_POPEN=subprocess.Popen
WORKER=r'''
import json,sys,time
from datetime import datetime,timezone
from pathlib import Path
mode,request_path,payload_path=sys.argv[1:]
request=json.loads(Path(request_path).read_bytes());value=json.loads(Path(payload_path).read_bytes())
if mode=='slow':time.sleep(16.05)
value['request_id']=request['request_id'];value['observed_at_utc']=datetime.now(timezone.utc).isoformat()
value['reader']='L2 helper substitute, not native CAD 讀取'
if mode=='wrongnonce':value['request_id']='foreign-request'
if mode=='incomplete':value['complete']=False
if mode=='wrongsource':value['document']['path']=str(Path(request['source_path']).with_name('foreign.dwg'))
if mode=='selected':value['selection_count']=1
if mode=='wrongtype':value['native_extract']=[]
if mode=='drift':Path(request['source_path']).write_bytes(b'source drift during the read')
output=Path(request['output'])
if mode=='timeout':
    output.write_text('{"schema":',encoding='utf-8');time.sleep(5)
else:
    encoded=json.dumps(value,ensure_ascii=False).encode('utf-8')
    if mode=='segmented':
        split=encoded.index('讀'.encode('utf-8'))+1
        with output.open('wb') as stream:
            stream.write(encoded[:split]);stream.flush();time.sleep(.2)
            stream.write(encoded[split:]);stream.flush();time.sleep(.2)
    else:output.write_bytes(encoded)
if mode=='failure':print('fixture helper rejected submission',file=sys.stderr);sys.exit(7)
'''

def fixture_process(tmp_path,monkeypatch,mode):
    tmp_path.mkdir(parents=True,exist_ok=True)
    c=case(tmp_path);payload=tmp_path/'payload.json';payload.write_text(json.dumps(native(c)),encoding='utf-8')
    worker=tmp_path/'helper.py';worker.write_text(WORKER,encoding='utf-8')
    commands=[];processes=[]
    monkeypatch.setattr(cm,'os',SimpleNamespace(name='nt'))
    monkeypatch.setattr(cm,'build_reader',lambda directory:tmp_path/'L2-not-native.dll')
    monkeypatch.setattr(cm.shutil,'which',lambda name:sys.executable)
    def launch(command,**kwargs):
        commands.append(command)
        assert command[1:3]==['-NoProfile','-File']
        request=command[command.index('-RequestPath')+1]
        p=REAL_POPEN([sys.executable,'-I','-S',str(worker),mode,request,str(payload)],**kwargs)
        processes.append(p);return p
    monkeypatch.setattr(cm.subprocess,'Popen',launch)
    return c,commands,processes

def observation(tmp_path):
    files=list(tmp_path.glob('cad-read-*.capture.json'));assert len(files)==1
    return json.loads(files[0].read_bytes())

def test_valid_response_after_old_15_second_cutoff_uses_shared_budget(tmp_path,monkeypatch):
    c,calls,processes=fixture_process(tmp_path,monkeypatch,'slow');started=time.monotonic()
    actual=cm.capture_model(c['doc'],tmp_path/'actual.json',timeout=19)
    elapsed=time.monotonic()-started;record=observation(tmp_path)
    assert 15<elapsed<20 and len(calls)==1 and processes[0].poll()==0
    assert record['status']=='complete'and record['helper_invocations']==1 and record['helper_cleanup']['reaped']
    assert record['geometry_signature']==cm.model_signature(actual)
    assert cm.normalized_model(actual,c['doc'])['units']=='mm'

def test_helper_nonzero_is_not_hidden_by_a_valid_native_result(tmp_path,monkeypatch):
    c,calls,processes=fixture_process(tmp_path,monkeypatch,'failure')
    with pytest.raises(WorkflowError,match='helper exit 7'):
        cm.capture_model(c['doc'],tmp_path/'actual.json',timeout=3)
    record=observation(tmp_path)
    assert len(calls)==1 and record['helper_cleanup']['returncode']==7
    assert record['status']=='failed'and record['helper_cleanup']['reaped']
    assert 'fixture helper rejected'in Path(record['stderr']).read_text()
    assert (tmp_path/'actual.json').exists()

def test_real_timeout_reaps_only_helper_and_retains_partial_result(tmp_path,monkeypatch):
    c,calls,processes=fixture_process(tmp_path,monkeypatch,'timeout')
    launch = cm.subprocess.Popen
    output = tmp_path / 'actual.json'

    def launch_with_partial_result(*args, **kwargs):
        process = launch(*args, **kwargs)
        until = time.monotonic() + 5
        while not output.is_file() and process.poll() is None and time.monotonic() < until:
            time.sleep(.01)
        return process

    monkeypatch.setattr(cm.subprocess, 'Popen', launch_with_partial_result)
    with pytest.raises(WorkflowError,match='逾時'):
        cm.capture_model(c['doc'],output,timeout=.35)
    record=observation(tmp_path)
    assert len(calls)==1 and processes[0].poll()is not None
    assert record['status']=='timeout'and record['helper_cleanup']['reaped']
    assert record['native_completion']=='unknown'
    assert (tmp_path/'actual.json').read_text()=='{"schema":'
    # L2 scheduling delay at adoption: helper and JSON are ready, but validation
    # resumes beyond the same deadline. A valid late file cannot bypass it.
    folder=tmp_path/'late-adoption';c,calls,processes=fixture_process(folder,monkeypatch,'fast')
    launch=cm.subprocess.Popen
    def completed_helper(*args,**kwargs):
        process=launch(*args,**kwargs);process.wait(timeout=3);return process
    clock=[0.]
    parse=cm._capture_response
    def delayed_validation(*args):
        value=parse(*args);clock[0]=2.;return value
    monkeypatch.setattr(cm.subprocess,'Popen',completed_helper)
    monkeypatch.setattr(cm,'time',SimpleNamespace(monotonic=lambda:clock[0],sleep=time.sleep))
    monkeypatch.setattr(cm,'_capture_response',delayed_validation)
    with pytest.raises(WorkflowError,match='逾'):
        cm.capture_model(c['doc'],folder/'actual.json',timeout=1)
    record=observation(folder)
    assert record['status']=='timeout'and record['helper_cleanup']['returncode']==0
    assert len(calls)==1 and (folder/'actual.json').exists()

def test_segmented_utf8_json_waits_for_same_response_and_helper_exit(tmp_path,monkeypatch):
    c,calls,processes=fixture_process(tmp_path,monkeypatch,'segmented');started=time.monotonic()
    actual=cm.capture_model(c['doc'],tmp_path/'actual.json',timeout=3)
    record=observation(tmp_path)
    assert time.monotonic()-started>=.35 and len(calls)==1 and processes[0].poll()==0
    assert actual['request_id']==record['request_id']and record['status']=='complete'
    assert record['helper_cleanup']['returncode']==0

def test_wrong_nonce_incomplete_source_selection_and_type_are_rejected(tmp_path,monkeypatch):
    for mode in ('wrongnonce','incomplete','wrongsource','selected','wrongtype'):
        folder=tmp_path/mode;c,calls,processes=fixture_process(folder,monkeypatch,mode)
        with pytest.raises(WorkflowError):cm.capture_model(c['doc'],folder/'actual.json',timeout=3)
        record=observation(folder)
        assert len(calls)==1 and record['status']=='failed'and record['helper_cleanup']['reaped']
        assert processes[0].poll()is not None

def test_source_drift_during_response_keeps_existing_freshness_guard(tmp_path,monkeypatch):
    c,calls,processes=fixture_process(tmp_path,monkeypatch,'drift')
    with pytest.raises(WorkflowError,match='版本|失效'):
        cm.capture_model(c['doc'],tmp_path/'actual.json',timeout=3)
    record=observation(tmp_path)
    assert len(calls)==1 and record['status']=='failed'and record['helper_cleanup']['reaped']
    assert processes[0].poll()is not None
