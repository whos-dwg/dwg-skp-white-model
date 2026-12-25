"""L2/L3 source contracts with synthetic CAD/SKP snapshots; never a live app.

Expected area/centroids come from independent analytic dimensions of the input
line. No generated/baked contour is fed back as a changed source.
"""
from copy import deepcopy
import json

import pytest
from shapely.geometry import Polygon

from dwg_semantic import default_rules_path
from dwg_semantic.base_assembly import COMPOSITE_SCHEMA, assemble_building_base, prepare_base_job, verify_assembly_recipe
from dwg_semantic.cad_model import normalized_model
from dwg_semantic.live_repair import build_live_repair_plan, LiveRepairError
from dwg_semantic.model_sync import build_model_sync_plan
from dwg_semantic.pipeline import inventory_layers
from dwg_semantic.workflow_io import _read, _write, digest_file, WorkflowError
from test_common_arrangement_sync import selected_native
from test_live_repair import snapshot
from test_model_sync import native, applied_snapshot


def case(root):
    root.mkdir(parents=True, exist_ok=True)
    source = root / 'synthetic.dwg'
    source.write_bytes(b'generic source-construction substitute; not native DWG bytes')
    raw = {'schema': 'dwg-native-extract-v3', 'entities': [{
        'type': 'LINE', 'handle': 'L1', 'layer': 'CUSTOM', 'owner_block': '*Model_Space',
        'start_world': [120, 230, 0], 'end_world': [1320, 1830, 0], 'normal': [0, 0, 1], 'length': 2000}],
        'resolved_instances': [], 'blockers': [], 'unsupported': [], 'layers': [], 'blocks': []}
    c = {'source': source, 'raw': raw}
    intake = {'source_path': str(source), 'source_sha256': digest_file(source), 'units': 'mm',
              'input_units': 'mm', 'scale_to_mm': 1, 'dependencies': []}
    doc = normalized_model(native(c), {'intake': intake})
    spec = {'method': 'directed_line_strip_v1', 'side': 'left', 'thickness_mm': 60, 'precision_mm': .01}
    decisions = {'source_sha256': intake['source_sha256'], 'layer_mapping': {'CUSTOM': {
        'category': 'architectural_wall', 'footprint_confirmed': True, 'base_z_mm': -20,
        'height_mm': 340, 'source_construction': spec}}}
    rules = json.loads(default_rules_path().read_text(encoding='utf-8'))
    job = root / 'job'
    job.mkdir()
    for name, value in [('document.json', doc), ('decisions.json', decisions), ('rules.json', rules),
                        ('classification.json', {}), ('layers.json', inventory_layers(doc, {})), ('job.json', {})]:
        _write(job / name, value)
    c.update(doc=doc, decisions=decisions, rules=rules, job=job)
    return c


def live(c, base):
    rows = []
    for index, g in enumerate(base['groups']):
        rows.append({'entity_id': 'entity:' + str(100 + index), 'parent_entity_id': 'entity:20',
            'group_id': g['id'], 'name': g['name'], 'category': g['category'], 'tag': g['tag'],
            'material': 'DWG white model', 'footprint': {'outer': deepcopy(g['outer']), 'holes': deepcopy(g['holes'])},
            'base_z_mm': g['base_z_mm'], 'height_mm': g['height_mm'],
            'volume_mm3': Polygon(g['outer'], g['holes']).area * g['height_mm'],
            'manifold': True, 'signature': 'synthetic-' + str(index), 'hidden': False, 'locked': False,
            'provenance': deepcopy(g)})
    result = snapshot(rows)
    result['root']['source_manifest'] = deepcopy(c['doc']['intake'])
    result['global_read'] = {'schema': 'dwg-skp-global-read-v1', 'inventory_sha256': 'a' * 64}
    return result


def context(c, decisions=None):
    # Explicit substitute for an already aligned context; no approval is minted.
    return {'status': 'aligned', 'rules': c['rules'], 'decisions': decisions or c['decisions'],
            'intent': {}, 'job': str(c['job'])}


def base(c, decisions=None):
    result, _ = assemble_building_base(c['doc'], {}, decisions or c['decisions'])
    assert not result['blockers'], result['blockers']
    return result


def test_serialized_composite_base_replays_raw_lines_and_is_mutation_isolated(tmp_path):
    c = case(tmp_path)
    before = deepcopy((c['doc'], c['decisions']))
    # This historical contour deliberately disagrees with the native LINE.
    # The explicit current constructor must supply material, never this contour.
    composites = {'schema': COMPOSITE_SCHEMA, 'source_sha256': c['doc']['intake']['source_sha256'], 'components': [{
        'id': 'custom-strip', 'category': 'architectural_wall', 'source_layer': 'CUSTOM',
        'source_entity_ids': [c['doc']['entities'][0]['entity_id']], 'reason': 'Generic explicitly dimensioned source strip',
        'footprint': {'outer': [[0, 0], [1, 0], [1, 1], [0, 1]], 'holes': []}}]}
    recipe = tmp_path / 'composites.json'
    _write(recipe, composites)
    output = c['job'] / 'prepared-building-base.plan.json'
    result = prepare_base_job(c['job'], output, composites=recipe)
    assert result['status'] == 'ready_for_review', result
    saved = _read(output)
    g = saved['groups'][0]
    assert g['area_mm2'] == pytest.approx(2000 * 60)
    assert (g['base_z_mm'], g['height_mm']) == (-20, 340)
    assert g['source_construction']['source_entities'] == c['doc']['entities']
    verify_assembly_recipe(saved, c['doc'], _read(c['job'] / 'classification.json'), _read(c['job'] / 'decisions.json'))
    assert before == (c['doc'], c['decisions'])
    saved['groups'][0]['source_construction']['source_entities'][0]['end_world']['x'] += 1
    with pytest.raises(WorkflowError, match='獨立組裝'):
        verify_assembly_recipe(saved, c['doc'], _read(c['job'] / 'classification.json'), _read(c['job'] / 'decisions.json'))
    assert _read(output)['groups'][0]['source_construction']['source_entities'] == c['doc']['entities']
    assert not (c['job'] / 'approval.json').exists() and not list(tmp_path.rglob('*.skp'))


def test_whole_planner_rebuilds_changed_line_despite_identical_id_and_hash(tmp_path):
    c = case(tmp_path)
    initial = base(c)
    c['live'] = live(c, initial)
    rows = deepcopy(c['raw']['entities'])
    rows[0].update(end_world=[1620, 2230, 0], length=2500)
    before = deepcopy((c['doc'], c['live']))
    plan = build_model_sync_plan(c['doc'], native(c, rows), c['live'], decision_context=context(c))
    assert len(plan['targets']) == len(plan['create']) == 1
    out = plan['create'][0]
    p = Polygon(out['footprint']['outer'], out['footprint']['holes'])
    assert p.area == pytest.approx(2500 * 60)
    assert (p.centroid.x, p.centroid.y) == pytest.approx((846, 1248))
    assert out['mesh']['expected_volume_mm3'] == pytest.approx(2500 * 60 * 340)
    proof = out['provenance']['source_construction']
    assert proof['source_manifest']['source_sha256'] == c['doc']['intake']['source_sha256']
    assert proof['source_entity_ids'] == initial['groups'][0]['source_entity_ids']
    assert proof['source_entities'][0]['end_world']['x'] == 1620
    assert before == (c['doc'], c['live'])
    after = applied_snapshot(c, plan)  # L3 native-write substitute, not an apply receipt.
    repeat = build_model_sync_plan(c['doc'], native(c, rows), after, decision_context=context(c))
    assert repeat['status'] == 'up_to_date' and not repeat['create']


def test_local_planner_uses_same_constructor_and_requires_selected_dependency(tmp_path):
    c = case(tmp_path)
    s = live(c, base(c))
    changed = deepcopy(c['doc'])
    changed['entities'][0]['end_world'].update(x=1620, y=2230)
    selection = selected_native(changed)
    result = build_live_repair_plan(c['doc'], selection, s, action='replace_from_cad', geometry_context=context(c))
    assert len(result['targets']) == len(result['create']) == 1
    out = result['create'][0]
    assert Polygon(out['footprint']['outer']).area == pytest.approx(2500 * 60)
    assert out['provenance']['source_construction']['source_entities'][0]['end_world']['x'] == 1620
    selection['objects'] = []
    selection['selection_count'] = selection['returned_count'] = 0
    with pytest.raises(LiveRepairError):
        build_live_repair_plan(c['doc'], selection, s, action='replace_from_cad',
            target_entity_ids=[s['entities'][0]['entity_id']], geometry_context=context(c))


@pytest.mark.parametrize('change', ['side', 'thickness', 'Z'])
def test_changed_job_construction_rebuilds_initial_and_invalidates_saved_intent(tmp_path, change):
    c = case(tmp_path)
    original = base(c)
    changed = deepcopy(c['decisions'])
    config = changed['layer_mapping']['CUSTOM']
    if change == 'side': config['source_construction']['side'] = 'right'
    elif change == 'thickness': config['source_construction']['thickness_mm'] = 95
    else: config.update(base_z_mm=15, height_mm=470)
    rebuilt = base(c, changed)['groups'][0]
    p = Polygon(rebuilt['outer'])
    if change == 'side': assert (p.centroid.x, p.centroid.y) == pytest.approx((744, 1012))
    elif change == 'thickness': assert p.area == pytest.approx(2000 * 95)
    else: assert (rebuilt['base_z_mm'], rebuilt['source_construction']['top_z_mm']) == (15, 485)
    with pytest.raises(LiveRepairError, match='intent changed'):
        build_model_sync_plan(c['doc'], native(c), live(c, original), decision_context=context(c, changed))


def test_binding_and_precision_changes_and_mutated_raw_proof_cannot_reuse_results(tmp_path):
    c = case(tmp_path)
    original = base(c)
    s = live(c, original)
    for field, value in [('source_sha256', 'other-source'), ('units', 'cm'), ('scale_to_mm', 10)]:
        doc = deepcopy(c['doc'])
        doc['intake'][field] = value
        with pytest.raises((WorkflowError, LiveRepairError)):
            build_model_sync_plan(doc, native(c), s, decision_context=context(c))
    changed = deepcopy(c['decisions'])
    changed['layer_mapping']['CUSTOM']['source_construction']['precision_mm'] = .001
    with pytest.raises(LiveRepairError, match='precision intent changed'):
        build_model_sync_plan(c['doc'], native(c), s, decision_context=context(c, changed))
    rows = deepcopy(c['raw']['entities'])
    rows[0]['instance_path'] = 'another/placement'
    with pytest.raises(LiveRepairError):
        build_model_sync_plan(c['doc'], native(c, rows), s, decision_context=context(c))
    polluted = deepcopy(s)
    polluted['entities'][0]['provenance']['source_construction']['source_entities'][0]['end_world']['x'] += 1
    with pytest.raises(LiveRepairError, match='source baseline'):
        build_model_sync_plan(c['doc'], native(c), polluted, decision_context=context(c))
    clean = build_model_sync_plan(c['doc'], native(c), s, decision_context=context(c))
    assert clean['status'] == 'up_to_date'


def test_legacy_and_unreconstructable_inputs_keep_history_and_block(tmp_path):
    c = case(tmp_path)
    s = live(c, base(c))
    approval = c['job'] / 'approval.json'
    approval.write_bytes(b'historical record; no current modeling authorization')
    before = approval.read_bytes()
    proof = s['entities'][0]['provenance']
    proof.pop('source_construction')
    proof['source_composite_evidence'] = 'Historical custom contour with no recomputable side or thickness'
    with pytest.raises(LiveRepairError, match='歷史核定'):
        build_model_sync_plan(c['doc'], native(c), s, decision_context=context(c))
    assert approval.read_bytes() == before
    for mutation in ('missing_side', 'unsupported_method', 'zero_line'):
        doc = deepcopy(c['doc'])
        decisions = deepcopy(c['decisions'])
        spec = decisions['layer_mapping']['CUSTOM']['source_construction']
        if mutation == 'missing_side': spec.pop('side')
        elif mutation == 'unsupported_method': spec['method'] = 'infer_from_baked_contour'
        else: doc['entities'][0]['end_world'] = deepcopy(doc['entities'][0]['start_world'])
        result, _ = assemble_building_base(doc, {}, decisions)
        assert result['blockers'] and not result['groups']
    assert approval.read_bytes() == before
