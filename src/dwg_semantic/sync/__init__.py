"""Compatibility import for dwg_semantic.sync."""
from .._compat import redirect

redirect(__name__, "dwg_semantic.workflow.sync_cli", {}, package=True)
