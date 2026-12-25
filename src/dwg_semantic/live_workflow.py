"""Compatibility import for dwg_semantic.live_workflow."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.live_workflow")
