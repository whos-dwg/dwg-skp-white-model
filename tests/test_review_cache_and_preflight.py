from copy import deepcopy
import json
import pytest
from dwg_semantic.review_cache import ReviewCache
from dwg_semantic.native_preflight import prepare_review_geometry, probe_native_geometry
from dwg_semantic.skp_native import discover_library


def component(identity='wall', x=0):
    return {'id':identity,'name':identity,'mode':'solid_extrusion','category':'architectural_wall',
            'outer':[[x,0],[x+1000,0],[x+1000,200],[x,200]],'holes':[],
            'source_entity_ids':['source-'+identity],'base_z_mm':0,'height_mm':3000}


def sdk_available():
    try:
        discover_library()
        return True
    except FileNotFoundError:
        return False


def test_cache_rebuilds_changed_dependency_runtime_and_corrupt_result(tmp_path):
    calls=[]
    def calculate():
        calls.append(1)
        return {'actual':len(calls)}
    cache=ReviewCache(tmp_path,runtime='one')
    assert cache.run('stage',{'source':'a'},calculate)=={'actual':1}
    assert cache.run('stage',{'source':'a'},calculate)=={'actual':1}
    assert cache.run('stage',{'source':'b'},calculate)=={'actual':2}
    path=tmp_path/(cache.events[0]['key']+'.json')
    row=json.loads(path.read_text());row['result']={'actual':'forged'}
    path.write_text(json.dumps(row))
    assert cache.run('stage',{'source':'a'},calculate)=={'actual':3}
    assert ReviewCache(tmp_path,runtime='two').run('stage',{'source':'a'},calculate)=={'actual':4}


def test_cached_presentations_verify_saved_bytes_before_reuse(tmp_path):
    from dwg_semantic.review_cache import cached_review_artifacts, _active_cache
    calls=[]
    @cached_review_artifacts
    def render(result,output):
        calls.append(result)
        (output/'preview.svg').write_text(str(result))
        return ['preview.svg']
    cache=ReviewCache(tmp_path/'cache',runtime='test-runtime')
    token=_active_cache.set(cache)
    try:
        render({'actual':1},tmp_path);render({'actual':1},tmp_path)
        assert len(calls)==1
        (tmp_path/'preview.svg').write_text('corrupt preview')
        render({'actual':1},tmp_path)
        assert len(calls)==2
        render({'actual':2},tmp_path)
        assert len(calls)==3
    finally:
        _active_cache.reset(token)


def test_source_coverage_cache_rebuilds_only_changed_source_and_material(tmp_path):
    from dwg_semantic.source_accounting import final_source_accounting
    from dwg_semantic.review_cache import _active_cache
    rows=[]
    for i,x in [('a',0),('b',3000)]:
        rows.append({'entity_id':i,'handle':i,'type':'LWPOLYLINE','closed':True,
            'owner_block':'*Model_Space','source_file':'synthetic.dwg','layer':'Walls',
            'vertices':[{'x':x,'y':y,'z':0}for x,y in component(i,x)['outer']]})
    payload={'groups':[component('a'),component('b',3000)],'references':[],'excluded':[]}
    for group in payload['groups']:group['source_entity_ids']=[group['id']]
    config={'layer_mapping':{'Walls':{'category':'architectural_wall'}},'object_overrides':{}}
    cache=ReviewCache(tmp_path,runtime='test-runtime')
    def run(document,plan):
        start=len(cache.events)
        token=_active_cache.set(cache)
        try:return final_source_accounting(document,plan,config),cache.events[start:]
        finally:_active_cache.reset(token)
    audit,_=run({'entities':rows},payload)
    assert audit['all_accounted']
    changed=deepcopy(payload);changed['groups'][0]['outer'][1][0]-=20
    audit,warm=run({'entities':rows},changed)
    assert not audit['all_accounted']
    events=[e for e in warm if e['stage']=='source_boundary_coverage']
    assert sum(e['reused']for e in events)==1 and sum(not e['reused']for e in events)==1
    moved=deepcopy(rows);moved[0]['vertices'][0]['x']-=50
    audit,source_changed=run({'entities':moved},payload)
    assert not audit['all_accounted']
    assert sum(e['reused']for e in source_changed if e['stage']=='source_boundary_coverage')==1
    deleted=deepcopy(payload);deleted['groups']=deleted['groups'][:1]
    audit,_=run({'entities':rows[:1]},deleted)
    assert audit['all_accounted'] and len(audit['records'])==1


@pytest.mark.skipif(not sdk_available(),reason='SketchUp C API not installed')
def test_real_native_probe_reuses_only_unchanged_components(tmp_path):
    payload={'groups':[component('a'),component('b',3000)],'blockers':[]}
    cache=ReviewCache(tmp_path,runtime='test-runtime')
    first=probe_native_geometry(payload,cache)
    assert first['status']=='pass' and not payload['blockers']
    assert cache.report()['recomputed']==2
    changed=deepcopy(payload);changed['groups'][1]['height_mm']=3200
    next_cache=ReviewCache(tmp_path,runtime='test-runtime')
    second=probe_native_geometry(changed,next_cache)
    assert second['status']=='pass' and not changed['blockers']
    assert next_cache.report()['recomputed']==1 and next_cache.report()['reused']==1
    assert second['checks'][1]['expected_volume_mm3']==640000000


@pytest.mark.skipif(not sdk_available(),reason='SketchUp C API not installed')
def test_point_contact_fails_before_approval_and_exact_partition_passes(tmp_path):
    group=component()
    group['outer']=[[0,0],[1000,0],[1000,200],[1800,200],[1800,1000],[0,1000]]
    group['holes']=[[[1000,200],[1500,400],[1200,700]]]
    invalid={'groups':[deepcopy(group)],'blockers':[]}
    cache=ReviewCache(tmp_path,runtime='test-runtime')
    assert probe_native_geometry(invalid,cache)['status']=='fail'
    fixed={'groups':[group],'blockers':[]}
    prepare_review_geometry(fixed)
    assert len(fixed['groups'])>1
    assert fixed['material_manifold_partition_audit'][0]['symmetric_difference_mm2']==0
    assert probe_native_geometry(fixed,cache)['status']=='pass'
    assert not fixed['blockers']
