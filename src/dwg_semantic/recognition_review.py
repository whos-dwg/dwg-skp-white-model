"""Compatibility import for dwg_semantic.recognition_review."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.recognition_review", {'parts': ('dwg_semantic.core.primitives', 'polygon_parts')})
