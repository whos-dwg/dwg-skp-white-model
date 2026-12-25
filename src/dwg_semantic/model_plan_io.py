"""Compatibility import for dwg_semantic.model_plan_io."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.model_plan_io", {'WorkflowError': ('dwg_semantic.core.issues', 'WorkflowError'),
 'copy_model_evidence': ('dwg_semantic.core.workflow_io', 'copy_model_evidence'),
 'evidence_hashes': ('dwg_semantic.core.workflow_io', 'evidence_hashes'),
 'evidence_ref': ('dwg_semantic.core.workflow_io', 'evidence_ref'),
 'restore_model_evidence': ('dwg_semantic.core.workflow_io', 'restore_model_evidence')})
