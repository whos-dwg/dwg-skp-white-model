"""Reuse only blocked diagnostics; never cache write authority or native reads."""
import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from functools import wraps
from inspect import signature
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as fingerprint
from dwg_semantic.core.review_cache import decode_result_record, encode_result_record, runtime_fingerprint
from dwg_semantic.core.workflow_io import _source_freshness

INPUTS=('document.json','classification.json','decisions.json','rules.json','rules.base.json','rules-binding.json',
        'source-profile.json','job.json','source-composites.json','decision-edit.json','prepared-plan.json',
        'prepared-building-base.plan.json','base-model.plan.json','base-origin.json','opening-base-model.plan.json',
        'opening-base-origin.json','model.plan.json','review.json','approval.json')


def require_input_files(*paths):
    for value in paths:
        if value is not None and not Path(value).is_file():raise WorkflowError('缺少必要輸入檔，未啟動相依操作：'+str(value))


def blocked_diagnostic_guard(operation):
    """An unchanged blocked result may be shown again with explicit provenance.

    This deliberately excludes inspect, approve, build, sync native plan and
    every transaction. Successful results always execute existing validation.
    """
    def decorate(function):
        spec=signature(function)
        @wraps(function)
        def guarded(*args,**kwargs):
            bound=spec.bind(*args,**kwargs);bound.apply_defaults();params=dict(bound.arguments)
            job=Path(params['job']).resolve()
            require_input_files(*(job/name for name in ('document.json','classification.json','decisions.json','rules.json')))
            for key in ('composites','prepared_plan','prepared_base_plan'):require_input_files(params.get(key))
            reason=params.get('rerun_reason')
            if reason is not None and(not isinstance(reason,str)or not reason.strip()):raise WorkflowError('強制重跑須有具體理由。')
            folder=job/'.blocked-diagnostics';folder.mkdir(exist_ok=True);pointer=folder/(operation+'.json');lock=folder/(operation+'.lock')
            owner=uuid.uuid4().hex
            action='not_started';key=None
            operation_impact = None
            try:
                with lock.open('x',encoding='utf-8')as stream:stream.write(owner)
            except FileExistsError as error:raise WorkflowError('同一操作尚未完成或留有未結束紀錄，未重複啟動：'+operation)from error
            def identity(document_sha=None):
                extras={k:{'path':str(Path(v).resolve()),'sha256':digest_file(v)if Path(v).is_file()else None}
                        for k,v in params.items()if k in {'output','composites','prepared_plan','prepared_base_plan'}and v is not None}
                return fingerprint({'operation':operation,'runtime':runtime_fingerprint(),
                    'files':{name:document_sha if name=='document.json' and document_sha is not None else digest_file(job/name)
                             for name in INPUTS if(job/name).is_file()},'parameters':extras})
            try:
                reuse = pointer.is_file() and reason is None and not params.get('force_full')
                document_bytes = (job/'document.json').read_bytes() if reuse else None
                key = identity(hashlib.sha256(document_bytes).hexdigest() if reuse else None)
                if reuse:
                    try:
                        prior,result = decode_result_record(pointer.read_bytes(), key, legacy_checksum='sha256')
                        if result.get('status')=='blocked':
                            freshness=_source_freshness(json.loads(document_bytes))
                            if freshness:raise WorkflowError('；'.join(freshness))
                            result['run_guard']={'action':'reused_blocked_diagnostic',
                                'original_observed_utc':prior['observed_utc'],'source_freshness_checked':True,'native_validation_performed':False,
                                'expensive_execution_started':False,'input_fingerprint':key}
                            if 'change_impact' in result:
                                operation_impact = {**result['change_impact'], 'mode':'reused_blocked_diagnostic',
                                    'reasons':['unchanged_blocked_inputs_diagnostic_only_no_new_calculation'],
                                    'reused':['blocked_diagnostics'], 'invalidated':[], 'recomputed':[],
                                    'actual_calls':{name:0 for name in result['change_impact']['actual_calls']},
                                    'component_calculation_counts':{name:0 for name in result['change_impact'].get('component_calculation_counts', {})},
                                    'not_performed':list(result['change_impact']['actual_calls']),
                                    'report_file':str(folder/('attempt-'+owner+'.json'))}
                                result['change_impact'] = operation_impact
                            action='reused_blocked_diagnostic'
                            return result
                    except WorkflowError:raise
                    except (ValueError,KeyError,TypeError,AttributeError,OSError):pass
                del document_bytes
                action='execution_started';result=function(*args,**kwargs);action='executed'
                if isinstance(result,dict)and result.get('status')=='blocked':
                    metadata={'key':identity(),'observed_utc':datetime.now(timezone.utc).isoformat()}
                    fd,temporary=tempfile.mkstemp(prefix=operation+'.',suffix='.tmp',dir=folder)
                    try:
                        with os.fdopen(fd,'wb')as stream:stream.write(encode_result_record(metadata,result))
                        os.replace(temporary,pointer)
                    finally:
                        if Path(temporary).exists():Path(temporary).unlink()
                return result
            finally:
                try:
                    with (folder/('attempt-'+owner+'.json')).open('x',encoding='utf-8')as stream:
                        json.dump({'schema':'dwg-operation-guard-observation-v1','operation':operation,'action':action,
                            'input_fingerprint':key,'rerun_reason':reason,'observed_utc':datetime.now(timezone.utc).isoformat(),
                            'expensive_execution_started':action in {'execution_started','executed'},
                            'change_impact':operation_impact},stream,ensure_ascii=False)
                except OSError:
                    import sys
                    sys.stderr.write('Operation observation could not be saved; no operation was retried.\n')
                if lock.is_file()and lock.read_text(encoding='utf-8')==owner:lock.unlink()
        return guarded
    return decorate
