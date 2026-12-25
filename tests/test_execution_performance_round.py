"""Work counts and correctness under unrelated data, mutations and corruption."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.review_cache import ReviewCache


def test_memory_reuse_does_not_reread_record_or_share_mutable_result(tmp_path):
    cache=ReviewCache(tmp_path,runtime='isolated')
    calls=[]
    def compute():calls.append(1);return {'nested':[{'actual':17}]}
    first=cache.run('evidence',{'source':[1,2]},compute)
    first['nested'][0]['actual']=999
    original=Path.read_text
    reads=[]
    def counted(path,*args,**kwargs):reads.append(path);return original(path,*args,**kwargs)
    with patch.object(Path,'read_text',counted):
        second=cache.run('evidence',{'source':[1,2]},compute)
    assert second=={'nested':[{'actual':17}]} and not reads and len(calls)==1
    assert cache.events[-1]['reason']=='verified_operation_memory'
    cache.run('evidence',{'source':[1,3]},compute)
    assert len(calls)==2


def test_memory_still_revalidates_artifacts_and_detects_cache_mutation(tmp_path):
    cache=ReviewCache(tmp_path,runtime='isolated');calls=[];artifact=tmp_path/'render.svg'
    def compute():calls.append(1);artifact.write_text('current');return {'bytes':'current'}
    valid=lambda row:artifact.read_text()==row['bytes']
    cache.run('render',{},compute,validate=valid)
    artifact.write_text('changed')
    cache.run('render',{},compute,validate=valid)
    assert len(calls)==2
    record=tmp_path/(cache.events[-1]['key']+'.json')
    record.write_text('{}')
    cache.run('render',{},compute,validate=valid)
    assert len(calls)==3


def test_explicit_uncached_reference_keeps_computing():
    cache=ReviewCache(None,runtime='isolated');calls=[]
    for _ in range(2):cache.run('reference',{},lambda:calls.append(1)or{'value':17})
    assert len(calls)==2 and not any(e['reused']for e in cache.events)


@pytest.mark.parametrize('angle',[19,-83])
def test_note_only_change_reuses_both_material_domains_and_local_change_rebuilds_one(tmp_path,angle):
    from test_network_scopes import source_document,run
    from dwg_semantic.plan_geometry import shape_of
    document=source_document(angle)
    original,cold=run(document,tmp_path/'domains')
    document['entities'].append({'entity_id':'unrelated-note','handle':'note','owner_block':'*Model_Space',
        'type':'TEXT','layer':'another-consultant-note','text':'HEAD=2279mm','position_world':{'x':123456,'y':-654321,'z':0}})
    unchanged,warm=run(document,tmp_path/'domains')
    domains=[e for e in warm.events if e['stage']=='coupled_source_domain']
    assert len(domains)==2 and all(e['reused']for e in domains)
    assert unchanged==original
    for entity in document['entities'][:2]:
        for point in entity['vertices']:point['x']+=37
    changed,local=run(document,tmp_path/'domains')
    domains=[e for e in local.events if e['stage']=='coupled_source_domain']
    assert sum(not e['reused']for e in domains)==1 and sum(e['reused']for e in domains)==1
    forced,_=run(document,None)
    assert changed==forced


@pytest.mark.parametrize('angle',[13,-71,127])
def test_prepare_and_review_compute_same_recognition_once_and_height_change_reuses_plan(tmp_path,angle):
    from test_shared_job_workflow import fixture
    from dwg_semantic.workflow_io import _read,_write
    from dwg_semantic.classifier import classify_document
    from dwg_semantic.base_assembly import prepare_base_job
    from dwg_semantic.pipeline import review_job
    from dwg_semantic import plan_recognition
    job,document,decisions,_=fixture(tmp_path,angle=angle,offset=(7311,-9287),layer='unfamiliar-wall')
    rules=_read(job/'rules.json');rules['layer_semantics']['architectural_wall']=['unfamiliar-wall']
    _write(job/'rules.json',rules)
    classification=classify_document(document,rules)
    _write(job/'classification.json',classification)
    with patch.object(plan_recognition,'recognize_plan',wraps=plan_recognition.recognize_plan)as recognize:
        assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
        assert review_job(job)['status']=='ready_for_confirmation'
        assert recognize.call_count==1
    old=_read(job/'model.plan.json')
    # A decision height changes 3D, not planar source topology.
    decisions=_read(job/'decisions.json');decisions['layer_mapping']['unfamiliar-wall']['height_mm']+=137
    import shutil
    changed_job=tmp_path/'changed-height'
    shutil.copytree(job,changed_job)
    (changed_job/'prepared-building-base.plan.json').unlink()
    _write(changed_job/'decisions.json',decisions)
    with patch.object(plan_recognition,'recognize_plan',wraps=plan_recognition.recognize_plan)as recognize:
        assert prepare_base_job(changed_job,changed_job/'prepared-building-base.plan.json')['status']=='ready_for_review'
        assert review_job(changed_job)['status']=='ready_for_confirmation'
        assert recognize.call_count==0
    changed=_read(tmp_path/'changed-height/model.plan.json')
    assert changed['groups'][0]['height_mm']==old['groups'][0]['height_mm']+137
    assert changed['groups'][0]['outer']==old['groups'][0]['outer']


def test_classification_accepts_complete_slab_inputs_in_one_recognition(tmp_path):
    from test_shared_job_workflow import fixture
    from dwg_semantic.workflow_io import _read
    from dwg_semantic.classifier import classify_document,attach_automatic_plan
    from dwg_semantic import plan_recognition
    job,document,_,_=fixture(tmp_path)
    rules=_read(job/'rules.json');slabs={'enabled':False}
    cache=ReviewCache(tmp_path/'cache')
    with patch.object(plan_recognition,'recognize_plan',wraps=plan_recognition.recognize_plan)as recognize:
        result=classify_document(document,rules,slab_decisions=slabs,review_cache=cache)
        attach_automatic_plan(result,document,rules,slab_decisions=slabs,review_cache=cache)
        assert recognize.call_count==1


def test_offline_reader_compiles_once_invalidates_toolchain_and_rejects_tamper(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import re
    import dwg_semantic.intake as intake
    import dwg_semantic.cad_reader as module
    from dwg_semantic.workflow_io import WorkflowError
    core=tmp_path/'autocad/accoreconsole.exe';core.parent.mkdir();core.write_bytes(b'core')
    for name in ['accoremgd','acdbmgd','acmgd']:(core.parent/(name+'.dll')).write_bytes(name.encode())
    dotnet=tmp_path/'dotnet.exe';dotnet.write_bytes(b'offline sdk')
    monkeypatch.delenv('DWG_SKP_READER_CACHE',raising=False)
    monkeypatch.setattr(intake,'_find_autocad',lambda:core)
    monkeypatch.setattr(module.shutil,'which',lambda _:str(dotnet))
    sdk=['8.0.401'];compiles=[]
    monkeypatch.delenv('DWG_SKP_DOTNET_TFM', raising=False)
    monkeypatch.setattr(module.subprocess,'run',lambda *a,**k:SimpleNamespace(
        returncode=0,stdout=f'{sdk[0]} [fixture SDK]\n'.encode()))
    def compile(command,**kwargs):
        project=Path(command[2]);name=re.search(r'<AssemblyName>(.*?)</AssemblyName>',project.read_text()).group(1)
        target=re.search(r'<TargetFramework>(.*?)</TargetFramework>',project.read_text()).group(1)
        assert target == 'net8.0-windows'
        assembly=project.parent/('bin/Release/'+target+'/'+name+'.dll');assembly.parent.mkdir(parents=True,exist_ok=True)
        assembly.write_bytes(b'compiled from fixture toolchain');compiles.append(project)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(intake,'_run',compile)
    first={};a=module.build_reader(tmp_path/'cache',observation=first)
    second={};assert module.build_reader(tmp_path/'cache',observation=second)==a
    assert len(compiles)==1 and not first['compile_reused'] and second['compile_reused']
    (core.parent/'acdbmgd.dll').write_bytes(b'new API reference')
    b=module.build_reader(tmp_path/'cache');assert b!=a and len(compiles)==2
    sdk[0]='8.0.402';c=module.build_reader(tmp_path/'cache');assert c!=b and len(compiles)==3
    c.write_bytes(b'altered executable')
    with pytest.raises(WorkflowError,match='快取已變更'):module.build_reader(tmp_path/'cache')
    assert len(compiles)==3


def test_prebuilt_reader_cache_priority_and_source_identity_without_build(tmp_path, monkeypatch):
    import hashlib
    from dwg_semantic.intake import cad_environment, cad_reader

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    core = tmp_path / 'accoreconsole.exe'
    references = {}
    for name in ('AcCoreMgd', 'AcDbMgd', 'AcMgd'):
        path = core.parent / (name.lower() + '.dll')
        path.write_bytes(name.encode())
        references[name] = sha(path)
    dotnet = tmp_path / 'dotnet'
    target, sdk = 'net10.0-windows', '10.0.403'
    appdata = tmp_path / 'appdata'
    monkeypatch.setenv('LOCALAPPDATA', str(appdata))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.delenv('DWG_SKP_READER_CACHE', raising=False)
    monkeypatch.setattr(cad_environment, '_find_autocad', lambda: core)
    monkeypatch.setattr(cad_reader.shutil, 'which', lambda _: str(dotnet))
    monkeypatch.setattr(cad_reader, '_reader_sdk', lambda *args: (target, sdk))

    def unexpected(*args, **kwargs):
        pytest.fail('A prebuilt hit must avoid both cache writes and dotnet build/restore')

    monkeypatch.setattr(cad_environment, '_run', unexpected)
    monkeypatch.setattr(cad_reader, '_reader_environment', unexpected)
    source = Path(cad_reader.__file__).with_name('adapters') / 'AutoCadExtract.cs'
    identity = {
        'schema': 'dwg-offline-reader-build-v2', 'source_sha256': sha(source),
        'build_recipe_sha256': cad_reader._PREVIOUS_RECIPE, 'autocad': str(core.resolve()),
        'references': references, 'dotnet': str(dotnet.resolve()), 'sdk': sdk,
        'target': target, 'configuration': 'Release', 'implicit_usings': True,
    }

    def prebuilt(cache, build_identity):
        _, build, assembly = cad_reader._build_paths(cache, build_identity)
        assembly.parent.mkdir(parents=True)
        assembly.write_bytes(b'prebuilt fixture')
        cad_reader._write(build / 'compiled-reader.json', {
            'identity': build_identity, 'assembly_sha256': sha(assembly),
        })
        return assembly

    import os
    user_cache = (appdata if os.name == 'nt' else tmp_path / '.cache') / 'dwg-skp' / 'cad-reader-cache'
    job_cache = tmp_path / 'job' / '.reader-cache'
    env_cache = tmp_path / 'explicit-cache'
    fallback = prebuilt(job_cache, identity)
    prebuilt(user_cache, {**identity, 'source_sha256': '0' * 64})
    assert cad_reader.build_reader(fallback_directory=job_cache) == fallback
    shared = prebuilt(user_cache, identity)
    observed = {}
    assert cad_reader.build_reader(fallback_directory=job_cache, observation=observed) == shared
    assert observed['compile_reused'] and observed['compile_seconds'] == 0
    explicit = prebuilt(env_cache, identity)
    monkeypatch.setenv('DWG_SKP_READER_CACHE', str(env_cache))
    assert cad_reader.build_reader(fallback_directory=job_cache) == explicit


def test_same_source_id_does_not_reuse_changed_complete_material_input(tmp_path):
    cache=ReviewCache(tmp_path,runtime='isolated');inputs={'source_id':'unchanged','coordinates':[1,2],'material':[3,4]}
    calls=[]
    def compute():calls.append(1);return deepcopy(inputs)
    first=cache.run('proof',inputs,compute)
    assert cache.run('proof',deepcopy(inputs),compute)==first and len(calls)==1
    inputs['material'][0]=27
    assert cache.run('proof',inputs,compute)!=first and len(calls)==2
    inputs['coordinates'][1]=31
    assert cache.run('proof',inputs,compute)['coordinates'][1]==31 and len(calls)==3


def test_shared_actual_contour_is_hashed_once_per_audit_and_material_edit_invalidates(tmp_path):
    import dwg_semantic.review_cache as module
    from dwg_semantic.source_accounting import final_source_accounting
    from test_review_cache_and_preflight import component
    group=component();shape={'outer':group['outer'],'holes':[]};source=[]
    ring=group['outer']
    for n,(a,b)in enumerate(zip(ring,ring[1:]+ring[:1])):
        source.append({'entity_id':str(n),'handle':str(n),'type':'LINE','owner_block':'*Model_Space','layer':'Walls',
            'start':{'x':a[0],'y':a[1]},'end':{'x':b[0],'y':b[1]}})
    group['source_entity_ids']=[row['entity_id']for row in source]
    payload={'groups':[group],'references':[],'excluded':[]};decisions={'layer_mapping':{'Walls':{'category':'architectural_wall'}}}
    original=module.fingerprint;actual_shapes=[]
    def counted(value):
        if isinstance(value,dict)and set(value)=={'outer','holes'}:actual_shapes.append(deepcopy(value))
        return original(value)
    cache=ReviewCache(tmp_path,runtime='isolated');token=module._active_cache.set(cache)
    try:
        with patch.object(module,'fingerprint',counted):
            assert final_source_accounting({'entities':source},payload,decisions)['all_accounted']
            assert len(actual_shapes)==1
            group['outer'][1][0]-=37
            assert not final_source_accounting({'entities':source},payload,decisions)['all_accounted']
            assert len(actual_shapes)==2
    finally:module._active_cache.reset(token)


def test_cache_does_not_equate_booleans_with_numeric_inputs(tmp_path):
    cache=ReviewCache(tmp_path,runtime='isolated');calls=[]
    for value in [1,True,1.0]:
        result=cache.run('typed-proof',{'coordinate':value},lambda:calls.append(type(value).__name__)or{'type':type(value).__name__})
        assert result['type']==type(value).__name__
    assert calls==['int','bool','float']
