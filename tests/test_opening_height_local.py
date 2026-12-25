"""Fixed synthetic local height replay vs the complete product pipeline."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic import default_rules_path
from dwg_semantic.workflow_io import _read, _write, digest_file
from dwg_semantic.pipeline import review_job, revise_job, inventory_layers
from test_change_impact import native_boundary, patch_file


def fixture(root, *, automatic=False, annotations=None):
    from dwg_semantic.classifier import classify_document, load_rules
    from dwg_semantic.modeling_standard import seed_standard
    from test_automatic_plan_recognition import rect, placed, line, swing_arc, container
    root.mkdir(parents=True)
    source = root / 'fixed-source.dwg';source.write_bytes(b'Fixed normalized synthetic door/window source')
    dependency = root / 'fixed-xref.dwg';dependency.write_bytes(b'Fixed normalized synthetic second host')
    if automatic:
        rows = [rect('left','A-WALL',-2000,-100,-50,200),rect('right','A-WALL',1450,-100,3500,200),
                container('D','double door','DOOR')]
        instances = [placed(line('leaf-left','DOOR',(0,0),(0,700)),'D'),
            placed(line('leaf-right','DOOR',(1400,0),(1400,700)),'D'),
            swing_arc('arc-left',(0,0),(700,0),(0,700),'D'),swing_arc('arc-right',(1400,0),(700,0),(1400,700),'D')]
    else:
        rows = [rect('left','A-WALL',0,0,2500,200),rect('right','A-WALL',2500,0,6000,200),
                rect('door','OPENINGS',1000,-50,1800,250),rect('window','OPENINGS',2300,-50,2900,250)]
        instances = []
    rows += [rect('far','A-WALL',12000,0,14000,200),rect('roof-boundary','A-OUTLINE',-2500,-500,15000,3000)]
    for row in [*rows,*instances]:
        row['entity_id'] = 's::' + row['entity_id']
        row['source_file'] = str(dependency if not automatic and row['entity_id'] == 's::right' else source)
    document = {'intake':{'source_path':str(source),'source_sha256':digest_file(source),'units':'mm',
        'input_units':'mm','scale_to_mm':1,'blockers':[],
        'dependencies':[{'path':str(dependency),'sha256':digest_file(dependency),'status':'loaded'}]},
        'entities':rows,'resolved_instances':instances}
    rules = load_rules(default_rules_path())
    classification = classify_document(document, rules)
    target = classification['automatic_plan']['door_assemblies'][0]['id'] if automatic else 's::window'
    dec = seed_standard({'source_sha256':document['intake']['source_sha256'],
        'use_automatic_plan_recognition':automatic,'source_tag_policy':'effective',
        'layer_mapping':{'A-WALL':{'category':'architectural_wall','base_z_mm':0,'height_mm':3200,'footprint_confirmed':True},
            'OPENINGS':{'category':'opening','base_z_mm':0,'height_mm':2100,'footprint_confirmed':True},
            'DOOR':{'category':'opening','base_z_mm':0,'height_mm':2100,'footprint_confirmed':True},
            'A-OUTLINE':{'category':'reference','reason':'Source roof outline'}},
        'object_overrides':{target:{'category':'opening','base_z_mm':0 if automatic else 900,
            'height_mm':2100 if automatic else 1300,'footprint_confirmed':True}},
        'slabs':{'enabled':True,'confirmed_scope':True,'floor_datum_m':0,
            'derived_tag':{'tag':'Synthetic roof','source_layer':'Synthetic roof','kind':'derived'},
            'systems':[{'id':'roof','role':'overhead','extent':{'outer':[[-2500,-500],[15000,-500],[15000,3000],[-2500,3000]],'holes':[]},
                'source_entity_ids':['s::roof-boundary'],'boundary_source_layers':['A-OUTLINE'],'annotation_source_ids':[],
                'default_top_z_mm':3400,'default_thickness_mm':200,'zones':[],'openings':[],'evidence':'Fixed source roof datum'}]}})
    if annotations:
        from dwg_semantic.annotation_bindings import OPENING_HEIGHT_SCHEMA
        specifications = [('head','HEAD=2500mm','head_above_floor')]
        if annotations == 'three_surfaces':
            specifications += [('sill','SILL=900mm','sill_above_floor'),('clear','CLEAR=1600mm','clear_height')]
        cfg = {'schema':OPENING_HEIGHT_SCHEMA,'conventions':[],'bindings':[]}
        for name,text,meaning in specifications:
            identity = 's::note-' + name
            document['entities'].append({'entity_id':identity,'handle':identity,'type':'TEXT','text':text,
                'owner_block':'*Model_Space','layer':'HEIGHT NOTES','position':{'x':2500,'y':500,'z':0}})
            cfg['conventions'].append({'id':name,'pattern':text.split('=')[0] + r'=(?P<value>\d+)(?P<unit>mm)','meaning':meaning})
            cfg['bindings'].append({'id':name,'annotation_source_id':identity,'convention_id':name,
                'target_ids':[target],'reference_z_mm':0,'policy':'follow_source',
                'relation':{'kind':'explicit_source_scope','reason':'Fixed source note and exact window identity'}})
        dec['opening_annotation_bindings'] = cfg
        dec['layer_mapping']['HEIGHT NOTES'] = {'category':'reference','reason':'Exact source height annotations'}
        dec['object_overrides']['s::door'] = {'height_mm':2100,'base_z_mm':0,'reason':'Explicit neighboring door height'}
    job = root / 'job'
    for name,value in {'document.json':document,'decisions.json':dec,'classification.json':classification,
        'rules.json':rules,'layers.json':inventory_layers(document,classification),'job.json':{'modeling_standard':dec['modeling_standard']}}.items():
        _write(job / name,value)
    return job,target


def physical(job):
    value = _read(job / 'model.plan.json')
    return {'groups':sorted(value['groups'],key=lambda g:g['id']),
        'openings':sorted(value.get('opening_audit',[]),key=lambda r:r['id']),
        'tags':value['tag_mapping'],'source':value['source_manifest'],
        'blockers':sorted(value['blockers'],key=lambda r:str(r))}


@pytest.mark.parametrize('automatic', [False, True])
def test_formal_revise_recomputes_only_height_dependency_closure(tmp_path,native_boundary,automatic):
    job,target = fixture(tmp_path / 'source',automatic=automatic)
    baseline = review_job(job,force_full=True)
    assert baseline['status'] == 'ready_for_confirmation',baseline['blockers']
    far_ids = {g['id'] for g in _read(job / 'model.plan.json')['groups']
               if 's::far' in g.get('source_entity_ids', [])}
    far_ids.update(g['id'] for g in _read(job / 'model.plan.json')['opening_height_recipe']['materials']
                   if 's::far' in g.get('source_entity_ids', []))
    file = patch_file(job,tmp_path / 'patch.json',['object_overrides',target,'height_mm'],2400 if automatic else 1600)
    from dwg_semantic.native_preflight import probe_native_geometry
    from dwg_semantic.native_lattice import prepare_material_lattice
    with (patch('dwg_semantic.classifier.attach_automatic_plan',side_effect=AssertionError('Local path recognized source again')),
          patch('dwg_semantic.slab_modeling.prepare_slabs',side_effect=AssertionError('Local path regenerated unchanged slabs')),
          patch('dwg_semantic.native_preflight.probe_native_geometry',wraps=probe_native_geometry) as probe,
          patch('dwg_semantic.native_lattice.prepare_material_lattice',wraps=prepare_material_lattice) as conditioning):
        local = revise_job(job,tmp_path / 'local',decisions_patch=file)
    actual_probed = [g['id'] for g in probe.call_args.args[0]['groups']]
    assert len(probe.call_args_list) == 1
    assert all('s::far' not in g.get('source_entity_ids', []) for call in conditioning.call_args_list for g in call.args[0]['groups'])
    assert local['change_impact']['mode'] == 'local_opening_height',local['change_impact']
    full = revise_job(job,tmp_path / 'full',decisions_patch=file,force_full=True)
    assert physical(tmp_path / 'local') == physical(tmp_path / 'full')
    assert local['status'] == full['status'] == 'ready_for_confirmation',local['blockers']
    report = _read(tmp_path / 'local/change-impact.json')
    assert report['summary']['actual_calls']['recognition'] == 0
    assert all(r['id'] not in far_ids for r in report['component_calculations'])
    assert any(r['id'] in far_ids for r in _read(tmp_path / 'full/change-impact.json')['component_calculations'])
    assert far_ids & set(report['opening_height']['reused_component_ids'])
    assert actual_probed == report['opening_height']['native_preflight_component_ids']
    assert not (tmp_path / 'local/approval.json').exists()


@pytest.mark.parametrize('field,value', [('base_z_mm',650),('height_mm',3500),('base_z_mm',-100)])
def test_window_sill_and_illegal_heights_equal_full_results(tmp_path,native_boundary,field,value):
    job,target = fixture(tmp_path / 'source')
    initial = review_job(job,force_full=True)
    assert initial['status'] == 'ready_for_confirmation',initial['blockers']
    file = patch_file(job,tmp_path / 'patch.json',['object_overrides',target,field],value)
    local = revise_job(job,tmp_path / 'local',decisions_patch=file)
    full = revise_job(job,tmp_path / 'full',decisions_patch=file,force_full=True)
    assert local['change_impact']['mode'] == 'local_opening_height',local['change_impact']
    assert physical(tmp_path / 'local') == physical(tmp_path / 'full')
    assert local['status'] == full['status']
    assert bool(local['blockers']) == (value in (3500,-100))


def test_source_bound_window_head_datum_recomputes_sill_lintel_and_clearance(tmp_path,native_boundary):
    job,target = fixture(tmp_path / 'source',annotations='head')
    initial = review_job(job,force_full=True)
    assert initial['status'] == 'ready_for_confirmation',initial['blockers']
    file = patch_file(job,tmp_path / 'patch.json',['opening_annotation_bindings','bindings',0,'reference_z_mm'],200)
    local = revise_job(job,tmp_path / 'local',decisions_patch=file)
    full = revise_job(job,tmp_path / 'full',decisions_patch=file,force_full=True)
    assert local['change_impact']['mode'] == 'local_opening_height',local['change_impact']
    assert local['status'] == full['status'] == 'ready_for_confirmation',local['blockers']
    assert physical(tmp_path / 'local') == physical(tmp_path / 'full')
    opening = next(o for o in _read(tmp_path / 'local/model.plan.json')['opening_audit'] if o['id'] == target)
    assert (opening['base_z_mm'],opening['height_mm']) == (900,1800)


def test_inconsistent_source_sill_clear_head_blocks_before_local_geometry(tmp_path,native_boundary):
    import shutil
    job,_ = fixture(tmp_path / 'source',annotations='three_surfaces')
    initial = review_job(job,force_full=True)
    assert initial['status'] == 'ready_for_confirmation',initial['blockers']
    dec = _read(job / 'decisions.json');dec['opening_annotation_bindings']['bindings'][0]['reference_z_mm'] = 200
    _write(job / 'decisions.json',dec)
    other = tmp_path / 'full';shutil.copytree(job,other)
    with patch('dwg_semantic.opening_height.recalculate',side_effect=AssertionError('Inconsistent head reached local material engine')):
        local = review_job(job)
    full = review_job(other,force_full=True)
    assert local['status'] == full['status'] == 'blocked'
    assert local['blockers'] == full['blockers']
    assert any(r['code'] == 'opening_sill_height_head_mismatch' for r in local['blockers'])


@pytest.mark.parametrize('problem', ['mixed_geometry','mixed_empty_unknown','invalid_height_bool','source_drift','forged_recipe'])
def test_known_height_change_cannot_authorize_other_drift_or_changes(tmp_path,native_boundary,problem):
    from dwg_semantic.change_impact import assess_reuse
    job,target = fixture(tmp_path / 'source')
    assert review_job(job,force_full=True)['status'] == 'ready_for_confirmation'
    dec = _read(job / 'decisions.json');dec['object_overrides'][target]['height_mm'] = 1600
    _write(job / 'decisions.json',dec)
    if problem == 'mixed_geometry':
        dec['layer_mapping']['A-WALL']['height_mm'] = 9999;_write(job / 'decisions.json',dec)
    elif problem == 'mixed_empty_unknown':
        dec['future_geometry'] = {};_write(job / 'decisions.json',dec)
    elif problem == 'invalid_height_bool':
        dec['object_overrides'][target]['height_mm'] = True;_write(job / 'decisions.json',dec)
    elif problem == 'source_drift':
        Path(_read(job / 'document.json')['intake']['dependencies'][0]['path']).write_bytes(b'Changed actual xref')
    else:
        value = _read(job / 'model.plan.json');value['opening_height_recipe']['materials'][0]['height_mm'] = 9999
        value.update(validated=True,trusted=True,approved=True);_write(job / 'model.plan.json',value)
    with patch('dwg_semantic.opening_height.recalculate',side_effect=AssertionError('Invalid identity reached local calculation')):
        report,_ = assess_reuse(job,allow_explanations=True,allow_opening_height=True)
    assert not report['eligible']
    assert len(native_boundary) == 1


def test_prepared_base_without_authenticated_recipe_keeps_full_rebuild_protection(tmp_path,native_boundary):
    from dwg_semantic.base_assembly import prepare_base_job
    job,target = fixture(tmp_path / 'source')
    with patch('dwg_semantic.opening_height.capture_recipe',return_value=None):
        prepared = prepare_base_job(job,job / 'prepared-building-base.plan.json')
        assert prepared['status'] == 'ready_for_review',prepared
        initial = review_job(job,force_full=True)
    assert initial['status'] == 'ready_for_confirmation',initial['blockers']
    file = patch_file(job,tmp_path / 'patch.json',['object_overrides',target,'height_mm'],1600)
    with patch('dwg_semantic.opening_height.recalculate',side_effect=AssertionError('Prepared base protection was bypassed')):
        full = revise_job(job,tmp_path / 'revised',decisions_patch=file)
    assert full['status'] == 'ready_for_confirmation',full['blockers']
    assert full['change_impact']['mode'] == 'full_review_fallback'
    assert 'certified_pre_cut_opening_recipe_required' in full['change_impact']['reasons']


def test_missing_recipe_falls_back_to_actual_full_calculation(tmp_path,native_boundary):
    job,target = fixture(tmp_path / 'source')
    with patch('dwg_semantic.opening_height.capture_recipe',return_value=None):
        assert review_job(job,force_full=True)['status'] == 'ready_for_confirmation'
    file = patch_file(job,tmp_path / 'patch.json',['object_overrides',target,'height_mm'],1600)
    with patch('dwg_semantic.opening_height.recalculate',side_effect=AssertionError('Missing dependency proof was accepted')):
        result = revise_job(job,tmp_path / 'fallback',decisions_patch=file)
    assert result['status'] == 'ready_for_confirmation',result['blockers']
    assert result['change_impact']['mode'] == 'full_review_fallback'
    assert 'certified_pre_cut_opening_recipe_required' in result['change_impact']['reasons']
    assert any(r['id'] == 's::far' for r in _read(tmp_path / 'fallback/change-impact.json')['component_calculations'])


@pytest.mark.parametrize('when', ['after_calculation','after_model_write'])
def test_local_height_drift_does_not_publish_a_new_certified_review(tmp_path,native_boundary,monkeypatch,when):
    from dwg_semantic import opening_height, presentation_review
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.workflow_io import WorkflowError
    job,target = fixture(tmp_path / 'source')
    assert review_job(job,force_full=True)['status'] == 'ready_for_confirmation'
    old_review = (job / 'review.json').read_bytes()
    old_receipt = (job / '.validation-receipts/full-review.json').read_bytes()
    file = patch_file(job,tmp_path / 'patch.json',['object_overrides',target,'height_mm'],1600)
    edit_decisions(job,file)
    if when == 'after_calculation':
        original = opening_height.recalculate
        def drift(*args,**kwargs):
            answer = original(*args,**kwargs)
            document = _read(job / 'document.json');document['entities'][0]['vertices'][0]['x'] -= 25
            _write(job / 'document.json',document)
            return answer
        monkeypatch.setattr(opening_height,'recalculate',drift)
    else:
        from dwg_semantic import publication
        original = publication.atomic_bytes
        def drift(path,value,**options):
            original(path,value,**options)
            if path == job / 'model.plan.json':
                external = _read(path);external['groups'][0]['height_mm'] = 4444;_write(path,external)
        monkeypatch.setattr(publication,'atomic_bytes',drift)
    with patch.object(presentation_review,'certify_review') as certify, pytest.raises(WorkflowError,match='已改變'):
        review_job(job)
    assert certify.call_count == 0
    assert (job / 'review.json').read_bytes() == old_review
    assert (job / '.validation-receipts/full-review.json').read_bytes() == old_receipt
    if when == 'after_model_write':
        assert _read(job / 'model.plan.json')['groups'][0]['height_mm'] == 4444


def test_formal_review_query_summary_and_chained_local_replay(tmp_path,native_boundary,capsys):
    import json,shutil
    from dwg_semantic.pipeline import main,approve_job
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.workflow_io import WorkflowError
    job,target = fixture(tmp_path / 'source')
    previous = review_job(job,force_full=True)
    full_job = tmp_path / 'full';shutil.copytree(job,full_job)
    operations = []
    file = patch_file(job,tmp_path / 'patch.json',['object_overrides',target,'height_mm'],1600)
    for args in (['edit-decisions',str(job),'--patch-json',str(file),'--summary'],
                 ['change-impact',str(job),'--summary'],['review',str(job),'--summary']):
        assert main(args) == 0
        operations.append({'argv':args,'result':json.loads(capsys.readouterr().out)})
    query = operations[1]['result']['reuse_eligibility']
    assert query['eligible'] and query['reuse_scope'] == 'opening_height'
    assert query['opening_height']['target_opening_id'] == target
    assert operations[2]['result']['change_impact']['mode'] == 'local_opening_height'
    edit_decisions(full_job,file);review_job(full_job,force_full=True)
    assert physical(job) == physical(full_job)
    with pytest.raises(WorkflowError,match='雜湊'):
        approve_job(job,confirmation='Synthetic only',expected_review=previous['review_sha256'])
    next_patch = patch_file(job,tmp_path / 'sill.json',['object_overrides',target,'base_z_mm'],650)
    second = revise_job(job,tmp_path / 'second-local',decisions_patch=next_patch)
    second_full = revise_job(job,tmp_path / 'second-full',decisions_patch=next_patch,force_full=True)
    assert second['change_impact']['mode'] == 'local_opening_height'
    assert second['status'] == second_full['status'] == 'ready_for_confirmation'
    assert physical(tmp_path / 'second-local') == physical(tmp_path / 'second-full')
    _write(tmp_path / 'formal-operations.json',{'native_boundary':'test_substitute_not_SDK_validation','operations':operations})
