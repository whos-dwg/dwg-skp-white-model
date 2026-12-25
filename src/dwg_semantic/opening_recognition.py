"""Compatibility import for dwg_semantic.opening_recognition."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.opening_recognition", {'dimensions': ('dwg_semantic.recognition.plan_geometry', 'dimensions')})
