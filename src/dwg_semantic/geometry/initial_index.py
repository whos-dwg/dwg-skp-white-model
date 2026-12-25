"""Seed planned source identity without reading native geometry."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256 as digest


def initial_seed(document, payload):
    from dwg_semantic.recognition.source_entities import model_entities
    return {'schema': 'dwg-skp-initial-index-seed-v1',
            'source_sha256': document.get('intake', {}).get('source_sha256'),
            'source_signatures': {e['entity_id']: digest(e) for e in model_entities(document) if e.get('entity_id')},
            'components': [{'group_id': g['id'], 'source_entity_ids': deepcopy(g.get('source_entity_ids', [])),
                            'opening_ids': deepcopy(g.get('opening_ids', [])), 'category': g['category']}
                           for g in payload.get('groups', [])],
            'requires_native_verification': True}
