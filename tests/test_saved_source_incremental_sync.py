"""Saved DWG diff routing and the SketchUp Ruby transaction contract."""
from copy import deepcopy
from datetime import datetime, timezone
import json

import pytest

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.live_plan_contract import pack_live_repair_plan, unwrap_live_repair_plan
from dwg_semantic.core.primitives import digest_file
from dwg_semantic.core.workflow_io import _source_freshness, _write
from dwg_semantic.intake.cad_model import validate_current_model
from dwg_semantic.sync.model_sync import build_model_sync_plan
from dwg_semantic.workflow.sync_cli import main
from test_local_snapshot import run_local
from test_model_sync import case, native, poly
from test_model_sync_ruby import observation
from test_route_preflight import approve, bind_intent, evidence, health
from test_ruby_bridge_contracts import INSTALL


FINGERPRINT = '4e3e47c1-18f5-4fce-aa3c-7d0abfbb8ec6'
INITIAL_VERSION = '1f7d971e-1b7f-4022-8096-d9e0962b70ab'
SAVED_VERSION = '6411dc55-777f-4496-92a9-a5bea9da535c'


def saved_case(tmp_path, *, unchanged=False, legacy=False):
    c = case(tmp_path)
    layers = [{'name': 'A-WALL', 'handle': '1'}, {'name': 'A-COLUMN', 'handle': '2'}]
    c['doc']['layers'] = c['raw']['layers'] = layers
    if not legacy:
        c['doc']['intake'].update(fingerprint_guid=FINGERPRINT, version_guid=INITIAL_VERSION)
    c['live']['root']['source_manifest'] = deepcopy(c['doc']['intake'])
    rows = deepcopy(c['raw']['entities'])
    if not unchanged:
        rows[0] = poly('W1', 0, 2500)
        rows[1] = poly('W2', 10000, 2400)
    c['source'].write_bytes(b'synthetic DWG after Ctrl+S')
    saved = native(c, rows)
    saved.update(source_disk_sha256=digest_file(c['source']), selection_count=1)
    saved['document'].update(fingerprint_guid=FINGERPRINT, version_guid=SAVED_VERSION)
    saved['native_extract']['database'].update(fingerprint_guid=FINGERPRINT, version_guid=SAVED_VERSION)
    return c, saved


def test_ctrl_s_auto_upgrades_picked_wall_and_selection_mode_blocks(tmp_path, monkeypatch, capsys):
    c, saved = saved_case(tmp_path)
    job = tmp_path / 'job'
    job.mkdir()
    _write(job / 'document.json', c['doc'])
    _write(job / 'rules.json', {})
    _write(job / 'decisions.json', {'source_sha256': c['doc']['intake']['source_sha256'], 'layer_mapping': {}})
    _write(job / 'model.plan.json', {'groups': []})
    approve(job)
    now = datetime.now(timezone.utc).isoformat()
    c['state'] = bind_intent(job, c['live'])
    c['cad_context'] = {'observed_at_utc': now, 'document': {'path': str(c['source'])},
                        'context': {'active_space_code': 1, 'block_editor': False,
                                    'refedit_name': '', 'command_active': 0}}
    c['bridge_health'] = {**health(), 'saved_source_advance_version': '1.0'}
    sel = tmp_path / 'selection.json'
    _write(sel, {'success': True, 'status': 'OK', 'observed_at_utc': now,
                 'document': {'path': str(c['source'])}, 'selection_source': 'PickfirstSelectionSet',
                 'selection_count': 1, 'returned_count': 1, 'objects': [{'handle': 'W1'}], 'truncated': False})
    output = tmp_path / 'plan.json'
    calls = []

    def capture(document, path, *, allow_pickfirst):
        assert allow_pickfirst is True
        calls.append(path)
        _write(path, saved)
        return saved

    monkeypatch.setattr('dwg_semantic.intake.cad_model.capture_model', capture)
    monkeypatch.setattr('dwg_semantic.sync.bridge_operations.inspect_active_white_model', lambda **_: c['live'])
    args = ['plan', str(job), '--selection-json', str(sel), '--output', str(output), *evidence(c)]
    assert main(args + ['--mode', 'selection']) == 2
    assert '--mode auto 或 --mode model' in json.loads(capsys.readouterr().out)['next_action']
    assert not output.exists() and not calls

    assert main(args + ['--mode', 'auto', '--live-cad-geometry', '--auto-match-position']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['action'] == 'synchronize_model' and result['snapshot_mode'] == 'whole_model'
    assert result['difference_summary']['saved_source_upgraded_to_whole_model'] is True
    assert len(calls) == 1
    envelope = json.loads(output.read_bytes())
    assert set(envelope) == {'schema', 'plan_sha256', 'body_json'}
    plan = unwrap_live_repair_plan(envelope)
    assert {row['group_id'] for row in plan['targets']} == {'W1', 'W2'}
    assert plan['source']['saved_source_advance'] == {
        'schema': 'dwg-saved-source-advance-v1', 'previous_sha256': c['doc']['intake']['source_sha256'],
        'current_sha256': saved['source_disk_sha256'], 'fingerprint_guid': FINGERPRINT, 'version_guid': SAVED_VERSION,
    }
    saved['selection_count'] = 3
    saved['observed_at_utc'] = datetime.now(timezone.utc).isoformat()
    validate_current_model(plan, saved)  # Whole database scope survives Pickfirst changes.
    assert _source_freshness(c['doc'])  # Initial review/build still rejects these bytes.

    current_cad = tmp_path / 'apply-cad.json'
    current_context = tmp_path / 'apply-context.json'
    receipt = tmp_path / 'receipt.json'
    _write(current_cad, saved)
    _write(current_context, {**c['cad_context'], 'observed_at_utc': datetime.now(timezone.utc).isoformat()})

    def apply_bridge(request, *, confirmation_sha256, current_cad_model, port):
        assert request == envelope and confirmation_sha256 == plan['plan_sha256']
        assert current_cad_model == saved and port == 51236
        return {'schema': 'dwg-skp-live-repair-receipt-v1', 'status': 'applied', 'action': plan['action'],
                'verified': True, 'plan_sha256': confirmation_sha256,
                'active_source_sha256': saved['source_disk_sha256'], 'active_source_version_guid': SAVED_VERSION}

    monkeypatch.setattr('dwg_semantic.sync.bridge_operations.apply_live_repair_plan', apply_bridge)
    assert main(['apply', str(output), '--confirm-sha256', plan['plan_sha256'], '--receipt', str(receipt),
                 '--current-cad-model-json', str(current_cad), '--cad-context-json', str(current_context)]) == 0
    assert json.loads(capsys.readouterr().out)['active_source_sha256'] == saved['source_disk_sha256']
    assert _source_freshness(c['doc'])


@pytest.fixture
def ruby(monkeypatch):
    if not list(INSTALL.glob('*ruby*.dll')):
        pytest.skip('Installed SketchUp 2025 Ruby unavailable')
    monkeypatch.setenv('DWG_AUDIT_RUBY_HOME', str(INSTALL))


def ruby_plan(tmp_path, c, saved):
    from shapely.geometry import Polygon
    from dwg_semantic.sync.live_repair import _mesh

    for row in c['live']['entities']:
        row['mesh'] = _mesh(Polygon(row['footprint']['outer']), row['base_z_mm'], row['height_mm'])
    before = run_local(tmp_path, c['live'], None, mode='global')
    assert before['accepted'], before
    return build_model_sync_plan(c['doc'], saved, before['inspection'])


@pytest.mark.integration
@pytest.mark.sketchup_ruby
@pytest.mark.parametrize('unchanged', [False, True])
def test_ruby_advances_in_transaction_and_undo_replans(tmp_path, ruby, unchanged):
    c, saved = saved_case(tmp_path, unchanged=unchanged)
    initial = c['doc']['intake']['source_sha256']
    c['live']['root'].update(active_source_sha256=initial, active_source_version_guid=INITIAL_VERSION)
    plan = ruby_plan(tmp_path, c, saved)
    assert plan['status'] == 'ready_to_apply'
    assert bool(plan['create']) == (not unchanged)
    result = run_local(tmp_path, c['live'], None, plan=plan, current_cad_model=observation(plan), simulate_undo=True)
    assert result['accepted'], result
    assert result['operations'] == ['start', 'commit']
    for observed in (result['receipt'], result['root_context_after'], result['committed_root_attrs']):
        assert observed['active_source_sha256'] == saved['source_disk_sha256']
        assert observed['active_source_version_guid'] == SAVED_VERSION
    journal = json.loads(result['committed_root_attrs']['live_repair_journal'])
    assert journal[-1]['source']['saved_source_advance'] == plan['source']['saved_source_advance']

    after_undo = result['after_undo']
    assert after_undo['root']['active_source_sha256'] == initial
    assert after_undo['root']['active_source_version_guid'] == INITIAL_VERSION
    assert {row['group_id'] for row in after_undo['entities']} == {'W1', 'W2', 'C1'}
    replay = build_model_sync_plan(c['doc'], saved, after_undo)
    assert replay['source']['saved_source_advance'] == plan['source']['saved_source_advance']
    assert replay['targets'] == plan['targets']


@pytest.mark.integration
@pytest.mark.sketchup_ruby
@pytest.mark.parametrize('drift', ['disk', 'undo_baseline', 'xref'])
def test_ruby_rechecks_source_at_apply(tmp_path, ruby, drift):
    c, saved = saved_case(tmp_path)
    if drift == 'xref':
        ref = tmp_path / 'referenced.dwg'
        ref.write_bytes(b'old XREF')
        c['doc']['intake']['dependencies'] = [{'path': str(ref), 'sha256': digest_file(ref), 'status': 'resolved'}]
        c['live']['root']['source_manifest'] = deepcopy(c['doc']['intake'])
        saved['native_extract']['blocks'] = [{'name': 'REF', 'path': str(ref), 'is_xref': True}]
    plan = ruby_plan(tmp_path, c, saved)
    if drift == 'disk':
        c['source'].write_bytes(b'second Ctrl+S')
    elif drift == 'undo_baseline':
        c['live']['root']['active_source_sha256'] = 'e' * 64
    else:
        ref.write_bytes(b'changed XREF')
    result = run_local(tmp_path, c['live'], None, plan=plan, current_cad_model=observation(plan))
    assert not result['accepted'] and result['code'] == 'SOURCE_CHANGED', result
    assert result['operations'] == []


@pytest.mark.parametrize('problem,code', [
    ('different_fingerprint', 'fingerprint_guid_mismatch'), ('units', 'source_units_changed'),
    ('xref_changed', 'source_or_xref_changed'), ('xref_missing', 'source_or_xref_changed'),
    ('xref_added', 'xref_binding_changed'),
    ('unknown_sources', 'unsupported_saved_source_change'), ('open_wall', 'unsupported_saved_source_change'),
    ('unbound_slab', 'unsupported_saved_source_change'), ('dangling_wall_line', 'unsupported_saved_source_change'),
    ('legacy_layer', 'legacy_layer_baseline_mismatch'),
])
def test_saved_structural_changes_require_revision(tmp_path, problem, code):
    c, saved = saved_case(tmp_path, legacy=problem == 'legacy_layer')
    native_extract = saved['native_extract']
    if problem == 'different_fingerprint':
        saved['document']['fingerprint_guid'] = native_extract['database']['fingerprint_guid'] = 'different'
    elif problem == 'units':
        native_extract['database']['insunits'] = 6
    elif problem.startswith('xref_'):
        ref = tmp_path / 'test-xref.dwg'
        ref.write_bytes(b'XREF version')
        native_extract['blocks'] = [{'name': 'REF', 'path': str(ref), 'is_xref': True}]
        if problem != 'xref_added':
            c['doc']['intake']['dependencies'] = [{'path': str(ref), 'sha256': 'f' * 64, 'status': 'resolved'}]
            c['live']['root']['source_manifest'] = deepcopy(c['doc']['intake'])
            if problem == 'xref_missing':
                ref.unlink()
    elif problem == 'unknown_sources':
        native_extract['entities'] += [poly('UNKNOWN', 60000, layer='Z-MYSTERY'),
                                       {**poly('PROXY', 70000), 'type': 'ACAD_PROXY_ENTITY', 'unsupported': True}]
    elif problem == 'open_wall':
        native_extract['entities'][0] = {**poly('W1', 0), 'closed': False}
    elif problem == 'unbound_slab':
        native_extract['entities'].append(poly('ROOF', 40000, layer='S-SLAB'))
    elif problem == 'dangling_wall_line':
        native_extract['entities'] += [poly('W3', 40000), {
            'type': 'LINE', 'layer': 'A-WALL', 'handle': 'W4', 'owner_block': '*Model_Space',
            'start_world': [52000, 0, 0], 'end_world': [53000, 0, 0],
        }]
    else:
        native_extract['layers'] = [{'name': 'A-WALL', 'handle': '99'}]
    saved['entity_count'] = len(native_extract['entities'])
    with pytest.raises(WorkflowError, match='revise') as error:
        build_model_sync_plan(c['doc'], saved, c['live'])
    assert {issue['code'] for issue in error.value.issues} == {code}
    if problem == 'unknown_sources':
        assert {issue['layer'] for issue in error.value.issues} == {'Z-MYSTERY', 'A-WALL'}
        assert {issue['source_entity_ids'][0].rsplit(':', 1)[-1] for issue in error.value.issues} == {'UNKNOWN', 'PROXY'}
    elif problem in ('unbound_slab', 'dangling_wall_line'):
        issue, = error.value.issues
        handle, layer = ('ROOF', 'S-SLAB') if problem == 'unbound_slab' else ('W4', 'A-WALL')
        assert issue['source_entity_ids'][0].endswith(':' + handle) and issue['layer'] == layer


def test_legacy_job_and_aligned_root_do_not_require_new_job(tmp_path):
    c, saved = saved_case(tmp_path, legacy=True)
    plan = build_model_sync_plan(c['doc'], saved, c['live'])
    assert 'fingerprint_guid' not in plan['source']['manifest']
    assert plan['source']['saved_source_advance']['fingerprint_guid'] == FINGERPRINT
    assert unwrap_live_repair_plan(pack_live_repair_plan(plan)) == plan

    c['live']['root']['active_source_sha256'] = saved['source_disk_sha256']
    saved['selection_count'] = 0
    overlay_only = build_model_sync_plan(c['doc'], saved, c['live'])
    assert overlay_only['create'] and 'saved_source_advance' not in overlay_only['source']


def test_legacy_saved_plan_can_use_layer_evidence_when_guids_are_unavailable(tmp_path):
    c, saved = saved_case(tmp_path, legacy=True)
    c['doc']['layers'] = []
    for identity in (saved['document'], saved['native_extract']['database']):
        identity.pop('fingerprint_guid')
        identity.pop('version_guid')
    plan = build_model_sync_plan(c['doc'], saved, c['live'])
    advance = plan['source']['saved_source_advance']
    assert advance['fingerprint_guid'] is None and advance['version_guid'] is None


@pytest.mark.parametrize('with_guids', [True, False])
def test_initial_extraction_preserves_native_guids_in_model_manifest(tmp_path, monkeypatch, with_guids):
    from dwg_semantic.geometry.geometry import prepare_model
    from dwg_semantic.intake.intake import extract_document

    source = tmp_path / 'initial.dwg'
    source.write_bytes(b'synthetic input')
    raw = {'database': {'filename': str(source), 'insunits': 4}, 'entities': [poly('W1', 0)]}
    guids = {'fingerprint_guid': FINGERPRINT, 'version_guid': INITIAL_VERSION} if with_guids else {}
    raw['database'].update(guids)
    monkeypatch.setattr('dwg_semantic.intake.intake._autocad_extract', lambda *_: (raw, 'synthetic'))
    document = extract_document(source, output_dir=tmp_path / 'job')
    payload = prepare_model(document, {}, {'layer_mapping': {'A-WALL': {
        'category': 'architectural_wall', 'height_mm': 3000, 'footprint_confirmed': True}}})
    assert payload['groups'] and not payload['blockers']
    for manifest in (document['intake'], payload['source_manifest']):
        assert {key: manifest[key] for key in ('fingerprint_guid', 'version_guid') if key in manifest} == guids
