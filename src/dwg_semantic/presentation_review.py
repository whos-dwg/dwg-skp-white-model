"""Compatibility import for dwg_semantic.presentation_review."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.presentation_review", {'ReviewCertificationError': ('dwg_semantic.modeling.review_proof', 'ReviewCertificationError'),
 'certify_review': ('dwg_semantic.modeling.review_proof', 'certify_review'),
 'record': ('dwg_semantic.modeling.review_proof', 'record'),
 '_proof': ('dwg_semantic.modeling.review_proof', '_proof')})
