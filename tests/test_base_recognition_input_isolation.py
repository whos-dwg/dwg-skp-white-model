"""Pure source-bound prepare/replay stays independent of recognition cache state."""
from copy import deepcopy

import pytest

from dwg_semantic.base_assembly import prepare_base_job, verify_assembly_recipe
from dwg_semantic.classifier import attach_automatic_plan
from dwg_semantic.explicit_opening_binding import bind_native_endcap_throat_recipes
from dwg_semantic.job_context import load_job_context
from dwg_semantic.pipeline import inventory_layers
from dwg_semantic.review_cache import ReviewCache
from dwg_semantic.workflow_io import _read, _write, digest_file, WorkflowError
from test_material_cap_opening_intent import framed_fixture


def bound_scene(tmp_path):
    document, rules, decisions, recipe, target = framed_fixture()
    source = tmp_path / 'synthetic-source.dwg'
    source.write_bytes(b'Self-authored normalized source fixture; no native DWG IO.')
    document['intake'].update(source_path=str(source), source_sha256=digest_file(source),
                             units='mm', input_units='mm', scale_to_mm=1)
    decisions['source_sha256'] = decisions['recognition']['source_sha256'] = document['intake']['source_sha256']
    bound = bind_native_endcap_throat_recipes(document, rules, decisions, [recipe])
    return document, rules, bound, target


@pytest.mark.parametrize('mode', ['uncached', 'cold', 'warm'])
def test_coupled_recognition_owns_its_config_and_preserves_bound_input(tmp_path, mode):
    document, rules, bound, target = bound_scene(tmp_path)
    original = deepcopy(bound)
    cache = None if mode == 'uncached' else ReviewCache(tmp_path / 'cache')
    if mode == 'warm':
        attach_automatic_plan({'components': {}, 'counts': {}}, document, rules,
                              deepcopy(bound['recognition']), review_cache=cache)
    classification = {'components': {}, 'counts': {}}
    attach_automatic_plan(classification, document, rules, bound['recognition'], review_cache=cache)
    assert bound == original, 'Recognition canonicalization wrote through the caller decision object'
    config = classification['automatic_plan']['source_network_config']
    config['opening_host_alignment_overrides'][target]['reason'] += ' output-only edit'
    assert bound == original, 'Published classification retained an alias into bound decisions'


def prepared_scene(tmp_path):
    document, rules, bound, target = bound_scene(tmp_path)
    job = tmp_path / 'job'
    job.mkdir()
    classification = {'components': {}, 'counts': {}}
    # A warm prepare and a cold review are both ordinary supported executions.
    # Warm only computation output, with a separate input object as a prior
    # process would use; no validation receipt is supplied.
    attach_automatic_plan(classification, document, rules, deepcopy(bound['recognition']),
                          review_cache=ReviewCache(job / '.review-cache'))
    for name, value in [('document.json', document), ('classification.json', classification),
                        ('decisions.json', bound), ('rules.json', rules), ('job.json', {}),
                        ('layers.json', inventory_layers(document, classification))]:
        _write(job / name, value)
    output = job / 'prepared-building-base.plan.json'
    result = prepare_base_job(job, output)
    assert result['status'] == 'ready_for_review', result
    assert not result['approval_granted'] and not result['native_delivery_created']
    fresh = load_job_context(job, require_decisions=True, include_classification=True)
    attach_automatic_plan(fresh['classification'], fresh['document'], fresh['rules'],
                          fresh['decisions']['recognition'], review_cache=ReviewCache(tmp_path / 'cold-review-cache'))
    return job, _read(output), fresh


def test_prepare_once_replays_after_fresh_disk_load_and_cold_recognition(tmp_path):
    job, base, fresh = prepared_scene(tmp_path)
    result = verify_assembly_recipe(base, fresh['document'], fresh['classification'], fresh['decisions'])
    assert result == {'status': 'independently_replayed', 'geometry_replayed': True}
    from dwg_semantic.prepared import validate_prepared_building_base
    assert not validate_prepared_building_base(base, fresh['document'], fresh['classification'], fresh['decisions'])['blockers']
    assert not (job / 'approval.json').exists() and not list(job.glob('*.skp'))


@pytest.mark.parametrize('change', ['source', 'height', 'tag', 'geometry', 'evidence', 'classification', 'derived_height', 'forged_base'])
def test_independent_replay_still_rejects_actual_or_forged_changes(tmp_path, change):
    job, base, fresh = prepared_scene(tmp_path)
    document, classification, decisions = fresh['document'], fresh['classification'], fresh['decisions']
    if change == 'source':
        source = next(row for row in document['entities'] if row['entity_id'] == 'A-cap')
        source['start_world']['x'] += 3
    elif change == 'height':
        decisions['layer_mapping']['WALL']['height_mm'] += 7
    elif change == 'tag':
        base['groups'][0]['tag'] = 'FORGED-TAG'
    elif change == 'geometry':
        base['groups'][0]['outer'][0][0] += 7
    elif change == 'evidence':
        row = next(row for row in base['groups'] if row.get('source_planar_contract'))
        row['source_planar_contract']['source_geometry_sha256'] = 'f' * 64
    elif change == 'classification':
        classification['automatic_plan']['wall_materials'][0]['geometry_evidence'] = 'Forged source proof'
    elif change == 'derived_height':
        decisions['prepared_base_height_rules'][base['groups'][0]['id']]['height_mm'] += 7
    else:
        # Updating the claimed derived rule together with external geometry
        # does not turn either value into an independent source reconstruction.
        group = base['groups'][0]
        group['height_mm'] += 7
        decisions['prepared_base_height_rules'][group['id']]['height_mm'] = group['height_mm']
    with pytest.raises((WorkflowError, ValueError)):
        verify_assembly_recipe(base, document, classification, decisions)
