"""Compatibility import for dwg_semantic.workflow_observation."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.core.workflow_observation", {'diagnose_job': ('dwg_semantic.geometry.job_diagnostics', 'diagnose_job'),
 'issue_records': ('dwg_semantic.core.issues', 'issue_records'),
 'issue_summary': ('dwg_semantic.core.issues', 'issue_summary')})
