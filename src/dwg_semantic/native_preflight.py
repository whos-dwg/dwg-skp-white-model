"""Compatibility import for dwg_semantic.native_preflight."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.native.native_preflight", {'prepare_review_geometry': ('dwg_semantic.geometry.material_conditioning', 'prepare_review_geometry')})
