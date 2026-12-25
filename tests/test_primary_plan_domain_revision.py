"""Current primary-domain semantics without discarding source-bound material."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
from dwg_semantic.classifier import classify_document,primary_plan_domains
from dwg_semantic.pipeline import review_job
from dwg_semantic.plan_geometry import SourceIndex,active_plan_ids
from dwg_semantic.source_revision import revise_source_job
from dwg_semantic.workflow_io import _read,_write,digest_file
from test_change_impact import native_boundary
from test_opening_height_local import fixture,physical
from test_source_revision_local import observe


def measured_extents(document):
    for row in document['entities']:
        points=row.get('vertices',[])
        if points:
            row['world_extents']={side:{axis:fn(p[axis]for p in points)for axis in ('x','y','z')}
                                  for side,fn in [('min',min),('max',max)]}


def domain_job(root,case,prepared):
    from test_automatic_plan_recognition import rect
    job,_=fixture(root)
    doc=_read(job/'document.json');rules=_read(job/'rules.json');dec=_read(job/'decisions.json')
    # A genuine fallback domain, produced by the original classifier. The
    # independent column and non-linear note start beyond its upper boundary.
    rules.setdefault('plan_domain',{})['minimum_span_mm']=100
    column=rect('s::domain-column','S-COLUMN',12500,600,12750,850)
    note={'entity_id':'s::domain-note','source_handle':'domain-note','handle':'domain-note',
        'source_file':doc['intake']['source_path'],'owner_block':'*Model_Space','type':'TEXT',
        'layer':'DOMAIN NOTES','position':{'x':13000,'y':700,'z':0},'text':'Source reference',
        'world_extents':{'min':{'x':13000,'y':700},'max':{'x':13200,'y':800}}}
    column['source_file']=doc['intake']['source_path'];doc['entities'] += [column,note]
    if case=='contract':
        for p in next(r for r in doc['entities']if r['entity_id']=='s::far')['vertices']:p['y']+=1000
    measured_extents(doc)
    dec['layer_mapping'].update({'S-COLUMN':{'category':'column','base_z_mm':0,'height_mm':3200,'footprint_confirmed':True},
        'DOMAIN NOTES':{'category':'reference','reason':'Keep the actual source note'}})
    for name,value in [('document.json',doc),('rules.json',rules),('decisions.json',dec),
                       ('classification.json',classify_document(doc,rules))]:_write(job/name,value)
    if prepared:assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    result=review_job(job,force_full=True)
    assert result['status']=='ready_for_confirmation',result['blockers']
    return job


@pytest.mark.parametrize('case,prepared',[('stable',False),('expand',True),('contract',False),('move',True)])
def test_current_domain_dispositions_counts_and_complete_outputs_match_full(tmp_path,native_boundary,case,prepared):
    job=domain_job(tmp_path/'source',case,prepared)
    parent={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    before=_read(job/'classification.json')['automatic_plan']
    if case=='stable':source,current=observe(job,'detach')
    else:
        current=_read(job/'document.json');source=Path(current['intake']['source_path'])
        target='s::domain-column'if case=='move'else's::far'
        for p in next(r for r in current['entities']if r['entity_id']==target)['vertices']:
            p['y']+=-500 if case=='move'else 1000 if case=='expand'else -1000
            if case=='move':p['x']-=3500
        source.write_bytes(('Fresh domain observation '+case).encode());current['intake']['source_sha256']=digest_file(source)
    measured_extents(current)
    rules=_read(job/'rules.json')
    # Independently derive current context through the full classifier. Neither
    # local nor full may agree merely by carrying the historical domain forward.
    fresh=classify_document(current,rules)
    assert primary_plan_domains(current,rules)==fresh['audits']['plan_domains']
    active=active_plan_ids(SourceIndex(current),fresh)
    calls=[]
    from dwg_semantic.plan_recognition import recognize_plan
    def scoped(document,*args,**kwargs):
        ids={r['entity_id']for r in document['entities']};calls.append(ids)
        assert ('s::far'if case=='stable'else's::left')not in ids
        return recognize_plan(document,*args,**kwargs)
    with (patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),
          patch('dwg_semantic.plan_recognition.recognize_plan',side_effect=scoped),
          patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Full prepare before local')),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=AssertionError('Unchanged slabs rebuilt'))):
        local=revise_source_job(job,tmp_path/'local',source)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert calls and local['change_impact']['mode']=='local_source_junction'
    assert local['status']==full['status']=='ready_for_confirmation',(local['blockers'],full['blockers'])
    assert parent=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    classification=_read(tmp_path/'local/classification.json');plan=classification['automatic_plan']
    assert classification==_read(tmp_path/'full/classification.json')
    assert plan==_read(tmp_path/'local/recognition.json')==_read(tmp_path/'full/recognition.json')
    assert classification['audits']['plan_domains']==fresh['audits']['plan_domains']
    rows={r['source_entity_id']:r for r in plan['qa']['source_dispositions']}
    known=set(SourceIndex(current).by_id)
    assert len(rows)==len(plan['qa']['source_dispositions'])==len(known)
    assert set(rows)==known
    assert {key for key,row in rows.items()if row['status']!='outside_primary_plan_domain'}==active
    assert plan['source_accounting']=={'placed_leaf_objects':len(known),'active_plan_objects':len(active),
        'outside_plan_domain_objects':len(known-active)}
    scope=local['change_impact']['source_revision'];domain=scope['primary_plan_domain_change']
    expected_change=set(domain['became_active_source_ids'])|set(domain['became_outside_source_ids'])
    if case=='stable':
        assert not expected_change
        assert rows['s::domain-column']['status']==rows['s::domain-note']['status']=='outside_primary_plan_domain'
    else:
        assert 's::domain-column'in expected_change
        if case!='move':assert 's::domain-note'in expected_change
        assert expected_change<=set(scope['recognition_scope_source_ids'])
        assert ('s::domain-column'in active)==(case!='contract')
        assert (any('s::domain-column'in r['source_entity_ids']for r in before['columns']))==(case=='contract')
        assert (any('s::domain-column'in r['source_entity_ids']for r in plan['columns']))==(case!='contract')
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    # Primary recognition outside does not remove actual source-bound material.
    assert any('s::domain-column'in r.get('source_entity_ids',[])for r in _read(tmp_path/'local/model.plan.json')['groups'])
    impact=_read(tmp_path/'local/change-impact.json')
    assert impact['stage_counts']['global_primary_plan_domain']==1
    assert not any(r['stage']in {'slab_system_generation','slab_shell_generation'}for r in impact['component_calculations'])
    if prepared:
        verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,classification,
            _read(tmp_path/'local/decisions.json'))
