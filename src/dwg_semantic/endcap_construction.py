"""Compatibility import for dwg_semantic.endcap_construction."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.explicit_opening_binding", {}, package=True)
