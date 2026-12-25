"""ADJ002 level-2 synthetic contracts; no CAD, SDK or native application."""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from dwg_semantic.data_contract import (check_inputs, candidate_records, resolve_candidate_ref,
    slab_references, resolve_slab_ref)
from dwg_semantic.workflow_io import WorkflowError, _read, _write
from test_shared_job_workflow import fixture, source_report_fixture


def codes(result):
    return {row['code'] for row in result['issues']}


def test_valid_source_units_do_not_rescale_decision_height_and_zero_is_a_datum(tmp_path):
    from dwg_semantic.base_assembly import prepare_base_job
    job, doc, dec, _ = fixture(tmp_path, input_units='cm', height=2875, base=0)
    before = deepcopy((doc, dec))
    assert check_inputs(doc, dec)['status'] == 'ready'
    output = job/'prepared-building-base.plan.json'
    assert prepare_base_job(job, output)['status'] == 'ready_for_review'
    group = _read(output)['groups'][0]
    assert (group['base_z_mm'], group['height_mm']) == (0, 2875)
    assert (doc, dec) == before


@pytest.mark.parametrize('value', [True, False, '2875', -1, 0, float('inf'), float('nan')])
def test_invalid_dimensions_are_located_without_mutating_input(tmp_path, value):
    _, doc, dec, _ = fixture(tmp_path)
    dec['layer_mapping']['供應者材料甲']['height_mm'] = value
    result = check_inputs(doc, dec)
    assert 'physical_number_invalid' in codes(result)
    issue = next(i for i in result['issues'] if i['code'] == 'physical_number_invalid')
    assert issue['field'] == 'decisions.layer_mapping.供應者材料甲.height_mm'
    assert issue['state'] == 'error'


@pytest.mark.parametrize('change,code', [
    ({'units': 'cm'}, 'normalized_mm_required'),
    ({'input_units': 'cm', 'scale_to_mm': 1}, 'source_unit_scale_mismatch'),
    ({'input_units': 'mm', 'scale_to_mm': True}, 'source_scale_invalid'),
    ({'input_units': 'unknown'}, 'source_unit_invalid')])
def test_units_are_checked_before_geometry(tmp_path, change, code):
    _, doc, dec, _ = fixture(tmp_path)
    doc['intake'].update(change)
    assert code in codes(check_inputs(doc, dec))


@pytest.mark.parametrize('value', [None, True, '0', float('nan'), float('inf')])
def test_invalid_source_z_is_not_a_valid_zero(tmp_path, value):
    _, doc, dec, _ = fixture(tmp_path)
    doc['entities'][0]['vertices'][0]['z'] = value
    assert 'source_z_invalid' in codes(check_inputs(doc, dec))


def test_draft_missing_height_is_pending_and_source_query_still_valid(tmp_path):
    _, doc, dec, _ = fixture(tmp_path)
    dec['layer_mapping']['供應者材料甲']['height_mm'] = None
    assert check_inputs(doc, dec)['decision_state'] == 'needs_decisions'
    assert check_inputs(doc, dec, operation='source')['status'] == 'ready'
    assert check_inputs(doc, None, operation='source')['status'] == 'ready'


@pytest.mark.parametrize('change,code', [
    ({'object_overrides': {'missing': {}}}, 'decision_target_unknown_or_ambiguous'),
    ({'source_sha256': 'other'}, 'decision_source_mismatch'),
    ({'object_overrides': []}, 'contract_mapping_of_objects_required'),
    ({'layer_mapping': {'x': False}}, 'contract_mapping_of_objects_required'),
    ({'source_entity_ids': ['not-in-source']}, 'source_id_unknown')])
def test_invalid_types_and_dangling_sources(tmp_path, change, code):
    _, doc, dec, _ = fixture(tmp_path)
    dec.update(change)
    assert code in codes(check_inputs(doc, dec))


def test_window_sill_clear_height_and_head_require_consistency(tmp_path):
    _, doc, dec, _ = fixture(tmp_path)
    row = dec['layer_mapping']['供應者材料甲']
    row.update(category='opening', base_z_mm=815, height_mm=925, top_z_mm=1740,
               sill_height_mm=815, window_height_mm=925, window_top_mm=1740)
    assert check_inputs(doc, dec)['status'] == 'ready'
    row['window_top_mm'] = 1750
    assert 'window_sill_height_head_mismatch' in codes(check_inputs(doc, dec))
    row['top_z_mm'] = 1750
    assert 'height_top_mismatch' in codes(check_inputs(doc, dec))


@pytest.mark.parametrize('host,category,expected', [
    ('material:a', 'architectural_wall', None),
    ('material:a', 'column', 'opening_host_category_invalid'),
    ('missing-wall', 'architectural_wall', 'opening_host_unknown')])
def test_host_identity_and_category(tmp_path, host, category, expected):
    _, doc, dec, _ = fixture(tmp_path)
    dec['layer_mapping']['供應者材料甲']['category'] = category
    dec['opening_patches'] = [{'id': 'opening', 'host_ids': [host], 'base_z_mm': 0, 'height_mm': 2100}]
    result = check_inputs(doc, dec)
    assert (expected in codes(result)) if expected else not result['issues']


def test_candidate_profile_identity_has_no_invented_common_id(tmp_path):
    _, automatic = source_report_fixture(tmp_path)
    rows = candidate_records({'automatic_plan': automatic})
    profile = next(r for r in rows if r['kind'] == 'facade_hatch_profiles')
    assert 'id' not in profile
    assert profile['candidate_ref'] == {'kind': 'facade_hatch_profiles', 'system_id': 'system:panels', 'loop_index': 0}
    assert resolve_candidate_ref(rows, profile['candidate_ref']) == profile
    assert resolve_candidate_ref(rows, 'candidate:alpha')['kind'] == 'wall_materials'
    with pytest.raises(WorkflowError):
        resolve_candidate_ref(rows + [deepcopy(rows[0])], 'candidate:alpha')


def slab_catalog():
    return slab_references({'systems': [{'id': 'upper'}]}, {'groups': [{
        'id': 'whole:upper', 'category': 'slab', 'slab_system_id': 'upper', 'mode': 'boundary_mesh',
        'construction_cells': [{'id': 'cell:upper:0'}, {'id': 'cell:upper:1'}]}]})


@pytest.mark.parametrize('kind,key', [('system', 'upper'), ('shell', 'whole:upper'), ('region', 'cell:upper:0')])
def test_three_slab_reference_kinds_are_distinct(kind, key):
    catalog = slab_catalog()
    ref = resolve_slab_ref(key, kind, catalog)
    assert resolve_slab_ref(ref, kind, catalog) == ref
    for other in {'system', 'shell', 'region'} - {kind}:
        with pytest.raises(WorkflowError):
            resolve_slab_ref(ref, other, catalog)
    with pytest.raises(WorkflowError):
        resolve_slab_ref('unknown', kind, catalog)


def test_ambiguous_legacy_slab_ids_and_missing_expanded_evidence_are_rejected():
    catalog = slab_catalog()
    catalog.append({'kind': 'region', 'system_id': 'upper', 'component_id': 'upper'})
    with pytest.raises(WorkflowError):
        resolve_slab_ref('upper', 'system', catalog)
    assert resolve_slab_ref({'kind': 'system', 'system_id': 'upper'}, 'system', catalog)
    with pytest.raises(WorkflowError):
        resolve_slab_ref('whole:upper', 'region', slab_references({'systems': [{'id': 'upper'}]}))


@pytest.mark.parametrize('entry', ['review', 'prepare-base'])
def test_initial_formal_commands_stop_before_recognition_geometry_or_sdk(tmp_path, capsys, entry):
    from dwg_semantic.pipeline import main
    job, _, dec, _ = fixture(tmp_path)
    dec['layer_mapping']['供應者材料甲']['height_mm'] = False
    _write(job/'decisions.json', dec)
    original = {p.name: p.read_bytes() for p in job.iterdir() if p.is_file()}
    argv = [entry, str(job)]
    if entry == 'prepare-base':
        argv += ['--output', str(tmp_path/'base.json')]
    with patch('dwg_semantic.classifier.attach_automatic_plan') as recognition, \
         patch('dwg_semantic.modeling.prepare_model') as geometry, \
         patch('dwg_semantic.native_preflight.probe_native_geometry') as sdk:
        assert main(argv) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'blocked' and result['issue_records'][0]['field']
    assert recognition.call_count == geometry.call_count == sdk.call_count == 0
    assert original == {name: (job/name).read_bytes() for name in original}
    if entry == 'review':
        payload = _read(job/'model.plan.json')
        assert payload['groups'] == [] and payload['native_preflight']['status'] == 'skipped_basic_preflight'
        assert _read(job/'review.json')['status'] == 'blocked'
    else:
        assert not (job/'model.plan.json').exists()


@pytest.mark.parametrize('module', ['dwg_semantic.pipeline', 'dwg_semantic.sync'])
@pytest.mark.parametrize('absent', [False, True])
def test_both_source_report_commands_allow_pending_or_absent_decisions(tmp_path, capsys, module, absent):
    import importlib
    job, _, dec, _ = fixture(tmp_path)
    if absent:
        (job/'decisions.json').unlink()
    else:
        dec['layer_mapping']['供應者材料甲']['height_mm'] = None
        _write(job/'decisions.json', dec)
    original = {p.name: p.read_bytes() for p in job.iterdir() if p.is_file()}
    with patch('dwg_semantic.base_assembly.assemble_building_base') as geometry, \
         patch('dwg_semantic.slab_modeling.prepare_slabs') as slabs:
        assert importlib.import_module(module).main(['source-report', str(job), '--diagnostic-base',
                                                   '--output', str(tmp_path/'report')]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['source_count'] == 1 and result['status'] == 'needs_decisions'
    assert result['candidate_freshness'] == 'saved_candidates_require_current_review'
    assert _read(tmp_path/'report/issues.json')['basis'] == 'basic_preflight_only_saved_candidates'
    assert geometry.call_count == slabs.call_count == 0
    assert original == {p.name: p.read_bytes() for p in job.iterdir() if p.is_file()}


@pytest.mark.parametrize('mode', ['selection', 'model'])
def test_sync_formal_plan_rejects_basic_error_before_app_or_cad_read(tmp_path, capsys, mode):
    from dwg_semantic.sync import main
    job, _, dec, _ = fixture(tmp_path)
    dec['layer_mapping']['供應者材料甲']['base_z_mm'] = True
    _write(job/'decisions.json', dec)
    selection = tmp_path/'selection.json'
    _write(selection, {'success': True, 'status': 'EMPTY_SELECTION', 'selection_count': 0, 'objects': []})
    output = tmp_path/'plan.json'
    with patch('dwg_semantic.sketchup_live.inspect_active_white_model') as native, \
         patch('dwg_semantic.cad_model.capture_model') as cad, \
         patch('dwg_semantic.model_sync.build_model_sync_plan') as geometry:
        assert main(['plan', str(job), '--mode', mode, '--selection-json', str(selection),
                     '--output', str(output)]) == 2
    result = json.loads(capsys.readouterr().err)
    assert result['issue_records'][0]['code'] == 'physical_number_invalid'
    assert native.call_count == cad.call_count == geometry.call_count == 0
    assert not output.exists()


def test_existing_opening_annotation_contract_is_checked_without_geometry(tmp_path):
    _, doc, dec, _ = fixture(tmp_path, input_units='cm')
    dec['layer_mapping']['供應者材料甲'].update(category='opening', base_z_mm=800, height_mm=1000)
    conventions, bindings = [], []
    for name, meaning, value in [('S', 'sill_above_floor', 80), ('H', 'clear_height', 100), ('T', 'head_above_floor', 180)]:
        identity = 'material:note:' + name
        doc['entities'].append({'entity_id': identity, 'type': 'TEXT', 'layer': 'NOTE',
                                'text': name + '=' + str(value), 'position': {'x': 0, 'y': 0, 'z': 0}})
        conventions.append({'id': name, 'meaning': meaning, 'pattern': name + r'=(?P<value>\d+)', 'unit': 'cm'})
        bindings.append({'id': name, 'annotation_source_id': identity, 'convention_id': name,
                         'target_ids': ['material:a'], 'reference_z_mm': 0, 'policy': 'follow_source',
                         'relation': {'kind': 'explicit_source_scope', 'reason': 'synthetic scope'}})
    dec['opening_annotation_bindings'] = {'schema': 'dwg-opening-height-bindings-v1',
                                         'conventions': conventions, 'bindings': bindings}
    with patch('dwg_semantic.annotation_bindings.propose_opening_height_bindings') as geometry:
        assert check_inputs(doc, dec)['status'] == 'ready'
        doc['entities'][-1]['text'] = 'T=181'
        assert 'opening_sill_height_head_mismatch' in codes(check_inputs(doc, dec))
        assert geometry.call_count == 0


@pytest.mark.parametrize('reference', ['upper', 'whole:upper', 'cell:upper:0', {'kind': 'shell', 'system_id': 'upper', 'component_id': 'whole:upper'}])
def test_slab_opening_operation_accepts_only_system_id(tmp_path, reference):
    _, doc, dec, _ = fixture(tmp_path)
    dec['slabs'] = {'enabled': True, 'confirmed_scope': True, 'floor_datum_m': 0,
                    'systems': [{'id': 'upper', 'role': 'overhead', 'default_top_z_mm': 3000,
                        'extent': {'outer': [[0, 0], [10, 0], [10, 10]], 'holes': []},
                        'openings': [{'id': 'opening', 'applies_to_system_id': reference}]}]}
    result = check_inputs(doc, dec)
    if reference == 'upper':
        assert not result['issues']  # Existing default_200 policy remains legal.
    else:
        assert 'slab_system_reference_invalid' in codes(result)


@pytest.mark.parametrize('module', ['dwg_semantic.pipeline', 'dwg_semantic.sync'])
def test_formal_cli_selects_profile_without_id(tmp_path, capsys, module):
    import importlib
    job, _ = source_report_fixture(tmp_path)
    reference = {'kind': 'facade_hatch_profiles', 'system_id': 'system:panels', 'loop_index': 1}
    output = tmp_path/'report'
    assert importlib.import_module(module).main(['source-report', str(job), '--output', str(output),
                                                '--candidate-ref', json.dumps(reference)]) == 0
    result = json.loads(capsys.readouterr().out)
    rows = _read(output/'candidates.json')['candidates']
    assert result['candidate_counts'] == {'facade_hatch_profiles': 1}
    assert len(rows) == 1 and 'id' not in rows[0] and rows[0]['candidate_ref'] == reference


def test_edit_rejects_invalid_supplied_values_but_keeps_pending_draft(tmp_path):
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.workflow_io import digest_file
    job, doc, _, _ = fixture(tmp_path)
    original = (job/'decisions.json').read_bytes()
    patch_file = tmp_path/'patch.json'
    value = {'schema': 'dwg-job-decision-patch-v1', 'source_sha256': doc['intake']['source_sha256'],
             'expected_decisions_file_sha256': digest_file(job/'decisions.json'), 'reason': 'synthetic edit',
             'edits': [{'op': 'set', 'path': ['layer_mapping', '供應者材料甲', 'height_mm'], 'value': False}]}
    _write(patch_file, value)
    with pytest.raises(WorkflowError) as error:
        edit_decisions(job, patch_file)
    assert error.value.issues[0]['code'] == 'physical_number_invalid'
    assert (job/'decisions.json').read_bytes() == original
    assert not (job/'decision-edits').exists()
    value['edits'][0]['value'] = None
    _write(patch_file, value)
    assert edit_decisions(job, patch_file)['status'] == 'draft_edited_review_required'
    assert _read(job/'decisions.json')['layer_mapping']['供應者材料甲']['height_mm'] is None
