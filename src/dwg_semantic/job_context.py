"""Compatibility import for dwg_semantic.job_context."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.recognition.job_context", {'job_profile_binding': ('dwg_semantic.recognition.source_profiles', 'job_profile_binding'),
 'load_job_rules': ('dwg_semantic.recognition.source_profiles', 'load_job_rules')})
