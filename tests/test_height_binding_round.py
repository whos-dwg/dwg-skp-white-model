from copy import deepcopy
import math
import pytest
from shapely.affinity import rotate,scale,translate
from shapely.geometry import box
from dwg_semantic.plan_geometry import footprint
from dwg_semantic.annotation_bindings import (OPENING_HEIGHT_SCHEMA,resolve_opening_heights,propose_opening_height_bindings)


def fixture(*,unit='mm',value='2137',meaning='clear_height',position=(430,50,0)):
    target={'id':'OPENING:one','source_entity_ids':['s::g'],'leaf_span_mm':860,'source_plane_z_mm':0,'clearance_footprint':footprint(box(0,0,860,173))}
    note={'entity_id':'s::n','handle':'n','source_handle':'n','type':'TEXT','owner_block':'*Model_Space','layer':'顧問-註記',
          'text':value,'position_world':dict(zip(['x','y','z'],position))}
    document={'entities':[note],'resolved_instances':[],'intake':{'source_sha256':'s'}}
    config={'schema':OPENING_HEIGHT_SCHEMA,'conventions':[{'id':'declared','pattern':r'(?P<value>\d+(?:\.\d+)?)','meaning':meaning,'unit':unit}],
      'bindings':[{'id':'bind','annotation_source_id':'s::n','convention_id':'declared','target_ids':['OPENING:one'],'reference_z_mm':37,
       'policy':'follow_source','relation':{'kind':'explicit_source_scope','reason':'Exact source role and target reviewed in current source scope'}}]}
    decisions={'object_overrides':{'OPENING:one':{'category':'opening','height_mm':1900,'base_z_mm':37,'reason':'Current case explicit ground and placeholder'}},'opening_annotation_bindings':config}
    return document,[target],decisions


@pytest.mark.parametrize('unit,value,expected',[('mm','2137',2137),('cm','213.7',2137),('m','2.137',2137)])
@pytest.mark.parametrize('kind',['TEXT','MTEXT','ATTRIB','MLEADER','DIMENSION'])
def test_declared_source_units_and_annotation_types_preserve_original_inputs(unit,value,expected,kind):
    doc,targets,dec=fixture(unit=unit,value=value);doc['entities'][0]['type']=kind;before=deepcopy(dec)
    adopted,audit=resolve_opening_heights(doc,targets,dec)
    assert audit['all_pass']and adopted['object_overrides'][targets[0]['id']]['height_mm']==expected
    assert adopted['object_overrides'][targets[0]['id']]['base_z_mm']==37
    assert dec==before


def test_source_height_does_not_require_a_placeholder_height_decision():
    doc,targets,dec=fixture();dec['object_overrides'][targets[0]['id']].pop('height_mm')
    adopted,audit=resolve_opening_heights(doc,targets,dec)
    assert audit['all_pass']and adopted['object_overrides'][targets[0]['id']]['height_mm']==2137


@pytest.mark.parametrize('change',['missing_note','unit','datum','target','cross_source','duplicate_surface','unknown_meaning'])
def test_missing_or_contradictory_height_evidence_is_explicitly_blocked(change):
    doc,targets,dec=fixture();cfg=dec['opening_annotation_bindings']
    if change=='missing_note':doc['entities']=[]
    if change=='unit':cfg['conventions'][0].pop('unit')
    if change=='datum':cfg['bindings'][0].pop('reference_z_mm')
    if change=='target':cfg['bindings'][0]['target_ids']=['other']
    if change=='cross_source':targets[0]['source_entity_ids']=['different::g']
    if change=='duplicate_surface':cfg['bindings'].append({**deepcopy(cfg['bindings'][0]),'id':'second'})
    if change=='unknown_meaning':cfg['conventions'][0]['meaning']='unknown'
    _,audit=resolve_opening_heights(doc,targets,dec)
    assert not audit['all_pass']and audit['issues']


def test_one_explicit_common_note_can_bind_multiple_distinct_source_targets():
    doc,targets,dec=fixture();targets.append({**deepcopy(targets[0]),'id':'OPENING:two','source_entity_ids':['s::g2']})
    dec['opening_annotation_bindings']['bindings'][0]['target_ids'].append('OPENING:two')
    dec['object_overrides']['OPENING:two']={'height_mm':1900,'base_z_mm':37,'reason':'Case condition'}
    adopted,audit=resolve_opening_heights(doc,targets,dec)
    assert audit['all_pass']and len(audit['coverage'])==2
    assert all(adopted['object_overrides'][t['id']]['height_mm']==2137 for t in targets)


@pytest.mark.parametrize('angle,mirror',[(0,False),(31,True),(-107,False),(90,True)])
def test_geometric_proposal_uses_declared_width_and_unique_scope_not_nearest_text_alone(angle,mirror):
    doc,targets,dec=fixture(value='86/213.7');cfg=dec['opening_annotation_bindings']
    cfg['conventions'][0].update(pattern=r'(?P<width>\d+)/(?P<value>\d+(?:\.\d+)?)',unit='cm',width_scale_mm=10)
    cfg['proposal_settings']={'maximum_distance_mm':650,'maximum_width_error_mm':.05,'minimum_score_margin_mm':120}
    shape=box(0,0,860,173)
    def tx(p):return translate(rotate(scale(p,xfact=-1 if mirror else 1,origin=(0,0)),angle,origin=(0,0)),xoff=23456,yoff=-76123)
    targets[0]['clearance_footprint']=footprint(tx(shape))
    point=tx(box(0,0,1,1)).centroid;doc['entities'][0]['position_world']={'x':point.x,'y':point.y,'z':0}
    wrong={**deepcopy(targets[0]),'id':'OPENING:wrong','leaf_span_mm':950}
    wrong['clearance_footprint']=footprint(tx(box(0,0,950,173)))
    targets.append(wrong);cfg['bindings'][0]['relation']['kind']='measured_width_and_scope'
    dec['object_overrides'][wrong['id']]={'height_mm':1900,'reason':'Unlabelled case dimension'}
    proposal=propose_opening_height_bindings(doc,targets,cfg)
    assert proposal['proposals'][0]['proposed_target_id']=='OPENING:one'
    adopted,audit=resolve_opening_heights(doc,targets,dec)
    assert audit['all_pass']and adopted['object_overrides']['OPENING:one']['height_mm']==2137
    targets[1]['leaf_span_mm']=860
    targets[1]['clearance_footprint']=deepcopy(targets[0]['clearance_footprint'])
    _,audit=resolve_opening_heights(doc,targets,dec)
    assert not audit['all_pass']


@pytest.mark.parametrize('basis,expected',[('clearance',True),('assembly_axis',False),('leaf_span',False)])
def test_literal_opening_width_is_not_silently_replaced_by_narrower_leaf_or_axis(basis,expected):
    doc,targets,dec=fixture(value='86/213.7');cfg=dec['opening_annotation_bindings']
    cfg['conventions'][0].update(pattern=r'(?P<width>\d+)/(?P<value>\d+(?:\.\d+)?)',unit='cm',width_scale_mm=10,width_basis=basis)
    cfg['proposal_settings']={'maximum_distance_mm':650,'maximum_width_error_mm':.05,'minimum_score_margin_mm':120}
    targets[0].update(leaf_span_mm=827.5,axis_world_mm=[[0,50],[827.5,50]])
    rows=propose_opening_height_bindings(doc,targets,cfg)['proposals']
    assert bool(rows[0]['proposed_target_id'])is expected


def test_width_and_position_do_not_bind_a_note_from_a_different_source_plane():
    doc,targets,dec=fixture(value='86/213.7');cfg=dec['opening_annotation_bindings']
    cfg['conventions'][0].update(pattern=r'(?P<width>\d+)/(?P<value>\d+(?:\.\d+)?)',unit='cm',width_scale_mm=10)
    cfg['proposal_settings']={'maximum_distance_mm':650,'maximum_width_error_mm':.05,'minimum_score_margin_mm':120}
    doc['entities'][0]['position_world']['z']=3200
    row=propose_opening_height_bindings(doc,targets,cfg)['proposals'][0]
    assert row['proposed_target_id']is None


def test_head_sill_and_height_are_different_surfaces_and_retain_conflicts():
    doc,targets,dec=fixture(value='1600',meaning='head_above_floor');cfg=dec['opening_annotation_bindings']
    doc['entities'].append({**deepcopy(doc['entities'][0]),'entity_id':'s::sill','text':'900'})
    cfg['conventions'].append({**cfg['conventions'][0],'id':'sill','meaning':'sill_above_floor'})
    cfg['bindings'].append({**deepcopy(cfg['bindings'][0]),'id':'sill','annotation_source_id':'s::sill','convention_id':'sill'})
    adopted,audit=resolve_opening_heights(doc,targets,dec)
    assert audit['all_pass']
    assert adopted['object_overrides']['OPENING:one']['base_z_mm']==937
    assert adopted['object_overrides']['OPENING:one']['height_mm']==700


def test_override_keeps_the_literal_source_range_for_review():
    doc,targets,dec=fixture();dec['opening_annotation_bindings']['bindings'][0]['policy']='confirmed_override'
    adopted,audit=resolve_opening_heights(doc,targets,dec);proof=adopted['object_overrides']['OPENING:one']['opening_height_binding']
    assert audit['all_pass']and proof['source_range_mm']==[37,2174]and proof['adopted_range_mm']==[37,1937]


def test_old_jobs_without_new_config_are_unchanged():
    doc,targets,dec=fixture();dec.pop('opening_annotation_bindings')
    adopted,audit=resolve_opening_heights(doc,targets,dec)
    assert adopted is dec and audit is None


def bound_sync_case(tmp_path):
    from test_model_sync import case,native,poly
    from dwg_semantic.cad_model import normalized_model
    c=case(tmp_path);host=c['live']['entities'][0]
    c['raw']['entities'] += [poly('WIN1',500,1000,'A-WINDOW'),{'type':'TEXT','handle':'NOTE','source_handle':'NOTE',
        'owner_block':'*Model_Space','layer':'ANN-height','text':'HEAD=2100','position_world':{'x':700,'y':100,'z':0}}]
    c['doc']=normalized_model(native(c),c['doc']);opening=c['doc']['entities'][-2]['entity_id'];note=c['doc']['entities'][-1]['entity_id']
    target={'id':opening,'source_entity_ids':[opening],'clearance_footprint':footprint(box(500,0,1500,200))}
    config={'schema':OPENING_HEIGHT_SCHEMA,'conventions':[{'id':'head','pattern':r'HEAD=(?P<value>\d+)','meaning':'head_above_floor','unit':'mm'}],
      'bindings':[{'id':'head','annotation_source_id':note,'convention_id':'head','target_ids':[opening],'reference_z_mm':0,
        'policy':'follow_source','relation':{'kind':'explicit_source_scope','reason':'Exact independent current source target'}}]}
    dec={'opening_annotation_bindings':config,'object_overrides':{opening:{'base_z_mm':900,'height_mm':1200,'reason':'Case confirmed sill and source height'}}}
    adopted,audit=resolve_opening_heights(c['doc'],[target],dec);assert audit['all_pass']
    binding=adopted['object_overrides'][opening]['opening_height_binding'];parts=[]
    for n,(x0,x1,z,h,role)in enumerate([(0,500,0,3000,'side'),(1500,4000,0,3000,'side'),(500,1500,0,900,'sill'),(500,1500,2100,900,'lintel')]):
        row=deepcopy(host);row.update(entity_id=f'entity:{200+n}',group_id=f'window/{role}/{n}',base_z_mm=z,height_mm=h)
        row['footprint']=footprint(box(x0,0,x1,200));row['volume_mm3']=(x1-x0)*200*h
        row['provenance'].update(id=row['group_id'],outer=deepcopy(row['footprint']['outer']),base_z_mm=z,height_mm=h,opening_ids=[opening],opening_part_role=role)
        parts.append(row)
    c['live']['entities']=parts+c['live']['entities'][1:]
    c['live']['references']=[{'entity_id':'entity:400','group_id':opening,'provenance':{'category':'opening','mode':'reference_edges',
        'source_entity_ids':[opening],'source_handles':['WIN1'],'opening_height_binding':binding}}]
    # Actual initial SKP stores the same binding on all cut material parts.
    # A sparse native update replaces only changed parts; old sides survive.
    for row in parts:row['provenance']['opening_height_bindings']={opening:deepcopy(binding)}
    c['opening_id']=opening;return c


@pytest.mark.parametrize('head',[1600,2350])
def test_annotation_only_sync_recomputes_only_bound_family_and_matches_full_planner(tmp_path,head):
    from test_model_sync import native,applied_snapshot
    from dwg_semantic.component_index import make_index
    from dwg_semantic.model_sync import _index,build_model_sync_plan
    c=bound_sync_case(tmp_path);index=make_index(c['doc'],_index(c['doc']),c['live'])
    rows=deepcopy(c['raw']['entities']);rows[-1]['text']='HEAD='+str(head)
    cad=native(c,rows)
    full=build_model_sync_plan(c['doc'],cad,c['live'])
    inc=build_model_sync_plan(c['doc'],cad,c['live'],component_index=index)
    for field in ['targets','create','difference_summary']:assert inc[field]==full[field]
    assert inc['incremental_recognition']['recomputed_families']==1
    assert inc['incremental_recognition']['reused_families']==2
    after=applied_snapshot(c,inc)
    expected=2*4000*200*3000+600*200*3000-1000*200*(head-900)
    assert sum(r['volume_mm3']for r in after['entities'])==pytest.approx(expected)
    assert build_model_sync_plan(c['doc'],native(c,rows),after)['status']=='up_to_date'
    rows[-1]['text']='HEAD=2200'
    second=build_model_sync_plan(c['doc'],native(c,rows),after)
    c['live']=after
    after=applied_snapshot(c,second)
    assert sum(r['volume_mm3']for r in after['entities'])==pytest.approx(2*4000*200*3000+600*200*3000-1000*200*1300)


@pytest.mark.parametrize('change',['delete','bad_unit','outside_host','override_conflict'])
def test_changed_bound_annotation_cannot_disappear_or_override_without_evidence(tmp_path,change):
    from test_model_sync import native
    from dwg_semantic.model_sync import build_model_sync_plan
    from dwg_semantic.live_repair import LiveRepairError
    c=bound_sync_case(tmp_path);rows=deepcopy(c['raw']['entities'])
    if change=='delete':rows.pop()
    if change=='bad_unit':rows[-1]['text']='HEAD=2.1m'
    if change=='outside_host':rows[-1]['text']='HEAD=3200'
    if change=='override_conflict':
        c['live']['references'][0]['provenance']['opening_height_binding']['policy']='confirmed_override'
        for f in c['live']['references'][0]['provenance']['opening_height_binding']['fields'].values():f['binding']['policy']='confirmed_override'
        for row in c['live']['entities']:
            if row['provenance'].get('opening_height_bindings'):
                bound=row['provenance']['opening_height_bindings'][c['opening_id']];bound['policy']='confirmed_override'
                for field in bound['fields'].values():field['binding']['policy']='confirmed_override'
        rows[-1]['text']='HEAD=2350'
    with pytest.raises(LiveRepairError):build_model_sync_plan(c['doc'],native(c,rows),c['live'])


def test_same_revision_conflict_never_chooses_an_arbitrary_height_binding(tmp_path):
    from dwg_semantic.annotation_bindings import applied_opening_height_bindings
    c=bound_sync_case(tmp_path);proofs=[r['provenance']for r in c['live']['entities']]
    altered=deepcopy(proofs[0]);altered['opening_height_bindings'][c['opening_id']]['adopted_range_mm'][1]+=17
    with pytest.raises(ValueError,match='same source revision'):applied_opening_height_bindings([*proofs,altered],c['live'])


def test_applied_revision_timestamp_cannot_replace_actual_opening_geometry_validation(tmp_path):
    from test_model_sync import native
    from dwg_semantic.live_repair import LiveRepairError
    from dwg_semantic.model_sync import build_model_sync_plan
    c=bound_sync_case(tmp_path);proof=c['live']['entities'][0]['provenance']
    proof['model_sync_source_state']={'observed_at_utc':'2026-10-29T00:00:00+00:00','entities':{e['entity_id']:e for e in c['doc']['entities']},
        'material':[footprint(box(0,0,4000,200))],'plane_z_mm':0}
    proof['opening_height_bindings'][c['opening_id']]['adopted_range_mm'][1]+=200
    with pytest.raises(LiveRepairError,match='實際'):build_model_sync_plan(c['doc'],native(c),c['live'])


@pytest.mark.parametrize('change',['deleted','moved','plane_changed'])
def test_changed_height_bound_opening_target_requires_local_rebinding_before_material_write(tmp_path,change):
    from test_model_sync import native
    from dwg_semantic.live_repair import LiveRepairError
    from dwg_semantic.model_sync import build_model_sync_plan
    c=bound_sync_case(tmp_path)
    rows=deepcopy(c['raw']['entities'])
    if change=='deleted':rows=[r for r in rows if r['source_handle']!='WIN1']
    else:
        entity=next(r for r in rows if r['source_handle']=='WIN1')
        for point in entity['vertices_world']:point[0 if change=='moved'else 2]+=100
    with pytest.raises(LiveRepairError,match='target|目標'):
        build_model_sync_plan(c['doc'],native(c,rows),c['live'])
