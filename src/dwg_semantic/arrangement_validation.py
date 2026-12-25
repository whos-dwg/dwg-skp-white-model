"""Compatibility import for dwg_semantic.arrangement_validation."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.source_network", {}, package=True)
