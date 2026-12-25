from pathlib import Path
from unittest.mock import patch
import pytest
from dwg_semantic.base_assembly import prepare_base_job
from dwg_semantic.source_review import edit_decisions
from dwg_semantic.workflow_io import _read,_write,WorkflowError
from test_underside_preflight import case


def selected(root,result):
    draft=_read(Path(result['underside_draft']))
    diagnostic=result['underside_diagnostics']
    draft['reason']='Explicit synthetic source interpretation'
    for e in draft['entries']:
        e['selected']=True
        e['decision']=({'roof_component_ids':[diagnostic['roof_regions'][0]['ref']],
            'cap_z_mm':3237,'source_entity_ids':['roof:edge'],'reason':'Exact source supported bottom'}
            if e['kind']=='projection' else {'status':'reference','reason':'Partial boundary evidence only'})
    path=root/'selected.json';_write(path,draft);return path


def test_direct_exact_blocked_draft_needs_no_second_assembly(tmp_path):
    from dwg_semantic.underside_preflight import spatial_diagnostics
    job,_,_=case(tmp_path/'case')
    with patch('dwg_semantic.underside_preflight.spatial_diagnostics',wraps=spatial_diagnostics) as spatial:
        result=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert spatial.call_count==1 and not result['base_written']
    assert _read(Path(result['underside_diagnostics_file']))==result['underside_diagnostics']
    assert all(not e['selected'] for e in _read(Path(result['underside_draft']))['entries'])
    with patch('dwg_semantic.base_assembly.assemble_building_base') as assembly, \
         patch('dwg_semantic.underside_preflight.spatial_diagnostics') as spatial:
        edited=edit_decisions(job,selected(tmp_path,result))
    assert assembly.call_count==spatial.call_count==0 and not edited['approval_granted']
    assert edited['patch_impact']['prepared_base']['reuse_authorized'] is False
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['base_written']


@pytest.mark.parametrize('drift',['source','decisions','runtime','artifact','legacy','contour','owner'])
def test_successful_block_binding_rejects_drift(tmp_path,drift):
    job,doc,_=case(tmp_path/'case');result=prepare_base_job(job,job/'prepared-building-base.plan.json')
    chosen=selected(tmp_path,result)
    if drift=='source':Path(doc['intake']['source_path']).write_bytes(b'changed')
    elif drift=='decisions':
        data=_read(job/'decisions.json');data['note']='changed';_write(job/'decisions.json',data)
    elif drift in ('contour','owner'):
        data=_read(chosen)
        if drift=='contour':data['entries'][0]['footprint']['outer'][0][0]+=1
        else:data['entries'][0]['decision']['roof_component_ids']=[{'kind':'system','system_id':'upper'}]
        _write(chosen,data)
    elif drift=='artifact':
        p=Path(result['underside_diagnostics_file']);data=_read(p);data['roof_regions'][0]['bottom_z_mm']+=1;_write(p,data)
    else:
        p=Path(result['underside_result']);data=_read(p)
        if drift=='legacy':data.pop('reuse_binding')
        else:data['reuse_binding']['runtime_sha256']='0'*64
        from dwg_semantic.job_context import digest
        data.pop('report_digest');data['report_digest']=digest(data);_write(p,data)
    with patch('dwg_semantic.base_assembly.assemble_building_base') as a,patch('dwg_semantic.underside_preflight.spatial_diagnostics') as s:
        with pytest.raises(WorkflowError) as caught:edit_decisions(job,chosen)
    if drift in ('runtime','artifact','legacy'):assert 'prepare-base' in str(caught.value)
    assert a.call_count==s.call_count==0
