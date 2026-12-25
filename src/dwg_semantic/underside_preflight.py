"""Compatibility import for dwg_semantic.underside_preflight."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.underside_preflight", {'remainder_issues': ('dwg_semantic.geometry.remainder_contract', 'remainder_issues')})
