"""Compatibility import for dwg_semantic.recognized_model."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.recognized_model", {'layer_of': ('dwg_semantic.core.primitives', 'layer_of')})
