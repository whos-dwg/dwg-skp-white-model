"""Compatibility import for dwg_semantic.fixed_standard_validation."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.geometry.fixed_standard_validation", {'is_source_bound_opening_sill': ('dwg_semantic.geometry.openings.opening_partitions',
                                  'is_source_bound_opening_sill'),
 'is_supported_opening_partition': ('dwg_semantic.geometry.openings.opening_partitions',
                                    'is_supported_opening_partition')})
