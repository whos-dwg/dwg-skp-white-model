"""Compatibility import for dwg_semantic.prepared."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.prepared", {'resolve_building_replay_base': ('dwg_semantic.modeling.replay_base', 'resolve_building_replay_base')})
