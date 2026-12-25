"""Normal writer roles and production Ruby parent guards, without a live app.

Ruby cases use the existing isolated adapter only when its existing runtime is
explicitly supplied. A skip is not a Ruby execution pass.
"""
from copy import deepcopy
import json,os,subprocess,sys
from pathlib import Path

import pytest

from dwg_semantic.component_assembly import container_name,container_proof,saved_parent
from dwg_semantic.modeling import _component_container

ROOT=Path(__file__).resolve().parents[1]
BRIDGE=Path(os.environ.get('DWG_TEST_BRIDGE',ROOT/'skills/dwg-layered-skp/scripts/sketchup/dwg_live_repair_bridge.rb'))


def slab_case(role):
    manifest={'source_path':'D:/synthetic-only/source.dwg','source_sha256':'a'*64,'dependencies':[]}
    root={'schema':'dwg-skp-model-v2','entity_id':'entity:10','source_manifest':manifest}
    proof={'category':'slab','mode':'boundary_mesh','slab_role':role,'semantic_role':role,
        'slab_system_id':'synthetic-'+role,'source_entity_ids':['a'*16+'::F1']}
    row={'group_id':'whole-slab:'+role,'category':'slab','parent_entity_id':'entity:40','provenance':deepcopy(proof)}
    actual={**deepcopy(row),'entity_id':'entity:500','signature':'synthetic-source-bound-signature'}
    target={k:actual[k]for k in ('entity_id','group_id','parent_entity_id','signature')}
    return {'name':role,'container':{'entity_id':'entity:40','parent_entity_id':'entity:10','name':role},
        'row':row,'snapshot':{'root':root,'protected_entities':[actual]},
        'plan':{'action':'synchronize_model','slab_sync_version':'1.0','targets':[target],
            'model':{'root_entity_id':'entity:10','global_read':{'schema':'dwg-skp-global-read-v1'}},'source':{'manifest':deepcopy(manifest)}},
        'expected':True,'expected_C18':False}


def assembly_case():
    case=slab_case('floor_slab');proof={'category':'curtain_accessory','source_entity_ids':['a'*16+'::GRILLE'],
        'component_assembly':{'schema':'dwg-component-assembly-v1','id':'courtyard-grille','name':'Courtyard grille'}}
    case.update(name='assembly',row={'category':'curtain_accessory','parent_entity_id':'entity:60','provenance':proof},
        container={'entity_id':'entity:60','parent_entity_id':'entity:10','name':container_name(proof),'component_assembly':container_proof(proof)},expected_C18=True)
    return case


def guard_cases():
    cases=[slab_case('floor_slab'),slab_case('overhead_slab'),assembly_case()]
    legacy=slab_case('floor_slab');legacy.update(name='legacy-slab-category',expected_C18=True);legacy['container']['name']='slab';cases.append(legacy)
    for kind in ('wrong-role','foreign-parent-id','foreign-root','unknown-name','missing-source-binding','missing-target','wrong-system','unqualified-root'):
        c=slab_case('floor_slab');c.update(name=kind,expected=False)
        if kind=='wrong-role':c['container']['name']='overhead_slab'
        elif kind=='foreign-parent-id':c['container']['entity_id']='entity:99'
        elif kind=='foreign-root':c['container']['parent_entity_id']='entity:99'
        elif kind=='unknown-name':c['container']['name']='floor alias'
        elif kind=='missing-source-binding':c['snapshot']['protected_entities'][0]['provenance']['source_entity_ids']=[]
        elif kind=='missing-target':c['plan']['targets']=[]
        elif kind=='wrong-system':c['row']['provenance']['slab_system_id']='other-system'
        elif kind=='unqualified-root':c['snapshot']['root']['schema']='unrelated-model'
        cases.append(c)
    c=assembly_case();c.update(name='assembly-mismatch',expected=False,expected_C18=False)
    c['row']['provenance']['component_assembly']['id']='other-assembly';cases.append(c)
    return cases


@pytest.mark.parametrize('role',['floor_slab','overhead_slab'])
def test_normal_writer_uses_slab_role_without_changing_material_category(role):
    c=slab_case(role);proof=c['row']['provenance']
    assert _component_container(proof)==c['container']['name']==role
    assert c['row']['category']==proof['category']=='slab'


def test_existing_assembly_qualification_still_requires_the_actual_parent_proof():
    c=assembly_case();snapshot={'containers':[c['container']]}
    assert saved_parent(c['row'],snapshot)=='entity:60'
    c['row']['provenance']['component_assembly']['id']='other-assembly'
    with pytest.raises(ValueError,match='does not match'):saved_parent(c['row'],snapshot)


def test_parent_guard_wiring_stays_before_start_operation_and_keeps_assembly_rules():
    text=BRIDGE.read_text(encoding='utf-8')
    assert text.index('unless assembly_parent_matches?(container, row, plan, snapshot)')<text.index('model.start_operation(')
    assert 'proof == intent.merge(\'category\' => row[\'category\'])'in text
    assert 'container[:name] == "#{row[\'category\']} / #{intent[\'name\']} [#{intent[\'id\']}]"'in text
    assert "actual[:parent_entity_id] == expected['parent_entity_id']"in text


def run_parent_guard(tmp_path,cases,bridge):
    request=tmp_path/'parent-cases.json';request.write_text(json.dumps({'mode':'parent_contract','cases':cases}),encoding='utf-8')
    env={**os.environ,'DWG_AUDIT_REQUEST_FILE':str(request),'DWG_AUDIT_BRIDGE':str(bridge)}
    home=ROOT/'tests/native_safety'
    run=subprocess.run([sys.executable,'-I','-S','-B',str(home/'embedded_ruby.py'),str(home/'ruby_local_adapter.rb')],env=env,capture_output=True,text=True,encoding='utf-8',timeout=30)
    assert run.returncode==0,run.stdout+'\n'+run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not os.environ.get('DWG_AUDIT_RUBY_HOME'),reason='Existing isolated Ruby runtime unavailable; no environment search or installation')
def test_production_Ruby_parent_contract_table(tmp_path):
    cases=guard_cases();result=run_parent_guard(tmp_path,cases,BRIDGE)
    assert {r['name']:r['parent_matches']for r in result['results']}=={c['name']:c['expected']for c in cases}
    assert result['operations']==[]


@pytest.mark.skipif(not os.environ.get('DWG_AUDIT_RUBY_HOME')or not os.environ.get('DWG_BASELINE_BRIDGE'),reason='Existing isolated Ruby runtime/C18 baseline not configured')
def test_C18_parent_contract_causality(tmp_path):
    cases=guard_cases();result=run_parent_guard(tmp_path,cases,Path(os.environ['DWG_BASELINE_BRIDGE']))
    assert {r['name']:r['parent_matches']for r in result['results']}=={c['name']:c['expected_C18']for c in cases}
