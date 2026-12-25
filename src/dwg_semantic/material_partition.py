"""Compatibility import for dwg_semantic.material_partition."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.material_partition", {'verified_source_coverage': ('dwg_semantic.geometry.partition_coverage', 'verified_source_coverage')})
