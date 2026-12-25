"""Bounded JSON-lines transport; every connection is mocked, never a live app."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json,uuid
from unittest.mock import patch

import pytest

from dwg_semantic import sketchup_live as client
from dwg_semantic.cad_model import model_signature
from dwg_semantic.live_repair import LiveRepairError, pack_live_repair_plan
from dwg_semantic.model_sync import build_model_sync_plan
from dwg_semantic.workflow_io import WorkflowError
from test_model_sync import case,native

IDENTITY='00000000-0000-4000-8000-000000000011'


class ReplySocket:
    def __init__(self,response=None,chunks=None):
        self.response=response if response is not None else {'request_id':IDENTITY,'ok':True,'data':{'transport_audit':True}}
        self.chunks=chunks;self.encoded=None
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def settimeout(self,value):pass
    def sendall(self,data):self.encoded=data
    def recv(self,count):
        if self.chunks is not None:return self.chunks.pop(0)if self.chunks else b''
        result=json.dumps(self.response,ensure_ascii=False).encode()+b'\n';self.chunks=[];return result


@pytest.fixture(autouse=True)
def fixed_request_id():
    with patch.object(client.uuid,'uuid4',return_value=uuid.UUID(IDENTITY)):yield


def test_original_json_request_and_response_are_unchanged_for_small_legacy_calls():
    sock=ReplySocket();params={'unicode':'板件／來源','value':1.5}
    with patch.object(client.socket,'create_connection',return_value=sock):
        assert client._call('health',params)=={'transport_audit':True}
    assert sock.encoded==(json.dumps({'request_id':IDENTITY,'method':'health','params':params},ensure_ascii=False,separators=(',',':'))+'\n').encode()
    assert client._request_limit({})==client.LEGACY_MAX_REQUEST_BYTES==32*1024*1024


@pytest.mark.parametrize('limit',[32*1024*1024,128*1024*1024])
@pytest.mark.parametrize('delta',[0,1])
def test_actual_byte_threshold_allows_exactly_limit_and_refuses_one_more_before_connection(limit,delta):
    params={'padding':''};overhead=len((json.dumps({'request_id':IDENTITY,'method':'health','params':params},separators=(',',':'))+'\n').encode())
    params['padding']='x'*(limit-overhead+delta);sock=ReplySocket()
    with patch.object(client.socket,'create_connection',return_value=sock)as connect:
        if delta:
            with pytest.raises(client.SketchUpLiveError,match=f'{limit+1} bytes.*{limit} bytes'):
                client._call('health',params,request_limit_bytes=limit)
            connect.assert_not_called();assert sock.encoded is None
        else:
            assert client._call('health',params,request_limit_bytes=limit)['transport_audit']
            assert len(sock.encoded)==limit;connect.assert_called_once()


def test_limits_count_utf8_bytes_and_never_trust_an_unbounded_peer_capability():
    params={'text':'板'*100};sock=ReplySocket()
    encoded=(json.dumps({'request_id':IDENTITY,'method':'health','params':params},ensure_ascii=False,separators=(',',':'))+'\n').encode()
    with patch.object(client.socket,'create_connection',return_value=sock)as connect:
        with pytest.raises(client.SketchUpLiveError,match='REQUEST_TOO_LARGE'):
            client._call('health',params,request_limit_bytes=len(encoded)-1)
        connect.assert_not_called()
    assert client._request_limit({'max_request_bytes':2**100})==128*1024*1024


@pytest.mark.parametrize('value',[0,-1,True,None,1.5,'134217728'])
def test_invalid_capability_is_not_permission_to_send(value):
    with pytest.raises(client.SketchUpLiveError,match='大小能力無效'):client._request_limit({'max_request_bytes':value})


@pytest.mark.parametrize('identity',[None,'other-request'])
@pytest.mark.parametrize('ok',[True,False])
def test_mismatched_ids_always_refuse_and_preparse_errors_are_not_hidden(identity,ok):
    response={'request_id':identity,'ok':ok,'data':{'status':'applied'},'error':{'code':'REQUEST_TOO_LARGE','message':'Repair request exceeds the bridge limit.','details':{'received_bytes':134217729,'max_request_bytes':134217728}}}
    with patch.object(client.socket,'create_connection',return_value=ReplySocket(response)):
        with pytest.raises(client.SketchUpLiveError,match='識別不符')as failure:client._call('health')
    if not ok:
        assert 'REQUEST_TOO_LARGE'in str(failure.value)and'134217728'in str(failure.value)


@pytest.mark.parametrize('chunks',[[b'{"request_id":'],[b'\xff\n'],[b'[]\n'],[b'{not-json}\n']])
def test_truncated_corrupt_or_nonobject_responses_never_become_success(chunks):
    with patch.object(client.socket,'create_connection',return_value=ReplySocket(chunks=list(chunks))):
        with pytest.raises(client.SketchUpLiveError,match='無效'):client._call('health')


def test_matched_error_preserves_size_details_without_claiming_success():
    response={'request_id':IDENTITY,'ok':False,'error':{'code':'REQUEST_TOO_LARGE','message':'Too large','details':{'received_bytes':129,'max_request_bytes':128}}}
    with patch.object(client.socket,'create_connection',return_value=ReplySocket(response)):
        with pytest.raises(client.SketchUpLiveError,match='REQUEST_TOO_LARGE.*max_request_bytes'):client._call('health')


def test_partial_response_chunks_keep_normal_id_and_data_validation():
    data=(json.dumps({'request_id':IDENTITY,'ok':True,'data':{'transport_audit':True}})+'\n').encode()
    with patch.object(client.socket,'create_connection',return_value=ReplySocket(chunks=[data[:5],data[5:]])):
        assert client._call('health')['transport_audit']


def test_apply_negotiates_bound_and_sends_the_complete_plan_and_full_source_signature(tmp_path):
    c=case(tmp_path);plan=build_model_sync_plan(c['doc'],native(c),c['live']);current=native(c)
    health={'whole_model_sync_version':'1.0','slab_sync_version':'1.0','supported_operations':['inspect_white_model_global'],'max_request_bytes':128*1024*1024}
    before=deepcopy(plan)
    with patch.object(client,'_require_current_bridge',return_value=health),patch.object(client,'_call',return_value={'transport_audit':True})as call:
        client.apply_live_repair_plan(plan,confirmation_sha256=plan['plan_sha256'],current_cad_model=current)
    assert call.call_args.kwargs['request_limit_bytes']==128*1024*1024
    sent=call.call_args.args[1];assert sent['plan']==pack_live_repair_plan(before) and plan==before
    assert sent['current_cad_model']=={'schema':'dwg-cad-model-observation-v1','geometry_signature':model_signature(current),
        'document':current['document'],'observed_at_utc':current['observed_at_utc'],'selection_count':0}


@pytest.mark.parametrize('tamper',['seal','confirmation','missing_current','stale_current','source_geometry'])
def test_transport_change_does_not_bypass_apply_guards_before_any_bridge_call(tmp_path,tamper):
    c=case(tmp_path);plan=build_model_sync_plan(c['doc'],native(c),c['live']);current=native(c);confirmation=plan['plan_sha256']
    if tamper=='seal':plan['write_policy']['save_model']=True
    elif tamper=='confirmation':confirmation='0'*64
    elif tamper=='missing_current':current=None
    elif tamper=='stale_current':current['observed_at_utc']=(datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat()
    elif tamper=='source_geometry':current['native_extract']['entities'][0]['vertices_world'][1][0]+=10
    with patch.object(client,'_call',side_effect=AssertionError('No bridge calls permitted'))as call:
        with pytest.raises((client.SketchUpLiveError,LiveRepairError,WorkflowError,ValueError)):
            client.apply_live_repair_plan(plan,confirmation_sha256=confirmation,current_cad_model=current)
        call.assert_not_called()
