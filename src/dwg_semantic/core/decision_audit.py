"""Small durable edit records, tied to actual decision file versions."""
import json
import os
import tempfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _read

SCHEMA='dwg-decision-edit-v1'


def encoded(value):
    return (json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf-8')


def atomic_bytes(path,content,*,before_replace=None):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix='.edit-', suffix='.tmp')
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content);stream.flush();os.fsync(stream.fileno())
        if before_replace:before_replace()
        os.replace(temporary,path)
    finally:
        if temporary.exists():temporary.unlink()


def audit_record(patch,changes,*,prior_sha256,result_sha256,operation='edit_decisions',parent_job=None):
    return {'schema':SCHEMA,'edit_id':uuid4().hex,'created_utc':datetime.now(timezone.utc).isoformat(),
        'operation':operation,'source_sha256':patch['source_sha256'],'prior_decisions_file_sha256':prior_sha256,
        'result_decisions_file_sha256':result_sha256,'reason':patch['reason'],'changes':deepcopy(changes),
        'publication':'prepared','parent_job':str(parent_job)if parent_job else None,'approval_granted':False}


def record_path(job,record):
    return Path(job)/'decision-edits'/(record['edit_id']+'.json')


def begin_record(job,record):
    path=record_path(job,record)
    if path.exists():raise WorkflowError('編修識別碼已存在。')
    atomic_bytes(path,encoded(record))
    return path


def finish_record(path,record,*,publication='committed',error=None):
    record={**record,'publication':publication}
    if error is not None:record['error']=str(error)
    atomic_bytes(path,encoded(record))
    return record


def commit_draft(job,decisions,record,guard,*,recipe_update=None):
    """Persist trace before the decision swap; a failed final marker loses no delta."""
    job=Path(job);lock=job/'.decision-edit.lock'
    try:descriptor=os.open(lock,os.O_WRONLY|os.O_CREAT|os.O_EXCL)
    except FileExistsError as error:raise WorkflowError('本 job 正在編修；請待目前編修結束。')from error
    path=None;published=False
    recipe_path = None
    recipe_published = False
    try:
        guard()
        path=begin_record(job,record)
        decision_guard = guard
        if recipe_update is not None:
            name, content = recipe_update
            recipe_path = job / name
            previous_recipe = recipe_path.read_bytes() if recipe_path.is_file() else None
            recipe_digest = record['source_composites']['result_sha256']
            if previous_recipe != content:
                atomic_bytes(recipe_path, content, before_replace=guard)
                recipe_published = True
            decision_guard = lambda: guard(recipe_digest)
        atomic_bytes(job/'decisions.json',encoded(decisions),before_replace=decision_guard)
        published=True
        if digest_file(job/'decisions.json')!=record['result_decisions_file_sha256']:
            raise WorkflowError('編修發布後決策再次變更；請按編修 ID 檢查目前版本。')
        try:
            finish_record(path,record)
            state='committed'
        except OSError:
            # The complete before/after record is already durable. History can
            # resolve this exact publication from the actual current file hash.
            state='applied_from_prepared_record'
        if digest_file(job/'decisions.json')!=record['result_decisions_file_sha256']:
            raise WorkflowError('編修已發布後又被外部修改；請按 edit_id 讀取歷程。',issues=[{
                'code':'decisions_changed_after_edit','field':'decisions.json','edit_id':record['edit_id'],
                'audit_file':str(path),'published_decisions_file_sha256':record['result_decisions_file_sha256']}])
        return {'edit_id':record['edit_id'],'audit_file':str(path),'audit_state':state}
    except BaseException as error:
        if path is not None and not published:
            if recipe_published:
                if not recipe_path.is_file() or digest_file(recipe_path) != recipe_digest:
                    raise WorkflowError('補充輪廓在編修期間被外部修改，請檢查編修紀錄。') from error
                if previous_recipe is None:
                    recipe_path.unlink()
                else:
                    atomic_bytes(recipe_path, previous_recipe)
            try:finish_record(path,record,publication='not_applied',error=error)
            except OSError:pass
        raise
    finally:
        os.close(descriptor)
        lock.unlink(missing_ok=True)


def decision_history(job,*,edit_id=None):
    job=Path(job).resolve()
    if edit_id is not None and (not isinstance(edit_id,str)or len(edit_id)!=32 or any(c not in '0123456789abcdef'for c in edit_id)):
        raise WorkflowError('編修 ID 必須為工具回傳的 32 位小寫 hex。')
    current=digest_file(job/'decisions.json')
    source=_read(job/'document.json').get('intake',{}).get('source_sha256')
    paths=[job/'decision-edits'/(edit_id+'.json')]if edit_id else sorted((job/'decision-edits').glob('*.json'))
    if edit_id and not paths[0].is_file():raise WorkflowError('編修 ID 不存在：'+edit_id)
    records=[]
    for path in paths:
        row=_read(path)
        if row.get('schema')!=SCHEMA:
            records.append({'audit_file':str(path),'schema':row.get('schema'),
                'apply_state':'legacy_record_without_before_after','approval_granted':False});continue
        before,after=row['prior_decisions_file_sha256'],row['result_decisions_file_sha256']
        if current==after:
            state=('current_result'if row['publication']=='committed'else
                   'current_result_revision_incomplete'if row['publication']=='revision_failed'else
                   'current_result_from_prepared_record')
        elif current==before:state='current_matches_before'
        elif row['publication']=='committed':state='historical_result'
        else:state='publication_unresolved'
        records.append({**row,'audit_file':str(path),'apply_state':state,
                        'source_matches_current':row['source_sha256']==source})
    if current!=digest_file(job/'decisions.json'):raise WorkflowError('歷程讀取期間決策已改變。')
    return {'schema':'dwg-decision-history-v1','status':'read_only','current_decisions_file_sha256':current,
            'source_sha256':source,'records':records,'record_count':len(records),'approval_granted':False,
            'model_modified':False,'geometry_recomputed':False}
