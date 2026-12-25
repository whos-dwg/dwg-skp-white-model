"""Observe an immutable unfamiliar-source run; unexpected failures end it.

No modeling or interpretation is performed here. Runtime files are checked
before/after commands. Original events, outputs and failed work remain intact.
"""
import argparse
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


def read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    pending=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with pending.open('xb')as stream:
        stream.write((json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))
        stream.flush();os.fsync(stream.fileno())
    # A killed observer cannot truncate the last published state. Failed
    # temporary publications remain as evidence; this is never a command retry.
    os.replace(pending,path)
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def now():return datetime.now(timezone.utc).isoformat()


def state_elapsed(state):
    monitor=sys.modules.get('dwg_semantic.run_monitor')
    if monitor and state.get('started_clock') and hasattr(monitor,'clock_stamp'):
        timing=monitor.elapsed(state['started_clock'],state.get('ended_clock') or monitor.clock_stamp())
        state.update(elapsed_seconds=timing['seconds'],elapsed_measurement=timing)
        if state.get('ended_clock'):state['finished_utc']=state['ended_clock']['utc']
    else:state.update(elapsed_seconds=None,elapsed_measurement={'basis':'unknown_legacy_clock'})


def verify_kit(kit,expected):
    manifest=kit/'manifest.json'
    if sha(manifest)!=expected:raise ValueError('Frozen manifest changed')
    data=read(manifest)
    if not isinstance(data,dict) or not isinstance(data.get('files'),dict) or not data['files']:
        raise ValueError('Invalid frozen manifest files')
    for name,digest in data['files'].items():
        path=(kit/name).resolve()
        if not path.is_relative_to(kit)or not path.is_file()or sha(path)!=digest:
            raise ValueError('Frozen artifact changed: '+name)
    return data


def guard_failure(work,case,manifest_sha256,error):
    """Record a pre-command failure without importing an unverified runtime.

    Only this run's known activity may be closed. A pending command from a
    terminated observer stays incomplete for independent external accounting.
    This emergency report deliberately does not invent category totals.
    """
    state_path=work/'source-run.json'
    if not state_path.is_file():return
    try:
        state=read(state_path)
        if (state.get('status')!='active' or state.get('case')!=case or
                state.get('kit_manifest_sha256')!=manifest_sha256):return
        events=work/'events'
        rows=[read(path)for path in events.glob('*.json')]
        ends={r.get('span_id')for r in rows if r.get('kind')=='end'}
        identity=state.get('activity_span')
        if identity and not state.get('pending_command'):
            starts=[r for r in rows if r.get('kind')=='begin'and r.get('span_id')==identity]
            if len(starts)==1 and identity not in ends:
                event={'schema':'dwg-run-event-v1','event_id':uuid.uuid4().hex,'utc':now(),
                    'kind':'end','span_id':identity,'status':'failed',
                    'details':{'closure_basis':'observed_precommand_guard_failure'},
                    'monotonic_seconds':time.monotonic(),'host':os.environ.get('COMPUTERNAME','')}
                write(events/(event['event_id']+'.json'),event)
                rows.append(event);ends.add(identity)
            if identity in ends:state['activity_span']=None
        incomplete=[r for r in rows if r.get('kind')=='begin'and r.get('span_id')not in ends]
        report={'schema':'frozen-observer-emergency-summary-v1','summary_available':False,
            'reason':'frozen_runtime_not_imported_after_guard_failure',
            'frozen_guard_error':str(error),'observed_utc':now(),
            'incomplete_spans':incomplete,'category_totals':None,
            'pending_command':state.get('pending_command')}
        write(work/'monitor-summary.json',report)
        state.update(status='failed',finished_utc=now(),failure={'frozen_guard_error':str(error),
            'summary_available':False,'pending_command_preserved':bool(state.get('pending_command'))})
        state.update(elapsed_seconds=None,elapsed_measurement={'basis':'unknown_unverified_runtime_guard'})
        write(state_path,state)
    except (OSError,ValueError,KeyError,TypeError,AttributeError)as cleanup_error:
        print('Guard failure record incomplete: '+str(cleanup_error),file=sys.stderr)


def stop_child(process):
    """Bounded cleanup of this observer's direct child; never relaunch it."""
    if process is None:return None,None
    try:
        if process.poll()is None:
            process.terminate()
            try:process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill();process.wait(timeout=3)
        return process.returncode,None
    except (OSError,subprocess.TimeoutExpired)as error:
        return None,str(error)


def run_command(args,kit,work,state,begin,end,summary,close_activity):
    command=args.command[1:]if args.command[:1]==['--']else args.command
    if not command:raise ValueError('Missing executable command')
    identity=uuid.uuid4().hex;start=now();tick=time.perf_counter()
    from dwg_semantic.run_monitor import count_attempt,finish_run
    span=begin(work/'events',case=args.case,category='tool',label=args.phase,
        operation='cli.'+args.phase,operator='tool',reason=args.reason,
        run_id=state.get('run_id'),parent_span_id=state.get('activity_span'))['span_id']
    folder=work/'commands'
    stdout,stderr=folder/(identity+'.stdout.txt'),folder/(identity+'.stderr.txt')
    row={'id':identity,'phase':args.phase,'command':command,'started_utc':start,
        'finished_utc':None,'wall_seconds':None,'exit_code':None,'status':'starting',
        'reason':args.reason,'frozen_guard_error':None,'stdout':str(stdout),'stderr':str(stderr),
        'execution_span_id':span,'observer_pid':os.getpid(),'child_pid':None}
    env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1','PYTHONUTF8':'1','PYTHONUNBUFFERED':'1',
        'DWG_SKP_MONITOR_DIR':str(work/'events'),'DWG_SKP_MONITOR_CASE':args.case,
        'DWG_SKP_AUTHORITY_DIR':str(work/'local-authority'),
        'PYTHONPATH':str(kit/'skills/dwg-layered-skp/scripts/runtime'),
        'DWG_SKP_MONITOR_RUN_ID':state.get('run_id',''),
        'DWG_SKP_MONITOR_VERSION':state.get('version',''),
        'DWG_SKP_MONITOR_PARENT_SPAN':span,'DWG_SKP_MONITOR_EXECUTION_ID':identity}
    process=None;interruption=None;execution_error=None;cleanup_error=None
    exit_code=None;observer_exit=2;launch_failed=False;launch_attempted=False
    cleanup_errors=[]
    try:
        count_attempt(work/'events',state['run_id'],operation=args.operation or args.phase,
            attempt_kind=args.attempt_kind,execution_id=identity,parent_id=state['run_id'],reason=args.reason)
        row.update(run_id=state['run_id'],version=state['version'],operation=args.operation or args.phase,
            attempt_kind=args.attempt_kind,parent_id=state['run_id'])
        folder.mkdir(exist_ok=True)
        state['pending_command']=dict(row)
        # Intent and stdout/stderr paths survive an observer hard termination.
        write(folder/(identity+'.started.json'),row)
        write(work/'source-run.json',state)
        with stdout.open('wb')as out,stderr.open('wb')as err:
            launch_attempted=True
            process=subprocess.Popen(command,cwd=work,env=env,stdout=out,stderr=err)
            row.update(child_pid=process.pid,status='running')
            write(folder/(identity+'.process.json'),row)
            state['pending_command']=dict(row);write(work/'source-run.json',state)
            while True:
                try:
                    exit_code=process.wait(timeout=.1)
                    break
                except subprocess.TimeoutExpired:pass
    except KeyboardInterrupt as error:
        interruption={'type':type(error).__name__,'message':str(error),'observed_utc':now()}
        observer_exit=130
        exit_code,cleanup_error=stop_child(process)
    except Exception as error:
        execution_error={'type':type(error).__name__,'message':str(error),'observed_utc':now()}
        launch_failed=launch_attempted and process is None and isinstance(error,OSError)
        exit_code,cleanup_error=stop_child(process)
        if launch_failed:
            exit_code=126
            try:
                with stderr.open('ab')as stream:stream.write(str(error).encode('utf-8',errors='backslashreplace'))
            except OSError as append_error:
                cleanup_errors.append({'stage':'launch_stderr','message':str(append_error)})
    def output_text(path):
        try:return path.read_text(encoding='utf-8',errors='replace')if path.is_file()else''
        except OSError as error:
            cleanup_errors.append({'stage':'read_output','path':str(path),'message':str(error)})
            return ''
    output,errors=output_text(stdout),output_text(stderr)
    expected_block=False
    try:expected_block=args.allow_blocked and read_json_text(output).get('status')=='blocked'
    except (ValueError,AttributeError):pass
    guard_error=None
    try:verify_kit(kit,args.manifest_sha256)
    except (OSError,ValueError)as error:guard_error=str(error)
    status='completed'if exit_code==0 else'expected_missing_decisions'if expected_block else'failed'
    if interruption or execution_error or guard_error or cleanup_error or cleanup_errors:status='failed'
    child_unobserved=process is not None and exit_code is None
    row.update(status=status,exit_code=exit_code,finished_utc=None if child_unobserved else now(),
        observer_finished_utc=now(),wall_seconds=time.perf_counter()-tick,
        exit_code_origin='observer_launch_failure_convention'if launch_failed else'child_wait'if exit_code is not None else'unknown',
        frozen_guard_error=guard_error,interruption=interruption,execution_error=execution_error,
        child_cleanup_error=cleanup_error,cleanup_errors=cleanup_errors,
        observer_exit_code=observer_exit if interruption else 2 if status=='failed'else 0,
        measurement_scope='observed_window_not_child_exit'if child_unobserved else'command_observed_window')
    def mark_failed():
        row['status']='failed'
        if not interruption:row['observer_exit_code']=2
    if not child_unobserved:
        try:end(work/'events',span,status=status,details={'command_wall_seconds':row['wall_seconds']})
        except (OSError,ValueError)as error:
            cleanup_errors.append({'stage':'execution_end','message':str(error)});mark_failed()
    failure_cleanup_attempted=False
    def close_failed():
        nonlocal failure_cleanup_attempted
        if failure_cleanup_attempted:return
        failure_cleanup_attempted=True
        try:close_activity(state,'failed')
        except (OSError,ValueError)as error:
            cleanup_errors.append({'stage':'activity_end','message':str(error)})
        try:state['ended_clock']=finish_run(work/'events',state['run_id'],status='failed',reason='observer command failed')
        except (OSError,ValueError)as error:
            cleanup_errors.append({'stage':'run_end','message':str(error)})
        try:write(work/'monitor-summary.json',summary(work/'events'))
        except (OSError,ValueError)as error:
            cleanup_errors.append({'stage':'monitor_summary','message':str(error)})
    if row['status']=='failed':close_failed()
    try:write(folder/(identity+'.json'),row)
    except OSError as error:
        row['receipt_persistence_error']=str(error);mark_failed();close_failed()
        fallback=work/'observer-failures'/(identity+'.json')
        row['fallback_receipt']=str(fallback)
        try:write(fallback,row)
        except OSError as fallback_error:
            cleanup_errors.append({'stage':'fallback_receipt','message':str(fallback_error)})
    state['commands'].append(row)
    state['pending_command']=dict(row)if child_unobserved else None
    if row['status']=='failed':
        state.update(status='failed',finished_utc=now(),failure=row)
        state_elapsed(state)
    try:write(work/'source-run.json',state)
    except OSError as error:
        cleanup_errors.append({'stage':'final_state','message':str(error)});mark_failed()
        try:write(work/'observer-failures'/(identity+'.state.json'),row)
        except OSError:pass
        print('Observer state publication failed; preserve checkpoints and do not retry: '+str(error),file=sys.stderr)
    print(output if len(output)<24000 else json.dumps({'stdout_file':row['stdout'],'tail':output[-4000:]},ensure_ascii=False))
    if errors:print(errors[-5000:],file=sys.stderr)
    return row['observer_exit_code']


def main(argv=None):
    # The observer itself must use the same portable UTF-8 protocol as its
    # child CLI, including when the host's default console is cp950.
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):
            stream.reconfigure(encoding='utf-8',errors='backslashreplace')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--kit',type=Path,required=True)
    p.add_argument('--manifest-sha256',required=True)
    p.add_argument('--workspace',type=Path,required=True)
    p.add_argument('--case',required=True)
    p.add_argument('--version-id',help='Candidate identity; defaults to manifest SHA')
    sub=p.add_subparsers(dest='action',required=True)
    i=sub.add_parser('init');i.add_argument('--test-kind',default='development_regression',
        choices=['development_regression','partial_test','fixed_performance','full_modeling','unfamiliar_initial'])
    a=sub.add_parser('activity');a.add_argument('category',choices=['manual','checking','user_wait','other',
        'agent_processing','tool','answer_wait','program_wait','unattributed']);a.add_argument('label')
    s=sub.add_parser('source');s.add_argument('path',type=Path)
    v=sub.add_parser('visual');v.add_argument('--job',type=Path,required=True);v.add_argument('--skp',type=Path,required=True)
    v.add_argument('--reviewer',required=True)
    r=sub.add_parser('run');r.add_argument('--phase',required=True);r.add_argument('--reason',default='')
    r.add_argument('--allow-blocked',action='store_true');r.add_argument('--attempt-kind',choices=['formal_command','auxiliary'],default='formal_command')
    r.add_argument('--operation');r.add_argument('command',nargs=argparse.REMAINDER)
    f=sub.add_parser('finish');f.add_argument('--status',choices=['complete','failed','stopped','partial','development_complete'],required=True)
    f.add_argument('--reason',default='');f.add_argument('--job',type=Path);f.add_argument('--skp',type=Path)
    f.add_argument('--visual-checked',action='store_true')
    f.add_argument('--visual-event-id',help='Immutable actual image review event; a boolean flag is insufficient')
    sub.add_parser('summary')
    args=p.parse_args(argv)
    kit,work=args.kit.resolve(),args.workspace.resolve()
    try:
        verify_kit(kit,args.manifest_sha256)
    except (OSError,ValueError)as error:
        guard_failure(work,args.case,args.manifest_sha256,error)
        raise
    sys.path.insert(0,str(kit/'skills/dwg-layered-skp/scripts/runtime'))
    from dwg_semantic.run_monitor import (begin,end,summarize as summary,start_run,bind_source,
        visual_check,finish_run,validate_completion,events as read_events)
    work.mkdir(parents=True,exist_ok=True);events=work/'events';state_file=work/'source-run.json'
    def close_activity(state,status='completed'):
        if state.get('activity_span'):
            end(events,state['activity_span'],status=status)
            state['activity_span']=None
    if args.action=='init':
        if state_file.exists():raise ValueError('Source run already exists; use a new run')
        t0=start_run(events,case=args.case,version=args.version_id or args.manifest_sha256,test_kind=args.test_kind)
        state={'schema':'frozen-source-run-v2','case':args.case,'status':'active','started_utc':t0['utc'],
            'run_id':t0['run_id'],'version':t0['version'],'test_kind':t0['test_kind'],'started_clock':t0,
            'T0_event_id':t0['event_id'],'source_sha256':None,'source_status':'pending','T1_full_modeling':False,
            'kit_manifest_sha256':args.manifest_sha256,'actual_human_active_seconds':None,
            'commands':[],'activity_span':None,'pending_command':None}
        state['activity_span']=begin(events,case=args.case,category='unattributed',label='independent actor dispatch',
            operator='agent',run_id=state['run_id'])['span_id']
        write(state_file,state);print(json.dumps(state,ensure_ascii=False));return 0
    state=read(state_file)
    if state['case']!=args.case or state['kit_manifest_sha256']!=args.manifest_sha256:raise ValueError('Run identity mismatch')
    if args.version_id and args.version_id!=state.get('version'):raise ValueError('Run version identity mismatch')
    if args.action=='summary':
        print(json.dumps({'state':state,'monitor':summary(events)},ensure_ascii=False));return 0
    if state['status']!='active':raise ValueError('This run has ended; no further source commands are allowed')
    recorded={row['id']for row in state['commands']}
    orphan_intents=[path for path in (work/'commands').glob('*.started.json')
        if path.name.removesuffix('.started.json')not in recorded]
    if state.get('pending_command')or orphan_intents:
        raise ValueError('Run has an unfinished command; preserve it for external reconciliation, do not retry')
    source_events=read_events(events)
    bound_access={row['access_event_id']for row in source_events if row.get('kind')=='source_bound'}
    if any(row.get('kind')=='source_access_begin'and row['event_id']not in bound_access for row in source_events):
        raise ValueError('Run has an unfinished source access; preserve it, do not retry')
    if args.action=='activity':
        close_activity(state)
        state['activity_span']=begin(events,case=args.case,category=args.category,label=args.label,operator='agent',run_id=state.get('run_id'))['span_id']
        write(state_file,state);print(json.dumps({'activity':args.category,'span':state['activity_span']}));return 0
    if args.action=='source':
        try:binding=bind_source(events,state['run_id'],args.path)
        except (OSError,ValueError)as error:
            failure={'type':type(error).__name__,'message':str(error),'stage':'source_binding','observed_utc':now(),
                'cleanup_errors':[]}
            try:close_activity(state,'failed')
            except (OSError,ValueError)as cleanup:failure['cleanup_errors'].append(str(cleanup))
            try:state['ended_clock']=finish_run(events,state['run_id'],status='failed',reason='source binding failed')
            except (OSError,ValueError)as cleanup:failure['cleanup_errors'].append(str(cleanup))
            state.update(status='failed',finished_utc=now(),failure=failure)
            state_elapsed(state)
            write(state_file,state)
            write(work/'monitor-summary.json',summary(events))
            print(json.dumps({'status':'failed','failure':failure},ensure_ascii=False),file=sys.stderr)
            return 2
        state.update(source_sha256=binding['source_sha256'],source_status='bound',source_binding_event_id=binding['event_id'])
        write(state_file,state);print(json.dumps(binding,ensure_ascii=False));return 0
    if args.action=='visual':
        result=visual_check(events,state['run_id'],job=args.job,skp=args.skp,reviewer=args.reviewer)
        print(json.dumps(result,ensure_ascii=False));return 0
    if args.action=='run':
        return run_command(args,kit,work,state,begin,end,summary,close_activity)
    if args.status=='complete':
        if not args.visual_event_id:raise ValueError('Completion requires immutable image review event; --visual-checked alone is insufficient')
        state['delivery']=validate_completion(events,state['started_clock'],job=args.job,skp=args.skp,visual_event_id=args.visual_event_id)
    close_activity(state,args.status)
    result=finish_run(events,state['run_id'],status=args.status,job=args.job,skp=args.skp,
        visual_event_id=args.visual_event_id,reason=args.reason)
    state['T1_full_modeling']=result['T1_full_modeling']
    state['ended_clock']=result
    state.update(status=args.status,finished_utc=now(),finish_reason=args.reason)
    state_elapsed(state)
    write(state_file,state);write(work/'monitor-summary.json',summary(events))
    print(json.dumps(state,ensure_ascii=False));return 0


def read_json_text(text):return json.loads(text)


if __name__=='__main__':raise SystemExit(main())
