"""Compatibility import for dwg_semantic.source_revision."""
from ._compat import redirect

redirect(__name__, "dwg_semantic.modeling.source_revision", {'_physical': ('dwg_semantic.geometry.source_delta', '_physical'),
 '_read': ('dwg_semantic.core.workflow_io', '_read'),
 '_source_freshness': ('dwg_semantic.core.workflow_io', '_source_freshness'),
 '_write': ('dwg_semantic.core.workflow_io', '_write'),
 'delta_and_scope': ('dwg_semantic.geometry.source_identity', 'delta_and_scope'),
 'digest_file': ('dwg_semantic.core.primitives', 'digest_file'),
 'identity_map': ('dwg_semantic.geometry.source_identity', 'identity_map'),
 'rebind_unchanged_slab_metadata': ('dwg_semantic.geometry.slabs.slab_replay',
                                    'rebind_unchanged_slab_metadata'),
 'replace_ids': ('dwg_semantic.geometry.source_identity', 'replace_ids'),
 'revise_source_job': ('dwg_semantic.workflow.pipeline', 'revise_source_job'),
 'source_changes': ('dwg_semantic.geometry.source_delta', 'source_changes'),
 'stage_counts': ('dwg_semantic.core.workflow_observation', 'stage_counts'),
 'work_items': ('dwg_semantic.core.workflow_observation', 'work_items'),
 'workflow_scope': ('dwg_semantic.core.workflow_observation', 'workflow_scope')})
