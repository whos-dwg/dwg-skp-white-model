"""Regression coverage for batch decision and opening preflight paths."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from dwg_semantic.core.primitives import json_sha256
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.geometry.data_contract import check_inputs
from dwg_semantic.recognition.annotation_bindings import opening_height_targets
from dwg_semantic.recognition.candidate_contract import role_records
from dwg_semantic.workflow.pipeline import main
from test_batch_d3b_triage_and_batch_cli import REASON, cli, clusters
from test_candidate_decision_draft import case
from test_source_queries import bind_saved


def test_scheme_summary_bounds_output_and_preserves_the_export(tmp_path, capsys):
    job, _, _, classification = case(tmp_path)
    system, = classification['automatic_plan']['facade_systems']
    form, = system['unresolved_faces']
    system['unresolved_faces'] = [{**form, 'id': f'frame:{i:04}'} for i in range(1200)]
    _write(job / 'classification.json', classification)
    result = cli(capsys, 'triage', job)
    cluster, = clusters(_read(Path(result['triage'])), 'scheme')
    patch = tmp_path / 'scheme.json'
    args = ['batch-decide', str(job), '--triage', result['triage'], '--cluster', cluster['cluster_id'],
            '--action', 'exclude-scheme', '--output-patch', str(patch), *REASON]
    assert main([*args, '--dry-run', '--summary']) == 0
    output = capsys.readouterr().out
    summary = json.loads(output)
    assert len(output.splitlines()) < 100
    assert summary['target_count'] == 1200
    assert summary['counts_by_action'] == {'exclude-scheme': 1200}
    assert summary['counts_by_cluster']['counts'] == {cluster['cluster_id']: 1200}
    assert summary['counts_by_layer']['counts'] == {'shape': 1200}
    assert summary['counts_by_family']['counts'] == {'curtain_accessory': 1200}
    assert summary['patch_file'] == str(patch)
    assert len(summary['sample_candidate_ids'] + summary['sample_source_ids']) == 10
    assert summary['truncated_count'] == 1191
    assert 'changes' not in summary['change_impact']
    assert {row['path'][1] for row in _read(patch)['edits']} == set(cluster['candidate_ids'])
    assert _read(patch)['selection'] == {'candidate_ids': cluster['candidate_ids'], 'source_ids': ['material:a']}
    full = cli(capsys, *args[:8], '--dry-run')
    assert full['target_ids'] == cluster['candidate_ids']
    assert full['source_ids'] == ['material:a']
    applied = cli(capsys, *args[:8], *REASON, '--apply', '--summary')
    assert 'patch_impact' not in applied and applied['job_inputs_modified']


def contour_case(tmp_path, capsys, *, invalid=None):
    job, document, decisions, classification = case(tmp_path)
    entity, = document['entities']
    document['entities'] = [{**entity, 'entity_id': 'definition:a', 'owner_block': 'Frame'}]
    document['resolved_instances'] = [{**entity, 'instance_path': 'frame/one', 'root_space': '*Model_Space'}]
    system, = classification['automatic_plan']['facade_systems']
    face, = system['unresolved_faces']
    if invalid == 'definition':
        face['source_entity_ids'] = ['definition:a']
    elif invalid == 'missing':
        face.pop('footprint')
    elif invalid == 'crossing':
        face['footprint'] = {'outer': [[0, 0], [100, 100], [0, 100], [100, 0]], 'holes': []}
    elif invalid == 'malformed':
        face['footprint'] = {'outer': [[0, 0], [100, 0]]}
    _write(job / 'document.json', document)
    _write(job / 'classification.json', classification)
    result = cli(capsys, 'triage', job)
    cluster, = clusters(_read(Path(result['triage'])), 'candidate')
    args = ('batch-decide', job, '--triage', result['triage'], '--cluster', cluster['cluster_id'],
            '--action', 'select-material', '--material', 'curtain_accessory',
            '--base-z-mm', 0, '--height-mm', 3300, *REASON)
    return job, document, decisions, classification, face, args


@pytest.mark.parametrize('mode', ['apply', 'export'])
def test_contour_batch_uses_exact_placed_geometry_and_material_reference(tmp_path, capsys, mode):
    job, document, decisions, classification, face, args = contour_case(tmp_path, capsys)
    path = job / 'source-composites.json'
    patch_file = tmp_path / 'contours.patch.json'
    result = cli(capsys, *args, '--dry-run', '--output-patch', patch_file)
    assert result['source_composites_count'] == 1
    assert not path.exists() and _read(job / 'decisions.json') == decisions
    patch = _read(patch_file)
    component = patch['source_composites'][face['id']]
    assert component['footprint'] == face['footprint']
    assert component['source_entity_ids'] == ['material:a']
    if mode == 'apply':
        receipt = cli(capsys, *args, '--apply')
    else:
        receipt = cli(capsys, 'edit-decisions', job, '--patch-json', patch_file)
    assert not receipt['approval_granted']
    assert _read(path)['components'] == [component]
    after = _read(job / 'decisions.json')
    assert after['object_overrides'][face['id']]['material_candidate_refs'] == [
        {'kind': 'source_composite_materials', 'id': component['id']}]
    form, = [row for row in role_records(document, classification, after, _read(path))
             if row['candidate_id'] == face['id']]
    assert form['role_state'] == 'adopted_via_material_candidates'
    assert _read(Path(receipt['audit_file']))['source_composites']['candidate_ids'] == [face['id']]
    current = cli(capsys, 'triage', job)
    scheme, = clusters(_read(Path(current['triage'])), 'scheme')
    update = list(args)
    update[3:6] = [current['triage'], '--cluster', scheme['cluster_id']]
    update[update.index('--height-mm') + 1] = 3400
    cli(capsys, *update, '--apply')
    assert _read(job / 'decisions.json')['object_overrides'][component['id']]['height_mm'] == 3400
    assert _read(path)['components'] == [component]


@pytest.mark.parametrize('invalid, message', [
    ('definition', '置入來源 ID'), ('missing', '輪廓'),
    ('crossing', '有效的有界材料域'), ('malformed', '有效的有界材料域')])
def test_contour_batch_rejects_unusable_geometry_or_definition_ids(tmp_path, capsys, invalid, message):
    job, _, before, _, _, args = contour_case(tmp_path, capsys, invalid=invalid)
    result = cli(capsys, *args, '--apply', code=2)
    assert message in result['message']
    assert _read(job / 'decisions.json') == before
    assert not (job / 'source-composites.json').exists()


def test_exported_contours_recheck_geometry_and_input_drift(tmp_path, capsys):
    job, _, before, _, face, args = contour_case(tmp_path, capsys)
    patch_file = tmp_path / 'contours.patch.json'
    cli(capsys, *args, '--output-patch', patch_file)
    patch = _read(patch_file)
    altered = deepcopy(patch)
    altered['source_composites'][face['id']]['footprint']['outer'][0][0] += 1
    _write(patch_file, altered)
    command = ('edit-decisions', job, '--patch-json', patch_file)
    assert '原始候選' in cli(capsys, *command, code=2)['message']
    _write(patch_file, patch)
    path = job / 'source-composites.json'
    _write(path, {})
    assert 'job_inputs_changed' in cli(capsys, *command, code=2)['message']
    assert _read(job / 'decisions.json') == before and _read(path) == {}


def test_contour_apply_rolls_back_recipe_when_decisions_cannot_publish(tmp_path, capsys, monkeypatch):
    from dwg_semantic.core import decision_audit

    job, _, before, _, _, args = contour_case(tmp_path, capsys)
    atomic_bytes = decision_audit.atomic_bytes

    def fail_decisions(path, content, **kwargs):
        if path.name == 'decisions.json':
            raise OSError('simulated failure before decision swap')
        return atomic_bytes(path, content, **kwargs)

    monkeypatch.setattr(decision_audit, 'atomic_bytes', fail_decisions)
    assert 'simulated failure' in cli(capsys, *args, '--apply', code=2)['message']
    assert _read(job / 'decisions.json') == before
    assert not (job / 'source-composites.json').exists()
    audit, = (job / 'decision-edits').glob('*.json')
    assert _read(audit)['publication'] == 'not_applied'


def test_opening_preflight_tracks_hosted_constituents_and_keeps_orphans():
    ring = {'outer': [[0, 0], [800, 0], [800, 200], [0, 200]], 'holes': []}
    ids = ['door-line', 'door-other', 'window-frame', 'orphan', 'unhosted-line', 'explicit']
    document = {'intake': {'units': 'mm', 'source_sha256': 'a' * 64},
                'entities': [{'entity_id': key, 'layer': 'OPEN', 'type': 'LINE'} for key in ids]}
    door = {'id': 'door', 'source_entity_ids': ['door-line'], 'source_ids': ['explicit'],
            'constituent_source_ids': ['door-other'], 'clearance_footprint': ring}
    window = {'id': 'window', 'source_entity_ids': ['window-frame'],
              'clearance_footprint': ring, 'status': 'plan_geometry_resolved'}
    unhosted = {'id': 'unhosted', 'source_entity_ids': ['unhosted-line'], 'status': 'host_review_required'}
    classification = {'automatic_plan': {'door_assemblies': [door, window, unhosted]}}
    decisions = {'source_sha256': 'a' * 64, 'layer_mapping': {'OPEN': {'category': 'opening'}},
                 'object_overrides': {'door': {'footprint_confirmed': True, 'height_mm': 2200},
                                      'explicit': {'category': 'opening', 'footprint': ring}}}
    targets = {row['id'] for row in opening_height_targets(document, classification, decisions, metadata_only=True)}
    assert targets == {'door', 'window', 'unhosted', 'orphan', 'unhosted-line', 'explicit'}
    issues = check_inputs(document, decisions, classification)['issues']
    assert {row['candidate_id'] for row in issues if row['code'] == 'opening_source_role_unresolved'} == {
        'window', 'unhosted'}
    assert {row['candidate_id'] for row in issues
            if row['code'] == 'height_requires_decision' and 'candidate_id' in row} == {
        'orphan', 'unhosted-line', 'explicit'}
    assert {key for row in issues if row['code'] == 'height_requires_decision'
            for key in row.get('source_entity_ids', [])} == {'orphan', 'unhosted-line', 'explicit'}


@pytest.mark.parametrize('preflight', [True, False])
def test_triage_groups_placed_windows_and_labels_saved_review(tmp_path, capsys, preflight):
    job, document, decisions, _ = case(tmp_path)
    entity, = document['entities']
    ids = [f'window:{i}' for i in range(7)]
    document['entities'].extend({**entity, 'entity_id': key, 'layer': 'WINDOW', 'original_layer': 'WINDOW',
                                 'instance_path': f'windows/{key}', 'handle': key} for key in ids)
    _write(job / 'document.json', document)
    openings = [{'id': f'assembly:{i}', 'source_entity_ids': [key], 'source_layer': 'WINDOW',
                 'width_mm': 200, 'status': 'plan_geometry_resolved',
                 'clearance_footprint': {'outer': [[0, 0], [800, 0], [800, 200], [0, 200]], 'holes': []}}
                for i, key in enumerate(ids)]
    _write(job / 'classification.json', {'automatic_plan': {'door_assemblies': openings}})
    bind_saved(job, {'groups': []}, blockers=[{'code': 'opening_source_role_unresolved',
                                                'candidate_id': row['id']} for row in openings])
    review_path = job / 'review.json'
    review = _read(review_path)
    review['preflight_only'] = preflight
    review['review_sha256'] = json_sha256({k: v for k, v in review.items() if k != 'review_sha256'})
    _write(review_path, review)
    result = cli(capsys, 'triage', job, '--summary', '--output', tmp_path / 'triage')
    data = _read(Path(result['triage']))
    group, = clusters(data, 'candidate')
    assert group['candidate_ids'] == [row['id'] for row in openings]
    assert group['source_ids'] == ids and group['count'] == 7
    assert data['blocker_stage'] == ('preflight' if preflight else 'post_assembly')
    assert result['active_blocker_count'] == 7
    heading = '前置檢查阻擋' if preflight else '組裝後阻擋'
    assert f'## {heading}' in Path(result['markdown']).read_text(encoding='utf-8')
    _write(job / 'decisions.json', {**decisions, 'description': 'revised decisions'})
    result = cli(capsys, 'triage', job, '--summary', '--output', tmp_path / 'triage')
    data = _read(Path(result['triage']))
    blocker, = clusters(data, 'blocker')
    assert result['blocker_basis'] == 'stale' and result['active_blocker_count'] == 0
    assert blocker['evidence_state'] == 'stale' and not blocker['active']
    assert f'## 歷史{heading}' in Path(result['markdown']).read_text(encoding='utf-8')


def test_schema_slabs_declares_tag_binding_and_derived_tag(capsys):
    result = cli(capsys, 'schema', 'slabs', '--json')
    assert any('tag_binding or derived_tag' in field for field in result['required'])
    assert any('allocated Tag name' in note for note in result['invariants'])
    assert any('nonempty, nonreserved tag and source_layer' in note for note in result['invariants'])
