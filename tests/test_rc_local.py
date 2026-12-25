"""Enabled RC cuts through formal opening/source revisions; boundary substitutes."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from contextlib import contextmanager,ExitStack

import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file
from test_change_impact import native_boundary,patch_file
from test_opening_height_local import physical
from test_slab_local import complex_case


def rc_case(root):
    from test_automatic_plan_recognition import rect
    from dwg_semantic.slab_modeling import prepare_slabs
    from dwg_semantic.base_assembly import assemble_building_base
    job=complex_case(root);doc=_read(job/'document.json');dec=_read(job/'decisions.json')
    source=doc['intake']['source_path']
    def add(identity,x1,y1,x2,y2):
        row=rect(identity,'A-OUTLINE',x1,y1,x2,y2);row['source_file']=source;doc['entities'].append(row)
        return {'outer':[[x1,y1],[x2,y1],[x2,y2],[x1,y2]],'holes':[]}
    slab=add('s::host-floor',1000,-100,4000,300)
    zone=add('s::host-drop',2500,-100,4000,300)
    dec['slabs']['systems'].append({'id':'host-floor','role':'floor','extent':slab,'source_entity_ids':['s::host-floor'],
        'default_top_z_mm':2400,'default_thickness_mm':200,
        'step_risers':{'enabled':True,'thickness_mm':200,'profile':'edge_aligned_full_depth'},
        'zones':[{'id':'host-drop','footprint':zone,'method':'explicit','top_z_mm':2700,'thickness_mm':200,
            'source_entity_ids':['s::host-drop']}],'openings':[]})
    far=add('s::far-floor',12000,-100,13500,300)
    dec['slabs']['systems'].append({'id':'far-floor','role':'floor','extent':far,'source_entity_ids':['s::far-floor'],
        'default_top_z_mm':2000,'default_thickness_mm':200,'zones':[],'openings':[]})
    plates=prepare_slabs(doc,dec['slabs']);assert not plates['blockers'],plates['blockers']
    base,_=assemble_building_base(doc,_read(job/'classification.json'),dec,_slab_groups=plates['groups'])
    targets=[g['id']for g in base['groups']if set(g['source_entity_ids'])&{'s::left','s::right'}]
    dec['building_slab_cuts']['target_component_ids'].extend(targets)
    dec['building_slab_cuts']['target_component_ids'].append('s::far')
    dec['building_slab_cuts']['target_categories'].append('lintel')
    _write(job/'document.json',doc);_write(job/'decisions.json',dec)
    return job


@contextmanager
def scoped_spies():
    from dwg_semantic.modeling import prepare_model
    from dwg_semantic.base_assembly import assemble_building_base
    from dwg_semantic.plan_recognition import recognize_plan
    from dwg_semantic.wall_under_roof import resolve_walls_under_roof
    from dwg_semantic.slab_contacts import resolve_building_slab_cuts
    from dwg_semantic.native_preflight import probe_native_geometry
    calls={'materials':[],'assembly':[],'recognition':[],'fit':[],'cut':[],'native':[]}
    def far(ids):return any(str(key).endswith('::far')or key=='s::far'for key in ids)
    def materials(*args,**kwargs):
        replay=kwargs.get('_opening_replay');scope=kwargs.get('_source_scope')
        assert replay is not None or scope is not None,'Full material preparation before local filtering'
        assert not far(scope or [g['id']for g in replay['materials']])
        calls['materials'].append(deepcopy(kwargs));return prepare_model(*args,**kwargs)
    def assembly(*args,**kwargs):
        assert kwargs.get('_scope')and not far(kwargs['_scope']['material_source_ids'])
        calls['assembly'].append(deepcopy(kwargs['_scope']));return assemble_building_base(*args,**kwargs)
    def recognition(document,*args,**kwargs):
        ids=[r['entity_id']for r in document['entities']];assert not far(ids)
        calls['recognition'].append(ids);return recognize_plan(document,*args,**kwargs)
    def fit(groups,*args,**kwargs):
        assert not far(s for g in groups for s in g['source_entity_ids'])
        calls['fit'].append([g['id']for g in groups]);return resolve_walls_under_roof(groups,*args,**kwargs)
    def cut(groups,*args,**kwargs):
        if not kwargs.get('_validation'):
            assert not far(s for g in groups for s in g['source_entity_ids'])
            calls['cut'].append([g['id']for g in groups])
        return resolve_building_slab_cuts(groups,*args,**kwargs)
    def native(payload,*args,**kwargs):
        assert not far(s for g in payload['groups']for s in g['source_entity_ids'])
        calls['native'].append(deepcopy(payload['groups']));return probe_native_geometry(payload,*args,**kwargs)
    with ExitStack()as stack:
        for name,fn in [('modeling.prepare_model',materials),('base_assembly.assemble_building_base',assembly),
            ('plan_recognition.recognize_plan',recognition),('wall_under_roof.resolve_walls_under_roof',fit),
            ('slab_contacts.resolve_building_slab_cuts',cut),('native_preflight.probe_native_geometry',native)]:
            stack.enter_context(patch('dwg_semantic.'+name,side_effect=fn))
        for name in ('slab_modeling.prepare_slabs','base_assembly.prepare_base_job','classifier.attach_automatic_plan'):
            stack.enter_context(patch('dwg_semantic.'+name,side_effect=AssertionError('Unchanged slab/full base/recognition regenerated')))
        yield calls


def assert_work(local,full,calls,path,*,source=False,prepared=False):
    scope=local['change_impact']['source_revision'if source else'opening_height']
    assert calls['materials']and calls['fit']and calls['cut']and len(calls['native'])==1
    assert len(calls['assembly'])==(2 if prepared and source else 1 if prepared or source else 0)
    assert bool(calls['recognition'])==source
    assert {g['id']for g in calls['native'][0]}==set(scope['native_preflight_component_ids'])
    a=_read(path/'local/change-impact.json');b=_read(path/'full/change-impact.json')
    assert not any(r['stage']in {'slab_system_generation','slab_shell_generation'}for r in a['component_calculations'])
    count=lambda report,stage:sum(r['stage']==stage for r in report['component_calculations'])
    for stage in ('material_generation','height_fit_component','rc_material_cut'):
        assert count(a,stage)<count(b,stage),(stage,count(a,stage),count(b,stage))
    assert scope['rc_cut_replay']and scope['native_geometry_inheritance']['historical_checks_preserved_without_relabelling']


@pytest.mark.parametrize('prepared',[False,True])
def test_enabled_rc_opening_height_is_local_and_matches_full(tmp_path,native_boundary,prepared):
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    job=rc_case(tmp_path/'source')
    if prepared:
        made=prepare_base_job(job,job/'prepared-building-base.plan.json');assert made['status']=='ready_for_review',made
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    old=_read(job/'model.plan.json')
    assert any(r['removed_volume_mm3']>0 for r in old['base_component_cut_audit']['cuts']
        if any(s in {'s::left','s::right'}for g in old['base_component_cut_audit']['original_groups']
            if g['id']==r['original_component_id']for s in g['source_entity_ids']))
    file=patch_file(job,tmp_path/'patch.json',['object_overrides','s::window','height_mm'],1600)
    with scoped_spies()as calls:local=revise_job(job,tmp_path/'local',decisions_patch=file)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_opening_height',local['change_impact']
    full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert full['status']==local['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert old['base_component_cut_audit']['removed_volume_mm3']!=_read(tmp_path/'local/model.plan.json')['base_component_cut_audit']['removed_volume_mm3']
    assert_work(local,full,calls,tmp_path,prepared=prepared)
    for key in ('base_component_cut_audit','wall_under_roof_audit'):
        assert _read(tmp_path/'local/model.plan.json')[key]==_read(tmp_path/'full/model.plan.json')[key],key
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),_read(job/'document.json'),
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('prepared',[False,True])
def test_enabled_rc_source_detach_rebinds_targets_and_matches_full(tmp_path,native_boundary,prepared):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.source_revision import revise_source_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    from test_source_revision_local import observe
    job=rc_case(tmp_path/'source')
    if prepared:
        made=prepare_base_job(job,job/'prepared-building-base.plan.json');assert made['status']=='ready_for_review',made
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    old=_read(job/'model.plan.json')
    source,current=observe(job,'detach',rekey=True)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),scoped_spies()as calls:
        local=revise_source_job(job,tmp_path/'local',source)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_source_junction',local['change_impact']
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert full['status']==local['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert_work(local,full,calls,tmp_path,source=True,prepared=prepared)
    for key in ('base_component_cut_audit','wall_under_roof_audit'):
        assert _read(tmp_path/'local/model.plan.json')[key]==_read(tmp_path/'full/model.plan.json')[key],key
    scope=local['change_impact']['source_revision']
    assert scope['rc_cut_replay']['target_rebindings']
    assert scope['rc_cut_replay']['removed_target_component_ids']
    assert old['base_component_cut_audit']['removed_volume_mm3']!=_read(tmp_path/'local/model.plan.json')['base_component_cut_audit']['removed_volume_mm3']
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


def test_prepared_coupled_candidate_change_keeps_source_cut_selection(tmp_path,native_boundary):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.source_revision import revise_source_job
    from dwg_semantic.base_assembly import prepare_base_job,assemble_building_base,verify_assembly_recipe
    from dwg_semantic.classifier import classify_document
    from dwg_semantic.slab_modeling import prepare_slabs
    from test_source_revision_local import observe
    job=rc_case(tmp_path/'source');doc=_read(job/'document.json');dec=_read(job/'decisions.json')
    doc['entities']=[r for r in doc['entities']if r['entity_id']not in {'s::door','s::window'}]
    next(r for r in doc['entities']if r['entity_id']=='s::right')['source_file']=doc['intake']['source_path']
    dec['object_overrides'].pop('s::window');dec['use_automatic_plan_recognition']=True
    dec['recognition']={'source_sha256':doc['intake']['source_sha256'],'settings':{'coupled_wall_network_mode':'coupled'},
        'source_network':{'wall_layers':['A-WALL'],'door_layers':[],'window_layers':[],'column_layers':[]}}
    classification=classify_document(doc,_read(job/'rules.json'),recognition_decisions=dec['recognition'])
    base,_=assemble_building_base(doc,classification,dec,_slab_groups=prepare_slabs(doc,dec['slabs'])['groups'])
    dec['building_slab_cuts']['target_component_ids']=[g['id']for g in base['groups']if set(g['source_entity_ids'])&
        {'s::left','s::right','s::far','s::cut-wall','s::column','s::curtain','s::accessory'}]
    for name,value in [('document.json',doc),('decisions.json',dec),('classification.json',classification)]:_write(job/name,value)
    made=prepare_base_job(job,job/'prepared-building-base.plan.json');assert made['status']=='ready_for_review',made
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    source,current=observe(job,'detach',rekey=True)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),scoped_spies()as calls:
        local=revise_source_job(job,tmp_path/'local',source)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_source_junction'
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert local['status']==full['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    for key in ('base_component_cut_audit','wall_under_roof_audit'):
        assert _read(tmp_path/'local/model.plan.json')[key]==_read(tmp_path/'full/model.plan.json')[key]
    changes=local['change_impact']['source_revision']['rc_cut_replay']['target_rebindings']
    assert any(row['current_material_ids']!=[row['old_material_id']]for row in changes),changes
    assert_work(local,full,calls,tmp_path,source=True,prepared=True)
    verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,
        _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('problem',['invalid_category','forged_originals','missing_source_recipe'])
def test_rc_local_qualification_requires_real_policy_and_history(tmp_path,native_boundary,problem):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.change_impact import assess_reuse
    job=rc_case(tmp_path/'source');assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    dec=_read(job/'decisions.json');dec['object_overrides']['s::window']['height_mm']=1600
    if problem=='invalid_category':dec['building_slab_cuts']['target_categories']=['slab']
    else:
        payload=_read(job/'model.plan.json')
        if problem=='forged_originals':payload['base_component_cut_audit']['original_groups'][0]['height_mm']=9999
        else:payload.pop('opening_height_recipe')
        payload.update(validated=True,trusted=True);_write(job/'model.plan.json',payload)
    _write(job/'decisions.json',dec)
    with patch('dwg_semantic.opening_height.recalculate',side_effect=AssertionError('Untrusted cuts reached local engine')):
        result,_=assess_reuse(job,allow_explanations=True,allow_opening_height=True)
    assert not result['eligible'],result


def test_force_full_does_not_rebind_targets_from_an_invalid_kernel_identity(tmp_path,native_boundary,monkeypatch):
    from dwg_semantic.pipeline import review_job,revise_job
    job=rc_case(tmp_path/'source');assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    file=patch_file(job,tmp_path/'patch.json',['object_overrides','s::window','height_mm'],1600)
    monkeypatch.setattr('dwg_semantic.change_impact.native_identity',lambda:{'available':False,'different_test_kernel':True})
    with patch('dwg_semantic.opening_height.prepare_full_cut_targets',side_effect=AssertionError('Invalid kernel authorized old target recipe')):
        full=revise_job(job,tmp_path/'full',decisions_patch=file,force_full=True)
    assert full['change_impact']['mode']=='full_review_fallback'
    assert 'native_kernel_identity_changed'in full['change_impact']['reasons']
    assert full['change_impact']['actual_calls']['recognition']>0


@pytest.mark.parametrize('when',['independent_source','source_after_rebinding'])
def test_rc_independence_and_target_rebinding_cannot_bypass_drift(tmp_path,native_boundary,monkeypatch,when):
    from dwg_semantic import base_assembly,presentation_review,rc_target_binding
    from dwg_semantic.pipeline import review_job,revise_job
    from dwg_semantic.workflow_io import WorkflowError
    job=rc_case(tmp_path/'source')
    assert base_assembly.prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
    file=patch_file(job,tmp_path/'patch.json',['object_overrides','s::window','height_mm'],1600)
    if when=='independent_source':
        original=base_assembly.assemble_building_base
        def disagree(*args,**kwargs):
            result,effective=original(*args,**kwargs);assert kwargs.get('_scope')
            result['groups'][0]['height_mm']+=1;return result,effective
        monkeypatch.setattr(base_assembly,'assemble_building_base',disagree)
    else:
        original=rc_target_binding.rebind_targets
        def drift(*args,**kwargs):
            result=original(*args,**kwargs)
            Path(_read(job/'document.json')['intake']['source_path']).write_bytes(b'Concurrent source change after RC target binding')
            return result
        monkeypatch.setattr(rc_target_binding,'rebind_targets',drift)
    with patch.object(presentation_review,'certify_review')as certify,pytest.raises(WorkflowError,match='不同|已改變'):
        revise_job(job,tmp_path/'local',decisions_patch=file)
    assert not certify.called and not(tmp_path/'local/.validation-receipts/full-review.json').exists()


def test_partial_part_selection_cannot_expand_when_a_source_host_disappears(tmp_path,native_boundary):
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.source_revision import revise_source_job
    from test_source_revision_local import observe
    job=rc_case(tmp_path/'source');dec=_read(job/'decisions.json')
    dec['building_slab_cuts']['target_component_ids'].remove('s::left/s::door/side/0')
    _write(job/'decisions.json',dec)
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    source,current=observe(job,'detach',rekey=True)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        local=revise_source_job(job,tmp_path/'local',source)
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert local['status']==full['status']=='blocked'
    assert local['change_impact']['mode']=='full_review_fallback'
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert any(r.get('code')=='building_slab_cut_target_missing'for r in local['blockers']if isinstance(r,dict))
    assert not(tmp_path/'local/.validation-receipts/full-review.json').exists()


@pytest.mark.parametrize('route',['opening','source'])
def test_formal_enabled_rc_commands_and_summaries(tmp_path,native_boundary,capsys,route):
    import json,shutil
    from dwg_semantic.pipeline import main,review_job,revise_job,approve_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    from dwg_semantic.workflow_io import WorkflowError
    from test_source_revision_local import observe
    job=rc_case(tmp_path/'source')
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    old=review_job(job,force_full=True);assert old['status']=='ready_for_confirmation'
    operations=[]
    if route=='opening':
        copied=tmp_path/'copied';shutil.copytree(job,copied)
        file=patch_file(job,tmp_path/'patch.json',['object_overrides','s::window','height_mm'],1600)
        for args in (['edit-decisions',str(job),'--patch-json',str(file),'--summary'],
            ['change-impact',str(job),'--summary'],['review',str(job),'--summary']):
            assert main(args)==0;operations.append({'argv':args,'result':json.loads(capsys.readouterr().out)})
        assert operations[1]['result']['reuse_eligibility']['opening_height']['rc_cut_replay']
        destination=job
        full=revise_job(copied,tmp_path/'full',decisions_patch=file,force_full=True)
    else:
        source,current=observe(job,'detach',rekey=True);destination=tmp_path/'local'
        with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
            args=['revise-source',str(job),'--to',str(destination),'--source',str(source),'--summary']
            assert main(args)==0;operations.append({'argv':args,'result':json.loads(capsys.readouterr().out)})
            from dwg_semantic.source_revision import revise_source_job
            full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    result=operations[-1]['result'];assert result['status']==full['status']=='ready_for_confirmation'
    scope=result['change_impact']['source_revision'if route=='source'else'opening_height']
    assert scope['rc_cut_replay']and scope['native_geometry_inheritance']
    assert physical(destination)==physical(tmp_path/'full')
    verify_assembly_recipe(_read(destination/'prepared-building-base.plan.json'),_read(destination/'document.json'),
        _read(destination/'classification.json'),_read(destination/'decisions.json'))
    with pytest.raises(WorkflowError,match='雜湊'):approve_job(destination,confirmation='Synthetic boundary only',expected_review=old['review_sha256'])
    _write(tmp_path/'formal-operations.json',{'native_and_source_observation':'explicit_substitutes_not_native_DWG_SDK',
        'operations':operations,'full_status':full['status']})
