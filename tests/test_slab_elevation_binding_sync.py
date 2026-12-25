"""Three bounded SSL groups using source-only data and current producers.

The recorded geometry is re-identified to an isolated synthetic source. No
native proof, observation time, real approval, RPC, DWG/SKP write or apply is
reused. Only the create/remove/reuse native-write adapter is substituted.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json,os
from pathlib import Path

import pytest
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from dwg_semantic import default_rules_path
from dwg_semantic.base_assembly import prepare_base_job, assemble_building_base
from dwg_semantic.classifier import classify_document, load_rules
from dwg_semantic.component_assembly import container_name, container_proof
from dwg_semantic.intake import _provenance, _canonical_points, _scale_geometry
from dwg_semantic.modeling import model_entities
from dwg_semantic.model_sync import _index, build_model_sync_plan
from dwg_semantic.modeling_standard import finish_composition, enforce_standard_payload
from dwg_semantic.pipeline import inventory_layers
from dwg_semantic.plan_recognition import recognize_plan
from dwg_semantic.shared_geometry_contract import build_local_contract_plan
from dwg_semantic.slab_modeling import prepare_slabs
from dwg_semantic.slab_workflow import compose_slab_payload
from dwg_semantic.slab_sync import _row, triangles, plan_slabs, validate_slab_rows
from dwg_semantic.live_repair import LiveRepairError
from dwg_semantic.sync_decisions import initial_binding
from dwg_semantic.workflow_io import _read, _write, digest_file
from test_common_arrangement_sync import selected_native
from test_source_construction import live, context


def fixture(root):
    data=json.loads((Path(__file__).parent/'fixtures/slab_elevation_source_geometry.json').read_bytes())
    root.mkdir(parents=True,exist_ok=True);source=root/'synthetic.dwg'
    source.write_bytes(b'Offline SSL sequential source fixture; not a native DWG')
    fingerprint=digest_file(source);old=data['original_source_sha256']
    def remap(v):
        if isinstance(v,str):return v.replace(data['original_source_path'],str(source)).replace(old,fingerprint).replace(old[:16],fingerprint[:16])
        if isinstance(v,list):return [remap(x)for x in v]
        if isinstance(v,dict):return {remap(k):remap(x)for k,x in v.items()}
        return v
    doc=remap(data['B_document']);dec=remap(data['decisions'])
    doc['intake'].update(source_path=str(source),source_sha256=fingerprint,backend='synthetic_offline_source_fixture')
    _provenance(doc,source,fingerprint,[])
    w=remap(data['W_native_geometry']);w=_canonical_points(_scale_geometry(w,1))
    w.update(intake=deepcopy(doc['intake']),units='mm');_provenance(w,source,fingerprint,[])
    key=lambda handle:next(e['entity_id']for e in doc['entities']if e['handle']==handle)
    dec['slabs']['annotation_bindings']=[{'id':'roof-ssl-top','source_entity_id':key('8E'),
        'token_kind':'elevation','token_index':0,'target_surface':'structural_top',
        'target_field':'default_top_z_mm','reference_surface':'source_datum',
        'source_to_model_z_offset_mm':0,'unit':'m','applies_to_system_id':'near-roof',
        'policy':'follow_source','basis':'source_explicit','reason':'Explicit structural SSL meters, datum0 and this slab owner; isolated fixture intent, not human approval'}]
    rules=load_rules(default_rules_path())
    classification=classify_document(doc,rules);job=root/'job'
    for name,value in [('document.json',doc),('rules.json',rules),('classification.json',classification),
                       ('decisions.json',dec),('layers.json',inventory_layers(doc,classification)),('job.json',{})]:_write(job/name,value)
    result=prepare_base_job(job,job/'prepared-building-base.plan.json')
    assert result['status']=='ready_for_review',result
    base=_read(job/'prepared-building-base.plan.json');assert not base['blockers'],base['blockers']
    c={'source':source,'doc':doc,'W':w,'rules':rules,'decisions':_read(job/'decisions.json'),
       'classification':_read(job/'classification.json'),'job':job,'base':base,'key':key}
    base=finish_composition(compose_slab_payload(base,doc,c['classification'],c['decisions']),c['decisions'])
    base=enforce_standard_payload(doc,base,c['decisions'],c['classification'])
    assert not base['blockers'],base['blockers'];c['base']=base
    _write(job/'decisions.json',c['decisions'])
    state=live(c,base);state['native_mesh_conditioning_version']='1.0'
    state['root'].update(modeling_standard=deepcopy(base['modeling_standard']),
        fixed_standard_audit=deepcopy(base['fixed_standard_audit']),decision_context=initial_binding(doc,c['decisions']))
    state['containers']=[];parents={}
    for g in base['groups']:
        name=container_name(g)if g.get('component_assembly')else g['category']
        if name not in parents:
            parent='entity:'+str(2000+len(parents));parents[name]=parent
            row={'entity_id':parent,'parent_entity_id':state['root']['entity_id'],'name':name,'locked':False}
            if g.get('component_assembly'):row['component_assembly']=container_proof(g)
            state['containers'].append(row)
    for row in state['entities']:
        g=row['provenance'];row['parent_entity_id']=parents[container_name(g)if g.get('component_assembly')else g['category']]
    state['protected_entities']=[]
    for n,g in enumerate(base['groups']):
        if g['category']!='slab':continue
        row=_row(g,None,parents['slab']);row.update(entity_id='entity:'+str(100+n),signature='slab-fixture-'+str(n),
            manifold=True,locked=False,nested_geometry=False,triangles_mm=triangles(row),volume_mm3=g['volume_mm3'])
        state['protected_entities'].append(row)
    state['entities']=[r for r in state['entities']if r['category']!='slab']
    state['references']=[{'entity_id':'reference:'+str(i),'group_id':g['id'],'category':g['category'],'provenance':deepcopy(g)}for i,g in enumerate(base['references'])]
    state['read_stats']={'geometry_scope':'whole_model','inventory_mode':'explicit_source_fixture_native_read_substitute',
        'geometry_groups':len(base['groups']),'reference_groups':len(base['references'])}
    c['state']=state;return c


def observation(c,doc):
    # Fresh timestamps describe this synthetic transport only, never the recorded
    #31 observation. The fixture does not edit that original source file/time.
    raw={k:deepcopy(v)for k,v in doc.items()if k not in ('intake','units')}
    raw['schema']='dwg-native-extract-v3';raw['database'].update(filename=str(c['source']),insunits=4)
    return {'schema':'dwg-cad-model-snapshot-v1','success':True,'complete':True,'truncated':False,
        'observed_at_utc':datetime.now(timezone.utc).isoformat(),
        'document':{'path':str(c['source']),'fingerprint_guid':'isolated-synthetic-SSL-source'},
        'scope':'complete_database_including_definitions_and_placed_instances','selection_source':'Editor.SelectImplied',
        'selection_count':0,'entity_count':len(raw['entities']),'resolved_instance_count':len(raw.get('resolved_instances',[])),
        'native_extract':raw,'reader':'explicit_synthetic_fixture_not_native_or_fresh_recorded_data'}


def applied(state,plan):
    removed={r['entity_id']for r in plan['targets']};result=deepcopy(state)
    for field in ('entities','protected_entities'):result[field]=[r for r in result[field]if r['entity_id']not in removed]
    first=max(int(r['entity_id'].split(':')[1])for field in ('entities','protected_entities')for r in state[field])+100
    for n,r in enumerate(plan['create']):
        row={**deepcopy(r),'entity_id':'entity:'+str(first+n),'signature':'substitute-'+str(first+n),
             'manifold':True,'locked':False,'nested_geometry':False,'volume_mm3':r['mesh']['expected_volume_mm3']}
        if r['category']=='slab':row['triangles_mm']=triangles(r)
        result['protected_entities'if r['category']=='slab'else'entities'].append(row)
    return result


def local(c):
    doc=deepcopy(c['doc']);changed={e['handle']:e for e in c['W']['entities']if e['handle']in ('82','86')}
    doc['entities']=[deepcopy(changed.get(e['handle'],e))for e in doc['entities']]
    selected={**doc,'entities':[e for e in doc['entities']if e['handle']in ('82','86')],'resolved_instances':[]}
    selection=selected_native(selected);selection['context']['insertion_units_code']=4
    state=deepcopy(c['state']);state['entities']=[r for r in state['entities']if c['key']('82')in r['provenance'].get('source_entity_ids',[])]
    state['references']=[];state['protected_entities']=[r for r in state['protected_entities']if r['provenance']['slab_system_id']!='far-roof']
    ids=sorted(r['entity_id']for r in state['entities']);protected=sorted(r['entity_id']for r in state['protected_entities'])
    state['local_read']={'schema':'dwg-skp-local-read-v1','bounds_xy_mm':[2500,4300,14100,13750],
        'inventory_sha256':'a'*64,'entity_ids':ids,'protected_entity_ids':protected}
    state['read_stats'].update(geometry_scope='local',reference_groups=8)
    plan=build_local_contract_plan(c['doc'],selection,state,action='replace_from_cad',context=context(c))
    assert plan['status']=='ready_to_apply'and len(plan['targets'])==len(plan['create'])==2
    c['state']=applied(c['state'],plan);return doc,plan


def material(rows,z):
    return unary_union([Polygon(r.get('outer',r.get('footprint',{}).get('outer')),r.get('holes',r.get('footprint',{}).get('holes',[])))
        for r in rows if r['base_z_mm']<=z<r['base_z_mm']+r['height_mm']])

def export_guard_fixture(name,plan,snapshot):
    directory=os.environ.get('DWG_TEST_FIXED_GUARD_FIXTURES')
    if directory:
        path=Path(directory);path.mkdir(parents=True,exist_ok=True)
        with(path/(name+'.json')).open('x',encoding='utf-8')as stream:
            json.dump({'evidence_kind':'current_official_producer_explicit_read_write_substitute_not_native_apply',
                       'plan':plan,'snapshot':snapshot},stream,ensure_ascii=False,indent=2)

def assert_leaf_lineage(before,plan):
    actual={r['group_id']:r for r in before['entities']}
    targets={r['entity_id']for r in plan['targets']}
    sills={r['group_id']for r in before['entities']if r['provenance'].get('opening_part_role')=='sill'}
    for row in plan['create']:
        proof=row['provenance'];role=proof.get('opening_part_role')
        if not role:continue
        cut=box(4640,5600,5820,5860)if row['base_z_mm']==2240 else box(9250,5600,10570,5860)
        if role=='lintel':
            assert row['base_z_mm']in (2240,2480)
            assert Polygon(row['footprint']['outer']).symmetric_difference(cut).area<1e-6
        else:assert role=='side'and row['base_z_mm']==0 and row['height_mm']==4530
        replaced=proof['live_repair_replaced_group_ids'];assert len(replaced)==1
        old=actual[replaced[0]]
        assert old['entity_id']in targets and old['provenance']['opening_part_role']==role
        assert proof['opening_ids']==old['provenance']['opening_ids']
        assert row['parent_entity_id']==old['parent_entity_id']and row['tag']==old['tag']
        assert Polygon(row['footprint']['outer']).intersection(Polygon(old['footprint']['outer'])).area>0
        assert not(sills&set(replaced))
    assert all(actual[k]['entity_id']not in targets for k in sills)


def assert_matrix(c,state,*,W=False,L=False):
    rows=state['entities'];slabs={r['provenance']['slab_system_id']:r for r in state['protected_entities']}
    assert len(rows)+len(slabs)==14 and len(state['references'])==8
    near=[r for r in rows if r['provenance'].get('component_assembly',{}).get('id')=='near-wall-test']
    assert len(near)==7 and len({r['parent_entity_id']for r in near})==1
    assert all(r['tag']=='A-WALL-S'for r in near)
    for name,lo,hi in [('near-floor',-200,0),('far-roof',3970,4170),('near-roof',4530 if W else 4330,4730 if W else 4530)]:
        r=slabs[name];assert (r['base_z_mm'],r['base_z_mm']+r['height_mm'])==(lo,hi)
        assert r['height_mm']==200
        hole=box(10600,11900,11740 if W else 11540,13080)
        expected=box(18100,5100,23500,12200)if name=='far-roof'else box(2500,4300,14100,13750)
        if name=='near-roof':expected=expected.difference(hole)
        assert material([r],(lo+hi)/2).symmetric_difference(expected).area<1e-6
    walls=[r for r in rows if r['category']=='architectural_wall']
    door=box(4640,5600,5820 if L else 5620,5860);window=box(9250,5600,10570,5860)
    assert material(walls,100).intersection(door).area<1e-6
    assert material(walls,2239).intersection(door).area<1e-6
    assert material(walls,2240).intersection(door).area==pytest.approx(door.area)
    assert material(walls,919).intersection(window).area==pytest.approx(window.area)
    assert material(walls,920).intersection(window).area<1e-6
    assert material(walls,2479).intersection(window).area<1e-6
    assert material(walls,2480).intersection(window).area==pytest.approx(window.area)
    assert max(r['base_z_mm']+r['height_mm']for r in near)==(4530 if W else 4330)
    far=[r for r in rows if r['provenance']['source_entity_ids']==[c['key']('85')]]
    assert len(far)==1 and far[0]['height_mm']==3970
    columns=[r for r in rows if r['category']=='column'];assert len(columns)==(2 if W else 1)
    assert {Polygon(r['footprint']['outer']).bounds for r in columns}==({(9900.,8730.,10380.,9240.),(8400.,8730.,8880.,9240.)}if W else{(9900.,8730.,10380.,9240.)})
    assert all(r['height_mm']==(4530 if W else 4330)and r['tag']=='S-COLUMN'for r in columns)
    curtain=next(r for r in rows if r['category']=='curtain')
    assert Polygon(curtain['footprint']['outer']).bounds==(13400.,5900.,13480.,10200. if W else 10800.)
    assert curtain['height_mm']==(4530 if W else 4330)
    assert sum(r['category']=='curtain_accessory'for r in rows)==(0 if W else 1)


def test_original_B_and_typed_binding_reproduce_all_three_legacy_slab_recipes(tmp_path):
    c=fixture(tmp_path);assert_matrix(c,c['state'])
    old=deepcopy(c['decisions']['slabs']);old.pop('annotation_bindings')
    legacy=prepare_slabs(c['doc'],old);typed=prepare_slabs(c['doc'],c['decisions']['slabs'])
    assert not legacy['blockers']and not typed['blockers']and typed['annotation_binding_audit']['all_pass']
    assert [g['faces']for g in legacy['groups']]==[g['faces']for g in typed['groups']]
    state=deepcopy(c['state'])
    for r,g in zip(sorted(state['protected_entities'],key=lambda r:r['group_id']),sorted(legacy['groups'],key=lambda g:g['id'])):
        r['provenance']=deepcopy(g)
    planned=plan_slabs(c['doc'],state,_index(c['doc']),_index(c['doc']),'explicit-offline-test',c['decisions']['slabs'])
    assert not planned['targets']and not planned['create']and len(planned['unchanged'])==3
    record=typed['annotation_binding_audit']['resolved_height_regions'][0]
    assert record['source_value_mm']==4530 and record['value_z_mm']==4530 and record['unit_used']=='m'


def test_post_L_whole_W_then_noop_matches_full_material_Z_tags_sources_and_parent(tmp_path):
    c=fixture(tmp_path);assert_matrix(c,c['state']);L,plan=local(c);assert_matrix(c,c['state'],L=True)
    local_old={r['group_id']:r for r in fixture_local_members(c['base'])}
    for row in plan['create']:
        old=local_old[row['provenance']['live_repair_replaced_group_ids'][0]]
        assert row['provenance']['opening_part_role']==old['opening_part_role']
    pre=deepcopy(c['state'])
    W=build_model_sync_plan(c['doc'],observation(c,c['W']),c['state'],slab_decisions=c['decisions']['slabs'],decision_context=context(c))
    assert W['status']=='ready_to_apply';validate_slab_rows(W);assert_leaf_lineage(pre,W)
    export_guard_fixture('whole-W',W,pre)
    c['state']=applied(c['state'],W);assert_matrix(c,c['state'],W=True,L=True)
    untouched={r['entity_id']for r in pre['entities']+pre['protected_entities']}-{t['entity_id']for t in W['targets']}
    assert all(r in c['state']['entities']+c['state']['protected_entities']for r in pre['entities']+pre['protected_entities']if r['entity_id']in untouched)
    full_decisions=deepcopy(c['decisions'])
    for key in ('prepared_base_height_rules','prepared_categories_by_primary_layer','component_height_rules'):full_decisions.pop(key,None)
    hole=next(e for e in c['W']['entities']if e['handle']=='8C')
    full_decisions['slabs']['systems'][0]['openings'][0]['footprint']={'outer':[[p['x'],p['y']]for p in hole['vertices_world']],'holes':[]}
    classification={'automatic_plan':recognize_plan(c['W'],c['rules'])}
    full,_=assemble_building_base(c['W'],classification,full_decisions)
    full=finish_composition(compose_slab_payload(full,c['W'],classification,full_decisions),full_decisions)
    full=enforce_standard_payload(c['W'],full,full_decisions,classification)
    assert not full['blockers'],full['blockers']
    actual=c['state']['entities']+c['state']['protected_entities'];expected=full['groups']
    def label(r):
        p=r.get('provenance',r);return r['category'],r['tag'],tuple(sorted(p['source_entity_ids']))
    levels=sorted({z for r in actual+expected for z in (r['base_z_mm'],r['base_z_mm']+r['height_mm'])})
    for lo,hi in zip(levels,levels[1:]):
        for key in {label(r)for r in actual+expected}:
            assert material([r for r in actual if label(r)==key],(lo+hi)/2).symmetric_difference(material([r for r in expected if label(r)==key],(lo+hi)/2)).area<1e-6,(key,lo,hi)
    repeat=build_model_sync_plan(c['doc'],observation(c,c['W']),c['state'],slab_decisions=c['decisions']['slabs'],decision_context=context(c))
    assert repeat['status']=='up_to_date'and not repeat['targets']and not repeat['create']
    assert len({r['parent_entity_id']for r in c['state']['entities']if r['provenance'].get('component_assembly')})==1

def fixture_local_members(base):
    return [{**g,'group_id':g['id']}for g in base['groups']]

def test_true_changed_sill_keeps_unique_actual_target_opening_and_cap(tmp_path):
    c=fixture(tmp_path);local(c);before=deepcopy(c['state']);changed=deepcopy(c['W'])
    window=next(e for e in changed['entities']if e['handle']=='87')
    for field in ('vertices','vertices_world'):
        for point in window[field]:
            if point['x']==10570:point['x']+=20
    for field in ('local_extents','world_extents'):window[field]['max']['x']+=20
    for field in ('area','area_world'):window[field]=1340*460
    plan=build_model_sync_plan(c['doc'],observation(c,changed),before,
        slab_decisions=c['decisions']['slabs'],decision_context=context(c))
    originals=[r for r in before['entities']if r['provenance'].get('opening_part_role')=='sill'];assert len(originals)==1
    original=originals[0];sills=[r for r in plan['create']if r['provenance'].get('opening_part_role')=='sill'];assert len(sills)==1
    sill=sills[0];proof=sill['provenance']
    assert proof['live_repair_replaced_group_ids']==[original['group_id']]
    assert proof['opening_ids']==original['provenance']['opening_ids']and proof['opening_ids']
    assert any(r['entity_id']==original['entity_id']for r in plan['targets'])
    assert (sill['base_z_mm'],sill['height_mm'])==(original['base_z_mm'],original['height_mm'])==(0,920)
    assert {p[2]for p in sill['mesh']['vertices']}=={0,920}
    assert Polygon(sill['footprint']['outer']).equals(box(9250,5600,10590,5860))
    assert sill['parent_entity_id']==original['parent_entity_id']and sill['tag']==original['tag']
    assert all(original['group_id']not in r['provenance'].get('live_repair_replaced_group_ids',[])for r in plan['create']if r['category']!='slab'and r is not sill)
    export_guard_fixture('changed-sill',plan,before)


def test_wrong_source_units_unapproved_Z_and_incompatible_recipe_still_refuse(tmp_path):
    c=fixture(tmp_path);baseline=_index(c['doc']);current=_index(c['W'])
    for fault in ('source','unit','datum_Z','target','recipe','missing'):
        config=deepcopy(c['decisions']['slabs']);b=config['annotation_bindings'][0]
        if fault=='source':b['source_entity_id']=c['key']('8F')
        elif fault=='unit':b['unit']='cm'
        elif fault=='datum_Z':b['source_to_model_z_offset_mm']=1
        elif fault=='target':b['target_field']='default_thickness_mm'
        elif fault=='recipe':config['systems'][0]['extent']['outer'][0][0]-=10
        elif fault=='missing':config.pop('annotation_bindings')
        with pytest.raises(LiveRepairError):plan_slabs(c['W'],c['state'],baseline,current,'explicit-offline-negative',config)
    local(c)
    plan=build_model_sync_plan(c['doc'],observation(c,c['W']),c['state'],slab_decisions=c['decisions']['slabs'],decision_context=context(c))
    after=applied(c['state'],plan)
    for both in (False,True):
        invalid=deepcopy(after)
        row=next(r for r in invalid['entities']if r['provenance'].get('component_assembly')and r['base_z_mm']+r['height_mm']==4530)
        row['height_mm']+=1
        if both:
            row['provenance']['height_mm']+=1
            row['volume_mm3']=Polygon(row['footprint']['outer']).area*row['height_mm']
        with pytest.raises(LiveRepairError,match='Closed-profile actual leaf'):
            build_model_sync_plan(c['doc'],observation(c,c['W']),invalid,slab_decisions=c['decisions']['slabs'],decision_context=context(c))
