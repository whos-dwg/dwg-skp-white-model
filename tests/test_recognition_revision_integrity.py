"""Stable plan-cut identity and current candidate/audit dependencies."""
from copy import deepcopy
from unittest.mock import patch
import pytest
from shapely.geometry import box

from dwg_semantic.plan_geometry import footprint,shape_of,SourceIndex
from dwg_semantic.opening_recognition import cut_wall_plan
from dwg_semantic.workflow_io import _read
from test_change_impact import native_boundary


def wall(identity,polygon):
    return {'id':identity,'category':'architectural_wall','footprint':footprint(polygon),
        'area_mm2':polygon.area,'source_entity_ids':[identity],'source_layers':['A-WALL']}


def door(identity,a,b):return {'id':identity,'clearance_footprint':footprint(box(a,-10,b,30))}


def test_plan_cut_ids_and_full_footprints_ignore_input_ring_and_row_order():
    a=wall('wall-A',box(0,0,100,20));b=wall('wall-B',box(200,0,300,20))
    openings=[door('door-1',30,40),door('door-2',70,80)]
    reference,audits=cut_wall_plan([a,b],openings)
    reversed_wall=deepcopy(a);reversed_wall['footprint']['outer'].reverse()
    actual,actual_audit=cut_wall_plan([b,reversed_wall],list(reversed(openings)))
    by_id=lambda rows:{r['id']:r for r in rows}
    assert by_id(reference)==by_id(actual)
    assert {r['wall_id']:r for r in audits}=={r['wall_id']:r for r in actual_audit}


def test_new_cut_keeps_unchanged_fragment_identity_and_never_reuses_id_for_other_shape():
    source=wall('wall',box(0,0,100,20))
    before,_=cut_wall_plan([source],[door('middle',40,60)])
    after,_=cut_wall_plan([source],[door('new-right',80,90),door('middle',40,60)])
    old={r['id']:r['footprint']for r in before};new={r['id']:r['footprint']for r in after}
    for identity in old.keys()&new.keys():assert old[identity]==new[identity]
    left=lambda rows:next(r['id']for r in rows if shape_of(r).bounds==(0.,0.,40.,20.))
    assert left(before)==left(after)


def test_qa_accepts_a_valid_cut_that_removes_the_entire_plan_wall():
    from test_automatic_plan_recognition import rect
    from dwg_semantic.recognition_qa import audit_recognition
    doc={'intake':{'units':'mm','scale_to_mm':1},'entities':[rect('w','A-WALL',0,0,100,20),rect('d','DOOR',-10,-10,110,30)]}
    w=wall('w',box(0,0,100,20));d={**door('d',-10,110),'source_entity_ids':['d'],'instance_path':''}
    children,audit=cut_wall_plan([w],[d]);assert not children and audit
    plan={'wall_materials':[w],'columns':[],'wall_voids':[],'facade_systems':[],'door_assemblies':[d],
        'wall_materials_at_door_level':children,'door_wall_cut_audit':audit}
    index=SourceIndex(doc);assert audit_recognition(plan,index,set(index.by_id))['all_geometric_invariants_pass']


def test_typed_candidate_edges_expand_to_related_sources_and_keep_unrelated_domain():
    from dwg_semantic.recognition_dependencies import dependency_domain,candidate_references
    plan={'wall_materials':[{'id':'W','source_entity_ids':['wall-source']},{'id':'F','source_entity_ids':['far-source']}],
        'door_assemblies':[{'id':'D','source_entity_ids':['door-source'],'host_audit':{'host_ids':['W']}}],
        'door_wall_cut_audit':[{'wall_id':'W','door_ids':['D']}],
        'qa':{'historical_candidate_ids':['F']},'notes':'F'}
    ids,sources=dependency_domain(plan,{'wall-source'})
    assert ids=={'W','D'}and sources=={'wall-source','door-source'}
    assert candidate_references(plan['door_wall_cut_audit'][0])=={'W','D'}


@pytest.mark.parametrize('problem',['audit_wall','audit_door','fragment_parent'])
def test_recognition_qa_rejects_orphan_current_cut_references(tmp_path,problem):
    from test_opening_height_local import fixture
    from dwg_semantic.recognition_qa import audit_recognition
    from dwg_semantic.classifier import classify_document
    job,_=fixture(tmp_path/'source');doc=_read(job/'document.json')
    for row in doc['entities']:
        if row['entity_id']in {'s::door','s::window'}:
            row['layer']=row['original_layer']='A-DOOR-PLAN'if row['entity_id']=='s::door'else'A-WINDOW-PLAN'
    plan=classify_document(doc,_read(job/'rules.json'))['automatic_plan']
    index=SourceIndex(doc);assert audit_recognition(plan,index,set(index.by_id))['all_geometric_invariants_pass']
    if problem=='audit_wall':plan['door_wall_cut_audit'][0]['wall_id']='MATERIAL:vanished'
    elif problem=='audit_door':plan['door_wall_cut_audit'][0]['door_ids'].append('DOOR:vanished')
    else:plan['wall_materials_at_door_level'][0]['uncut_wall_material_id']='MATERIAL:vanished'
    qa=audit_recognition(plan,index,set(index.by_id))
    assert not qa['all_geometric_invariants_pass']
    assert not next(r for r in qa['checks']if r['check']=='door_cut_references_resolve_to_current_wall_and_opening_candidates')['pass']


@pytest.mark.parametrize('kind',['ordinary','prepared','prepared_cuts'])
def test_source_revision_matches_complete_candidate_identity_audits_counts_and_geometry(tmp_path,native_boundary,kind):
    from test_opening_height_local import fixture,physical
    from test_rc_local import rc_case,scoped_spies
    from test_source_revision_local import observe
    from dwg_semantic.pipeline import review_job
    from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
    from dwg_semantic.source_revision import revise_source_job
    job=rc_case(tmp_path/'source')if kind=='prepared_cuts'else fixture(tmp_path/'source')[0]
    if kind!='ordinary':assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    first=review_job(job,force_full=True);assert first['status']=='ready_for_confirmation',first['blockers']
    source,current=observe(job,'detach',rekey=True)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),scoped_spies():
        local=revise_source_job(job,tmp_path/'local',source)
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert local['status']==full['status']=='ready_for_confirmation'
    assert local['change_impact']['mode']=='local_source_junction'
    # Every candidate retains its ID-to-full-record relation. No unordered
    # geometry sets, candidate pruning, or audit/QA projection is used.
    assert _read(tmp_path/'local/classification.json')==_read(tmp_path/'full/classification.json')
    assert _read(tmp_path/'local/recognition.json')==_read(tmp_path/'full/recognition.json')
    assert physical(tmp_path/'local')==physical(tmp_path/'full')
    for key in ('wall_under_roof_audit','base_component_cut_audit'):
        assert _read(tmp_path/'local/model.plan.json').get(key)==_read(tmp_path/'full/model.plan.json').get(key)
    if kind!='ordinary':verify_assembly_recipe(_read(tmp_path/'local/prepared-building-base.plan.json'),current,
        _read(tmp_path/'local/classification.json'),_read(tmp_path/'local/decisions.json'))
