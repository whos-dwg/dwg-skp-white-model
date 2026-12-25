"""Public sync boundaries with synthetic snapshots (native tests are separate)."""
from copy import deepcopy
from datetime import datetime,timezone
import hashlib,json,math

import pytest
from shapely.geometry import Polygon,LineString

from test_common_arrangement import fixture,build
from test_live_repair import snapshot
from dwg_semantic.intake import _provenance
from dwg_semantic.modeling import prepare_model
from dwg_semantic.model_sync import build_model_sync_plan
from dwg_semantic.live_repair import build_live_repair_plan,LiveRepairError


def sync_fixture(tmp_path,*,native_contract=True):
    source=tmp_path/'source.dwg';source.write_bytes(b'synthetic boundary fixture, not a native DWG')
    doc,rules,recognition,recipe=fixture()
    # Flat actual source objects are independently selectable. Nested source
    # leaves require richer native placement evidence and are negative cases.
    doc['entities']=[e for e in doc['entities']if e['type']!='INSERT']
    for e in doc['entities']:
        e.pop('instance_path',None);e['source_file']=str(source);e['source_handle']=e['handle']
    sha=hashlib.sha256(source.read_bytes()).hexdigest()
    doc['intake']={'source_path':str(source),'source_sha256':sha,'units':'mm','scale_to_mm':1,'dependencies':[]}
    doc['resolved_instances']=[]
    _provenance(doc,source,sha,[])
    ids={e['handle']:e['entity_id']for e in doc['entities']}
    for field in ('anchor_cap_source_entity_id','opposed_face_source_entity_id'):recipe[field]=ids[recipe[field]]
    recipe['anchor_side_source_entity_ids']=[ids[k]for k in recipe['anchor_side_source_entity_ids']]
    recognition['source_sha256']=sha
    if native_contract:recognition,auto=build(doc,rules,recognition,recipe)
    else:
        from dwg_semantic.plan_recognition import recognize_plan
        auto=recognize_plan(doc,rules,decisions=recognition)
    decisions={'source_sha256':sha,'recognition':recognition,'layer_mapping':{
        'WALL':{'category':'architectural_wall','height_mm':3200,'footprint_confirmed':True},
        'DOOR':{'category':'opening','height_mm':1900,'footprint_confirmed':True}}}
    payload=prepare_model(doc,{'automatic_plan':auto},decisions)
    assert not payload['blockers'],payload['blockers']
    rows=[]
    for i,g in enumerate(payload['groups']):
        rows.append({'entity_id':'entity:'+str(100+i),'group_id':g['id'],'parent_entity_id':'entity:20',
            'name':g['name'],'category':g['category'],'tag':g['tag'],'material':'DWG white model',
            'base_z_mm':g['base_z_mm'],'height_mm':g['height_mm'],
            'footprint':{'outer':deepcopy(g['outer']),'holes':deepcopy(g['holes'])},
            'volume_mm3':Polygon(g['outer'],g['holes']).area*g['height_mm'],'manifold':True,'signature':'sig-'+str(i),
            'hidden':False,'locked':False,'provenance':deepcopy(g)})
    live=snapshot(rows)
    live['references']=[{'entity_id':'reference:'+str(i),'group_id':r['id'],
        'provenance':deepcopy(r),'category':'reference'}for i,r in enumerate(payload['references'])]
    live['root']['source_manifest']=deepcopy(doc['intake'])
    live['global_read']={'schema':'dwg-skp-global-read-v1','inventory_sha256':'a'*64}
    context={'status':'aligned','rules':rules,'decisions':decisions,'intent':{},'job':str(tmp_path/'job')}
    return doc,rules,decisions,live,context


def current_native(doc,*,changed=False):
    rows=deepcopy(doc['entities'])
    if changed:
        # Extend only the anchor's remote back, preserving the actual cap,
        # finite side support, door span and opposed target.
        for e in rows:
            if e['handle']in ('A-bottom','A-back','A-top'):
                for key in ('start_world','end_world'):
                    if e[key]['x']<500:e[key]['x']-=100
    raw={'schema':'dwg-native-extract-v3','entities':rows,'resolved_instances':[],
         'blockers':[],'unsupported':[],'database':{'filename':doc['intake']['source_path']}}
    return {'schema':'dwg-cad-model-snapshot-v1','success':True,'complete':True,'truncated':False,
        'observed_at_utc':datetime.now(timezone.utc).isoformat(),
        'document':{'path':doc['intake']['source_path'],'fingerprint_guid':'synthetic'},
        'scope':'complete_database_including_definitions_and_placed_instances','selection_source':'Editor.SelectImplied',
        'selection_count':0,'entity_count':len(rows),'resolved_instance_count':0,'native_extract':raw}


def selected_native(doc,*,changed=False,partial=False):
    objects=[]
    rows=current_native(doc,changed=changed)['native_extract']['entities']
    for e in rows:
        g={'Normal':[0,0,1],'Thickness':0}
        if e['type']=='LINE':
            points=[[e[k][a]for a in ('x','y','z')]for k in ('start_world','end_world')]
            g.update(StartPoint=points[0],EndPoint=points[1],Length=math.dist(*points))
            kind='AcDbLine'
        elif e['type']=='LWPOLYLINE':
            points=[[p[a]for a in ('x','y','z')]for p in e['vertices_world']]
            xy=[p[:2]for p in points];p=Polygon(xy)
            g.update(Coordinates=[v for p in xy for v in p],Closed=True,ConstantWidth=0,
                Elevation=0,Bulges=[0]*len(xy),Area=p.area,Length=p.length)
            kind='AcDbPolyline'
        else:
            points=[[e[k][a]for a in ('x','y','z')]for k in ('center_world','start_world','end_world')]
            g.update(Center=points[0],StartPoint=points[1],EndPoint=points[2],Radius=e['radius_mm'])
            g.update(StartAngle=e.get('start_angle',math.radians(e['start_angle_deg'])),
                     EndAngle=e.get('end_angle',math.radians(e['end_angle_deg'])))
            kind='AcDbArc'
        bounds=LineString([p[:2]for p in points]).bounds
        objects.append({'selection_index':len(objects),'handle':e['handle'],'object_type':kind,'properties':{'Layer':e['layer']},'geometry':g,
            'bounding_box':{'coordinate_system':'WCS','minimum':[bounds[0],bounds[1],0],
                            'maximum':[bounds[2],bounds[3],0]}})
    if partial:objects=objects[:1]
    return {'success':True,'status':'SELECTED','observed_at_utc':datetime.now(timezone.utc).isoformat(),
        'selection_source':'PickfirstSelectionSet','selection_count':len(objects),'returned_count':len(objects),
        'objects':objects,'truncated':False,'document':{'path':doc['intake']['source_path']},
        'context':{'active_space_code':1}}


def test_whole_contract_noop_and_source_edit_use_shared_producer(tmp_path):
    doc,rules,decisions,live,context=sync_fixture(tmp_path)
    noop=build_model_sync_plan(doc,current_native(doc),live,decision_context=context)
    assert noop['status']=='up_to_date',noop['difference_summary']
    changed=build_model_sync_plan(doc,current_native(doc,changed=True),live,decision_context=context)
    assert changed['status']=='ready_to_apply'
    assert changed['create']and all(r['provenance'].get('source_planar_contract')for r in changed['create'])
    assert changed['write_policy']['single_undo_operation']
    assert not changed['write_policy']['save_model']


def test_local_complete_scope_and_partial_scope_are_distinct(tmp_path):
    doc,rules,decisions,live,context=sync_fixture(tmp_path)
    with pytest.raises(LiveRepairError,match='scope was not expanded'):
        build_live_repair_plan(doc,selected_native(doc,partial=True),live,action='replace_from_cad',geometry_context=context)
    local=build_live_repair_plan(doc,selected_native(doc,changed=True),live,action='replace_from_cad',geometry_context=context)
    assert local['status']=='ready_to_apply'
    assert local['source'].get('sync_selection')and not local['source'].get('sync_model')
    assert local['create']and local['targets']
    assert local['write_policy']['single_undo_operation']and not local['write_policy']['save_model']


def test_legacy_unscoped_line_edit_still_requires_confirmation(tmp_path):
    doc,rules,decisions,live,context=sync_fixture(tmp_path,native_contract=False)
    assert not any(r['provenance'].get('source_planar_contract')for r in live['entities'])
    noop=build_model_sync_plan(doc,current_native(doc),live,decision_context=context)
    assert noop['status']=='up_to_date',noop['difference_summary']
    with pytest.raises(LiveRepairError,match='側界'):
        build_model_sync_plan(doc,current_native(doc,changed=True),live,decision_context=context)


def test_legacy_confirmed_wall_scope_keeps_whole_assembly_lintel(tmp_path):
    from shapely.ops import unary_union
    from dwg_semantic.plan_geometry import footprint
    doc,rules,decisions,live,context=sync_fixture(tmp_path,native_contract=False)
    live['native_mesh_conditioning_version']='1.0'
    physical=[e for e in doc['entities']if e['layer']=='WALL']
    roles={e['handle']:('door_jamb'if e['handle']in ('A-cap','T-face')else'outer_boundary')for e in physical}
    scope={'schema':'cad-wall-system-scope-v1','wall_layer':'WALL','preserve_openings':True,
           'user_scope_quote':'Explicit generated legacy test wall role map, not a user drawing decision','roles':roles}
    state={'plane_z_mm':0,'observed_at_utc':datetime.now(timezone.utc).isoformat(),
        'material':[footprint(p)for p in getattr(unary_union([Polygon(r['footprint']['outer'])for r in live['entities']]),'geoms',[])],
        'entities':{e['entity_id']:deepcopy(e)for e in physical},'wall_system_scope':scope,
        'opening_entities':{e['entity_id']:deepcopy(e)for e in doc['entities']if e['layer']=='DOOR'}}
    merged=unary_union([Polygon(r['footprint']['outer'])for r in live['entities']])
    from dwg_semantic.plan_geometry import parts
    state['material']=[footprint(p)for p in parts(merged)]
    for r in live['entities']:r['provenance']['model_sync_source_state']=deepcopy(state)
    plan=build_model_sync_plan(doc,current_native(doc,changed=True),live,decision_context=context)
    assert plan['status']=='ready_to_apply'
    # Aggregate opening air remains empty below the original actual head;
    # changing a remote wall end must preserve the lintel above that air.
    assert any(r['base_z_mm']==1900 for r in plan['create'])or any(
        r['base_z_mm']==1900 and r['entity_id']in plan['difference_summary']['unchanged_entity_ids']for r in live['entities'])


def test_complete_native_query_reads_bounds_without_using_them_as_material(tmp_path):
    from dwg_semantic.local_snapshot import make_local_query
    doc,rules,decisions,live,context=sync_fixture(tmp_path)
    selection=selected_native(doc,changed=True)
    query=make_local_query(doc,selection,action='replace_from_cad',live_cad_geometry=True,
                          auto_match_position=True,planar_native_scope=True)
    assert query['bounds_xy_mm'][0]==min(o['bounding_box']['minimum'][0]for o in selection['objects'])
    assert not query['include_selected']
    assert set(e['entity_id']for e in doc['entities'])<=set(query['source_identifiers'])


def test_local_dependencies_are_rederived_after_mutable_target_list_is_shortened(tmp_path):
    doc,rules,decisions,live,context=sync_fixture(tmp_path)
    selection=selected_native(doc,partial=True)
    key=doc['entities'][0]['entity_id']
    for row in live['entities']:
        row['provenance']['source_planar_contract']['source_entity_ids']=[key]
    with pytest.raises(LiveRepairError,match='scope was not expanded'):
        build_live_repair_plan(doc,selection,live,action='replace_from_cad',geometry_context=context)


def test_local_selection_cannot_silently_skip_a_reference_that_defines_a_slab(tmp_path):
    doc,rules,decisions,live,context=sync_fixture(tmp_path)
    extra=deepcopy(doc['entities'][0]);extra.update(entity_id='slab:edge',handle='SLAB',source_handle='SLAB',
        layer='RC',original_layer='RC',effective_layer='RC')
    doc['entities'].append(extra)
    decisions['layer_mapping']['RC']={'category':'reference','reason':'Whole slab source'}
    decisions['slabs']={'systems':[{'source_entity_ids':['slab:edge']}]}
    with pytest.raises(LiveRepairError,match='whole-slab source'):
        build_live_repair_plan(doc,selected_native(doc),live,action='replace_from_cad',geometry_context=context)


def test_whole_native_opening_binding_cannot_disappear_after_reconstruction():
    from test_common_arrangement import fixture
    from dwg_semantic.plan_geometry import SourceIndex
    from dwg_semantic.plan_recognition import recognition_settings
    from dwg_semantic.network_config import source_network_config
    from dwg_semantic.source_network import wall_network,opening_network
    doc,rules,recognition,_=fixture()
    index=SourceIndex(doc);cfg=source_network_config(index,rules,recognition_settings(rules,recognition))
    walls,columns,_,segments=wall_network(index,cfg)
    with pytest.raises(ValueError,match='silently dropped'):
        opening_network(index,walls,columns,segments,cfg,verified_throats={'missing-whole-source-assembly':{}})
