"""Dependency reuse is checked against the complete planner and native evidence."""
from copy import deepcopy
import json
from unittest.mock import patch

import pytest
from dwg_semantic.cad_model import normalized_model
from dwg_semantic.component_index import (make_index, load_index, persist_verified, family_id,
                                         snapshot_evidence, source_delta)
from dwg_semantic.model_sync import _index, build_model_sync_plan
from test_model_sync import case, native, poly, applied_snapshot
from test_slab_sync import slab_case, rectangle, apply_slab


def cached(c, path):
    index=make_index(c['doc'],_index(c['doc']),c['live'])
    persist_verified(path,index)
    result,status=load_index(path,c['doc'],c['live'])
    assert status=='verified'
    return result


def equivalent(c, rows, index):
    cad=native(c,rows)
    full=build_model_sync_plan(c['doc'],cad,c['live'])
    incremental=build_model_sync_plan(c['doc'],cad,c['live'],component_index=index)
    for field in ('status','targets','create','create_containers','difference_summary'):
        assert incremental[field]==full[field],field
    return incremental


@pytest.mark.parametrize('change',['repeat','edit','add','delete','cavity','layer','redraw'])
def test_incremental_geometry_equals_complete_planner(tmp_path,change):
    c=case(tmp_path);index=cached(c,tmp_path/'index.json');rows=deepcopy(c['raw']['entities'])
    if change=='edit':rows[0]=poly('W1',0,3500)
    if change=='add':rows.append(poly('NEW',30000,2000))
    if change=='delete':rows.pop(0)
    if change=='layer':rows[0]=poly('W1',0,4000,'A-WALL-NEW')
    if change=='redraw':rows[0]=poly('REDRAW',0,4000)
    if change=='cavity':
        e=poly('INNER',500,100);e['vertices_world']=[[500,50,0],[600,50,0],[600,150,0],[500,150,0]];rows.append(e)
    p=equivalent(c,rows,index)
    stats=p['incremental_recognition']
    assert stats['recomputed_families']==(0 if change in ('repeat','add')else 1)
    assert stats['reused_families']==(3 if change in ('repeat','add')else 2)
    if change=='redraw':
        assert len(stats['source_delta']['added'])==len(stats['source_delta']['deleted'])==1


@pytest.mark.parametrize('change',['geometry','guid','path','root','reference','undo','redo','source','runtime','corrupt','edge'])
def test_stale_or_corrupt_index_is_rebuilt_without_skipping_actual_checks(tmp_path,change):
    c=case(tmp_path);path=tmp_path/'index.json';index=cached(c,path)
    if change=='geometry':c['live']['entities'][0]['footprint']['outer'][1][0]+=10
    if change=='guid':c['live']['model']['guid']='other'
    if change=='path':c['live']['model']['path']='other.skp'
    if change in ('root','undo','redo'):c['live']['root']['live_geometry_state']=change
    if change=='reference':c['live']['global_read']['inventory_sha256']='f'*64
    if change=='source':c['doc']['intake']['dependencies']=[{'path':'different','sha256':'a'*64}]
    if change=='runtime':
        with patch('dwg_semantic.component_index.runtime_identity',return_value='new-runtime'):
            assert load_index(path,c['doc'],c['live'])[0]is None
        return
    if change=='corrupt':path.write_text('{broken')
    if change=='edge':
        from dwg_semantic.sync_decisions import digest
        index['components'][next(iter(index['components']))]['sources']=[]
        index.pop('sha256');index['sha256']=digest(index);persist_verified(path,index)
    assert load_index(path,c['doc'],c['live'])[0]is None


def test_direct_planner_cannot_accept_a_cache_for_drifted_actual_mesh(tmp_path):
    c=case(tmp_path);index=cached(c,tmp_path/'index.json')
    c['live']['entities'][0]['footprint']['outer'][1][0]-=10
    p=build_model_sync_plan(c['doc'],native(c),c['live'],component_index=index)
    assert p['incremental_recognition']['recomputed_families']==3
    assert p['targets']


def test_failed_atomic_publish_preserves_previous_successful_generation(tmp_path):
    c=case(tmp_path);path=tmp_path/'index.json';index=cached(c,path);previous=path.read_bytes()
    with patch('dwg_semantic.component_index.os.replace',side_effect=OSError('injected disk failure')):
        with pytest.raises(OSError):persist_verified(path,{**index,'bad':'candidate'})
    assert path.read_bytes()==previous and not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('change',['repeat','wall','hole','drop','extent'])
def test_whole_slab_dependencies_and_single_shell_equal_complete_planner(tmp_path,change):
    c=slab_case(tmp_path,stepped=True);index=cached(c,tmp_path/'index.json');rows=deepcopy(c['raw']['entities'])
    if change=='wall':rows[0]=poly('W1',0,3500)
    if change=='hole':rows[-2]=rectangle('H1',4500,1200,800,1000,'S-OPENING')
    if change=='drop':rows[-1]=rectangle('Z1',-1000,-1000,3200,5000,'S-DROP')
    if change=='extent':rows[-3]=rectangle('F1',-1000,-1000,8000,5000)
    p=equivalent(c,rows,index)
    assert p['incremental_recognition']['recomputed_slabs']==int(change in ('hole','drop','extent'))
    assert p['incremental_recognition']['recomputed_families']==int(change=='wall')


def test_roof_level_dependency_recomputes_walls_and_columns(tmp_path):
    from dwg_semantic.modeling_standard import FIXED
    from shapely.geometry import Polygon
    c=slab_case(tmp_path,roof=True,hole=False)
    c['live']['root'].update(modeling_standard=deepcopy(FIXED),fixed_standard_audit={'standard':deepcopy(FIXED),'all_pass':True,'issues':[],'fire_body_source_entity_ids':[]})
    for r in c['live']['entities']:
        r['height_mm']=3200;r['volume_mm3']=Polygon(r['footprint']['outer']).area*3200;r['provenance']['height_mm']=3200
    index=cached(c,tmp_path/'index.json');rows=deepcopy(c['raw']['entities'])
    rows[-1]=rectangle('F1',-1000,-1000,30000,5000,z=100)
    p=equivalent(c,rows,index)
    assert p['incremental_recognition']['recomputed_families']==3
    assert {r['category']for r in p['create']}=={'architectural_wall','column','slab'}


def test_repeat_after_verified_add_and_delete_uses_successful_current_sources(tmp_path):
    c=case(tmp_path);rows=[*c['raw']['entities'],poly('NEW',30000,2000)]
    first=build_model_sync_plan(c['doc'],native(c,rows),c['live']);c['live']=applied_snapshot(c,first)
    sources=_index(normalized_model(native(c,rows),c['doc']))
    index=make_index(c['doc'],sources,c['live'])
    p=equivalent(c,rows,index);assert p['incremental_recognition']['recomputed_families']==0
    p=equivalent(c,c['raw']['entities'],index);assert len(p['targets'])==1 and not p['create']


@pytest.mark.parametrize('window', [False, True])
def test_bound_opening_dependency_preserves_clearance_sill_and_lintel(tmp_path, window):
    from test_closed_opening_source_contract import changed, fixture, occupancy
    from test_common_arrangement_sync import current_native
    from test_sync_decisions import resolve_job_context

    c = fixture(tmp_path, window=window)
    state = c['state']
    context = resolve_job_context(c['job'], c['doc'], state)
    assert context['status'] == 'aligned'
    index = make_index(c['doc'], _index(c['doc']), state, context)
    unchanged = build_model_sync_plan(c['doc'], current_native(c['doc']), state,
                                      decision_context=context, component_index=index)
    assert unchanged['status'] == 'up_to_date'
    assert unchanged['targets'] == unchanged['create'] == []

    observation = current_native(changed(c))
    observation['native_extract']['database']['insunits'] = c['doc']['database']['insunits']
    full = build_model_sync_plan(c['doc'], observation, state, decision_context=context)
    incremental = build_model_sync_plan(c['doc'], observation, state,
                                        decision_context=context, component_index=index)
    for field in ('status', 'targets', 'create', 'difference_summary'):
        assert incremental[field] == full[field]
    assert incremental['incremental_recognition']['recomputed_families'] == 1
    after = applied_snapshot({'live': state}, incremental)['entities']
    from shapely.geometry import box
    opening = box(1170, 310, 2165, 490)
    bottom, top = (830, 2300) if window else (0, 2130)
    assert occupancy(after, (bottom + top) / 2).intersection(opening).area < 1e-6
    assert occupancy(after, top).intersection(opening).area == pytest.approx(opening.area)
    if window:
        assert occupancy(after, bottom - 1).intersection(opening).area == pytest.approx(opening.area)
    expected_volume = ((4875 - 170) + (19300 - 16000)) * 180 * 3370 - opening.area * (top - bottom)
    assert sum(row['volume_mm3'] for row in after) == pytest.approx(expected_volume)
