"""G4 synthetic/test-only append fixtures; no real CAD, active SKP or approvals."""
from copy import deepcopy
import ctypes as C
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from dwg_semantic import default_rules_path
from dwg_semantic.material_partition import partition_materials
from dwg_semantic.plan_geometry import shape_of
from dwg_semantic.workflow_io import _read,_write,digest_file,WorkflowError
from dwg_semantic import additive_revision as ar, pipeline as pp
from dwg_semantic.modeling import prepare_model,write_model
from dwg_semantic.native_revision import protected_snapshot,read_protected_base
from dwg_semantic.skp_native import Native,utf
from test_material_partition import fixture


def material_scope(old='z-old',new='a-new'):
    return {'protected_candidate_ids':[old],'added_candidate_ids':[new],
        'relations':[{'protected_candidate_id':old,'added_candidate_id':new,'reason':'synthetic explicit old owner'}]}


def rows(epsilon=40):
    old={'id':'z-old','category':'architectural_wall','source_id':'synthetic','source_entity_ids':['old-source'],
         'source_layers':['OLD'],'source_handles':['O'],'source_provenance':[{'entity_id':'old-source','marker':'original'}],
         'base_z_mm':100,'height_mm':200,'footprint':{'outer':[[0,0],[100,0],[100,100],[0,100]],
         'holes':[[[20,20],[20,40],[40,40],[40,20]]]}}
    new={**deepcopy(old),'id':'a-new','category':'column','source_entity_ids':['new-source'],
         'source_layers':['NEW'],'source_handles':['N'],'source_provenance':[{'entity_id':'new-source'}],
         'footprint':{'outer':[[100-epsilon,0],[150,0],[150,100],[100-epsilon,100]],'holes':[]}}
    return [old,new]


@pytest.mark.parametrize('epsilon',[40,1e-7])
@pytest.mark.parametrize('category',['column','architectural_wall'])
def test_new_higher_priority_earlier_id_never_changes_old_hole_z_or_sources(epsilon,category):
    original=rows(epsilon);original[1]['category']=category
    config={'enabled':True,'priority_categories':['column','architectural_wall'],
        'reason':'synthetic explicit material order','additive_scope':material_scope()}
    result,audit,issues=partition_materials(original,config)
    assert not issues,issues
    assert next(r for r in result if r['id']=='z-old')==original[0]
    new=[r for r in result if r['id']!='z-old']
    assert all(shape_of(r).intersection(shape_of(original[0])).area==0 for r in new)
    assert audit['union_symmetric_difference_mm2']==0
    assert audit['additive_coverage'][0]['source_entity_ids']==['new-source']
    expected=rows(epsilon);expected[1]['category']=category
    assert original==expected


@pytest.mark.parametrize('fault',['relation','overlap_ids','unknown','old_overlap','mixed_z'])
def test_invalid_or_unsupported_material_scope_refuses_without_mutation(fault):
    original=rows();scope=material_scope()
    if fault=='relation':scope['relations']=[]
    elif fault=='overlap_ids':scope['added_candidate_ids'].append('z-old')
    elif fault=='unknown':scope['added_candidate_ids']=['missing']
    elif fault=='old_overlap':scope['protected_candidate_ids'].append('a-new');scope['added_candidate_ids']=[]
    else:original[1]['height_mm']=100
    result,audit,issues=partition_materials(original,{'enabled':True,'priority_categories':['column','architectural_wall'],
        'reason':'synthetic','additive_scope':scope})
    assert result==original and audit is None and issues


def fixture_data(root,reference=False,standard=False):
    doc,cls,cfg=fixture()
    if standard:
        from test_fixed_modeling_standard import fixture as standard_fixture
        column=deepcopy(doc['entities'][1])
        for point in column['vertices']:point['y']+=100
        doc,standardcfg=standard_fixture()
        boundary = next(row for row in doc['entities'] if row['entity_id'] == 'boundary')
        boundary.update(type='LWPOLYLINE', closed=True,
                        vertices=deepcopy(standardcfg['slabs']['systems'][0]['extent']['outer']))
        column['source_file']=next(e['source_file']for e in doc['entities']if e.get('entity_id')=='wall')
        doc['entities'].append(column)
        standardcfg['layer_mapping']['A-COLUMN']=deepcopy(cfg['layer_mapping']['A-COLUMN'])
        standardcfg['material_partition']=deepcopy(cfg['material_partition'])
        cfg=standardcfg
        old=cls['automatic_plan']['wall_materials'][0]
        old.update(source_layer='Walls',source_layers=['Walls'])
        cls['automatic_plan']['columns'][0]['footprint']['outer']=[[p['x'],p['y']]for p in column['vertices']]
    source=root/'SYNTHETIC-ONLY.source';source.write_text('G4 synthetic test data, not CAD',encoding='utf8')
    doc['intake']={'source_path':str(source),'source_sha256':digest_file(source),'units':'mm','input_units':'mm',
                   'scale_to_mm':1,'dependencies':[],'blockers':[],'warnings':[]}
    for e in doc['entities']:
        e['owner_block']='*Model_Space'
        if standard and 'vertices' in e:
            e['vertices']=[p if isinstance(p,dict) else {'x':p[0],'y':p[1],'z':p[2]if len(p)>2 else 0}for p in e['vertices']]
    cfg['source_sha256']=doc['intake']['source_sha256']
    if reference:
        doc['entities'].append({'entity_id':'R01','handle':'R01','type':'LINE','layer':'REF',
            'source_file':'source-a.dwg','owner_block':'*Model_Space','start':[5000,0,0],'end':[5100,0,0]})
        cfg['layer_mapping']['REF']={'category':'reference','reason':'synthetic retained reference edge'}
        cls['automatic_plan']['wall_materials'][0]['footprint']['holes']=[[[200,50],[400,50],[400,150],[200,150]]]
        cfg['layer_mapping']['A-WALL']['base_z_mm']=100
        cfg['layer_mapping']['A-COLUMN']['base_z_mm']=100
    basecfg=deepcopy(cfg);basecfg.pop('material_partition')
    basecfg['layer_mapping']['A-COLUMN']={'category':'exclude','reason':'synthetic baseline unadopted'}
    basecls=deepcopy(cls);basecls['automatic_plan']['columns']=[]
    if standard:
        from dwg_semantic.modeling_standard import enforce_standard_payload
        payload=enforce_standard_payload(doc,pp._draft_payload(doc,basecls,basecfg),basecfg,basecls)
    else:payload=prepare_model(doc,basecls,basecfg)
    assert not payload['blockers'],payload['blockers']
    return doc,cls,cfg,basecls,basecfg,payload


def record_base(root,doc,cls,cfg,payload,native):
    from dwg_semantic.base_selection import source_version
    job=root/'synthetic-base';job.mkdir()
    for name,value in {'document.json':doc,'classification.json':cls,'decisions.json':cfg,'model.plan.json':payload,
        'rules.json':_read(default_rules_path()),'layers.json':[],
        'job.json':{'purpose':'G4 SYNTHETIC TEST ONLY'}}.items():_write(job/name,value)
    review={'schema':'dwg-skp-review-v2','status':'ready_for_confirmation','blockers':[],
        'runtime_sha256':pp._runtime_digest(),'input_hashes':{p.name:digest_file(p)for p in job.glob('*.json')}}
    review['review_sha256']=ar.digest(review);_write(job/'review.json',review)
    _write(job/'approval.json',{'schema':'dwg-skp-approval-v2','confirmation':'SYNTHETIC TEST ONLY; not human authority',
        **{k:review[k]for k in ('runtime_sha256','input_hashes','review_sha256')}})
    _write(job/'delivery_qa.json',{'schema':'dwg-skp-delivery-v2','status':'pass','source_freshness_issues':[],
        'review_sha256':review['review_sha256'],'approval_sha256':digest_file(job/'approval.json'),
        'output':str(native),'output_sha256':digest_file(native),'qa':{'all_pass':True}})
    current=root/'current.json'
    _write(current,{'schema':'dwg-current-bases-v1','bindings':[{'id':'synthetic-base','job':job.name,'state':'current',
        'scheme':'synthetic','intent':'retained','reason':'synthetic explicit adoption',
        'source_version_sha256':source_version(doc['intake']),'review_sha256':review['review_sha256'],
        'approval_sha256':digest_file(job/'approval.json')}]})
    request={'schema':ar.SCHEMA,'current':str(current),'scheme':'synthetic','intent':'retained','confirmed_base':str(native),
        'reason':'SYNTHETIC TEST ONLY append','protected_component_ids':[r['id']for r in [*payload['groups'],*payload.get('references',[])]],
        'material_scope':material_scope('candidate-wall','candidate-column')}
    return job,request


def synthetic_snapshot(payload):
    return {r['id']:{'attributes':{'provenance':json.dumps(r),'id':r['id'],'payload_sha256':ar.digest(payload)}}
            for r in [*payload['groups'],*payload.get('references',[])]}


def bind_scope(monkeypatch,root,*,native=False,reference=False,standard=False):
    doc,cls,cfg,basecls,basecfg,payload=fixture_data(root,reference,standard)
    path=root/'SYNTHETIC-ONLY-base.skp'
    if native:assert write_model(payload,path)['all_pass']
    else:path.write_bytes(b'SYNTHETIC STUB FILE; not native SKP')
    job,request=record_base(root,doc,basecls,basecfg,payload,path)
    from dwg_semantic import route_preflight as rp,native_revision as nr
    route=Mock(return_value={'status':'ready','route':'saved_copy_revise_review'})
    monkeypatch.setattr(rp,'preflight',route)
    if not native:monkeypatch.setattr(nr,'read_protected_base',lambda b,p:synthetic_snapshot(p))
    scope=ar.prepare_scope(job,request,doc)
    cfg['additive_revision']=scope
    return doc,cls,cfg,payload,job,request,route


@pytest.fixture(autouse=True)
def authority(tmp_path,monkeypatch):
    directory = tmp_path / 'authority'
    directory.mkdir()
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(directory))


def test_actual_prepare_model_source_accounting_keeps_old_provenance(monkeypatch,tmp_path):
    doc,cls,cfg,old,job,request,route=bind_scope(monkeypatch,tmp_path)
    new=prepare_model(doc,cls,cfg)
    assert not new['blockers'],new['blockers']
    ar.attach(new,doc,cfg)
    assert next(r for r in new['groups']if r['id']=='candidate-wall')==old['groups'][0]
    assert new['final_source_accounting']['all_accounted']
    assert new['native_base']['path']==request['confirmed_base']
    assert route.call_args.kwargs['scope']=='saved-copy'


@pytest.mark.parametrize('fault',['source','parent_intent','base_bytes','pointer','scope'])
def test_preservation_and_baseline_refuse_real_changes(monkeypatch,tmp_path,fault):
    doc,cls,cfg,old,job,request,_=bind_scope(monkeypatch,tmp_path)
    new=prepare_model(doc,cls,cfg)
    if fault=='source':new['groups'][0]['source_entity_ids'].append('forged')
    elif fault=='parent_intent':new['groups'][0]['component_assembly']={'id':'move-original'}
    elif fault=='base_bytes':Path(request['confirmed_base']).write_bytes(b'changed')
    elif fault=='pointer':_write(Path(request['current']),{'schema':'dwg-current-bases-v1','bindings':[]})
    else:cfg['additive_revision']['protected_component_ids']=[]
    with pytest.raises(WorkflowError):ar.attach(new,doc,cfg)


def test_saved_copy_unsaved_route_rejection_happens_before_native_read(monkeypatch,tmp_path):
    doc,cls,cfg,old,job,request,_=bind_scope(monkeypatch,tmp_path)
    from dwg_semantic import route_preflight as rp,native_revision as nr
    monkeypatch.setattr(rp,'preflight',lambda *a,**k:{'status':'blocked','route':None,'active_model':{'modified':True}})
    read=Mock(side_effect=AssertionError('must not read disk instead of unsaved active model'))
    monkeypatch.setattr(nr,'read_protected_base',read)
    with pytest.raises(WorkflowError,match='saved-copy'):ar.prepare_scope(job,request,doc)
    read.assert_not_called()


def test_malformed_addition_scope_rejected_before_g2_or_native_read(monkeypatch,tmp_path):
    doc,cls,cfg,old,job,request,route=bind_scope(monkeypatch,tmp_path)
    route.reset_mock();request['material_scope']['added_candidate_ids']='candidate-column'
    with pytest.raises(WorkflowError,match='material_scope'):ar.prepare_scope(job,request,doc)
    route.assert_not_called()


@pytest.mark.skipif(os.environ.get('DWG_RUN_NATIVE_TESTS')!='1',reason='G4 isolated SDK opt-in')
def test_synthetic_native_append_save_release_reopen_without_clearing_original(monkeypatch,tmp_path):
    doc,cls,cfg,old,job,request,_=bind_scope(monkeypatch,tmp_path,native=True)
    new=ar.attach(prepare_model(doc,cls,cfg),doc,cfg)
    before=digest_file(request['confirmed_base'])
    calls=[];original=Native.call
    def spy(self,name,*args):
        if name=='SUEntitiesClear':calls.append(name)
        return original(self,name,*args)
    monkeypatch.setattr(Native,'call',spy)
    qa=write_model(new,tmp_path/'SYNTHETIC-ONLY-addition.skp')
    assert qa['all_pass'],[c for c in qa['checks']if not c['pass']]
    assert calls==[]
    assert qa['native_base_preservation']['protected_originals_preserved']
    assert len(qa['groups'])==3
    assert digest_file(request['confirmed_base'])==before
    print(json.dumps({'native_library':qa['native_library'],'native_lifecycle':qa['native_lifecycle'],
        'preservation':qa['native_base_preservation'],'checks':len(qa['checks'])},ensure_ascii=False))


def formal_setup(monkeypatch,tmp_path):
    doc,cls,cfg,old,job,request,_=bind_scope(monkeypatch,tmp_path,standard=True)
    from dwg_semantic import classifier as cl,native_preflight as np,change_impact as ci
    # Source recognition is fixed synthetic input here; real partition,
    # preparation, independent replay and review are not substituted.
    def recognize(c,*args,**kw):
        c['automatic_plan']=deepcopy(cls['automatic_plan'])
        c['automatic_plan'].update(counts={},settings={},stage='synthetic-G4')
        return c
    monkeypatch.setattr(cl,'attach_automatic_plan',recognize)
    monkeypatch.setattr(np,'probe_native_geometry',lambda *a,**k:{'available':False,'status':'synthetic SDK seam','checks':[]})
    monkeypatch.setattr(ci,'native_identity',lambda:{'available':False})
    scopefile=tmp_path/'scope.json';_write(scopefile,request)
    patchfile=tmp_path/'patch.json'
    _write(patchfile,{'schema':'dwg-job-decision-patch-v1','source_sha256':doc['intake']['source_sha256'],
        'expected_decisions_file_sha256':digest_file(job/'decisions.json'),'reason':'SYNTHETIC TEST ONLY new adoption',
        'edits':[{'op':'set','path':['layer_mapping','A-COLUMN'],'value':cfg['layer_mapping']['A-COLUMN']},
                 {'op':'set','path':['material_partition'],'value':cfg['material_partition']}]})
    return job,tmp_path/'synthetic-revision',scopefile,patchfile


def test_formal_revise_prepare_review_and_build_boundary(monkeypatch,tmp_path,capsys):
    job,new,scope,patch=formal_setup(monkeypatch,tmp_path)
    assert pp.main(['revise',str(job),'--to',str(new),'--decisions-patch',str(patch),'--additive-scope-json',str(scope)])==0
    review=_read(new/'review.json');assert review['status']=='ready_for_confirmation',review.get('blockers')
    assert not (new/'approval.json').exists()
    assert _read(new/'model.plan.json')['additive_preservation']['base_job']==str(job.resolve())
    assert pp.main(['prepare-base',str(new),'--output',str(new/'prepared-building-base.plan.json')])==0
    assert (new/'prepared-building-base.plan.json').is_file()
    from dwg_semantic import base_assembly as ba
    replay=Mock(wraps=ba.assemble_building_base);monkeypatch.setattr(ba,'assemble_building_base',replay)
    assert pp.main(['review',str(new),'--force-full'])==0
    assert replay.call_count>=1  # independent-base verification still replays source geometry
    assert _read(new/'review.json')['status']=='ready_for_confirmation'
    # New synthetic approval uses this exact new review, never copies old one.
    assert pp.main(['approve',str(new),'--review-sha256',_read(new/'review.json')['review_sha256'],
                    '--confirmation','SYNTHETIC TEST ONLY, not human authority'])==0
    from dwg_semantic import modeling as md
    def at_writer(payload,destination,*,source_overlay):
        assert set(payload['additive_preservation']['protected_component_ids'])==set(_read(scope)['protected_component_ids'])
        assert len(payload['groups'])==3
        raise RuntimeError('expected synthetic writer boundary')
    writer=Mock(side_effect=at_writer);monkeypatch.setattr(md,'write_model',writer)
    with pytest.raises(RuntimeError,match='expected synthetic writer boundary'):pp.build_job(new)
    writer.assert_called_once()


def test_formal_prepare_and_review_reject_bad_baseline_before_assembly(monkeypatch,tmp_path):
    job,new,scope,patch=formal_setup(monkeypatch,tmp_path)
    assert pp.main(['revise',str(job),'--to',str(new),'--decisions-patch',str(patch),'--additive-scope-json',str(scope)])==0
    cfg=_read(new/'decisions.json');cfg['additive_revision']['native_base']['sha256']='wrong';_write(new/'decisions.json',cfg)
    from dwg_semantic import base_assembly as ba
    engine=Mock(side_effect=AssertionError('must reject before assembly'));monkeypatch.setattr(ba,'assemble_building_base',engine)
    with pytest.raises(WorkflowError,match='基底無效'):ba.prepare_base_job(new,new/'prepared-building-base.plan.json')
    with pytest.raises(WorkflowError,match='基底無效'):pp.review_job(new,force_full=True)
    engine.assert_not_called()


@pytest.mark.skipif(os.environ.get('DWG_RUN_NATIVE_TESTS')!='1',reason='G4 isolated SDK opt-in')
@pytest.mark.parametrize('tamper',[None,'reference_endpoints','source','parent','before_save_source'])
def test_native_holes_z_reference_coordinates_and_source_parent_not_just_bounds(monkeypatch,tmp_path,tamper):
    from dwg_semantic.native_revision import NativeRevision
    doc,cls,cfg,old,job,request,_=bind_scope(monkeypatch,tmp_path,native=True,reference=True)
    payload=ar.attach(prepare_model(doc,cls,cfg),doc,cfg)
    baseline=deepcopy(cfg['additive_revision']['protected_native'])
    refid=old['references'][0]['id'];oldid=old['groups'][0]['id']
    assert old['groups'][0]['holes'] and old['groups'][0]['base_z_mm']==100
    original=NativeRevision.finish
    def inject(self,model):
        if tamper=='before_save_source':
            row=deepcopy(old['groups'][0]);row['source_entity_ids']=['forged-before-save']
            self.api.metadata(self.api.api.SUGroupToEntity(self.old_leaves[oldid]),{'provenance':row})
        original(self,model)
        if tamper=='reference_endpoints':
            entities=self.api.get('SUGroupGetEntities',self.old_leaves[refid])
            self.api.call('SUEntitiesClear',entities)
            self.api.geometry(entities,edges=[([5000,20,0],[5100,20,0])])
        elif tamper=='source':
            row=deepcopy(old['groups'][0]);row['source_entity_ids']=['forged-source-same-geometry']
            self.api.metadata(self.api.api.SUGroupToEntity(self.old_leaves[oldid]),{'provenance':row})
        elif tamper=='parent':
            self.api.call('SUGroupSetName',self.categories[self.old_parents[oldid]],utf('moved-parent-same-bounds'))
        if tamper:
            actual=protected_snapshot(self.api,model)
            if tamper=='reference_endpoints':
                assert actual[refid]['edge_count']==baseline[refid]['edge_count']
                assert actual[refid]['segments']!=baseline[refid]['segments']
            elif tamper=='source':assert actual[oldid]['faces']==baseline[oldid]['faces']
    monkeypatch.setattr(NativeRevision,'finish',inject)
    output=tmp_path/'SYNTHETIC-ONLY-protected.skp'
    if tamper:
        with pytest.raises((RuntimeError,ValueError)):write_model(payload,output)
        assert not output.exists()
        qa=_read(output.with_suffix('.skp.qa.json'))
        if tamper=='before_save_source':
            assert not any(r['stage']=='saved'for r in qa['native_lifecycle'])
        else:assert not qa['native_base_preservation']['protected_originals_preserved']
    else:
        qa=write_model(payload,output)
        assert qa['all_pass'] and qa['native_base_preservation']['protected_originals_preserved']
        assert qa['native_base_preservation']['protected_leaves_retained_without_clear']==sorted([oldid,refid])
        _write(tmp_path/'SYNTHETIC-fixture.json',{'scope':cfg['additive_revision'],'payload':payload,'output':str(output)})


@pytest.mark.skipif(os.environ.get('DWG_RUN_NATIVE_TESTS')!='1',reason='G4 isolated SDK opt-in')
def test_native_protection_refuses_nested_leaf_before_writing_a_revision(monkeypatch,tmp_path):
    from dwg_semantic.native_revision import group_index
    doc,cls,cfg,old,job,request,_=bind_scope(monkeypatch,tmp_path,native=True)
    with Native() as api:
        model=api.create('SUModelCreateFromFile',utf(request['confirmed_base']))
        try:
            _,_,leaves,_=group_index(api,model)
            api.group(api.get('SUGroupGetEntities',leaves['candidate-wall']),'unsupported nested source leaf')
            with pytest.raises(ValueError,match='nested source leaves'):protected_snapshot(api,model)
        finally:api.call('SUModelRelease',C.byref(model))
