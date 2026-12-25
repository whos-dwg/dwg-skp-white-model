"""Compatibility import for dwg_semantic.live_wall_system."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.live_wall_system", {
    "build_wall_system_plan": ("dwg_semantic.sync.live_repair", "build_wall_system_plan"),
})
