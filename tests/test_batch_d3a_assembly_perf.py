from collections import Counter
from unittest.mock import patch

import pytest
from shapely.geometry.base import BaseGeometry

from dwg_semantic.core import operation_guard
from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.pure_preparation import preparation_scope, preparation_report
from dwg_semantic.geometry import geometry, building_geometry
from dwg_semantic.geometry.slabs import slab_validation, wall_under_roof
from dwg_semantic.recognition.opening_recognition import canonical_door_assemblies, cut_wall_plan
from dwg_semantic.recognition.source_accounting import _source_boundary_coverage
from test_change_impact import make_job
from test_operation_guard_round import fixture as blocked_job
from test_wall_under_roof import config, rectangle, roof, wall
from dwg_semantic.core.workflow_io import _read


def test_warm_guard_verifies_bytes_without_reencoding_result(tmp_path, monkeypatch):
    job, source = blocked_job(tmp_path)
    executions = []

    @operation_guard.blocked_diagnostic_guard('review')
    def review(job):
        executions.append(job)
        return {'status': 'blocked', 'blockers': [{'code': 'pending', 'sources': ['A', 'B']}]}

    first = review(job)
    original = operation_guard.fingerprint

    def fingerprint(value):
        assert set(value) == {'operation', 'runtime', 'files', 'parameters'}
        return original(value)

    monkeypatch.setattr(operation_guard, 'fingerprint', fingerprint)
    warm = review(job)
    assert warm['run_guard']['source_freshness_checked']
    assert warm['blockers'] == first['blockers']
    warm['blockers'][0]['sources'].clear()
    assert review(job)['blockers'] == first['blockers']
    assert len(executions) == 1

    pointer = job / '.blocked-diagnostics/review.json'
    pointer.write_bytes(pointer.read_bytes().replace(b'"pending"', b'"altered"'))
    assert review(job) == first
    document = job / 'document.json'
    document.write_bytes(document.read_bytes() + b'\n')
    assert review(job) == first
    assert len(executions) == 3
    source.write_bytes(b'changed CAD source')
    with pytest.raises(WorkflowError, match='改變'):
        review(job)
    assert len(executions) == 3


def test_door_index_preserves_greedy_matching_and_order(monkeypatch):
    calls = []
    original = BaseGeometry.hausdorff_distance

    def measured(self, other):
        calls.append(None)
        return original(self, other)

    monkeypatch.setattr(BaseGeometry, 'hausdorff_distance', measured)

    def door(identity, x, leaves=1):
        return {'id': identity, 'instance_path': identity, 'source_entity_ids': [identity],
                'clearance_footprint': rectangle(x=x, width=10, depth=10), 'leaf_count': leaves}

    door_a, door_b, door_c = door('a', 0), door('b', .0625, 2), door('c', .125)
    unlocated = {'id': 'no footprint'}
    distant = [door(str(i), i * 100) for i in range(1, 65)]
    canonical = canonical_door_assemblies([door_a, unlocated, door_b, door_c, *distant], tolerance=.0625)
    assert canonical[0]['coincident_source_assembly_ids'] == ['a', 'b']
    assert canonical[0]['clearance_footprint'] == door_b['clearance_footprint']
    assert canonical[1:] == [unlocated, door_c, *distant]
    assert len(calls) == 2

    wall_input = {'id': 'wall', 'footprint': rectangle(width=80)}
    same_id = dict(door_a, clearance_footprint=rectangle(x=30, width=10, depth=10))
    fragments, cuts = cut_wall_plan([wall_input], [same_id, door_a, *distant, unlocated])
    assert cuts[0]['door_ids'] == ['a', 'a']
    assert cuts[0]['removed_plan_area_mm2'] == 200
    assert sum(row['area_mm2'] for row in fragments) == 7800


def test_roof_union_is_built_once_for_the_same_ordered_regions():
    groups = [wall(str(i), top=3500, shape=rectangle(x=i * 20, width=10)) for i in range(12)]
    slabs = [roof('roof', shape=rectangle(width=800))]
    with patch.object(wall_under_roof, 'unary_union', wraps=wall_under_roof.unary_union) as union:
        resolved = wall_under_roof.resolve_walls_under_roof(groups, slabs, config())
    assert resolved['groups'] == groups
    assert resolved['blockers'] == []
    assert [row['cap_regions'][0]['roof_component_ids'] for row in resolved['audit']['changes']] == [['roof']] * 12
    # One union for roof geometry and independent per-wall coverage checks.
    assert union.call_count == 1 + len(groups)


def test_source_coverage_reuses_geometry_within_one_command():
    entity = {'type': 'LINE', 'start': {'x': 0, 'y': 10, 'z': 0}, 'end': {'x': 20, 'y': 10, 'z': 0}}
    coverage = [rectangle(width=20), rectangle(x=20, width=20)]
    with preparation_scope():
        result = _source_boundary_coverage(entity, None, [], coverage)
        assert _source_boundary_coverage(entity, None, [], coverage) == result
        assert result['uncovered_length_mm'] == 0
        coverage[0] = rectangle(x=5, width=15)
        assert _source_boundary_coverage(entity, None, [], coverage)['uncovered_length_mm'] > 4
        counts = preparation_report()['counts']
        assert counts['source_material_coverage_union.builds'] == 2
        assert counts['source_material_coverage_union.reuses'] == 1


def test_building_base_does_one_overlap_scan_per_geometry_stage(tmp_path):
    job, _ = make_job(tmp_path)
    document, classification, decisions = (_read(job / name) for name in
                                            ('document.json', 'classification.json', 'decisions.json'))
    with patch.object(slab_validation, '_calculate_solid_overlaps',
                      wraps=slab_validation._calculate_solid_overlaps) as scan:
        base = geometry.prepare_model(document, classification, decisions)
        assert Counter(len(call.args[0]) for call in scan.call_args_list) == {len(base['groups']): 1}
        scan.reset_mock()
        finished, _ = building_geometry.finalize_building_base(base, document, classification, decisions)
        assert len(finished['groups']) == len(base['groups'])
        scan.assert_called_once()
