"""R2 formal early diagnostics, bound choices and revision order; no live apps."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.workflow_io import _read, _write, digest_file, WorkflowError
from dwg_semantic.source_review import source_report, edit_decisions
from dwg_semantic.base_assembly import prepare_base_job
from dwg_semantic.pipeline import revise_job, review_job
from test_shared_job_workflow import fixture


def case(root):
    job, doc, dec, _ = fixture(root, base=0, height=3237)
    outer = [[0,0],[900,0],[900,175],[0,175]]
    for key, kind, values in [('roof:edge', 'LWPOLYLINE', {'closed':True,'vertices':[{'x':x,'y':y} for x,y in outer]}),
                               ('boundary:partial', 'LINE', {'start':{'x':0,'y':0,'z':0},'end':{'x':1800,'y':0,'z':0}})]:
        doc['entities'].append({'entity_id':key,'type':kind,'layer':'RC evidence','original_layer':'RC evidence',
                                'owner_block':'*Model_Space',**values})
    dec['layer_mapping']['RC evidence'] = {'category':'reference','reason':'Plan support, not material'}
    dec['slabs'] = {'enabled':True,'confirmed_scope':True,'floor_datum_m':0,
        'derived_tag':{'tag':'RC','source_layer':'RC evidence','kind':'derived'},
        'systems':[{'id':'upper','role':'overhead','default_top_z_mm':3437,'default_thickness_mm':200,
                    'source_entity_ids':['roof:edge','boundary:partial'], 'extent':{'outer':outer,'holes':[]},
                    'evidence':['Source-bound reviewed scope for synthetic test']}]}
    from dwg_semantic.modeling_standard import seed_standard, apply_standard_decisions
    seed_standard(dec); apply_standard_decisions(dec,{})
    _write(job/'document.json',doc);_write(job/'decisions.json',dec)
    _write(job/'job.json',{'modeling_standard':dec['modeling_standard']})
    return job,doc,dec


def choice(root, report):
    draft=_read(Path(report['underside_draft']))
    diagnostic=_read(Path(report['underside_diagnostics']))
    draft['reason']='Exact synthetic source interpretation, no model approval'
    for row in draft['entries']:
        row['selected']=True
        row['decision']=({'roof_component_ids':[diagnostic['roof_regions'][0]['ref']],
            'cap_z_mm':3237,'source_entity_ids':['roof:edge'], 'reason':'Confirmed source height over this exact footprint'}
            if row['kind']=='projection' else {'status':'reference','reason':'Partial supporting line retained as evidence only'})
    path=root/'choices.json';_write(path,draft)
    return path


def test_report_reuses_one_real_slab_diagnostic_and_preserves_pending(tmp_path):
    from dwg_semantic.slab_modeling import prepare_slabs
    from dwg_semantic.underside_preflight import spatial_diagnostics
    job,doc,dec=case(tmp_path/'case')
    from test_candidate_decision_draft import case as pending_case
    pending,_,_,cla=pending_case(tmp_path/'pending')
    # Independent unknown form remains pending alongside an actual roof gap.
    cla['automatic_plan']['facade_systems'][0]['unresolved_faces'][0]['source_entity_ids']=['roof:edge']
    cla['automatic_plan']['facade_systems'][0]['source_entity_ids']=['roof:edge']
    _write(job/'classification.json',cla)
    with patch('dwg_semantic.slab_modeling.prepare_slabs',wraps=prepare_slabs) as slabs, \
         patch('dwg_semantic.underside_preflight.spatial_diagnostics',wraps=spatial_diagnostics) as planar, \
         patch('dwg_semantic.base_assembly.assemble_building_base') as assembly, \
         patch('dwg_semantic.skp_native.Native') as native:
        report=source_report(job,tmp_path/'report',underside=True)
        assert slabs.call_count==planar.call_count==1 and assembly.call_count==native.call_count==0
        reused=source_report(job,tmp_path/'reused',from_report=report['report'],underside=True)
        assert slabs.call_count==planar.call_count==1
    codes={r['code'] for r in report['issues']}
    assert {'candidate_form_requires_semantic_review','underside_projection_evidence_required',
            'slab_partial_boundary_source_role_required'} <= codes
    assert _read(Path(report['underside_diagnostics']))==_read(Path(reused['underside_diagnostics']))
    assert all(not r['selected'] for r in _read(Path(report['underside_draft']))['entries'])
    assert not (job/'prepared-building-base.plan.json').exists()


def test_actual_base_cannot_freeze_before_spatial_choices(tmp_path):
    job,_,_=case(tmp_path/'case')
    with patch('dwg_semantic.base_assembly.verify_assembly_recipe') as replay, \
         patch('dwg_semantic.skp_native.Native') as native:
        result=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert not result['base_written'] and replay.call_count==native.call_count==0
    assert result['underside_diagnostics']['uncovered_regions'][0]['area_mm2']==157500
    assert not (job/'prepared-building-base.plan.json').exists()


@pytest.mark.parametrize('bad',['kind','cap','footprint','source','remainder'])
def test_known_bad_metadata_precedes_all_expensive_hooks(tmp_path,bad):
    job,doc,dec=case(tmp_path/'case')
    row={'id':'P','roof_component_ids':[{'kind':'region','system_id':'upper','component_id':'not-yet-expanded'}],
         'cap_z_mm':3237,'source_entity_ids':['roof:edge'],
         'footprint':{'outer':[[900,0],[1800,0],[1800,175],[900,175]],'holes':[]}}
    if bad=='kind':row['roof_component_ids']=[{'kind':'system','system_id':'upper'}]
    if bad=='cap':row.pop('cap_z_mm')
    if bad=='footprint':row['footprint']={'parts':[]}
    if bad=='source':row.pop('source_entity_ids')
    if bad=='remainder':dec['source_dispositions']={'boundary:partial':{'status':'reference','scope':'unmodeled_remainder','reason':'Wrong material claim'}}
    dec['wall_under_roof']['height_projection_regions']=[row]
    _write(job/'decisions.json',dec)
    with patch('dwg_semantic.slab_modeling.prepare_slabs') as slabs, \
         patch('dwg_semantic.classifier.attach_automatic_plan') as recognition, \
         patch('dwg_semantic.base_assembly.assemble_building_base') as assembly, \
         patch('dwg_semantic.base_assembly.verify_assembly_recipe') as replay, \
         patch('dwg_semantic.skp_native.Native') as native:
        result=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert not result['base_written'] and all(h.call_count==0 for h in [slabs,recognition,assembly,replay,native])


@pytest.mark.parametrize('bad',['source','decision','rules','geometry','runtime','footprint','cap','wrong-owner','unselected'])
def test_bound_draft_rejects_drift_or_incomplete_choices(tmp_path,bad):
    job,doc,dec=case(tmp_path/'case');report=source_report(job,tmp_path/'report',underside=True)
    selected=choice(tmp_path,report);draft=_read(selected)
    if bad in ('decision','rules','geometry'):
        path=job/({'decision':'decisions.json','rules':'rules.json','geometry':'classification.json'}[bad])
        data=_read(path);data['unexpected_drift']=True;_write(path,data)
    elif bad=='source':Path(doc['intake']['source_path']).write_bytes(b'changed source')
    elif bad=='runtime':draft['runtime_sha256']='0'*64
    elif bad=='footprint':draft['entries'][0]['footprint']['outer'][0][0]+=1
    elif bad=='cap':draft['entries'][0]['decision']['cap_z_mm']=1
    elif bad=='wrong-owner':draft['entries'][0]['decision']['roof_component_ids']=[{'kind':'system','system_id':'upper'}]
    else:
        for row in draft['entries']:row['selected']=False
    _write(selected,draft);before=(job/'decisions.json').read_bytes()
    with pytest.raises(WorkflowError):edit_decisions(job,selected)
    assert before==(job/'decisions.json').read_bytes()


def test_choices_transfer_via_formal_audit_then_full_review(tmp_path):
    job,doc,dec=case(tmp_path/'case');report=source_report(job,tmp_path/'report',underside=True)
    edited=edit_decisions(job,choice(tmp_path,report));current=_read(job/'decisions.json')
    system=current['slabs']['systems'][0]
    assert system['extent']==dec['slabs']['systems'][0]['extent'] and system['source_entity_ids']==['roof:edge']
    assert system['evidence'][-1]['source_entity_ids']==['roof:edge','boundary:partial']
    assert len(system['evidence'][-1]['supports'])==2
    assert edited['patch_impact']['prepared_base']['state']=='invalidated_by_recipe_input_change'
    audit=_read(Path(edited['audit_file']))
    assert audit['changes'] and all('before' in r and 'after' in r for r in audit['changes'])
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['base_written']
    review=review_job(job)
    assert review['status']=='ready_for_confirmation'
    plan=_read(job/'model.plan.json')
    assert plan['fixed_standard_audit']['all_pass'] and plan['final_source_accounting']['all_accounted']
    assert len([g for g in plan['groups'] if g['category']=='slab'])==1
    assert not list(job.glob('*.skp')) and not (job/'approval.json').exists()


def test_draft_revision_keeps_parent_and_skips_default_auto_work(tmp_path):
    job,doc,dec=case(tmp_path/'case')
    # A real historical generated base triggers automatic preparation in default revise.
    _write(job/'prepared-building-base.plan.json',{'assembly_recipe':{'schema':'historical-test'}})
    _write(job/'approval.json',{'historical':'not transferred'})
    dec['prepared_base_height_rules']={'old':{'height_mm':999}}
    _write(job/'decisions.json',dec)
    before={p.name:p.read_bytes() for p in job.iterdir() if p.is_file()}
    with patch('dwg_semantic.base_assembly.prepare_base_job',return_value={'status':'blocked'}) as prepare, \
         patch('dwg_semantic.pipeline.review_job',return_value={'status':'blocked'}) as review:
        revise_job(job,tmp_path/'default')
    assert prepare.call_count==review.call_count==1
    with patch('dwg_semantic.base_assembly.prepare_base_job') as prepare, \
         patch('dwg_semantic.pipeline.review_job') as review, \
         patch('dwg_semantic.change_impact.assess_reuse') as reuse, \
         patch('dwg_semantic.skp_native.Native') as native:
        result=revise_job(job,tmp_path/'draft',draft_only=True)
    assert all(h.call_count==0 for h in [prepare,review,reuse,native]) and result['draft_only']
    assert before=={p.name:p.read_bytes() for p in job.iterdir() if p.is_file()}
    draft=tmp_path/'draft'
    assert not any((draft/name).exists() for name in ['approval.json','review.json','model.plan.json','prepared-building-base.plan.json','.review-cache'])
    assert 'prepared_base_height_rules' not in _read(draft/'decisions.json')
    with pytest.raises(WorkflowError):revise_job(job,draft,draft_only=True)
    with pytest.raises(WorkflowError):revise_job(job,tmp_path/'force',draft_only=True,force_full=True)


def test_patch_preview_is_readonly_and_base_guards_stay(tmp_path):
    from dwg_semantic.change_impact import preview_patch
    job,doc,dec=case(tmp_path/'case');report=source_report(job,tmp_path/'report',underside=True)
    selected=choice(tmp_path,report)
    with patch('dwg_semantic.skp_native.Native') as native:
        result=preview_patch(job,selected)
    assert not result['job_inputs_modified'] and native.call_count==0
    assert result['changes'] and result['prepared_base']['state']=='invalidated_by_recipe_input_change'
    with pytest.raises(WorkflowError,match='僅可命名'):prepare_base_job(job,job/'prepared-building-base-02.plan.json')
    _write(job/'prepared-building-base.plan.json',{'existing':True})
    with pytest.raises(WorkflowError,match='基底已存在'):prepare_base_job(job,job/'prepared-building-base.plan.json',rerun_reason='Not overwrite permission')


def test_idless_hatch_evidence_is_not_a_material_or_a_keyerror(tmp_path):
    from dwg_semantic.data_contract import check_inputs
    from dwg_semantic.underside_preflight import candidate_materials
    job,doc,dec=case(tmp_path/'case')
    cla={'automatic_plan':{'facade_systems':[{'id':'facade', 'hatch_profiles':[
        {'loop_index':0,'footprint':dec['slabs']['systems'][0]['extent'],'source_entity_ids':['roof:edge']}]}]}}
    dec['source_dispositions']={'boundary:partial':{'status':'reference','scope':'unmodeled_remainder','reason':'Wrong provenance claim'}}
    result=check_inputs(doc,dec,cla)
    assert 'source_remainder_requires_material_provenance' in {r['code'] for r in result['issues']}
    assert [r['id'] for r in candidate_materials(doc,cla,dec)]==['material:a']


def test_explicit_retained_base_is_observation_only_and_drift_bound(tmp_path):
    from dwg_semantic.base_assembly import assemble_building_base
    job,doc,dec=case(tmp_path/'case')
    base,_=assemble_building_base(doc,{},dec)
    observed=tmp_path/'observed.json';_write(observed,base)
    report=source_report(job,tmp_path/'report',underside=True,prepared_base_plan=observed)
    diagnostics=_read(Path(report['underside_diagnostics']))
    assert diagnostics['basis']=='explicit_retained_geometry_observation_not_current_recipe_validation'
    assert diagnostics['observed_base']['qualified'] is False
    assert len(diagnostics['uncovered_regions'])==1 and not (job/'prepared-building-base.plan.json').exists()
    selected=choice(tmp_path,report)
    base['groups'][0]['outer'][0][0]+=1;_write(observed,base)
    with pytest.raises(WorkflowError,match='observed_building_base_changed'):edit_decisions(job,selected)
    with pytest.raises(WorkflowError,match='observed_building_base_changed'):
        source_report(job,tmp_path/'reused',from_report=report['report'])
    base['document_digest']='0'*64;_write(observed,base)
    with pytest.raises(WorkflowError,match='同一document'):
        source_report(job,tmp_path/'wrong',underside=True,prepared_base_plan=observed)


def test_no_saved_base_has_exact_diagnostic_assembly_and_formal_draft_exit(tmp_path):
    from dwg_semantic.base_assembly import assemble_building_base
    job,doc,dec=case(tmp_path/'case')
    blocked=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert not blocked['base_written'] and 'underside_draft' in blocked
    with patch('dwg_semantic.base_assembly.assemble_building_base',wraps=assemble_building_base) as assembly, \
         patch('dwg_semantic.skp_native.Native') as native:
        report=source_report(job,tmp_path/'exact',diagnostic_base=True,underside=True)
    assert assembly.call_count==1 and native.call_count==0 and report['diagnostic_base_computed']
    diagnostics=_read(Path(report['underside_diagnostics']))
    assert diagnostics['basis']=='current_assembled_building_base_before_independent_review'
    assert diagnostics['uncovered_regions']==blocked['underside_diagnostics']['uncovered_regions']
    edited=edit_decisions(job,choice(tmp_path,report))
    assert edited['status']=='draft_edited_review_required'
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['base_written']
    assert not (job/'approval.json').exists()


def test_blocked_base_summary_keeps_large_exact_diagnostics_in_full_artifact(tmp_path):
    from dwg_semantic.command_summary import summarize
    job,doc,dec=case(tmp_path/'case')
    blocked=prepare_base_job(job,job/'prepared-building-base.plan.json')
    blocked['underside_diagnostics']['uncovered_regions']*=1000
    summary=summarize(blocked,job)
    assert summary['underside_diagnostics']['uncovered_region_count']==1000
    assert 'uncovered_regions' not in summary['underside_diagnostics']
    assert _read(Path(summary['full_result_file']))['underside_diagnostics']==blocked['underside_diagnostics']
    assert 'edit-decisions' in summary['next_step']
