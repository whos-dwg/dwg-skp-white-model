"""Drafts, applied intent and frozen rules remain distinct at both boundaries."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from unittest.mock import patch

import pytest
from dwg_semantic.sync_decisions import (resolve_job_context, initial_binding, public_resolution,
                                        validate_plan_context, digest)
from dwg_semantic.workflow_io import digest_file, WorkflowError
from dwg_semantic.live_workflow import live_model_plan_job, live_repair_apply_job
from dwg_semantic.model_sync import _rules, _index, build_model_sync_plan
from dwg_semantic.component_index import make_index, load_index, INDEX_NAME
from test_model_sync import case, native, poly
from test_route_preflight import bind_intent, cad_context, route_inputs


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')


def approve_fixture(job):
    review={'schema':'dwg-skp-review-v2','status':'ready_for_confirmation','blockers':[],
        'runtime_sha256':'isolated-recorded-runtime',
        'input_hashes':{name:digest_file(job/name) for name in ('document.json','rules.json','decisions.json')}}
    review['review_sha256']=digest(review);write(job/'review.json',review)
    write(job/'approval.json',{'schema':'dwg-skp-approval-v2','confirmation':'isolated fixture approval',
        'review_sha256':review['review_sha256'],'runtime_sha256':review['runtime_sha256'],'input_hashes':review['input_hashes']})


def job_case(tmp_path,*,approved=True):
    c=case(tmp_path);job=tmp_path/'job';job.mkdir()
    decisions={'source_sha256':c['doc']['intake']['source_sha256'],
               'layer_mapping':{'A-WALL':{'category':'architectural_wall','height_mm':3000,'footprint_confirmed':True}}}
    for name,value in [('document.json',c['doc']),('rules.json',_rules()),('decisions.json',decisions)]:write(job/name,value)
    if approved:
        approve_fixture(job)
    c['live']['root']['decision_context']=initial_binding(c['doc'],decisions)
    c['live']['model']['path'] = str(tmp_path / 'current.skp')
    if approved:
        bind_intent(job, c['live'])
    c.update(job=job,decisions=decisions)
    return c


def observation_files(c,tmp_path):
    sel=tmp_path/'empty.json';cad=tmp_path/'cad.json'
    write(sel,{'success':True,'status':'EMPTY_SELECTION','observed_at_utc':datetime.now(timezone.utc).isoformat(),
               'document':{'path':str(c['source'])},'selection_source':'PickfirstSelectionSet','selection_count':0,
               'returned_count':0,'objects':[],'truncated':False})
    write(cad,native(c));return sel,cad


def plan_whole(c, path, selection, cad):
    with patch('dwg_semantic.sync.bridge_operations.inspect_active_white_model', return_value=c['live']):
        return live_model_plan_job(c['job'], path, selection_path=selection, cad_model_path=cad,
                                   route_inputs=route_inputs(c['source'], c['live']))


def refresh_whole(c, cad):
    write(cad, native(c))
    context = cad.with_name('current-context.json')
    write(context, cad_context(c['source']))
    return {'current_cad_model_path': cad, 'cad_context_path': context}


def test_one_context_resolves_approved_intent_and_actual_native_binding(tmp_path):
    c=job_case(tmp_path);context=resolve_job_context(c['job'],c['doc'],c['live'])
    assert context['status']=='aligned' and context['decisions']==c['decisions']
    assert context['intent']['rules_sha256']==digest(_rules())


@pytest.mark.parametrize('change',['draft','missing_approval','applied_decisions','applied_profile','wrong_source','missing_native_binding'])
def test_conflicts_cannot_silently_replace_applied_model(tmp_path,change):
    c=job_case(tmp_path)
    if change=='draft':
        c['decisions']['layer_mapping']['A-WALL']['height_mm']=5000;write(c['job']/'decisions.json',c['decisions'])
    if change=='missing_approval':(c['job']/'approval.json').unlink()
    if change=='applied_decisions':c['live']['root']['decision_context']['decisions_sha256']='old-approved'
    if change=='applied_profile':c['live']['root']['decision_context']['profile']={'id':'other-profile'}
    if change=='wrong_source':
        c['decisions']['source_sha256']='other';write(c['job']/'decisions.json',c['decisions'])
        with pytest.raises(WorkflowError):resolve_job_context(c['job'],c['doc'],c['live'])
        return
    if change=='missing_native_binding':c['live']['root'].pop('decision_context')
    result=resolve_job_context(c['job'],c['doc'],c['live'])
    assert result['status']=='review_required' and result['decisions']=={} and result['conflicts']


def test_legacy_binding_requires_the_exact_native_payload_digest(tmp_path):
    c=job_case(tmp_path);c['live']['root'].pop('decision_context')
    payload={'decisions_digest':digest(c['decisions'])}
    write(c['job']/'model.plan.json',payload)
    c['live']['root']['payload_sha256']=digest(payload)
    assert resolve_job_context(c['job'],c['doc'],c['live'])['status']=='aligned'
    c['live']['root']['payload_sha256']='different'
    assert resolve_job_context(c['job'],c['doc'],c['live'])['status']=='review_required'


def test_legacy_without_decisions_uses_actual_recipes_and_frozen_job_rules(tmp_path):
    c=job_case(tmp_path);(c['job']/'decisions.json').unlink();c['live']['root'].pop('decision_context')
    result=resolve_job_context(c['job'],c['doc'],c['live'])
    assert result['legacy_provenance_only'] and result['status']=='aligned'
    (c['job']/'rules.json').unlink()
    with pytest.raises(WorkflowError):resolve_job_context(c['job'],c['doc'],c['live'])


def test_unapproved_draft_stops_at_preflight_before_geometry_or_plan(tmp_path):
    c=job_case(tmp_path,approved=False);sel,cad=observation_files(c,tmp_path);out=tmp_path/'review.json'
    bind_intent(c['job'], c['live'])
    with patch('dwg_semantic.sync.bridge_operations.inspect_active_white_model',
               side_effect=AssertionError('unapproved draft must stop before geometry')):
        result=live_model_plan_job(c['job'],out,selection_path=sel,cad_model_path=cad,
            route_inputs=route_inputs(c['source'],c['live']))
    assert result['status']=='blocked' and result['route']=='revise_review_approve'
    assert not result['plan_allowed'] and not result['approval_granted'] and not out.exists()


def test_decision_change_after_plan_is_rejected_before_native_dispatch(tmp_path):
    c=job_case(tmp_path);sel,cad=observation_files(c,tmp_path);out=tmp_path/'plan.json'
    assert plan_whole(c, out, sel, cad)['status'] == 'up_to_date'
    c['decisions']['layer_mapping']['A-WALL']['height_mm']=4000;write(c['job']/'decisions.json',c['decisions'])
    with patch('dwg_semantic.sync.bridge_operations.apply_live_repair_plan',side_effect=AssertionError('must not write')):
        with pytest.raises(WorkflowError,match='變更'):live_repair_apply_job(out,confirmation_sha256=json.loads(out.read_text(encoding='utf-8'))['plan_sha256'])


def test_successful_noop_publishes_index_but_failed_apply_leaves_previous_generation(tmp_path):
    c=job_case(tmp_path);sel,cad=observation_files(c,tmp_path);out=tmp_path/'plan.json'
    assert plan_whole(c, out, sel, cad)['status'] == 'up_to_date'
    from test_sync_cli import read_plan
    plan=read_plan(out);post=deepcopy(c['live'])
    receipt={'schema':'dwg-skp-live-repair-receipt-v1','verified':True,'status':'unchanged',
             'action':plan['action'],'plan_sha256':plan['plan_sha256'],'component_index_snapshot':post}
    with patch('dwg_semantic.sync.bridge_operations.apply_live_repair_plan',return_value=receipt):
        result=live_repair_apply_job(out,confirmation_sha256=plan['plan_sha256'], **refresh_whole(c, cad))
    assert result['component_index']['status']=='published'
    assert result['component_index_read_stats']==post['read_stats']
    path=c['job']/INDEX_NAME;previous=path.read_bytes()
    assert load_index(path,c['doc'],post,resolve_job_context(c['job'],c['doc'],post))[1]=='verified'
    with patch('dwg_semantic.sync.bridge_operations.apply_live_repair_plan',side_effect=WorkflowError('aborted')):
        with pytest.raises(WorkflowError, match='aborted'):
            live_repair_apply_job(out,confirmation_sha256=plan['plan_sha256'], **refresh_whole(c, cad))
    assert path.read_bytes()==previous


def test_approved_layer_decisions_supply_new_component_dimensions(tmp_path):
    c=job_case(tmp_path);c['decisions']['layer_mapping']['NEW-EXACT']={
        'category':'curtain_accessory','height_mm':1234,'base_z_mm':100,'footprint_confirmed':True}
    write(c['job']/'decisions.json',c['decisions'])
    approve_fixture(c['job']);c['live']['root']['decision_context']=initial_binding(c['doc'],c['decisions'])
    context=resolve_job_context(c['job'],c['doc'],c['live'])
    p=build_model_sync_plan(c['doc'],native(c,[*c['raw']['entities'],poly('NEW',30000,1000,'NEW-EXACT')]),c['live'],decision_context=context)
    assert p['create'][0]['height_mm']==1234 and p['create'][0]['base_z_mm']==100


def profiled_case(tmp_path):
    from dwg_semantic.source_profiles import freeze_job_rules,job_profile_binding
    from test_source_profiles import profile
    c=job_case(tmp_path)
    (c['job']/'rules.json').unlink()  # This disposable fixture is still being assembled.
    _,pin=freeze_job_rules(c['job'],_rules(),profile(),mode='library',source_sha256=c['doc']['intake']['source_sha256'])
    write(c['job']/'job.json',{'rules_binding':pin})
    c['doc']['source_profile_binding']=job_profile_binding(c['job']);write(c['job']/'document.json',c['doc'])
    approve_fixture(c['job'])
    bind_intent(c['job'], c['live'])
    return c


def test_sync_additions_use_selected_frozen_profile_and_keep_version_provenance(tmp_path):
    c=profiled_case(tmp_path);context=resolve_job_context(c['job'],c['doc'],c['live'])
    assert context['status']=='aligned' and context['intent']['profile']['version']=='1.0.0'
    p=build_model_sync_plan(c['doc'],native(c,[*c['raw']['entities'],poly('NEW',30000,2000,'ZZW')]),c['live'],decision_context=context)
    assert p['create'][0]['category']=='architectural_wall' and p['create'][0]['tag']=='ZZW'
    assert p['decision_resolution']['intent']['profile']==context['intent']['profile']


def test_unknown_incremental_layer_under_profile_requires_job_disposition(tmp_path):
    from dwg_semantic.live_repair import LiveRepairError
    c=profiled_case(tmp_path);context=resolve_job_context(c['job'],c['doc'],c['live'])
    with pytest.raises(LiveRepairError,match='用途'):
        build_model_sync_plan(c['doc'],native(c,[*c['raw']['entities'],poly('NEW',30000,2000,'UNREVIEWED')]),c['live'],decision_context=context)


def test_frozen_profile_tamper_rejected_at_sync_apply_boundary(tmp_path):
    c=profiled_case(tmp_path);sel,cad=observation_files(c,tmp_path);out=tmp_path/'plan.json'
    assert plan_whole(c, out, sel, cad)['status'] == 'up_to_date'
    profile=json.loads((c['job']/'source-profile.json').read_text(encoding='utf-8'));profile['version']='2.0.0'
    write(c['job']/'source-profile.json',profile)
    with patch('dwg_semantic.sync.bridge_operations.apply_live_repair_plan',side_effect=AssertionError('must not write')):
        with pytest.raises(WorkflowError):live_repair_apply_job(out,confirmation_sha256=json.loads(out.read_text(encoding='utf-8'))['plan_sha256'])
