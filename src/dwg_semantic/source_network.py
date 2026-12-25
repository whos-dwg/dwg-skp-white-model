"""Compatibility import for dwg_semantic.source_network."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.source_network", {'dimensions': ('dwg_semantic.recognition.plan_geometry', 'dimensions')})
