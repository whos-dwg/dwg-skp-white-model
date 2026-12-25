"""Compatibility import for dwg_semantic.source_causes."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.workflow.source_review", {}, package=True)
