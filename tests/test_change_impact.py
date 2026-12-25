"""L2 change contracts + L3 fixed synthetic geometry; native boundary is explicit."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest

from dwg_semantic import default_rules_path
from dwg_semantic.workflow_io import _read, _write, digest_file, WorkflowError
from dwg_semantic.pipeline import review_job, revise_job, inventory_layers, approve_job
from dwg_semantic.presentation_review import review_presentation
from dwg_semantic.change_impact import assess_reuse, decision_projection, impact_matrix


def make_job(root):
    """Source-bound room, complete stair enclosure, floor and roof; no case data."""
    from dwg_semantic.classifier import classify_document, load_rules
    from dwg_semantic.modeling_standard import seed_standard
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    source = root / 'synthetic-source.dwg'
    source.write_bytes(b'Synthetic identity only: normalized entities below are the fixed source.\n')
    def polygon(key, layer, x0, y0, x1, y1):
        return {'entity_id': key, 'handle': key, 'type': 'LWPOLYLINE', 'closed': True,
            'owner_block': '*Model_Space', 'layer': layer, 'original_layer': layer,
            'source_file': str(source),
            'vertices': [{'x': x, 'y': y, 'z': 0} for x, y in ((x0,y0),(x1,y0),(x1,y1),(x0,y1))]}
    entities = [polygon('room-outer', 'A-WALL', 0,0,5000,4000),
                polygon('room-inner', 'A-WALL', 200,200,4800,3800),
                polygon('slab-boundary', 'A-OUTLINE', 0,0,6000,5000),
                {'entity_id': 'level', 'handle': 'level', 'type': 'TEXT', 'text': 'SSL 0.000 m',
                 'layer': 'Level Notes', 'owner_block': '*Model_Space', 'position': {'x':5500,'y':4500,'z':0}}]
    entities += [{'entity_id': 'tread-' + str(i), 'handle': 'T' + str(i), 'type': 'LINE',
        'owner_block': '*Model_Space', 'layer': 'A-STAIR', 'source_file': str(source),
        'start': {'x':500,'y':500 + i*150,'z':0}, 'end': {'x':2000,'y':500 + i*150,'z':0}}
        for i in range(6)]
    document = {'intake': {'source_path':str(source),'source_sha256':digest_file(source),
        'units':'mm','input_units':'mm','scale_to_mm':1,'blockers':[],'dependencies':[]}, 'entities': entities}
    rules = load_rules(default_rules_path())
    classification = classify_document(document, rules)
    stairs = classification['automatic_plan']['slab_openings']['staircase_openings']
    assert len(stairs) == 1, classification['automatic_plan']['slab_openings']
    extent = {'outer':[[0,0],[6000,0],[6000,5000],[0,5000]], 'holes':[]}
    slab = {'id':'floor','role':'floor','extent':extent,'source_entity_ids':['slab-boundary'],
        'boundary_source_layers':['A-OUTLINE'],'annotation_source_ids':['level'],
        'default_top_z_mm':0,'default_thickness_mm':200,'zones':[],'openings':[],'evidence':'Fixed synthetic source extent'}
    roof = {**deepcopy(slab), 'id':'roof','role':'overhead','default_top_z_mm':3400}
    decisions = seed_standard({'source_sha256':document['intake']['source_sha256'],
        'notes':'Synthetic baseline explanation', 'source_tag_policy':'effective',
        'layer_mapping': {'A-WALL':{'category':'architectural_wall','height_mm':3200,'base_z_mm':0,'footprint_confirmed':True},
            'A-OUTLINE':{'category':'reference','reason':'Slab source boundary'},
            'Level Notes':{'category':'reference','reason':'Source elevation note'},
            'A-STAIR':{'category':'reference','reason':'2D stair evidence'}},
        'slabs':{'enabled':True,'confirmed_scope':True,'floor_datum_m':0,
            'derived_tag':{'tag':'Synthetic RC','source_layer':'Synthetic RC','kind':'derived'},
            'systems':[slab,roof], 'stair_opening_bindings':{stairs[0]['id']:{'applies_to_system_ids':['floor'],
                'reason':'Fixed synthetic stair belongs to this floor only'}}}})
    job = root / 'job'
    for name, value in {'document.json':document,'classification.json':classification,'rules.json':rules,
        'decisions.json':decisions,'layers.json':inventory_layers(document, classification),
        'job.json':{'modeling_standard':decisions['modeling_standard']}}.items():
        _write(job / name, value)
    return job, stairs[0]['id']


@pytest.fixture
def native_boundary(tmp_path, monkeypatch):
    """Only the SDK boundary is a substitute; all source/physical engines run."""
    authority = tmp_path / 'authority-outside-job'
    authority.mkdir()
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(authority))
    calls = []
    def probe(payload, cache):
        calls.append(len(payload.get('groups', [])))
        return {'schema':'dwg-native-preflight-v1','available':False,
                'status':'test_native_boundary_substitute','checks':[]}
    monkeypatch.setattr('dwg_semantic.native_preflight.probe_native_geometry', probe)
    monkeypatch.setattr('dwg_semantic.change_impact.native_identity', lambda:{'available':False,'test_boundary_substitute':True})
    return calls


def baseline(root):
    job, stair = make_job(root)
    review = review_job(job, force_full=True)
    assert review['status'] == 'ready_for_confirmation', review['blockers']
    assert review['change_impact']['actual_calls']['recognition'] > 0
    assert review['change_impact']['actual_calls']['material_geometry_stage_calls'] > 0
    assert review['change_impact']['actual_calls']['sdk_preflight'] == 1
    return job, stair, review


def patch_file(job, target, path, value):
    _write(target, {'schema':'dwg-job-decision-patch-v1',
        'source_sha256':_read(job / 'document.json')['intake']['source_sha256'],
        'expected_decisions_file_sha256':digest_file(job / 'decisions.json'),
        'reason':'Synthetic change contract; no human approval',
        'edits':[{'op':'set','path':path,'value':value}]})
    return target


def physical_result(job):
    """Compare material shapes, hole/host records, heights, Tags, sources, blockers."""
    payload = _read(Path(job) / 'model.plan.json')
    # These exact slots identify historical calculation inputs (including
    # prose). A reuse keeps them historical; full calculation has new digests.
    for group in payload.get('groups', []):
        evidence = group.get('evidence')
        if isinstance(evidence, dict):
            evidence.get('construction_recipe', {}).get('gross_source_audit', {}).pop('decisions_digest', None)
    return {key:deepcopy(payload.get(key)) for key in ('groups','opening_audit','selection_opening_audit',
        'tag_mapping','source_manifest','final_source_accounting','blockers','wall_under_roof_audit','fixed_standard_audit')}


def no_physical_calls():
    from contextlib import ExitStack
    stack = ExitStack()
    for name in ('dwg_semantic.classifier.attach_automatic_plan', 'dwg_semantic.plan_recognition.recognize_plan',
        'dwg_semantic.pipeline._draft_payload', 'dwg_semantic.base_assembly.assemble_building_base',
        'dwg_semantic.modeling.prepare_model', 'dwg_semantic.slab_modeling.prepare_slabs',
        'dwg_semantic.native_preflight.prepare_review_geometry', 'dwg_semantic.native_preflight.probe_native_geometry',
        'dwg_semantic.prepared.validate_prepared', 'dwg_semantic.modeling_standard.apply_standard_decisions',
        'dwg_semantic.modeling_standard.enforce_standard_payload'):
        stack.enter_context(patch(name, side_effect=AssertionError('Unexpected physical call: ' + name)))
    return stack


def assert_zero(review):
    actual = review['change_impact']['actual_calls']
    assert all(actual[key] == 0 for key in ('recognition','material_geometry_stage_calls','geometry_replay',
                                           'sdk_preflight','sdk_component_probe'))
    assert not review['approval_granted']


@pytest.mark.parametrize('change', ['notes','stair_reason'])
def test_explanation_revise_and_full_calculation_are_physically_equal(tmp_path, native_boundary, change):
    job, stair, previous = baseline(tmp_path / 'source')
    path = ['notes'] if change == 'notes' else ['slabs','stair_opening_bindings',stair,'reason']
    file = patch_file(job, tmp_path / 'patch.json', path, 'Updated explanation, unchanged physical scope')
    old = {p.name:p.read_bytes() for p in job.iterdir() if p.is_file()}
    with no_physical_calls():
        fast = revise_job(job, tmp_path / 'fast', decisions_patch=file)
    assert_zero(fast)
    assert fast['review_sha256'] != previous['review_sha256']
    assert len(native_boundary) == 1
    assert old == {p.name:p.read_bytes() for p in job.iterdir() if p.is_file()}
    assert not (tmp_path / 'fast/approval.json').exists()
    full = revise_job(job, tmp_path / 'full', decisions_patch=file, force_full=True)
    assert full['status'] == 'ready_for_confirmation', full['blockers']
    assert physical_result(tmp_path / 'fast') == physical_result(tmp_path / 'full')
    assert len(native_boundary) == 2
    assert 'Updated explanation' in (tmp_path / 'fast/review.md').read_text(encoding='utf-8')
    with pytest.raises(WorkflowError, match='雜湊'):
        approve_job(tmp_path / 'fast', confirmation='SYNTHETIC ONLY', expected_review=previous['review_sha256'])


def test_matrix_lists_local_paths_and_keeps_independent_acceptance_pending():
    matrix = impact_matrix()
    assert matrix['local_physical_paths_implemented'] is True
    assert set(matrix['implemented_local_paths'])=={'opening_height','source_junction','slab_change'}
    assert matrix['stage4_acceptance']=='pending_new_independent_L3_L4_and_controller_acceptance'
    assert set(matrix['changes']) == {'explanation','preview','opening_height','wall_junction','slab_physical',
                                      'source_units','rules_precision_generator','native_state','unclassified_physical'}
    assert all(set(row['domains']) == set(matrix['domains']) for row in matrix['changes'].values())
    assert matrix['changes']['native_state']['domains']['native_observation'].startswith('required_fresh')


def test_formal_draft_edit_then_review_reuses_geometry(tmp_path, native_boundary):
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.job_context import load_job_context
    job, _, previous = baseline(tmp_path / 'source')
    file = patch_file(job, tmp_path / 'notes.json', ['notes'], 'New draft version explanation')
    with no_physical_calls():
        edit = edit_decisions(job, file)
        fast = review_job(job)
    assert edit['changed_path_count'] == 1
    assert_zero(fast)
    assert fast['change_impact']['actual_calls']['presentation_coordinate_draw'] == 1
    assert 'New draft version explanation' in (job / 'review.md').read_text(encoding='utf-8')
    fast_physical = physical_result(job)
    full = review_job(job, force_full=True)
    assert full['status'] == 'ready_for_confirmation'
    assert fast_physical == physical_result(job)
    assert not _read(job / 'change-impact.json')['cache_computations']['reused']
    approve_job(job, confirmation='Synthetic test approval only', expected_review=full['review_sha256'])
    assert load_job_context(job)['approved']
    assert len(native_boundary) == 2


@pytest.mark.parametrize('kind', ['extra', 'official_display'])
def test_preview_rebind_or_coordinate_render_has_zero_physical_calls(tmp_path, native_boundary, kind):
    job, _, previous = baseline(tmp_path / 'source')
    original_plan = (job / 'model.plan.json').read_bytes()
    options = {}
    if kind == 'extra':
        _write(job / 'presentation-files.json', {'files':['new-preview.html']})
        (job / 'new-preview.html').write_text('<p>New preview text</p>', encoding='utf-8')
    else:
        display = tmp_path / 'display.json'
        _write(display, {'schema':'dwg-review-display-v1','title':'本版 <review>','caption':'New preview caption'})
        options['display_json'] = display
    with no_physical_calls():
        fast = review_presentation(job, **options)
    assert_zero(fast)
    assert (job / 'model.plan.json').read_bytes() == original_plan
    assert fast['review_sha256'] != previous['review_sha256']
    count = fast['change_impact']['actual_calls']
    assert count['presentation_render'] == count['presentation_coordinate_draw'] == (1 if options else 0)
    before = physical_result(job)
    if options:
        assert '本版 &lt;review&gt;' in (job / 'review.svg').read_text(encoding='utf-8')
    full = review_job(job, force_full=True)
    assert full['status'] == 'ready_for_confirmation', full['blockers']
    assert before == physical_result(job)
    assert len(native_boundary) == 2


@pytest.mark.parametrize('mutation,reason', [
    ('source', 'source_or_reference_drift'),
    ('source_units', 'physical_input_changed_or_deleted:document.json'),
    ('rules', 'physical_input_changed_or_deleted:rules.json'),
    ('precision', 'physical_decision_or_precision_changed'),
    ('generator', 'generator_or_dependency_changed'),
    ('native_kernel', 'native_kernel_identity_changed'),
    ('opening_height', 'physical_decision_or_precision_changed'),
    ('wall_junction', 'physical_decision_or_precision_changed'),
    ('slab_height', 'physical_decision_or_precision_changed'),
    ('stair_boundary', 'physical_decision_or_precision_changed'),
    ('stair_source', 'physical_decision_or_precision_changed'),
    ('stair_owner', 'physical_decision_or_precision_changed'),
    ('arbitrary_reason', 'physical_decision_or_precision_changed'),
    ('structured_evidence', 'physical_decision_or_precision_changed'),
    ('unknown_string', 'physical_decision_or_precision_changed'),
    ('deleted_plan', 'physical_input_added_or_deleted'),
    ('new_physical_input', 'physical_input_added_or_deleted'),
    ('forged_trust', 'authenticated_complete_review_required'),
])
def test_invalid_reuse_is_rejected_without_using_cache_or_self_declared_trust(
        tmp_path, native_boundary, monkeypatch, mutation, reason):
    from dwg_semantic.review_cache import fingerprint
    job, stair, _ = baseline(tmp_path / 'source')
    dec = _read(job / 'decisions.json')
    if mutation == 'source':
        Path(_read(job / 'document.json')['intake']['source_path']).write_bytes(b'Actual changed source bytes')
    elif mutation == 'source_units':
        document = _read(job / 'document.json');document['intake']['units'] = 'cm';_write(job / 'document.json', document)
    elif mutation == 'rules':
        rules = _read(job / 'rules.json');rules['policy']['new_rule'] = True;_write(job / 'rules.json', rules)
    elif mutation == 'generator':
        monkeypatch.setattr('dwg_semantic.change_impact.runtime_fingerprint', lambda:'different-generator')
    elif mutation == 'native_kernel':
        monkeypatch.setattr('dwg_semantic.change_impact.native_identity', lambda:{'changed_kernel':True})
    elif mutation == 'deleted_plan':
        (job / 'model.plan.json').unlink()
    elif mutation == 'new_physical_input':
        _write(job / 'prepared-plan.json', {'validated':True,'approved':True,'trusted':True})
    elif mutation == 'forged_trust':
        review = _read(job / 'review.json')
        review.update(validated=True, approved=True, trusted=True)
        review['review_sha256'] = fingerprint({k:v for k,v in review.items() if k not in ('created_utc','review_sha256')})
        _write(job / 'review.json', review)
        receipt = _read(job / '.validation-receipts/full-review.json')
        receipt['mac'] = '0' * 64;_write(job / '.validation-receipts/full-review.json', receipt)
    else:
        if mutation == 'precision':dec['slabs']['geometry_precision_mm'] = .01
        elif mutation == 'opening_height':dec['opening_height_mm'] = 2300
        elif mutation == 'wall_junction':dec.setdefault('recognition', {})['source_network'] = {'endpoint_tolerance_mm':2}
        elif mutation == 'slab_height':dec['slabs']['systems'][0]['default_top_z_mm'] = -100
        elif mutation == 'stair_boundary':dec['slabs']['systems'][0]['openings'][0]['footprint']['outer'][0][0] += 25
        elif mutation == 'stair_source':dec['slabs']['systems'][0]['openings'][0]['source_entity_ids'] = ['slab-boundary']
        elif mutation == 'stair_owner':dec['slabs']['stair_opening_bindings'][stair]['applies_to_system_ids'] = ['roof']
        elif mutation == 'arbitrary_reason':dec['layer_mapping']['A-WALL']['reason'] = 'Changed role evidence'
        elif mutation == 'structured_evidence':dec['slabs']['systems'][0]['evidence'] = {'boundary':'different physical claim'}
        elif mutation == 'unknown_string':dec['future_physical_mode'] = 'unknown'
        _write(job / 'decisions.json', dec)
    with no_physical_calls():
        assessment, _ = assess_reuse(job, allow_explanations=True, allow_preview=True)
        assert not assessment['eligible']
        assert any(reason in row for row in assessment['reasons']), assessment['reasons']
        with pytest.raises(WorkflowError, match='完整 review'):
            review_presentation(job)
    assert len(native_boundary) == 1


@pytest.mark.parametrize('kind', ['extra_json','display_physical_field','official_tamper'])
def test_preview_cannot_smuggle_or_replace_physical_evidence(tmp_path, native_boundary, kind):
    job, _, _ = baseline(tmp_path / 'source')
    if kind == 'extra_json':
        _write(job / 'extra-evidence.json', {'footprint':{'outer':[]},'validated':True})
        _write(job / 'presentation-files.json', {'files':['extra-evidence.json']})
        kwargs = {}
    elif kind == 'display_physical_field':
        file = tmp_path / 'display.json'
        _write(file, {'schema':'dwg-review-display-v1','title':'Preview','height_mm':9999})
        kwargs = {'display_json':file}
    else:
        (job / 'review.svg').write_text('<svg>Unverified official drawing</svg>', encoding='utf-8')
        kwargs = {'render':True}
    with no_physical_calls(), pytest.raises(WorkflowError, match='完整 review'):
        review_presentation(job, **kwargs)


def test_drift_during_official_render_never_issues_a_new_receipt(tmp_path, native_boundary, monkeypatch):
    import dwg_semantic.pipeline as pipeline
    job, _, previous = baseline(tmp_path / 'source')
    before = (job / '.validation-receipts/full-review.json').read_bytes()
    original = pipeline.render_review
    def drift(*args, **kwargs):
        result = original(*args, **kwargs)
        value = _read(job / 'decisions.json');value['opening_height_mm'] = 9999;_write(job / 'decisions.json', value)
        return result
    monkeypatch.setattr(pipeline, 'render_review', drift)
    with no_physical_calls(), pytest.raises(WorkflowError, match='已改變'):
        review_presentation(job, render=True)
    assert _read(job / 'review.json')['review_sha256'] == previous['review_sha256']
    assert (job / '.validation-receipts/full-review.json').read_bytes() == before


@pytest.mark.parametrize('target', ['decisions.json', 'model.plan.json'])
def test_drift_after_rebind_own_write_never_certifies_external_physical_content(
        tmp_path, native_boundary, monkeypatch, target):
    """The external edit lands after _write returns, before review hashes bind."""
    from dwg_semantic import presentation_review as presentation
    from dwg_semantic.source_review import edit_decisions
    from dwg_semantic.validation_receipts import valid
    job, _, previous = baseline(tmp_path / 'source')
    receipt_path = job / '.validation-receipts/full-review.json'
    before_review = (job / 'review.json').read_bytes()
    before_receipt = receipt_path.read_bytes()
    file = patch_file(job, tmp_path / 'notes.json', ['notes'], 'Post-write drift test explanation')
    edit_decisions(job, file)
    from dwg_semantic import publication
    original_write = publication.atomic_bytes
    injected = []
    def drift_after_write(path, value, **options):
        original_write(path, value, **options)
        if path == job / 'model.plan.json' and not injected:
            external = _read(job / target)
            if target == 'decisions.json':
                external['layer_mapping']['A-WALL']['height_mm'] = 4444
            else:
                external['groups'][0]['height_mm'] = 4444
            _write(job / target, external)
            injected.append(True)
    monkeypatch.setattr(publication, 'atomic_bytes', drift_after_write)
    error = None
    result = None
    with no_physical_calls(), patch.object(presentation, 'certify_review', wraps=presentation.certify_review) as certify:
        try:
            result = review_job(job)
        except WorkflowError as caught:
            error = caught
    current = _read(job / 'review.json')
    new_review_certified = (current['review_sha256'] != previous['review_sha256'] and
                            valid(job, 'full-review', presentation._proof(job, current)))
    external = _read(job / target)
    external_height = (external['layer_mapping']['A-WALL']['height_mm'] if target == 'decisions.json'
                       else external['groups'][0]['height_mm'])
    _write(tmp_path / 'post-write-drift.json', {'target':target, 'injected':bool(injected),
        'error':str(error) if error else None, 'returned_status':result.get('status') if result else None,
        'certify_calls':certify.call_count, 'new_review_certified':new_review_certified,
        'review_file_unchanged':(job / 'review.json').read_bytes() == before_review,
        'receipt_file_unchanged':receipt_path.read_bytes() == before_receipt,
        'external_height_preserved':external_height == 4444,
        'native_boundary':'test_substitute_not_SDK_validation'})
    assert injected and external_height == 4444
    assert error is not None, 'Own-write drift issued status=' + str(result.get('status')) + '; certified=' + str(new_review_certified)
    assert target in str(error) and '已改變' in str(error)
    assert certify.call_count == 0 and not new_review_certified
    assert (job / 'review.json').read_bytes() == before_review
    assert receipt_path.read_bytes() == before_receipt
    assert not (job / 'approval.json').exists()
    assert len(native_boundary) == 1  # Only the genuinely calculated baseline.


def test_native_change_query_never_claims_snapshot_or_cache_validation(tmp_path, native_boundary):
    job, _, _ = baseline(tmp_path / 'source')
    with no_physical_calls():
        report, _ = assess_reuse(job, native_state_changed=True)
    assert not report['eligible']
    assert report['reasons'] == ['fresh_CAD_and_SKP_observation_required_including_deletions']
    assert report['native_state'].startswith('not_observed')


def test_physical_stair_cut_edit_takes_full_fallback_and_blocks(tmp_path, native_boundary):
    job, _, _ = baseline(tmp_path / 'source')
    cut = deepcopy(_read(job / 'decisions.json')['slabs']['systems'][0]['openings'][0]['footprint'])
    cut['outer'][0][0] += 25
    file = patch_file(job, tmp_path / 'physical.json', ['slabs','systems',0,'openings',0,'footprint'], cut)
    result = revise_job(job, tmp_path / 'changed', decisions_patch=file)
    assert result['status'] == 'blocked'
    assert result['change_impact']['mode'] == 'full_review_fallback'
    assert 'slab_standard_inputs_require_full_review' in result['change_impact']['reasons']
    assert result['change_impact']['actual_calls']['material_geometry_stage_calls'] > 0
    assert any(isinstance(row,dict) and row.get('code') == 'fixed_stair_opening_changed' for row in result['blockers'])
    assert not (tmp_path / 'changed/approval.json').exists()


def test_blocked_diagnostic_reuse_reports_current_zero_calls(tmp_path, native_boundary):
    job, _, _ = baseline(tmp_path / 'source')
    dec = _read(job / 'decisions.json')
    dec['slabs']['systems'][0]['openings'][0]['footprint']['outer'][0][0] += 25
    _write(job / 'decisions.json', dec)
    blocked = review_job(job)
    assert blocked['status'] == 'blocked'
    assert blocked['change_impact']['actual_calls']['material_geometry_stage_calls'] > 0
    with no_physical_calls():
        again = review_job(job)
    assert again['change_impact']['mode'] == 'reused_blocked_diagnostic'
    assert all(value == 0 for value in again['change_impact']['actual_calls'].values())
    assert all(value == 0 for value in again['change_impact']['component_calculation_counts'].values())
    assert Path(again['change_impact']['report_file']).is_file()


@pytest.mark.parametrize('dependency', ['native_kernel', 'sync_generator'])
def test_approval_rechecks_actual_generator_dependency_after_review(tmp_path, native_boundary, monkeypatch, dependency):
    job, _, review = baseline(tmp_path / 'source')
    if dependency == 'native_kernel':
        monkeypatch.setattr('dwg_semantic.change_impact.native_identity', lambda:{'available':True,'library_sha256':'changed'})
    else:
        monkeypatch.setattr('dwg_semantic.sync_decisions.runtime_identity', lambda:'changed-sync-generator')
    with no_physical_calls(), pytest.raises(WorkflowError, match='產生器已變更'):
        approve_job(job, confirmation='Synthetic test only', expected_review=review['review_sha256'])
    assert not (job / 'approval.json').exists()


def test_opening_snapshot_allows_explanation_but_keeps_physical_parent_guard(tmp_path, native_boundary):
    import shutil
    from dwg_semantic.pipeline import verify_opening_base_snapshot
    job, _, review = baseline(tmp_path / 'source')
    approve_job(job, confirmation='Synthetic parent only', expected_review=review['review_sha256'])
    child = tmp_path / 'opening-child';child.mkdir()
    for name in ('document.json','rules.json','decisions.json'):
        shutil.copy2(job / name, child / name)
    shutil.copy2(job / 'model.plan.json', child / 'opening-base-model.plan.json')
    _write(child / 'opening-base-origin.json', {'parent_job':str(job),
        'parent_review_sha256':review['review_sha256'],
        'base_plan_file_sha256':digest_file(child / 'opening-base-model.plan.json')})
    dec = _read(child / 'decisions.json');dec['notes'] = 'New opening-version explanation'
    _write(child / 'decisions.json', dec)
    with no_physical_calls():
        assert verify_opening_base_snapshot(child)['groups']
    dec['layer_mapping']['A-WALL']['height_mm'] = 1234
    _write(child / 'decisions.json', dec)
    with no_physical_calls(), pytest.raises(WorkflowError, match='其他尺寸'):
        verify_opening_base_snapshot(child)
