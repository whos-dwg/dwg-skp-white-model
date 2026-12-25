"""Validate slab support for source-bound roof decisions."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.core.workflow_observation import measured


def check_roof_inputs(document, classification, decisions, *, required=False):
    """Only expand RC when exact bottom references need actual generated cells.

    This is required geometry, not a metadata-only claim. It precedes building
    assembly/replay and never conditions building materials or probes the SDK.
    """
    rows = decisions.get('wall_under_roof', {}).get('height_projection_regions', [])
    if not rows and not (required or decisions.get('modeling_standard')):
        return None, None
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    from dwg_semantic.geometry.data_contract import check_inputs
    config = {**deepcopy(decisions.get('slabs', {})), 'source_tag_policy': decisions.get('source_tag_policy', 'effective')}
    slabs = measured('roof_reference_slab_regions', prepare_slabs, document, config)
    checked = check_inputs(document, decisions, classification, payload=slabs)
    for issue in slabs.get('blockers', []):
        checked['issues'].append({'code': issue.get('code', 'slab_region_preflight_failed'),
            'field': 'decisions.slabs', 'state': 'error', 'blocks': 'model', 'detail': issue})
    from dwg_semantic.geometry.data_contract import _result
    checked = {**checked, **_result(checked['issues'], 'model')}
    checked['required_geometry_scope'] = 'current slab regions only; no building assembly/replay/conditioning or SDK'
    if checked['issues']:
        checked['status'] = 'blocked'
    return checked, {'document_digest': digest(document), 'config': config, 'payload': slabs}
