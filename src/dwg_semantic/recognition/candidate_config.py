"""Resolve explicit settings for a source candidate."""
from __future__ import annotations

import json


def candidate_config(candidate, by_id, decisions):
    """Read the same category/adoption inputs as record(), without geometry or Z."""
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    mapping = decisions.get('layer_mapping', {})
    overrides = decisions.get('object_overrides', {})
    policy = decisions.get('source_tag_policy', 'effective')
    source_ids = [key for key in candidate.get('source_entity_ids', []) if key in by_id]
    layers = sorted({_raw_layer(by_id[key], policy) for key in source_ids})
    local = overrides.get(candidate['id'], {})
    primary = (local.get('primary_source_layer') or
               (candidate.get('source_layer') if candidate.get('source_layer') in layers else None) or
               (layers[0] if len(layers) == 1 else None))
    config = dict(mapping.get(primary) or {})
    choices = [overrides[key] for key in source_ids if isinstance(overrides.get(key), dict)]
    issues = []
    for field in ('category', 'height_mm', 'base_z_mm', 'primary_source_layer', 'footprint_confirmed', 'footprint'):
        values = {json.dumps(choice[field], sort_keys=True) for choice in choices if choice.get(field) is not None}
        if len(values) > 1 and local.get(field) is None:
            issues.append({'code': 'conflicting_composite_source_decisions', 'candidate_id': candidate['id'],
                           'field': field, 'source_entity_ids': source_ids})
    for choice in choices:
        config.update({k: v for k, v in choice.items() if v is not None})
    config.update({k: v for k, v in local.items() if v is not None})
    references = [key for key in source_ids if overrides.get(key, {}).get('category') == 'reference'
                  and str(overrides[key].get('reason') or '').strip()]
    return config, primary, source_ids, layers, references, issues
