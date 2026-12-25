"""Compatibility import for dwg_semantic.source_tags."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.slabs.slab_modeling", {}, package=True)
