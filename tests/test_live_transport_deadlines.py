"""Controlled socket/clock tests; no live app, real wait, or network connection."""
from copy import deepcopy
import importlib.util,json,os
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic import sketchup_live as client
from dwg_semantic.component_index import INDEX_NAME
from dwg_semantic.live_repair import pack_live_repair_plan, unwrap_live_repair_plan
from dwg_semantic.live_workflow import live_repair_apply_job
from dwg_semantic.workflow_io import WorkflowError
from test_fixed_bridge_compatibility import health
from test_fixed_live_standard import add_plan
from test_sync_decisions import job_case, observation_files, plan_whole, refresh_whole

PORT=49101  # Mock address only; never create a peer or contact the native port.


def receipt(plan,post=None):
    result={'schema':'dwg-skp-live-repair-receipt-v1','status':'unchanged','verified':True,
        'action':plan['action'],'plan_sha256':plan['plan_sha256'],'model_saved':False,'new_skp_created':False}
    if post is not None:result['component_index_snapshot']=deepcopy(post)
    return result


class Wire:
    def __init__(self,*,data=None,apply_delay=20,mode='success'):
        self.now=0.;self.data=data;self.delay=apply_delay;self.mode=mode
        self.requests=[];self.connections=[];self.sockets=[]

    def connect(self,address,*,timeout):
        assert address[1]==PORT
        self.connections.append(timeout)
        if self.mode=='connect_failure' or (self.mode=='apply_connect_failure'and len(self.connections)==2):
            raise ConnectionRefusedError('test only')
        sock=Reply(self);self.sockets.append(sock);return sock

    def patched(self,module=client):
        return patch.object(module.socket,'create_connection',side_effect=self.connect)


class Reply:
    def __init__(self,wire):self.wire=wire;self.timeouts=[];self.actions=[]
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def settimeout(self,value):self.timeout=value;self.timeouts.append(value)
    def sendall(self,frame):
        w=self.wire;request=json.loads(frame);w.requests.append(request);self.method=request['method']
        if self.method=='apply_live_repair' and w.mode=='partial_send':raise BrokenPipeError('prefix may have been sent')
        data=({**health(),'decision_context_version':'1.0','component_index_version':'1.0',
            'whole_model_sync_version':'1.0','slab_sync_version':'1.0','max_request_bytes':client.MAX_REQUEST_BYTES,
            'supported_operations':['inspect_white_model_global','apply_live_repair']}
            if self.method=='health' else w.data or receipt(unwrap_live_repair_plan(request['params']['plan'])))
        response={'request_id':request['request_id'],'ok':True,'data':data}
        if self.method=='apply_live_repair' and w.mode=='wrong_id':response['request_id']='unrelated-success'
        frame=(json.dumps(response,ensure_ascii=False,separators=(',',':'))+'\n').encode()
        delay=0 if self.method=='health' else w.delay
        self.actions=[(delay,frame)]
        if self.method=='health' and w.mode=='health_timeout':self.actions=[(16,frame)]
        if self.method=='apply_live_repair':
            if w.mode=='eof':self.actions=[(0,frame[:9]),(0,b'')]
            elif w.mode=='reset':self.actions=[(0,ConnectionResetError('test only'))]
            elif w.mode=='corrupt':self.actions=[(0,b'{bad-json}\n')]
            elif w.mode=='oversize':self.actions=[(0,b'x'*1025+b'\n')]
            elif w.mode=='drip':self.actions=[(180,frame[:9]),(180,frame[9:])]
    def recv(self,count):
        delay,value=self.actions.pop(0)
        if delay>=self.timeout:
            self.wire.now+=self.timeout;raise TimeoutError('controlled deadline')
        self.wire.now+=delay
        if isinstance(value,Exception):raise value
        return value


def public_apply(wire,plan,**connection):
    with wire.patched(),patch.object(client,'monotonic',side_effect=lambda:wire.now):
        return client.apply_live_repair_plan(plan,confirmation_sha256=plan['plan_sha256'],port=PORT,**connection)


def test_public_apply_receives_matching_receipt_after_old_15_second_limit():
    plan=add_plan();before=deepcopy(plan);wire=Wire(apply_delay=60)
    result=public_apply(wire,plan)
    assert result==receipt(plan) and plan==before
    assert [r['method']for r in wire.requests]==['health','apply_live_repair']
    assert wire.requests[1]['params']['plan']==pack_live_repair_plan(before)
    assert wire.connections==[15,15]
    assert wire.sockets[0].timeouts==[15,15] and wire.sockets[1].timeouts==[15,300]
    assert wire.now==60


@pytest.mark.integration
@pytest.mark.external_fixture
def test_C19_public_apply_times_out_on_the_same_legal_delayed_reply():
    configured = os.environ.get('DWG_BASELINE_CLIENT')
    if not configured or not Path(configured).is_file():
        pytest.skip('Set DWG_BASELINE_CLIENT to the historical C19 transport client')
    path=Path(configured)
    spec=importlib.util.spec_from_file_location('dwg_semantic._c19_transport_baseline',path)
    old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
    plan=add_plan();wire=Wire(apply_delay=60)
    with wire.patched(old),pytest.raises(old.SketchUpLiveError,match='重新啟動'):
        old.apply_live_repair_plan(plan,confirmation_sha256=plan['plan_sha256'],port=PORT)
    assert [r['method']for r in wire.requests]==['health','apply_live_repair'] and wire.now==15


def test_absolute_deadline_is_not_reset_by_a_partial_response():
    wire=Wire(mode='drip')
    with pytest.raises(client.SketchUpLiveError)as error:public_apply(wire,add_plan())
    assert wire.now==300 and wire.sockets[1].timeouts==[15,300,120]
    assert error.value.details['phase']=='receive' and error.value.details['transmission']=='sent'
    assert error.value.details['may_have_executed'] is True
    assert '結果未確認'in str(error.value) and '勿重送或重新啟動'in str(error.value)
    assert len(wire.requests)==2


def test_explicit_timeout_overrides_the_public_apply_budget_without_retries():
    wire=Wire(apply_delay=10)
    with pytest.raises(client.SketchUpLiveError)as error:public_apply(wire,add_plan(),timeout=3)
    assert wire.now==3 and wire.connections==[3,3]
    assert error.value.details['timeout_seconds']==3 and len(wire.requests)==2


@pytest.mark.parametrize('value',[0,-1,True,None,float('inf'),float('nan')])
def test_unbounded_or_invalid_explicit_timeout_is_refused_before_connection(value):
    wire=Wire()
    with pytest.raises(client.SketchUpLiveError,match='有限正秒數'):
        public_apply(wire,add_plan(),timeout=value)
    assert wire.connections==wire.requests==[]


@pytest.mark.parametrize('mode,method,phase,transmission,possible,count',[
    ('connect_failure','health','connect','not_sent',False,0),
    ('apply_connect_failure','apply_live_repair','connect','not_sent',False,1),
    ('health_timeout','health','receive','sent',False,1),
    ('partial_send','apply_live_repair','send','partial_or_unknown',True,2),
    ('eof','apply_live_repair','receive','sent',True,2),
    ('reset','apply_live_repair','receive','sent',True,2),
])
def test_phase_delivery_and_possible_mutation_are_reported_without_resend(mode,method,phase,transmission,possible,count):
    wire=Wire(mode=mode)
    with pytest.raises(client.SketchUpLiveError)as error:public_apply(wire,add_plan())
    detail=error.value.details
    assert (detail['method'],detail['phase'],detail['transmission'],detail['may_have_executed'])==(method,phase,transmission,possible)
    assert detail['request_id'] and detail['outcome']=='unconfirmed'
    assert len(wire.requests)==count
    if mode=='health_timeout':assert wire.now==15
    assert '請確認已安裝並重新啟動'not in str(error.value)


@pytest.mark.parametrize('mode,match',[('wrong_id','識別不符'),('corrupt','無效資料'),('oversize','大小限制')])
def test_untrusted_mutating_responses_still_refuse_and_mark_the_result_unconfirmed(mode,match):
    wire=Wire(mode=mode)
    with patch.object(client,'MAX_RESPONSE_BYTES',1024),pytest.raises(client.SketchUpLiveError,match=match)as error:
        public_apply(wire,add_plan())
    assert error.value.details['transmission']=='sent' and error.value.details['may_have_executed']
    assert len(wire.requests)==2


def workflow_case(tmp_path):
    c=job_case(tmp_path);selection,cad=observation_files(c,tmp_path);path=tmp_path/'plan.json'
    assert plan_whole(c, path, selection, cad)['status'] == 'up_to_date'
    apply_inputs = refresh_whole(c, cad)
    plan=unwrap_live_repair_plan(json.loads(path.read_bytes()));index=c['job']/INDEX_NAME;index.write_bytes(b'previous generation')
    return c,path,plan,apply_inputs,index


def test_workflow_saves_actual_matching_reply_and_publishes_full_index_after_a_long_wait(tmp_path):
    c,path,plan,apply_inputs,index=workflow_case(tmp_path);out=tmp_path/'receipt.json'
    wire=Wire(data=receipt(plan,c['live']),apply_delay=60)
    with wire.patched(),patch.object(client,'monotonic',side_effect=lambda:wire.now):
        result=live_repair_apply_job(path,confirmation_sha256=plan['plan_sha256'],receipt_path=out,port=PORT,**apply_inputs)
    assert result['verified'] and result['component_index']['status']=='published'
    assert json.loads(out.read_bytes())==result and index.read_bytes()!=b'previous generation'
    assert result['component_index_read_stats']==c['live']['read_stats']
    assert json.loads(index.read_bytes())['sources']==plan['component_index_update']['sources']
    assert [r['method']for r in wire.requests]==['health','apply_live_repair'] and wire.now==60
    assert wire.requests[1]['params']['plan']==pack_live_repair_plan(plan)


@pytest.mark.parametrize('mode',['deadline','wrong_id','unverified','wrong_plan'])
def test_workflow_never_saves_receipt_or_changes_index_without_verified_matching_reply(tmp_path,mode):
    c,path,plan,apply_inputs,index=workflow_case(tmp_path);out=tmp_path/'receipt.json';data=receipt(plan,c['live'])
    if mode=='unverified':data['verified']=False
    elif mode=='wrong_plan':data['plan_sha256']='0'*64
    wire=Wire(data=data,mode='wrong_id'if mode=='wrong_id'else'success',apply_delay=301 if mode=='deadline'else 0)
    with wire.patched(),patch.object(client,'monotonic',side_effect=lambda:wire.now):
        with pytest.raises((client.SketchUpLiveError,WorkflowError)):
            live_repair_apply_job(path,confirmation_sha256=plan['plan_sha256'],receipt_path=out,port=PORT,**apply_inputs)
    assert not out.exists() and index.read_bytes()==b'previous generation'
    assert [r['method']for r in wire.requests]==['health','apply_live_repair']
