"""Compatibility import for dwg_semantic.slab_recognition."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.slab_recognition", {'layer_of': ('dwg_semantic.core.primitives', 'layer_of')})
