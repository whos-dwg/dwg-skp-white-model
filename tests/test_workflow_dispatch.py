"""General workflow reductions preserve source/geometry/approval boundaries."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file,WorkflowError
from dwg_semantic.job_context import load_job_context
from dwg_semantic.base_assembly import prepare_base_job
from dwg_semantic.pipeline import review_job,approve_job
from dwg_semantic.presentation_review import review_presentation
from dwg_semantic.source_review import source_report,edit_decisions
from test_shared_job_workflow import fixture


@pytest.fixture
def authority(tmp_path,monkeypatch):
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR',str(tmp_path/'local-authority-outside-job'))


def reviewed(tmp_path):
    job,*_=fixture(tmp_path)
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    r=review_job(job)
    assert r['status']=='ready_for_confirmation',r['blockers']
    return job,r


@pytest.mark.parametrize('angle,offset,layer',[(0,(0,0),'甲'),(39,(1e7,-2e7),'other'),(-117,(-2600,8790),'Ω')])
def test_diagnostic_source_report_is_readonly_and_not_a_trusted_base(tmp_path,angle,offset,layer):
    job,doc,dec,polygon=fixture(tmp_path,angle=angle,offset=offset,layer=layer)
    before={f.name:f.read_bytes()for f in job.iterdir()if f.is_file()}
    result=source_report(job,tmp_path/'evidence',diagnostic_base=True)
    assert result['diagnostic_base_computed'] and not result['trusted_base_written']
    assert result['source_count']==1
    diagnostic=_read(tmp_path/'evidence/diagnostic-base.plan.json')
    from dwg_semantic.plan_geometry import shape_of
    assert shape_of(diagnostic['groups'][0]).symmetric_difference(polygon).area<.01
    assert before=={f.name:f.read_bytes()for f in job.iterdir()if f.is_file()}
    assert not(job/'prepared-building-base.plan.json').exists()
    assert not(job/'approval.json').exists()


def test_unknown_source_filter_does_not_create_evidence(tmp_path):
    job,*_=fixture(tmp_path)
    with pytest.raises(WorkflowError,match='ID 不存在'):
        source_report(job,tmp_path/'evidence',source_ids=['foreign'])
    assert not(tmp_path/'evidence').exists()


@pytest.mark.parametrize('issue',['missing height',{'code':'scope_required','source_entity_ids':['material:a']},17,None])
def test_source_report_exposes_existing_review_issues_as_typed_records(tmp_path,issue):
    from dwg_semantic.recognition.mixed_roles import CODE

    job,*_=fixture(tmp_path)
    blockers = [{'code': CODE, 'source_entity_ids': ['retired-edge']}, issue]
    _write(job/'review.json',{'status':'blocked','blockers':blockers})
    result=source_report(job,tmp_path/'evidence')
    issues=_read(tmp_path/'evidence/issues.json')
    records=issues['issue_records']
    assert result['status']=='needs_decisions'
    assert records and isinstance(records[0],dict)and isinstance(records[0]['code'],str)
    assert issues['raw_issues'][0] == issue
    assert issues['issue_origins'][0]['evidence']['pointer'] == '/blockers/1'
    assert _read(job/'review.json')['blockers']==blockers
    from dwg_semantic.command_summary import summarize
    assert summarize(result)['issue_groups'][0]['count']==1


def test_structured_edit_preserves_hash_and_approval_boundaries(tmp_path):
    job,doc,dec,_=fixture(tmp_path)
    p={'schema':'dwg-job-decision-patch-v1','source_sha256':doc['intake']['source_sha256'],
       'expected_decisions_file_sha256':digest_file(job/'decisions.json'),
       'reason':'Observed semantic interpretation','edits':[{'op':'set','path':['notes'],'value':'new explanation'}]}
    file=tmp_path/'patch.json';_write(file,p)
    assert edit_decisions(job,file)['status']=='draft_edited_review_required'
    assert _read(job/'decisions.json')['notes']=='new explanation'
    with pytest.raises(WorkflowError):edit_decisions(job,file)
    p['expected_decisions_file_sha256']=digest_file(job/'decisions.json')
    p['edits'][0]['path']=['prepared_base_height_rules'];_write(file,p)
    with pytest.raises(WorkflowError,match='衍生'):edit_decisions(job,file)


def test_snapshot_parses_document_only_once_across_rule_validation(tmp_path):
    job,*_=fixture(tmp_path)
    from dwg_semantic.source_profiles import freeze_job_rules
    # Bound rules require reading the same document as the job context.
    doc=_read(job/'document.json');rules=_read(job/'rules.json')
    (job/'rules.json').unlink()
    _,pin=freeze_job_rules(job,rules,None,mode='unprofiled',source_sha256=doc['intake']['source_sha256'])
    _write(job/'job.json',{'rules_binding':pin})
    original=Path.read_bytes;reads=[]
    def counted(path):
        if path==job/'document.json':reads.append(path)
        return original(path)
    with patch.object(Path,'read_bytes',counted):context=load_job_context(job)
    assert context['document']==doc and len(reads)==1


def test_unchanged_output_is_not_written_again(tmp_path):
    file=tmp_path/'result.json';_write(file,{'value':17})
    before=file.stat().st_mtime_ns
    with patch.object(Path,'write_bytes',side_effect=AssertionError('unchanged output was rewritten')):
        _write(file,{'value':17})
    assert file.stat().st_mtime_ns==before


def test_presentation_rebinding_does_not_run_geometry_and_needs_new_approval(tmp_path,authority):
    job,previous=reviewed(tmp_path)
    physical=digest_file(job/'model.plan.json')
    _write(job/'presentation-files.json',{'files':['new-preview.html']})
    (job/'new-preview.html').write_text('<p>Reviewed display</p>',encoding='utf-8')
    with (patch('dwg_semantic.classifier.attach_automatic_plan',side_effect=AssertionError('recognition')),
         patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=AssertionError('replay')),
         patch('dwg_semantic.native_preflight.probe_native_geometry',side_effect=AssertionError('SDK'))):
        result=review_presentation(job)
    assert result['review_sha256']!=previous['review_sha256']
    assert digest_file(job/'model.plan.json')==physical
    assert not(job/'approval.json').exists()
    with pytest.raises(WorkflowError,match='雜湊'):
        approve_job(job,confirmation='SYNTHETIC ONLY',expected_review=previous['review_sha256'])


@pytest.mark.parametrize('name',['document.json','classification.json','decisions.json','rules.json',
    'model.plan.json','prepared-building-base.plan.json'])
def test_presentation_rejects_any_physical_input_drift(tmp_path,authority,name):
    job,_=reviewed(tmp_path)
    value=_read(job/name);value['unreviewed_change']=1;_write(job/name,value)
    with pytest.raises(WorkflowError,match='完整 review'):
        review_presentation(job)


def test_unsigned_or_forged_review_cannot_enable_lightweight_route(tmp_path,authority):
    job,r=reviewed(tmp_path)
    receipt=job/'.validation-receipts/full-review.json'
    record=_read(receipt);record['mac']='0'*64;_write(receipt,record)
    with pytest.raises(WorkflowError,match='完整審查'):review_presentation(job)


def test_presentation_cannot_change_structured_source_evidence(tmp_path,authority):
    job,_=reviewed(tmp_path)
    _write(job/'new-source-evidence.json',{'source_role':'unreviewed'})
    _write(job/'presentation-files.json',{'files':['new-source-evidence.json']})
    with pytest.raises(WorkflowError,match='結構化證據'):review_presentation(job)


def test_verified_base_reuse_and_tamper_rejection(tmp_path,authority):
    job,_=reviewed(tmp_path)
    # A second full review still validates the composed model, but does not
    # recompute an exactly unchanged independently checked building recipe.
    with patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=AssertionError('redundant replay')):
        assert review_job(job)['status']=='ready_for_confirmation'
    base=_read(job/'prepared-building-base.plan.json');base['groups'][0]['height_mm']+=1
    _write(job/'prepared-building-base.plan.json',base)
    with pytest.raises(WorkflowError,match='獨立組裝'):review_job(job)


def test_stair_explanation_is_distinct_from_cut_identity():
    from dwg_semantic.modeling_standard import seed_standard,apply_standard_decisions
    from test_slab_modeling import system,footprint
    stair={'id':'stairs','source_entity_ids':['source-room'],
        'footprint':footprint(100,100,1200,900)}
    dec=seed_standard({'slabs':{'enabled':True,'systems':[system(id='s')],
        'stair_opening_bindings':{'stairs':{'applies_to_system_ids':['s'],'reason':'Original source scope'}}}})
    cla={'automatic_plan':{'slab_openings':{'staircase_openings':[stair]}}}
    assert apply_standard_decisions(dec,cla)==[]
    boundary=deepcopy(dec['slabs']['systems'][0]['openings'][0]['footprint'])
    dec['slabs']['stair_opening_bindings']['stairs']['reason']='Reworded explanation; identical physical scope'
    assert apply_standard_decisions(dec,cla)==[]
    assert dec['slabs']['systems'][0]['openings'][0]['footprint']==boundary
    cla['automatic_plan']['slab_openings']['staircase_openings'][0]['footprint']['outer'][0][0]+=1
    assert any(x['code']=='fixed_stair_opening_changed'for x in apply_standard_decisions(dec,cla))


# Mixed-candidate source-report contract: no geometry recognition or native app.
def _source_report_inputs(job):
    return {p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}


def _source_report_keys(rows):
    return [(row.get('id'),row.get('system_id'),row.get('loop_index'))for row in rows]


@pytest.mark.parametrize('variant',[None,'unknown','missing','missing-layer','conflict','partial-unknown'])
def test_source_report_unfiltered_preserves_native_mixed_rows(tmp_path,variant):
    from test_shared_job_workflow import source_report_fixture
    job,automatic=source_report_fixture(tmp_path,unresolved=variant)
    before=_source_report_inputs(job)
    source_report(job,tmp_path/'evidence')
    rows=_read(tmp_path/'evidence/candidates.json')['candidates']
    expected=([{'kind':'wall_materials',**row}for row in automatic['wall_materials']]+
              [{'kind':'columns',**row}for row in automatic['columns']]+
              [{'kind':'facade_hatch_profiles','system_id':'system:panels',**row}
               for row in automatic['facade_systems'][0]['hatch_profiles']])
    assert [{k:v for k,v in row.items()if k!='candidate_ref'}for row in rows]==expected
    assert all('id'not in row for row in rows if row['kind']=='facade_hatch_profiles')
    assert _source_report_inputs(job)==before


@pytest.mark.parametrize('selectors,expected',[
    ({'source_ids':['source:alpha']},[('candidate:alpha',None,None),(None,'system:panels',0),(None,'system:panels',1)]),
    ({'candidate_ids':['candidate:beta']},[('candidate:beta',None,None)]),
    ({'layers':['Layer Alpha']},[('candidate:alpha',None,None),(None,'system:panels',0),(None,'system:panels',1)]),
    ({'layers':['Layer Beta']},[('candidate:beta',None,None),(None,'system:panels',1)]),
    ({'layers':['Layer Gamma']},[(None,'system:panels',2)]),
    ({'layers':['Layer Other']},[]),
    ({'layers':['Layer Alpha','Layer Beta']},[('candidate:alpha',None,None),('candidate:beta',None,None),
                                          (None,'system:panels',0),(None,'system:panels',1)]),
    ({'source_ids':['source:alpha'],'layers':['Layer Beta']},[(None,'system:panels',1)]),
    ({'source_ids':['source:beta'],'layers':['Layer Gamma']},[]),
    ({'candidate_ids':['candidate:alpha'],'layers':['Layer Alpha']},[('candidate:alpha',None,None)]),
    ({'candidate_ids':['candidate:alpha'],'layers':['Layer Beta']},[]),
    ({'source_ids':['source:alpha','source:beta'],'candidate_ids':['candidate:alpha','candidate:beta'],
      'layers':['Layer Beta']},[('candidate:beta',None,None)]),
])
def test_source_report_selectors_on_same_candidate(tmp_path,selectors,expected):
    from test_shared_job_workflow import source_report_fixture
    job,_=source_report_fixture(tmp_path);before=_source_report_inputs(job)
    result=source_report(job,tmp_path/'evidence',**selectors)
    rows=_read(tmp_path/'evidence/candidates.json')['candidates']
    assert _source_report_keys(rows)==expected
    assert not result['diagnostic_base_computed']and not result['job_inputs_modified']
    assert _source_report_inputs(job)==before


@pytest.mark.parametrize('variant',['unknown','missing','missing-layer','conflict','partial-unknown'])
def test_source_report_layer_filter_rejects_unresolved_fallback(tmp_path,variant):
    from test_shared_job_workflow import source_report_fixture
    job,_=source_report_fixture(tmp_path,unresolved=variant);before=_source_report_inputs(job)
    with pytest.raises(WorkflowError,match='候選圖層無法判定'):
        source_report(job,tmp_path/'evidence',layers=['Layer Alpha'])
    assert not(tmp_path/'evidence').exists()
    assert _source_report_inputs(job)==before


@pytest.mark.parametrize('variant',['unknown','missing','missing-layer','conflict','partial-unknown'])
def test_source_report_other_selectors_skip_unrelated_unresolved_rows(tmp_path,variant):
    from test_shared_job_workflow import source_report_fixture
    job,_=source_report_fixture(tmp_path,unresolved=variant);before=_source_report_inputs(job)
    source_report(job,tmp_path/'evidence',candidate_ids=['candidate:beta'],layers=['Layer Beta'])
    assert _source_report_keys(_read(tmp_path/'evidence/candidates.json')['candidates'])==[('candidate:beta',None,None)]
    assert _source_report_inputs(job)==before


@pytest.mark.parametrize('selector',['source_ids','candidate_ids'])
def test_source_report_unknown_exact_selector_rejects_without_input_edits(tmp_path,selector):
    from test_shared_job_workflow import source_report_fixture
    job,_=source_report_fixture(tmp_path);before=_source_report_inputs(job)
    with pytest.raises(WorkflowError,match='ID 不存在'):
        source_report(job,tmp_path/'evidence',**{selector:['not-present']})
    assert not(tmp_path/'evidence').exists()
    assert _source_report_inputs(job)==before


def test_source_report_existing_output_rejects_without_input_edits(tmp_path):
    from test_shared_job_workflow import source_report_fixture
    job,_=source_report_fixture(tmp_path);before=_source_report_inputs(job)
    output=tmp_path/'evidence';output.mkdir();marker=output/'keep.txt';marker.write_bytes(b'keep')
    with pytest.raises(WorkflowError,match='尚未存在'):
        source_report(job,output,layers=['Layer Alpha'])
    assert marker.read_bytes()==b'keep'and list(output.iterdir())==[marker]
    assert _source_report_inputs(job)==before
