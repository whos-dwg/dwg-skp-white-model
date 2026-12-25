"""Compatibility import for dwg_semantic.annotation_bindings."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.annotation_bindings", {'bind_structural_height_zones': ('dwg_semantic.recognition.slab_annotation_bindings',
                                  'bind_structural_height_zones')})
