"""Compatibility import for dwg_semantic.geometry."""
from .._compat import redirect

redirect(__name__, "dwg_semantic.recognition.source_geometry", {}, package=True)
