"""Compatibility import for dwg_semantic.slab_local."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.slab_local", {'cut_replay_evidence': ('dwg_semantic.geometry.slabs.slab_cut_evidence', 'cut_replay_evidence'),
 'merge_cut_audit': ('dwg_semantic.geometry.slabs.slab_cut_evidence', 'merge_cut_audit')})
