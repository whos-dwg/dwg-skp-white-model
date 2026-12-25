"""Select explicitly adopted case versions without extracting or changing a model.

The small case pointer is a discovery aid, not approval. Existing job contracts
remain authoritative for decisions, recipes, review and delivered-file QA.
"""
from __future__ import annotations

from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as digest
from dwg_semantic.core.workflow_io import _read, _source_freshness
from dwg_semantic.recognition.job_context import load_job_context, source_version
from dwg_semantic.recognition.job_snapshot import JobSnapshot

POINTER_SCHEMA = 'dwg-current-bases-v1'
RESULT_SCHEMA = 'dwg-base-selection-v1'
TASKS = ('continue', 'rebuild', 'reinterpret', 'live-sync')


def _pointer(path):
    if not path.is_file():
        return []
    value = _read(path)
    rows = value.get('bindings') if isinstance(value, dict) else None
    if not isinstance(value, dict) or value.get('schema') != POINTER_SCHEMA or not isinstance(rows, list):
        raise WorkflowError('現行基底指標格式不符；需 dwg-current-bases-v1 bindings。')
    seen = set()
    for row in rows:
        required = ('id', 'job', 'scheme', 'intent', 'source_version_sha256',
                    'review_sha256', 'approval_sha256', 'reason')
        if (not isinstance(row, dict) or
                any(not isinstance(row.get(k), str) or not row[k].strip() for k in required) or
                row.get('state') not in ('current', 'superseded') or row['id'] in seen):
            raise WorkflowError('現行基底指標缺欄位、重複 ID 或 state 不符；請修正明示指標，不掃描歷史猜測。')
        for key in ('accepted_corrections', 'limitations'):
            if not isinstance(row.get(key, []), list) or any(not isinstance(v, str) for v in row.get(key, [])):
                raise WorkflowError('基底指標的 ' + key + ' 必須是文字清單。')
        seen.add(row['id'])
    return rows


def _delivery(job, loaded, snapshot):
    """Reuse recorded QA only for its exact approval and unchanged output bytes."""
    path = job / 'delivery_qa.json'
    snapshot.track(['delivery_qa.json'])
    if not path.is_file():
        return None, 'delivery_qa_absent'
    qa = snapshot.read(path)
    output = Path(qa.get('output') or '')
    if (qa.get('schema') != 'dwg-skp-delivery-v2' or qa.get('status') != 'pass' or
            qa.get('source_freshness_issues') or qa.get('qa', {}).get('all_pass') is not True or
            qa.get('review_sha256') != loaded['approval'].get('review_sha256') or
            qa.get('approval_sha256') != snapshot.hashes['approval.json'] or
            not output.is_file() or digest_file(output) != qa.get('output_sha256')):
        return None, 'delivery_qa_or_output_not_bound'
    return {'path': str(output.resolve()), 'sha256': qa['output_sha256'],
            'qa': str(path), 'verification': 'recorded_native_qa_and_current_file_hash'}, None


def _matches_live(loaded, snapshot):
    root = snapshot.get('root', {})
    applied = root.get('decision_context')
    if not isinstance(applied, dict):
        # Existing legacy recovery rule: only the exact payload actually applied.
        path = Path(loaded['job']) / 'model.plan.json'
        if not path.is_file() or digest(_read(path)) != root.get('payload_sha256'):
            return False
        applied = _read(path).get('decision_context')
    if not isinstance(applied, dict):
        return False
    expected = {'source_sha256': loaded['document']['intake']['source_sha256'],
                'decisions_sha256': loaded['view']['decisions_sha256'],
                'rules_sha256': loaded['view']['rules_sha256'], 'profile': loaded['profile']}
    return (all(k in applied and applied[k] == v for k, v in expected.items()) and
            source_version(root.get('source_manifest', {})) == source_version(loaded['document']['intake']))


def select_base(source, *, current=None, scheme=None, intent=None, task='continue', live_snapshot=None):
    if task not in TASKS:
        raise WorkflowError('不支援的基底任務。')
    if live_snapshot is not None and task != 'live-sync':
        raise WorkflowError('--live-snapshot 僅適用 live-sync，不將開啟模型帶入批次選版。')
    source = Path(source).resolve()
    source_hash = digest_file(source)  # Byte hashing only; no CAD extraction.
    current = Path(current).resolve() if current else source.parent / 'current-bases.json'
    pointer_before = digest_file(current) if current.is_file() else None
    rows = _pointer(current)
    live_hash = digest_file(live_snapshot) if live_snapshot and not isinstance(live_snapshot, dict) else None
    # Internal route checks can reuse the just-read native context without
    # serializing it to a temporary file. CLI continues to accept a file path.
    live = live_snapshot if isinstance(live_snapshot, dict) else _read(Path(live_snapshot)) if live_snapshot else None
    if live is not None and (not isinstance(live, dict) or not isinstance(live.get('root'), dict)):
        raise WorkflowError('live-sync 需既有原生 snapshot 的 root 綁定；不得以 job 路徑冒充目前模型。')
    result = {'schema': RESULT_SCHEMA, 'status': 'new_case', 'task': task,
              'source': {'path': str(source), 'sha256': source_hash}, 'current': str(current),
              'requested_scheme': scheme, 'requested_intent': intent, 'candidates': [],
              'selected': None, 'reuse_level': 'none', 'next_action': 'inspect',
              'applications_contacted': False, 'model_modified': False, 'job_inputs_modified': False,
              'approval_granted': False, 'previous_approval_transferred': False,
              'limitations': ['選版不授權新方案；配方重算／新預覽仍走既有審查與真人核定。',
                              '本次僅核檔案與既有 QA，沒有重新開啟原生模型或量測效能。']}
    candidates, applicable, superseded, guards = [], [], [], []
    for binding in rows:
        job = (current.parent / binding['job']).resolve()
        row = {k: binding[k] for k in ('id', 'state', 'scheme', 'intent', 'reason')}
        row.update(job=str(job), reasons=[], source_match=None, references_match=None,
                   scheme_match=scheme is None or scheme == binding['scheme'],
                   intent_match=intent is None or intent == binding['intent'],
                   approval_valid=False, reuse_level='none', eligible=False,
                   accepted_corrections=binding.get('accepted_corrections', []),
                   limitations=list(binding.get('limitations', [])))
        result['candidates'].append(row)
        if not row['scheme_match'] or not row['intent_match']:
            row['reasons'].append('scheme_or_intent_mismatch')
            continue
        try:
            loaded = load_job_context(job)
            snapshot = JobSnapshot(job)
            snapshot.track(loaded['view']['file_hashes'])
            if snapshot.hashes != loaded['view']['file_hashes']:
                raise WorkflowError('基底工作在選版期間已變更。')
            guards.append(snapshot)
            intake = loaded['document']['intake']
            row['source_match'] = (intake.get('source_sha256') == source_hash and
                                   Path(intake.get('source_path') or '').resolve() == source)
            row['source_version_sha256'] = source_version(intake)
            row['source_manifest'] = {k: intake.get(k) for k in
                ('source_path', 'source_sha256', 'units', 'input_units', 'scale_to_mm')}
            row['source_manifest']['dependencies'] = [{k: ref.get(k) for k in ('path', 'sha256', 'status')}
                                                       for ref in intake.get('dependencies', [])]
            # Same source path with changed bytes is drift, not a silent new case.
            same_path = Path(intake.get('source_path') or '').resolve() == source
            if binding['state'] == 'superseded' and task != 'live-sync':
                row['reasons'].append('explicitly_superseded')
                row['superseded_by'] = binding.get('superseded_by')
                if row['source_match'] or same_path:
                    superseded.append(row)
                continue
            if row['source_match'] or same_path:
                applicable.append(row)
            # Live discovery locates the immutable job attached to the open
            # root. The live plan separately validates the new saved revision.
            live_bound = task == 'live-sync' and live is not None and same_path and _matches_live(loaded, live)
            if not row['source_match'] and not live_bound:
                row['reasons'].append('source_mismatch')
                continue
            freshness = _source_freshness(loaded['document'], expected_main_sha256=source_hash if live_bound else None)
            row['references_match'] = not freshness
            row['source_freshness_issues'] = freshness
            if freshness or binding['source_version_sha256'] != row['source_version_sha256']:
                row['reasons'].append('source_or_reference_version_mismatch')
                continue
            row['reuse_level'] = 'parsed_source'
            approval = loaded['approval'] or {}
            row['approval_valid'] = bool(loaded['approved'] and
                binding['review_sha256'] == approval.get('review_sha256') and
                binding['approval_sha256'] == snapshot.hashes.get('approval.json'))
            if not row['approval_valid']:
                row['reasons'].append('current_approval_or_version_invalid')
                if task != 'reinterpret':
                    continue
            else:
                row['reuse_level'] = 'recipe'
                row['review_sha256'] = approval['review_sha256']
                row['review_runtime_sha256'] = approval.get('runtime_sha256')
                row['approval_scope'] = approval['confirmation']
                row['reuse_inputs'] = {name: {'path': str(job / name), 'sha256': sha}
                                       for name, sha in approval['input_hashes'].items()}
                delivered, issue = _delivery(job, loaded, snapshot)
                if delivered:
                    row['delivery'] = delivered
                    row['reuse_level'] = 'delivered_artifact'
                else:
                    row['limitations'].append(issue)
            if task == 'live-sync':
                row['live_binding_match'] = live_bound
                if not row['live_binding_match']:
                    row['reasons'].append('not_the_open_model_binding')
                    continue
                row['reuse_level'] = 'live_bound_intent'
            elif task == 'rebuild':
                row.pop('delivery', None)
                row['reuse_level'] = 'recipe'
                row['reasons'].append('explicit_rebuild_no_finished_model_reuse')
            elif task == 'reinterpret':
                row.pop('delivery', None)
                row.pop('reuse_inputs', None)
                row['prior_accepted_corrections'] = row.pop('accepted_corrections')
                row['reuse_level'] = 'parsed_source'
                row['reasons'].append('explicit_reinterpret_no_prior_intent_reuse')
            row['eligible'] = True
            row['reasons'].append('explicit_case_binding_matches')
            candidates.append(row)
        except (WorkflowError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            # A broken explicit current must not silently select a historical job.
            if binding['state'] == 'current' and row not in applicable:
                applicable.append(row)
            row['reasons'].append('bound_job_unavailable_or_invalid')
            row['detail'] = str(error)
    if task == 'live-sync':
        # Current registry state never overrides the model actually open.
        applicable = candidates
    if len(candidates) == 1 and (task == 'live-sync' or len(applicable) == 1):
        row = candidates[0]
        result.update(status='selected', selected=row, reuse_level=row['reuse_level'],
                      next_action={'delivered_artifact': 'use_exact_delivered_artifact',
                                   'recipe': 'revise_then_review', 'parsed_source': 'review_source_roles',
                                   'live_bound_intent': 'fresh_native_plan_against_open_model'}[row['reuse_level']])
        if task == 'live-sync':
            result['limitations'].append('snapshot 只供定位；plan/apply 仍須當次 CAD／SKP 實讀及漂移檢查，不換模。')
    elif applicable or candidates or superseded or task == 'live-sync':
        result.update(status='blocked', next_action='resolve_explicit_base_conflict',
                      conflict='multiple_applicable_branches' if len(applicable) > 1 else
                               'live_binding_required_or_unmatched' if task == 'live-sync' else
                               'explicit_current_invalid_no_historical_fallback')
    for guard in guards:
        guard.verify()
    for row in candidates:
        if _source_freshness({'intake': row['source_manifest']}, expected_main_sha256=source_hash if task == 'live-sync' else None):
            raise WorkflowError('來源或參照在基底選版期間變更，請重新查核。')
    if digest_file(source) != source_hash:
        raise WorkflowError('來源在基底選版期間變更，請重查目前來源。')
    if (digest_file(current) if current.is_file() else None) != pointer_before:
        raise WorkflowError('現行基底指標在讀取期間變更，請重查。')
    if live_snapshot and not isinstance(live_snapshot, dict) and digest_file(live_snapshot) != live_hash:
        raise WorkflowError('目前模型綁定快照在讀取期間變更，請重新取得。')
    return result


def add_parser(sub):
    parser = sub.add_parser('select-base', help='Read-only explicit current case selection before inspect or new assumptions; no app contact')
    parser.add_argument('source', type=Path, help='Actual source file; hash only, no extraction')
    parser.add_argument('--current', type=Path, help='Explicit case pointer; default source sibling current-bases.json')
    parser.add_argument('--scheme', help='Only the scheme applicable to this task')
    parser.add_argument('--intent', help='Only the intent applicable to this task')
    parser.add_argument('--task', choices=TASKS, default='continue')
    parser.add_argument('--live-snapshot', type=Path, help='Existing open-model snapshot; discovery only, never substitutes fresh plan/apply reads')
    return parser


def from_args(args):
    return select_base(args.source, current=args.current, scheme=args.scheme, intent=args.intent,
                       task=args.task, live_snapshot=args.live_snapshot)
