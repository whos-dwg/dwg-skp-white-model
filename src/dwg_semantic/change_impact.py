"""Compatibility import for dwg_semantic.change_impact."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.change_impact", {'DOMAINS': ('dwg_semantic.geometry.intent_impact', 'DOMAINS'),
 '_row': ('dwg_semantic.geometry.intent_impact', '_row'),
 '_targets': ('dwg_semantic.geometry.intent_impact', '_targets'),
 '_write': ('dwg_semantic.core.workflow_io', '_write'),
 'impact_matrix': ('dwg_semantic.geometry.intent_impact', 'impact_matrix'),
 'make_binding': ('dwg_semantic.modeling.reuse_binding', 'make_binding'),
 'native_identity': ('dwg_semantic.modeling.reuse_binding', 'native_identity'),
 'refresh_explanations': ('dwg_semantic.geometry.intent_impact', 'refresh_explanations'),
 'stage_counts': ('dwg_semantic.core.workflow_observation', 'stage_counts'),
 'verified_approved_parent': ('dwg_semantic.modeling.review_binding', 'verified_approved_parent'),
 'write_report': ('dwg_semantic.modeling.reuse_report', 'write_report')})
