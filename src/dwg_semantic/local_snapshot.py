"""Compatibility import for dwg_semantic.local_snapshot."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.local_snapshot", {'MARGIN_MM': ('dwg_semantic.sync.local_read_contract', 'MARGIN_MM'),
 'READ_SCHEMA': ('dwg_semantic.sync.local_read_contract', 'READ_SCHEMA'),
 'bind_local_read': ('dwg_semantic.sync.local_read_contract', 'bind_local_read'),
 'validate_local_snapshot': ('dwg_semantic.sync.local_read_contract', 'validate_local_snapshot')})
