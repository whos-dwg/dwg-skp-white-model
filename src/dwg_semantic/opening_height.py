"""Compatibility import for dwg_semantic.opening_height."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.opening_height", {
    "_MISSING": ("dwg_semantic.geometry.openings.opening_height", "_MISSING"),
    "_differences": ("dwg_semantic.geometry.openings.opening_height", "_differences"),
    "capture_recipe": ("dwg_semantic.geometry.openings.opening_height", "capture_recipe"),
    "qualifies": ("dwg_semantic.geometry.openings.opening_height", "qualifies"),
})
