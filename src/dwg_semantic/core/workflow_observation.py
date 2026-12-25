"""Command-local measurements and issue summaries; never authority to write."""


import json
import os
import time
import uuid
from collections import Counter
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

_trace = ContextVar('dwg_workflow_observation', default=None)
_MAX_DEFAULT_WORK_DETAILS = 500


def _run_begin(category, label, operation=None):
    directory = os.environ.get('DWG_SKP_MONITOR_DIR')
    case = os.environ.get('DWG_SKP_MONITOR_CASE')
    if not directory or not case:
        return None
    try:
        from dwg_semantic.core.run_monitor import begin
        trace = _trace.get()
        row = begin(directory, case=case, category=category, label=label,
                    operator='tool', operation=operation,
                    parent_span_id=trace.get('activity_span_id') if trace else None,
                    reason=os.environ.get('DWG_SKP_MONITOR_REASON'))
        return directory, row['span_id']
    except (OSError, ValueError):
        import sys
        sys.stderr.write('Run observation start failed; timing coverage is incomplete.\n')


def _run_end(handle, status, details=None):
    if handle is None:
        return
    try:
        from dwg_semantic.core.run_monitor import end
        end(handle[0], handle[1], status=status, details=details)
    except (OSError, ValueError):
        import sys
        sys.stderr.write('Run observation end failed; span remains incomplete.\n')


def measured(stage, function, *args, **kwargs):
    trace = _trace.get()
    if trace is None:
        return function(*args, **kwargs)
    trace['call_counts'][stage] += 1
    started = time.perf_counter()
    check = _run_begin('checking', stage) if any(term in stage for term in
        ('validation', 'validate', 'freshness', 'preflight', 'accounting', 'verify')) else None
    depth = trace['depth']; trace['depth'] += 1
    status = 'completed'
    try:
        return function(*args, **kwargs)
    except BaseException:
        status = 'failed'
        raise
    finally:
        trace['depth'] -= 1
        _run_end(check, status)
        trace['stages'].append({'stage':stage,'depth':depth,'status':status,
            'started_offset_seconds':started-trace['start'],
            'duration_seconds':time.perf_counter()-started})


def stage_counts():
    """Actual measured function entries in this command, independent of cache hits."""
    trace = _trace.get()
    return dict(sorted(trace['call_counts'].items())) if trace else {}


def record_work(stage, identity):
    """Record a real component calculation entry, not a planned/cache reuse set."""
    trace = _trace.get()
    if trace is not None:
        trace['work_items'].append({'stage':stage,'id':identity})


def work_items():
    trace = _trace.get()
    return list(trace['work_items']) if trace else []


def workflow_scope(workflow, operation, *, artifact=False, source_first=False):
    """Write a unique sidecar; observation failure never retries a transaction."""
    def decorate(function):
        from inspect import signature
        call_signature = signature(function)
        @wraps(function)
        def observed(*args, **kwargs):
            arguments = call_signature.bind(*args, **kwargs).arguments
            first = next(iter(arguments.values()))
            parent = _trace.get()
            activity = _run_begin('tool', workflow+'.'+operation,
                                  workflow+'.'+operation) if parent is None else None
            trace = {'start':time.perf_counter(),'stages':[],'depth':0,'call_counts':Counter(),'work_items':[],'operation_id':uuid.uuid4().hex,
                     'activity_span_id':activity[1] if activity else parent.get('activity_span_id') if parent else None}
            token = _trace.set(trace); status = 'failed'
            from dwg_semantic.core.pure_preparation import preparation_scope, preparation_report
            scope_job = arguments.get('destination') or arguments.get('job') or first
            preparation = preparation_scope(str(Path(scope_job).resolve()))
            preparation.__enter__()
            try:
                result = function(*args, **kwargs)
                status = result.get('status','completed') if isinstance(result,dict) else 'completed'
                return result
            finally:
                pure_report = preparation_report()
                preparation.__exit__(None, None, None)
                _trace.reset(token)
                if parent is not None:
                    parent['call_counts'].update(trace['call_counts'])
                    parent['work_items'].extend(trace['work_items'])
                total = time.perf_counter()-trace['start']
                _run_end(activity, status, {'stages': trace['stages'], 'command_function_seconds': total})
                report = {'schema':'dwg-workflow-performance-v1','operation_id':trace['operation_id'],
                    'parent_operation_id':parent['operation_id'] if parent else None,
                    'workflow':workflow,'operation':operation,'status':status,
                    'completed_utc':datetime.now(timezone.utc).isoformat(),
                    'measurement_scope':'command_function_only_not_end_to_end_or_LLM_time',
                    'total_seconds':total,'stages':trace['stages'],'stage_counts':dict(sorted(trace['call_counts'].items())),
                    'component_calculation_counts':dict(sorted(Counter(
                        item['stage'] for item in trace['work_items']).items())),
                    'pure_preparation':pure_report,
                    'unattributed_seconds':max(0,total-sum(s['duration_seconds'] for s in trace['stages'] if s['depth']==0))}
                if (len(trace['work_items']) <= _MAX_DEFAULT_WORK_DETAILS
                        or os.environ.get('DWG_SKP_DETAILED_PERF') == '1'):
                    report['component_calculations'] = trace['work_items']
                first = Path(first).resolve()
                if source_first:first = Path(arguments['job']).resolve()
                if workflow == 'initial' and operation in ('revise','revise_source'):
                    first = Path(arguments['destination']).resolve()
                if workflow == 'initial':
                    directory = first/'performance'
                else:
                    target = arguments.get('receipt_path') if artifact else arguments.get('output')
                    directory = (Path(target).resolve().parent if target else first.parent)/'performance'
                try:
                    if directory.parent.is_dir() and (status != 'failed' or trace['stages']):
                        directory.mkdir(exist_ok=True)
                        with (directory/(report['operation_id']+'.json')).open('x',encoding='utf-8') as f:
                            json.dump(report,f,ensure_ascii=False,indent=2,allow_nan=False)
                except OSError as error:
                    # A native write may already have committed. Report only;
                    # never turn telemetry persistence into an apply retry.
                    import sys
                    try:sys.stderr.write('Workflow measurement not persisted: '+str(error)+'\n')
                    except OSError:pass
        return observed
    return decorate
