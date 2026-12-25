"""Two source instances, each with multiple openings; exact full-source replay."""
from copy import deepcopy
import hashlib
from pathlib import Path
from unittest.mock import patch
import pytest
from test_change_impact import native_boundary
from test_automatic_plan_recognition import rect
from dwg_semantic import default_rules_path
from dwg_semantic.workflow_io import _read,_write,digest_file
from dwg_semantic.pipeline import inventory_layers,review_job
from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe
from dwg_semantic.source_revision import revise_source_job,identity_map


def make_case(root):
    from dwg_semantic.classifier import classify_document,load_rules
    from dwg_semantic.modeling_standard import seed_standard
    from dwg_semantic.source_profiles import freeze_job_rules
    root.mkdir();source=root/'controlled-source.dwg';source.write_bytes(b'Generic multi-opening source baseline')
    prefix=digest_file(source)[:16];entities=[];systems=[]
    for name,dx in (('near',0),('far',20000)):
        route='building/'+name
        definitions=[('1','A-WALL',0,0,2500,200),('2','A-WALL',2500,0,6000,200),
                     ('3','A-DOOR-PLAN',1000,-50,1800,250),('4','A-WINDOW-PLAN',3500,-50,4300,250),
                     ('5','A-ROOF-BOUNDARY',-500,-500,6500,2000)]
        for handle,layer,x0,y0,x1,y1 in definitions:
            row=rect(handle,layer,x0+dx,y0,x1+dx,y1)
            row.update(entity_id=prefix+':'+route+':'+handle,handle=handle,source_handle=handle,
                source_file=str(source),instance_path=route,original_layer=layer)
            entities.append(row)
        systems.append({'id':name+'-roof','role':'overhead','extent':{'outer':[[dx-500,-500],[dx+6500,-500],[dx+6500,2000],[dx-500,2000]],'holes':[]},
            'source_entity_ids':[prefix+':'+route+':5'],'boundary_source_layers':['A-ROOF-BOUNDARY'],'annotation_source_ids':[],
            'default_top_z_mm':3400,'default_thickness_mm':200,'zones':[],'openings':[],'evidence':'Generic fixed source-bound roof'})
    doc={'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm','input_units':'mm','scale_to_mm':1,'blockers':[],'dependencies':[]},
         'entities':entities,'resolved_instances':[]}
    rules=load_rules(default_rules_path())
    classification=classify_document(doc,rules)
    decisions=seed_standard({'source_sha256':digest_file(source),'source_tag_policy':'effective',
        'layer_mapping':{'A-WALL':{'category':'architectural_wall','base_z_mm':0,'height_mm':3200,'footprint_confirmed':True},
            'A-DOOR-PLAN':{'category':'opening','base_z_mm':0,'height_mm':2100,'footprint_confirmed':True},
            'A-WINDOW-PLAN':{'category':'opening','base_z_mm':900,'height_mm':1300,'footprint_confirmed':True},
            'A-ROOF-BOUNDARY':{'category':'reference','reason':'Exact fixed roof source'}},'object_overrides':{},
        'slabs':{'enabled':True,'confirmed_scope':True,'floor_datum_m':0,'derived_tag':{'tag':'Generic roof','source_layer':'Generic roof','kind':'derived'},'systems':systems},
        'presentation':{'overhead_visible':True}})
    job=root/'job'
    for name,value in {'document.json':doc,'classification.json':classification,'decisions.json':decisions,
        'layers.json':inventory_layers(doc,classification),'job.json':{'modeling_standard':decisions['modeling_standard']}}.items():_write(job/name,value)
    _,pin=freeze_job_rules(job,rules,None,mode='unprofiled',source_sha256=doc['intake']['source_sha256'])
    info=_read(job/'job.json');info.update(rules_binding=pin,rules_binding_required=True);_write(job/'job.json',info)
    assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
    review=review_job(job,force_full=True);assert review['status']=='ready_for_confirmation',review['blockers']
    return job


def observation(job,reverse):
    old=_read(job/'document.json');classification=_read(job/'classification.json');current=deepcopy(old)
    target=next(r for r in current['entities']if r['instance_path']=='building/near'and r['handle']=='1')
    for point in target['vertices']:
        if point['x']==2500:point['x']=2200
    doors=[r for r in classification['automatic_plan']['door_assemblies']if any('building/far'in key for key in r['source_entity_ids'])]
    assert len(doors)==2
    old_order=sorted(row['id']for row in doors)
    # Select only synthetic file identity bytes, never expected model geometry,
    # to guarantee the original SHA-based candidate order flips in this fixture.
    for nonce in range(64):
        body=('Generic current multi-opening source '+str(nonce)).encode();new=hashlib.sha256(body).hexdigest()
        current['intake']['source_sha256']=new
        for row in current['entities']:row['entity_id']=new[:16]+':'+row['instance_path']+':'+row['handle']
        mapping=identity_map(old,current,classification)
        if [mapping[key]for key in old_order]!=sorted(mapping[key]for key in old_order):break
    else:raise AssertionError('Generic fixture did not exercise candidate-order inversion')
    source=Path(old['intake']['source_path']);source.write_bytes(body)
    assert digest_file(source)==current['intake']['source_sha256']
    if reverse:current['entities'].reverse()
    return source,current,mapping


def physical_records(value):
    if isinstance(value,dict):return {k:physical_records(v)for k,v in value.items()}
    if isinstance(value,list):
        rows=[physical_records(v)for v in value]
        for key in ('id','source_entity_id','component_id','system_id','wall_id'):
            if rows and all(isinstance(r,dict)and isinstance(r.get(key),str)for r in rows)and len({r[key]for r in rows})==len(rows):return sorted(rows,key=lambda r:r[key])
        return rows
    return value


@pytest.mark.parametrize('reverse',[False,True])
def test_multi_opening_rebind_keeps_far_geometry_and_exact_complete_recipe(tmp_path,native_boundary,reverse):
    job=make_case(tmp_path/'source');parent={p.relative_to(job).as_posix():p.read_bytes()for p in job.rglob('*')if p.is_file()}
    source,current,mapping=observation(job,reverse)
    far={r['entity_id']for r in current['entities']if r['instance_path']=='building/far'}
    from dwg_semantic.plan_recognition import recognize_plan
    from dwg_semantic.native_preflight import probe_native_geometry
    from dwg_semantic.modeling import prepare_model
    def scoped(doc,*a,**k):
        assert not far&{r['entity_id']for r in doc['entities']},'Far instance recognized again'
        return recognize_plan(doc,*a,**k)
    def material_scope(*a,**k):
        if k.get('_source_scope')is not None:assert not far&set(k['_source_scope']),'Far material constructed again'
        else:
            replay=k.get('_opening_replay');assert replay is not None,'Unscoped full material assembly'
            assert all(not far&set(row.get('source_entity_ids',[]))for row in replay['materials'])
        return prepare_model(*a,**k)
    with (patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)),
          patch('dwg_semantic.plan_recognition.recognize_plan',side_effect=scoped),
          patch('dwg_semantic.modeling.prepare_model',side_effect=material_scope),
          patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Full prepare before local')),
          patch('dwg_semantic.native_preflight.probe_native_geometry',wraps=probe_native_geometry)as probe):
        local=revise_source_job(job,tmp_path/'local',source)
    assert local['status']=='ready_for_confirmation'and local['change_impact']['mode']=='local_source_junction',local
    for call in probe.call_args_list:
        assert all(not far&set(g.get('source_entity_ids',[]))for g in call.args[0]['groups'])
    assert parent=={p.relative_to(job).as_posix():p.read_bytes()for p in job.rglob('*')if p.is_file()}
    root=tmp_path/'local'
    replay=verify_assembly_recipe(*[_read(root/name)for name in ('prepared-building-base.plan.json','document.json','classification.json','decisions.json')],job=None)
    assert replay['status']=='independently_replayed'and replay['geometry_replayed']
    with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
        full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    assert full['status']==local['status']
    a,b=(_read(tmp_path/side/'model.plan.json')for side in ('local','full'))
    keys={'groups','references','opening_audit','tag_mapping','counts','blockers','automatic_recognition_transfer','presentation'}
    keys|={key for key in set(a)|set(b)if any(word in key for word in ('audit','accounting','recipe'))}
    assert {key:physical_records(a.get(key))for key in keys}=={key:physical_records(b.get(key))for key in keys}
    assert _read(tmp_path/'local/decisions.json')==_read(tmp_path/'full/decisions.json')
    assert _read(tmp_path/'local/classification.json')==_read(tmp_path/'full/classification.json')
    from test_prepared_publication_evidence import assert_current_base_evidence
    assert_current_base_evidence(tmp_path/'local');assert_current_base_evidence(tmp_path/'full')
    work=_read(root/'change-impact.json')['component_calculations']
    far_components={g['id']for g in [*a['groups'],*a['opening_height_recipe']['materials']]if far&set(g.get('source_entity_ids',[]))}
    assert far_components
    assert not any(row['id']in far_components or 'building/far'in str(row['id'])for row in work if row['stage']in
        ('source_recognition','material_generation','opening_geometry','opening_host_cut','material_conditioning','height_fit_component'))
    _write(tmp_path/'work-evidence.json',{'local':work,'scope':local['change_impact']['source_revision'],
        'far_source_ids':sorted(far),'full':_read(tmp_path/'full/change-impact.json')['component_calculations']})
