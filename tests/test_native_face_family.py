"""Real pure producer/planners; native readers/writer are explicit substitutes."""
from copy import deepcopy
import json

import pytest
from shapely.geometry import Polygon
from shapely.ops import unary_union

from dwg_semantic import default_rules_path
from dwg_semantic.base_assembly import apply_source_composites,COMPOSITE_SCHEMA
from dwg_semantic.cad_model import normalized_model
from dwg_semantic.classifier import load_rules
from dwg_semantic.component_index import make_index,validate_index
from dwg_semantic.live_repair import build_live_repair_plan,LiveRepairError
from dwg_semantic.model_sync import build_model_sync_plan,_index
from dwg_semantic.modeling import prepare_model
from dwg_semantic.workflow_io import digest_file
from test_automatic_plan_recognition import line,rect
from test_model_sync import native,applied_snapshot
from test_source_construction import live,context
from test_common_arrangement_sync import selected_native


def scene(tmp_path,preserve=False,opening=False):
    source=tmp_path/'synthetic.dwg';source.write_bytes(b'Native face source substitute; not DWG bytes')
    rows=[line('L1','CUSTOM',(0,0),(3000,0)),line('L2','CUSTOM',(3000,0),(3000,200)),
          line('L3','CUSTOM',(3000,200),(0,200)),line('L4','CUSTOM',(0,200),(0,0)),
          rect('C','COLUMN',1400,-100,1600,300)]
    if opening:rows.append(rect('O','OPENING',400,0,1200,200))
    for row in rows:row['source_file']=str(source)
    c={'source':source,'raw':{'schema':'dwg-native-extract-v3','entities':rows,'resolved_instances':[],
        'blockers':[],'unsupported':[],'layers':[],'blocks':[]}}
    intake={'source_path':str(source),'source_sha256':digest_file(source),'units':'mm',
            'input_units':'mm','scale_to_mm':1,'dependencies':[]}
    c['doc']=normalized_model(native(c),{'intake':intake})
    ids={e['handle']:e['entity_id']for e in c['doc']['entities']}
    c['ids']=ids
    c['recipe']={'schema':COMPOSITE_SCHEMA,'source_sha256':intake['source_sha256'],'components':[{
        'id':'native-face','category':'architectural_wall','source_layer':'CUSTOM',
        'source_entity_ids':[ids[k]for k in ('L1','L2','L3','L4')],
        'footprint':{'outer':[[0,0],[3000,0],[3000,200],[0,200]],'holes':[]},
        'construction':{'method':'native_line_faces_v1','precision_mm':.01},
        'reason':'The complete four native lines bound this selected material.'}]}
    c['classification']={'automatic_plan':{'wall_materials':[],'columns':[{
        'id':'existing-column','category':'column','source_layer':'COLUMN','source_layers':['COLUMN'],
        'source_entity_ids':[ids['C']],
        'footprint':{'outer':[[1400,-100],[1600,-100],[1600,300],[1400,300]],'holes':[]}}],
        'door_assemblies':[],'facade_systems':[]}}
    c['decisions']={'source_sha256':intake['source_sha256'],'layer_mapping':{
        'CUSTOM':{'category':'architectural_wall','height_mm':3000,'footprint_confirmed':True},
        'COLUMN':{'category':'column','height_mm':3000,'footprint_confirmed':True},
        'OPENING':{'category':'opening','height_mm':2200,'footprint_confirmed':True}},
        'material_partition':{'enabled':True,'priority_categories':['column','architectural_wall'],
            'reason':'Reviewed ownership of the material intersection.'}}
    if preserve:c['decisions']['material_partition']['preserve_owner_source_bindings']=[{
        'owner_component_id':'existing-column','candidate_id':'native-face','reason':'Keep owner primary sources.'}]
    c['rules']=load_rules(default_rules_path())
    c['job']=tmp_path/'job';c['job'].mkdir()
    apply_source_composites(c['doc'],c['classification'],c['recipe'],rules=c['rules'],decisions=c['decisions'])
    base=prepare_model(c['doc'],c['classification'],c['decisions'])
    assert not base['blockers'],base['blockers']
    # Exercise the actual serialized group/property format before native IO
    # substitution; the planner never receives a live Shapely object.
    path=tmp_path/'model.json';path.write_text(json.dumps(base,allow_nan=False),encoding='utf-8')
    c['base']=json.loads(path.read_text(encoding='utf-8'))
    c['live']=json.loads(json.dumps(live(c,c['base']),allow_nan=False))
    c['live']['containers'].append({'entity_id':'entity:30','parent_entity_id':c['live']['root']['entity_id'],'name':'column'})
    for row in c['live']['entities']:
        if row['category']=='column':row['parent_entity_id']='entity:30'
    c['live']['read_stats']={'geometry_scope':'whole_model'}
    return c


def rebuild(c):
    base=prepare_model(c['doc'],c['classification'],c['decisions'])
    assert not base['blockers'],base['blockers']
    c['base']=json.loads(json.dumps(base,allow_nan=False))
    c['live']=json.loads(json.dumps(live(c,c['base']),allow_nan=False))
    c['live']['read_stats']={'geometry_scope':'whole_model'}
    c['live']['containers'].append({'entity_id':'entity:30','parent_entity_id':c['live']['root']['entity_id'],'name':'column'})
    for r in c['live']['entities']:
        if r['category']=='column':r['parent_entity_id']='entity:30'


@pytest.mark.parametrize('preserve',[False,True])
def test_unrelated_pair_stays_unchanged_and_verified_index_reuses_only_it(tmp_path,preserve):
    c=scene(tmp_path,preserve);second=deepcopy(c['raw']['entities'])
    for row in second:
        row['handle']='far-'+row['handle'];row['source_handle']=row['handle'];row['entity_id']=row['handle']
        for key in ('start','end'):
            if key in row:row[key]['x']+=10000
        for p in row.get('vertices',[]):p['x']+=10000
    c['raw']['entities']+=second
    c['doc']=normalized_model(native(c),c['doc']);ids={e['handle']:e['entity_id']for e in c['doc']['entities']}
    donor=deepcopy(c['recipe']['components'][0]);donor['id']='far-face'
    donor['source_entity_ids']=[ids['far-'+k]for k in ('L1','L2','L3','L4')]
    for p in donor['footprint']['outer']:p[0]+=10000
    c['recipe']['components'].append(donor)
    column=deepcopy(c['classification']['automatic_plan']['columns'][0]);column['id']='far-column'
    column['source_entity_ids']=[ids['far-C']]
    for p in column['footprint']['outer']:p[0]+=10000
    c['classification']['automatic_plan']['columns'].append(column)
    if preserve:c['decisions']['material_partition']['preserve_owner_source_bindings'].append({
        'owner_component_id':'far-column','candidate_id':'far-face','reason':'Separate unchanged reviewed pair.'})
    apply_source_composites(c['doc'],c['classification'],c['recipe'],rules=c['rules'],decisions=c['decisions'])
    rebuild(c)
    far=[r for r in c['live']['entities']if any(h.startswith('far-')for h in r['provenance']['source_handles'])]
    assert len(far)==3
    index=make_index(c['doc'],_index(c['doc']),c['live'],context(c))
    rows=extension(c)
    plan=build_model_sync_plan(c['doc'],native(c,rows),c['live'],decision_context=context(c),component_index=index)
    assert plan['incremental_recognition']['recomputed_families']==1
    assert plan['incremental_recognition']['reused_families']==1
    assert not {r['entity_id']for r in far}&{r['entity_id']for r in plan['targets']}
    post=applied_snapshot(c,plan)
    assert all(r in post['entities']for r in far)
    # Native unit drift is checked before even a valid warm index may reuse.
    wrong=native(c);wrong['native_extract']['database']['insunits']=5
    with pytest.raises(LiveRepairError):
        build_model_sync_plan(c['doc'],wrong,c['live'],decision_context=context(c),component_index=index)


def test_formal_prepare_base_opt_in_serializes_constructor_and_cold_noop(tmp_path):
    from dwg_semantic.base_assembly import prepare_base_job
    from dwg_semantic.workflow_io import _write,_read
    from dwg_semantic.pipeline import inventory_layers
    c=scene(tmp_path)
    c['raw']['entities']=c['raw']['entities'][:4]
    c['doc']=normalized_model(native(c),c['doc'])
    for name,value in [('document.json',c['doc']),('rules.json',c['rules']),('decisions.json',c['decisions']),
        ('classification.json',{}),('layers.json',inventory_layers(c['doc'],{})),('job.json',{})]:_write(c['job']/name,value)
    _write(c['job']/'source-composites.json',c['recipe'])
    output=c['job']/'prepared-building-base.plan.json'
    result=prepare_base_job(c['job'],output)
    assert result['status']=='ready_for_review',result
    base=_read(output)
    assert len(base['groups'])==1 and base['groups'][0]['source_face_construction']['method']=='native_line_faces_v1'
    observed=live(c,json.loads(json.dumps(base,allow_nan=False)))
    observed['read_stats']={'geometry_scope':'whole_model'}
    c['decisions']=_read(c['job']/'decisions.json')
    cold=build_model_sync_plan(c['doc'],native(c),observed,decision_context=context(c))
    assert cold['status']=='up_to_date' and not cold['targets'] and not cold['create']


def test_source_cell_selector_changes_with_its_sources_and_retains_hole(tmp_path):
    from dwg_semantic.source_faces import capture,replay
    from dwg_semantic.plan_geometry import shape_of
    c=scene(tmp_path)
    # An actual additional native divider produces two labelled source cells.
    divider=line('D','CUSTOM',(1500,0),(1500,200));divider['source_file']=str(c['source'])
    c['raw']['entities'].append(divider)
    doc=normalized_model(native(c),c['doc']);ids=[e['entity_id']for e in doc['entities']if e['handle']!='C']
    selected={'outer':[[0,0],[1500,0],[1500,200],[0,200]],'holes':[]}
    proof=json.loads(json.dumps(capture(doc,ids,selected,precision_mm=.01,decision_id='left-cell')))
    rows=deepcopy(c['raw']['entities'])
    for p in (rows[-1]['start'],rows[-1]['end']):p['x']=1740
    fresh=normalized_model(native(c,rows),doc);actual,_=replay(fresh,proof)
    assert actual.area==pytest.approx(348000) and actual.bounds==(0,0,1740,200)
    # A hole consists of native edges too; its interior is never filled by a
    # selector based on an outer bounding region or a nearest old footprint.
    inner=rect('H','CUSTOM',500,50,700,150);inner['source_file']=str(c['source'])
    c['raw']['entities']=c['raw']['entities'][:4]+[inner]
    doc=normalized_model(native(c),c['doc']);ids=[e['entity_id']for e in doc['entities']]
    selected={'outer':[[0,0],[3000,0],[3000,200],[0,200]],'holes':[[[500,50],[700,50],[700,150],[500,150]]]}
    proof=capture(doc,ids,selected,precision_mm=.01,decision_id='ring')
    actual,_=replay(doc,json.loads(json.dumps(proof)))
    assert len(actual.interiors)==1 and actual.area==pytest.approx(580000)


@pytest.mark.parametrize('preserve',[False,True])
def test_common_actual_roof_fit_and_perforation_guard(tmp_path,preserve):
    from dwg_semantic.wall_under_roof import resolve_walls_under_roof,OPERATION
    from dwg_semantic.modeling_standard import FIXED
    from dwg_semantic.material_replay import refresh_anchors
    from test_fixed_live_standard import roof as native_roof
    from test_wall_under_roof import roof as model_roof,rectangle
    c=scene(tmp_path,preserve)
    roof_source=rect('R','ROOF',-100,-500,4000,500);roof_source['source_file']=str(c['source'])
    c['raw']['entities'].append(roof_source)
    c['doc']=normalized_model(native(c),c['doc'])
    c['decisions']['layer_mapping']['ROOF']={'category':'reference','reason':'Approved overhead source boundary.'}
    c['decisions']['modeling_standard']=deepcopy(FIXED)
    rebuild(c)
    base=deepcopy(c['base'])
    cap=model_roof('test-roof',3200,rectangle(-100,-500,4100,1000))
    policy={'enabled':True,'operation':OPERATION,'target_categories':['column','architectural_wall']}
    fit=resolve_walls_under_roof(base['groups'],[cap],policy)
    assert not fit['blockers'],fit['blockers']
    base['groups']=fit['groups'];base['wall_under_roof_audit']=fit['audit'];refresh_anchors(base)
    observed=live(c,json.loads(json.dumps(base,allow_nan=False)))
    observed['containers']=deepcopy(c['live']['containers'])
    for r in observed['entities']:
        if r['category']=='column':r['parent_entity_id']='entity:30'
    observed['read_stats']={'geometry_scope':'whole_model'}
    observed['root'].update(modeling_standard=deepcopy(FIXED),fixed_standard_audit={'standard':deepcopy(FIXED),'all_pass':True,'issues':[],'fire_body_source_entity_ids':[]})
    nr=native_roof(cap=3200,x0=-100,x1=4000)
    nr['provenance']['source_entity_ids']=[next(e['entity_id']for e in c['doc']['entities']if e['handle']=='R')]
    observed['protected_entities']=[nr]
    noop=build_model_sync_plan(c['doc'],native(c),observed,decision_context=context(c))
    assert noop['status']=='up_to_date'
    rows=extension(c)
    plan=build_model_sync_plan(c['doc'],native(c,rows),observed,decision_context=context(c))
    fresh=full(c,rows)
    fresh_fit=resolve_walls_under_roof(fresh['groups'],[cap],policy)
    assert not fresh_fit['blockers']
    c['live']=observed
    assert signature(applied_snapshot(c,plan)['entities'])==signature(fresh_fit['groups'])
    broken=deepcopy(observed)
    perforated=native_roof(cap=3200,x0=-100,x1=4000,holes=[[[2500,-200],[3500,-200],[3500,400],[2500,400]]])
    perforated['provenance']['source_entity_ids']=nr['provenance']['source_entity_ids']
    broken['protected_entities']=[perforated]
    with pytest.raises(LiveRepairError):
        build_model_sync_plan(c['doc'],native(c,rows),broken,decision_context=context(c))


def test_disjoint_binding_still_requires_the_original_complete_reasoned_choice(tmp_path):
    c=scene(tmp_path,True);rows=deepcopy(c['raw']['entities'])
    for p in rows[-1]['vertices']:p['y']+=500
    doc=normalized_model(native(c,rows),c['doc'])
    classification=deepcopy(c['classification'])
    classification['automatic_plan']['columns'][0]['footprint']['outer']=[[p['x'],p['y']]for p in rows[-1]['vertices']]
    for change in ('reason','extra','duplicate'):
        decisions=deepcopy(c['decisions']);choices=decisions['material_partition']['preserve_owner_source_bindings']
        if change=='reason':choices[0]['reason']=''
        elif change=='extra':choices[0]['caller_verified']=True
        else:choices.append(deepcopy(choices[0]))
        result=prepare_model(doc,classification,decisions)
        assert any(r.get('code')=='source_material_partition_invalid'for r in result['blockers'])


def extension(c,x=3240):
    rows=deepcopy(c['raw']['entities'])
    for row in rows[:4]:
        for key in ('start','end'):
            if row[key]['x']==3000:row[key]['x']=x
    return rows


def selection(document):
    doc=deepcopy(document)
    for e in doc['entities']:
        if e['type']=='LINE':
            for k in ('start','end'):e.setdefault(k+'_world',deepcopy(e[k]))
        elif e['type']=='LWPOLYLINE':e.setdefault('vertices_world',deepcopy(e['vertices']))
    result=selected_native(doc);result['context']['insertion_units_code']=document['database']['insunits']
    return result


def signature(groups):
    def proof(g):return g.get('provenance',g)
    result=[]
    for g in groups:
        p=proof(g);shape=Polygon(p['outer'],p.get('holes',[]))
        result.append((shape.normalize().wkb_hex,p['category'],p['tag'],p['base_z_mm'],p['height_mm'],
            tuple(p['source_entity_ids']),json.dumps(p.get('partition_source_coverage',[]),sort_keys=True),
            tuple(p.get('reference_source_entity_ids',[])),tuple(p.get('opening_ids',[])),p.get('opening_part_role')))
    return sorted(result,key=str)


def full(c,rows):
    doc=normalized_model(native(c,rows),c['doc']);classification=deepcopy(c['classification'])
    # A fresh full producer receives the same selected cells, reconstructed
    # from the actual changed lines, instead of reselecting an old footprint.
    from dwg_semantic.source_faces import replay
    from dwg_semantic.plan_geometry import footprint
    candidates=[];present={e['entity_id']for e in doc['entities']}
    for candidate in classification['automatic_plan']['source_composite_materials']:
        if not present&set(candidate['source_entity_ids']):continue
        shape,proof=replay(doc,candidate['source_face_construction'])
        candidate.update(footprint=footprint(shape),source_face_construction=proof)
        candidates.append(candidate)
    classification['automatic_plan']['source_composite_materials']=candidates
    column=next((e for e in doc['entities']if e['handle']=='C'),None)
    if column:
        classification['automatic_plan']['columns'][0]['footprint']={'outer':[[p['x'],p['y']]for p in column.get('vertices_world',column.get('vertices',[]))],'holes':[]}
    else:classification['automatic_plan']['columns']=[]
    decisions=deepcopy(c['decisions'])
    available={r['id']for r in candidates+classification['automatic_plan']['columns']}
    decisions['material_partition']['preserve_owner_source_bindings']=[p for p in decisions['material_partition'].get('preserve_owner_source_bindings',[])
        if p['owner_component_id']in available and p['candidate_id']in available]
    result=prepare_model(doc,classification,decisions)
    assert not result['blockers'],result['blockers']
    return result


@pytest.mark.parametrize('preserve',[False,True])
@pytest.mark.parametrize('opening',[False,True])
def test_serialized_cold_and_local_whole_full_delta(tmp_path,preserve,opening):
    c=scene(tmp_path,preserve,opening);before=deepcopy((c['doc'],c['live']))
    cold=build_model_sync_plan(c['doc'],native(c),c['live'],decision_context=context(c))
    assert cold['status']=='up_to_date' and not cold['targets'] and not cold['create']
    assert cold['incremental_recognition']['index_status']!='verified'
    rows=extension(c)
    whole=build_model_sync_plan(c['doc'],native(c,rows),c['live'],decision_context=context(c))
    changed=normalized_model(native(c,rows),c['doc'])
    local=build_live_repair_plan(c['doc'],selection(changed),c['live'],action='replace_from_cad',geometry_context=context(c))
    assert signature(local['create'])==signature(whole['create'])
    post=applied_snapshot(c,whole)
    assert signature(post['entities'])==signature(full(c,rows)['groups'])
    volume=lambda groups:sum(Polygon(g['outer'],g.get('holes',[])).area*g['height_mm']for g in groups)
    assert volume([r['provenance']for r in post['entities']])-volume(c['base']['groups'])==pytest.approx(48000*3000)
    repeat=build_model_sync_plan(c['doc'],native(c,rows),post,decision_context=context(c))
    assert repeat['status']=='up_to_date' and not repeat['targets'] and not repeat['create']
    assert before==(c['doc'],c['live'])
    # Warm reuse is tested only after cold proof succeeds, using the ordinary
    # producer of a complete index; no apply or job authority is fabricated.
    index=make_index(c['doc'],_index(c['doc']),c['live'],context(c))
    assert validate_index(index,c['doc'],c['live'],context(c))[1]=='verified'
    warm=build_model_sync_plan(c['doc'],native(c),c['live'],decision_context=context(c),component_index=index)
    assert warm['status']=='up_to_date' and warm['incremental_recognition']['reused_families']==1
    broken=deepcopy(index);broken['checksum']='not valid'
    invalid=build_model_sync_plan(c['doc'],native(c),c['live'],decision_context=context(c),component_index=broken)
    assert invalid['status']=='up_to_date' and invalid['incremental_recognition']['index_status']!='verified'


@pytest.mark.parametrize('preserve',[False,True])
def test_partial_missing_refused_without_mutation(tmp_path,preserve):
    c=scene(tmp_path,preserve);before=deepcopy(c['live'])
    with pytest.raises(LiveRepairError,match='Partial'):
        build_model_sync_plan(c['doc'],native(c,c['raw']['entities'][1:]),c['live'],decision_context=context(c))
    assert c['live']==before


@pytest.mark.parametrize('preserve',[False,True])
@pytest.mark.parametrize('change',['shrink_owner','disjoint_owner','delete_owner','delete_donor'])
def test_partition_changes_disappears_and_whole_domain_deletion(tmp_path,preserve,change):
    c=scene(tmp_path,preserve);rows=deepcopy(c['raw']['entities'])
    if change=='delete_owner':rows=rows[:-1]
    elif change=='delete_donor':rows=rows[-1:]
    else:
        for p in rows[-1]['vertices']:
            if change=='disjoint_owner':p['y']+=500
            elif p['x']==1600:p['x']=1500
    plan=build_model_sync_plan(c['doc'],native(c,rows),c['live'],decision_context=context(c))
    post=applied_snapshot(c,plan)
    assert signature(post['entities'])==signature(full(c,rows)['groups'])
    owners=[r for r in post['entities']if r['category']=='column']
    if change in ('disjoint_owner','delete_donor'):
        assert owners and all(not r['provenance'].get('partition_source_coverage')for r in owners)
        assert owners[0]['provenance']['source_entity_ids']==[c['ids']['C']]
    elif change=='delete_owner':
        assert not owners
        assert sum(Polygon(r['footprint']['outer']).area for r in post['entities'])==pytest.approx(600000)
    elif preserve:
        assert owners[0]['provenance']['source_entity_ids']==[c['ids']['C']]
        coverage=owners[0]['provenance']['partition_source_coverage']
        assert sum(Polygon(p['outer'],p.get('holes',[])).area for p in coverage[0]['overlap_footprints'])==pytest.approx(20000)
    repeat=build_model_sync_plan(c['doc'],native(c,rows),post,decision_context=context(c))
    assert repeat['status']=='up_to_date' and not repeat['targets'] and not repeat['create']


@pytest.mark.parametrize('preserve',[False,True])
def test_new_explicit_native_material_and_unknown_role(tmp_path,preserve):
    c=scene(tmp_path,preserve);added=rect('N','CUSTOM',5000,0,5500,200);added['source_file']=str(c['source'])
    rows=[*c['raw']['entities'],added]
    plan=build_model_sync_plan(c['doc'],native(c,rows),c['live'],decision_context=context(c))
    assert not plan['targets'] and len(plan['create'])==1
    assert Polygon(plan['create'][0]['footprint']['outer']).area==pytest.approx(100000)
    assert plan['create'][0]['provenance']['source_handles']==['N']
    post=applied_snapshot(c,plan)
    assert signature(post['entities'])==signature(full(c,rows)['groups'])
    added['layer']='UNDECIDED'
    with pytest.raises(LiveRepairError,match='用途未決'):
        build_model_sync_plan(c['doc'],native(c,[*c['raw']['entities'],added]),c['live'],decision_context=context(c))


@pytest.mark.parametrize('mutation',['target_geometry','target_sources','coverage','missing_member','missing_anchor',
    'source_layer','source_z','units','rules','precision','generator','missing_constructor','selected_cells','claimed_verified'])
def test_constructed_family_guards_leave_inputs_untouched(tmp_path,mutation):
    c=scene(tmp_path,True);read=native(c);ctx=context(c)
    owner=next(r for r in c['live']['entities']if r['category']=='column')
    anchor=next(r for r in c['live']['entities']if 'source_material_family'in r['provenance'])
    catalog=anchor['provenance']['source_material_family']
    if mutation=='target_geometry':owner['footprint']['outer'][0][0]+=10
    elif mutation=='target_sources':owner['provenance']['source_entity_ids'].append(c['ids']['L1'])
    elif mutation=='coverage':owner['provenance']['partition_source_coverage'][0]['overlap_footprints'][0]['outer'][0][0]+=10
    elif mutation=='missing_member':c['live']['entities'].pop()
    elif mutation=='missing_anchor':anchor['provenance'].pop('source_material_family')
    elif mutation=='source_layer':read['native_extract']['entities'][0]['layer']='OTHER'
    elif mutation=='source_z':read['native_extract']['entities'][0]['start']['z']=10
    elif mutation=='units':read['native_extract']['database']['insunits']=5
    elif mutation=='rules':ctx['rules']=deepcopy(c['rules']);ctx['rules'].setdefault('plan_recognition',{})['precision_mm']=.02
    elif mutation=='precision':catalog['materials'][0]['source_face_construction']['precision_mm']=.02
    elif mutation=='generator':catalog['generator_sha256']='0'*64
    elif mutation=='missing_constructor':catalog['materials'][0].pop('source_face_construction')
    elif mutation=='selected_cells':catalog['materials'][0]['source_face_construction']['selected_cells']=['fabricated']
    elif mutation=='claimed_verified':
        catalog['verified']=True;catalog['materials'][0]['source_face_construction']['implementation_sha256']='0'*64
    before=deepcopy((c['doc'],c['live'],read))
    with pytest.raises((LiveRepairError,ValueError)):
        build_model_sync_plan(c['doc'],read,c['live'],decision_context=ctx)
    assert before==(c['doc'],c['live'],read)


def test_local_requires_complete_constructor_and_legacy_remains_unqualified(tmp_path):
    c=scene(tmp_path,True);partial=selection(c['doc']);partial['objects']=partial['objects'][:1]
    partial['selection_count']=partial['returned_count']=1
    before=deepcopy(c['live'])
    with pytest.raises(LiveRepairError,match='scope was not expanded'):
        build_live_repair_plan(c['doc'],partial,c['live'],action='replace_from_cad',geometry_context=context(c))
    assert c['live']==before
    for r in c['live']['entities']:
        r['provenance'].pop('source_material_family_id',None);r['provenance'].pop('source_material_family',None)
        r['provenance'].pop('source_face_construction',None)
    with pytest.raises(LiveRepairError):
        build_model_sync_plan(c['doc'],native(c),c['live'],decision_context=context(c))
