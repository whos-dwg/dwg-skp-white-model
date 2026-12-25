from copy import deepcopy
from unittest.mock import patch
import xml.etree.ElementTree as ET

import pytest

from dwg_semantic.source_review import source_report
from dwg_semantic.workflow_io import _read,_write,WorkflowError
from test_source_queries import query_case,bind_saved


def map_case(root):
    job,doc,dec,payload=query_case(root)
    payload['groups'][0]['outer']=[[0,-.2],[6,-.2],[6,.2],[0,.2]];payload['groups'][0]['holes']=[]
    bind_saved(job,payload,blockers=[{'code':'material_conflict','source_entity_ids':['a1'],
        'footprint':{'outer':[[4,-.1],[5,-.1],[5,.1],[4,.1]],'holes':[]}}])
    return job,doc,dec,payload


def test_local_map_has_original_no_id_profile_localized_gap_and_explicit_conflict(tmp_path):
    job,doc,_,_=map_case(tmp_path/'f');before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    with patch('dwg_semantic.classifier.attach_automatic_plan')as recognition, \
         patch('dwg_semantic.base_assembly.assemble_building_base')as recipe, \
         patch('dwg_semantic.skp_native.Native')as native:
        result=source_report(job,tmp_path/'out',source_ids=['a1'],evidence_map=True,map_bounds=[-1,-1,12,3],issue_indices=[0])
    assert recognition.call_count==recipe.call_count==native.call_count==0
    meta=_read(tmp_path/'out/evidence-map.json');kinds=meta['counts']
    assert kinds['source']and kinds['candidate']and kinds['material']and kinds['gap']and kinds['conflict']
    assert any(r['kind']=='candidate'and'loop_index'in(r.get('ref')or{})for r in meta['entries'])
    assert meta['source_sha256']==doc['intake']['source_sha256']and meta['bounds_mm']==[-1,-1,12,3]
    gap=next(r for r in meta['entries']if r['kind']=='gap')
    assert 'bound_source_and_material'in gap['method']
    from shapely import wkt
    assert abs(wkt.loads(gap['geometry_wkt']).bounds[0]-6.01)<.001
    ET.parse(tmp_path/'out/evidence-map.svg')
    assert(tmp_path/'out/evidence-map.png').stat().st_size>1000
    assert result['evidence_map']['png_status']=='ready'
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}


def test_giant_source_is_cropped_to_readable_local_feature(tmp_path):
    job,doc,_,payload=map_case(tmp_path/'f')
    far=deepcopy(doc['entities'][0]);far['entity_id']='far';far['start']['x']=1e8;far['end']['x']=1e8+10
    doc['entities'].append(far);_write(job/'document.json',doc);bind_saved(job,payload)
    result=source_report(job,tmp_path/'out',evidence_map=True)
    meta=result['evidence_map'];bounds=meta['bounds_mm']
    assert meta['automatic_local_crop']and bounds[2]-bounds[0]<100
    assert 'far'not in {e['id']for e in _read(tmp_path/'out/evidence-map.json')['entries']}


def test_stale_saved_geometry_is_historical_and_cannot_claim_current_gaps_or_conflicts(tmp_path):
    job,_,dec,_=map_case(tmp_path/'f');dec['notes']='new decision version';_write(job/'decisions.json',dec)
    result=source_report(job,tmp_path/'out',source_ids=['a1'],evidence_map=True)
    counts=result['evidence_map']['counts']
    assert result['evidence_map']['material_evidence_state']=='stale'
    assert counts.get('historical',0)>0 and not counts.get('material')and not counts.get('gap')and not counts.get('conflict')


def test_numeric_uncovered_length_without_footprints_does_not_invent_gap_geometry(tmp_path):
    job,_,_,_=query_case(tmp_path/'f')
    result=source_report(job,tmp_path/'out',source_ids=['a1'],evidence_map=True)
    assert not result['evidence_map']['counts'].get('gap')
    assert any(r['kind']=='gap'for r in result['evidence_map']['unavailable'])


def test_missing_geometry_and_invalid_issue_scope_are_explicit(tmp_path):
    job,doc,_,payload=query_case(tmp_path/'f')
    doc['entities']=[{'entity_id':'label','type':'TEXT','layer':'NOTE','text':'No linework'}]
    _write(job/'document.json',doc);_write(job/'classification.json',{})
    dec={'source_sha256':doc['intake']['source_sha256'],'layer_mapping':{}};_write(job/'decisions.json',dec)
    payload={'groups':[]};bind_saved(job,payload)
    result=source_report(job,tmp_path/'empty',source_ids=['label'],evidence_map=True)
    assert result['evidence_map']['status']=='no_localizable_geometry'
    with pytest.raises(WorkflowError):source_report(job,tmp_path/'bad',evidence_map=True,issue_indices=[10])


def test_explicit_viewport_clips_geometry_and_rejects_invalid_bounds(tmp_path):
    job,*_=map_case(tmp_path/'f')
    source_report(job,tmp_path/'clip',source_ids=['a1'],evidence_map=True,map_bounds=[7,-.5,9,.5])
    from shapely import wkt
    for row in _read(tmp_path/'clip/evidence-map.json')['entries']:
        x0,y0,x1,y1=wkt.loads(row['geometry_wkt']).bounds
        assert 7<=x0<=x1<=9 and -.5<=y0<=y1<=.5
    with pytest.raises(WorkflowError):source_report(job,tmp_path/'invalid',evidence_map=True,map_bounds=[0,0,0,1])
