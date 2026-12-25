"""Eight bounded L2/L3 cases through prepare-base and sync's formal consumers.

CAD observations and RPC geometry reads are explicit substitutes. No native app,
real approval, apply, SKP, drawing edit, or hand-injected new contract is used.
"""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest
from shapely.geometry import Polygon,box
from shapely.ops import unary_union

from dwg_semantic import default_rules_path
from dwg_semantic.base_assembly import prepare_base_job
from dwg_semantic.classifier import classify_document,load_rules
from dwg_semantic.component_assembly import container_name,container_proof
from dwg_semantic.intake import _provenance,extract_document
from dwg_semantic.pipeline import inventory_layers
from dwg_semantic.plan_recognition import recognize_plan
from dwg_semantic.shared_geometry_contract import CLOSED_PROFILES
from dwg_semantic.canonical_arrangement import digest
from dwg_semantic.sync import main
from dwg_semantic.sync_decisions import initial_binding
from dwg_semantic.workflow_io import _read,_write,digest_file
from test_automatic_plan_recognition import rect
from test_common_arrangement_sync import selected_native,current_native
from test_route_preflight import bind_intent, evidence, route_inputs
from test_source_construction import live
from test_source_construction_partial import plan_cli
from test_sync_cli import read_plan
from test_sync_decisions import approve_fixture


def fixture(root,*,window=False,override_cm=False,native_insunits=4,extra_host=False,opening_right=2040,paired=False):
    root.mkdir(parents=True,exist_ok=True)
    source=root/'synthetic.dwg';source.write_bytes(b'Generic closed-profile constructor substitute, not native DWG')
    shapes=[rect('host','A-WALL',170,310,4670,490),
            rect('opening','A-WINDOW-PLAN' if window else 'A-DOOR-PLAN',1170,260,opening_right,540),
            rect('far','A-WALL',16000,310,19300,490)]
    if paired:
        assert window
        shapes=[rect('host','A-WALL',0,0,6000,200),
                rect('opening','A-WINDOW-PLAN',3300,0,4500,200),
                rect('door','A-DOOR-PLAN',1000,0,1900,200),
                rect('far','A-WALL',16000,0,19000,200)]
    if extra_host:shapes.insert(2,rect('host-return','A-WALL',3970,490,4150,2990))
    for row in shapes:
        row['source_file']=str(source)
        row['vertices_world']=row.pop('vertices')
    doc={'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm','input_units':'mm','scale_to_mm':1,'dependencies':[]},
         'database':{'filename':str(source),'insunits':native_insunits},'entities':shapes,'resolved_instances':[]}
    if override_cm:
        raw=deepcopy(doc);raw.pop('intake');raw['database']['insunits']=0
        for row in raw['entities']:
            for p in row['vertices_world']:
                for axis in ('x','y','z'):p[axis]/=10
        with patch('dwg_semantic.intake._autocad_extract',return_value=(raw,'synthetic-native-read')):
            doc=extract_document(source,output_dir=root/'intake',backend='autocad',unit='cm')
        assert not doc['intake']['blockers'],doc['intake']['blockers']
        assert 'explicit_input_unit=cm; metadata_unit=unspecified'in doc['intake']['warnings']
    _provenance(doc,source,digest_file(source),[])
    rules=load_rules(default_rules_path())
    classification=classify_document(doc,rules)
    assembly={'schema':'dwg-component-assembly-v1','id':'test-wing','name':'Test wing'}
    decisions={'source_sha256':digest_file(source),'source_tag_policy':'effective','layer_mapping':{
        'A-WALL':{'category':'architectural_wall','base_z_mm':0,'height_mm':3200 if paired else 3370,'footprint_confirmed':True,'component_assembly':assembly},
        shapes[1]['layer']:{'category':'opening','base_z_mm':900 if paired else 830 if window else 0,'height_mm':1200 if paired else 1470 if window else 2130,'footprint_confirmed':True}}}
    if paired:decisions['layer_mapping']['A-DOOR-PLAN']={'category':'opening','base_z_mm':0,'height_mm':2100,'footprint_confirmed':True}
    job=root/'job'
    for name,value in [('document.json',doc),('rules.json',rules),('classification.json',classification),
        ('decisions.json',decisions),('layers.json',inventory_layers(doc,classification)),('job.json',{})]:_write(job/name,value)
    out=job/'prepared-building-base.plan.json'
    result=prepare_base_job(job,out)
    assert result['status']=='ready_for_review',result
    base=_read(out)
    assert not base['blockers'],base['blockers']
    c={'source':source,'doc':doc,'rules':rules,'decisions':_read(job/'decisions.json'),'classification':_read(job/'classification.json'),'job':job,'base':base}
    state=live(c,base)
    state['native_mesh_conditioning_version']='1.0'
    state['read_stats']={'geometry_scope':'whole_model','inventory_mode':'synthetic_complete_read'}
    state['references']=[{'entity_id':'reference:'+str(i),'group_id':r['id'],'provenance':deepcopy(r),'category':r['category']}for i,r in enumerate(base['references'])]
    state['root']['decision_context']=initial_binding(doc,c['decisions'])
    proof=base['groups'][0]
    state['containers']=[{'entity_id':'entity:20','name':container_name(proof),'component_assembly':container_proof(proof),'locked':False}]
    c['state']=state
    approve_fixture(job)  # Existing isolated test-record fixture; no approve command.
    return c


def changed(c,*,ambiguous=False):
    doc=deepcopy(c['doc'])
    for row in doc['entities']:
        if row['handle']in ('host','opening'):
            right=max(p['x']for p in row['vertices_world'])
            for p in row['vertices_world']:
                if p['x']==right:p['x']+=205 if row['handle']=='host' else 125
    if ambiguous:
        wall=next(r for r in doc['entities']if r['handle']=='host')
        for p in wall['vertices_world']:p['y']+=2500
    return doc


def selection(doc,*,missing=False):
    current=deepcopy(doc);current['entities']=[r for r in current['entities']if r['handle']in ('host','door') or (r['handle']=='opening'and not missing)]
    observed=selected_native(current)
    factor=doc['intake']['scale_to_mm']
    for obj in observed['objects']:
        geometry=obj['geometry']
        geometry['Coordinates']=[v/factor for v in geometry['Coordinates']]
        geometry['Elevation']/=factor
        geometry['Length']/=factor
        geometry['Area']/=factor**2
        for field in ('minimum','maximum'):
            obj['bounding_box'][field]=[v/factor for v in obj['bounding_box'][field]]
    observed['context']['insertion_units_code']=doc['database']['insunits']
    return observed


def local(c,doc,out,capsys,*,missing=False):
    return plan_cli(c,selection(doc,missing=missing),out,capsys)


def whole(c,doc,out,capsys):
    observed=current_native(doc)
    observed['native_extract']['database']['insunits']=doc['database']['insunits']
    empty={'success':True,'status':'EMPTY_SELECTION','observed_at_utc':observed['observed_at_utc'],
        'document':{'path':str(c['source'])},'selection_source':'PickfirstSelectionSet',
        'selection_count':0,'returned_count':0,'objects':[],'truncated':False}
    _write(out.with_suffix('.empty.json'),empty);_write(out.with_suffix('.cad.json'),observed)
    state = bind_intent(c['job'], deepcopy(c['state']))
    route = evidence({'source': c['source'], 'state': state,
                      **route_inputs(c['source'], state, empty)})
    with patch('dwg_semantic.sync.bridge_operations.inspect_active_white_model',return_value=state), \
         patch('dwg_semantic.cad_model.capture_model',side_effect=AssertionError('Provided synthetic complete source observation')):
        code=main(['plan',str(c['job']),'--selection-json',str(out.with_suffix('.empty.json')),
            '--cad-model-json',str(out.with_suffix('.cad.json')),'--output',str(out), *route])
    captured=capsys.readouterr()
    result=json.loads(captured.err or captured.out)
    return code,result,read_plan(out)if out.is_file()else None


def occupancy(rows,z):
    return unary_union([Polygon(r.get('outer',r.get('footprint',{}).get('outer')),r.get('holes',r.get('footprint',{}).get('holes',[])))
        for r in rows if r['base_z_mm']<=z<r['base_z_mm']+r['height_mm']])


def after_rows(c,plan):
    removed={r['entity_id']for r in plan['targets']}
    return [r for r in c['state']['entities']if r['entity_id']not in removed]+plan['create']


def test_prepare_base_serializes_actual_closed_sources_and_complete_vertical_family(tmp_path):
    c=fixture(tmp_path)
    near=[r for r in c['base']['groups']if r.get('opening_ids')]
    assert len(near)==3 and {r['opening_part_role']for r in near}=={'side','lintel'}
    opening=next(e for e in c['doc']['entities']if e['handle']=='opening')
    for row in near:
        contract=row['source_planar_contract']
        assert contract['method']==CLOSED_PROFILES
        assert type(contract['native_insunits'])is int and contract['native_insunits']==4
        assert opening['entity_id']in contract['source_entity_ids']
        assert contract['source_entities'][opening['entity_id']]==opening
        assert contract['opening_bindings'][0]['base_z_mm']==0
        assert contract['opening_bindings'][0]['top_z_mm']==2130
        assert contract['rules_sha256']and contract['generator_sha256']and contract['decision_bindings_sha256']
        assert row['component_assembly']['id']=='test-wing'
    assert all('base_z_mm' not in b for r in c['classification']['automatic_plan']['wall_materials']
        for b in r.get('source_planar_contract',{}).get('opening_bindings',[]))
    assert not list(tmp_path.rglob('*.skp'))


def test_changed_native_wall_and_closed_door_local_whole_and_full_replay_agree(tmp_path,capsys):
    from dwg_semantic.base_assembly import assemble_building_base
    c=fixture(tmp_path);doc=changed(c)
    code,result,plan,requests,calls=local(c,doc,tmp_path/'local.json',capsys)
    assert code==0,result
    assert calls==['health','inspect_white_model_local']and len(requests)==1
    code,result,global_plan=whole(c,doc,tmp_path/'whole.json',capsys)
    assert code==0,result
    auto=recognize_plan(doc,c['rules'])
    full,_=assemble_building_base(doc,{'automatic_plan':auto},c['decisions'])
    assert not full['blockers'],full['blockers']
    for z in (100,2129,2130,3369):
        actual=occupancy(after_rows(c,plan),z)
        assert actual.symmetric_difference(occupancy(after_rows(c,global_plan),z)).area<1e-6
        assert actual.symmetric_difference(occupancy(full['groups'],z)).area<1e-6
    assert occupancy(after_rows(c,plan),100).intersection(box(1170,310,2165,490)).area<1e-6
    assert all(r['parent_entity_id']=='entity:20' and r['tag']=='A-WALL' for r in plan['create'])
    far=next(r['entity_id']for r in c['state']['entities']if not r['provenance'].get('opening_ids'))
    assert far not in {r['entity_id']for r in plan['targets']}
    assert not list(tmp_path.rglob('*.skp'))


def test_same_approved_contract_rejects_missing_opening_with_exact_source_id(tmp_path,capsys):
    c=fixture(tmp_path);doc=changed(c)
    before=deepcopy(c['state'])
    code,result,plan,_,_=local(c,doc,tmp_path/'missing.json',capsys,missing=True)
    opening=next(e['entity_id']for e in c['doc']['entities']if e['handle']=='opening')
    assert code==2 and plan is None and opening in result['message'],result
    code,result,plan,_,_=local(c,doc,tmp_path/'complete.json',capsys)
    assert code==0 and plan['status']=='ready_to_apply',result
    assert c['state']==before


def test_window_keeps_actual_sill_head_lintel_parent_and_source_on_replay(tmp_path,capsys):
    c=fixture(tmp_path,window=True);doc=changed(c)
    code,result,plan,_,_=local(c,doc,tmp_path/'window.json',capsys)
    assert code==0,result
    rows=after_rows(c,plan);cut=box(1170,310,2165,490)
    assert occupancy(rows,829).intersection(cut).area==pytest.approx(cut.area)
    assert occupancy(rows,830).intersection(cut).area<1e-6
    assert occupancy(rows,2299).intersection(cut).area<1e-6
    assert occupancy(rows,2300).intersection(cut).area==pytest.approx(cut.area)
    assert all(r['provenance']['component_assembly']['id']=='test-wing' for r in plan['create'])
    assert all(r['provenance'].get('source_planar_contract')for r in plan['create'])


def test_wall_extension_with_sequential_door_window_cuts_keeps_each_actual_cap(tmp_path,capsys):
    c=fixture(tmp_path,window=True,paired=True);doc=deepcopy(c['doc'])
    old_sill=next(r for r in c['state']['entities']if r['provenance'].get('opening_part_role')=='sill')
    assert len(old_sill['provenance']['opening_ids'])==2
    for point in next(e for e in doc['entities']if e['handle']=='host')['vertices_world']:
        if point['x']==6000:point['x']=6300
    before=deepcopy(c['state'])
    code,result,plan,_,_=local(c,doc,tmp_path/'paired-local.json',capsys)
    assert code==0,result
    rows=after_rows(c,plan)
    for z in (0,899,900,2099,2100,3199):
        expected=box(0,0,6300,200)
        if z<2100:expected=expected.difference(box(1000,0,1900,200))
        if 900<=z<2100:expected=expected.difference(box(3300,0,4500,200))
        assert occupancy(rows,z).intersection(box(0,0,6300,200)).symmetric_difference(expected).area<1e-6
    far={r['entity_id']for r in before['entities']if not r['provenance'].get('opening_ids')}
    assert far and not far.intersection(r['entity_id']for r in plan['targets'])
    assert c['state']==before
    keys={e['entity_id']for e in c['doc']['entities']if e['handle']in ('host','door','opening')}
    assert all(set(r['provenance']['source_planar_contract']['source_entity_ids'])==keys and r['tag']=='A-WALL'and r['parent_entity_id']=='entity:20'for r in plan['create'])


@pytest.mark.parametrize('damage',['missing','duplicate','unknown_opening','duplicate_opening_id','inherited_overlap','wrong_cap'])
def test_sequential_cap_lineage_still_rejects_missing_ambiguous_or_unproven_old_leaf(damage):
    from dwg_semantic.model_sync import _leaf_binding
    shape=box(3300,0,4500,200)
    proof={'opening_part_role':'sill','opening_ids':['door','window']}
    member={'entity_id':'entity:old-sill','base_z_mm':0,'height_mm':900,'provenance':proof}
    members=[member];recipes=[(shape,0,900)]
    regions=[('door',box(1000,0,1900,200),0,2100),('window',shape,900,2100)]
    prior=list(regions)
    if damage=='missing':members=[];recipes=[]
    elif damage=='duplicate':members.append(deepcopy(member));members[1]['entity_id']='entity:second';recipes.append(recipes[0])
    elif damage=='unknown_opening':proof['opening_ids'].append('foreign-source-opening')
    elif damage=='duplicate_opening_id':proof['opening_ids'].append('window')
    elif damage=='inherited_overlap':prior[0]=('door',shape,0,2100)
    elif damage=='wrong_cap':member['height_mm']=800;recipes[0]=(shape,0,800)
    with pytest.raises(ValueError,match='窗台替換缺少唯一'):
        _leaf_binding(shape,0,900,members,recipes,0,regions,prior)


def test_source_unit_instance_and_precision_changes_cannot_reuse_closed_contract(tmp_path,capsys):
    for mutation in ('source','units','instance','precision','clearance'):
        c=fixture(tmp_path/mutation);doc=changed(c);observed=selection(doc)
        if mutation=='source':observed['document']['path']=str(tmp_path/'other.dwg')
        if mutation=='units':observed['context']['insertion_units_code']=5
        if mutation=='instance':c['doc']['entities'][0]['instance_path']='different-instance';_write(c['job']/'document.json',c['doc']);approve_fixture(c['job'])
        if mutation=='precision':
            for r in c['state']['entities']:
                if r['provenance'].get('source_planar_contract'):r['provenance']['source_planar_contract']['precision_mm']*=2
        if mutation=='clearance':
            for r in c['state']['entities']:
                contract=r['provenance'].get('source_planar_contract')
                if contract:
                    contract['opening_bindings'][0]['top_z_mm']+=11
                    contract['decision_bindings_sha256']=digest([contract['material_vertical_intent'],contract['opening_bindings']])
        code,result,plan,_,_=plan_cli(c,observed,c['job']/'must-refuse.json',capsys)
        assert code==2 and plan is None,result
    c=fixture(tmp_path/'override',override_cm=True);doc=changed(c);observed=selection(doc)
    contract=next(g['source_planar_contract']for g in c['base']['groups']if g.get('source_planar_contract'))
    assert contract['source_manifest']['input_units']=='cm'and contract['source_manifest']['scale_to_mm']==10
    assert type(contract['native_insunits'])is int and contract['native_insunits']==0
    assert observed['context']['insertion_units_code']==0
    raw=observed['objects'][0]['geometry']['Coordinates']
    source=next(e for e in doc['entities']if e['handle']=='host')
    assert [v*10 for v in raw]==[p[axis]for p in source['vertices_world']for axis in ('x','y')]
    code,result,plan,_,_=plan_cli(c,observed,c['job']/'override-valid.json',capsys)
    assert code==0 and plan['status']=='ready_to_apply',result
    messages={'override_positive':{'code':code,'result':result,'native_host_coordinates':raw}}
    for label,value in (('metadata_drift',4),('bool_is_not_zero',False)):
        current=selection(doc);current['context']['insertion_units_code']=value
        code,result,plan,_,_=plan_cli(c,current,c['job']/(label+'.json'),capsys)
        assert code==2 and plan is None and 'INSUNITS'in result['message'],result
        messages[label]={'code':code,'result':result}
    missing=fixture(tmp_path/'missing-native-evidence',native_insunits=None)
    code,result,plan,_,_=local(missing,changed(missing),missing['job']/'missing-baseline.json',capsys)
    assert code==2 and plan is None and 'original native INSUNITS metadata is unavailable'in result['message'],result
    messages['missing_original_evidence']={'code':code,'result':result}
    _write(c['job']/'override-unit-results.json',messages)


def test_changed_closed_opening_without_unique_current_host_stops(tmp_path,capsys):
    c=fixture(tmp_path);code,result,plan,_,_=local(c,changed(c,ambiguous=True),tmp_path/'host-gap.json',capsys)
    assert code==2 and plan is None and ('host'in result['message']or'ownership'in result['message']),result


def test_legacy_split_wall_is_not_upgraded_or_historical_approval_changed(tmp_path,capsys):
    c=fixture(tmp_path)
    for r in c['state']['entities']:r['provenance'].pop('source_planar_contract',None)
    approval=(c['job']/'approval.json').read_bytes();state=deepcopy(c['state'])
    code,result,plan,_,_=local(c,changed(c),tmp_path/'legacy.json',capsys)
    assert code==2 and plan is None,result
    assert c['state']==state and (c['job']/'approval.json').read_bytes()==approval
    assert not any(r['provenance'].get('source_planar_contract')for r in c['state']['entities'])


def test_existing_directed_line_strip_uses_its_original_formal_partial_route(tmp_path,capsys):
    from test_source_construction import case
    from test_source_construction_partial import freeze_fixture,observation
    c=freeze_fixture(case(tmp_path));selection=observation(c,changed=True)
    code,result,plan,_,_=plan_cli(c,selection,tmp_path/'line-strip.json',capsys)
    assert code==0 and plan['create'][0]['provenance']['source_construction']['method']=='directed_line_strip_v1',result
