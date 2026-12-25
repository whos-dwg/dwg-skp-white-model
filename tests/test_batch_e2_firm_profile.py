"""Reusable conventions retain no export-job geometry or entity identities."""

from copy import deepcopy
from pathlib import Path

import pytest
from shapely.geometry import box

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, encode_polygon
from dwg_semantic.core.workflow_io import _read, _write
from dwg_semantic.workflow.firm_profile import apply_firm_profile, export_firm_profile, validate_profile
from test_batch_d3b_triage_and_batch_cli import cli
from test_batch_e1_multi_plan_and_friction import line
from test_shared_job_workflow import fixture
from test_source_queries import bind_saved


def job_case(root, prefix, *, source=False, preflight=False):
    job, doc, decisions, _ = fixture(root, offset=(30039, 42208) if source else (99, 499), layer='Opaque')
    raw_id = f'{prefix}-wall'
    doc['entities'][0]['entity_id'] = raw_id
    layer_items = {
        'Annotations': ['annotation-a', 'annotation-b'], 'Guides': ['guide'], 'Opaque': ['auxiliary'],
        'Opening symbols': ['door-a', 'door-b'], 'Mixed graphics': ['mixed-a', 'mixed-b'],
        'Structure': ['column'], 'Variant': ['scheme-leaf'], 'Stairs': ['stair-leaf'],
        'Unique': ['new-layer'], 'Variable opening symbols': ['door-c', 'door-d'],
    }
    for layer, names in layer_items.items():
        doc['entities'].extend(line(f'{prefix}-{key}', layer, 23719 + index)
                               for index, key in enumerate(names))
    footprint = encode_polygon(box(30039, 42208, 30050, 42210))
    opening_candidates = [
        {'id': f'{prefix}-opening-{letter}', 'category': 'opening',
         'source_entity_ids': [f'{prefix}-door-{letter}'], 'clearance_footprint': footprint}
        for letter in 'abcd'
    ]
    column = {'id': f'{prefix}-column-candidate', 'category': 'column',
              'source_entity_ids': [f'{prefix}-column'], 'footprint': footprint}
    scheme = {'id': f'{prefix}-scheme-candidate', 'category': 'curtain_accessory',
              'source_entity_ids': [f'{prefix}-scheme-leaf'], 'footprint': footprint}
    stair = {'id': f'{prefix}-stair', 'source_entity_ids': [f'{prefix}-stair-leaf'],
             'locator_bounds_mm': [0, 0, 10, 10]}
    automatic = {'door_assemblies': opening_candidates, 'columns': [column],
                 'facade_systems': [{'id': f'{prefix}-scheme', 'source_entity_ids': scheme['source_entity_ids'],
                                     'sections': [], 'unresolved_faces': [scheme]}],
                 'slab_openings': {'stair_boundary_review_requests': [stair]}}
    classification = {'automatic_plan': automatic}
    decisions['object_overrides'] = overrides = {}
    if source:
        decisions['layer_mapping'].update({
            'Structure': {'category': 'column'}, 'Variant': {'category': 'exclude'},
            'Stairs': {'category': 'reference'}, 'Unique': {'category': None},
        })
        decisions['layer_overrides'] = {'Guides': {'role': 'exclude', 'reason': 'old-secret-guide 90003, 11007'}}
        for key, role in zip(('annotation-a', 'annotation-b', 'mixed-a', 'mixed-b'),
                             ('reference', 'reference', 'reference', 'curtain')):
            overrides[f'{prefix}-{key}'] = {'category': role, 'reason': f'Reviewed {prefix}-{key} at 30039, 42208'}
        for letter in 'abcd':
            overrides[f'{prefix}-opening-{letter}'] = {
                'category': 'opening', 'footprint_confirmed': True, 'base_z_mm': 100,
                'height_mm': 2100 if letter != 'd' else 1990, 'lintel_primary_source_layer': 'Opaque',
            }
        decisions['material_partition'] = {'enabled': True, 'priority_categories': ['column', 'architectural_wall'],
                                           'reason': f'Intersection near {raw_id}'}
        decisions['slabs'] = {'floor_to_floor_hint_mm': 3200, 'systems': [
            {'id': f'{prefix}-slab', 'default_thickness_mm': 240, 'extent': footprint,
             'source_entity_ids': [raw_id]}], 'stair_opening_bindings': {stair['id']: {'footprint': footprint}}}
    else:
        decisions['layer_mapping'] = {}
        overrides[f'{prefix}-opening-a'] = {'category': 'opening', 'footprint_confirmed': True}
    for name, value in [('document.json', doc), ('classification.json', classification), ('decisions.json', decisions)]:
        _write(job / name, value)
    if not (source or preflight):
        bind_saved(job, {'groups': []}, blockers=[
            {'code': 'missing_or_invalid_category', 'entity_id': f'{prefix}-{key}'}
            for key in ('annotation-a', 'annotation-b', 'guide', 'mixed-a', 'scheme-leaf', 'stair-leaf', 'new-layer')
        ] + [{'code': 'unresolved_footprint', 'entity_id': raw_id},
             {'code': 'opening_source_role_unresolved', 'candidate_id': f'{prefix}-opening-b'}])
    return job, doc, decisions


@pytest.fixture
def exported(tmp_path):
    job, _, _ = job_case(tmp_path / 'source', 'old-secret', source=True)
    path = tmp_path / 'conventions.json'
    report = export_firm_profile(job, path, name='Example conventions')
    return path, report


def test_export_only_reusable_conventions(exported):
    path, report = exported
    profile = _read(path)
    validate_profile(profile)
    assert report['layer_count'] == 8
    assert profile['profile_name'] == 'Example conventions'
    assert {key: value['role'] for key, value in profile['layer_dispositions'].items()} == {
        'Annotations': 'reference', 'Guides': 'exclude', 'Opaque': 'architectural_wall', 'Opening symbols': 'opening',
        'Stairs': 'reference', 'Structure': 'column', 'Variable opening symbols': 'opening', 'Variant': 'exclude',
    }
    assert profile['mixed_layer_notes']['Mixed graphics']['observed_roles'] == ['curtain', 'reference']
    assert list(profile['opening_height_conventions']) == ['Opening symbols']
    assert profile['opening_height_conventions']['Opening symbols']['height_mm'] == 2100
    assert profile['opening_height_conventions']['Opening symbols']['lintel_primary_source_layer'] == 'Opaque'
    assert profile['slab_notes'] == {'default_thickness_mm': 240, 'floor_to_floor_hint_mm': 3200}
    data = path.read_text(encoding='utf-8')
    for value in ('old-secret', '30039', '42208', '90003', 'source_entity_ids', 'footprint', 'systems',
                  'stair_opening_bindings', 'source_sha256'):
        assert value not in data


def test_export_cli_uses_job_folder_name(tmp_path, capsys):
    job, _, _ = job_case(tmp_path / 'source', 'old-secret', source=True)
    output = tmp_path / 'export.json'
    assert cli(capsys, 'profile', 'export', job, '--output', output)['profile_name'] == job.name
    assert _read(output)['schema'] == 'dwg-firm-profile-v1'


def test_export_uses_active_domain_decisions(tmp_path, capsys):
    job, document, decisions, _ = fixture(tmp_path / 'private-source', layer='Opaque')
    document['entities'] += [
        line('active-door', 'Openings'), line('active-symbol', 'Openings'),
        line('other-wall', 'Opaque', 32517), line('other-door', 'Openings', 32517),
        line('third-wall', 'Opaque', 32519), line('out-of-scope', 'Other drawing', 32519),
    ]
    domains = [
        {'id': f'private-domain-{i}', 'source': 'fixture',
         'bbox': {'min': {'x': 0, 'y': i}, 'max': {'x': 10, 'y': i + 1}},
         'source_entity_ids': ids, 'entity_count': len(ids)}
        for i, ids in enumerate((['material:a', 'active-door', 'active-symbol'],
                                 ['other-wall', 'other-door'], ['third-wall', 'out-of-scope']))
    ]
    classification = {'audits': {'plan_domains': domains}, 'automatic_plan': {'wall_materials': [
        {'id': 'private-candidate', 'category': 'architectural_wall', 'source_entity_ids': ['other-wall']}
    ]}}
    decisions['object_overrides'] = {
        'active-door': {'category': 'opening'},
        'active-symbol': {'category': 'reference', 'reason': 'Reviewed symbol within the retained domain'},
    }
    for name, value in [('document.json', document), ('classification.json', classification), ('decisions.json', decisions)]:
        _write(job / name, value)
    triage = cli(capsys, 'triage', job)['triage']
    cluster, = [row for row in _read(Path(triage))['clusters'] if row.get('plan_domain_id') == domains[0]['id']]
    receipt = cli(capsys, 'batch-decide', job, '--triage', triage, '--action', 'select-plan-domain',
                  '--cluster', cluster['cluster_id'], '--reason', 'Reviewed extent', '--apply')
    audit, = _read(Path(receipt['audit_file']))['batch_operations']
    assert audit['action'] == 'select-plan-domain'
    assert audit['candidate_ids'] == ['private-candidate']
    assert not (job / 'approval.json').exists()

    output = tmp_path / 'profile.json'
    export_firm_profile(job, output, name='Reviewed conventions')
    profile = _read(output)
    validate_profile(profile)
    assert {layer: row['role'] for layer, row in profile['layer_dispositions'].items()} == {
        'Opaque': 'architectural_wall'}
    assert {layer: row['observed_roles'] for layer, row in profile['mixed_layer_notes'].items()} == {
        'Openings': ['opening', 'reference']}
    text = output.read_text(encoding='utf-8')
    assert all(value not in text for value in ('private-', 'material:a', 'active-door', '32517', 'source.dwg'))


def test_preflight_exact_layer_dispositions_use_editable_undecided_sources(tmp_path, capsys, exported):
    profile = _read(exported[0])
    profile['layer_dispositions'] = {layer: row for layer, row in profile['layer_dispositions'].items()
                                     if row['role'] in {'reference', 'exclude'}}
    profile['layer_dispositions']['Mixed graphics'] = {'role': 'exclude', 'reason': 'Conflicting convention'}
    profile['layer_dispositions']['Already assigned'] = {'role': 'reference', 'reason': 'Firm convention'}
    profile['opening_height_conventions'] = {}
    profile_path = tmp_path / 'ref-profile.json'
    _write(profile_path, profile)

    job, doc, decisions = job_case(tmp_path / 'target', 'target', preflight=True)
    doc['entities'].extend([
        {**line('target-paper', 'Annotations'), 'owner_block': '*Paper_Space'},
        {**line('target-container', 'Annotations'), 'type': 'INSERT', 'handle': 'block'},
        {**line('target-alias', 'Annotations'), 'handle': 'unique-handle'},
        line('target-case', 'annotations'), line('target-declared', 'Guides'),
        line('target-mapped', 'Already assigned'), line('target-candidate-leaf', 'Annotations'),
    ])
    doc['resolved_instances'] = [
        {**line('target-leaf', '0'), 'effective_layer': 'Annotations', 'instance_path': 'block'},
    ]
    before_overrides = decisions['object_overrides']
    before_overrides.update({
        'target-annotation-a': {'category': 'reference', 'reason': 'Explicit role already recorded'},
        'unique-handle': {'category': 'reference', 'reason': 'Existing handle decision'},
        'target-column-candidate': {'category': 'reference', 'reason': 'Existing candidate decision'},
    })
    decisions['layer_mapping']['Already assigned'] = {'category': 'exclude'}
    decisions['source_dispositions'] = {'target-declared': {'status': 'exclude', 'reason': 'Reviewed separately'}}
    classification = _read(job / 'classification.json')
    classification['automatic_plan']['columns'][0]['source_entity_ids'].append('target-candidate-leaf')
    _write(job / 'classification.json', classification)
    _write(job / 'document.json', doc)
    _write(job / 'decisions.json', decisions)
    before_hash = digest_file(job / 'decisions.json')
    triage = cli(capsys, 'triage', job)['triage']
    assert not (job / 'model.plan.json').exists()
    assert all(row.get('code') != 'missing_or_invalid_category' for row in _read(Path(triage))['clusters'])

    output = tmp_path / 'preflight.patch.json'
    preview = cli(capsys, 'profile', 'apply', job, '--profile', profile_path, '--triage', triage,
                  '--dry-run', '--output-patch', output)
    assert preview['matched_clusters'] == []
    assert preview['matched_source_layers'] == [
        {'layer': 'Annotations', 'role': 'reference', 'source_count': 2},
        {'layer': 'Guides', 'role': 'exclude', 'source_count': 1},
    ]
    assert (preview['matched_layer_count'], preview['matched_source_count'], preview['matched_candidate_count']) == (2, 3, 0)
    patch = _read(output)
    expected = {'target-annotation-b', 'target-guide', 'target-leaf'}
    assert patch['selection'] == {'candidate_ids': [], 'source_ids': sorted(expected)}
    assert {edit['path'][1] for edit in patch['edits']} == expected
    assert patch['expected_decisions_file_sha256'] == before_hash == digest_file(job / 'decisions.json')
    assert patch['source_sha256'] == doc['intake']['source_sha256']
    assert patch['job_input_binding'] == _read(Path(triage))['job_input_binding']
    assert all(value not in str(patch['edits']) for value in ('old-secret', '30039', '42208', 'source.dwg'))
    assert not preview['approval_granted'] and not (job / 'decision-edits').exists()
    receipt = cli(capsys, 'edit-decisions', job, '--patch-json', output)
    assert receipt['status'] == 'draft_edited_review_required'
    audit = _read(Path(receipt['audit_file']))
    assert audit['selection'] == patch['selection'] and audit['batch_operations'] == patch['batch_operations']
    assert all(not row['cluster_ids'] for row in audit['batch_operations'])
    updated = _read(job / 'decisions.json')
    assert {key: updated['object_overrides'][key]['category'] for key in expected} == {
        'target-annotation-b': 'reference', 'target-guide': 'exclude', 'target-leaf': 'reference'}
    assert all(updated['object_overrides'][key] == row for key, row in before_overrides.items())
    assert updated['layer_mapping'] == decisions['layer_mapping']
    assert updated['source_dispositions'] == decisions['source_dispositions']
    assert 'material_partition' not in updated and not (job / 'approval.json').exists()


@pytest.mark.parametrize(('section', 'key', 'value'), [
    (None, 'schema', 'other-version'), (None, 'source_entity_ids', ['old']),
    ('slab_notes', 'footprint', {'outer': [[1, 2]]}), ('slab_notes', 'coordinates', [1, 2]),
    ('slab_notes', 'floor_to_floor_hint_mm', [1, 2]), ('slab_notes', 'default_thickness_mm', True),
    ('opening_height_conventions', 'Opening symbols', {'sill_mm': [0, 100], 'height_mm': 2100, 'reason': 'x'}),
    ('layer_dispositions', 'Opaque', {'role': 'slab', 'reason': 'x'}),
    ('layer_dispositions', 'Opaque', {'role': {'x': 9}, 'reason': 'x'}),
    ('material_partition_convention', 'requires_explicit_confirmation', False),
])
def test_profile_rejects_geometry_unknown_fields_and_invalid_values(exported, section, key, value):
    profile = _read(exported[0])
    (profile[section] if section else profile)[key] = value
    with pytest.raises(WorkflowError):
        validate_profile(profile)


@pytest.mark.parametrize('direct', [False, True])
def test_applied_patch_audit_uses_only_target_ids(tmp_path, capsys, exported, direct):
    profile_path, _ = exported
    job, doc, before = job_case(tmp_path / 'target', 'target')
    triage = Path(cli(capsys, 'triage', job)['triage'])
    output = tmp_path / 'target.patch.json'
    args = ('profile', 'apply', job, '--profile', profile_path, '--triage', triage)
    preview = cli(capsys, *args)
    draft = cli(capsys, *args, '--dry-run', '--output-patch', output)
    assert preview['patch'] == draft['patch'] == _read(output)
    patch = draft['patch']
    assert patch['source_sha256'] == doc['intake']['source_sha256']
    assert patch['job_input_binding'] == _read(triage)['job_input_binding']
    assert set(patch['selection']['candidate_ids']) == {
        'target-opening-a', 'target-opening-b', 'target-opening-c', 'target-opening-d', 'target-column-candidate'}
    assert set(patch['selection']['source_ids']) == {
        'target-annotation-a', 'target-annotation-b', 'target-guide', 'target-wall', 'target-column',
        'target-door-a', 'target-door-b', 'target-door-c', 'target-door-d'}
    assert 'old-secret' not in str(patch)
    assert {'scheme', 'stair'} <= {row['kind'] for row in draft['unmatched_clusters']}
    assert {'Mixed graphics', 'Unique'} <= {row['layer_or_family'] for row in draft['unmatched_clusters']}
    assert 'Mixed graphics' in draft['skipped_mixed_layers']
    assert {'material_partition_convention', 'slab_notes'} == draft['suggested_conventions'].keys()
    assert before == _read(job / 'decisions.json') and not (job / 'decision-edits').exists()
    if direct:
        receipt = cli(capsys, *args, '--apply', '--include-material-partition',
                      '--reason', 'Reviewed standard priority', '--summary')
        assert set(receipt['patch']) == {'target_count', 'edit_count', 'changed_path_count', 'pending_issue_count'}
        assert receipt['unmatched_clusters_count'] >= len(receipt['unmatched_clusters'])
        assert 'material_partition_convention' not in receipt['suggested_conventions']
    else:
        receipt = cli(capsys, 'edit-decisions', job, '--patch-json', output)
    result = _read(job / 'decisions.json')
    assert not (job / 'approval.json').exists() and 'slabs' not in result
    assert ('material_partition' in result) == direct
    if direct:
        assert result['material_partition']['priority_categories'] == ['column', 'architectural_wall']
    edits = result['object_overrides']
    assert edits['target-wall']['category'] == 'architectural_wall'
    assert edits['target-column-candidate']['category'] == 'column'
    assert edits['target-guide']['category'] == 'exclude'
    assert edits['target-opening-a']['height_mm'] == edits['target-opening-b']['height_mm'] == 2100
    assert edits['target-opening-b'].get('footprint_confirmed') is None
    assert all('footprint' not in row for row in edits.values())
    audit = _read(Path(receipt['audit_file']))
    assert audit['batch_operations'] and audit['selection'] == patch['selection']
    assert 'Firm profile Example conventions (sha256 ' in audit['reason']
    cli(capsys, *args, '--apply', code=2)
    assert len(list((job / 'decision-edits').glob('*.json'))) == 1


def test_no_match_and_output_guard_are_read_only(tmp_path, capsys, exported):
    profile_path, _ = exported
    job, _, before = job_case(tmp_path / 'target', 'target')
    triage = Path(cli(capsys, 'triage', job)['triage'])
    with pytest.raises(WorkflowError, match='獨立輸出檔'):
        apply_firm_profile(job, profile_path, triage, output_patch=job / 'approval.json', apply=True)
    profile = deepcopy(_read(profile_path))
    profile.update(layer_dispositions={}, opening_height_conventions={})
    _write(profile_path, profile)
    result = apply_firm_profile(job, profile_path, triage, apply=True)
    assert result['patch'] is None and not result['job_inputs_modified']
    assert _read(job / 'decisions.json') == before
    assert not (job / 'approval.json').exists() and not (job / 'decision-edits').exists()


def test_target_conflicts_and_foreign_triage_stay_pending(tmp_path, capsys, exported):
    profile_path, _ = exported
    job, _, before = job_case(tmp_path / 'target', 'target')
    before['object_overrides']['target-opening-a']['base_z_mm'] = 0
    before['object_overrides']['target-annotation-b'] = {'category': 'exclude'}
    before['object_overrides']['target-annotation-a'] = {'category': 'reference'}
    _write(job / 'decisions.json', before)
    triage = Path(cli(capsys, 'triage', job)['triage'])
    result = apply_firm_profile(job, profile_path, triage)
    assert 'target-opening-a' not in result['patch']['selection']['candidate_ids']
    assert 'Annotations' in result['skipped_mixed_layers']
    assert not {'target-annotation-a', 'target-annotation-b'} & set(result['patch']['selection']['source_ids'])
    other, _, _ = job_case(tmp_path / 'other', 'different')
    with pytest.raises(WorkflowError, match='job_inputs_changed'):
        apply_firm_profile(other, profile_path, triage)
