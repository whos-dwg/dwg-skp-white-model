"""Geometry reused within one validator call must retain holes and local Z."""
import copy

from dwg_semantic.fixed_standard_validation import validate_fixed_payload
from dwg_semantic.modeling_standard import FIXED


def rectangle(x0, y0, x1, y1, holes=()):
    return {'outer': [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
            'holes': copy.deepcopy(list(holes))}


def vertical(identity, footprint, top):
    return {'id': identity, 'category': 'architectural_wall', 'mode': 'solid_extrusion',
            **footprint, 'base_z_mm': 0, 'height_mm': top,
            'source_entity_ids': [identity + ':source'], 'evidence': {'reason': 'synthetic source'}}


def fixture():
    left = {'id': 'left', 'category': 'slab', 'slab_role': 'overhead_slab',
            'base_z_mm': 3000, 'height_mm': 200,
            **rectangle(0, 0, 50, 100, holes=[[[20, 40], [30, 40], [30, 60], [20, 60]]])}
    right = {'id': 'right', 'category': 'slab', 'slab_role': 'overhead_slab',
             'base_z_mm': 3200, 'height_mm': 200, **rectangle(50, 0, 100, 100)}
    slabs = [{'id': r['id'] + ':shell', 'category': 'slab', 'mode': 'boundary_mesh',
              'assembly_mode': 'whole_uniform_thickness', 'construction_cells': [r]}
             for r in (left, right)]
    # Same label deliberately does not imply the same footprint or height.
    projections = [{'id': 'same-label', 'footprint': rectangle(100, 0, 110, 20),
                    'cap_z_mm': 3200, 'roof_component_ids': ['right']},
                   {'id': 'same-label', 'footprint': rectangle(-10, 0, 0, 20),
                    'cap_z_mm': 3000, 'roof_component_ids': ['left']}]
    groups = [vertical('hole-edge', rectangle(19.999, 40, 20, 60), 3000),
              vertical('high', rectangle(60, 0, 70, 10), 3200),
              vertical('projected-high', rectangle(100, 0, 110, 10), 3200),
              vertical('projected-low', rectangle(-10, 0, 0, 10), 3000), *slabs]
    return {'modeling_standard': copy.deepcopy(FIXED), 'groups': groups,
            'fixed_standard_audit': {'standard': copy.deepcopy(FIXED), 'all_pass': True,
                                     'issues': [], 'bounded_accessory_extents': []},
            'wall_under_roof_audit': {'enabled': True, 'all_pass': True,
                                     'height_projection_regions': projections}}


def test_exact_hole_edge_multiple_caps_and_distinct_same_label_projections():
    payload = fixture()
    before = copy.deepcopy(payload)
    assert validate_fixed_payload(payload) == []
    assert payload == before


def test_true_hole_change_is_seen_on_next_call_and_not_filled():
    payload = fixture()
    assert validate_fixed_payload(payload) == []
    roof = payload['groups'][-2]['construction_cells'][0]
    roof['holes'][0][0][0] = roof['holes'][0][3][0] = 19.998
    assert validate_fixed_payload(payload) == [
        {'code': 'fixed_standard_underside_coverage_required', 'component_id': 'hole-edge'}]


def test_actual_cap_change_does_not_reuse_a_passing_height_result():
    payload = fixture()
    assert validate_fixed_payload(payload) == []
    payload['groups'][1]['height_mm'] = 3000
    assert validate_fixed_payload(payload) == [
        {'code': 'fixed_standard_actual_top_not_at_local_underside', 'component_id': 'high', 'cap_z_mm': 3200}]


def test_projection_reference_and_footprint_changes_are_rechecked_each_call():
    payload = fixture()
    assert validate_fixed_payload(payload) == []
    projection = payload['wall_under_roof_audit']['height_projection_regions'][0]
    projection['roof_component_ids'] = ['missing-source-bound-roof']
    assert validate_fixed_payload(payload) == [
        {'code': 'fixed_standard_invalid_height_projection', 'component_id': 'projected-high'},
        {'code': 'fixed_standard_underside_coverage_required', 'component_id': 'projected-high'}]
    projection['roof_component_ids'] = ['right']
    projection['footprint'] = rectangle(105, 0, 110, 20)
    assert validate_fixed_payload(payload) == [
        {'code': 'fixed_standard_underside_coverage_required', 'component_id': 'projected-high'}]


def test_lowest_cap_and_high_side_are_checked_for_each_vertical():
    payload = fixture()
    payload['groups'][1].update(rectangle(40, 0, 60, 10))
    assert validate_fixed_payload(payload) == [
        {'code': 'fixed_standard_actual_top_not_at_local_underside', 'component_id': 'high', 'cap_z_mm': 3000}]


def test_lazy_geometry_keeps_invalid_vertical_then_bad_evidence_order():
    payload = fixture()
    payload['groups'][0]['height_mm'] = 0
    del payload['wall_under_roof_audit']['height_projection_regions'][0]['footprint']
    assert validate_fixed_payload(payload) == [
        {'code': 'fixed_standard_invalid_vertical_geometry_or_height', 'component_id': 'hole-edge'},
        {'code': 'fixed_standard_invalid_geometry_or_height_evidence', 'detail': "'footprint'"}]
    payload['groups'] = payload['groups'][-2:]
    assert validate_fixed_payload(payload) == []
