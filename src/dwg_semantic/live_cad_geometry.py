"""Compatibility import for dwg_semantic.live_cad_geometry."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.live_cad_geometry", {'_digest': ('dwg_semantic.core.primitives', 'json_sha256'),
 '_path_key': ('dwg_semantic.intake.cad_environment', '_path_key'),
 'as_finite_number': ('dwg_semantic.core.primitives', 'as_finite_number'),
 'require_fresh_selection': ('dwg_semantic.intake.cad_selection', 'require_fresh_selection'),
 'validate_current_selection': ('dwg_semantic.sync.selection_recheck', 'validate_current_selection')})
