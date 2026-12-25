"""Compatibility import for dwg_semantic.geometry_limits."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.geometry_support", {}, package=True)
