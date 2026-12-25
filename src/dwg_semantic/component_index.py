"""Compatibility import for dwg_semantic.component_index."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.component_index", {'initial_seed': ('dwg_semantic.geometry.initial_index', 'initial_seed')})
