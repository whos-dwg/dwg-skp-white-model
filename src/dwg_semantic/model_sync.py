"""Compatibility import for dwg_semantic.model_sync."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.model_sync", {'_entity_lines': ('dwg_semantic.sync.selection_regions', '_entity_lines'),
 'default_rules_path': ('dwg_semantic.recognition.rules', 'default_rules_path'),
 'hatch_profiles': ('dwg_semantic.recognition.plan_geometry', 'hatch_profiles'),
 'model_entities': ('dwg_semantic.recognition.source_entities', 'model_entities'),
 'positive_material': ('dwg_semantic.geometry.geometry_support', 'positive_material'),
 'volume_tolerance': ('dwg_semantic.geometry.geometry_support', 'volume_tolerance')})
