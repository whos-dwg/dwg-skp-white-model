"""Executable template preserves bound schemas and never changes a job itself."""
from pathlib import Path
import importlib.util
from copy import deepcopy
from unittest.mock import patch
import pytest
from dwg_semantic.workflow_io import _read, _write, WorkflowError, digest_file
from dwg_semantic.source_review import source_report, edit_decisions
from dwg_semantic.job_context import load_job_context
from test_candidate_decision_draft import case

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('proposal_template', ROOT/'skills/dwg-layered-skp/scripts/review_proposals.py')
template = importlib.util.module_from_spec(spec)
spec.loader.exec_module(template)


def test_prefill_and_exact_optin_preserve_confirmations_and_audit(tmp_path):
    job, _, dec, _ = case(tmp_path/'case', unresolved=False)
    dec['object_overrides']['form-A'] = {'category':'column', 'height_mm':2875, 'base_z_mm':-135,
        'primary_source_layer':'shape', 'reason':'Synthetic already interpreted family', 'semantic_subrole':'retained-role'}
    _write(job/'decisions.json', dec)
    report = source_report(job, tmp_path/'report')
    before = (job/'decisions.json').read_bytes()
    choices, select, issues, _ = template.prepare(job, report['decision_draft'], None)
    entry = choices['entries'][0]
    assert entry['decision']['height_mm'] == 2875
    assert entry['decision']['semantic_subrole'] == 'retained-role'
    assert entry['decision']['footprint_confirmed'] is None and not entry['selected']
    select.update(reason='Explicit synthetic confirmation', entries=[{'candidate_ref':entry['candidate_ref'],
        'selected':True, 'decision':{'footprint_confirmed':True}}])
    choices, _, issues, _ = template.prepare(job, report['decision_draft'], None, select)
    assert not issues and (job/'decisions.json').read_bytes() == before
    _write(tmp_path/'choices.json', choices)
    result = edit_decisions(job, tmp_path/'choices.json')
    assert Path(result['audit_file']).is_file() and not result['approval_granted']
    assert _read(job/'decisions.json')['object_overrides']['form-A']['height_mm'] == 2875
    assert _read(job/'decisions.json')['object_overrides']['form-A']['semantic_subrole'] == 'retained-role'


def test_conflicting_prefill_keeps_valid_value(tmp_path):
    job, _, dec, _ = case(tmp_path/'case', unresolved=False)
    dec['object_overrides']['form-A'] = {'category':'column', 'height_mm':2875}
    _write(job/'decisions.json', dec)
    report = source_report(job, tmp_path/'report')
    choices, select, _, _ = template.prepare(job, report['decision_draft'], None)
    select['entries'] = [{'candidate_ref':choices['entries'][0]['candidate_ref'], 'decision':{'height_mm':9999}}]
    choices, _, issues, _ = template.prepare(job, report['decision_draft'], None, select)
    assert choices['entries'][0]['decision']['height_mm'] == 2875
    assert any(i['code']=='existing_value_preserved' for i in issues)
    assert not choices['entries'][0]['selected']


def test_nonunique_candidates_are_preserved_unselected(tmp_path):
    job, _, _, cla = case(tmp_path/'case', unresolved=False)
    cla['automatic_plan']['columns'].append(deepcopy(cla['automatic_plan']['columns'][0]))
    _write(job/'classification.json', cla)
    report = source_report(job, tmp_path/'report')
    choices, _, issues, _ = template.prepare(job, report['decision_draft'], None)
    assert len(choices['entries']) == 2 and not any(e['selected'] for e in choices['entries'])
    assert any(i['code']=='candidate_unavailable_or_ambiguous' for i in issues)


def test_underside_multiheight_owner_does_not_guess(tmp_path):
    from test_underside_preflight import case as roof_case
    job, _, dec = roof_case(tmp_path/'case')
    other = deepcopy(dec['slabs']['systems'][0]); other['id']='higher'; other['default_top_z_mm']+=400
    dec['slabs']['systems'].append(other); _write(job/'decisions.json', dec)
    report = source_report(job, tmp_path/'report', underside=True)
    choices, select, _, _ = template.prepare(job, report['underside_draft'], None)
    regions = _read(Path(report['underside_diagnostics']))['roof_regions']
    entry = next(e for e in choices['entries'] if e['kind']=='projection')
    select['entries'] = [{'kind':entry['kind'],'id':entry['id'], 'decision':{'roof_component_ids':[r['ref'] for r in regions]}}]
    choices, _, issues, _ = template.prepare(job, report['underside_draft'], None, select)
    assert next(e for e in choices['entries'] if e['kind']=='projection')['decision']['cap_z_mm'] is None
    assert any(i['code']=='missing_or_height_conflict' for i in issues)


@pytest.mark.parametrize('error', ['unknown', 'duplicate', 'wrong_source', 'wrong_value_field'])
def test_selection_rejects_ambiguous_or_wrong_schema(tmp_path, error):
    job, *_ = case(tmp_path/'case', unresolved=False)
    report = source_report(job, tmp_path/'report')
    choices, select, _, _ = template.prepare(job, report['decision_draft'], None)
    row = {'candidate_ref':choices['entries'][0]['candidate_ref'], 'selected':True, 'decision':{}}
    select['entries'] = [row]
    if error == 'unknown': row['candidate_ref'] = {'kind':'columns', 'id':'absent'}
    if error == 'duplicate': select['entries'].append(deepcopy(row))
    if error == 'wrong_source': select['source_version_sha256'] = 'other'
    if error == 'wrong_value_field': row['decision'] = {'value':{}}
    with pytest.raises(WorkflowError): template.prepare(job, report['decision_draft'], None, select)


def test_existing_values_preserved_and_unsupported_form_stays_pending(tmp_path):
    job, _, dec, _ = case(tmp_path/'case')
    report = source_report(job, tmp_path/'report')
    choices, select, _, _ = template.prepare(job, report['decision_draft'], None)
    select.update(reason='Synthetic proposal only', entries=[{'candidate_ref':choices['entries'][0]['candidate_ref'],
        'selected':True, 'decision':{'category':'curtain_accessory','height_mm':1234,'base_z_mm':0,
        'footprint_confirmed':True,'reason':'Explicit proposal'}}])
    choices, _, issues, _ = template.prepare(job, report['decision_draft'], None, select)
    assert any(i['code'] == 'selected_choices_incomplete' for i in issues)
    _write(tmp_path/'choices.json', choices)
    with pytest.raises(WorkflowError): edit_decisions(job, tmp_path/'choices.json')
    assert _read(job/'decisions.json') == dec


@pytest.mark.parametrize('drift', ['decisions', 'artifact', 'runtime', 'source'])
def test_bound_inputs_and_artifacts_still_reject(tmp_path, drift):
    job, *_ = case(tmp_path/'case')
    report = source_report(job, tmp_path/'report')
    if drift == 'source':
        Path(_read(job/'document.json')['intake']['source_path']).write_bytes(b'changed source bytes')
    if drift == 'decisions':
        dec = _read(job/'decisions.json'); dec['notes'] = 'changed'; _write(job/'decisions.json', dec)
    elif drift == 'artifact':
        _write(tmp_path/'report/candidates.json', {'candidates':[]})
    with patch('dwg_semantic.pipeline._runtime_digest', return_value='other') if drift == 'runtime' else patch('time.time', wraps=__import__('time').time):
        with pytest.raises(WorkflowError): template.prepare(job, report['decision_draft'], None)


def test_underside_unique_owner_prefill_and_formal_transfer(tmp_path):
    from test_underside_preflight import case as roof_case
    from dwg_semantic.base_assembly import prepare_base_job
    job, *_ = roof_case(tmp_path/'case')
    blocked = prepare_base_job(job, job/'prepared-building-base.plan.json')
    draft = blocked['underside_draft']
    choices, select, _, _ = template.prepare(job, draft, None)
    diagnostic = _read(Path(blocked['underside_diagnostics_file']))
    select.update(reason='Confirmed synthetic roof evidence', entries=[
        {'kind':e['kind'], 'id':e['id'], 'selected':True,
         'decision':{'roof_component_ids':[diagnostic['roof_regions'][0]['ref']], 'reason':'Exact confirmed owner'}
         if e['kind']=='projection' else {'status':'reference','reason':'Reviewed partial evidence'}} for e in choices['entries']])
    with patch('dwg_semantic.base_assembly.assemble_building_base', side_effect=AssertionError('no assembly')), \
         patch('dwg_semantic.underside_preflight.spatial_diagnostics', side_effect=AssertionError('no spatial')):
        choices, _, issues, _ = template.prepare(job, draft, None, select)
        assert not issues
        projection = next(e for e in choices['entries'] if e['kind']=='projection')
        assert projection['decision']['cap_z_mm'] == 3237
        assert projection['footprint'] == next(e for e in _read(Path(draft))['entries'] if e['kind']=='projection')['footprint']
        _write(tmp_path/'choices.json', choices)
        edit_decisions(job, tmp_path/'choices.json')
    assert prepare_base_job(job, job/'prepared-building-base.plan.json')['base_written']


def test_underside_null_decision_is_actionable_input_error(tmp_path):
    from test_underside_preflight import case as roof_case
    job, *_ = roof_case(tmp_path/'case')
    report = source_report(job, tmp_path/'report', underside=True)
    choices, select, _, _ = template.prepare(job, report['underside_draft'], None)
    entry = next(e for e in choices['entries'] if e['kind']=='projection')
    select['entries'] = [{'id':entry['id'], 'kind':'projection', 'selected':True, 'decision':None}]
    with pytest.raises(WorkflowError, match='decision must be a schema-specific object'):
        template.prepare(job, report['underside_draft'], None, select)


def test_presentation_preserves_holes_parts_and_rejects_source_drift(tmp_path):
    job, *_ = case(tmp_path/'case')
    source_report(job, tmp_path/'report')
    context = template.load_context(job)
    fp = {'parts':[{'outer':[[0,0],[20,0],[20,20],[0,20]], 'holes':[[[3,3],[5,3],[5,5],[3,5]]]},
                   {'outer':[[25,0],[30,0],[30,4],[25,4]], 'holes':[]}]}
    proposal = {'schema':'dwg-review-proposal-v1','source_version_sha256':context['view']['source_version_sha256'],
        'expected_input_file_hashes':context['view']['file_hashes'], 'entries':[{'label':'SLAB+HOLE proposal',
        'source_entity_ids':['material:a'], 'footprint':fp, 'reason':'Explicit synthetic contour proposal'}]}
    before = deepcopy(proposal)
    entries, meta, svg, _ = template.present(job, tmp_path/'report', proposal)
    assert proposal == before and entries[0]['shape'].area == 416
    assert 'fill-rule="evenodd"' in svg and 'PROPOSAL ONLY' in svg
    assert not meta['approval_granted']
    proposal['entries'][0]['source_entity_ids'] = ['absent']
    with pytest.raises(WorkflowError): template.present(job, tmp_path/'report', proposal)
