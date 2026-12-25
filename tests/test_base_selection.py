"""L2 case selection through both shipped commands; no native files or apps."""
import json
import os
import subprocess
import sys

import pytest

from dwg_semantic.base_selection import select_base, source_version
from dwg_semantic.job_context import digest
from dwg_semantic.workflow_io import _write, _read, digest_file


def approved_job(root, source, name, *, correction=False, intent='retained-material'):
    job = root / name
    job.mkdir()
    intake = {'source_path': str(source), 'source_sha256': digest_file(source),
              'units': 'mm', 'input_units': 'mm', 'scale_to_mm': 1, 'dependencies': []}
    decisions = {'source_sha256': intake['source_sha256'], 'intent': intent,
                 'object_overrides': {'case-correction': {'category': 'column'}} if correction else {}}
    files = {'document.json': {'intake': intake, 'entities': []}, 'rules.json': {}, 'classification.json': {},
             'decisions.json': decisions, 'model.plan.json': {'case_correction_retained': correction},
             'source-composites.json': {'components': ['corrected-material'] if correction else []}}
    for name, value in files.items():
        _write(job / name, value)
    review = {'schema': 'dwg-skp-review-v2', 'status': 'ready_for_confirmation', 'blockers': [],
              'runtime_sha256': 'isolated-synthetic-runtime',
              'input_hashes': {name: digest_file(job / name) for name in files}}
    review['review_sha256'] = digest(review)
    _write(job / 'review.json', review)
    _write(job / 'approval.json', {'schema': 'dwg-skp-approval-v2',
        'confirmation': 'Synthetic approval, not an actual user instruction',
        **{key: review[key] for key in ('review_sha256', 'runtime_sha256', 'input_hashes')}})
    output = job / 'synthetic-artifact.bin'
    output.write_bytes(b'Not a native model; isolated recorded-QA binding fixture')
    _write(job / 'delivery_qa.json', {'schema': 'dwg-skp-delivery-v2', 'status': 'pass',
        'source_freshness_issues': [], 'review_sha256': review['review_sha256'],
        'approval_sha256': digest_file(job / 'approval.json'), 'output': str(output),
        'output_sha256': digest_file(output), 'qa': {'all_pass': True}})
    return job


def binding(job, *, scheme='same-scheme', intent='retained-material', state='current'):
    return {'id': job.name, 'job': job.name, 'scheme': scheme, 'intent': intent, 'state': state,
            'reason': 'Explicit isolated case adoption; not inferred from mtime or counts',
            'source_version_sha256': source_version(_read(job / 'document.json')['intake']),
            'review_sha256': _read(job / 'review.json')['review_sha256'],
            'approval_sha256': digest_file(job / 'approval.json'),
            'accepted_corrections': ['case-correction'] if _read(job / 'model.plan.json')['case_correction_retained'] else [],
            'limitations': ['Recorded synthetic QA only']}


@pytest.fixture
def case(tmp_path):
    source = tmp_path / 'source.dwg'
    source.write_bytes(b'Isolated bytes, not a DWG')
    old = approved_job(tmp_path, source, 'older-version')
    adopted = approved_job(tmp_path, source, 'adopted-version', correction=True)
    rows = [binding(old, state='superseded'), binding(adopted)]
    rows[0]['superseded_by'] = adopted.name
    pointer = tmp_path / 'current-bases.json'
    _write(pointer, {'schema': 'dwg-current-bases-v1', 'bindings': rows})
    return source, pointer, old, adopted


def launch(packaged_skills, which, case, *args):
    source, pointer, _, _ = case
    script = packaged_skills / ('dwg-layered-skp/scripts/dwg_to_skp.py' if which == 'initial'
                     else 'dwg-skp-sync/scripts/dwg_skp_sync.py')
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1'}
    env.pop('PYTHONPATH', None)
    env.pop('DWG_SKP_DEPENDENCIES', None)
    process = subprocess.run([sys.executable, str(script), 'select-base', str(source),
                              '--current', str(pointer), *args], cwd=source.parent,
                             capture_output=True, text=True, encoding='utf-8', env=env, timeout=30)
    return process, json.loads(process.stdout or process.stderr)


@pytest.mark.parametrize('which', ['initial', 'sync'])
def test_shipped_entry_selects_adopted_corrections_even_when_old_mtime_is_newer(packaged_skills, case, which):
    source, pointer, old, adopted = case
    os.utime(old / 'approval.json', (2000000000, 2000000000))
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in source.parent.rglob('*') if p.is_file()}
    process, result = launch(packaged_skills, which, case, '--summary')
    assert process.returncode == 0, process.stderr
    assert result['selected']['id'] == adopted.name
    assert result['reuse_level'] == 'delivered_artifact'
    assert result['selected']['accepted_corrections'] == ['case-correction']
    assert 'source-composites.json' in result['selected']['reuse_inputs']
    assert result['candidates'][0]['reasons'] == ['explicitly_superseded']
    assert not result['applications_contacted'] and not result['model_modified']
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in source.parent.rglob('*') if p.is_file()}


@pytest.mark.parametrize('which', ['initial', 'sync'])
@pytest.mark.parametrize('mutation', ['changed_source', 'changed_reference', 'changed_approval', 'changed_correction'])
def test_formal_entry_rejects_drift_without_historical_fallback(packaged_skills, case, which, mutation):
    source, pointer, _, adopted = case
    if mutation == 'changed_source':
        source.write_bytes(b'Different source')
    elif mutation == 'changed_reference':
        # A source-bound reference version changed; do not rebuild from old intent.
        doc = _read(adopted / 'document.json')
        doc['intake']['dependencies'] = [{'path': str(source.parent / 'missing.dwg'),
                                         'sha256': 'missing-version', 'status': 'loaded'}]
        _write(adopted / 'document.json', doc)
    elif mutation == 'changed_approval':
        approval = _read(adopted / 'approval.json')
        approval['confirmation'] = 'Other scope'
        _write(adopted / 'approval.json', approval)
    else:
        _write(adopted / 'source-composites.json', {'components': []})
    process, result = launch(packaged_skills, which, case)
    assert process.returncode == 2
    assert result['status'] == 'blocked' and result['selected'] is None
    assert result['reuse_level'] == 'none'


def test_reference_freshness_is_checked_even_when_source_hash_and_approval_still_match(case):
    source, pointer, _, adopted = case
    # Recreate a valid approved job with a reference, then mutate only that file.
    reference = source.parent / 'reference.dwg'
    reference.write_bytes(b'reference v1')
    doc = _read(adopted / 'document.json')
    doc['intake']['dependencies'] = [{'path': str(reference), 'sha256': digest_file(reference), 'status': 'loaded'}]
    _write(adopted / 'document.json', doc)
    review = _read(adopted / 'review.json')
    review['input_hashes']['document.json'] = digest_file(adopted / 'document.json')
    review.pop('review_sha256')
    review['review_sha256'] = digest(review)
    _write(adopted / 'review.json', review)
    approval = _read(adopted / 'approval.json')
    approval.update({k: review[k] for k in ('input_hashes', 'review_sha256')})
    _write(adopted / 'approval.json', approval)
    _write(pointer, {'schema': 'dwg-current-bases-v1', 'bindings': [binding(adopted)]})
    reference.write_bytes(b'reference v2')
    result = select_base(source, current=pointer)
    assert result['status'] == 'blocked'
    assert result['candidates'][0]['reasons'] == ['source_or_reference_version_mismatch']


@pytest.mark.parametrize('which', ['initial', 'sync'])
def test_same_source_different_intent_requires_specific_choice(packaged_skills, case, which):
    source, pointer, _, adopted = case
    other = approved_job(source.parent, source, 'other-branch', intent='other-intent')
    _write(pointer, {'schema': 'dwg-current-bases-v1', 'bindings':
                    [binding(adopted), binding(other, intent='other-intent')]})
    process, result = launch(packaged_skills, which, case)
    assert process.returncode == 2 and result['conflict'] == 'multiple_applicable_branches'
    process, result = launch(packaged_skills, which, case, '--intent', 'retained-material')
    assert process.returncode == 0 and result['selected']['id'] == adopted.name
    assert result['candidates'][1]['reasons'] == ['scheme_or_intent_mismatch']


def test_foreign_source_and_scheme_do_not_supply_case_dimensions(case):
    source, pointer, old, adopted = case
    other_source = source.parent / 'other.dwg'
    other_source.write_bytes(b'other source')
    other = approved_job(source.parent, other_source, 'foreign-source')
    _write(pointer, {'schema': 'dwg-current-bases-v1', 'bindings': [binding(other)]})
    result = select_base(source, current=pointer)
    assert result['status'] == 'new_case' and result['selected'] is None
    assert 'source_mismatch' in result['candidates'][0]['reasons']
    result = select_base(source, current=pointer, scheme='another-scheme')
    assert result['status'] == 'new_case' and result['next_action'] == 'inspect'


@pytest.mark.parametrize('task,level,action', [('rebuild', 'recipe', 'revise_then_review'),
    ('reinterpret', 'parsed_source', 'review_source_roles')])
def test_explicit_new_work_never_returns_old_finished_model_as_the_result(case, task, level, action):
    source, pointer, _, adopted = case
    result = select_base(source, current=pointer, task=task)
    assert result['reuse_level'] == level and result['next_action'] == action
    assert not result['previous_approval_transferred'] and not result['approval_granted']


def test_no_current_is_a_valid_new_case_not_fabricated_adoption(case):
    source, pointer, _, _ = case
    pointer.unlink()
    result = select_base(source)
    assert result['status'] == 'new_case' and result['selected'] is None
    assert result['next_action'] == 'inspect'


@pytest.mark.parametrize('which', ['initial', 'sync'])
def test_live_open_binding_beats_newer_current_but_does_not_authorize_apply(packaged_skills, case, which):
    source, pointer, old, adopted = case
    from dwg_semantic.job_context import load_job_context
    loaded = load_job_context(old)
    snapshot = source.parent / 'existing-native-observation.json'
    _write(snapshot, {'root': {'source_manifest': loaded['document']['intake'], 'decision_context': {
        'source_sha256': loaded['document']['intake']['source_sha256'],
        'decisions_sha256': loaded['view']['decisions_sha256'],
        'rules_sha256': loaded['view']['rules_sha256'], 'profile': loaded['profile']}}})
    process, result = launch(packaged_skills, which, case, '--task', 'live-sync', '--live-snapshot', str(snapshot))
    assert process.returncode == 0, process.stderr
    assert result['selected']['id'] == old.name
    assert result['reuse_level'] == 'live_bound_intent'
    assert result['next_action'] == 'fresh_native_plan_against_open_model'
    assert not result['model_modified'] and not result['approval_granted']
    process, result = launch(packaged_skills, which, case, '--task', 'live-sync')
    assert process.returncode == 2 and result['selected'] is None


def test_invalid_current_does_not_promote_superseded_version(case):
    source, pointer, old, adopted = case
    rows = _read(pointer)
    rows['bindings'][1]['job'] = 'nonexistent-current'
    _write(pointer, rows)
    result = select_base(source, current=pointer)
    assert result['status'] == 'blocked' and result['selected'] is None
    rows['bindings'] = rows['bindings'][:1]
    _write(pointer, rows)
    assert select_base(source, current=pointer)['status'] == 'blocked'


def test_missing_or_changed_delivered_file_is_explicitly_recipe_only(case):
    source, pointer, _, adopted = case
    (adopted / 'synthetic-artifact.bin').write_bytes(b'changed after QA')
    result = select_base(source, current=pointer)
    assert result['reuse_level'] == 'recipe'
    assert result['selected']['limitations'][-1] == 'delivery_qa_or_output_not_bound'


@pytest.mark.parametrize('which', ['initial', 'sync'])
def test_existing_diagnose_supplies_source_version_and_exact_approval_for_pointer(packaged_skills, case, which):
    source, pointer, _, adopted = case
    script = packaged_skills / ('dwg-layered-skp/scripts/dwg_to_skp.py' if which == 'initial'
                     else 'dwg-skp-sync/scripts/dwg_skp_sync.py')
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1'}
    env.pop('PYTHONPATH', None)
    env.pop('DWG_SKP_DEPENDENCIES', None)
    process = subprocess.run([sys.executable, str(script), 'diagnose', str(adopted)],
                             cwd=source.parent, env=env, capture_output=True,
                             text=True, encoding='utf-8', timeout=30)
    assert process.returncode == 0, process.stderr
    context = json.loads(process.stdout)['context']
    row = _read(pointer)['bindings'][1]
    assert context['source_version_sha256'] == row['source_version_sha256']
    assert context['review_sha256'] == row['review_sha256']
    assert context['file_hashes']['approval.json'] == row['approval_sha256']
