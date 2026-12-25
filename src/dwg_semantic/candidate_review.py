"""Compatibility import for dwg_semantic.candidate_review."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.candidate_review", {'material_binding': ('dwg_semantic.recognition.candidate_contract', 'material_binding'),
 'role_issues': ('dwg_semantic.recognition.candidate_contract', 'role_issues')})
