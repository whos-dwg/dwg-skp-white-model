"""Compatibility import for dwg_semantic.report."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.workflow.cli")
