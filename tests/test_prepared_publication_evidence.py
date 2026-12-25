"""Current validated-base evidence in final local prepared publications."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic.workflow_io import _read,_write,digest_file
from dwg_semantic.review_cache import fingerprint
from dwg_semantic.base_assembly import prepare_base_job,verify_assembly_recipe,DERIVED_FIELDS
from dwg_semantic.prepared import resolve_building_replay_base, validate_prepared_building_base
from dwg_semantic.pipeline import review_job,revise_job
from test_change_impact import native_boundary,patch_file


def records(value):
    if isinstance(value,dict):return {k:records(v)for k,v in value.items()}
    if isinstance(value,list):
        rows=[records(v)for v in value]
        for key in ('id','source_entity_id','component_id','system_id','wall_id'):
            if rows and all(isinstance(r,dict)and isinstance(r.get(key),str)for r in rows)and len({r[key]for r in rows})==len(rows):
                return sorted(rows,key=lambda r:r[key])
        return rows
    return value


def assert_current_base_evidence(job):
    document=_read(job/'document.json');classification=_read(job/'classification.json');decisions=_read(job/'decisions.json')
    base=_read(job/'prepared-building-base.plan.json');model=_read(job/'model.plan.json')
    checked=validate_prepared_building_base(base,document,classification,decisions)
    assert not checked['blockers'],checked['blockers']
    facts={'source_sha256':document['intake']['source_sha256'],'base_recipe':base['assembly_recipe'],
        'final_recipe':model['assembly_recipe'],'actual_base_validation':checked['prepared_base_validation'],
        'final_base_validation':model.get('prepared_base_validation'),'binding':model['prepared_base_binding']}
    _write(job.parent/(job.name+'-publication-facts.json'),facts)
    assert model['assembly_recipe']==base['assembly_recipe']
    assert model['automatic_recognition_transfer']==base['automatic_recognition_transfer']
    assert base['assembly_recipe']['input_decisions_digest']==fingerprint({k:v for k,v in decisions.items()if k not in DERIVED_FIELDS})
    assert model['prepared_base_validation']==checked['prepared_base_validation']
    assert model['prepared_base_validation']['source_sha256']==document['intake']['source_sha256']
    assert 'building_replay_base' not in model
    assert resolve_building_replay_base(model, job)==checked
    assert model['base_model_digest']==fingerprint(checked)
    link=model['prepared_base_binding']
    assert link['file']=='prepared-building-base.plan.json'and link['file_sha256']==digest_file(job/link['file'])
    assert link['validated_base_digest']==fingerprint(checked)and link['validation']==checked['prepared_base_validation']
    assert link['validation']['stage']=='before_slab_composition_not_final_approval'
    assert not(job/'approval.json').exists()
    replay=verify_assembly_recipe(base,document,classification,decisions)
    assert replay['status']=='independently_replayed'and replay['geometry_replayed']
    return model


@pytest.mark.parametrize('kind',['source','opening','slab'])
def test_local_prepared_publication_uses_the_current_independently_validated_base(tmp_path,native_boundary,kind):
    if kind=='source':
        from test_primary_plan_domain_revision import domain_job,measured_extents
        job=domain_job(tmp_path/'source','expand',True)
        current=_read(job/'document.json');source=Path(current['intake']['source_path'])
        for p in next(r for r in current['entities']if r['entity_id']=='s::far')['vertices']:p['y']+=1000
        measured_extents(current);source.write_bytes(b'ADJ00310 current domain expansion')
        current['intake']['source_sha256']=digest_file(source)
        remote='s::left'
    else:
        if kind=='opening':
            from test_prepared_opening_height_local import prepared_baseline
            job,target,_=prepared_baseline(tmp_path/'source')
            patch_path=patch_file(job,tmp_path/'patch.json',['object_overrides',target,'height_mm'],1600)
        else:
            from test_slab_local import slab_case
            job=slab_case(tmp_path/'source')
            assert prepare_base_job(job,job/'prepared-building-base.plan.json')['status']=='ready_for_review'
            assert review_job(job,force_full=True)['status']=='ready_for_confirmation'
            patch_path=patch_file(job,tmp_path/'patch.json',['slabs','systems',0,'default_thickness_mm'],300)
        remote='s::far'
    before={p.relative_to(job).as_posix():p.read_bytes()for p in job.rglob('*')if p.is_file()}
    parent_recipe=_read(job/'model.plan.json')['assembly_recipe']
    from dwg_semantic.base_assembly import assemble_building_base
    from dwg_semantic.slab_modeling import prepare_slabs
    def scoped(*args,**kwargs):
        assert kwargs.get('_scope'),'Whole source assembly before filtering'
        assert remote not in kwargs['_scope']['material_source_ids']
        return assemble_building_base(*args,**kwargs)
    def selected_slabs(*args,**kwargs):
        assert kind=='slab'and kwargs.get('_system_scope')=={'roof'},'Unchanged or complete slabs regenerated'
        return prepare_slabs(*args,**kwargs)
    with (patch('dwg_semantic.base_assembly.prepare_base_job',side_effect=AssertionError('Whole prepare-base before local')),
          patch('dwg_semantic.base_assembly.assemble_building_base',side_effect=scoped),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=selected_slabs)):
        if kind=='source':
            from dwg_semantic.source_revision import revise_source_job
            with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
                local=revise_source_job(job,tmp_path/'local',source)
        else:local=revise_job(job,tmp_path/'local',decisions_patch=patch_path)
    assert local['status']=='ready_for_confirmation',local['blockers']
    assert local['change_impact']['mode']=={'source':'local_source_junction','opening':'local_opening_height','slab':'local_slab_change'}[kind]
    if kind=='source':
        with patch('dwg_semantic.intake.extract_document',return_value=deepcopy(current)):
            full=revise_source_job(job,tmp_path/'full',source,force_full=True)
    else:full=revise_job(job,tmp_path/'full',decisions_patch=patch_path,force_full=True)
    assert full['status']=='ready_for_confirmation',full['blockers']
    assert before=={p.relative_to(job).as_posix():p.read_bytes()for p in job.rglob('*')if p.is_file()}
    a=assert_current_base_evidence(tmp_path/'local');b=assert_current_base_evidence(tmp_path/'full')
    assert a['assembly_recipe']==b['assembly_recipe']!=parent_recipe
    assert _read(tmp_path/'local/decisions.json')==_read(tmp_path/'full/decisions.json')
    assert _read(tmp_path/'local/classification.json')==_read(tmp_path/'full/classification.json')
    assert _read(tmp_path/'local/recognition.json')==_read(tmp_path/'full/recognition.json')
    # Compare every actual final geometry/accounting/audit/recipe record. Base
    # file/proof digests above are validated against each operation's own input.
    for key in sorted(set(a)|set(b)):
        if key in {'groups','openings','opening_audit','tag_mapping','source_manifest','blockers'}or any(word in key for word in ('audit','accounting','recipe')):
            assert records(a.get(key))==records(b.get(key)),key
    report=_read(tmp_path/'local/change-impact.json')
    assert not any(r['id']==remote for r in report['component_calculations']if r['stage']in {'source_recognition','material_generation','material_conditioning','height_fit_component'})
    if kind!='slab':assert not any(r['stage']in {'slab_system_generation','slab_shell_generation'}for r in report['component_calculations'])
    _write(tmp_path/'comparison.json',{'kind':kind,'parent_files_unchanged':len(before),'final_current_evidence':'pass',
        'local_stage_counts':report['stage_counts'],'local_work':report['component_calculations'],
        'full_stage_counts':_read(tmp_path/'full/change-impact.json')['stage_counts']})


def test_prepared_notes_and_preview_keep_authenticated_historical_calculation_evidence(tmp_path,native_boundary):
    from test_prepared_opening_height_local import prepared_baseline
    from test_change_impact import no_physical_calls,assert_zero
    from dwg_semantic.presentation_review import review_presentation
    job,_,_=prepared_baseline(tmp_path/'source')
    old=_read(job/'model.plan.json')
    patch_path=patch_file(job,tmp_path/'notes.json',['notes'],'Current explanatory text')
    changed=tmp_path/'notes'
    with no_physical_calls():result=revise_job(job,changed,decisions_patch=patch_path)
    assert_zero(result)
    actual=_read(changed/'model.plan.json')
    for key in ('assembly_recipe','prepared_base_validation','prepared_base_binding','base_model_digest','building_replay_base_ref','native_preflight'):
        assert actual[key]==old[key],key
    model_bytes=(changed/'model.plan.json').read_bytes()
    display=tmp_path/'display.json'
    _write(display,{'schema':'dwg-review-display-v1','title':'Current preview title','caption':'Presentation only'})
    with no_physical_calls():preview=review_presentation(changed,display_json=display)
    assert_zero(preview)
    assert (changed/'model.plan.json').read_bytes()==model_bytes
    assert not(changed/'approval.json').exists()
