"""Compatibility import for dwg_semantic.explicit_opening_binding."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.explicit_opening_binding", {'active_plan_ids': ('dwg_semantic.recognition.plan_geometry', 'active_plan_ids'),
 'bind_native_endcap_throat_recipes': ('dwg_semantic.recognition.opening_binding_proposal',
                                       'bind_native_endcap_throat_recipes')})
