"""Synthetic query evidence. No source recognition, SDK or original models."""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from dwg_semantic import default_rules_path
from dwg_semantic.job_context import digest
from dwg_semantic.pipeline import _runtime_digest
from dwg_semantic.source_review import source_report
from dwg_semantic.workflow_io import _write, _read, digest_file, WorkflowError


def bind_saved(job, payload, *, blockers=(), runtime=None):
    doc, cla, dec = (_read(job/name) for name in ('document.json','classification.json','decisions.json'))
    payload.update(document_digest=digest(doc), classification_digest=digest(cla), decisions_digest=digest(dec),
                   source_manifest=deepcopy(doc['intake']))
    _write(job/'model.plan.json', payload)
    review={'schema':'dwg-skp-review-v2','status':'blocked'if blockers else'ready_for_confirmation',
        'source_sha256':doc['intake']['source_sha256'],'runtime_sha256':runtime or _runtime_digest(),
        'blockers':list(blockers),'input_hashes':{name:digest_file(job/name)for name in
            ('document.json','classification.json','decisions.json','rules.json','model.plan.json')}}
    review['review_sha256']=digest(review)
    _write(job/'review.json',review)


def query_case(root, *, runtime=None):
    root.mkdir(parents=True,exist_ok=True)
    source=root/'source.txt';source.write_bytes(b'Synthetic source version, not a CAD file')
    secondary=root/'reference.txt';secondary.write_bytes(b'Synthetic reference source')
    def line(key,layer,y,path=None,file=None,length=10,handle='H'):
        return {'entity_id':key,'type':'LINE','layer':layer,'handle':handle,'source_file':str(file or source),
            'instance_path':path,'owner_block':'*Model_Space','start':{'x':0,'y':y,'z':0},
            'end':{'x':length,'y':y,'z':0}}
    entities=[line('a1','A',0,'assembly/one'),line('a2','A',1,'assembly/two'),
        line('b','B',2,'assembly/one',secondary),line('o','OPEN',3,'assembly/one',handle='O'),
        line('s','SLAB',4,handle='S'),line('z2','SLABZONE',5,handle='Z'),
        line('short','OTHER',6,length=.02,handle='U')]
    doc={'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm',
        'input_units':'mm','scale_to_mm':1,'blockers':[],'dependencies':[{'path':str(secondary),
          'sha256':digest_file(secondary),'status':'loaded'}]},'entities':entities}
    footprint={'outer':[[0,0],[10,0],[10,10],[0,10]],'holes':[]}
    dec={'schema':'dwg-skp-decisions-v2','source_sha256':doc['intake']['source_sha256'],
        'layer_mapping':{'A':{'category':'architectural_wall','height_mm':3000,'base_z_mm':0},
            'B':{'category':'architectural_wall','height_mm':2400,'base_z_mm':500},
            'OPEN':{'category':'opening','height_mm':1200,'base_z_mm':800},
            'SLAB':{'category':'reference','reason':'explicit source boundary','base_z_mm':0},
            'SLABZONE':{'category':'reference','reason':'explicit source zone boundary','base_z_mm':0}},
        'slabs':{'enabled':True,'confirmed_scope':True,'floor_datum_m':0,
            'systems':[{'id':'upper','role':'overhead','source_entity_ids':['s'],'extent':footprint,
                        'default_top_z_mm':3200,'default_thickness_mm':200}]}}
    cla={'automatic_plan':{'wall_materials':[{'id':'candidate:a1','source_entity_ids':['a1'],'source_layer':'A'},
             {'id':'candidate:a2','source_entity_ids':['a2'],'source_layer':'A'},
             {'id':'candidate:b','source_entity_ids':['b'],'source_layer':'B'}],
          'facade_systems':[{'id':'facade:one','hatch_profiles':[{'loop_index':0,
            'source_entity_ids':['a1','b'],'footprint':footprint}]}]}}
    groups=[{'id':name,'category':'architectural_wall','source_entity_ids':[key],
             'automatic_recognition_id':'candidate:'+key,'base_z_mm':base,'height_mm':height}
        for name,key,base,height in [('W1','a1',0,3000),('W2','a2',0,3000),('WB','b',500,2400)]]
    groups[0]['geometry_modifier_provenance']={'roof_component_ids':['whole:upper'],
        'height_projection_region_ids':['projection:one'],'cap_region_ids':['cap:one']}
    groups.append({'id':'whole:upper','category':'slab','mode':'boundary_mesh','slab_system_id':'upper',
        'source_entity_ids':['s'],'base_z_mm':3000,'height_mm':300,'top_z_mm':3300,
        'construction_cells':[{'id':'cell:one','category':'slab','source_entity_ids':['s'],
            'slab_system_id':'upper','base_z_mm':3000,'height_mm':200,'top_z_mm':3200},
          {'id':'cell:two','category':'slab','source_entity_ids':['s','z2'],
            'slab_system_id':'upper','base_z_mm':3100,'height_mm':200,'top_z_mm':3300}]})
    records=[{'source_entity_id':key,'source_layer':layer,'status':'pending'if key=='a1'else'modeled_or_material_boundary_covered',
        'reason':'partially_covered'if key=='a1'else'actual_final_component_provenance',
        'component_or_boundary_ids':[name],
        'geometry_validation':{'source_length_mm':10,'uncovered_length_mm':4 if key=='a1'else 0,'plan_boundary_tolerance_mm':.01}}
        for key,layer,name in [('a1','A','W1'),('a2','A','W2'),('b','B','WB'),('s','SLAB','whole:upper')]]
    payload={'schema':'dwg-skp-model-v2','groups':groups,'references':[{'id':'opening:1','category':'opening','source_entity_ids':['o']}],
        'opening_audit':[{'id':'opening:1','host_ids':['W1'],'cut_host_ids':['W1'],
                          'base_z_mm':800,'height_mm':1200}],
        'final_source_accounting':{'records':records},'blockers':[]}
    job=root/'job';job.mkdir()
    rules=json.loads(default_rules_path().read_text(encoding='utf-8'))
    for name,value in [('document.json',doc),('decisions.json',dec),('classification.json',cla),('rules.json',rules),('job.json',{})]:
        _write(job/name,value)
    bind_saved(job,payload,runtime=runtime)
    return job,doc,dec,payload


def run_query(root, **selectors):
    job,*_=query_case(root/'fixture')
    before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    with patch('dwg_semantic.base_assembly.assemble_building_base') as recipe, \
         patch('dwg_semantic.classifier.attach_automatic_plan') as recognition, \
         patch('dwg_semantic.skp_native.discover_library') as sdk:
        result=source_report(job,root/'report',**selectors)
    assert recipe.call_count==recognition.call_count==sdk.call_count==0
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    return result,_read(root/'report/source-evidence.json'),_read(root/'report/relations.json')


@pytest.mark.parametrize('selectors,expected',[
    ({'source_ids':['a1']},{'a1'}),({'layers':['A']},{'a1','a2'}),
    ({'source_ids':['a1','b'],'layers':['B']},{'b'}),
    ({'candidate_ids':['candidate:a1']},{'a1'}),
    ({'candidate_ids':['candidate:a1','candidate:b'],'layers':['B']},{'b'}),
    ({'candidate_refs':[{'kind':'facade_hatch_profiles','system_id':'facade:one','loop_index':0}]},{'a1','b'}),
    ({'source_ids':['a1'],'layers':['B']},set()),({'layers':['UNKNOWN']},set())])
def test_selectors_and_intersections_have_consistent_direct_scope(tmp_path,selectors,expected):
    result,evidence,relations=run_query(tmp_path,**selectors)
    assert set(result['selection']['direct_source_ids'])==expected
    assert {r['source_ref']['source_entity_id']for r in evidence['records']if r['selection']=='direct'}==expected
    assert {r['source_entity_id']for r in _read(tmp_path/'report/remainders.json')['records']}<=expected
    assert result['evidence_basis']['state']=='current'


def test_instance_uses_source_file_and_full_path_not_repeated_handle(tmp_path):
    job,doc,_,_=query_case(tmp_path/'f');first=doc['intake']['source_path']
    ref={'source_file':first,'instance_path':'assembly/one'}
    result=source_report(job,tmp_path/'one',instance_refs=[ref])
    assert set(result['selection']['direct_source_ids'])=={'a1','o'}
    result=source_report(job,tmp_path/'both',instance_refs=[ref,{'source_file':first,'instance_path':'assembly/two'}],layers=['A'])
    assert set(result['selection']['direct_source_ids'])=={'a1','a2'}
    parent=source_report(job,tmp_path/'parent',instance_refs=[{'source_file':first,'instance_path':'assembly'}])
    assert set(parent['selection']['direct_source_ids'])=={'a1','a2','o'}


@pytest.mark.parametrize('selector',[
    {'source_ids':['H']},{'candidate_ids':['foreign']},
    {'instance_refs':[{'instance_path':'assembly/one'}]},
    {'instance_refs':[{'source_file':'other','instance_path':'assembly/one'}]},
    {'instance_refs':[{'source_file':'other','instance_path':True}]},
    {'candidate_refs':[{'kind':'facade_hatch_profiles','system_id':'facade:one','loop_index':False}]}])
def test_unknown_or_ambiguous_selectors_are_located_and_do_not_write(tmp_path,selector):
    job,*_=query_case(tmp_path/'f');before={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}
    with pytest.raises(WorkflowError):source_report(job,tmp_path/'out',**selector)
    assert not(tmp_path/'out').exists()
    assert before=={p.name:p.read_bytes()for p in job.iterdir()if p.is_file()}


def test_coverage_is_partial_complete_or_unknown_without_fabricated_zero(tmp_path):
    result,evidence,_=run_query(tmp_path)
    rows={r['source_ref']['source_entity_id']:r for r in evidence['records']}
    assert rows['a1']['coverage']['status']=='partial'and rows['a1']['coverage']['uncovered_length_mm']==4
    assert rows['a2']['coverage']['status']=='complete'and rows['a2']['coverage']['uncovered_length_mm']==0
    assert rows['short']['coverage']['status']=='unknown'and rows['short']['coverage']['uncovered_length_mm']is None
    assert rows['short']['decision']['category']is None
    assert rows['a1']['decision']['decision_paths']['category']==['layer_mapping','A','category']
    assert rows['a1']['component_or_boundary_ids']==['W1']
    assert set(result['coverage_counts'])>={'partial','complete','unknown'}


@pytest.mark.parametrize('change',['decisions','model','runtime','legacy','missing','no_accounting'])
def test_saved_result_binding_and_missing_evidence_are_explicit(tmp_path,change):
    job,_,dec,payload=query_case(tmp_path/'f')
    if change=='decisions':dec['notes']='changed';_write(job/'decisions.json',dec)
    elif change=='model':payload['groups'][0]['height_mm']=999;_write(job/'model.plan.json',payload)
    elif change=='runtime':bind_saved(job,payload,runtime='old-runtime')
    elif change=='legacy':review=_read(job/'review.json');review.pop('input_hashes');_write(job/'review.json',review)
    elif change=='missing':(job/'model.plan.json').unlink()
    else:payload.pop('final_source_accounting');bind_saved(job,payload)
    result=source_report(job,tmp_path/'out',source_ids=['a1'])
    row=_read(tmp_path/'out/source-evidence.json')['records'][0]
    expected='current'if change=='no_accounting'else'unverified'if change=='legacy'else'unavailable'if change=='missing'else'stale'
    assert result['evidence_basis']['state']==expected
    assert row['coverage']['status']in {'unknown','unavailable'}
    assert row['coverage']['uncovered_length_mm']is None


def test_relations_direction_host_height_and_slab_domains_are_retained(tmp_path):
    result,evidence,relations=run_query(tmp_path,source_ids=['a1'])
    host=next(e for e in relations['edges']if e['type']=='opening_host')
    assert host['from']['kind']=='opening'and host['to']=={'kind':'component','component_id':'W1'}
    opening=next(n for n in relations['nodes']if n['ref']['kind']=='opening')
    assert opening['height']['base_z_mm']==800 and opening['height']['top_z_mm']==2000
    assert any(e['type']=='height_constrained_by_roof'for e in relations['edges'])
    assert 'WB'not in {n['ref'].get('component_id')for n in relations['nodes']}
    assert not any(n['ref']['kind']=='region'and n['ref'].get('component_id')=='whole:upper'for n in relations['nodes'])
    assert any(n['ref']['kind']=='height_projection_region'for n in relations['nodes'])
    assert {'o','s'}<=set(result['selection']['dependency_source_ids'])


def test_slab_shell_envelope_and_actual_construction_regions_have_distinct_heights(tmp_path):
    _,_,relations=run_query(tmp_path,source_ids=['s'])
    shell=next(n for n in relations['nodes']if n['ref']['kind']=='shell')
    regions=[n for n in relations['nodes']if n['ref']['kind']=='region']
    assert shell['height']['height_mm']==300 and shell['height']['kind']=='envelope'
    assert {r['ref']['component_id']for r in regions}=={'cell:one','cell:two'}
    assert {r['height']['base_z_mm']for r in regions}=={3000,3100}


def test_common_missing_height_groups_only_same_dependency_and_conserves_details(tmp_path):
    job,_,dec,payload=query_case(tmp_path/'f')
    dec['layer_mapping']['A']['height_mm']=None;dec['layer_mapping']['B']['height_mm']=None
    _write(job/'decisions.json',dec)
    blockers=[{'code':'height_requires_confirmation','source_entity_ids':[key]}for key in ('a1','a2','b','o')]
    bind_saved(job,payload,blockers=blockers)
    result=source_report(job,tmp_path/'out')
    causes=result['root_causes'];known=[g for g in causes['groups']if g['cause_status']!='unknown']
    assert len(known)==2
    a=next(g for g in known if g['cause']['path']==['layer_mapping','A','height_mm'])
    b=next(g for g in known if g['cause']['path']==['layer_mapping','B','height_mm'])
    assert a['source_entity_ids']==['a1','a2']and a['common_cause_proven']
    assert b['source_entity_ids']==['b']and b['cause']!=a['cause']
    assert any(g['cause_status']=='unknown'and'o'in g['source_entity_ids']for g in causes['groups'])
    assert sorted(i for g in causes['groups']for i in g['issue_indices'])==list(range(len(result['issues'])))
    assert sum(g['issue_count']for g in causes['groups'])==len(result['issues'])


def test_pending_query_and_compact_summary_do_not_build_or_hide_full_evidence(tmp_path,capsys):
    from dwg_semantic.sync import main
    job,_,dec,payload=query_case(tmp_path/'f')
    dec['layer_mapping']['A']['height_mm']=None;_write(job/'decisions.json',dec);bind_saved(job,payload)
    with patch('dwg_semantic.base_assembly.assemble_building_base') as recipe, \
         patch('dwg_semantic.classifier.attach_automatic_plan') as recognition:
        assert main(['source-report',str(job),'--output',str(tmp_path/'out'),'--layer','A','--diagnostic-base','--summary'])==0
    summary=json.loads(capsys.readouterr().out)
    assert recipe.call_count==recognition.call_count==0
    assert summary['cause_summary']['proven_group_count']>=1 and summary['query_counts']['selected_source_count']==2
    assert 'issues'not in summary and 'cause_groups'in summary
    assert (tmp_path/'out/relations.json').is_file()and(tmp_path/'out/root-causes.json').is_file()


def test_boundary_mapping_is_distinct_from_components_and_unknown_targets(tmp_path):
    job,_,_,payload=query_case(tmp_path/'f')
    cla=_read(job/'classification.json')
    cla['automatic_plan']['facade_systems'][0]['bay_air_regions']=[{'id':'air:one','source_entity_ids':['a1']}]
    _write(job/'classification.json',cla)
    record=payload['final_source_accounting']['records'][0]
    record.update(component_or_boundary_ids=['air:one'],status='non_material_boundary_reference')
    bind_saved(job,payload)
    source_report(job,tmp_path/'boundary',source_ids=['a1'])
    row=_read(tmp_path/'boundary/source-evidence.json')['records'][0]
    assert row['representation_refs']==[{'kind':'boundary','system_id':'facade:one','boundary_id':'air:one'}]
    record['component_or_boundary_ids']=['unknown-target'];bind_saved(job,payload)
    source_report(job,tmp_path/'unknown',source_ids=['a1'])
    row=_read(tmp_path/'unknown/source-evidence.json')['records'][0]
    assert row['coverage']['status']=='unavailable'and row['coverage']['uncovered_length_mm']is None


def test_missing_host_and_height_relations_are_not_guessed(tmp_path):
    job,_,_,payload=query_case(tmp_path/'f')
    payload['opening_audit'][0].pop('host_ids');payload['opening_audit'][0].pop('height_mm')
    bind_saved(job,payload)
    source_report(job,tmp_path/'missing',source_ids=['o'])
    relations=_read(tmp_path/'missing/relations.json')
    assert any(r['field']=='host_ids'for r in relations['unresolved'])
    assert any(r['field']=='height_bounds'for r in relations['unresolved'])
    opening=next(n for n in relations['nodes']if n['ref']['kind']=='opening')
    assert opening['height']['top_z_mm']is None
    payload.pop('opening_audit');bind_saved(job,payload)
    source_report(job,tmp_path/'noaudit',source_ids=['o'])
    assert any(r['reason']=='opening_audit_missing'for r in _read(tmp_path/'noaudit/relations.json')['unresolved'])


def test_remainders_follow_layer_candidate_and_instance_selectors(tmp_path):
    job,doc,_,_=query_case(tmp_path/'f')
    for name,selection,expected in [('layer',{'layers':['B']},set()),
        ('candidate',{'candidate_ids':['candidate:a1']},{'a1'}),
        ('instance',{'instance_refs':[{'source_file':doc['intake']['source_path'],'instance_path':'assembly/two'}]},set())]:
        source_report(job,tmp_path/name,**selection)
        assert {r['source_entity_id']for r in _read(tmp_path/name/'remainders.json')['records']}==expected


def test_same_issue_code_does_not_merge_different_missing_hosts(tmp_path):
    job,_,_,payload=query_case(tmp_path/'f')
    payload['opening_audit'][0]['host_ids']=['missing:one','missing:two']
    blockers=[{'code':'opening_host_unknown','field':'decisions.opening_patches[0].host_ids','component_id':key}
        for key in ('missing:one','missing:one','missing:two')]
    bind_saved(job,payload,blockers=blockers)
    result=source_report(job,tmp_path/'out',source_ids=['o'])
    groups=[g for g in result['root_causes']['groups']if g['cause_status']!='unknown']
    assert len(groups)==2
    assert {g['cause']['component_id']for g in groups}=={'missing:one','missing:two'}
    assert sorted(g['issue_count']for g in groups)==[1,2]


def test_current_issues_do_not_turn_an_existing_source_into_a_missing_dependency(tmp_path):
    job,_,_,payload=query_case(tmp_path/'f')
    bind_saved(job,payload,blockers=[{'code':'source_id_unknown','source_entity_ids':['b']}])
    result=source_report(job,tmp_path/'out')
    assert result['root_causes']['groups'][0]['cause_status']=='unknown'


def test_duplicate_accounting_is_unavailable_and_ambiguous_handle_does_not_decide_role(tmp_path):
    job,_,dec,payload=query_case(tmp_path/'f')
    payload['final_source_accounting']['records'].append(deepcopy(payload['final_source_accounting']['records'][0]))
    dec['object_overrides']={'H':{'category':'reference','reason':'ambiguous legacy handle'}}
    _write(job/'decisions.json',dec);bind_saved(job,payload)
    source_report(job,tmp_path/'out',source_ids=['a1'])
    row=_read(tmp_path/'out/source-evidence.json')['records'][0]
    assert row['coverage']['reason']=='ambiguous_source_accounting_records'
    assert row['decision']['category']=='architectural_wall'and row['decision']['ambiguous_handle_override_ignored']


@pytest.mark.parametrize('value',[False,-10,'unknown'])
def test_invalid_height_is_not_proven_to_be_a_shared_missing_input(tmp_path,value):
    job,_,dec,payload=query_case(tmp_path/'f')
    dec['layer_mapping']['A']['height_mm']=value;_write(job/'decisions.json',dec)
    bind_saved(job,payload,blockers=[{'code':'height_requires_confirmation','source_entity_ids':['a1','a2']}])
    result=source_report(job,tmp_path/'out',layers=['A'])
    assert result['root_causes']['proven_group_count']==0
    rows=_read(tmp_path/'out/source-evidence.json')['records']
    assert all(r['decision']['height_value_state']=='invalid'for r in rows if r['selection']=='direct')


@pytest.mark.parametrize('reason',['reference','derived_roof'])
def test_height_is_not_a_proven_missing_input_when_current_validator_does_not_require_it(tmp_path,reason):
    job,_,dec,payload=query_case(tmp_path/'f')
    dec['layer_mapping']['A']['height_mm']=None
    if reason=='reference':dec['layer_mapping']['A'].update(category='reference',reason='explicit reference scope')
    else:
        from dwg_semantic.modeling_standard import FIXED
        dec['modeling_standard']=deepcopy(FIXED)
    _write(job/'decisions.json',dec)
    bind_saved(job,payload,blockers=[{'code':'height_requires_confirmation','source_entity_ids':['a1','a2']}])
    result=source_report(job,tmp_path/'out',layers=['A'])
    assert result['root_causes']['proven_group_count']==0
