from copy import deepcopy
import hashlib
import json
from unittest.mock import patch

import pytest

from dwg_semantic import modeling_standard, pipeline, prepared, presentation_review, review_cache
from dwg_semantic import fixed_standard_validation, native_preflight, slab_contacts, slab_modeling
from dwg_semantic.live_repair import (
    LiveRepairError, pack_live_repair_plan, seal_live_repair_plan, unwrap_live_repair_plan, validate_plan_digest,
)
from dwg_semantic.model_plan_io import MODEL_PLAN_LIMIT, publish_model_plan
from dwg_semantic.replay_base import resolve_building_replay_base
from dwg_semantic.workflow_io import WorkflowError, _read
from test_change_impact import native_boundary
from test_prepared_opening_height_local import prepared_baseline
from test_rc_local import rc_case


def legacy_plan(plan, envelope):
    return {**plan, 'canonical_body_json': envelope['body_json']}


def test_plan_envelope_preserves_signed_utf8_and_halves_wire_size():
    plan = seal_live_repair_plan({'schema': 'dwg-skp-live-repair-plan-v1',
                                  '幾何': [[1e-5, -0.0, 9.1e-100]] * 6000})
    envelope = pack_live_repair_plan(plan)
    digest = hashlib.sha256(envelope['body_json'].encode('utf-8')).hexdigest()
    assert envelope['plan_sha256'] == digest
    old = legacy_plan(plan, envelope)
    size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    assert size(envelope) < size(old) * 0.52
    for value in (plan, envelope, old):
        assert unwrap_live_repair_plan(value) == plan
        assert validate_plan_digest(value) == digest
        assert pack_live_repair_plan(value) == envelope
    assert 'canonical_body_json' not in plan
    with pytest.raises(LiveRepairError, match='雜湊不符'):
        unwrap_live_repair_plan({**envelope, 'body_json': envelope['body_json'].replace('-0.0', '0.0', 1)})
    old['幾何'] = [[0, 0, 0]]
    with pytest.raises(LiveRepairError, match='雜湊不符'):
        unwrap_live_repair_plan(old)


def test_embedded_ruby_validates_python_envelope_and_legacy_bytes(tmp_path):
    from test_sync_bridge_contract import run_ruby
    from test_sync_cli import bind_case
    plan = seal_live_repair_plan({'schema': 'dwg-skp-live-repair-plan-v1', '幾何': [1e-5, -0.0, 9.1e-100]})
    envelope = pack_live_repair_plan(plan)
    request = {'snapshot': bind_case(tmp_path)['state'], 'mode': 'digest'}
    for value in (envelope, legacy_plan(plan, envelope)):
        assert run_ruby({**request, 'plan': value}) == {
            'accepted': True, 'digest': plan['plan_sha256'], 'operations': []}
    changed = {**envelope, 'body_json': envelope['body_json'].replace('1e-05', '1e-04')}
    result = run_ruby({**request, 'plan': changed})
    assert result['code'] == 'PLAN_DIGEST_MISMATCH' and not result['operations']


def test_slim_model_restores_large_evidence_and_validates_the_replay_base(tmp_path):
    references = [{'id': 'reference', 'evidence': '參考' * 1700}] * 1050
    base = {'groups': [{'id': 'wall'}]}
    model = {'schema': 'dwg-skp-model-v2', 'units': 'mm', 'references': references,
             'groups': [{'id': 'wall'}], 'building_replay_base': base}
    bindings = publish_model_plan(model, tmp_path)
    path = tmp_path / 'model.plan.json'
    raw = json.loads(path.read_bytes())
    assert path.stat().st_size < MODEL_PLAN_LIMIT and 'building_replay_base' not in raw
    assert raw['model_evidence_ref']['file'] in bindings
    assert _read(path)['references'] == references
    assert resolve_building_replay_base(raw, tmp_path) == base
    assert resolve_building_replay_base({**raw, 'building_replay_base': base}) == base
    evidence = tmp_path / raw['model_evidence_ref']['file']
    evidence.write_bytes(evidence.read_bytes() + b'\n')
    with pytest.raises(WorkflowError, match='模型證據附檔 SHA-256'):
        _read(path)
    path = tmp_path / raw['building_replay_base_ref']['file']
    path.write_bytes(path.read_bytes() + b'\n')
    with pytest.raises(WorkflowError, match='SHA-256'):
        resolve_building_replay_base(raw, tmp_path)
    path.unlink()
    with pytest.raises(WorkflowError, match='無法讀取'):
        resolve_building_replay_base(raw, tmp_path)


def test_legacy_whole_slab_validates_and_reduces_to_the_compact_audit():
    from dwg_semantic.mesh_union import interval_rows
    from dwg_semantic.whole_slabs import _sections, compact_whole_audit, validate_whole_payload
    from test_whole_slabs import plan

    compact = plan(stepped=True, hole=True)
    legacy = deepcopy(compact)
    group, = legacy['groups']
    record, = legacy['whole_slab_audit']['systems']
    cells = group['construction_cells']
    record.update(source_prisms=deepcopy(cells), z_slices=_sections(interval_rows(cells)),
                  recipe=deepcopy(group['evidence']['construction_recipe']))
    legacy['whole_slab_audit'].update(schema='dwg-whole-slab-audit-v1',
        source_prism_payload={'groups': deepcopy(cells), 'slab_audit': deepcopy(legacy['slab_audit'])})
    assert validate_whole_payload(compact) == validate_whole_payload(legacy) == []
    compact_whole_audit(legacy)
    assert legacy == compact


@pytest.mark.parametrize('had_receipt', [False, True])
def test_rebind_rolls_back_every_written_file_on_certification_failure(tmp_path, native_boundary, monkeypatch, had_receipt):
    from dwg_semantic.change_impact import assess_reuse

    job, _, _ = prepared_baseline(tmp_path / 'source')
    assessment, previous = assess_reuse(job)
    assert assessment['eligible']
    receipt = job / '.validation-receipts/full-review.json'
    if not had_receipt:
        receipt.unlink()
    decisions = _read(job / 'decisions.json')
    model = _read(job / 'model.plan.json')
    del model['building_replay_base_ref']
    model['building_replay_base'] = {'groups': [], 'test_change': True}
    decisions['notes'] = 'Changed during the rebind'
    watched = [job / name for name in ('decisions.json', 'model.plan.json', 'review.json',
                                       'prepared-building-base.validated.json', 'change-impact.json')]
    watched.append(receipt)
    before = {path: path.read_bytes() if path.exists() else None for path in watched}
    certify = presentation_review.certify_review

    def fail_after_write(*args, **kwargs):
        certify(*args, **kwargs)
        for path in watched[:4]:
            assert path.read_bytes() != before[path]
        raise WorkflowError('injected certification failure')

    monkeypatch.setattr(presentation_review, 'certify_review', fail_after_write)
    with pytest.raises(WorkflowError, match='injected certification failure'):
        presentation_review.rebind_review(job, previous, assessment, physical_update=(decisions, model), render=True)
    assert {path: path.read_bytes() if path.exists() else None for path in watched} == before


def test_certification_rejects_invalid_receipt(tmp_path, monkeypatch):
    from dwg_semantic.workflow_io import _write

    review = {'review_sha256': 'review', 'runtime_sha256': 'runtime', 'input_hashes': {}}
    _write(tmp_path / 'review.json', review)
    monkeypatch.setattr(presentation_review, 'record', lambda *_args, **_kwargs:
                        {'valid': False, 'code': 'receipt_record_invalid', 'next_action': '重新審查'})
    with pytest.raises(WorkflowError, match='receipt_record_invalid'):
        presentation_review.certify_review(tmp_path, review)


def test_same_review_reuses_prepared_slabs_cuts_and_standard_validation(tmp_path, native_boundary):
    from dwg_semantic.base_assembly import prepare_base_job

    job = rc_case(tmp_path / 'source')
    base = job / 'prepared-building-base.plan.json'
    assert prepare_base_job(job, base)['status'] == 'ready_for_review'
    with (patch.object(slab_modeling, 'prepare_slabs', wraps=slab_modeling.prepare_slabs) as slabs,
          patch.object(slab_contacts, '_calculate_building_slab_cuts', wraps=slab_contacts._calculate_building_slab_cuts) as cuts,
          patch.object(modeling_standard, 'enforce_standard_payload', wraps=modeling_standard.enforce_standard_payload) as standard,
          patch.object(fixed_standard_validation, 'validate_fixed_payload', wraps=fixed_standard_validation.validate_fixed_payload) as fixed):
        optimized = pipeline.review_job(job, force_full=True)
    assert optimized['status'] == 'ready_for_confirmation', optimized['blockers']
    model = _read(job / 'model.plan.json')
    assert slabs.call_count == 1
    assert cuts.call_count == 2
    assert standard.call_count == fixed.call_count == 1
    validate = prepared.validate_prepared

    def recompute(*args, **kwargs):
        for key in ('_prepared_slabs', '_slab_cuts', '_standard_validation'):
            kwargs.pop(key, None)
        return validate(*args, **kwargs)

    with (patch.object(prepared, 'validate_prepared', side_effect=recompute),
          patch.object(review_cache, 'command_calculation', side_effect=lambda stage, inputs, compute, **kwargs: compute()),
          patch.object(slab_modeling, 'prepare_slabs', wraps=slab_modeling.prepare_slabs) as repeated_slabs,
          patch.object(slab_contacts, '_calculate_building_slab_cuts', wraps=slab_contacts._calculate_building_slab_cuts) as repeated_cuts):
        reference = pipeline.review_job(job, force_full=True)
    assert reference['blockers'] == optimized['blockers']
    assert _read(job / 'model.plan.json') == model
    assert repeated_slabs.call_count > slabs.call_count
    assert repeated_cuts.call_count > cuts.call_count


def test_geometry_change_invalidates_prepared_standard_validation(tmp_path, native_boundary):
    job, _, _ = prepared_baseline(tmp_path / 'source')
    condition = native_preflight.prepare_review_geometry

    def modify(payload):
        result = condition(payload)
        if 'prepared_base_binding' in result:
            wall = next(row for row in result['groups'] if row['category'] == 'architectural_wall')
            wall['height_mm'] -= 100
        return result

    with patch.object(native_preflight, 'prepare_review_geometry', side_effect=modify):
        result = pipeline.review_job(job, force_full=True)
    assert result['status'] == 'blocked'
    assert any(row.get('code') == 'fixed_standard_actual_top_not_at_local_underside' for row in result['blockers'])
