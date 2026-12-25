"""Batch D-3B CLI contracts and transitions through audited decision edits."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from dwg_semantic.core.decision_edit import prepare_patch
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.geometry.data_contract import check_inputs
from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
from dwg_semantic.workflow.pipeline import main
from dwg_semantic.workflow.schema_catalog import SECTIONS, catalog
from dwg_semantic.workflow.source_review import source_report
from test_batch_d2_reuse_and_stair_closure import stair_case
from test_candidate_decision_draft import case as candidate_case
from test_underside_preflight import case as underside_case


REASON = ('--reason', 'Test review of exact objects', '--source-basis', 'Synthetic native lines')


def cli(capsys, *args, code=0):
    actual = main([str(arg) for arg in args])
    io = capsys.readouterr()
    assert actual == code, io.err
    return json.loads(io.out if code == 0 else io.err)


def clusters(data, kind):
    return [row for row in data['clusters'] if row['kind'] == kind]


def test_triage_compacts_and_preserves_exact_identities(tmp_path, capsys):
    job, doc, dec, cla = candidate_case(tmp_path)
    column = {**cla['automatic_plan']['facade_systems'][0]['unresolved_faces'][0],
              'id': 'column-B', 'category': 'column'}
    cla['automatic_plan']['columns'] = [column]
    cla['automatic_plan']['facade_systems'][0]['perimeter_audit'] = {'status': 'closed'}
    cla['automatic_plan']['facade_systems'].append({'id': 'system-B', 'sections': [],
                                                   'source_entity_ids': ['material:a'], 'status': 'open'})
    _write(job / 'classification.json', cla)
    raw = [{'code': 'source_uncovered', 'category': 'curtain', 'source_layer': 'shape',
            'field': f'items[{i}].source', 'source_entity_ids': ['material:a']}
           for i in range(4629)] + ['Legacy blocker']
    _write(job / 'review.json', {'blockers': raw})
    before = {p.name: p.read_bytes() for p in job.glob('*.json')}
    result = cli(capsys, 'triage', job, '--summary')
    assert result['triage'] is None and not (job / 'triage').exists()
    output = tmp_path / 'triage-output'
    result = cli(capsys, 'triage', job, '--output', output)
    data = _read(Path(result['triage']))
    a, b = clusters(data, 'scheme')
    assert a['closed_perimeter_status'] == 'closed'
    assert a['alternative_scheme_ids'] == [b['scheme_id']]
    assert a['entity_count'] == 1 and a['candidate_ids'] == ['form-A']
    assert {key for row in clusters(data, 'candidate') for key in row['candidate_ids']} == {'form-A', 'column-B'}
    assert sorted(row['count'] for row in clusters(data, 'blocker')) == [1, 4629]
    assert len((output / 'triage.md').read_text(encoding='utf-8').splitlines()) < 45
    assert not data['approval_granted'] and before == {p.name: p.read_bytes() for p in job.glob('*.json')}
    first = data['triage_digest']
    cli(capsys, 'triage', job, '--output', output)
    assert _read(output / 'triage.json')['triage_digest'] == first


def test_stair_evidence_template_and_selected_schema_validate(stair_case, tmp_path, capsys):
    job, doc, cla, dec, confirmed = stair_case
    identity, = dec['slabs']['stair_opening_bindings']
    dec['slabs']['stair_opening_bindings'] = {}
    _write(job / 'decisions.json', dec)
    data = _read(Path(cli(capsys, 'triage', job)['triage']))
    stair, = clusters(data, 'stair')
    assert stair['candidate_id'] == identity and len(stair['bbox_mm']) == 4
    assert 'west-jamb' in stair['source_wall_entity_ids']
    assert stair['intersecting_stair_flight_entity_ids']
    template = stair['approved_threshold_projection'][identity]
    assert template['closure_mode'] == confirmed['closure_mode']
    patch = catalog('approved_threshold_projection')['patch']
    patch['edits'][0]['path'][-1] = identity
    patch['edits'][0]['value'].update(confirmed)
    updated = bind_example(doc, dec, patch)
    assert not apply_standard_decisions(updated, cla, document=doc)
    assert all(s['openings'] for s in updated['slabs']['systems'])


def bind_example(doc, dec, patch):
    patch.update(source_sha256=doc['intake']['source_sha256'], expected_decisions_file_sha256='1' * 64)
    return prepare_patch(dec, patch, source_sha256=patch['source_sha256'],
                         decisions_file_sha256='1' * 64)[0]


def test_schema_examples_match_formal_patch_and_roof_contract(tmp_path, capsys):
    sections = cli(capsys, 'schema', 'all', '--json')
    assert set(sections) == set(SECTIONS)
    for section in sections.values():
        assert section['validators'] and section['required']
        prepare_patch({'source_sha256': '0' * 64, 'slabs': {'systems': [{}]}}, section['patch'],
                      source_sha256='0' * 64, decisions_file_sha256='0' * 64)
    job, doc, dec = underside_case(tmp_path)
    slab = sections['slabs']['patch']
    for edit in slab['edits']:
        if edit['path'][-1] in ('systems', 'derived_tag'):
            edit['value'] = deepcopy(dec['slabs'][edit['path'][-1]])
    edited = bind_example(doc, dec, slab)
    checked, packet = check_roof_inputs(doc, {}, edited, required=True)
    assert not checked['issues']
    report = source_report(job, tmp_path / 'report', underside=True)
    region, = _read(Path(report['underside_diagnostics']))['roof_regions']
    projection = sections['wall_under_roof']['patch']
    projection['edits'][-1]['value'][0].update(roof_component_ids=[region['ref']],
                                              source_entity_ids=region['source_entity_ids'],
                                              cap_z_mm=region['bottom_z_mm'])
    edited = bind_example(doc, edited, projection)
    assert not [row for row in check_inputs(doc, edited, {}, payload=packet['payload'])['issues']
                if row['state'] == 'error']


def test_batch_reference_export_apply_and_shared_layer(tmp_path, capsys):
    job, doc, dec, cla = candidate_case(tmp_path)
    form = cla['automatic_plan']['facade_systems'][0]['unresolved_faces'][0]
    cla['automatic_plan']['columns'] = [{**form, 'id': 'column-B', 'category': 'column'}]
    _write(job / 'classification.json', cla)
    report = source_report(job, tmp_path / 'report')
    report_args = ('--from-report', report['report'], '--layer', 'shape')
    action = ('--action', 'mark-reference')
    cli(capsys, 'batch-decide', job, *report_args, *action, '--dry-run', code=2)
    result = cli(capsys, 'triage', job, '--from-report', report['report'])
    data = _read(Path(result['triage']))
    scope = ('--triage', result['triage'], '--cluster', clusters(data, 'scheme')[0]['cluster_id'])
    patch_file = tmp_path / 'exact-patch.json'
    result = cli(capsys, 'batch-decide', job, *scope, '--action', 'exclude-scheme', *REASON,
                 '--dry-run', '--output-patch', patch_file)
    assert result['target_ids'] == ['form-A'] and result['change_impact']
    assert _read(job / 'decisions.json') == dec
    assert all(edit['path'][:2] == ['object_overrides', 'form-A'] for edit in _read(patch_file)['edits'])
    edited = cli(capsys, 'batch-decide', job, *scope, *action, *REASON, '--apply')
    current = _read(job / 'decisions.json')
    assert current['object_overrides']['form-A']['category'] == 'reference'
    assert 'column-B' not in current['object_overrides']
    assert current['layer_mapping'] == dec['layer_mapping']
    audit = _read(Path(edited['audit_file']))
    assert all('before' in row and 'after' in row for row in audit['changes'])
    assert 'job_inputs_changed' in cli(capsys, 'batch-decide', job, *scope, *action,
                                      '--dry-run', code=2)['message']


@pytest.mark.parametrize('name', ['source-composites.json', 'model.plan.json', 'classification.json'])
def test_triage_and_exported_patch_reject_drift(tmp_path, capsys, name):
    job, *_ = candidate_case(tmp_path)
    result = cli(capsys, 'triage', job)
    path = result['triage']
    cluster, = clusters(_read(Path(path)), 'candidate')
    patch = tmp_path / 'batch.json'
    args = ('batch-decide', job, '--triage', path, '--cluster', cluster['cluster_id'],
            '--action', 'mark-reference', *REASON)
    cli(capsys, *args, '--output-patch', patch)
    change = job / name
    if change.exists():
        change.write_bytes(change.read_bytes() + b'\n')
    else:
        _write(change, {})
    assert 'job_inputs_changed' in cli(capsys, *args, '--apply', code=2)['message']
    assert 'job_inputs_changed' in cli(capsys, 'edit-decisions', job, '--patch-json', patch, code=2)['message']


def test_material_and_opening_actions_are_exact(tmp_path, capsys):
    job, doc, dec, _ = candidate_case(tmp_path, unresolved=False)
    opening = {**doc['entities'][0], 'entity_id': 'clearance:1', 'handle': 'clearance-1',
               'layer': 'opening', 'original_layer': 'opening'}
    doc['entities'].append(opening)
    dec['layer_mapping']['opening'] = {'category': 'opening', 'base_z_mm': 0, 'height_mm': 2000,
                                      'footprint_confirmed': True}
    _write(job / 'document.json', doc)
    _write(job / 'decisions.json', dec)
    report = source_report(job, tmp_path / 'report')
    scope = ('batch-decide', job, '--from-report', report['report'])
    material = (*scope, '--action', 'select-material', '--material', 'column', '--family', 'columns',
                '--base-z-mm', '0', '--height-mm', '3000')
    assert cli(capsys, *material, '--dry-run')['target_count'] == 1
    cli(capsys, *material, '--reason', 'Exact test column', '--apply')
    assert _read(job / 'decisions.json')['object_overrides']['form-A']['height_mm'] == 3000
    fresh = source_report(job, tmp_path / 'report-after')
    cli(capsys, 'batch-decide', job, '--from-report', fresh['report'], '--action', 'set-opening-height',
        '--family', 'opening_source', '--sill-mm', '900', '--head-mm', '2100', *REASON, '--apply')
    override = _read(job / 'decisions.json')['object_overrides']['clearance:1']
    assert override['base_z_mm'] == 900 and override['height_mm'] == 1200


def test_underside_bound_patch_exact_region_and_boundary(tmp_path, capsys):
    job, _, dec = underside_case(tmp_path)
    result = cli(capsys, 'triage', job, '--include-underside')
    path = Path(result['triage'])
    data = _read(path)
    gap, = clusters(data, 'underside')
    partial, = clusters(data, 'partial_boundary')
    assert gap['count'] == 1 and gap['host_family'] == 'architectural_wall' and gap['bbox_mm']
    assert partial['source_ids'] == ['boundary:partial']
    base = ('underside-project', job, '--triage', path, '--cluster', gap['cluster_id'])
    cli(capsys, *base, '--roof-component-ids', 'upper', '--dry-run', code=2)
    args = (*base, '--target-slab-system', 'upper', '--boundary-reference-only', partial['cluster_id'], *REASON)
    patch = tmp_path / 'roof-patch.json'
    result = cli(capsys, *args, '--dry-run', '--output-patch', patch)
    assert result['target_count'] == 2 and result['change_impact']
    assert _read(job / 'decisions.json') == dec
    receipt = cli(capsys, *args, '--apply')
    assert _read(Path(receipt['audit_file']))['changes']
    decisions = _read(job / 'decisions.json')
    system = decisions['slabs']['systems'][0]
    assert system['extent'] == dec['slabs']['systems'][0]['extent']
    assert system['source_entity_ids'] == ['roof:edge']
    assert decisions['source_dispositions']['boundary:partial']['status'] == 'reference'
    projection, = decisions['wall_under_roof']['height_projection_regions']
    assert projection['roof_component_ids'][0]['kind'] == 'region'
    assert projection['cap_z_mm'] == 3237 and projection['source_entity_ids'] == ['roof:edge']
    assert 'job_inputs_changed' in cli(capsys, *args, '--dry-run', code=2)['message']


def test_use_formal_underside_draft_and_reject_approved_jobs(tmp_path, capsys):
    job, _, _ = underside_case(tmp_path)
    report = source_report(job, tmp_path / 'roof', underside=True)
    selection = ('--underside-draft', report['underside_draft'], '--all-resolvable',
                 '--target-slab-system', 'upper')
    preview = cli(capsys, 'underside-project', job, *selection, '--dry-run')
    assert preview['target_count'] == 1
    _write(job / 'approval.json', {'confirmation': 'test job locked'})
    assert 'revise' in cli(capsys, 'underside-project', job, *selection, *REASON, '--apply', code=2)['message']
    assert 'revise' in cli(capsys, 'batch-decide', job, '--from-report', report['report'],
                         '--action', 'mark-reference', *REASON, '--apply', code=2)['message']


def test_packaged_launchers_forward_all_commands(packaged_skills, tmp_path):
    core = packaged_skills / 'dwg-layered-skp'
    script = core / 'scripts/dwg_to_skp.py'
    manifest = _read(core / 'scripts/runtime-manifest.json')['files']
    for module in ('triage', 'batch_decisions', 'triage_cli', 'schema_catalog'):
        assert f'scripts/runtime/dwg_semantic/workflow/{module}.py' in manifest
    env = {**os.environ, 'PYTHONPATH': '', 'PYTHONIOENCODING': 'utf-8'}
    for command in ('triage', 'schema', 'batch-decide', 'underside-project'):
        result = subprocess.run([sys.executable, str(script), command, '--help'], cwd=tmp_path,
                                env=env, capture_output=True, encoding='utf-8', timeout=30)
        assert result.returncode == 0 and command in result.stdout, result.stderr
