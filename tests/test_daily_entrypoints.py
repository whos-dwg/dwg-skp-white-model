"""G6 narrow daily commands: isolated saved data, no applications or SKP writes."""
import json
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import pytest

from dwg_semantic.workflow_io import _read, _write, digest_file
from dwg_semantic.workflow_observation import diagnose_job
from test_shared_job_workflow import fixture


def inventory(job):
    return {p.relative_to(job).as_posix(): digest_file(p) for p in job.rglob('*') if p.is_file()}


@contextmanager
def no_expensive_work():
    with ExitStack() as stack:
        spies = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            'dwg_semantic.classifier.attach_automatic_plan',
            'dwg_semantic.plan_recognition.recognize_plan',
            'dwg_semantic.base_assembly.assemble_building_base',
            'dwg_semantic.native_preflight.probe_native_geometry',
            'dwg_semantic.skp_native.Native',
            'dwg_semantic.sketchup_live._call')]
        yield spies
        assert all(spy.call_count == 0 for spy in spies)


def candidate_job(tmp_path):
    job, _, decisions, _ = fixture(tmp_path)
    _write(job / 'classification.json', {'automatic_plan': {'wall_materials': [
        {'id': 'saved:wall', 'category': 'architectural_wall', 'source_entity_ids': ['material:a'],
         'source_layers': ['供應者材料甲']}]}})
    decisions['object_overrides'] = {'saved:wall': {'category': 'reference', 'reason': 'Synthetic explicit reference'}}
    _write(job / 'decisions.json', decisions)
    return job


def test_diagnose_reads_saved_candidate_override(tmp_path):
    job = candidate_job(tmp_path)
    before = inventory(job)
    with no_expensive_work():
        result = diagnose_job(job, workflow='initial')
    assert not result['issues'], result['issues']
    assert result['status'] == 'inputs_consistent'
    assert inventory(job) == before


@pytest.mark.parametrize('entry', ['initial', 'sync'])
def test_diagnose_summary_is_readonly_and_keeps_identity(tmp_path, entry, capsys):
    from dwg_semantic.pipeline import main as initial_main
    from dwg_semantic.sync import main as sync_main
    job = candidate_job(tmp_path)
    before = inventory(job)
    with no_expensive_work():
        assert (initial_main if entry == 'initial' else sync_main)(['diagnose', str(job), '--summary']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['source']['source_sha256'] == _read(job / 'document.json')['intake']['source_sha256']
    assert result['version']['decision_state'] == 'draft'
    assert result['version']['source_version_sha256'] and result['next_action']
    assert not result['approval_granted'] and not result['job_inputs_modified']
    assert 'full_result_file' not in result and result['issue_count'] == 0
    assert inventory(job) == before


def test_diagnose_keeps_unresolved_saved_opening_role_without_height_invention(tmp_path):
    job, _, decisions, _ = fixture(tmp_path)
    decisions['layer_mapping']['供應者材料甲']['category'] = None
    _write(job / 'decisions.json', decisions)
    _write(job / 'classification.json', {'automatic_plan': {'door_assemblies': [
        {'id': 'saved:opening', 'source_entity_ids': ['material:a'], 'source_layers': ['供應者材料甲']}]}})
    before = inventory(job)
    with no_expensive_work():
        report = diagnose_job(job, workflow='sync')
    issues = report['issue_records']
    assert any(r['code'] == 'opening_source_role_unresolved' and r['candidate_id'] == 'saved:opening' for r in issues)
    assert not any(r['code'] == 'height_requires_decision' for r in issues)
    assert report['required_next_evidence'] == 'fresh_CAD_and_native_model_observation'
    assert inventory(job) == before


def private_default(tmp_path, monkeypatch):
    from dwg_semantic.validation_receipts import authority_directory
    monkeypatch.delenv('DWG_SKP_AUTHORITY_DIR', raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private-state'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'private-state'))
    return authority_directory() / 'key-v1'


def test_authority_readiness_and_explicit_prepare_never_overwrite(tmp_path, monkeypatch):
    from dwg_semantic.validation_receipts import authority_status
    key = private_default(tmp_path, monkeypatch)
    missing = authority_status()
    assert missing['authority']['code'] == 'authority_key_missing' and not key.exists()
    assert 'prepare-authority' in missing['next_action']
    ready = authority_status(prepare=True)
    assert ready['status'] == 'ready' and len(key.read_bytes()) == 32
    assert '--force-full' in ready['next_action']
    original = key.read_bytes()
    with patch('dwg_semantic.validation_receipts.os.open', side_effect=AssertionError('no second create')):
        for prepare in (False, True):
            existing = authority_status(prepare=prepare)
            assert existing['status'] == 'ready'
            assert '--force-full' not in existing['next_action']
            assert 'review-presentation' in existing['next_action']
            assert 'only if certification is missing/invalid or inputs drift' in existing['next_action']
    assert key.read_bytes() == original
    assert not ready['receipt_write_tested'] and not ready['output_write_tested']
    key.write_bytes(b'SYNTHETIC INVALID KEY')
    assert authority_status(prepare=True)['authority']['code'] == 'authority_key_invalid'
    assert key.read_bytes() == b'SYNTHETIC INVALID KEY'


@pytest.mark.parametrize('mode,code', [('relative', 'authority_location_invalid'),
    ('blocked', 'authority_key_read_unavailable'), ('denied', 'authority_key_read_unavailable')])
def test_authority_readiness_reports_unavailable_without_retry(tmp_path, monkeypatch, mode, code):
    from dwg_semantic.validation_receipts import authority_status
    key = private_default(tmp_path, monkeypatch)
    if mode == 'relative':
        monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', 'relative-state')
    elif mode == 'blocked':
        key.parent.mkdir(parents=True)
        key.mkdir()
    else:
        original = type(key).read_bytes
        def denied(path):
            if path == key:
                raise PermissionError(13, 'synthetic key read denied')
            return original(path)
        monkeypatch.setattr(type(key), 'read_bytes', denied)
    result = authority_status(prepare=True)
    assert result['status'] == 'blocked' and result['authority']['code'] == code
    assert result['next_action'] and not list(tmp_path.rglob('*.skp'))


def test_doctors_state_the_actual_validation_level(tmp_path, monkeypatch):
    from dwg_semantic.pipeline import doctor
    from dwg_semantic.sync import doctor as sync_doctor
    private_default(tmp_path, monkeypatch)
    with patch('dwg_semantic.skp_native.Native') as native, \
         patch('dwg_semantic.native_preflight.probe_native_geometry', side_effect=AssertionError('no geometry probe')):
        native.return_value.__enter__.return_value.library_path = 'synthetic-sdk.dll'
        initial = doctor()
        assert native.return_value.__enter__.call_count == native.return_value.__exit__.call_count == 1
        native.reset_mock()
        sync = sync_doctor()
        assert not native.called
    assert initial['readiness']['native'] == {'available': True,
        'validation_scope': 'SDK_load_initialize_terminate_only', 'geometry_probe_performed': False,
        'save_performed': False, 'fresh_read_performed': False}
    assert sync['readiness']['validation_scope'] == 'local_dependencies_and_declared_contracts_only'
    assert not sync['readiness']['live_capabilities_verified']
    assert initial['readiness']['authority']['authority']['code'] == 'authority_key_missing'
    assert not initial['readiness']['output_write_tested'] and initial['readiness']['modeling_ready'] is None


@pytest.mark.parametrize('mode', ['supported', 'missing', 'malformed', 'error', 'invalid', 'invalid-root'])
def test_status_context_dispatches_only_health_and_existing_identity_operation(mode):
    from dwg_semantic.sync import status_context
    methods = []
    def bridge(method, params, **connection):
        methods.append(method)
        assert params == {} and connection == {'port': 12345}
        if mode == 'error':
            raise RuntimeError('synthetic unavailable bridge')
        if method == 'health':
            return {'supported_operations': None if mode == 'malformed' else
                    ['inspect_white_model_context'] if mode != 'missing' else []}
        assert method == 'inspect_white_model_context'
        return {'status': 'ready', 'geometry_read': mode == 'invalid', 'observed_at_utc': 'synthetic',
            'model': {'guid': 'synthetic-model', 'path': 'synthetic.skp', 'modified': True},
            'root': None if mode == 'invalid-root' else {'entity_id': 'synthetic-root', 'source_manifest': {'source_sha256': 'source'},
                     'decision_context': {'decisions_sha256': 'intent'}}, 'source_leaf_edit_open': True}
    with patch('dwg_semantic.sketchup_live._call', side_effect=bridge):
        result = status_context(port=12345)
    assert not result['geometry_read'] and result['discovery_only']
    assert not result['plan_allowed'] and not result['apply_allowed'] and result['next_action']
    assert methods == (['health'] if mode in ('missing', 'malformed', 'error') else ['health', 'inspect_white_model_context'])
    if mode == 'supported':
        assert result['status'] == 'discovered' and result['model']['modified']
        assert result['root']['decision_context']['decisions_sha256'] == 'intent'
        assert result['root']['source_manifest']['source_sha256'] == 'source'
        assert result['source_leaf_edit_open'] and 'entities' not in result
    else:
        assert result['status'] in ('blocked', 'error') and result['code'].startswith('current_model_context_')


def test_status_default_remains_health_and_context_is_explicit(capsys):
    from dwg_semantic.sync import main
    with patch('dwg_semantic.sketchup_live.live_status', return_value={'status': 'ready', 'synthetic': True}), \
         patch('dwg_semantic.sketchup_live.inspect_active_white_model_context', side_effect=AssertionError('no context')):
        assert main(['status']) == 0
        assert json.loads(capsys.readouterr().out) == {'status': 'ready', 'synthetic': True}
        assert main(['status', '--context']) == 2
        assert json.loads(capsys.readouterr().out)['code'] == 'current_model_context_capability_missing'


@pytest.mark.parametrize('remove_marker', [False, True])
def test_fixed_marker_early_diagnosis_preserves_legal_control(tmp_path, remove_marker):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.modeling_standard import FIXED
    job, _, decisions, _ = fixture(tmp_path, height=None)
    _write(job / 'job.json', {'modeling_standard': FIXED})
    if not remove_marker:
        decisions['modeling_standard'] = FIXED
    _write(job / 'decisions.json', decisions)
    with no_expensive_work():
        result = review_job(job)
    codes = [row['code'] for row in result['blockers']]
    assert ('fixed_modeling_standard_cannot_be_removed_from_job' in codes) is remove_marker
    assert 'height_requires_decision' in codes and result['status'] == 'blocked'
    assert _read(job / 'decisions.json')['modeling_standard'] == FIXED
    assert result['input_hashes']['decisions.json'] == digest_file(job / 'decisions.json')
    assert 'job.json' in result['input_hashes'] and not (job / 'approval.json').exists()


def test_diagnose_summary_bounds_issue_rows_without_creating_sidecar(tmp_path):
    from dwg_semantic.command_summary import summarize
    job = candidate_job(tmp_path)
    decisions = _read(job / 'decisions.json')
    decisions['object_overrides'].update({f'unknown:{i}': {} for i in range(12)})
    _write(job / 'decisions.json', decisions)
    before = inventory(job)
    with no_expensive_work():
        result = summarize(diagnose_job(job, workflow='initial'), job)
    assert result['issue_count'] == 12 and len(result['issues_preview']) == 5 and result['issues_truncated']
    assert inventory(job) == before
