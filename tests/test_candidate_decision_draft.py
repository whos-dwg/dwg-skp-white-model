"""R1 candidate semantics, formal opt-in edits and dependency-bound report reuse."""
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.candidate_review import role_issues
from dwg_semantic.source_review import source_report, edit_decisions
from dwg_semantic.workflow_io import _read, _write, WorkflowError
from test_shared_job_workflow import fixture
from test_source_queries import bind_saved


def case(root, *, unresolved=True):
    job, doc, dec, polygon = fixture(root, layer='shape')
    footprint = {'outer': list(map(list, list(polygon.exterior.coords)[:-1])), 'holes': []}
    candidate = {'id': 'form-A', 'category': 'curtain_accessory' if unresolved else 'column',
                 'source_entity_ids': ['material:a'], 'source_layers': ['shape'], 'footprint': footprint}
    dec['layer_mapping']['shape'].update(category='reference' if unresolved else 'column', reason='Source line role only')
    dec['object_overrides'] = {}
    dec['source_dispositions'] = {'material:a': {'status': 'reference', 'reason': 'Support lines retained'}}
    cla = {'automatic_plan': {'facade_systems': [{'id': 'system-A', 'source_entity_ids': ['material:a'],
        'unresolved_faces': [candidate], 'sections': []}]} if unresolved else {'columns': [candidate]}}
    _write(job/'decisions.json', dec); _write(job/'classification.json', cla)
    bind_saved(job, {'groups': [], 'final_source_accounting': {'all_accounted': True, 'records': []}})
    return job, doc, dec, cla


def test_reference_source_does_not_clear_unresolved_form_and_exact_exclusion_can(tmp_path):
    job, doc, dec, cla = case(tmp_path)
    assert role_issues(doc, cla, dec)[0]['code'] == 'candidate_form_requires_semantic_review'
    dec['object_overrides']['form-A'] = {'category': 'reference'}
    assert role_issues(doc, cla, dec)
    dec['object_overrides']['form-A']['reason'] = 'Exact shape inspected as nonmaterial air'
    assert role_issues(doc, cla, dec) == []
    # An exact material adoption on a reference layer survives; broad source
    # references cannot silently suppress it in the actual downstream planner.
    _, doc, dec, cla = case(tmp_path/'column', unresolved=False)
    dec['object_overrides']['material:a'] = {'category': 'reference', 'reason': 'Only supporting line'}
    assert role_issues(doc, cla, dec)[0]['code'] == 'candidate_role_conflict'
    dec['object_overrides']['form-A'] = {'category': 'column', 'footprint_confirmed': True, 'reason': 'Adopt full family'}
    assert role_issues(doc, cla, dec)[0]['code'] == 'candidate_role_conflict'
    del dec['object_overrides']['material:a']
    assert not role_issues(doc, cla, dec)
    dec['layer_mapping']['shape']['category'] = 'reference'
    assert not role_issues(doc, cla, dec)


def test_form_observation_and_draft_edit_preserve_audit_and_unselected_pending(tmp_path):
    job, _, _, _ = case(tmp_path/'case')
    result = source_report(job, tmp_path/'report')
    forms = _read(tmp_path/'report/candidate-forms.json')
    form = forms['records'][0]
    assert form['uncovered_area_mm2'] == form['candidate_area_mm2'] > 0
    assert form['role_state'] == 'requires_semantic_review' and not form['semantic_complete']
    draft = _read(Path(result['decision_draft'])); original = (job/'decisions.json').read_bytes()
    with pytest.raises(WorkflowError): edit_decisions(job, result['decision_draft'])
    assert (job/'decisions.json').read_bytes() == original
    draft['reason'] = 'Synthetic exact choice, not approval'
    draft['entries'][0].update(selected=True, decision={'category': 'exclude', 'reason': 'Exact air region inspected'})
    choice = tmp_path/'choice.json'; _write(choice, draft)
    receipt = edit_decisions(job, choice)
    record = _read(Path(receipt['audit_file']))
    assert record['reason'] == draft['reason'] and record['changes'][0]['before'] == {'exists': False}
    assert record['changes'][0]['after']['value']['category'] == 'exclude'
    assert not receipt['approval_granted'] and not receipt['geometry_recomputed']
    assert _read(job/'decisions.json')['source_dispositions']['material:a']['status'] == 'reference'
    assert not list(job.glob('*.skp'))


@pytest.mark.parametrize('drift', ['decisions.json', 'classification.json', 'rules.json', 'document.json', 'source-composites.json', 'model.plan.json'])
def test_reuse_and_draft_reject_true_input_changes(tmp_path, drift):
    job, *_ = case(tmp_path/'case')
    report = source_report(job, tmp_path/'report')
    path = job/drift
    data = _read(path) if path.exists() else {}
    data['r1_change'] = True; _write(path, data)
    with pytest.raises(WorkflowError): source_report(job, tmp_path/'filtered', from_report=report['report'], candidate_ids=['form-A'])
    draft = _read(Path(report['decision_draft'])); draft['reason'] = 'Test'
    draft['entries'][0].update(selected=True, decision={'category': 'reference', 'reason': 'Exact choice'})
    _write(tmp_path/'draft.json', draft)
    with pytest.raises(WorkflowError): edit_decisions(job, tmp_path/'draft.json')


def test_report_reuse_filters_and_maps_without_expensive_work(tmp_path):
    job, *_ = case(tmp_path/'case')
    report = source_report(job, tmp_path/'report')
    with patch('dwg_semantic.classifier.attach_automatic_plan', side_effect=AssertionError('recognition')), \
         patch('dwg_semantic.base_assembly.assemble_building_base', side_effect=AssertionError('assembly')), \
         patch('dwg_semantic.slab_modeling.prepare_slabs', side_effect=AssertionError('slabs')), \
         patch('dwg_semantic.skp_native.Native', side_effect=AssertionError('SDK')):
        filtered = source_report(job, tmp_path/'filter', from_report=report['report'], candidate_ids=['form-A'], evidence_map=True)
    assert filtered['analysis_reused'] and filtered['selected_source_count'] == 1
    assert _read(tmp_path/'filter/evidence-map.json')['counts']['form_gap'] > 0
    assert _read(tmp_path/'filter/evidence-map.json')['png_status'] == 'ready'
    # Artifacts and schema binding matter, not mtime or report existence.
    with (tmp_path/'report/candidates.json').open('ab') as f: f.write(b' ')
    with pytest.raises(WorkflowError, match='artifact_changed'): source_report(job, tmp_path/'bad', from_report=report['report'])


def test_legacy_filtered_and_runtime_changed_report_are_not_reusable(tmp_path):
    job, *_ = case(tmp_path/'case')
    report = source_report(job, tmp_path/'report')
    old = _read(Path(report['report'])); del old['reuse_binding']; _write(tmp_path/'old.json', old)
    with pytest.raises(WorkflowError, match='missing_reliable_binding'): source_report(job, tmp_path/'old-out', from_report=tmp_path/'old.json')
    filtered = source_report(job, tmp_path/'filter', from_report=report['report'], candidate_ids=['form-A'])
    with pytest.raises(WorkflowError, match='filtered_report'): source_report(job, tmp_path/'filter-out', from_report=filtered['report'])
    with patch('dwg_semantic.pipeline._runtime_digest', return_value='different-runtime'):
        with pytest.raises(WorkflowError, match='runtime_changed'): source_report(job, tmp_path/'runtime-out', from_report=report['report'])


@pytest.mark.parametrize('alter', ['footprint', 'source_entity_ids', 'missing_values', 'unsupported_material'])
def test_draft_does_not_accept_changed_evidence_or_invented_material(tmp_path, alter):
    job, *_ = case(tmp_path/'case')
    report = source_report(job, tmp_path/'report'); draft = _read(Path(report['decision_draft']))
    draft['reason'] = 'Test'; entry = draft['entries'][0]
    entry.update(selected=True, decision={'category': 'curtain_accessory', 'reason': 'Test'})
    if alter in ('footprint', 'source_entity_ids'): entry[alter] = []
    elif alter == 'unsupported_material': entry['decision'].update(footprint_confirmed=True, primary_source_layer='shape', base_z_mm=0, height_mm=3000)
    _write(tmp_path/'draft.json', draft)
    with pytest.raises(WorkflowError): edit_decisions(job, tmp_path/'draft.json')


def test_supported_material_draft_and_partial_boundary_owner(tmp_path):
    job, _, dec, _ = case(tmp_path/'case', unresolved=False)
    dec['slabs'] = {'enabled': False, 'systems': [{'id': 'upper', 'role': 'overhead', 'source_entity_ids': ['material:a'],
        'extent': {'outer': [[0,0],[900,0],[900,175],[0,175]], 'holes': []}}]}
    _write(job/'decisions.json', dec)
    report = source_report(job, tmp_path/'report'); draft = _read(Path(report['decision_draft']))
    form = _read(Path(report['candidate_forms']))['records'][0]
    assert form['slab_boundary_supports'][0]['owner_ref'] == {'kind': 'system', 'system_id': 'upper'}
    assert form['slab_boundary_supports'][0]['partial_boundary_support']
    assert not form['slab_boundary_supports'][0]['material_coverage_proven']
    draft['reason'] = 'Choose inspected family'; draft['entries'][0].update(selected=True, decision={
        'category':'column', 'reason':'Exact full family', 'footprint_confirmed':True,
        'primary_source_layer':'shape', 'base_z_mm':12, 'height_mm':2713})
    _write(tmp_path/'draft.json', draft); receipt = edit_decisions(job, tmp_path/'draft.json')
    assert receipt['changed_path_count'] == 1
    assert _read(job/'decisions.json')['object_overrides']['form-A']['height_mm'] == 2713


def test_formal_review_blocks_unresolved_form_before_expensive_entries(tmp_path):
    from dwg_semantic.pipeline import review_job
    job, *_ = case(tmp_path/'case')
    with patch('dwg_semantic.classifier.attach_automatic_plan', side_effect=AssertionError('recognition')), \
         patch('dwg_semantic.base_assembly.assemble_building_base', side_effect=AssertionError('assembly')), \
         patch('dwg_semantic.skp_native.Native', side_effect=AssertionError('SDK')):
        result = review_job(job)
    assert result['status'] == 'blocked' and result['preflight_only']
    assert any(r['code'] == 'candidate_form_requires_semantic_review' for r in result['blockers'])
    assert not (job/'approval.json').exists()


def test_inline_representation_refs_resolve_to_full_original_relations(tmp_path):
    from test_source_queries import query_case
    job, *_ = query_case(tmp_path/'case')
    report = source_report(job, tmp_path/'report')
    evidence = _read(tmp_path/'report/source-evidence.json')['records']
    relations = _read(tmp_path/'report/relations.json')
    seen = []
    for source in evidence:
        for representation in source['representations']:
            pointer = representation['relations_ref']['pointer']
            index = int(pointer.split('/')[2]); original = relations['nodes'][index]
            assert original['ref'] == representation['ref']
            assert original.get('height') == representation.get('height')
            assert isinstance(original['relations'], list)
            assert 'relations' not in representation
            seen.append(pointer)
    assert seen


def adopted_form_case(root):
    job, doc, dec, cla = case(root)
    face=cla['automatic_plan']['facade_systems'][0]['unresolved_faces'][0]
    cla['automatic_plan']['facade_systems'][0].update(instance_path='synthetic-placement',
        perimeter_audit={'status':'closed_source_perimeter_found'})
    _write(job/'classification.json',cla)
    recipe={'schema':'dwg-source-composites-v1','source_sha256':doc['intake']['source_sha256'],
        'components':[{'id':'whole-form-material','category':'curtain_accessory','source_entity_ids':['material:a'],
            'source_layer':'shape','footprint':face['footprint'],'reason':'Synthetic reviewed complete source contour'}]}
    _write(job/'source-composites.json',recipe)
    return job, doc, dec, cla, recipe


def test_formal_draft_adopts_complete_form_via_existing_source_recipe_without_reference(tmp_path):
    from dwg_semantic.workflow_observation import diagnose_job
    from dwg_semantic.base_assembly import apply_source_composites
    from dwg_semantic.recognized_model import recognized_records
    job, doc, _, cla, recipe = adopted_form_case(tmp_path/'case')
    report=source_report(job,tmp_path/'report');draft=_read(Path(report['decision_draft']))
    material_ref={'kind':'source_composite_materials','id':'whole-form-material'}
    draft['reason']='Synthetic exact positive adoption, not human approval'
    for entry in draft['entries']:
        if entry['candidate_ref']==material_ref:
            entry.update(selected=True,decision={'category':'curtain_accessory','reason':'Adopt the full source recipe',
                'footprint_confirmed':True,'primary_source_layer':'shape','base_z_mm':0,'height_mm':2875})
        elif entry['candidate_ref'].get('id')=='form-A':
            entry.update(selected=True,decision={'category':'curtain_accessory','reason':'Full form represented by this adopted source recipe',
                'material_candidate_refs':[material_ref]})
    _write(tmp_path/'choice.json',draft);edit_decisions(job,tmp_path/'choice.json')
    diagnosed=diagnose_job(job,workflow='initial')
    assert not any(r['code']=='candidate_form_requires_semantic_review'for r in diagnosed['issues'])
    result=source_report(job,tmp_path/'after');forms=_read(Path(result['candidate_forms']))['records']
    form=next(r for r in forms if r['candidate_id']=='form-A')
    assert form['role_state']=='adopted_via_material_candidates' and form['material_binding']['state']=='resolved'
    dec=_read(job/'decisions.json')
    assert dec['object_overrides']['form-A']['category']=='curtain_accessory'
    assert dec['object_overrides']['whole-form-material']['category']=='curtain_accessory'
    # The existing material planner consumes the same recipe; no new writer or SKP.
    apply_source_composites(doc,cla,recipe)
    materials,_,_,blockers=recognized_records(doc,cla,dec,{})
    assert not blockers and len(materials)==1 and materials[0]['id']=='whole-form-material'
    assert materials[0]['footprint']==recipe['components'][0]['footprint']
    assert not(job/'approval.json').exists() and not list(job.glob('*.skp'))


@pytest.mark.parametrize('fault',['missing_ref','partial_contour','not_adopted','wrong_source','source_reference_conflict','duplicate_ref'])
def test_linked_material_must_be_adopted_source_bound_and_cover_complete_form(tmp_path,fault):
    job,doc,dec,cla,recipe=adopted_form_case(tmp_path/'case')
    ref={'kind':'source_composite_materials','id':'whole-form-material'}
    dec['object_overrides']['whole-form-material']={'category':'curtain_accessory','reason':'Exact adopted recipe',
        'footprint_confirmed':True,'primary_source_layer':'shape','base_z_mm':0,'height_mm':2875}
    dec['object_overrides']['form-A']={'category':'curtain_accessory','reason':'Adopt complete form',
                                     'material_candidate_refs':[ref]}
    if fault=='missing_ref':ref['id']='unknown'
    elif fault=='partial_contour':recipe['components'][0]['footprint']={'outer':[[0,0],[900,0],[900,175],[0,175]],'holes':[]}
    elif fault=='not_adopted':dec['object_overrides']['whole-form-material']['footprint_confirmed']=False
    elif fault=='wrong_source':recipe['components'][0]['source_entity_ids']=['unrelated-source']
    elif fault=='source_reference_conflict':dec['object_overrides']['material:a']={'category':'reference','reason':'Only source reference'}
    else:dec['object_overrides']['form-A']['material_candidate_refs'].append(dict(ref))
    assert any(r['candidate_id']=='form-A'for r in role_issues(doc,cla,dec,recipe))
