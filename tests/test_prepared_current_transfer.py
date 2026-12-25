"""Current selected recognition provenance, distinct from final/native history."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file
from dwg_semantic.review_cache import fingerprint
from dwg_semantic.classifier import classify_document
from dwg_semantic.base_assembly import prepare_base_job
from dwg_semantic.pipeline import review_job
from dwg_semantic.source_revision import revise_source_job
from test_prepared_publication_evidence import assert_current_base_evidence,records


@pytest.fixture
def native_history(tmp_path,monkeypatch):
    directory = tmp_path / 'authority'
    directory.mkdir()
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(directory))
    calls=[]
    def probe(payload,cache):
        calls.append([g['id']for g in payload['groups']])
        return {'schema':'dwg-native-preflight-v1','available':False,'status':'explicit_L3_native_substitute',
            'checks':[{'component_id':g['id'],'geometry_sha256':fingerprint(g),'pass':True,
                'test_boundary_observation':len(calls)}for g in payload['groups']]}
    monkeypatch.setattr('dwg_semantic.native_preflight.probe_native_geometry',probe)
    monkeypatch.setattr('dwg_semantic.change_impact.native_identity',lambda:{'available':False,'test_native_history_substitute':True})
    return calls


def automatic_job(root,case,*,review=True):
    from test_opening_height_local import fixture
    from test_automatic_plan_recognition import rect
    job,_=fixture(root);doc=_read(job/'document.json');dec=_read(job/'decisions.json')
    source=doc['intake']['source_path']
    for row in doc['entities']:
        row['source_file']=source
        if row['entity_id']=='s::window':
            for p in row['vertices']:p['x']+=1300
        if case=='merge'and row['entity_id']=='s::left':
            for p in row['vertices']:
                if p['x']==2500:p['x']=2200
        if row['entity_id']in {'s::door','s::window'}:
            row['layer']='A-DOOR-PLAN'if row['entity_id']=='s::door'else'A-WINDOW-PLAN'
    dec['use_automatic_plan_recognition']=True
    dec['layer_mapping'].update({name:deepcopy(dec['layer_mapping']['OPENINGS'])for name in ('A-DOOR-PLAN','A-WINDOW-PLAN')})
    if case=='empty':
        dec['layer_mapping']['A-WINDOW-PLAN'].update(base_z_mm=900,height_mm=1300)
        dec['object_overrides'].pop('s::window',None)
        pad=rect('s::pad','DETAIL-PAD',10000,1200,10400,1600);pad['source_file']=source;doc['entities'].append(pad)
        dec['layer_mapping']['DETAIL-PAD']={'category':'column','base_z_mm':0,'height_mm':3200,'footprint_confirmed':True}
        dec['object_overrides']['s::far']={'category':'reference','reason':'Independent source remains reference'}
    classification = classify_document(doc, _read(job/'rules.json'))
    if case == 'empty':
        candidate = next(row for row in classification['automatic_plan']['wall_materials']
                         if row['source_entity_ids'] == ['s::far'])
        dec['object_overrides'][candidate['id']] = {
            'category': 'reference', 'reason': 'Exact independent candidate remains reference',
        }
    _write(job/'document.json',doc);_write(job/'decisions.json',dec)
    _write(job/'classification.json',classification)
    if not review:return job
    result=prepare_base_job(job,job/'prepared-building-base.plan.json');assert result['status']=='ready_for_review',result
    result=review_job(job,force_full=True);assert result['status']=='ready_for_confirmation',result['blockers']
    return job


def assert_selected_transfer(job):
    model=assert_current_base_evidence(job)
    base=_read(job/'prepared-building-base.plan.json');cls=_read(job/'classification.json');doc=_read(job/'document.json')
    transfer=model['automatic_recognition_transfer']
    facts={'final':transfer,'checked_base':base['automatic_recognition_transfer'],
        'current_material_links':sorted({g['automatic_recognition_id']for g in model['groups']if g.get('automatic_recognition_id')})}
    _write(job.parent/(job.name+'-transfer-facts.json'),facts)
    assert transfer==base['automatic_recognition_transfer']
    # Pre-fit base records retain consumed materials even if later RC removes
    # them. Use those actual records, never all classification candidates.
    materials=[g for g in base['groups']if g.get('automatic_recognition_id')]
    candidate_openings={r['id']for r in cls['automatic_plan']['door_assemblies']}
    openings=[r for r in base['opening_audit']if r['id']in candidate_openings]
    assert set(transfer['material_candidate_ids'])=={g['automatic_recognition_id']for g in materials}
    assert set(transfer['opening_candidate_ids'])=={r['id']for r in openings}
    consumed={s for row in materials for s in row['source_entity_ids']if s not in row.get('reference_source_entity_ids',[])}
    consumed.update(s for row in base['opening_height_recipe']['openings']if row['id']in {r['id']for r in openings}
                    for s in row['source_entity_ids'])
    assert set(transfer['source_entity_ids'])==consumed
    candidates={r['id']for r in cls['automatic_plan']['wall_materials']+cls['automatic_plan']['columns']}
    assert set(transfer['material_candidate_ids'])<=candidates
    known={r['entity_id']for r in doc['entities']}
    assert consumed<=known
    # These three examples have no fully removed automatic material.
    assert set(facts['current_material_links'])==set(transfer['material_candidate_ids'])
    for key in ('document_digest','classification_digest'):
        assert model[key]==base[key]
    from dwg_semantic.component_index import initial_seed
    assert {k:v for k,v in model['initial_component_index'].items()if k!='decision_context_sha256'}==initial_seed(doc,model)
    assert model['initial_component_index']['decision_context_sha256']==fingerprint(model['decision_context'])
    assert model['decisions_digest']==model['decision_context']['decisions_sha256']==fingerprint(_read(job/'decisions.json'))
    return model


@pytest.mark.parametrize('case',['split','merge','delete','empty'])
def test_current_transfer_follows_selected_split_merge_delete_and_empty_candidates(tmp_path,native_history,case):
    job=automatic_job(tmp_path/'source',case)
    parent={p.relative_to(job).as_posix():p.read_bytes()for p in job.rglob('*')if p.is_file()}
    old=_read(job/'model.plan.json');current=_read(job/'document.json')
    if case in {'delete','empty'}:
        removed={'s::left','s::door'}if case=='delete'else{'s::left','s::right','s::door','s::window'}
        current['entities']=[r for r in current['entities']if r['entity_id']not in removed]
    else:
        for p in next(r for r in current['entities']if r['entity_id']=='s::left')['vertices']:
            if p['x']==(2500 if case=='split'else 2200):p['x']=2200 if case=='split'else 2500
    source=Path(current['intake']['source_path']);source.write_bytes(('Fresh generic transfer '+case).encode())
    current['intake']['source_sha256']=digest_file(source)
    from dwg_semantic.base_assembly import assemble_building_base
    from dwg_semantic.plan_recognition import recognize_plan
    def scoped(*args,**kwargs):
        assert kwargs.get('_scope')and 's::far'not in kwargs['_scope']['material_source_ids']
        return assemble_building_base(*args,**kwargs)
    def local_plan(document,*args,**kwargs):
        assert 's::far'not in {r['entity_id']for r in document['entities']}
        return recognize_plan(document,*args,**kwargs)
    with (patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),
          patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Whole prepare before local')),
          patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=scoped),
          patch('dwg_semantic.plan_recognition.recognize_plan',side_effect=local_plan),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=AssertionError('Unchanged slabs regenerated'))):
        local=revise_source_job(job,tmp_path/'local',source)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=='local_source_junction'
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert full['status']=='ready_for_confirmation',full['blockers']
    assert parent=={p.relative_to(job).as_posix():p.read_bytes()for p in job.rglob('*')if p.is_file()}
    a=assert_selected_transfer(tmp_path/'local');b=assert_selected_transfer(tmp_path/'full')
    for name in ('classification.json','recognition.json','decisions.json'):
        assert records(_read(tmp_path/'local'/name))==records(_read(tmp_path/'full'/name))
    for key in sorted(a.keys()|b.keys()):
        if key in {'groups','opening_audit','source_manifest','tag_mapping','blockers','counts','automatic_recognition_transfer'}or any(x in key for x in ('audit','accounting','recipe')):
            assert records(a.get(key))==records(b.get(key)),key
    new=set(a['automatic_recognition_transfer']['material_candidate_ids']);prior=set(old['automatic_recognition_transfer']['material_candidate_ids'])
    assert prior-new
    if case in {'split','merge','delete'}:assert new-prior
    if case=='empty':assert a['automatic_recognition_transfer']=={'material_candidate_ids':[],'opening_candidate_ids':[],'source_entity_ids':[]}
    scope=_read(tmp_path/'local/change-impact.json')['source_revision']
    history=scope['native_geometry_inheritance'];assert history['historical_checks_preserved_without_relabelling']
    previous={r['component_id']:r for r in old['native_preflight']['checks']}
    checks={r['component_id']:r for r in a['native_preflight']['checks']}
    for identity in history['component_ids']:assert checks[identity]==previous[identity]
    assert set(scope['native_preflight_component_ids']).isdisjoint(history['component_ids'])
    _write(tmp_path/'comparison.json',{'case':case,'current_transfer':a['automatic_recognition_transfer'],
        'parent_files_unchanged':len(parent),'native_substitute_inputs':native_history,
        'local':_read(tmp_path/'local/change-impact.json'),'full':_read(tmp_path/'full/change-impact.json')})
