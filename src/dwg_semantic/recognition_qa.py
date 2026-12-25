"""Compatibility import for dwg_semantic.recognition_qa."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.recognition_review", {}, package=True)
