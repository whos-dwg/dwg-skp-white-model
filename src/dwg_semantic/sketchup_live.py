"""Compatibility import for dwg_semantic.sketchup_live."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.native.sketchup_live", {'apply_live_repair_plan': ('dwg_semantic.sync.bridge_operations', 'apply_live_repair_plan'),
 'inspect_active_white_model': ('dwg_semantic.sync.bridge_operations', 'inspect_active_white_model'),
 'pack_live_repair_plan': ('dwg_semantic.core.live_plan_contract', 'pack_live_repair_plan'),
 'unwrap_live_repair_plan': ('dwg_semantic.core.live_plan_contract', 'unwrap_live_repair_plan')})
