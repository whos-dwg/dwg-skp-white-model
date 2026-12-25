"""G3 L2: adoption, typed bottom refs and real workflow early exits; no native apps."""
from copy import deepcopy
from unittest.mock import patch
import json

import pytest

from dwg_semantic.annotation_bindings import opening_height_targets, resolve_opening_heights, OPENING_HEIGHT_SCHEMA
from dwg_semantic.data_contract import check_inputs
from dwg_semantic.workflow_io import _write, _read, digest_file, WorkflowError
from test_shared_job_workflow import fixture


def codes(result):
    return {r['code'] for r in result['issues']}


def opening_case(tmp_path, *, adopted=True, reference=True):
    job, doc, dec, polygon = fixture(tmp_path, layer='DOOR')
    doc['entities'][0]['entity_id'] = 's::leaf'
    dec['layer_mapping']['DOOR'] = {'category': 'reference' if reference else 'opening',
        'reason': 'Source role reviewed', 'footprint_confirmed': True}
    dec['object_overrides'] = {}
    if adopted:
        dec['object_overrides']['family'] = {'category': 'opening', 'footprint_confirmed': True,
                                            'reason': 'Exact reviewed physical family'}
    candidate = {'id': 'family', 'source_entity_ids': ['s::leaf'], 'source_layer': 'DOOR',
        'clearance_footprint': {'outer': [[0, 0], [1800, 0], [1800, 175], [0, 175]], 'holes': []}}
    cla = {'automatic_plan': {'door_assemblies': [candidate]}}
    dec['opening_annotation_bindings'] = {'schema': OPENING_HEIGHT_SCHEMA, 'conventions': [], 'bindings': []}
    for name, value in [('document', doc), ('decisions', dec), ('classification', cla)]:
        _write(job / (name + '.json'), value)
    return job, doc, dec, cla


def test_unused_reference_is_audited_without_height_or_new_override(tmp_path):
    _, doc, dec, cla = opening_case(tmp_path, adopted=False)
    targets = opening_height_targets(doc, cla, dec)
    updated, audit = resolve_opening_heights(doc, targets, dec)
    assert audit['all_pass'] and audit['coverage'][0]['status'] == 'reference_unused'
    assert updated['object_overrides'] == {} and not check_inputs(doc, dec, cla)['issues']


def test_unknown_role_stays_pending_even_when_candidate_layer_looks_reference(tmp_path):
    _, doc, dec, cla = opening_case(tmp_path, adopted=False)
    doc['entities'][0]['layer'] = 'UNDECIDED'
    doc['entities'][0]['original_layer'] = 'UNDECIDED'
    targets = opening_height_targets(doc, cla, dec, metadata_only=True)
    _, audit = resolve_opening_heights(doc, targets, dec)
    assert targets[0]['adoption_status'] == 'role_unresolved'
    assert 'opening_source_role_unresolved' in codes(audit)
    assert 'opening_height_coverage_missing' not in codes(audit)
    assert 'opening_source_role_unresolved' in codes(check_inputs(doc, dec, cla))


def test_adopted_family_wins_over_reference_sources_and_missing_height_blocks(tmp_path):
    _, doc, dec, cla = opening_case(tmp_path)
    targets = opening_height_targets(doc, cla, dec)
    assert len(targets) == 1 and targets[0]['adoption_status'] == 'adopted'
    assert 'opening_height_coverage_missing' in codes(resolve_opening_heights(doc, targets, dec)[1])
    assert 'opening_height_coverage_missing' in codes(check_inputs(doc, dec, cla))
    dec['object_overrides']['family'].update(height_mm=2137, base_z_mm=57)
    assert resolve_opening_heights(doc, opening_height_targets(doc, cla, dec), dec)[1]['all_pass']
    assert not check_inputs(doc, dec, cla)['issues']


def test_explicit_raw_opening_and_source_override_remain_targets(tmp_path):
    _, doc, dec, _ = opening_case(tmp_path, adopted=False)
    dec['object_overrides']['s::leaf'] = {'category': 'opening', 'footprint_confirmed': True,
        'height_mm': 1907, 'base_z_mm': 41, 'reason': 'Explicit raw opening'}
    targets = opening_height_targets(doc, {}, dec)
    assert [t['id'] for t in targets] == ['s::leaf']
    _, audit = resolve_opening_heights(doc, targets, dec)
    assert audit['all_pass'] and audit['coverage'][0]['height_mm'] == 1907


def bind_note(doc, dec):
    doc['entities'].append({'entity_id': 's::note', 'type': 'TEXT', 'owner_block': '*Model_Space',
        'layer': 'NOTES', 'text': 'H=2137mm'})
    cfg = dec['opening_annotation_bindings']
    cfg['conventions'] = [{'id': 'height', 'pattern': r'H=(?P<value>\d+)(?P<unit>mm)', 'meaning': 'clear_height'}]
    cfg['bindings'] = [{'id': 'b', 'annotation_source_id': 's::note', 'convention_id': 'height',
        'target_ids': ['family'], 'reference_z_mm': 57, 'policy': 'follow_source',
        'relation': {'kind': 'explicit_source_scope', 'reason': 'Exact source and scope'}}]


@pytest.mark.parametrize('error', ['token', 'unit', 'datum', 'target', 'scope', 'policy', 'measured_scope', 'leader_scope'])
def test_binding_errors_stop_before_geometry(tmp_path, error):
    _, doc, dec, cla = opening_case(tmp_path)
    bind_note(doc, dec)
    assert not check_inputs(doc, dec, cla)['issues']
    cfg = dec['opening_annotation_bindings']
    if error == 'token': doc['entities'][-1]['text'] = 'OTHER'
    if error == 'unit': cfg['conventions'][0]['pattern'] = r'H=(?P<value>\d+)mm'
    if error == 'datum': cfg['bindings'][0].pop('reference_z_mm')
    if error == 'target': cfg['bindings'][0]['target_ids'] = ['s::leaf']
    if error == 'scope': cfg['bindings'][0]['relation'].pop('reason')
    if error == 'policy': cfg['bindings'][0]['policy'] = 'guess'
    if error == 'measured_scope': cfg['bindings'][0]['relation']['kind'] = 'measured_width_and_scope'
    if error == 'leader_scope': cfg['bindings'][0]['relation']['kind'] = 'leader_attachment'
    with patch('dwg_semantic.modeling._footprint', side_effect=AssertionError('metadata only')):
        result = check_inputs(doc, dec, cla)
    assert result['status'] == 'blocked'


def roof_case(tmp_path):
    job, doc, dec, _ = fixture(tmp_path)
    slab = {'id': 'cell:upper', 'category': 'slab', 'slab_system_id': 'upper',
        'slab_role': 'overhead_slab', 'base_z_mm': 3200, 'source_entity_ids': ['material:a']}
    payload = {'groups': [{'id': 'whole:upper', 'category': 'slab', 'mode': 'boundary_mesh',
        'slab_system_id': 'upper', 'construction_cells': [slab]}]}
    dec['slabs'] = {'systems': [{'id': 'upper', 'role': 'overhead'}]}
    dec['wall_under_roof'] = {'height_projection_regions': [{'id': 'projection',
        'footprint': {'outer': [[0,0],[1,0],[1,1],[0,1]], 'holes': []},
        'roof_component_ids': [{'kind': 'region', 'system_id': 'upper', 'component_id': 'cell:upper'}],
        'cap_z_mm': 3200, 'source_entity_ids': ['material:a']}]}
    return job, doc, dec, payload


@pytest.mark.parametrize('error,expected', [
    ('valid', None), ('shell', 'roof_region_reference_invalid'), ('system', 'roof_region_reference_invalid'),
    ('stale', 'roof_region_reference_invalid'), ('ambiguous', 'roof_region_reference_invalid'),
    ('floor', 'roof_region_role_invalid'), ('bottom', 'roof_region_bottom_mismatch'),
    ('source', 'roof_region_source_mismatch')])
def test_typed_bottom_refs_use_actual_regions_roles_sources_and_bottom(tmp_path, error, expected):
    _, doc, dec, payload = roof_case(tmp_path)
    row = dec['wall_under_roof']['height_projection_regions'][0]
    if error == 'shell': row['roof_component_ids'] = [{'kind': 'shell', 'system_id': 'upper', 'component_id': 'whole:upper'}]
    if error == 'system': row['roof_component_ids'] = [{'kind': 'system', 'system_id': 'upper'}]
    if error == 'stale': row['roof_component_ids'] = ['old-region']
    if error == 'ambiguous':
        row['roof_component_ids'] = ['cell:upper']
        payload['groups'].append(deepcopy(payload['groups'][0]['construction_cells'][0]))
    if error == 'floor': dec['slabs']['systems'][0]['role'] = 'floor'
    if error == 'bottom': row['cap_z_mm'] = 3400
    if error == 'source': payload['groups'][0]['construction_cells'][0]['source_entity_ids'] = ['other']
    result = check_inputs(doc, dec, {}, payload=payload)
    if expected:
        assert expected in codes(result)
        issue = next(r for r in result['issues'] if r['code'] == expected)
        assert issue['field'] and issue['next_step'] and issue['expected_kind'] == 'region'
    else:
        assert not result['issues']


@pytest.mark.parametrize('choice,expected', [('undecided', 'composite_role_requires_decision'), ('adopted', None),
    ('reference', None), ('all-reference', 'automatic_material_has_only_reference_sources')])
def test_composite_roles_are_checked_before_contour_construction(tmp_path, choice, expected):
    _, doc, dec, _ = fixture(tmp_path)
    dec['layer_mapping']['供應者材料甲'] = {'category': 'reference', 'reason': 'Source draft reference'}
    row = {'id': 'extra', 'category': 'architectural_wall', 'source_entity_ids': ['material:a']}
    recipe = {'schema': 'dwg-source-composites-v1', 'source_sha256': doc['intake']['source_sha256'], 'components': [row]}
    if choice != 'undecided':
        dec['object_overrides'] = {'extra': {'category': 'reference' if choice == 'reference' else 'architectural_wall',
            'footprint_confirmed': True, 'height_mm': 3107, 'reason': 'Exact reviewed supplemental role'}}
    if choice == 'all-reference':
        dec['object_overrides']['material:a'] = {'category': 'reference', 'reason': 'Exact source remains reference'}
    result = check_inputs(doc, dec, {}, composites=recipe, extra_candidate_ids=['extra'])
    assert expected in codes(result) if expected else not result['issues']


@pytest.mark.parametrize('entry', ['review', 'prepare-base'])
def test_formal_entry_known_height_block_has_zero_expensive_calls(tmp_path, capsys, entry):
    from dwg_semantic.pipeline import main
    job, _, _, _ = opening_case(tmp_path)
    args = [entry, str(job)]
    if entry == 'prepare-base': args += ['--output', str(tmp_path / 'base.json')]
    with patch('dwg_semantic.base_assembly.assemble_building_base') as assembly, \
         patch('dwg_semantic.base_assembly.verify_assembly_recipe') as replay, \
         patch('dwg_semantic.native_preflight.prepare_review_geometry') as conditioning, \
         patch('dwg_semantic.native_preflight.probe_native_geometry') as sdk, \
         patch('dwg_semantic.classifier.attach_automatic_plan') as recognition:
        assert main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'blocked'
    assert assembly.call_count == replay.call_count == conditioning.call_count == sdk.call_count == recognition.call_count == 0


def test_valid_prepare_base_reaches_original_assembly_validation(tmp_path):
    from dwg_semantic.base_assembly import prepare_base_job, assemble_building_base
    job, _, _, _ = fixture(tmp_path)
    with patch('dwg_semantic.base_assembly.assemble_building_base', wraps=assemble_building_base) as assembly:
        result = prepare_base_job(job, job / 'prepared-building-base.plan.json')
    assert result['status'] == 'ready_for_review' and assembly.call_count == 1
    assert _read(job / 'prepared-building-base.plan.json')['groups']
    assert not (job / 'approval.json').exists()


def test_invalid_revision_patch_rejected_before_publish_or_replay(tmp_path):
    from dwg_semantic.pipeline import revise_job
    job, _, dec, payload = roof_case(tmp_path)
    _write(job / 'decisions.json', dec)
    _write(job / 'model.plan.json', payload)
    edit = {'schema': 'dwg-job-decision-patch-v1', 'source_sha256': dec['source_sha256'],
        'expected_decisions_file_sha256': digest_file(job / 'decisions.json'), 'reason': 'Synthetic wrong type',
        'edits': [{'op': 'set', 'path': ['wall_under_roof', 'height_projection_regions', 0, 'roof_component_ids'],
                   'value': [{'kind': 'system', 'system_id': 'upper'}]}]}
    _write(tmp_path / 'patch.json', edit)
    before = (job / 'decisions.json').read_bytes()
    with patch('dwg_semantic.base_assembly.assemble_building_base') as assembly:
        with pytest.raises(WorkflowError) as caught:
            revise_job(job, tmp_path / 'revised', decisions_patch=tmp_path / 'patch.json')
    assert assembly.call_count == 0 and not (tmp_path / 'revised').exists()
    assert before == (job / 'decisions.json').read_bytes() and caught.value.issues


def test_typed_region_is_accepted_by_actual_roof_engine_and_audit_is_canonical():
    from test_wall_under_roof import wall, roof, config, projection, rectangle
    from dwg_semantic.wall_under_roof import resolve_walls_under_roof
    rc = roof('upper', shape=rectangle(x=2000), slab_system_id='system:upper')
    region = projection(roof_id='upper')
    region['roof_component_ids'] = [{'kind': 'region', 'system_id': 'system:upper', 'component_id': 'upper'}]
    result = resolve_walls_under_roof([wall()], [rc], config(uncovered_policy='height_projection_regions',
        require_projected_coverage=True, height_projection_regions=[region]))
    assert not result['blockers'] and result['audit']['height_projection_regions'][0]['roof_component_ids'] == ['upper']


@pytest.mark.parametrize('entry', ['review', 'prepare-base'])
def test_actual_slab_region_stage_rejects_stale_ids_before_building(tmp_path, capsys, entry):
    from dwg_semantic.pipeline import main
    from dwg_semantic.slab_modeling import prepare_slabs
    job, doc, dec, _ = fixture(tmp_path)
    dec['slabs'] = {'enabled': True, 'confirmed_scope': True, 'floor_datum_m': 0,
        'derived_tag': {'tag': 'RC', 'source_layer': 'RC', 'kind': 'derived'},
        'systems': [{'id': 'upper', 'role': 'overhead', 'default_top_z_mm': 3400, 'default_thickness_mm': 200,
                     'extent': {'outer': [[0, 0], [1800, 0], [1800, 175], [0, 175]], 'holes': []}}]}
    dec['wall_under_roof'] = {'height_projection_regions': [{'id': 'P', 'roof_component_ids': ['stale'],
        'footprint': {'outer': [[0,0],[1800,0],[1800,175],[0,175]], 'holes': []},
        'source_entity_ids': ['material:a'], 'cap_z_mm': 3200}]}
    _write(job / 'decisions.json', dec)
    args = [entry, str(job)]
    if entry == 'prepare-base': args += ['--output', str(tmp_path / 'out.json')]
    with patch('dwg_semantic.slab_modeling.prepare_slabs', wraps=prepare_slabs) as slabs, \
         patch('dwg_semantic.base_assembly.assemble_building_base') as assembly, \
         patch('dwg_semantic.base_assembly.verify_assembly_recipe') as replay, \
         patch('dwg_semantic.native_preflight.prepare_review_geometry') as conditioning, \
         patch('dwg_semantic.native_preflight.probe_native_geometry') as sdk:
        assert main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert 'roof_region_reference_invalid' in {r['code'] for r in result.get('issues', result.get('blockers', []))}
    assert slabs.call_count == 1 and assembly.call_count == replay.call_count == conditioning.call_count == sdk.call_count == 0


def test_legal_review_reaches_sdk_but_blocked_payload_does_not(tmp_path):
    from dwg_semantic.pipeline import review_job, _draft_payload
    job, _, _, _ = fixture(tmp_path / 'legal')
    def sdk_result(*args):
        return {'schema': 'dwg-native-preflight-v1', 'available': False, 'status': 'unavailable', 'checks': []}
    with patch('dwg_semantic.native_preflight.probe_native_geometry', side_effect=sdk_result) as sdk, \
         patch('dwg_semantic.change_impact.native_identity', return_value={'available': False}):
        result = review_job(job)
    assert sdk.call_count == 1
    job, doc, dec, _ = fixture(tmp_path / 'blocked')
    payload = _draft_payload(doc, {}, dec)
    payload['blockers'].append({'code': 'synthetic_existing_data_blocker'})
    with patch('dwg_semantic.pipeline._draft_payload', return_value=payload), \
         patch('dwg_semantic.native_preflight.prepare_review_geometry') as conditioning, \
         patch('dwg_semantic.native_preflight.probe_native_geometry') as sdk:
        result = review_job(job)
    assert result['status'] == 'blocked' and sdk.call_count == conditioning.call_count == 0
    assert _read(job / 'model.plan.json')['native_preflight']['status'] == 'skipped_existing_blockers'


def test_sync_parameter_error_is_checked_before_context_capture_and_intent_still_routes(tmp_path, capsys):
    from dwg_semantic.sync import main
    job, _, _, _ = fixture(tmp_path)
    with patch('dwg_semantic.route_preflight.capture_cad_context') as cad, \
         patch('dwg_semantic.sketchup_live.live_status') as health:
        assert main(['plan', str(job), '--output', str(tmp_path / 'out.json'), '--height-mm', '-1']) == 2
    result = json.loads(capsys.readouterr().err)
    assert result['issue_records'][0]['code'] == 'physical_number_invalid' and cad.call_count == health.call_count == 0
    assert main(['preflight', str(tmp_path / 'MISSING'), '--task', 'intent-revision']) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['route'] == 'revise_review_approve'


def test_review_reuses_preflight_slabs_for_primary_composition_but_keeps_independent_replay(tmp_path):
    from dwg_semantic.base_assembly import prepare_base_job, assemble_building_base
    from dwg_semantic.slab_modeling import prepare_slabs
    from dwg_semantic.slab_workflow import compose_slab_payload
    from dwg_semantic.pipeline import review_job
    job, doc, dec, _ = fixture(tmp_path)
    dec['slabs'] = {'enabled': True, 'confirmed_scope': True, 'floor_datum_m': 0,
        'derived_tag': {'tag': 'RC', 'source_layer': 'RC', 'kind': 'derived'},
        'systems': [{'id': 'upper', 'role': 'overhead', 'default_top_z_mm': 3400, 'default_thickness_mm': 200,
            'source_entity_ids': ['material:a'],
            'extent': {'outer': [[0, 0], [1800, 0], [1800, 175], [0, 175]], 'holes': []}}]}
    slabs = prepare_slabs(doc, {**dec['slabs'], 'source_tag_policy': 'effective'})
    target = slabs['groups'][0]
    dec['wall_under_roof'] = {'enabled': True, 'operation': 'fit_to_lowest_overhead_underside',
        'target_categories': ['architectural_wall'], 'uncovered_policy': 'height_projection_regions',
        'height_projection_regions': [{'id': 'P', 'roof_component_ids': [target['id']],
            'source_entity_ids': ['material:a'], 'cap_z_mm': 3200,
            'footprint': {'outer': [[0, 0], [1800, 0], [1800, 175], [0, 175]], 'holes': []}}]}
    _write(job / 'decisions.json', dec)
    assert prepare_base_job(job, job / 'prepared-building-base.plan.json')['status'] == 'ready_for_review'
    with patch('dwg_semantic.slab_modeling.prepare_slabs', wraps=prepare_slabs) as slab_calls, \
         patch('dwg_semantic.base_assembly.assemble_building_base', wraps=assemble_building_base) as assembly, \
         patch('dwg_semantic.slab_workflow.compose_slab_payload', wraps=compose_slab_payload) as composition, \
         patch('dwg_semantic.native_preflight.probe_native_geometry', return_value={
             'available': False, 'status': 'unavailable', 'checks': []}), \
         patch('dwg_semantic.change_impact.native_identity', return_value={'available': False}):
        review = review_job(job)
    assert composition.call_count == 1 and composition.call_args.kwargs['_prepared_slabs']
    packet = composition.call_args.kwargs['_prepared_slabs']
    assert assembly.call_count == 1
    assert assembly.call_args.kwargs['_slab_groups'] == packet['payload']['groups']
    assert slab_calls.call_count == 1 and review['change_impact']['actual_calls']['geometry_replay'] == 1
    # Original full computation and checked same-command reuse are equivalent.
    args = composition.call_args.args
    ordinary = compose_slab_payload(*deepcopy(args))
    reused = compose_slab_payload(*deepcopy(args), _prepared_slabs=packet)
    assert ordinary == reused
    changed = deepcopy(packet)
    changed['config']['systems'][0]['default_top_z_mm'] += 1
    with pytest.raises(ValueError, match='Same-command'):
        compose_slab_payload(*deepcopy(args), _prepared_slabs=changed)


def test_new_recognition_candidate_can_be_queried_and_fixed_after_blocked_review(tmp_path, capsys):
    from dwg_semantic.pipeline import main
    job, doc, dec, _ = fixture(tmp_path)
    opening = deepcopy(doc['entities'][0])
    opening.update(entity_id='opening:a', handle='opening', layer='Opening evidence', original_layer='Opening evidence')
    doc['entities'].append(opening)
    dec['layer_mapping']['Opening evidence'] = {'category': 'opening', 'height_mm': 2100}
    _write(job / 'document.json', doc)
    _write(job / 'decisions.json', dec)
    _write(job / 'classification.json', {'automatic_plan': {}})
    fresh = {'id': 'new-family', 'source_layer': 'Opening evidence', 'source_entity_ids': ['opening:a'],
        'instance_path': 'instance:one', 'opening_type': 'door', 'source_bbox_mm': [0, 0, 1800, 175],
        'status': 'door_geometry_review_required',
        'clearance_footprint': {'outer': [[0, 0], [1800, 0], [1800, 175], [0, 175]], 'holes': []}}
    original_decisions = (job / 'decisions.json').read_bytes()
    def recognize(classification, *args, **kwargs):
        classification['automatic_plan'] = {'door_assemblies': [deepcopy(fresh)], 'wall_materials': [],
            'columns': [], 'facade_systems': [], 'counts': {'door_assemblies': 1}}
    with patch('dwg_semantic.classifier.attach_automatic_plan', side_effect=recognize), \
         patch('dwg_semantic.base_assembly.assemble_building_base') as assembly, \
         patch('dwg_semantic.native_preflight.probe_native_geometry') as sdk:
        assert main(['review', str(job)]) == 2
    result = json.loads(capsys.readouterr().out)
    assert any(r.get('candidate_id') == fresh['id'] for r in result['blockers'])
    assert assembly.call_count == sdk.call_count == 0
    saved = _read(job / 'classification.json')
    assert saved['automatic_plan']['door_assemblies'][0]['id'] == fresh['id']
    assert result['input_hashes']['classification.json'] == digest_file(job / 'classification.json')
    assert (job / 'decisions.json').read_bytes() == original_decisions
    assert main(['source-report', str(job), '--candidate-id', fresh['id'], '--output', str(tmp_path / 'query')]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['selection']['direct_candidate_refs'] == [{'kind': 'door_assemblies', 'id': fresh['id']}]
    edit = {'schema': 'dwg-job-decision-patch-v1', 'source_sha256': doc['intake']['source_sha256'],
        'expected_decisions_file_sha256': digest_file(job / 'decisions.json'), 'reason': 'Reviewed candidate source purpose',
        'edits': [{'op': 'set', 'path': ['object_overrides', fresh['id']],
            'value': {'category': 'reference', 'reason': 'Exact unused symbol retained; original wall stays physical'}}]}
    _write(tmp_path / 'edit.json', edit)
    assert main(['edit-decisions', str(job), '--patch-json', str(tmp_path / 'edit.json')]) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'draft_edited_review_required'
    with patch('dwg_semantic.classifier.attach_automatic_plan', side_effect=recognize):
        assert main(['prepare-base', str(job), '--output', str(tmp_path / 'base.json')]) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'ready_for_review'
    assert not (job / 'approval.json').exists()
