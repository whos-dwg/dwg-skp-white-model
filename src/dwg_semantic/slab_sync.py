"""Compatibility import for dwg_semantic.slab_sync."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.slab_sync", {'shape': ('dwg_semantic.geometry.mesh_union', 'shape'),
 'topology': ('dwg_semantic.geometry.mesh_union', 'topology'),
 'validate_slab_rows': ('dwg_semantic.sync.sync_slab_contract', 'validate_slab_rows')})
