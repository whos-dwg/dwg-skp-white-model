"""Defaults and validation for plan recognition settings."""
from __future__ import annotations


DEFAULTS = {
    "precision_mm": .01, "minimum_material_area_mm2": 5000,
    "maximum_wall_inradius_mm": 375, "maximum_wall_hydraulic_width_mm": 700,
    "facade_terms": ["facade", "curtain", "glaz", "curt", "帷幕", "幕牆", "幕墙"],
    "glazing_thickness_range_mm": [8, 45], "frame_thickness_range_mm": [45, 150],
    "facade_section_length_range_mm": [150, 2500], "collinear_gap_repair_mm": 0,
    "collinear_gap_minimum_source_length_mm": 0,
    "symbol_boundary_search_mm": 100, "door_host_search_mm": 450,
    "maximum_frame_recess_mm": 150,
    "door_assembly_connection_mm":150,
    "stair_mark_boundary_tolerance_mm":0,
    "coupled_wall_network_mode":"auto",
    "maximum_opening_component_extent_mm":12000,
    "maximum_swing_edge_offset_mm":100,
}


def recognition_settings(rules,decisions=None):
    return {**DEFAULTS,
            'maximum_opening_component_extent_mm':rules.get('opening',{}).get('maximum_component_extent_mm',12000),
            **rules.get('plan_recognition',{}),**(decisions or{}).get('settings',{})}
