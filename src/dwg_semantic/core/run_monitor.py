"""Immutable timing, explicit activity coverage and typed attempts; never model authority."""
import hashlib
import json
import math
import os
import platform
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ACTIVITIES = ('agent_processing', 'tool', 'checking', 'answer_wait', 'program_wait', 'unattributed')
ALIASES = {'manual':'agent_processing', 'execution':'tool', 'user_wait':'answer_wait', 'other':'unattributed'}
CATEGORIES = tuple(dict.fromkeys((*ACTIVITIES, *ALIASES)))
PRIORITY = ('tool', 'checking', 'agent_processing', 'program_wait', 'answer_wait', 'unattributed')
ATTEMPT_KINDS = ('formal_command', 'auxiliary')
SCOPES = ('environment_preparation', 'source_run', 'report_preparation')
TEST_KINDS = ('development_regression', 'partial_test', 'fixed_performance', 'full_modeling', 'unfamiliar_initial')
_PROCESS = uuid.uuid4().hex


def _now():
    return datetime.now(timezone.utc).isoformat()


def _clock_domain():
    """Compare system monotonic ticks only with a matching machine/boot ID."""
    try:
        if os.name == 'nt':
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                    r'SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters') as key:
                boot = str(winreg.QueryValueEx(key, 'BootId')[0])
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography',
                                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                machine = winreg.QueryValueEx(key, 'MachineGuid')[0]
        else:
            boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            machine = platform.node()
        return hashlib.sha256((str(machine)+':'+boot).encode()).hexdigest(), 'boot_monotonic'
    except (OSError, ValueError, ImportError):
        # Never derive boot identity from UTC. Unsupported hosts keep cross-process time unknown.
        return _PROCESS, 'process_monotonic_only'


def clock_stamp():
    domain, quality = _clock_domain()
    return {'utc':_now(), 'monotonic_seconds':time.monotonic(), 'clock_domain':domain,
            'clock_quality':quality, 'host':platform.node(), 'pid':os.getpid(), 'process_instance':_PROCESS}


def elapsed(start, stop):
    if not start.get('clock_domain') or start.get('clock_domain') != stop.get('clock_domain'):
        return {'seconds':None, 'basis':'unknown_clock_domain', 'wall_clock_shift':None}
    a,b = start['monotonic_seconds'],stop['monotonic_seconds']
    if not all(math.isfinite(v) for v in (a,b)) or b < a:
        return {'seconds':None, 'basis':'invalid_monotonic', 'wall_clock_shift':None}
    wall = (datetime.fromisoformat(stop['utc'])-datetime.fromisoformat(start['utc'])).total_seconds()
    return {'seconds':b-a, 'basis':start['clock_quality'], 'wall_clock_shift':abs(wall-(b-a)) > 1}


def record(directory, event):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    row = {'schema':'dwg-run-event-v2', 'event_id':uuid.uuid4().hex, **clock_stamp(), **event}
    with (directory/(row['event_id']+'.json')).open('x',encoding='utf-8',newline='\n') as stream:
        json.dump(row,stream,ensure_ascii=False,allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    return row


def events(directory):
    return sorted((json.loads(p.read_text(encoding='utf-8')) for p in Path(directory).glob('*.json')),
                  key=lambda r:(r['utc'],r['event_id']))


def _run(directory, run_id, *, active=True):
    rows = events(directory)
    starts = [r for r in rows if r.get('kind')=='run_start' and r['run_id']==run_id]
    if len(starts)!=1:
        raise ValueError('Run requires exactly one T0')
    if active and any(r.get('kind')=='run_finish' and r['run_id']==run_id for r in rows):
        raise ValueError('Run has ended')
    return starts[0]


def start_run(directory, *, case, version, test_kind, run_id=None, parent_run_id=None):
    if not case or not version or test_kind not in TEST_KINDS:
        raise ValueError('Run requires case, version and explicit test kind')
    run_id = run_id or uuid.uuid4().hex
    if any(r.get('run_id')==run_id for r in events(directory)):
        raise ValueError('Run ID already exists')
    parent = _run(directory,parent_run_id,active=False) if parent_run_id else None
    if parent and parent['case']!=case:
        raise ValueError('Parent test belongs to another case')
    return record(directory,{'kind':'run_start','run_id':run_id,'case':case,'version':version,
        'test_kind':test_kind,'attempt':parent['attempt']+1 if parent else 1,'parent_run_id':parent_run_id,
        'parent_version':parent['version'] if parent else None,'version_retest':bool(parent and parent['version']!=version),
        'source_sha256':None,'source_status':'pending',
        'T0_definition':'before_first_source_open_copy_hash_extract_including_coordinator'})


def bind_source(directory, run_id, source):
    start = _run(directory,run_id)
    rows=events(directory)
    bound_access={r['access_event_id'] for r in rows if r.get('kind')=='source_bound' and r['run_id']==run_id}
    if any(r.get('kind')=='source_access_begin' and r['run_id']==run_id and r['event_id'] not in bound_access for r in rows):
        raise ValueError('Run has unfinished source access; preserve it, do not retry')
    if any(r.get('kind')=='source_bound' and r['run_id']==run_id for r in rows):
        raise ValueError('Source already bound')
    access = record(directory,{'kind':'source_access_begin','run_id':run_id,'case':start['case'],
        'version':start['version'],'T0_event_id':start['event_id'],'path':str(Path(source).absolute())})
    if elapsed(start,access)['seconds'] is None:
        raise ValueError('Cannot prove source access follows T0 in this clock domain')
    digest = hashlib.sha256(Path(source).read_bytes()).hexdigest()
    return record(directory,{'kind':'source_bound','run_id':run_id,'case':start['case'],'version':start['version'],
        'T0_event_id':start['event_id'],'access_event_id':access['event_id'],'source_sha256':digest,'path':access['path']})


def begin(directory, *, case, category, label, operator='agent', operation=None,
          reason=None, input_digest=None, run_id=None, parent_span_id=None, scope='source_run'):
    if category not in CATEGORIES or operator not in {'agent','user','tool'}:
        raise ValueError('Unknown activity category or operator')
    if not case or not label or scope not in SCOPES:
        raise ValueError('Activities require case and label')
    run_id = run_id or os.environ.get('DWG_SKP_MONITOR_RUN_ID')
    if run_id and _run(directory,run_id,active=scope=='source_run')['case']!=case:
        raise ValueError('Activity case differs from run')
    parent_span_id = parent_span_id or os.environ.get('DWG_SKP_MONITOR_PARENT_SPAN')
    if parent_span_id:
        parents = [r for r in events(directory) if r.get('kind')=='begin' and r['span_id']==parent_span_id]
        if (len(parents)!=1 or parents[0]['case']!=case or parents[0].get('run_id')!=run_id or
                parents[0].get('scope','source_run')!=scope or
                any(r.get('kind')=='end' and r.get('span_id')==parent_span_id for r in events(directory))):
            raise ValueError('Activity parent identity mismatch')
    return record(directory,{'kind':'begin','span_id':uuid.uuid4().hex,'case':case,'run_id':run_id,
        'category':category,'activity_category':ALIASES.get(category,category),'label':label,'operator':operator,
        'parent_span_id':parent_span_id,'scope':scope,'counting_role':'activity_only','operation':operation,
        'reason':reason,'input_digest':input_digest})


def end(directory, span_id, *, status='completed', details=None):
    rows = events(directory)
    starts = [r for r in rows if r.get('kind')=='begin' and r.get('span_id')==span_id]
    if len(starts)!=1 or any(r.get('kind')=='end' and r.get('span_id')==span_id for r in rows):
        raise ValueError('Span does not have one open start')
    return record(directory,{'kind':'end','span_id':span_id,'status':status,'details':details})


def count_attempt(directory, run_id, *, operation, attempt_kind, execution_id, parent_id=None, reason=None):
    start = _run(directory,run_id)
    if attempt_kind not in ATTEMPT_KINDS or not operation or not execution_id:
        raise ValueError('Attempt requires typed kind, operation and execution ID')
    rows = events(directory)
    if any(r.get('kind')=='attempt' and r['execution_id']==execution_id for r in rows):
        raise ValueError('Execution already counted; wrappers and internal steps are activities')
    parent_id=parent_id or run_id
    if parent_id!=run_id:
        parents=[r for r in rows if r.get('kind')=='attempt' and r['execution_id']==parent_id]
        if len(parents)!=1 or any(parents[0][key]!=start[key] for key in ('run_id','case','version')):
            raise ValueError('Attempt parent must belong to this run, case and version')
    group = [r for r in rows if r.get('kind')=='attempt' and
             (r['case'],r['version'],r['operation'],r['attempt_kind'])==
             (start['case'],start['version'],operation,attempt_kind)]
    return record(directory,{'kind':'attempt','run_id':run_id,'case':start['case'],'version':start['version'],
        'test_attempt':start['attempt'],'operation':operation,'attempt_kind':attempt_kind,'attempt':len(group)+1,
        'execution_id':execution_id,'parent_id':parent_id,'reason':reason})


def visual_check(directory, run_id, *, job, skp, reviewer):
    """Operator attests actual review of these images; this function does not view them."""
    start = _run(directory,run_id)
    if not reviewer.strip():
        raise ValueError('Image review requires named reviewer')
    job,skp = Path(job).resolve(),Path(skp).resolve()
    qa_path = job/'delivery_qa.json'
    qa = json.loads(qa_path.read_text(encoding='utf-8'))
    previews = qa['qa'].get('previews',[])
    if not previews:
        raise ValueError('Reopened model image evidence missing')
    images = []
    for p in previews:
        image = Path(p['path']).resolve()
        if p.get('source')!='reopened_skp' or not image.is_relative_to(Path(directory).resolve().parent):
            raise ValueError('Images must come from this reopened delivery')
        images.append({'path':str(image),'sha256':hashlib.sha256(image.read_bytes()).hexdigest(),'view':p['view']})
    return record(directory,{'kind':'visual_check','run_id':run_id,'case':start['case'],'version':start['version'],
        'reviewer':reviewer,'actual_images_reviewed':True,'skp':str(skp),
        'skp_sha256':hashlib.sha256(skp.read_bytes()).hexdigest(),'qa_path':str(qa_path),
        'qa_sha256':hashlib.sha256(qa_path.read_bytes()).hexdigest(),'images':images})


def validate_completion(directory, start, *, job, skp, visual_event_id):
    if start['test_kind'] not in {'full_modeling','unfamiliar_initial'}:
        raise ValueError('Development/partial tests cannot claim full modeling T1')
    state_path=Path(directory).resolve().parent/'source-run.json'
    if state_path.is_file():
        state=json.loads(state_path.read_text(encoding='utf-8'))
        recorded={r['id'] for r in state.get('commands',[])}
        orphan=[p for p in (state_path.parent/'commands').glob('*.started.json') if p.name.removesuffix('.started.json') not in recorded]
        if (state.get('run_id')!=start['run_id'] or state.get('status')!='active' or
                state.get('pending_command') or orphan):
            raise ValueError('Observer ended or has pending/orphan command evidence')
    rows = events(directory)
    sources = [r for r in rows if r.get('kind')=='source_bound' and r['run_id']==start['run_id']]
    if len(sources)!=1:
        raise ValueError('Full completion requires source identity acquired after T0')
    if not job or not skp or not visual_event_id:
        raise ValueError('Full completion requires job, SKP and image review evidence')
    job,skp = Path(job).resolve(),Path(skp).resolve()
    work = Path(directory).resolve().parent
    if not job.is_relative_to(work) or not skp.is_relative_to(work):
        raise ValueError('Historical/foreign delivery is not accepted')
    def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
    if digest(Path(sources[0]['path'])) != sources[0]['source_sha256']:
        raise ValueError('Bound source changed after acquisition')
    qa_path = job/'delivery_qa.json'
    qa = json.loads(qa_path.read_text(encoding='utf-8'))
    approval = json.loads((job/'approval.json').read_text(encoding='utf-8'))
    native = qa['qa']
    document = json.loads((job/'document.json').read_text(encoding='utf-8'))
    if (document['intake']['source_sha256'] != sources[0]['source_sha256'] or
            'document.json' not in approval['input_hashes']):
        raise ValueError('Model source differs from the post-T0 source binding')
    if (qa.get('schema')!='dwg-skp-delivery-v2' or native.get('schema')!='dwg-skp-qa-v2' or
            qa['status']!='pass' or not native['all_pass'] or not native.get('checks') or
            not all(r['pass'] for r in native['checks']) or qa.get('source_freshness_issues') or
            digest(skp)!=qa['output_sha256'] or Path(qa['output']).resolve()!=skp or
            qa['review_sha256']!=approval['review_sha256'] or not approval.get('confirmation','').strip() or
            qa['approval_sha256']!=digest(job/'approval.json')):
        raise ValueError('Actual saved model QA/approval is incomplete or changed')
    for name,value in approval['input_hashes'].items():
        if Path(name).name!=name or digest(job/name)!=value:
            raise ValueError('Approved input changed: '+name)
    stages = native.get('native_lifecycle',[])
    required = ['saved','released_written_model','reopened','reopen_qa_completed','released_reopened_model','published']
    if ([r['stage'] for r in stages]!=required or native.get('monitor_run_id')!=start['run_id'] or
            native.get('monitor_version')!=start['version']):
        raise ValueError('Native save/release/reopen QA lifecycle evidence missing')
    chain = [start,*stages]
    if any(elapsed(a,b)['seconds'] is None for a,b in zip(chain,chain[1:])):
        raise ValueError('Native lifecycle clock/order is not verifiable')
    visual = [r for r in rows if r['event_id']==visual_event_id and r.get('kind')=='visual_check']
    if (len(visual)!=1 or visual[0]['run_id']!=start['run_id'] or
            visual[0]['skp_sha256']!=qa['output_sha256'] or visual[0]['qa_sha256']!=digest(qa_path) or
            elapsed(stages[-1],visual[0])['seconds'] is None):
        raise ValueError('Current image review evidence missing or stale')
    expected = {str(Path(p['path']).resolve()) for p in native.get('previews',[]) if p.get('source')=='reopened_skp'}
    if not expected or expected!={p['path'] for p in visual[0]['images']}:
        raise ValueError('Required reopened images were not all reviewed')
    if any(digest(Path(p['path']))!=p['sha256'] for p in visual[0]['images']):
        raise ValueError('Reviewed image changed')
    return {'job':str(job),'skp':str(skp),'sha256':qa['output_sha256'],
            'qa_sha256':digest(qa_path),'visual_event_id':visual_event_id}


def finish_run(directory, run_id, *, status, job=None, skp=None, visual_event_id=None, reason=None):
    start = _run(directory,run_id)
    if status not in {'complete','failed','stopped','partial','development_complete'}:
        raise ValueError('Explicit completion type required')
    delivery = validate_completion(directory,start,job=job,skp=skp,visual_event_id=visual_event_id) if status=='complete' else None
    if status=='complete':
        report=summarize(directory)
        if (any(r.get('run_id')==run_id and r.get('scope','source_run')=='source_run' for r in report['incomplete_spans']) or
                report['runs'][run_id]['invalid_or_foreign_clock_span_ids']):
            raise ValueError('Unclosed or unverifiable activities prevent full completion')
    stamp=clock_stamp()
    if status=='complete' and elapsed(start,stamp)['seconds'] is None:
        raise ValueError('Full completion requires a comparable monotonic clock')
    stop = record(directory,{'kind':'run_finish','run_id':run_id,'case':start['case'],'version':start['version'],
        'status':status,'T1_full_modeling':status=='complete','reason':reason,'delivery':delivery,**stamp})
    return {**stop,'elapsed':elapsed(start,stop)}


def _interval(start, stop):
    if start.get('clock_domain') or stop.get('clock_domain'):
        timing = elapsed(start,stop)
        return None if timing['seconds'] is None else (start['monotonic_seconds'],stop['monotonic_seconds'],timing)
    a,b = (datetime.fromisoformat(r['utc']).timestamp() for r in (start,stop))
    if b<a or not all(math.isfinite(v) for v in (a,b)):
        return None
    return a,b,{'seconds':b-a,'basis':'legacy_UTC_unverified','wall_clock_shift':None}


def _coverage(local, incomplete, window):
    totals = {k:0.0 for k in ACTIVITIES}
    if window is None:
        return {'activity_seconds':totals,'classified_seconds':None,'unattributed_seconds':None,
                'unknown_unclosed_seconds':None,'observed_elapsed_seconds':None}
    lo,hi = window
    cuts = sorted({lo,hi,*[max(lo,min(hi,r[k])) for r in local for k in ('_start','_end')],
                   *[max(lo,min(hi,r['monotonic_seconds'])) for r in incomplete if r.get('monotonic_seconds') is not None]})
    unknown = 0.0
    for a,b in zip(cuts,cuts[1:]):
        active = {r['activity_category'] for r in local if r['_start']<=a and r['_end']>=b}
        if active and active!={'unattributed'}:
            totals[next(k for k in PRIORITY if k in active)] += b-a
        elif any(r.get('monotonic_seconds',math.inf)<=a for r in incomplete):
            unknown += b-a
        else:
            totals['unattributed'] += b-a
    return {'activity_seconds':totals,'classified_seconds':sum(v for k,v in totals.items() if k!='unattributed'),
            'unattributed_seconds':totals['unattributed'],'unknown_unclosed_seconds':unknown,
            'observed_elapsed_seconds':hi-lo}


def summarize(directory):
    rows = events(directory)
    starts = {r['span_id']:r for r in rows if r.get('kind')=='begin'}
    stops = defaultdict(list)
    for r in rows:
        if r.get('kind')=='end': stops[r['span_id']].append(r)
    spans,incomplete,invalid = [],[],[]
    for identity,start in starts.items():
        if not stops[identity]:
            incomplete.append(start)
            continue
        interval = _interval(start,stops[identity][0])
        if len(stops[identity])!=1 or interval is None:
            invalid.append(identity)
            continue
        a,b,timing = interval
        spans.append({**start,'activity_category':start.get('activity_category',ALIASES.get(start['category'],start['category'])),
            'end_utc':stops[identity][0]['utc'],'status':stops[identity][0]['status'],'seconds':b-a,
            '_start':a,'_end':b,'timing':timing,'details':stops[identity][0].get('details')})
    runs = {}
    for start in [r for r in rows if r.get('kind')=='run_start']:
        ends = [r for r in rows if r.get('kind')=='run_finish' and r['run_id']==start['run_id']]
        interval = _interval(start,ends[0]) if len(ends)==1 else None
        local = [r for r in spans if r.get('run_id')==start['run_id'] and r.get('clock_domain')==start['clock_domain'] and r.get('scope','source_run')=='source_run']
        opened = [r for r in incomplete if r.get('run_id')==start['run_id'] and r.get('clock_domain')==start['clock_domain'] and r.get('scope','source_run')=='source_run']
        runs[start['run_id']] = {'case':start['case'],'version':start['version'],'test_kind':start['test_kind'],
            'status':ends[0]['status'] if len(ends)==1 else 'unfinished','T0':start,'finish_event':ends[0] if len(ends)==1 else None,
            'T1_full_modeling':bool(len(ends)==1 and ends[0]['T1_full_modeling']),
            'timing':interval[2] if interval else {'seconds':None,'basis':'unknown_or_unfinished'},
            **_coverage(local,opened,interval[:2] if interval else None),
            'unclosed_span_ids':[r['span_id'] for r in incomplete if r.get('run_id')==start['run_id'] and r.get('scope','source_run')=='source_run'],
            'unquantified_clock_unclosed_span_ids':[r['span_id'] for r in incomplete if r.get('run_id')==start['run_id'] and r.get('scope','source_run')=='source_run' and r not in opened],
            'invalid_or_foreign_clock_span_ids':[r['span_id'] for r in spans if r.get('run_id')==start['run_id'] and r.get('scope','source_run')=='source_run' and r not in local]+[i for i in invalid if starts[i].get('run_id')==start['run_id'] and starts[i].get('scope','source_run')=='source_run']}
    cases = {}
    for case in sorted({r['case'] for r in starts.values()}|{r['case'] for r in rows if r.get('kind')=='run_start'}):
        local = [r for r in spans if r['case']==case]
        domains = {r.get('clock_domain','legacy_UTC') for r in local}
        window = (min(r['_start'] for r in local),max(r['_end'] for r in local)) if local and len(domains)==1 else None
        coverage = _coverage(local,[],window)
        totals = coverage['activity_seconds']
        legacy = {'manual':totals['agent_processing'],'execution':totals['tool'],'checking':totals['checking'],
                  'user_wait':totals['answer_wait'],'other':totals['unattributed']+totals['program_wait']}
        checking = [r for r in local if r['activity_category']=='checking']
        cuts = sorted({r[k] for r in checking for k in ('_start','_end')})
        inclusive = sum(b-a for a,b in zip(cuts,cuts[1:]) if any(r['_start']<=a and r['_end']>=b for r in checking)) if len(domains)<=1 else None
        legacy_attempts = Counter(r['operation'] for r in starts.values() if r['case']==case and r.get('operation'))
        typed = {}
        for kind in ATTEMPT_KINDS:
            groups = Counter((r['version'],r['operation']) for r in rows if r.get('kind')=='attempt' and r['case']==case and r['attempt_kind']==kind)
            typed[kind] = {'attempts':sum(groups.values()),'reruns':sum(max(0,n-1) for n in groups.values()),
                'groups':[{'version':v,'operation':o,'attempts':n,'reruns':max(0,n-1)} for (v,o),n in sorted(groups.items())]}
        typed['version_retest'] = {'count':sum(r.get('kind')=='run_start' and r['case']==case and r.get('version_retest',False) for r in rows)}
        cases[case] = {**coverage,'exclusive_seconds':legacy,'checking_inclusive_seconds':inclusive,
            'attempts_by_operation':dict(legacy_attempts),'reruns_by_operation':{k:max(0,v-1) for k,v in legacy_attempts.items()},
            'legacy_operation_counters':'v1 compatibility only; not formal/auxiliary/version rerun counts',
            'attempt_counts':typed,'operation_statuses':dict(Counter(r['status'] for r in local if r.get('operation'))),
            'manual_definition':'explicit observed activity only; never residual or pure LLM time',
            'run_ids':[k for k,v in runs.items() if v['case']==case],
            'coverage_scope':'legacy span envelope; use runs[run_id] for T0-to-finish accounting'}
    separate=[]
    for scope in ('environment_preparation','report_preparation'):
        for case,domain in sorted({(r['case'],r.get('clock_domain','legacy_UTC')) for r in spans if r.get('scope')==scope}):
            scoped=[r for r in spans if r.get('scope')==scope and r['case']==case and r.get('clock_domain','legacy_UTC')==domain]
            cuts=sorted({r[k] for r in scoped for k in ('_start','_end')})
            separate.append({'scope':scope,'case':case,'clock_domain':domain,
                'seconds':sum(b-a for a,b in zip(cuts,cuts[1:]) if any(r['_start']<=a and r['_end']>=b for r in scoped)),
                'span_ids':[r['span_id'] for r in scoped],'included_in_source_run_wall_time':False})
    return {'schema':'dwg-run-summary-v2','runs':runs,'cases':cases,'separate_scopes':separate,
        'spans':[{k:v for k,v in r.items() if k not in {'_start','_end'}} for r in spans],
        'incomplete_spans':incomplete,'invalid_spans':invalid,'orphan_end_spans':sorted(set(stops)-set(starts)),
        'category_aliases':ALIASES,'exclusive_priority':PRIORITY,
        'pure_LLM_time_measured':False,'unobserved_human_labor_measured':False}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action',required=True)
    b = sub.add_parser('begin'); b.add_argument('directory',type=Path)
    for name in ('case','category','label'): b.add_argument('--'+name,required=True)
    b.add_argument('--operator',default='agent')
    b.add_argument('--scope',choices=SCOPES,default='source_run')
    for name in ('operation','reason','run-id','parent-span-id'): b.add_argument('--'+name)
    e = sub.add_parser('end'); e.add_argument('directory',type=Path); e.add_argument('span_id'); e.add_argument('--status',default='completed')
    s = sub.add_parser('summary'); s.add_argument('directory',type=Path)
    s = sub.add_parser('start'); s.add_argument('directory',type=Path)
    for name in ('case','version','test-kind'): s.add_argument('--'+name,required=True)
    s.add_argument('--run-id'); s.add_argument('--parent-run-id')
    s = sub.add_parser('source'); s.add_argument('directory',type=Path); s.add_argument('run_id'); s.add_argument('source',type=Path)
    s = sub.add_parser('attempt'); s.add_argument('directory',type=Path); s.add_argument('run_id')
    for name in ('operation','attempt-kind','execution-id'): s.add_argument('--'+name,required=True)
    s.add_argument('--parent-id'); s.add_argument('--reason')
    s = sub.add_parser('visual'); s.add_argument('directory',type=Path); s.add_argument('run_id')
    for name in ('job','skp','reviewer'): s.add_argument('--'+name,required=True)
    s = sub.add_parser('finish'); s.add_argument('directory',type=Path); s.add_argument('run_id'); s.add_argument('--status',required=True)
    for name in ('job','skp','visual-event-id','reason'): s.add_argument('--'+name)
    args = vars(parser.parse_args(argv)); action = args.pop('action'); directory = args.pop('directory')
    fn = {'begin':begin,'end':end,'summary':summarize,'start':start_run,'source':bind_source,'attempt':count_attempt,'visual':visual_check,'finish':finish_run}[action]
    if action in {'end','source','attempt','visual','finish'}:
        identity = args.pop('span_id' if action=='end' else 'run_id')
        result = fn(directory,identity,**args)
    else:
        result = fn(directory,**args)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
