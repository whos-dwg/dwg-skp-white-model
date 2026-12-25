"""Compatibility import for dwg_semantic.slab_workflow."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.slab_workflow", {'attach_slab_job': ('dwg_semantic.workflow.pipeline', 'attach_slab_job'),
 'verify_base_snapshot': ('dwg_semantic.modeling.review_binding', 'verify_base_snapshot')})
