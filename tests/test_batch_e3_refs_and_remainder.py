"""Boundary provenance, source remainder decisions and authority recovery."""

import errno
from pathlib import Path

import pytest
from shapely.geometry import LineString, box

from dwg_semantic.core import validation_receipts as receipts
from dwg_semantic.core.primitives import encode_polygon
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.geometry.source_accounting import attach_final_source_accounting, final_source_accounting
from dwg_semantic.recognition.plan_geometry import SourceIndex, shape_of
from dwg_semantic.recognition.plan_recognition import _facades
from dwg_semantic.recognition.recognition_settings import DEFAULTS
from test_automatic_plan_recognition import container, line, placed, rect
from test_batch_d3b_triage_and_batch_cli import REASON, cli, clusters
from test_batch_e1_multi_plan_and_friction import batch_case
from test_source_queries import bind_saved


def test_refs_requires_tangent_support_and_preserves_short_chords():
    rows = [
        line('aligned', 'edges', (-10, 0), (20, 0)),
        line('rounded', 'edges', (2, -.008), (9, .009)),
        line('perpendicular', 'edges', (2, 0), (2, -100)),
        line('oblique', 'edges', (3, 0), (103, -61)),
        line('shallow', 'edges', (4, 0), (104, -1)),
        line('crossing', 'edges', (5, -10), (6, 10)),
        line('end-only', 'edges', (-10, 0), (0, 0)),
        line('chord', 'edges', (0, 1), (.013, 1.010)),
        line('next-chord', 'edges', (.013, 1.010), (.027, 1.019)),
    ]
    index = SourceIndex({'entities': rows})
    assert index.refs(LineString([(0, 0), (10, 0)])) == ['aligned', 'rounded']
    assert index.refs(LineString([(0, 1), (.013, 1.010), (.027, 1.019)])) == ['chord', 'next-chord']
    assert index.refs(LineString([(0, 0), (.006, 0), (.012, 0)])) == ['aligned']


def test_gap_repair_keeps_actual_endpoint_provenance():
    rows = [line('start', 'frame', (-1000, 0), (78.8, 0)),
            line('target', 'frame', (80, -100), (80, 300)),
            line('near-repair', 'frame', (79.5, -1), (79.5, 1))]
    index = SourceIndex({'entities': rows})
    assert index.repair_refs(LineString([(78.8, 0), (80, 0)]), set(index.by_id)) == ['start', 'target']


def test_trimmed_frame_updates_source_provenance_and_keeps_raw_evidence():
    frame_edges = [line('removed-edge', 'frame', (0, 0), (80, 0)),
                   line('frame-left', 'frame', (0, 0), (0, 300)),
                   line('frame-right', 'frame', (80, 0), (80, 300)),
                   line('frame-top', 'frame', (0, 300), (80, 300))]
    return_edge = rect('return', 'wall', 0, -10, 80, 70)
    document = {'entities': [container('F', 'facade assembly', '0')],
                'resolved_instances': [placed(row, 'F') for row in [*frame_edges, return_edge]]}
    index = SourceIndex(document)
    systems, _ = _facades(index, set(index.by_id), DEFAULTS)
    sections = {row['semantic_subrole']: row for row in systems[0]['sections']}
    frame = sections['frame']
    assert shape_of(frame).equals(box(0, 70, 80, 300))
    assert frame['return_interface_trim_mm2'] == 5600
    assert frame['source_entity_ids'] == ['frame-left', 'frame-right', 'frame-top']
    assert 'removed-edge' in frame['raw_source_entity_ids']
    assert sections['opaque_return']['source_entity_ids'] == ['return']

    # A shared side is supported by the union of both final components.
    groups = [{**row, **row['footprint']} for row in sections.values()]
    opaque = next(row for row in groups if row['semantic_subrole'] == 'opaque_return')
    opaque['source_entity_ids'] = ['return', 'frame-left', 'frame-right', 'removed-edge']
    audit = final_source_accounting(document, {'groups': groups}, {})
    assert audit['all_accounted'], audit
    side = next(row for row in audit['records'] if row['source_entity_id'] == 'frame-left')
    assert len(side['component_or_boundary_ids']) == 2
    assert side['geometry_validation']['plan_boundary_tolerance_mm'] == .01
    assert side['geometry_validation']['uncovered_length_mm'] == 0
    opaque['source_entity_ids'].remove('frame-left')
    assert 'frame-left' in final_source_accounting(document, {'groups': groups}, {})['pending_source_entity_ids']


def test_remainder_patch_and_mixed_triage_plan(tmp_path, capsys):
    job, before = batch_case(tmp_path)
    document = _read(job / 'document.json')
    classification = _read(job / 'classification.json')
    document['entities'] += [line('partial', 'edges', (0, 0), (50, 0)),
                             line('distant', 'edges', (100, 0), (150, 0))]
    _write(job / 'document.json', document)
    payload = {'groups': [{'id': 'installed-frame', **encode_polygon(box(0, 0, 20, 10)),
                           'source_entity_ids': ['partial', 'distant']}]}
    blockers = attach_final_source_accounting(document, payload, before, classification)
    blockers.append({'code': 'unresolved_footprint', 'entity_id': 'unclosed'})
    bind_saved(job, payload, blockers=blockers)
    triage = cli(capsys, 'triage', job)['triage']
    grouped = {row['code']: row for row in clusters(_read(Path(triage)), 'blocker')}
    remainder = next(row for row in clusters(_read(Path(triage)), 'blocker') if row.get('remainder_source_ids'))
    assert remainder['remainder_source_ids'] == ['partial']
    assert 'dispose-unmodeled-remainder' in remainder['hint']

    export = tmp_path / 'remainder.patch.json'
    exact = tmp_path / 'ids.json'
    _write(exact, ['partial'])
    args = ('batch-decide', job, '--triage', triage, '--action', 'dispose-unmodeled-remainder',
            '--cluster', remainder['cluster_id'], '--layer', 'edges', '--source-ids-file', exact)
    cli(capsys, *args, '--dry-run', code=2)
    cli(capsys, *args, '--output-patch', export, *REASON)
    patch = _read(export)
    edit, = patch['edits']
    assert edit['path'] == ['source_dispositions', 'partial']
    assert edit['value']['status'] == 'reference' and edit['value']['scope'] == 'unmodeled_remainder'
    assert patch['batch_operations'][0]['source_ids'] == ['partial']
    assert _read(job / 'decisions.json') == before
    _write(exact, ['distant'])
    cli(capsys, *args, '--dry-run', *REASON, code=2)

    plan = tmp_path / 'plan.json'
    _write(plan, {'reason': 'Confirmed non-solid line remainder and exact reference roles', 'operations': [
        {'action': 'dispose-blockers', 'clusters': [grouped['unresolved_footprint']['cluster_id']], 'role': 'reference'},
        {'action': 'mark-reference', 'selector': {'candidate_ids': ['form-A'], 'layer': 'shape'}},
        {'action': 'dispose-unmodeled-remainder', 'selector': {'source_ids': ['partial'], 'layer': 'edges'}},
    ]})
    receipt = cli(capsys, 'batch-decide', job, '--triage', triage, '--plan', plan, '--apply')
    change = _read(Path(receipt['audit_file']))
    assert [operation['target_ids'] for operation in change['batch_operations']] == [
        ['unclosed'], ['form-A'], ['partial']]
    assert not receipt['approval_granted']
    decisions = _read(job / 'decisions.json')
    audit = final_source_accounting(document, payload, decisions, classification)
    records = {row['source_entity_id']: row for row in audit['records']}
    assert records['partial']['status'] == 'material_provenance_with_reference_remainder'
    assert records['partial']['component_or_boundary_ids'] == ['installed-frame']
    assert records['partial']['geometry_validation']['uncovered_length_mm'] > 0
    assert records['distant']['reason'] == 'declared_source_geometry_not_covered_by_final_material'


def test_authority_falls_back_when_default_creation_is_denied(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.git').touch()
    monkeypatch.delenv('DWG_SKP_AUTHORITY_DIR', raising=False)
    monkeypatch.delenv('DWG_SKP_VALIDATION_AUTHORITY', raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'os-default'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'os-default'))
    default = receipts.authority_directory()
    mkdir = Path.mkdir

    def denied(path, *args, **kwargs):
        if path == default:
            raise PermissionError(errno.EACCES, 'default location denied')
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'mkdir', denied)
    result = cli(capsys, 'prepare-authority')
    fallback = Path(result['directory'])
    assert result['status'] == 'ready' and fallback.parent == tmp_path / '.dwg-skp-validation-authority'
    key = (fallback / 'key-v1').read_bytes()
    assert len(key) == 32 and not default.exists()
    job = tmp_path / 'job'
    assert receipts.record(job, 'full-review', {'version': 1})['valid']
    assert receipts.valid(job, 'full-review', {'version': 1})
    assert (fallback / 'key-v1').read_bytes() == key
    monkeypatch.setenv('DWG_SKP_VALIDATION_AUTHORITY', str(default))
    assert receipts.authority_status(prepare=True)['authority']['code'] == 'authority_key_create_unavailable'
