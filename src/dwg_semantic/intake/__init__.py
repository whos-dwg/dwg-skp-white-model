"""Compatibility import for dwg_semantic.intake."""
from .._compat import redirect

redirect(__name__, "dwg_semantic.intake.intake", {'_find_autocad': ('dwg_semantic.intake.cad_environment', '_find_autocad'),
 '_run': ('dwg_semantic.intake.cad_environment', '_run'),
 '_path_key': ('dwg_semantic.intake.cad_environment', '_path_key'),
 'os': ('dwg_semantic.intake.cad_environment', 'os')}, package=True)
