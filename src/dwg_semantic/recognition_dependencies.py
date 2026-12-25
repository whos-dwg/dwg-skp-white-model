"""Compatibility import for dwg_semantic.recognition_dependencies."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.source_identity", {}, package=True)
