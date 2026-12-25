"""Fresh complete in-memory CAD evidence, distinct from a Pickfirst selection."""
from __future__ import annotations
import hashlib
import json
import math
import os
import shutil
import subprocess
import time
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as _digest
from dwg_semantic.core.workflow_io import source_disk_state
from dwg_semantic.intake.cad_environment import _path_key

SCHEMA='dwg-cad-model-snapshot-v1'
SCOPE='complete_database_including_definitions_and_placed_instances'
SAVED_SOURCE_SCHEMA = 'dwg-saved-source-advance-v1'


def read_source_disk(document):
    digest, issues = source_disk_state(document)
    if issues:
        raise WorkflowError('CAD 來源或 XREF 已失效；請走 revise 或重新審查。', issues=[
            {'code': 'source_or_xref_changed', 'message': issue} for issue in issues])
    return digest


def _identity_issue(code, message):
    raise WorkflowError(message + '；請走 revise 或重新審查。', issues=[{'code': code, 'message': message}])


def validate_saved_identity(snapshot, document, bound=None):
    """Check native identity, units and reference bindings before advancing a save."""
    from dwg_semantic.intake.intake import _dependencies, _unit, UNIT_FACTORS

    intake = document['intake']
    if Path(intake['source_path']).suffix.casefold() != '.dwg':
        _identity_issue('saved_source_not_dwg', '只有 DWG 支援同檔存檔基準推進')
    bound = intake if bound is None else bound
    native = snapshot['native_extract']
    database = native['database']
    fingerprint = snapshot['document'].get('fingerprint_guid')
    expected = [value for item in (intake, bound) if (value := item.get('fingerprint_guid'))]
    if (any(str(value).casefold() != str(fingerprint).casefold() for value in expected) or
            (database.get('fingerprint_guid') and database['fingerprint_guid'] != fingerprint)):
        _identity_issue('fingerprint_guid_mismatch', 'CAD FingerprintGuid 與核定來源或 SKP 根綁定不符')
    if database.get('version_guid') and database['version_guid'] != snapshot['document'].get('version_guid'):
        _identity_issue('version_guid_mismatch', 'CAD 整模快照的 VersionGuid 證據不一致')

    original_database = document.get('database') or {}
    original_units = original_database.get('insunits', original_database.get('insertion_units'))
    live_units = database.get('insunits', database.get('insertion_units'))
    scale = intake.get('scale_to_mm')
    if (not isinstance(scale, (float, int)) or isinstance(scale, bool) or not math.isfinite(scale) or scale <= 0 or
            scale != bound.get('scale_to_mm') or live_units is None or
            (original_units is not None and (_unit(original_units) or str(original_units)) != (_unit(live_units) or str(live_units))) or
            (original_units is None and UNIT_FACTORS.get(_unit(live_units)) != scale)):
        _identity_issue('source_units_changed', 'CAD 單位或 scale_to_mm 已變更或缺少證據')

    if not expected:
        def layer_table(value):
            return {row['name'].casefold(): str(row.get('handle') or '').casefold()
                    for row in value.get('layers', []) if row.get('name')}

        def entity_layers(value):
            return {layer.casefold(): '' for key in ('entities', 'resolved_instances') for row in value.get(key, [])
                    if (layer := row.get('original_layer') or row.get('layer'))}

        baseline = layer_table(document) or entity_layers(document)
        observed = layer_table(native) or entity_layers(native)
        if not baseline or any(name not in observed or (handle and handle != observed[name])
                               for name, handle in baseline.items()):
            _identity_issue('legacy_layer_baseline_mismatch', '舊工作缺少 FingerprintGuid，原圖層基準缺失或不符')

    if 'blocks' in native or intake.get('dependencies'):
        try:
            current = _dependencies(native, Path(intake['source_path']), {})
        except OSError:
            _identity_issue('xref_binding_changed', '目前 CAD XREF 無法讀取')
        if ({(_path_key(row.get('path')), row.get('sha256')) for row in current if row['status'] == 'resolved'} !=
                {(_path_key(row.get('path')), row.get('sha256')) for row in intake.get('dependencies', []) if row.get('sha256')} or
                any(row['status'] != 'resolved' for row in current)):
            _identity_issue('xref_binding_changed', '目前 CAD XREF 綁定已變更')


def require_empty_selection(selection,document):
    from dwg_semantic.intake.cad_selection import require_fresh_selection
    require_fresh_selection(selection or {})
    if (not isinstance(selection,dict) or selection.get('success') is not True or
        selection.get('selection_source')!='PickfirstSelectionSet' or selection.get('status') not in ('EMPTY_SELECTION','EMPTY','NO_SELECTION') or
        selection.get('selection_count')!=0 or selection.get('returned_count')!=0 or
        selection.get('objects')!=[] or selection.get('truncated') is not False or
        _path_key(selection.get('document',{}).get('path'))!=_path_key(document['intake']['source_path'])):
        raise WorkflowError('整模同步需要同一來源圖、實際完整且為空的 Pickfirst 選取；缺少快照不等於沒有選取。')


def model_signature(snapshot, *, ignore_pickfirst=False):
    keys = ('schema','document','scope','selection_source','selection_count',
            'truncated','complete','entity_count','resolved_instance_count','native_extract','reader')
    return _digest({k: snapshot.get(k) for k in keys if not (ignore_pickfirst and k == 'selection_count')})


def validate_model_snapshot(snapshot, document, *, allow_pickfirst=False, disk_sha256=None):
    from dwg_semantic.intake.cad_selection import require_fresh_selection
    require_fresh_selection(snapshot or {})
    intake=document['intake'];native=snapshot.get('native_extract')or{}
    if (snapshot.get('schema')!=SCHEMA or snapshot.get('success') is not True or snapshot.get('complete') is not True or
        snapshot.get('truncated') is not False or snapshot.get('scope')!=SCOPE or
        snapshot.get('selection_source')!='Editor.SelectImplied' or type(snapshot.get('selection_count')) is not int or
        snapshot['selection_count'] < 0 or (not allow_pickfirst and snapshot['selection_count'] != 0) or
        (not allow_pickfirst and not snapshot.get('document',{}).get('fingerprint_guid')) or
        _path_key(snapshot.get('document',{}).get('path'))!=_path_key(intake['source_path']) or
        _path_key(native.get('database',{}).get('filename'))!=_path_key(intake['source_path']) or
        native.get('schema')!='dwg-native-extract-v3' or native.get('blockers') or
        not isinstance(native.get('entities'),list) or not isinstance(native.get('resolved_instances'),list) or
        snapshot.get('entity_count')!=len(native['entities']) or
        snapshot.get('resolved_instance_count')!=len(native['resolved_instances'])):
        raise WorkflowError('CAD 整模讀取不完整、圖面不符、選取已變或缺少完整性證據；不能用來判斷新增與刪除。')
    recorded = snapshot.get('source_disk_sha256')
    actual = read_source_disk(document) if disk_sha256 is None else disk_sha256
    if (recorded is not None or actual != intake['source_sha256']) and recorded != actual:
        _identity_issue('source_snapshot_disk_changed', 'CAD 快照與目前磁碟 DWG 版本不符，請重新讀取整模')
    return model_signature(snapshot, ignore_pickfirst=allow_pickfirst)


def normalized_model(snapshot,document, *, allow_pickfirst=False, disk_sha256=None):
    validate_model_snapshot(snapshot,document,allow_pickfirst=allow_pickfirst,disk_sha256=disk_sha256)
    from dwg_semantic.intake.intake import _scale_geometry, _canonical_points, _provenance
    raw=deepcopy(snapshot['native_extract']);factor=document['intake']['scale_to_mm']
    raw=_canonical_points(_scale_geometry(raw,factor));raw['units']='mm'
    raw['intake']=deepcopy(document['intake'])
    _provenance(raw,Path(document['intake']['source_path']),document['intake']['source_sha256'],document['intake'].get('dependencies',[]))
    return raw


def validate_current_model(plan,current):
    observation=plan.get('source',{}).get('sync_model')
    if observation is None:return
    if current is None:raise WorkflowError('套用整模同步前必須重新完整讀取目前 CAD。')
    advance = plan['source'].get('saved_source_advance')
    signature=validate_model_snapshot(current, {'intake':plan['source']['manifest']},
                                      allow_pickfirst=advance is not None or observation.get('allow_pickfirst') is True)
    try:
        old=datetime.fromisoformat(observation['observed_at_utc'].replace('Z','+00:00'))
        now=datetime.fromisoformat(current['observed_at_utc'].replace('Z','+00:00'))
        if now<=old:raise ValueError('not a later read')
    except (KeyError,ValueError,TypeError):raise WorkflowError('整模套用必須使用規劃後重新讀取的 CAD，不能重用快照。')
    if signature!=observation['geometry_signature']:raise WorkflowError('CAD 整模內容、圖面身分或選取已改變；請重新比對。')


def build_reader(directory=None):
    """Compile/verify the same offline adapter used by initial DWG intake."""
    from dwg_semantic.intake.cad_reader import build_reader as shared_build_reader
    return shared_build_reader(directory)


def _collect_capture_helper(process):
    """Reap only our submission helper, never the CAD process or native command."""
    if process is None:return {'state':'not_started','reaped':True,'returncode':None}
    action='exited'
    try:
        if process.poll() is None:
            action='terminated';process.terminate()
        try:process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            action='killed';process.kill();process.wait(timeout=1)
        return {'state':action,'reaped':True,'returncode':process.returncode}
    except (OSError,subprocess.TimeoutExpired) as error:
        return {'state':'unknown','reaped':False,'returncode':process.returncode,'error':str(error)}


def _capture_response(output,identity,document, allow_pickfirst=False, disk_sha256=None):
    value=json.loads(output.read_text(encoding='utf-8-sig'))
    if not isinstance(value,dict):raise WorkflowError('CAD 整模回應必須是物件。')
    if value.get('success') is False:
        raise WorkflowError('AutoCAD 整模讀取失敗：' + str(value.get('error') or '缺少原生錯誤訊息。'))
    if value.get('request_id')!=identity:raise WorkflowError('CAD 整模回應身分不符。')
    try:
        current = read_source_disk(document)
        if disk_sha256 is not None and disk_sha256 != current:
            _identity_issue('source_snapshot_disk_changed', 'CAD 整模讀取期間磁碟 DWG 版本已改變，請重新讀取')
        signature=validate_model_snapshot(value,document,allow_pickfirst=allow_pickfirst,disk_sha256=current)
        if current != document['intake']['source_sha256']:
            validate_saved_identity(value, document)
    except WorkflowError:raise
    except (AttributeError,KeyError,TypeError,ValueError) as error:
        raise WorkflowError('CAD 整模回應欄位型別或格式不符。') from error
    return value,signature


def capture_model(document,output,*,reader_directory=None,timeout=45,allow_pickfirst=False):
    """One submission; helper exit and complete native response share one budget."""
    from dwg_semantic.intake.cad_reader import reader_command
    if os.name!='nt':raise WorkflowError('目前 CAD 整模即時讀取只支援 Windows AutoCAD。')
    if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not math.isfinite(timeout) or timeout<=0:
        raise WorkflowError('CAD 整模讀取等待秒數必須為有限正數。')
    output=Path(output).resolve()
    if output.exists():raise WorkflowError('拒絕覆寫 CAD 整模快照。')
    disk_sha256 = read_source_disk(document)
    output.parent.mkdir(parents=True,exist_ok=True)
    assembly=build_reader(reader_directory)
    identity=uuid.uuid4().hex;request=output.parent/('cad-read-'+identity+'.json')
    request.write_text(json.dumps({'schema':'dwg-cad-model-read-request-v1','request_id':identity,'output':str(output),
        'source_path':document['intake']['source_path'],'scale_to_mm':document['intake']['scale_to_mm'],
        'source_disk_sha256':disk_sha256,'allow_pickfirst':allow_pickfirst,
        'verify_saved_identity':allow_pickfirst or disk_sha256 != document['intake']['source_sha256']}),encoding='utf-8')
    helper=Path(__file__).with_name('adapters')/'ReadActiveCad2026.ps1'
    shell=shutil.which('pwsh') or shutil.which('powershell.exe')
    if not shell:raise WorkflowError('找不到已安裝的 PowerShell；不修改執行原則。')
    stdout=request.with_suffix('.helper.stdout.log');stderr=request.with_suffix('.helper.stderr.log')
    diagnostic=request.with_suffix('.capture.json')
    started=time.monotonic();until=started+timeout
    observation={'schema':'dwg-cad-model-capture-observation-v1','request_id':identity,'request':str(request),
        'output':str(output),'timeout_seconds':timeout,'started_at_utc':datetime.now(timezone.utc).isoformat(),
        'helper_invocations':0,'helper_pid':None,'helper':str(helper),
        'helper_context':str(request.with_suffix('.helper-context.json')),'stdout':str(stdout),'stderr':str(stderr),
        'status':'failed','response_state':'not_observed','native_completion':'unknown'}
    process=None;value=None;failure=None
    try:
        # Files avoid pipe backpressure while the native UI completes SendCommand.
        with stdout.open('xb') as out,stderr.open('xb') as err:
            process=subprocess.Popen([shell,'-NoProfile','-File',str(helper),'-SourcePath',document['intake']['source_path'],
                '-AssemblyPath',str(assembly),'-RequestPath',str(request),
                '-SnapshotCommand',reader_command(assembly, 'DWGLAYEREDSNAPSHOT')],stdout=out,stderr=err,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            observation.update(helper_invocations=1,helper_pid=process.pid)
            while True:
                if time.monotonic()>=until:
                    observation['status']='timeout'
                    raise WorkflowError('CAD 整模讀取逾時；helper退出與完整原生回應須在同一等待期限內完成，保留部分資料，不重送命令。')
                code=process.poll()
                if code is not None and code!=0:
                    raise WorkflowError('無法要求 AutoCAD 唯讀整模讀取（helper exit '+str(code)+'）：'+stderr.read_text(encoding='utf-8',errors='replace'))
                if value is None:
                    try:
                        value,signature=_capture_response(output,identity,document,allow_pickfirst,disk_sha256)
                        observation.update(response_state='validated',native_completion='valid_response_observed')
                    except (FileNotFoundError,PermissionError,json.JSONDecodeError,UnicodeDecodeError):
                        observation['response_state']='partial_or_locked'if output.exists()else'not_observed'
                    except WorkflowError:
                        observation['response_state']='invalid';raise
                if code==0 and value is not None:
                    # Re-read and revalidate at completion, including source/response freshness.
                    try:value,signature=_capture_response(output,identity,document,allow_pickfirst,disk_sha256)
                    except (FileNotFoundError,PermissionError,json.JSONDecodeError,UnicodeDecodeError):
                        value=None
                    else:
                        if time.monotonic()>=until:
                            observation['status']='timeout'
                            raise WorkflowError('CAD 整模讀取驗證完成時已逾等待期限；不採用逾時結果。')
                        observation.update(status='complete',geometry_signature=signature);break
                remaining=until-time.monotonic()
                if remaining<=0:
                    observation['status']='timeout'
                    raise WorkflowError('CAD 整模讀取逾時；helper退出與完整原生回應須在同一等待期限內完成，保留部分資料，不重送命令。')
                time.sleep(min(.1,remaining))
    except WorkflowError as error:failure=error
    except OSError as error:failure=WorkflowError('無法執行或收集 CAD 整模讀取：'+str(error))
    finally:
        observation['helper_cleanup']=_collect_capture_helper(process)
        observation.update(elapsed_seconds=time.monotonic()-started,finished_at_utc=datetime.now(timezone.utc).isoformat(),output_exists=output.exists())
        if failure is not None:observation['error']=str(failure)
        diagnostic.write_text(json.dumps(observation,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if not observation['helper_cleanup']['reaped']:
        raise WorkflowError('CAD helper子程序收尾狀態未知；原生命令可能仍執行，不能重送。診斷：'+str(diagnostic)) from failure
    if failure is not None:raise WorkflowError(str(failure)+' 診斷：'+str(diagnostic)) from failure
    return value
