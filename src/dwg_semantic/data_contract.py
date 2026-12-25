"""Compatibility import for dwg_semantic.data_contract."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.data_contract", {'resolve_candidate_ref': ('dwg_semantic.recognition.candidate_contract', 'resolve_candidate_ref')})
