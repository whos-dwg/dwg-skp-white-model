"""Actual construction reduction, isolation and independent failure semantics."""
from copy import deepcopy
from unittest.mock import patch
import pytest

from dwg_semantic.pure_preparation import preparation_scope, preparation_report
from dwg_semantic.plan_geometry import SourceIndex, shape_of
from dwg_semantic.geometry import entity_segments
from test_change_impact import native_boundary


def document():
    return {'intake':{'source_path':'fixed','source_sha256':'declared','units':'mm','scale_to_mm':1},
            'entities':[{'entity_id':'same','handle':'H','instance_path':'block/instance-1',
                         'type':'LINE','layer':'A','owner_block':'*Model_Space',
                         'start':{'x':0,'y':0},'end':{'x':100,'y':0}}]}


def test_real_lines_polygons_and_tree_built_once_with_mutable_facades_isolated():
    import dwg_semantic.plan_geometry as module
    source=document();ring={'outer':[[0,0],[100,0],[100,20],[0,20]],'holes':[]}
    with preparation_scope('one-operation'):
        with (patch.object(module, 'STRtree', wraps=module.STRtree) as trees,
              patch.object(module, 'Polygon', wraps=module.Polygon) as polygons,
              patch.object(module, 'linestrings', wraps=module.linestrings) as source_lines):
            a=SourceIndex(source);a.lines.clear();a.lines_by_id['same'].clear();a.planes['same']['nonplanar']=True
            a.geometry_errors.append({'external':True});a.normalization_audits.append({'external':True})
            b=SourceIndex(source)
            assert trees.call_count == 1 and b.tree is a.tree
            assert b.refs(shape_of(ring).boundary)==['same']
            assert shape_of(deepcopy(ring)).area==2000
            assert trees.call_count == 2  # Shared source tree and the queried boundary's edge tree.
            source_lines.assert_called_once_with([((0.0, 0.0), (100.0, 0.0))])
            assert polygons.call_count == 1
            assert len(b.lines)==1 and not b.planes['same']['nonplanar']
            assert not b.geometry_errors and not b.normalization_audits
            with pytest.raises(ValueError):b.tree.geometries[0]=shape_of(ring)
        facts=preparation_report()
        assert facts['counts']['source_index.constructed_units']==1
        assert facts['counts']['polygon.constructed_units']==1


def test_actual_geometry_instance_precision_units_and_scope_invalidate_declared_identity():
    source=document()
    with preparation_scope('job-A'):
        first=SourceIndex(source)
        source['entities'][0]['end']['x']=250
        changed=SourceIndex(source)
        assert changed.lines[0].length==250 and first.lines[0].length==100
        assert changed.tree is not first.tree
        precision=SourceIndex(source,precision=.02)
        assert precision.tree is not changed.tree
        source['intake']['units']='cm'
        units=SourceIndex(source)
        assert units.tree is not changed.tree
        source['entities'][0]['instance_path']='block/instance-2'
        scoped=SourceIndex(source)
        assert scoped.tree is not units.tree
        with preparation_scope('job-B'):
            other=SourceIndex(source)
            assert other.tree is not scoped.tree
    with preparation_scope('job-A'):
        assert SourceIndex(source).tree is not scoped.tree


def test_segment_annotations_and_curve_error_do_not_leak():
    entity={'entity_id':'same','source_sha256':'same','type':'ARC','layer':'A','radius':1000,
            'center':{'x':0,'y':0},'start_angle_degrees':0,'end_angle_degrees':90}
    with preparation_scope():
        first=entity_segments(entity,max_curve_error_mm=1)
        count=len(first)
        first[0].evidence.append('consumer annotation');first[0].p1=(12345,999)
        second=entity_segments(entity,max_curve_error_mm=1)
        assert 'consumer annotation'not in second[0].evidence and second[0].p1!=(12345,999)
        assert len(entity_segments(entity,max_curve_error_mm=100))<count
        entity['radius']=2000
        assert entity_segments(entity,max_curve_error_mm=1)[0].p1!=second[0].p1


def test_material_preparation_shared_but_validators_still_reject_changed_actual_contour():
    from dwg_semantic import modeling
    shape={'id':'unchanged','source_sha256':'unchanged','validated':True,
           'outer':[[0,0],[100,0],[100,20],[0,20]],'holes':[]}
    with preparation_scope():
        assert modeling._audit_footprint(shape).area==2000
        assert modeling._audit_footprint(deepcopy(shape)).area==2000
        assert preparation_report()['counts']['material_union.builds']==1
        shape['outer']=[[0,0],[100,20],[100,0],[0,20]]
        for _ in range(2):
            with pytest.raises(ValueError,match='valid material'):
                modeling._audit_footprint(shape)


def test_disabled_reference_keeps_real_constructions_and_same_results():
    source=document()
    with preparation_scope('reference',enabled=False):
        a=SourceIndex(source);b=SourceIndex(source)
        assert a.tree is not b.tree and a.lines[0].equals(b.lines[0])
        assert preparation_report()['counts']['source_index.builds']==2


def test_complete_fixed_prepared_payload_matches_disabled_reference(tmp_path, monkeypatch, native_boundary):
    import json
    import shutil
    from test_opening_height_local import fixture
    from dwg_semantic.base_assembly import prepare_base_job, verify_assembly_recipe
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.workflow_io import _read
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR',str(tmp_path/'authority'))
    source,_=fixture(tmp_path/'fixed-source')
    results={};counts={}
    for enabled in (True,False):
        job=tmp_path/('enabled' if enabled else 'disabled')
        shutil.copytree(source,job)
        monkeypatch.setenv('DWG_SKP_DISABLE_PURE_PREPARATION','0' if enabled else '1')
        assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
        review=review_job(job,force_full=True)
        assert review['status']=='ready_for_confirmation',review['blockers']
        base,model,doc,classification,decisions=(_read(job/name)for name in
            ('prepared-building-base.plan.json','model.plan.json','document.json','classification.json','decisions.json'))
        replay=verify_assembly_recipe(base,doc,classification,decisions,job=None)
        assert replay['status']=='independently_replayed' and replay['geometry_replayed']
        results[enabled]=(base,model)
        trace=[_read(p)for p in (job/'performance').glob('*.json')]
        counts[str(enabled)]=[row['pure_preparation'] for row in trace if row.get('operation')=='review' and not row['parent_operation_id']]
    assert results[True]==results[False]
    (tmp_path/'preparation-counts.json').write_text(json.dumps(counts,indent=2)+'\n',encoding='utf-8')
