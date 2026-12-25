"""Actual CAD annotation extraction -> height adoption -> native SKP reopen."""
from copy import deepcopy
import json,os
from pathlib import Path
import pytest
from dwg_semantic.annotation_bindings import OPENING_HEIGHT_SCHEMA,opening_height_targets
from dwg_semantic.modeling import model_entities,prepare_model,write_model
from dwg_semantic.plan_geometry import layer_of,shape_of

pytestmark=pytest.mark.skipif(not os.environ.get('DWG_OPENING_HEIGHT_TEST_JSON'),reason='Native opening-height CAD fixture required')


def native_case():
    doc=json.loads(Path(os.environ['DWG_OPENING_HEIGHT_TEST_JSON']).read_text(encoding='utf-8'))
    rows=model_entities(doc)
    dec={'source_sha256':doc['intake']['source_sha256'],'layer_mapping':{
        'MATERIAL-BOUNDARY':{'category':'architectural_wall','base_z_mm':0,'height_mm':3500,'footprint_confirmed':True},
        'OPENING-BOUNDARY':{'category':'opening','base_z_mm':0,'height_mm':1900,'footprint_confirmed':True},
        'SOURCE-HEIGHT':{'category':'reference','reason':'Actual native annotation evidence'}},'object_overrides':{}}
    targets=sorted(opening_height_targets(doc,{},dec),key=lambda t:shape_of(t['clearance_footprint']).centroid.x)
    assert len(targets)==3
    specs=[('TEXT','OPEN_H=2170mm','clear_height',0,0),('MTEXT','SILL=930mm','sill_above_floor',0,0),
           ('ATTRIB','HEAD=2640mm','head_above_floor',1,837),('MLEADER','HEAD=2410mm','head_above_floor',2,645)]
    config={'schema':OPENING_HEIGHT_SCHEMA,'conventions':[],'bindings':[]}
    for n,(kind,text,meaning,target,base)in enumerate(specs):
        notes=[e for e in rows if e['type']==kind and e.get('text')==text];assert len(notes)==1,(kind,text)
        key=targets[target]['id'];dec['object_overrides'][key]={'height_mm':1900,'base_z_mm':base,'reason':'Test case confirmed floor/sill; source head controls upper clearance'}
        if kind=='ATTRIB':assert notes[0]['is_instance_value']and notes[0]['text']!='HEAD=9999mm'
        config['conventions'].append({'id':str(n),'pattern':text.split('=')[0]+r'=(?P<value>\d+)(?P<unit>mm)','meaning':meaning})
        config['bindings'].append({'id':str(n),'annotation_source_id':notes[0]['entity_id'],'convention_id':str(n),
            'target_ids':[key],'reference_z_mm':0,'policy':'follow_source','relation':{'kind':'leader_attachment'if kind=='MLEADER'else'explicit_source_scope',
                'reason':'Actual native annotation and independently specified synthetic target relationship'}})
    dec['opening_annotation_bindings']=config
    return doc,dec


def test_real_TEXT_MTEXT_ATTRIB_MLEADER_bindings_make_exact_clearance_ranges():
    doc,dec=native_case();payload=prepare_model(doc,{},dec)
    assert not payload['blockers'],payload['blockers']
    assert payload['opening_height_binding_audit']['all_pass']
    assert sorted((r['base_z_mm'],r['height_mm'])for r in payload['opening_audit'])==[(645,1765),(837,1803),(930,2170)]
    assert len([r for r in payload['references']if r.get('opening_height_binding')])==3


@pytest.mark.skipif(os.environ.get('DWG_RUN_NATIVE_TESTS')!='1',reason='SketchUp C API integration required')
def test_extracted_height_bindings_survive_actual_saved_SKP_and_independent_reopen(tmp_path):
    doc,dec=native_case();payload=prepare_model(doc,{},dec);assert not payload['blockers'],payload['blockers']
    qa=write_model(payload,tmp_path/'native-source-heights.skp')
    assert qa['all_pass']and all(r['pass']for r in qa['checks'])


def test_actual_annotation_deleted_or_literal_unit_changed_blocks_new_adoption():
    doc,dec=native_case();key=dec['opening_annotation_bindings']['bindings'][0]['annotation_source_id']
    for source in model_entities(doc):
        if source['entity_id']==key:source['text']='OPEN_H=2.170m'
    payload=prepare_model(doc,{},dec)
    assert any(r['code']=='opening_height_binding_unresolved'for r in payload['blockers'])
