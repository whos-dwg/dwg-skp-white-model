"""Six L2/L3 CLI cases with synthetic approval records and native RPC reads.

No approve command, native app, apply, SKP or user consent is created. Existing
generic record fixtures exercise the real read-only context resolution. In the
bundle run every CLI call also enters the shipped, hash-pinned thin launcher.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

import pytest
from shapely.geometry import Polygon

from dwg_semantic.base_assembly import COMPOSITE_SCHEMA, apply_source_composites, assemble_building_base
from dwg_semantic.intake import _provenance
from dwg_semantic.pipeline import inventory_layers
from dwg_semantic.sync_decisions import initial_binding
from dwg_semantic.workflow_io import _read, _write
from test_common_arrangement_sync import selected_native, sync_fixture
from test_local_snapshot_client import health
from test_route_preflight import bind_intent, evidence, route_inputs
from test_source_construction import case, live
from test_sync_cli import read_plan
from test_sync_decisions import approve_fixture


def freeze_fixture(c, classification=None):
    """Only generic fixture files, with no real human approval or native file."""
    c['classification'] = classification or {}
    for name, value in [('document.json', c['doc']), ('decisions.json', c['decisions']),
                        ('rules.json', c['rules']), ('classification.json', c['classification']),
                        ('layers.json', inventory_layers(c['doc'], c['classification']))]:
        _write(c['job'] / name, value)
    approve_fixture(c['job'])  # Existing isolated test-record fixture, not approve_job.
    payload, _ = assemble_building_base(c['doc'], c['classification'], c['decisions'])
    assert not payload['blockers'], payload['blockers']
    c['state'] = live(c, payload)
    c['state']['root']['decision_context'] = initial_binding(c['doc'], c['decisions'])
    return c


def observation(c, *, changed=False):
    doc = deepcopy(c['doc'])
    doc['entities'] = [e for e in doc['entities'] if e.get('handle') == 'L1']
    e = doc['entities'][0]
    if changed:
        a, b = e['start_world'], e['end_world']
        e['end_world'] = {axis: a[axis] + (b[axis] - a[axis]) * 1.25 for axis in ('x', 'y', 'z')}
    selection = selected_native(doc)
    scale = c['doc']['intake']['scale_to_mm']
    for obj in selection['objects']:
        geometry = obj['geometry']
        for field in ('StartPoint', 'EndPoint'):
            geometry[field] = [value / scale for value in geometry[field]]
        geometry['Length'] /= scale
        for field in ('minimum', 'maximum'):
            obj['bounding_box'][field] = [value / scale for value in obj['bounding_box'][field]]
    return selection


def partial_state(c, request, *, missing_neighbor=False):
    """Stateless read substitute with explicit complete-ID proof; no real RPC."""
    state = deepcopy(c['state'])
    points = [p for row in state['entities'] for p in row['footprint']['outer']]
    q = request['bounds_xy_mm']
    points += [[q[0], q[1]], [q[2], q[3]]]
    state['local_read'] = {'schema': 'dwg-skp-local-read-v1', 'query': deepcopy(request),
        'bounds_xy_mm': [min(p[0] for p in points), min(p[1] for p in points),
                         max(p[0] for p in points), max(p[1] for p in points)],
        'inventory_sha256': 'a' * 64, 'entity_ids': [r['entity_id'] for r in state['entities']],
        'protected_entity_ids': [r['entity_id'] for r in state.get('protected_entities', [])]}
    state['read_stats'] = {'geometry_scope': 'local', 'inventory_mode': 'synthetic_complete_bound_read',
                           'local_entities': len(state['entities'])}
    if missing_neighbor:
        state['entities'] = state['entities'][:1]  # Proof still requires the unread neighbour.
    return state


def plan_cli(c, selection, output, capsys, *, missing_neighbor=False):
    c = {**c, 'state': bind_intent(c['job'], deepcopy(c['state']))}
    calls = []
    requests = []

    def rpc(operation, payload=None, **kwargs):
        calls.append(operation)
        if operation == 'health':
            return health()
        assert operation == 'inspect_white_model_local', 'No whole-model read or write is permitted'
        requests.append(deepcopy(payload['query']))
        return partial_state(c, payload['query'], missing_neighbor=missing_neighbor)

    selection_path = output.with_suffix('.selection.json')
    _write(selection_path, selection)
    state = c['state']
    source = Path(c['doc']['intake']['source_path'])
    route = evidence({'source': source, 'state': state,
                      **route_inputs(source, state, selection)})
    argv = ['plan', str(c['job']), '--selection-json', str(selection_path), '--live-cad-geometry',
            '--auto-match-position', '--output', str(output), *route]
    with patch('dwg_semantic.sketchup_live._call', side_effect=rpc), \
         patch('dwg_semantic.sketchup_live.apply_live_repair_plan', side_effect=AssertionError('No native writes')):
        launcher = os.environ.get('DWG_TEST_BUNDLE_LAUNCHER')
        if launcher:
            with patch.object(sys, 'argv', [launcher, *argv]):
                code = runpy.run_path(launcher, run_name='line_strip_test_launcher')['main']()
        else:
            from dwg_semantic.sync import main
            code = main(argv)
    captured = capsys.readouterr()
    message = json.loads(captured.err or captured.out)
    return code, message, read_plan(output) if output.is_file() else None, requests, calls


@pytest.mark.parametrize('side,scale,width,a,b,initial_bounds,changed_bounds', [
    ('left', 1, 60, (120, 230), (1320, 1830), (72, 230, 1320, 1866), (72, 230, 1620, 2266)),
    ('right', 10, 60, (0, 0), (2000, 0), (0, -60, 2000, 0), (0, -60, 2500, 0)),
    ('center', 10, 80, (120, 230), (1320, 1830), (88, 206, 1352, 1854), (88, 206, 1652, 2254)),
])
def test_partial_cli_replays_rotated_or_nonmm_line_and_refreshes_after_endpoint_change(
        tmp_path, capsys, side, scale, width, a, b, initial_bounds, changed_bounds):
    c = case(tmp_path)
    c['doc']['intake'].update(input_units='cm' if scale == 10 else 'mm', scale_to_mm=scale)
    e = c['doc']['entities'][0]
    e.update(start_world=dict(zip(('x', 'y', 'z'), (*a, 0))),
             end_world=dict(zip(('x', 'y', 'z'), (*b, 0))))
    config = c['decisions']['layer_mapping']['CUSTOM']
    config['source_construction'].update(side=side, thickness_mm=width)
    classification = {}
    if side == 'left':
        # Only the exact composite-candidate override owns this constructor.
        spec = config.pop('source_construction')
        c['decisions']['object_overrides'] = {'strip-candidate': {'source_construction': spec}}
        classification = apply_source_composites(c['doc'], {}, {
            'schema': COMPOSITE_SCHEMA, 'source_sha256': c['doc']['intake']['source_sha256'], 'components': [{
                'id': 'strip-candidate', 'category': 'architectural_wall', 'source_layer': 'CUSTOM',
                'source_entity_ids': [e['entity_id']], 'reason': 'Generic explicit LINE intent',
                'footprint': {'outer': [[-1, -1], [1, -1], [1, 1], [-1, 1]], 'holes': []}}]})
    freeze_fixture(c, classification)
    before = deepcopy((c['doc'], c['decisions'], c['state']))
    for changed, bounds in ((False, initial_bounds), (True, changed_bounds)):
        selection = observation(c, changed=changed)
        code, result, plan, requests, calls = plan_cli(c, selection, tmp_path / f'plan-{changed}.json', capsys)
        assert code == 0, result
        assert result['snapshot_mode'] == 'local_geometry' and not result['model_modified']
        assert calls == ['health', 'inspect_white_model_local']
        assert requests[0]['bounds_xy_mm'] == pytest.approx(bounds)
        assert not requests[0]['include_selected']
        assert e['entity_id'] in requests[0]['source_identifiers']
        assert plan['model']['local_read']['query'] == requests[0]
        assert plan['decision_resolution']['status'] == 'aligned'
        assert plan['source']['sync_selection']['selection_snapshot'] == selection
        if changed:
            assert len(plan['targets']) == len(plan['create']) == 1
            out = plan['create'][0]
            assert Polygon(out['footprint']['outer']).area == pytest.approx(2500 * width)
            assert (out['base_z_mm'], out['height_mm']) == (-20, 340)
            assert out['provenance']['source_construction']['side'] == side
            assert out['provenance']['source_construction']['thickness_mm'] == width
        else:
            assert plan['status'] == 'up_to_date' and not plan['create']
    assert before == (c['doc'], c['decisions'], c['state'])
    assert not list(tmp_path.rglob('*.skp'))


def test_source_instance_selection_and_unapproved_intent_stop_before_partial_rpc(tmp_path, capsys):
    for mutation in ('source', 'instance', 'selection', 'unapproved'):
        c = case(tmp_path / mutation)
        if mutation == 'instance':
            c['doc']['entities'][0]['instance_path'] = 'L1'
        freeze_fixture(c)
        selection = observation(c)
        if mutation == 'source': selection['document']['path'] = str(tmp_path / 'foreign.dwg')
        elif mutation == 'selection': selection['returned_count'] += 1
        elif mutation == 'unapproved':
            decisions = deepcopy(c['decisions'])
            decisions['layer_mapping']['CUSTOM']['source_construction']['thickness_mm'] += 1
            _write(c['job'] / 'decisions.json', decisions)
        code, result, plan, requests, calls = plan_cli(c, selection, c['job'] / 'must-not-exist.json', capsys)
        assert code == 2 and plan is None and not requests and not calls, result
        if mutation == 'unapproved':
            assert result['route'] == 'revise_review_approve' and not result['plan_allowed'], result
        else:
            expected = {'source': '主來源 DWG', 'instance': 'Nested local dependency',
                        'selection': '數量'}[mutation]
            assert expected in result['message'], result


def test_offset_neighbor_collision_and_unread_dependency_cannot_be_skipped(tmp_path, capsys):
    c = case(tmp_path)
    c['doc']['entities'][0].update(start_world={'x': 0, 'y': 0, 'z': 0},
        end_world={'x': 2000, 'y': 0, 'z': 0})
    c['decisions']['layer_mapping']['CUSTOM']['source_construction']['thickness_mm'] = 100
    c['doc']['entities'].append({'type': 'LWPOLYLINE', 'handle': 'N1', 'layer': 'NEIGHBOR',
        'owner_block': '*Model_Space', 'closed': True, 'vertices_world': [
            {'x': x, 'y': y, 'z': 0} for x, y in ((2500, 325), (2600, 325), (2600, 375), (2500, 375))]})
    _provenance(c['doc'], c['source'], c['doc']['intake']['source_sha256'], [])
    c['decisions']['layer_mapping']['NEIGHBOR'] = {'category': 'architectural_wall',
        'height_mm': 340, 'base_z_mm': -20, 'footprint_confirmed': True}
    freeze_fixture(c)
    selection = observation(c)
    obj = selection['objects'][0]
    obj['geometry'].update(StartPoint=[0, 300, 0], EndPoint=[3000, 300, 0], Length=3000)
    obj['bounding_box'].update(minimum=[0, 300, 0], maximum=[3000, 300, 0])
    code, result, plan, requests, calls = plan_cli(c, selection, tmp_path / 'collision.json', capsys)
    assert code == 2 and plan is None and 'collides' in result['message'], result
    assert requests[0]['bounds_xy_mm'] == [0, 300, 3000, 400]
    assert calls == ['health', 'inspect_white_model_local']
    code, result, plan, requests, calls = plan_cli(c, selection, tmp_path / 'unread.json', capsys, missing_neighbor=True)
    assert code == 2 and plan is None and '清單不完整' in result['message'], result
    assert requests[0]['bounds_xy_mm'] == [0, 300, 3000, 400]
    assert calls == ['health', 'inspect_white_model_local']


def test_existing_planar_partial_cli_preserves_query_and_complete_scope_guard(tmp_path, capsys):
    doc, rules, decisions, state, _ = sync_fixture(tmp_path)
    job = tmp_path / 'job'
    job.mkdir()
    for name, value in [('document.json', doc), ('rules.json', rules), ('decisions.json', decisions),
                        ('classification.json', {}), ('layers.json', inventory_layers(doc, {}))]:
        _write(job / name, value)
    approve_fixture(job)
    state['root']['decision_context'] = initial_binding(doc, decisions)
    c = {'doc': doc, 'rules': rules, 'decisions': decisions, 'state': state, 'job': job}
    selection = selected_native(doc, changed=True)
    code, result, plan, requests, calls = plan_cli(c, selection, tmp_path / 'planar.json', capsys)
    assert code == 0 and plan['create'] and plan['targets'], result
    assert plan['source'].get('sync_selection') and not plan['source'].get('sync_model')
    assert calls == ['health', 'inspect_white_model_local']
    assert requests[0]['bounds_xy_mm'][0] == min(o['bounding_box']['minimum'][0] for o in selection['objects'])
    selection = selected_native(doc)
    selection['objects'] = selection['objects'][:2]
    selection['selection_count'] = selection['returned_count'] = 2
    code, result, plan, _, calls = plan_cli(c, selection, tmp_path / 'incomplete-planar.json', capsys)
    assert code == 2 and plan is None and 'scope was not expanded' in result['message'], result
    assert calls == ['health', 'inspect_white_model_local']
