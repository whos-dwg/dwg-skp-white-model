"""Compatibility import for dwg_semantic.modeling_standard."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.modeling_standard", {'VERSION': ('dwg_semantic.geometry.fixed_rules', 'VERSION'),
 'roof_height_seed': ('dwg_semantic.geometry.slabs.roof_height', 'roof_height_seed')})
