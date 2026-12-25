from copy import deepcopy
import ctypes
import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from dwg_semantic import base_assembly, review_cache, source_accounting
from dwg_semantic.modeling_standard import finish_composition, seed_standard
from dwg_semantic.native_preflight import probe_geometry_identity, probe_native_geometry
from dwg_semantic.plan_geometry import SourceIndex
from dwg_semantic.pure_preparation import preparation_scope
from dwg_semantic.review_cache import ReviewCache, fingerprint
from dwg_semantic.workflow_io import WorkflowError


def group():
    return {'id': 'wall', 'mode': 'solid_extrusion', 'category': 'architectural_wall',
            'source_layer': 'Walls', 'source_entity_ids': ['wall'], 'base_z_mm': 0, 'height_mm': 300,
            'outer': [[0, 0], [100, 0], [100, 20], [0, 20]], 'holes': []}


def source_document():
    return {'intake': {'source_sha256': 'original-file-sha', 'units': 'mm'},
            'entities': [{'entity_id': 'wall', 'handle': 'wall', 'type': 'LWPOLYLINE',
                          'owner_block': '*Model_Space', 'layer': 'Walls', 'closed': True,
                          'vertices': [{'x': x, 'y': y} for x, y in group()['outer']]}]}


def test_assembly_receipt_survives_composition_but_binds_recipe_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv('DWG_SKP_AUTHORITY_DIR', str(tmp_path / 'authority'))
    job = tmp_path / 'job'
    job.mkdir()
    document = source_document()
    decisions = seed_standard({
        'layer_mapping': {'Walls': {'category': 'architectural_wall', 'height_mm': 300,
                                     'footprint_confirmed': True}},
    })
    base, decisions = base_assembly.assemble_building_base(document, {}, decisions)
    assert not base['blockers']
    assert base['groups']
    assert base_assembly.verify_assembly_recipe(base, document, {}, decisions, job=job)['geometry_replayed']

    component = base['groups'][0]
    payload = {'groups': [component], 'wall_under_roof_audit': {
        'enabled': True, 'height_rules': {component['id']: {'base_z_mm': 0, 'height_mm': 290}},
    }}
    finish_composition(payload, decisions)
    assert decisions['component_height_rules'][component['id']]['height_mm'] == 290
    with patch.object(base_assembly, 'assemble_building_base', wraps=base_assembly.assemble_building_base) as replay:
        result = base_assembly.verify_assembly_recipe(base, document, {}, decisions, job=job)
        assert result == {'status': 'reused_independent_validation', 'geometry_replayed': False}
        replay.assert_not_called()

        forged = deepcopy(decisions)
        forged['prepared_base_height_rules'][component['id']]['height_mm'] = 999
        with pytest.raises(WorkflowError, match='基底衍生規則'):
            base_assembly.verify_assembly_recipe(base, document, {}, forged, job=job)
        replay.assert_not_called()

        decisions['layer_mapping']['Walls']['height_mm'] = 310
        with pytest.raises(WorkflowError, match='獨立組裝結果不同'):
            base_assembly.verify_assembly_recipe(base, document, {}, decisions, job=job)
        assert replay.call_count == 1


def test_runtime_fingerprint_uses_cached_file_contents_and_tracks_edits(tmp_path, monkeypatch):
    code = tmp_path / 'sample.py'
    code.write_text('x = 1', encoding='utf-8')
    monkeypatch.setattr(review_cache, '__file__', str(tmp_path / 'review_cache.py'))
    review_cache.clear_runtime_fingerprint_cache()
    try:
        with patch.object(Path, 'read_bytes', autospec=True, side_effect=Path.read_bytes) as read:
            first = review_cache.runtime_fingerprint()
            assert review_cache.runtime_fingerprint() == first
            assert read.call_count == 1
            review_cache.clear_runtime_fingerprint_cache()
            assert review_cache.runtime_fingerprint() == first
            assert read.call_count == 2
            code.write_text('x = 200', encoding='utf-8')
            assert review_cache.runtime_fingerprint() != first
            assert read.call_count == 3
    finally:
        review_cache.clear_runtime_fingerprint_cache()


def test_cache_bytes_and_single_consumer_copy(tmp_path):
    result = {'文字': [{'value': 1}]}
    writer = ReviewCache(tmp_path, runtime='test')
    writer.run('stage', {}, lambda: result)
    path, = tmp_path.glob('*.json')
    serialized_result = path.read_bytes().split(b',"result":\n', 1)[1].removesuffix(b'\n}')
    assert json.loads(path.read_bytes())['raw_sha256'] == hashlib.sha256(serialized_result).hexdigest()

    reader = ReviewCache(tmp_path, runtime='test')
    with patch.object(review_cache, 'deepcopy', wraps=deepcopy) as copy:
        disk = reader.run('stage', {}, lambda: pytest.fail('disk cache miss'))
        copy.assert_called_once()
        disk['文字'][0]['value'] = 2
        copy.reset_mock()
        assert reader.run('stage', {}, lambda: pytest.fail('memory cache miss')) == result
        copy.assert_called_once()
        copy.reset_mock()
        assert reader.run('stage', {}, lambda: pytest.fail('memory cache miss'), copy_result=False) == result
        copy.assert_not_called()

    path.write_bytes(path.read_bytes().replace(b'"value":1', b'"value":9'))
    assert reader.run('stage', {}, lambda: {'rebuilt': True}) == {'rebuilt': True}


def test_cache_memory_only_and_legacy_record(tmp_path):
    cache = ReviewCache(tmp_path, runtime='test')
    result = cache.run('micro', {}, lambda: {'x': []}, persist=False, copy_result=False)
    assert cache.run('micro', {}, lambda: pytest.fail('memory cache miss'),
                     persist=False, copy_result=False) is result
    assert not list(tmp_path.iterdir())
    key = cache.events[0]['key']
    path = tmp_path / (key + '.json')
    path.write_text(json.dumps({'key': key, 'checksum': fingerprint(result), 'result': result}), encoding='utf-8')
    assert cache.run('micro', {}, lambda: pytest.fail('legacy cache miss')) == result
    cache.force_full = True
    assert cache.run('micro', {}, lambda: {'forced': True}, persist=False) == {'forced': True}
    assert not cache.events[-1]['reused']


def test_source_accounting_reuses_only_current_evidence_and_keeps_boundaries_in_memory(tmp_path):
    document = source_document()
    payload = {'groups': [group()]}
    decisions = {'layer_mapping': {'Walls': {'category': 'architectural_wall'}}}
    reference = source_accounting.final_source_accounting(document, payload, decisions)
    assert reference['all_accounted']
    cache = ReviewCache(tmp_path, runtime='test')
    token = review_cache._active_cache.set(cache)
    try:
        with patch.object(source_accounting, 'final_source_accounting',
                          wraps=source_accounting.final_source_accounting) as compute:
            assert source_accounting.attach_final_source_accounting(document, payload, decisions) == []
            payload['final_source_accounting']['records'].clear()
            payload['blockers'] = []
            assert source_accounting.attach_final_source_accounting(document, payload, decisions) == []
            assert payload['final_source_accounting'] == reference
            assert compute.call_count == 1
            assert any(e['stage'] == 'source_boundary_coverage' for e in cache.events)
            assert not list(tmp_path.glob('*.json'))

            payload['groups'][0]['outer'][1][0] -= 10
            assert source_accounting.attach_final_source_accounting(document, payload, decisions)
            payload['groups'][0]['outer'][1][0] += 10
            document['entities'][0]['vertices'][0]['x'] -= 20
            assert source_accounting.attach_final_source_accounting(document, payload, decisions)
            decisions['source_dispositions'] = {'wall': {'status': 'reference', 'scope': 'unmodeled_remainder',
                                                         'reason': 'reviewed synthetic remainder'}}
            assert source_accounting.attach_final_source_accounting(document, payload, decisions) == []
            assert compute.call_count == 4
    finally:
        review_cache._active_cache.reset(token)


def test_native_probe_rebinds_component_evidence_and_rejects_inward_volume(tmp_path, monkeypatch):
    library = tmp_path / 'SketchUpAPI.dll'
    library.write_bytes(b'synthetic SDK')
    monkeypatch.setattr('dwg_semantic.skp_native.discover_library', lambda: library)
    sdk = MagicMock()
    sdk.__enter__.return_value = sdk
    sdk.create.return_value = ctypes.c_void_p(1)
    sdk.group.return_value = (object(), object())
    sdk.edges.return_value = [object()]
    sdk.refs.return_value = [object()]
    sdk.count.return_value = 2

    def inward_faces(_ref, _entities, faces, **_options):
        sdk.triangle_mesh.return_value = [
            [ring[0], ring[i + 1], ring[i]]
            for ring, _ in faces for i in range(1, len(ring) - 1)
        ]
        return {'scale': 1}

    sdk.solid_geometry.side_effect = inward_faces
    monkeypatch.setattr('dwg_semantic.skp_native.Native', lambda **_: sdk)
    cache = ReviewCache(tmp_path / 'cache', runtime='test')
    initial = group()
    renamed = {**initial, 'id': 'different-wall', 'evidence': {'source': 'updated'}}
    changed = {**renamed, 'id': 'higher-wall', 'height_mm': 400}
    assert probe_geometry_identity(renamed) == probe_geometry_identity(initial)
    assert probe_geometry_identity(changed) != probe_geometry_identity(initial)
    payload = {'groups': [initial, renamed, changed], 'blockers': []}
    original_read = Path.read_bytes
    dll_reads = []

    def read(path):
        if path == library:
            dll_reads.append(path)
        return original_read(path)

    with patch.object(Path, 'read_bytes', read):
        checks = probe_native_geometry(payload, cache)['checks']
        assert sdk.create.call_count == 2
        assert [row['component_id'] for row in checks] == [g['id'] for g in payload['groups']]
        assert [row['geometry_sha256'] for row in checks] == [fingerprint(g) for g in payload['groups']]
        assert all(row['closed'] and not row['pass'] and row['volume_mm3'] < 0 for row in checks)
        assert {row['component_id'] for row in payload['blockers']} == {g['id'] for g in payload['groups']}

        probe_native_geometry({'groups': [initial], 'blockers': []}, cache)
        assert len(dll_reads) == 1
        library.write_bytes(b'new synthetic SDK')
        probe_native_geometry({'groups': [initial], 'blockers': []}, cache)
        assert len(dll_reads) == 2
        assert sdk.create.call_count == 3


def test_source_index_uses_content_without_serializing_entities_as_json():
    document = source_document()
    with preparation_scope(), patch.object(json, 'dumps', side_effect=AssertionError('unneeded JSON key')):
        first = SourceIndex(document)
        assert SourceIndex(deepcopy(document)).tree is first.tree
        document['entities'][0]['vertices'][1]['x'] = 120
        changed = SourceIndex(document)
        assert changed.tree is not first.tree
        assert changed.lines[0].length == 120
        assert first.lines[0].length == 100
