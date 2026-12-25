"""Regression for R2 TEST-01's lost slab payload, including a second hop."""
from pathlib import Path
from unittest.mock import patch
import pytest
from dwg_semantic.source_review import source_report
from dwg_semantic.workflow_io import _read, _write, WorkflowError
from test_underside_preflight import case
from test_shared_job_workflow import fixture


def test_exact_slab_report_survives_two_reuse_hops(tmp_path):
    from dwg_semantic.base_assembly import assemble_building_base
    from dwg_semantic.slab_modeling import prepare_slabs
    from dwg_semantic.underside_preflight import spatial_diagnostics
    job,doc,dec=case(tmp_path/'case')
    with patch('dwg_semantic.base_assembly.assemble_building_base',wraps=assemble_building_base) as assembly, \
         patch('dwg_semantic.slab_modeling.prepare_slabs',wraps=prepare_slabs) as slab, \
         patch('dwg_semantic.underside_preflight.spatial_diagnostics',wraps=spatial_diagnostics) as planar:
        first=source_report(job,tmp_path/'first',diagnostic_base=True,underside=True)
        assert [assembly.call_count,slab.call_count,planar.call_count]==[1,1,1]
        second=source_report(job,tmp_path/'second',from_report=first['report'],underside=True)
        third=source_report(job,tmp_path/'third',from_report=second['report'],underside=True)
        assert [assembly.call_count,slab.call_count,planar.call_count]==[1,1,1]
    for report in (second,third):
        assert report['slab_references']==first['slab_references']
        assert {'system','shell','region'} <= {r['kind'] for r in report['slab_references']}
    for name in ('relations.json','source-evidence.json','diagnostic-slabs.json','underside-diagnostics.json'):
        original=_read(tmp_path/'first'/name)
        assert original==_read(tmp_path/'second'/name)==_read(tmp_path/'third'/name),name
    assert _read(tmp_path/'third/diagnostic-slabs.json')['groups']
    # Both real slab geometry and all source representations are retained.
    sources=_read(tmp_path/'third/source-evidence.json')['records']
    assert all(r['representations'] for r in sources if r['source_ref']['source_entity_id'] in ('roof:edge','boundary:partial'))


@pytest.mark.parametrize('drift',['source','slabs'])
def test_bound_slab_reuse_rejects_real_drift(tmp_path,drift):
    job,doc,dec=case(tmp_path/'case')
    first=source_report(job,tmp_path/'first',diagnostic_base=True,underside=True)
    if drift=='source':Path(doc['intake']['source_path']).write_bytes(b'changed')
    else:
        path=tmp_path/'first/diagnostic-slabs.json';data=_read(path)
        data['groups'][0]['base_z_mm']+=1;_write(path,data)
    with pytest.raises(WorkflowError):source_report(job,tmp_path/'refused',from_report=first['report'],underside=True)


def test_report_without_slab_payload_keeps_original_support(tmp_path):
    job,*_=fixture(tmp_path/'case')
    a=source_report(job,tmp_path/'a');b=source_report(job,tmp_path/'b',from_report=a['report'])
    c=source_report(job,tmp_path/'c',from_report=b['report'])
    assert not (tmp_path/'c/diagnostic-slabs.json').exists()
    assert a['slab_references']==b['slab_references']==c['slab_references']==[]
    assert _read(tmp_path/'a/relations.json')==_read(tmp_path/'c/relations.json')
