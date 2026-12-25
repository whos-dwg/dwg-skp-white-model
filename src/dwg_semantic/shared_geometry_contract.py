"""Compatibility import for dwg_semantic.shared_geometry_contract."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.sync.shared_geometry_contract", {'_current_local_document': ('dwg_semantic.sync.local_cad_document', '_current_local_document'),
 '_initial_scope_dependencies': ('dwg_semantic.recognition.current_recognition',
                                 '_initial_scope_dependencies'),
 'attach_closed_profile_contracts': ('dwg_semantic.recognition.closed_profile_evidence',
                                     'attach_closed_profile_contracts'),
 'bind_closed_profile_vertical': ('dwg_semantic.recognition.closed_profile_evidence',
                                  'bind_closed_profile_vertical'),
 'build_local_contract_plan': ('dwg_semantic.sync.local_contract_plan', 'build_local_contract_plan'),
 'local_scope_guard': ('dwg_semantic.sync.local_cad_document', 'local_scope_guard')})
