"""Fixed fresh-observation boundary; recognition and geometry are real."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file
from dwg_semantic.pipeline import review_job
from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
from dwg_semantic.source_revision import revise_source_job
from test_opening_height_local import fixture,physical
from test_change_impact import native_boundary


def baseline(root,case,prepared,*,coupled=False,far_opening=False):
    from test_automatic_plan_recognition import rect
    from dwg_semantic.classifier import classify_document
    job,_=fixture(root,automatic=case=='new_contact')
    document=_read(job/'document.json')
    if far_opening:
        far=rect('s::far-opening','OPENINGS',12500,-50,13200,250);far['source_file']=document['intake']['source_path']
        document['entities'].append(far);_write(job/'document.json',document)
        _write(job/'classification.json',classify_document(document,_read(job/'rules.json')))
    if case=='new_contact':
        neighbor=rect('s::neighbor','A-WALL',4400,200,4600,1600)
        neighbor.update(source_file=document['intake']['dependencies'][0]['path'],handle='left',source_handle='left',instance_path='xref-building/N')
        opening=rect('s::north-door','OPENINGS',4350,900,4650,1200)
        opening['source_file']=neighbor['source_file'];opening['instance_path']='xref-building/N'
        document['entities'] += [neighbor,opening]
        _write(job/'document.json',document)
        _write(job/'classification.json',classify_document(document,_read(job/'rules.json')))
    if coupled:
        dec=_read(job/'decisions.json')
        document['entities']=[r for r in document['entities']if r.get('type')not in {'INSERT','BLOCK_REFERENCE'}and r['entity_id']!='s::north-door']
        document['resolved_instances']=[]
        dec['object_overrides']={}
        dec['recognition']={'source_sha256':document['intake']['source_sha256'],'settings':{'coupled_wall_network_mode':'coupled'},
            'source_network':{'wall_layers':['A-WALL'],'door_layers':[],'column_layers':[],'window_layers':[]}}
        _write(job/'document.json',document)
        _write(job/'decisions.json',dec)
        _write(job/'classification.json',classify_document(document,_read(job/'rules.json'),recognition_decisions=dec['recognition']))
    from dwg_semantic.source_profiles import freeze_job_rules
    rules=_read(job/'rules.json');(job/'rules.json').unlink()
    _,pin=freeze_job_rules(job,rules,None,mode='unprofiled',source_sha256=document['intake']['source_sha256'])
    info=_read(job/'job.json');info.update(rules_binding=pin,rules_binding_required=True);_write(job/'job.json',info)
    if prepared:
        result=prepare_base_job(job,job/'prepared-building-base.plan.json')
        assert result['status']=='ready_for_review',result
    review=review_job(job,force_full=True)
    assert review['status']=='ready_for_confirmation',review['blockers']
    return job


def observe(job,case,*,rekey=False):
    document=deepcopy(_read(job/'document.json'))
    target='s::left'if case=='detach'else's::right'
    row=next(r for r in document['entities']if r['entity_id']==target)
    for p in row['vertices']:
        if case=='detach'and p['x']==2500:p['x']=2200
        if case=='new_contact'and p['x']==3500:p['x']=4500
    source=Path(document['intake']['source_path'])
    source.write_bytes(('Current synthetic CAD observation '+case+str(row['vertices'])).encode())
    document['intake']['source_sha256']=digest_file(source)
    if rekey:
        for row in [*document['entities'],*document.get('resolved_instances',[])]:
            row['entity_id']=digest_file(row['source_file'])[:16]+':'+str(row.get('instance_path',''))+':'+str(row.get('handle')or row['entity_id'])
    return source,document


@pytest.mark.parametrize('case,prepared,rekey',[('detach',False,False),('new_contact',False,False),
    ('detach',True,False),('new_contact',True,False),('detach',False,True),('new_contact',True,True),('detach',True,True)])
def test_fresh_source_junction_revises_only_old_and_new_domain(tmp_path,native_boundary,case,prepared,rekey):
    job=baseline(tmp_path/'source',case,prepared,far_opening=rekey and case=='detach')
    before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    source,current=observe(job,case,rekey=rekey)
    far_source=next(r['entity_id']for r in current['entities']if r.get('handle')=='far')
    from dwg_semantic.plan_recognition import recognize_plan
    def scoped(document,*args,**kwargs):
        assert far_source not in {r['entity_id']for r in document['entities']},'Full recognition ran before local filtering'
        return recognize_plan(document,*args,**kwargs)
    def extract(*args,**kwargs):return deepcopy(current)
    with (patch('dwg_semantic.intake.extract_document',side_effect=extract),
          patch('dwg_semantic.plan_recognition.recognize_plan',side_effect=scoped),
          patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Full prepare before local')),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=AssertionError('Unchanged slab regenerated'))):
        local=revise_source_job(job,tmp_path/'local',source)
    assert local['change_impact']['mode']=='local_source_junction',local
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    with patch('dwg_semantic.intake.extract_document',side_effect=extract):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert full['status']==local['status'],full['blockers']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    report=_read(tmp_path/'local/change-impact.json')
    far={g['id']for g in _read(job/'model.plan.json')['groups']if 's::far'in g.get('source_entity_ids',[])}|{'s::far'}
    assert not any(r['id']in far for r in report['component_calculations']if r['stage']!='source_extent_read')
    scope=local['change_impact']['source_revision']
    mapped={r['old']:r['new']for r in scope['source_identity_map']}
    assert not any(r['id']in {mapped.get(k,k)for k in far}|{far_source}for r in report['component_calculations']if r['stage']!='source_extent_read')
    assert scope['source_delta']['modified']==[mapped.get('s::left'if case=='detach'else's::right','s::left'if case=='detach'else's::right')]
    assert not scope['source_delta']['added']and not scope['source_delta']['deleted']
    if case=='new_contact':assert mapped.get('s::neighbor','s::neighbor')in scope['scope_source_ids']and mapped.get('s::north-door','s::north-door')in scope['scope_source_ids']
    assert not(tmp_path/'local/approval.json').exists()
    if prepared:
        assert scope['independent_source_replay_performed']
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,
            _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))


@pytest.mark.parametrize('kind',['added','deleted'])
@pytest.mark.parametrize('prepared',[False,True])
def test_added_and_deleted_source_members_remove_old_geometry(tmp_path,native_boundary,kind,prepared):
    from test_automatic_plan_recognition import rect
    job=baseline(tmp_path/'source','detach',prepared)
    current=_read(job/'document.json');source=Path(current['intake']['source_path'])
    if kind=='deleted':current['entities']=[r for r in current['entities']if r['entity_id']!='s::right']
    else:
        row=rect('s::added-wall','A-WALL',2100,200,2300,1300);row['source_file']=str(source)
        current['entities'].append(row)
    source.write_bytes(('Fresh synthetic '+kind).encode());current['intake']['source_sha256']=digest_file(source)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        local=revise_source_job(job,tmp_path/'local',source)
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert local['status']==full['status']
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    assert local['change_impact']['mode']=='local_source_junction'
    scope=local['change_impact']['source_revision']
    assert scope['source_delta'][kind]==['s::right'if kind=='deleted'else's::added-wall']
    if kind=='deleted':assert all('s::right'not in g.get('source_entity_ids',[])for g in _read(tmp_path/'local/model.plan.json')['groups'])


@pytest.mark.parametrize('problem',['model_tamper','missing_receipt','rules','precision'])
def test_historical_json_flags_do_not_authorize_source_reuse(tmp_path,native_boundary,problem):
    from dwg_semantic.workflow_io import WorkflowError
    job=baseline(tmp_path/'source','detach',True)
    source,current=observe(job,'detach')
    if problem=='model_tamper':
        value=_read(job/'model.plan.json');value['groups'][0]['height_mm']=9999;value.update(validated=True,trusted=True);_write(job/'model.plan.json',value)
    elif problem=='missing_receipt':
        (job/'.validation-receipts/full-review.json').unlink()
        value=_read(job/'review.json');value.update(validated=True,trusted=True,approved=True);_write(job/'review.json',value)
    elif problem=='rules':
        rules=_read(job/'rules.json');rules['geometry']['max_curve_error_mm']=2;_write(job/'rules.json',rules)
    else:
        dec=_read(job/'decisions.json');dec['recognition']={'source_sha256':dec['source_sha256'],'settings':{'precision_mm':.1}};_write(job/'decisions.json',dec)
    with patch('dwg_semantic.intake.extract_document',side_effect=AssertionError('Untrusted history reached current extraction')),pytest.raises(WorkflowError,match='認證'):
        revise_source_job(job,tmp_path/'rejected',source)


def test_current_source_unit_change_has_named_full_fallback_and_notes_stay_guarded(tmp_path,native_boundary):
    from dwg_semantic.change_impact import assess_reuse
    job=baseline(tmp_path/'source','detach',True)
    source,current=observe(job,'detach');current['intake'].update(input_units='cm',scale_to_mm=10)
    assessment,_=assess_reuse(job,allow_explanations=True)
    assert not assessment['eligible']and'source_or_reference_drift_requires_reextraction'in assessment['reasons']
    with patch('dwg_semantic.intake.extract_document',return_value=current),patch('dwg_semantic.source_revision.calculate',side_effect=AssertionError('Unit drift reached local source engine')):
        result=revise_source_job(job,tmp_path/'fallback',source)
    assert result['change_impact']['mode']=='full_review_fallback'
    assert 'source_unit_scale_or_path_changed:input_units'in result['change_impact']['reasons']


@pytest.mark.parametrize('when',['after_calculation','after_document_write','after_base_write'])
def test_new_source_and_own_publications_cannot_drift_into_a_receipt(tmp_path,native_boundary,monkeypatch,when):
    from dwg_semantic import source_revision,presentation_review
    from dwg_semantic.workflow_io import WorkflowError
    job=baseline(tmp_path/'source','detach',True)
    source,current=observe(job,'detach');destination=tmp_path/'local'
    if when=='after_calculation':
        original=source_revision.calculate
        def drift(*args,**kwargs):
            result=original(*args,**kwargs);source.write_bytes(b'Concurrent actual CAD change');return result
        monkeypatch.setattr(source_revision,'calculate',drift)
    elif when=='after_document_write':
        from dwg_semantic import publication
        original=publication.atomic_bytes
        def drift(path,value,**options):
            original(path,value,**options)
            if path==destination/'document.json':
                external=_read(path);external['entities'][0]['vertices'][0]['x']=4444;_write(path,external)
        monkeypatch.setattr(publication,'atomic_bytes',drift)
    else:
        from dwg_semantic import publication
        original=publication.atomic_bytes
        def drift(path,value,**options):
            original(path,value,**options)
            if path==destination/'prepared-building-base.plan.json':
                external=_read(path);external['groups'][0]['height_mm']=4444;_write(path,external)
        monkeypatch.setattr(publication,'atomic_bytes',drift)
    with patch('dwg_semantic.intake.extract_document',return_value=current),patch.object(presentation_review,'certify_review')as certify,pytest.raises(WorkflowError,match='已改變'):
        revise_source_job(job,destination,source)
    assert not certify.called and not(destination/'.validation-receipts/full-review.json').exists()
    if when=='after_document_write':assert _read(destination/'document.json')['entities'][0]['vertices'][0]['x']==4444
    if when=='after_base_write':assert _read(destination/'prepared-building-base.plan.json')['groups'][0]['height_mm']==4444


def test_source_revision_keeps_actual_independent_prepared_rebuild(tmp_path,native_boundary,monkeypatch):
    from dwg_semantic import base_assembly,presentation_review
    from dwg_semantic.workflow_io import WorkflowError
    job=baseline(tmp_path/'source','new_contact',True);source,current=observe(job,'new_contact')
    original=base_assembly.assemble_building_base;calls=[]
    def disagree(*args,**kwargs):
        assert kwargs.get('_scope');calls.append(kwargs['_scope'])
        base,effective=original(*args,**kwargs)
        if len(calls)==2:base['groups'][0]['height_mm']+=1
        return base,effective
    monkeypatch.setattr(base_assembly,'assemble_building_base',disagree)
    with patch('dwg_semantic.intake.extract_document',return_value=current),patch.object(presentation_review,'certify_review')as certify,pytest.raises(WorkflowError,match='獨立來源組裝不同'):
        revise_source_job(job,tmp_path/'local',source)
    assert len(calls)==2 and not certify.called


def test_formal_current_source_revision_parser_and_later_full_recipe(tmp_path,native_boundary,capsys):
    import json
    from dwg_semantic.pipeline import main,approve_job
    from dwg_semantic.workflow_io import WorkflowError
    job=baseline(tmp_path/'source','new_contact',True);old_review=_read(job/'review.json')['review_sha256']
    source,current=observe(job,'new_contact')
    destination=tmp_path/'local'
    argv=['revise-source',str(job),'--to',str(destination),'--source',str(source),'--summary']
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        assert main(argv)==0
    result=json.loads(capsys.readouterr().out)
    assert result['change_impact']['mode']=='local_source_junction'
    assert _read(destination/'review.json')['source_sha256']==current['intake']['source_sha256']
    with pytest.raises(WorkflowError,match='雜湊'):approve_job(destination,confirmation='Synthetic only',expected_review=old_review)
    before=physical(destination)
    repeated=review_job(destination,force_full=True)
    assert repeated['status']=='ready_for_confirmation',repeated['blockers']
    assert physical(destination)==before
    assert main(['change-impact-matrix'])==0
    matrix=json.loads(capsys.readouterr().out)
    assert 'source_junction'in matrix['implemented_local_paths']
    _write(tmp_path/'formal-operations.json',{'native_boundary':'substitute_not_native_SDK_or_live','argv':argv,'result':result,'matrix':matrix,'later_force_full':repeated})


def test_coupled_network_source_junction_keeps_far_domain_unrecognized(tmp_path,native_boundary):
    job=baseline(tmp_path/'source','new_contact',True,coupled=True)
    assert _read(job/'classification.json')['automatic_plan']['stage']=='source_bound_coupled_network_reconstruction'
    source,current=observe(job,'new_contact')
    with patch('dwg_semantic.intake.extract_document',return_value=current):
        local=revise_source_job(job,tmp_path/'local',source)
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation',(local['blockers'],full['blockers'])
    assert local['change_impact']['mode']=='local_source_junction'
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    report=_read(tmp_path/'local/change-impact.json')
    assert not any(r['stage']=='source_recognition'and r['id']=='s::far'for r in report['component_calculations'])
    verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,
        _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))
    assert review_job(tmp_path/'local',force_full=True)['status']=='ready_for_confirmation'


def test_ambiguous_hash_aliases_never_merge_sources_by_handle():
    from dwg_semantic.source_revision import identity_map,LocalUnavailable
    def row(file,key,hash):return {'entity_id':key,'source_file':file,'source_id':hash,'handle':'same-handle','owner_block':'*Model_Space'}
    old={'entities':[row('a.dwg','a','shared-hash'),row('b.dwg','b','shared-hash')]}
    new={'entities':[row('a.dwg','new-a','first-current-hash'),row('b.dwg','new-b','second-current-hash')]}
    with pytest.raises(LocalUnavailable,match='ambiguous_source_hash'):identity_map(old,new,{})


def test_id_rebinding_keeps_cad_anchors_and_rewrites_all_component_segments_once():
    from dwg_semantic.source_revision import replace_ids
    mapping={'a':'next::a','opening':'next::opening'}
    row={'entity_id':'a','handle':'a','source_handles':['a'],'instance_path':'a','source_layer':'a',
         'id':'a/opening/side/0','name':'a side 1','opening_ids':['opening'],'source_entity_ids':['a'],
         'tag':'a','category':'opening','notes':'a side 1','reason':'a is the original handle'}
    actual=replace_ids(row,mapping)
    assert actual=={**row,'entity_id':'next::a','id':'next::a/next::opening/side/0','name':'next::a side 1',
                    'opening_ids':['next::opening'],'source_entity_ids':['next::a']}
