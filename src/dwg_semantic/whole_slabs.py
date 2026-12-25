"""Compatibility import for dwg_semantic.whole_slabs."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.slabs.whole_slabs", {'interval_rows': ('dwg_semantic.geometry.mesh_union', 'interval_rows'),
 'validate_whole_payload': ('dwg_semantic.geometry.slabs.slab_validation', 'validate_whole_payload')})
