"""G2 L2 routes via real CLI and production planning; all native data synthetic."""
import copy
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

from dwg_semantic.job_context import digest, load_job_context
from dwg_semantic.workflow_io import _read, _write, digest_file
from dwg_semantic.modeling_standard import VERSION
from dwg_semantic.sync_decisions import initial_binding
from test_base_selection import approved_job, binding
from test_sync_cli import bind_case, read_plan


def now():
    return datetime.now(timezone.utc).isoformat()


def health():
    return {'protocol': 'dwg-live-repair', 'protocol_version': '2.0', 'observed_at_utc': now(),
            'fixed_modeling_standard_version': VERSION, 'partial_snapshot_version': '1.0',
            'whole_model_sync_version': '1.0', 'slab_sync_version': '1.0', 'decision_context_version': '1.0',
            'supported_operations': ['inspect_white_model_context', 'inspect_white_model_local', 'inspect_white_model_global']}


def approve(job):
    files = ('document.json', 'rules.json', 'decisions.json', 'model.plan.json')
    review = {'schema': 'dwg-skp-review-v2', 'status': 'ready_for_confirmation', 'blockers': [],
              'runtime_sha256': 'synthetic-test-only', 'input_hashes': {f: digest_file(job / f) for f in files}}
    review['review_sha256'] = digest(review)
    _write(job / 'review.json', review)
    _write(job / 'approval.json', {'schema': 'dwg-skp-approval-v2',
        'confirmation': 'Synthetic fixture, not a human approval',
        **{k: review[k] for k in ('review_sha256', 'runtime_sha256', 'input_hashes')}})


def bind_intent(job, state):
    loaded = load_job_context(job)
    state['root']['decision_context'] = {
        **initial_binding(loaded['document'], loaded['decisions']),
        'rules_sha256': loaded['view']['rules_sha256'], 'profile': loaded['profile'],
    }
    state.update(observed_at_utc=now(), source_leaf_edit_open=False)
    state['root']['locked'] = False
    state['model']['modified'] = False
    return state


def cad_context(source, selection=None):
    return {'schema': 'dwg-cad-route-context-v1', 'observed_at_utc': now(),
            'document': {'path': str(source)}, 'context': {'active_space_code': 1,
            'block_editor': False, 'refedit_name': '', 'command_active': 0},
            'placement_read': True, 'placements': [
                {'handle': obj['handle'], 'owner_block': '*Model_Space'}
                for obj in (selection or {}).get('objects', [])
            ]}


def route_inputs(source, state, selection=None):
    return {'cad_context': cad_context(source, selection), 'skp_context': copy.deepcopy(state),
            'bridge_health': health()}


@pytest.fixture
def case(tmp_path, packaged_skills):
    c = bind_case(tmp_path)
    c['packaged_skills'] = packaged_skills
    job = c['job']
    _write(job / 'decisions.json', {'source_sha256': digest_file(c['source']), 'layer_mapping': {}})
    _write(job / 'model.plan.json', {'groups': [{'category': 'architectural_wall', 'mode': 'solid_extrusion',
        'source_entity_ids': ['source::D1']}], 'case_correction_retained': False})
    approve(job)
    c['state'] = bind_intent(job, c['state'])
    c['cad_context'] = {'schema': 'dwg-cad-route-context-v1', 'observed_at_utc': now(),
        'document': {'path': str(c['source'])}, 'context': {'active_space_code': 1, 'block_editor': False,
        'refedit_name': '', 'command_active': 0}, 'placement_read': True,
        'placements': [{'handle': 'NEW20', 'owner_block': '*Model_Space'}]}
    c['bridge_health'] = health()
    return c


def evidence(c):
    args = []
    for name, key in (('cad-context', 'cad_context'), ('skp-context', 'state'), ('bridge-health', 'bridge_health')):
        path = c['source'].parent / (name + '.json')
        _write(path, c[key])
        args += ['--' + name + '-json', str(path)]
    return args


def launch(c, *, which='sync', command='preflight', extra=()):
    script = c['packaged_skills'] / ('dwg-skp-sync/scripts/dwg_skp_sync.py' if which == 'sync' else
                     'dwg-layered-skp/scripts/dwg_to_skp.py')
    env = {**os.environ, 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
    env.pop('PYTHONPATH', None)
    env.pop('DWG_SKP_DEPENDENCIES', None)
    p = subprocess.run([sys.executable, '-B', str(script), command, str(c['job']), *evidence(c), *map(str, extra)],
                       cwd=c['source'].parent, env=env, capture_output=True, encoding='utf-8', timeout=30)
    return p.returncode, json.loads(p.stdout or p.stderr)


@pytest.mark.parametrize('which', ['sync', 'initial'])
@pytest.mark.parametrize('task', ['geometry-sync', 'repair-missing'])
def test_two_shipped_routes_read_no_selection_or_plan(case, which, task):
    inputs = {p: p.read_bytes() for p in case['job'].iterdir()}
    extra = ['--task', task, '--summary'] + (['--source-entity-id', 'source::D1'] if task == 'repair-missing' else [])
    code, result = launch(case, which=which, extra=extra)
    assert code == 0 and result['plan_allowed'] and result['selection_required']
    assert result['route'] == ('live_bound_geometry' if task == 'geometry-sync' else 'live_adopted_material_repair')
    assert result['active_model']['guid'] == case['state']['model']['guid']
    assert not result['applications_contacted'] and not result['approval_granted']
    assert {p: p.read_bytes() for p in case['job'].iterdir()} == inputs


@pytest.mark.parametrize('which', ['sync', 'initial'])
def test_reference_to_solid_is_revision_before_reading_even_missing_evidence(case, which):
    case['cad_context']['context']['block_editor'] = True
    code, result = launch(case, which=which, extra=['--task', 'intent-revision'])
    assert code == 2 and result['route'] == 'revise_review_approve'
    assert not result['selection_required'] and not result['plan_allowed']


@pytest.mark.parametrize('bad', ['bedit', 'unknown_edit', 'refedit', 'paper', 'command', 'cad_document', 'stale_cad'])
def test_context_rejection_precedes_selection_file_and_heavy_plan(case, bad):
    cad = case['cad_context']
    if bad == 'bedit': cad['context']['block_editor'] = True  # ActiveSpace remains 1.
    elif bad == 'unknown_edit': del cad['context']['block_editor']
    elif bad == 'refedit': cad['context']['refedit_name'] = 'definition'
    elif bad == 'paper': cad['context']['active_space_code'] = 0
    elif bad == 'command': cad['context']['command_active'] = 1
    elif bad == 'cad_document': cad['document']['path'] = str(case['source'].with_name('other.dwg'))
    else: cad['observed_at_utc'] = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    code, result = launch(case, command='plan', extra=['--selection-json', 'does-not-exist.json',
        '--output', case['source'].parent / 'never-created.json'])
    assert code == 2 and result['status'] == 'error'
    assert 'does-not-exist' not in result['message'] and '找不到 AutoCAD 選取' not in result['message']
    if bad == 'bedit': assert 'BEDIT' in result['message']
    assert not (case['source'].parent / 'never-created.json').exists()


@pytest.mark.parametrize('bad', ['skp_source', 'intent', 'modified_unknown', 'unsaved', 'leaf_edit', 'root_transform',
                                  'bridge_scope', 'bridge_context', 'stale_skp', 'stale_health'])
def test_model_and_capability_fail_before_selection(case, bad):
    state = case['state']
    if bad == 'skp_source': state['root']['source_manifest']['source_sha256'] = 'foreign'
    elif bad == 'intent': state['root']['decision_context']['decisions_sha256'] = 'other-intent'
    elif bad == 'modified_unknown': del state['model']['modified']
    elif bad == 'unsaved': state['model']['path'] = ''; state['model']['modified'] = True
    elif bad == 'leaf_edit': state['source_leaf_edit_open'] = True
    elif bad == 'root_transform': del state['root']['world_transform']['xaxis']
    elif bad == 'bridge_scope': case['bridge_health']['partial_snapshot_version'] = None
    elif bad == 'bridge_context': case['bridge_health']['supported_operations'].remove('inspect_white_model_context')
    elif bad == 'stale_skp': state['observed_at_utc'] = '2000-01-01T00:00:00+00:00'
    else: case['bridge_health']['observed_at_utc'] = '2000-01-01T00:00:00+00:00'
    code, result = launch(case, extra=['--scope', 'selection'])
    assert code == 2 and result['status'] in ('blocked', 'error')
    assert not result.get('selection_required', False)


def test_modified_live_never_selects_or_opens_a_disk_replacement(case):
    case['state']['model']['modified'] = True
    code, result = launch(case)
    assert code == 0 and result['active_model']['modified'] is True
    assert result['route'] == 'live_bound_geometry' and not result['new_skp_created']
    code, result = launch(case, extra=['--scope', 'saved-copy', '--confirmed-base', case['state']['model']['path']])
    assert code == 2 and '磁碟舊副本' in result['next_action']


def test_g1_current_cannot_replace_the_open_binding(case):
    newer = approved_job(case['source'].parent, case['source'], 'newer-registry-intent', intent='other')
    pointer = case['source'].parent / 'current-bases.json'
    old = binding(case['job'], state='superseded')
    _write(pointer, {'schema': 'dwg-current-bases-v1', 'bindings': [old, binding(newer)]})
    code, result = launch(case, extra=['--current', pointer])
    assert code == 0 and result['base_selection']['selected']['job'] == str(case['job'])
    assert result['active_model']['guid'] == case['state']['model']['guid']


@pytest.mark.parametrize('bad', ['definition_multi', 'definition_unique', 'missing', 'duplicate', 'insert_transform'])
def test_actual_formal_plan_refuses_unproven_world_placement(case, capsys, bad):
    from dwg_semantic.sync import main
    if bad.startswith('definition'):
        case['cad_context']['placements'][0]['owner_block'] = 'SharedDefinition'
    elif bad == 'missing': case['cad_context']['placements'] = []
    elif bad == 'duplicate': case['cad_context']['placements'] *= 2
    else:
        selected = _read(case['selection'])
        selected['objects'][0]['object_type'] = 'AcDbBlockReference'
        _write(case['selection'], selected)
    output = case['source'].parent / 'unmade.json'
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model', side_effect=AssertionError('no geometry before placement proof')):
        assert main(['plan', str(case['job']), *evidence(case), '--full-model', '--selection-json', str(case['selection']),
                     '--live-cad-geometry', '--auto-match-position', '--output', str(output)]) == 2
    assert '世界' in json.loads(capsys.readouterr().err)['message']
    assert not output.exists()


def test_actual_plan_uses_unique_model_space_placement_and_real_planner(case, capsys):
    from dwg_semantic.sync import main
    output = case['source'].parent / 'plan.json'
    original = copy.deepcopy(case['state'])
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model', return_value=case['state']) as geometry:
        assert main(['plan', str(case['job']), *evidence(case), '--full-model', '--selection-json', str(case['selection']),
                     '--live-cad-geometry', '--auto-match-position', '--output', str(output)]) == 0
    result = json.loads(capsys.readouterr().out)
    plan = read_plan(output)
    assert result['status'] == 'ready_to_apply' and len(plan['targets']) == 1
    assert plan['source']['sync_selection']['selection_snapshot'] == _read(case['selection'])
    assert geometry.call_count == 1 and case['state'] == original
    assert not result['model_modified'] and not result['new_skp_created']


def test_missing_material_cannot_promote_reference_with_add_missing(case, capsys):
    from dwg_semantic.sync import main
    selected = _read(case['selection']); selected['objects'][0]['handle'] = 'W1'; _write(case['selection'], selected)
    case['cad_context']['placements'][0]['handle'] = 'W1'
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model', side_effect=AssertionError('do not plan new intent')):
        assert main(['plan', str(case['job']), *evidence(case), '--action', 'add_missing', '--selection-json', str(case['selection']),
                     '--output', str(case['source'].parent / 'not-built.json')]) == 2
    result = json.loads(capsys.readouterr().out)
    assert not result['selection_required'] and 'source_entity_ids' in result['evidence_needed'][0]


def test_direct_shared_entry_cannot_bypass_task_route(case):
    from dwg_semantic.live_workflow import live_repair_plan_job
    with patch('dwg_semantic.route_preflight.capture_cad_context', side_effect=AssertionError('intent requires no native reads')):
        result = live_repair_plan_job(case['job'], case['source'].parent / 'no.json', action='add_missing',
                                      selection_path='missing.json', route_task='intent-revision')
    assert result['route'] == 'revise_review_approve' and not result['plan_allowed']


@pytest.mark.parametrize('scope', ['placed-block', 'nested-definition'])
def test_declared_unsupported_coordinate_scope_stops_before_requesting_selection(case, scope):
    code, result = launch(case, extra=['--cad-scope', scope])
    assert code == 2 and not result['selection_required']
    assert 'instance_path' in result['evidence_needed'][0]


def test_confirmed_unchanged_saved_copy_uses_exact_qa_base(case):
    output = case['source'].parent / 'synthetic-qa-artifact.bin'
    output.write_bytes(b'Synthetic test artifact, not a native SKP')
    job = case['job']; approval = _read(job / 'approval.json')
    _write(job / 'delivery_qa.json', {'schema': 'dwg-skp-delivery-v2', 'status': 'pass',
        'source_freshness_issues': [], 'review_sha256': approval['review_sha256'],
        'approval_sha256': digest_file(job / 'approval.json'), 'output': str(output),
        'output_sha256': digest_file(output), 'qa': {'all_pass': True}})
    case['state']['model']['path'] = str(output)
    # BEDIT is irrelevant to an explicitly confirmed saved-copy review route.
    case['cad_context']['context']['block_editor'] = True
    code, result = launch(case, extra=['--scope', 'saved-copy', '--confirmed-base', output])
    assert code == 0 and result['route'] == 'saved_copy_revise_review'
    assert not result['selection_required'] and not result['plan_allowed']
    output.write_bytes(b'Changed disk artifact')
    code, result = launch(case, extra=['--scope', 'saved-copy', '--confirmed-base', output])
    assert code == 2 and result['evidence_needed']


def test_adopted_material_missing_is_allowed_by_real_planner(case, capsys):
    from dwg_semantic.sync import main
    job = case['job']; doc = _read(job / 'document.json')
    points = [[10000, 0], [11000, 0], [11000, 200], [10000, 200]]
    doc['entities'].append({'type': 'LWPOLYLINE', 'handle': 'M1', 'source_handle': 'M1',
        'entity_id': 'source::M1', 'source_file': str(case['source']), 'owner_block': '*Model_Space',
        'instance_path': '', 'layer': 'A-WALL', 'effective_layer': 'A-WALL', 'closed': True, 'vertices_world': points})
    _write(job / 'document.json', doc)
    _write(job / 'model.plan.json', {'groups': [{'category': 'architectural_wall', 'mode': 'solid_extrusion',
        'source_entity_ids': ['source::M1']}]})
    approve(job); bind_intent(job, case['state'])
    picked = _read(case['selection']); picked['objects'][0]['handle'] = 'M1'; _write(case['selection'], picked)
    case['cad_context']['placements'][0]['handle'] = 'M1'
    output = case['source'].parent / 'adopted-repair.json'
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model', return_value=case['state']):
        assert main(['plan', str(job), *evidence(case), '--full-model', '--action', 'add_missing',
                     '--source-entity-id', 'source::M1',
                     '--selection-json', str(case['selection']), '--category', 'architectural_wall',
                     '--height-mm', '3000', '--output', str(output)]) == 0
    assert json.loads(capsys.readouterr().out)['create_count'] == 1
    assert not read_plan(output)['targets']


@pytest.mark.parametrize('drift', ['bedit', 'stale_context', 'replayed_context', 'geometry', 'none'])
def test_apply_still_requires_current_context_and_second_geometry(case, capsys, drift):
    from dwg_semantic.sync import main
    output = case['source'].parent / 'plan.json'
    # This context is newer than the Pickfirst read, but is still the very
    # observation used by plan. Comparing only to selection time is insufficient.
    case['cad_context']['observed_at_utc'] = now()
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model', return_value=case['state']):
        assert main(['plan', str(case['job']), *evidence(case), '--full-model', '--selection-json', str(case['selection']),
                     '--live-cad-geometry', '--auto-match-position', '--output', str(output)]) == 0
    capsys.readouterr(); plan = read_plan(output)
    selected = _read(case['selection']); selected['observed_at_utc'] = now()
    if drift == 'bedit': case['cad_context']['context']['block_editor'] = True
    elif drift == 'stale_context': case['cad_context']['observed_at_utc'] = '2000-01-01T00:00:00+00:00'
    elif drift == 'geometry': selected['objects'][0]['geometry']['Coordinates'][0] = 20
    if drift in ('none', 'geometry'):
        case['cad_context']['observed_at_utc'] = now()
    _write(case['selection'], selected); evidence(case)
    receipt = case['source'].parent / 'receipt.json'
    remote = {'schema': 'dwg-skp-live-repair-receipt-v1', 'status': 'applied', 'verified': True,
              'action': plan['action'], 'plan_sha256': plan['plan_sha256'], 'model_saved': False,
              'new_skp_created': False, 'undo_name': 'Synthetic single Undo'}
    with patch('dwg_semantic.sketchup_live._require_current_bridge', return_value={'decision_context_version': '1.0'}), \
         patch('dwg_semantic.sketchup_live._call', return_value=remote) as call:
        code = main(['apply', str(output), '--confirm-sha256', plan['plan_sha256'], '--receipt', str(receipt),
                     '--current-selection-json', str(case['selection']), '--cad-context-json', str(case['source'].parent / 'cad-context.json')])
    assert code == (0 if drift == 'none' else 2)
    assert call.call_count == (1 if drift == 'none' else 0)
    assert receipt.exists() == (drift == 'none')
    if drift == 'replayed_context':
        assert '規劃前 context' in json.loads(capsys.readouterr().err)['message']
    capsys.readouterr()


def test_unadopted_material_route_rejected_without_selection_geometry(case):
    code, result = launch(case, extra=['--task', 'repair-missing', '--source-entity-id', 'reference::R1'])
    assert code == 2 and result['route'] == 'revise_review_approve'
    assert not result['selection_required'] and '參考改實體' in result['next_action']


def test_whole_model_formal_route_keeps_actual_empty_selection_and_complete_plan(tmp_path, capsys):
    from test_model_sync_cli import setup
    from dwg_semantic.sync import main
    c, job, selection, cad = setup(tmp_path)
    _write(job / 'decisions.json', {'source_sha256': digest_file(c['source']), 'layer_mapping': {}})
    _write(job / 'model.plan.json', {'groups': []}); approve(job)
    state = bind_intent(job, c['live'])
    c.update(job=job, state=state, bridge_health=health(), cad_context={
        'observed_at_utc': now(), 'document': {'path': str(c['source'])},
        'context': {'active_space_code': 1, 'block_editor': False, 'refedit_name': '', 'command_active': 0}})
    output = tmp_path / 'whole-plan.json'
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model', return_value=state) as geometry, \
         patch('dwg_semantic.cad_model.capture_model', side_effect=AssertionError('provided complete native fixture')):
        assert main(['plan', str(job), *evidence(c), '--selection-json', str(selection), '--cad-model-json', str(cad),
                     '--output', str(output)]) == 0
    geometry.assert_called_once_with(whole_model=True, port=51236)
    result = json.loads(capsys.readouterr().out)
    assert result['snapshot_mode'] == 'whole_model' and result['status'] == 'up_to_date'
    plan = read_plan(output)
    assert not plan['targets'] and not plan['create']


def test_cad_read_checks_edit_context_before_compiler_or_command(case, capsys):
    from dwg_semantic.sync import main
    case['cad_context']['context']['block_editor'] = True; evidence(case)
    with patch('dwg_semantic.cad_model.capture_model', side_effect=AssertionError('no compile or command in BEDIT')):
        assert main(['cad-read', str(case['job']), '--cad-context-json', str(case['source'].parent / 'cad-context.json'),
                     '--output', str(case['source'].parent / 'unread.json')]) == 2
    assert 'BEDIT' in json.loads(capsys.readouterr().err)['message']
