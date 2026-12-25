import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from dwg_semantic import base_assembly
from dwg_semantic.classifier import classify_document
from dwg_semantic.modeling.reuse_binding import native_identity
from dwg_semantic.modeling_standard import PROJECTION_CLOSURE, apply_standard_decisions
from dwg_semantic.pipeline import approve_job, build_job, review_job
from dwg_semantic.plan_geometry import shape_of
from dwg_semantic.source_review import source_report
from dwg_semantic.workflow_io import _read, _write, WorkflowError
from test_change_impact import make_job
from test_underside_preflight import case, choice


def cli(script, *args):
    scripts = Path(__file__).resolve().parents[1] / 'skills/dwg-layered-skp/scripts'
    return subprocess.run([sys.executable, str(scripts / script), *map(str, args)],
                          capture_output=True, encoding='utf-8', errors='replace', timeout=60,
                          env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})


@pytest.mark.parametrize('producer', ['source-report', 'blocked-prepare-base'])
def test_existing_model_plan_is_bound_when_choices_are_imported(tmp_path, producer):
    job, _, _ = case(tmp_path / 'case')
    _write(job / 'model.plan.json', {'groups': [], 'revision': 1})
    old = source_report(job, tmp_path / 'old', underside=True)
    _write(job / 'model.plan.json', {'groups': [], 'revision': 2})
    with pytest.raises(WorkflowError, match='job_inputs_changed'):
        source_report(job, tmp_path / 'stale', from_report=old['report'])
    if producer == 'source-report':
        report = source_report(job, tmp_path / 'current', underside=True)
        reused = cli('dwg_to_skp.py', 'source-report', job, '--output', tmp_path / 'reused',
                     '--from-report', report['report'], '--underside')
        assert reused.returncode == 0, reused.stdout + reused.stderr
        assert _read(tmp_path / 'reused/source-report.json')['analysis_reused']
    else:
        result = base_assembly.prepare_base_job(job, job / 'prepared-building-base.plan.json')
        report = {**result, 'underside_diagnostics': result['underside_diagnostics_file']}
    draft = _read(Path(report['underside_draft']))
    assert 'model.plan.json' in draft['expected_input_file_hashes']
    rendered = cli('review_proposals.py', 'choices', job, '--draft', report['underside_draft'],
                   '--output', tmp_path / 'choices-template')
    assert rendered.returncode == 0, rendered.stdout + rendered.stderr
    edited = cli('dwg_to_skp.py', 'edit-decisions', job, '--patch-json', choice(tmp_path, report))
    assert edited.returncode == 0, edited.stdout + edited.stderr
    assert _read(job / 'decisions.json')['wall_under_roof']['height_projection_regions']
    stale = cli('review_proposals.py', 'choices', job, '--draft', report['underside_draft'],
                '--output', tmp_path / 'stale-choices')
    assert stale.returncode != 0 and 'job_inputs_changed' in stale.stdout + stale.stderr


@pytest.mark.parametrize('name', ['classification.json', 'rules.json', 'decisions.json',
                                  'source-composites.json', 'model.plan.json'])
def test_report_rejects_real_file_drift(tmp_path, name):
    job, _, _ = case(tmp_path / 'case')
    if name == 'model.plan.json':
        _write(job / name, {'groups': []})
    report = source_report(job, tmp_path / 'original', underside=True)
    path = job / name
    path.write_bytes(path.read_bytes() + b'\n' if path.is_file() else b'{}')
    with pytest.raises(WorkflowError, match='job_inputs_changed'):
        source_report(job, tmp_path / 'reused', from_report=report['report'])


@pytest.fixture
def stair_case(tmp_path):
    job, _ = make_job(tmp_path)
    doc, dec = _read(job / 'document.json'), _read(job / 'decisions.json')
    # Move the treads out of the automatically closed room. Native reference
    # lines at the new location represent the inner face and threshold points.
    for row in doc['entities']:
        if row['entity_id'].startswith('tread-'):
            row['start']['x'] = 5200
            row['end']['x'] = 5650
    for key, x, start, end in [('west-jamb', 5100, 400, 1450),
                               ('east-jamb', 5750, 400, 1450),
                               ('remote-line', 5900, 400, 1450)]:
        doc['entities'].append({
            'entity_id': key, 'handle': key, 'owner_block': '*Model_Space',
            'layer': 'Threshold evidence', 'type': 'LINE',
            'start': {'x': x, 'y': start, 'z': 0}, 'end': {'x': x, 'y': end, 'z': 0},
        })
    dec['layer_mapping']['Threshold evidence'] = {'category': 'reference', 'reason': 'Reviewed wall linework'}
    classification = classify_document(doc, _read(job / 'rules.json'))
    published = classification['automatic_plan']['slab_openings']
    assert not published['staircase_openings']
    pending, = published['stair_boundary_review_requests']
    binding = {'closure_mode': PROJECTION_CLOSURE, 'source_wall_entity_ids': ['west-jamb', 'east-jamb'],
               'footprint': {'outer': [[5100,400],[5750,400],[5750,1450],[5100,1450]], 'holes': []},
               'applies_to_system_ids': ['floor', 'roof'], 'slab_owner_evidence': 'Both RC plates span the stair',
               'projection_closure_evidence': 'Test fixture approves the threshold between the inner faces'}
    dec['slabs']['stair_opening_bindings'] = {pending['id']: binding}
    for name, value in [('document', doc), ('classification', classification), ('decisions', dec)]:
        _write(job / (name + '.json'), value)
    return job, doc, classification, dec, binding


@pytest.mark.parametrize('invalid,code', [
    ('missing-mode', 'whole_stair_enclosure_boundary_unresolved'),
    ('empty-walls', 'stair_projection_closure_invalid'),
    ('unknown-wall', 'stair_projection_closure_invalid'),
    ('distant-wall', 'stair_projection_closure_invalid'),
    ('misses-stair', 'stair_projection_closure_invalid'),
    ('self-crossing', 'stair_projection_closure_invalid'),
    ('missing-approval-evidence', 'stair_projection_closure_invalid'),
    ('missing-owner-evidence', 'stair_projection_closure_invalid'),
    ('outside-roof', 'stair_projection_outside_target'),
    ('closed-overlap', 'stair_projection_closure_invalid'),
])
def test_invalid_projection_never_generates_either_cut(stair_case, invalid, code):
    _, doc, cla, dec, binding = stair_case
    if invalid == 'missing-mode':
        del binding['closure_mode']
    elif invalid == 'empty-walls':
        binding['source_wall_entity_ids'] = []
    elif invalid == 'unknown-wall':
        binding['source_wall_entity_ids'].append('invented')
    elif invalid == 'distant-wall':
        binding['source_wall_entity_ids'].append('remote-line')
    elif invalid == 'misses-stair':
        binding['footprint']['outer'] = [[5100,400],[5750,400],[5750,450],[5100,450]]
    elif invalid == 'self-crossing':
        outer = binding['footprint']['outer']
        outer[1], outer[2] = outer[2], outer[1]
    elif invalid == 'missing-approval-evidence':
        del binding['projection_closure_evidence']
    elif invalid == 'missing-owner-evidence':
        del binding['slab_owner_evidence']
    elif invalid == 'outside-roof':
        dec['slabs']['systems'][1]['extent']['outer'][1][0] = 5200
        dec['slabs']['systems'][1]['extent']['outer'][2][0] = 5200
    else:
        cla['automatic_plan']['slab_openings']['staircase_openings'].append({
            'id': 'automatically-closed', 'footprint': binding['footprint'], 'source_entity_ids': ['tread-0'],
        })
    issues = apply_standard_decisions(dec, cla, document=doc)
    assert code in {issue['code'] for issue in issues}, issues
    assert all(not system['openings'] for system in dec['slabs']['systems'])


def test_projection_stair_full_review_and_warm_receipt(stair_case, tmp_path, monkeypatch):
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(tmp_path / 'authority'))
    job, _, _, _, binding = stair_case
    unresolved = review_job(job, force_full=True)
    assert unresolved['status'] == 'blocked'
    plan = _read(job / 'model.plan.json')
    decisions = _read(job / 'decisions.json')
    inventory = {row['system_id']: row['candidates'] for row in plan['slab_penetration_inventory']}
    for system in decisions['slabs']['systems']:
        room, = [row for row in inventory[system['id']] if row['source_entity_ids'] == ['room-inner']]
        # The fixture moves the stair outside the enclosed room. Its original
        # room boundary remains in the penetration inventory as solid RC.
        assert room['status'] == 'missing_or_inconsistent_disposition'
        system['penetration_dispositions'] = {room['id']: 'keep_solid'}
    _write(job / 'decisions.json', decisions)
    prepared = base_assembly.prepare_base_job(job, job / 'prepared-building-base.plan.json')
    assert prepared['base_written'], prepared
    cold = review_job(job, force_full=True)
    assert cold['status'] == 'ready_for_confirmation', cold['blockers']
    warm = review_job(job)
    assert warm['status'] == 'ready_for_confirmation', warm['blockers']
    # Request review explicitly so the receipt is checked even if the normal
    # warm route can reuse the complete review.
    verify = base_assembly.verify_assembly_recipe
    receipts = []
    def record_receipt(*args, **kwargs):
        result = verify(*args, **kwargs)
        receipts.append(result)
        return result
    with patch.object(base_assembly, 'verify_assembly_recipe', side_effect=record_receipt):
        assert review_job(job, prepared_base_plan=job / 'prepared-building-base.plan.json')['status'] == 'ready_for_confirmation'
    assert receipts == [{'status': 'reused_independent_validation', 'geometry_replayed': False}]
    plan = _read(job / 'model.plan.json')
    void = shape_of(binding)
    plates = [row for row in plan['groups'] if row['category'] == 'slab']
    assert {row['slab_system_id'] for row in plates} == {'floor', 'roof'}
    for slab in plates:
        holes = shape_of(slab['evidence']['construction_recipe']['source_domain']).difference(shape_of(slab))
        assert holes.equals(void)
        proof, = slab['evidence']['opening_evidence'].values()
        for field in ('closure_mode', 'source_wall_entity_ids', 'projection_closure_evidence', 'slab_owner_evidence'):
            assert proof[field] == binding[field]
    assert plan['final_source_accounting']['all_accounted']
    if native_identity()['available']:
        final_review = _read(job / 'review.json')
        assert plan['native_preflight']['available']
        approve_job(job, confirmation='Synthetic acceptance for the native test fixture only',
                    expected_review=final_review['review_sha256'], approved_by='test-fixture')
        path = tmp_path / 'projection-stairs.skp'
        assert build_job(job, path)['all_pass'] and path.is_file()
