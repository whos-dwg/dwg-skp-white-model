"""Validate source-bound remainder decisions."""
from __future__ import annotations


def material_sources(document, classification, decisions):
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    from dwg_semantic.recognition.candidate_contract import candidate_records, PHYSICAL
    from dwg_semantic.recognition.candidate_config import candidate_config
    from dwg_semantic.recognition.candidate_contract import MATERIAL_KINDS
    sources = {entity_key(e): e for e in model_entities(document)}
    adopted = set()
    for key, entity in sources.items():
        config = {**decisions.get('layer_mapping', {}).get(_raw_layer(entity, decisions.get('source_tag_policy', 'effective')), {}),
                  **decisions.get('object_overrides', {}).get(key, {})}
        if config.get('category') in PHYSICAL - {'slab', 'opening'}:
            adopted.add(key)
    for row in candidate_records(classification):
        if row.get('kind') in MATERIAL_KINDS and row.get('id') and row.get('footprint') and candidate_config(row, sources, decisions)[0].get('category') in PHYSICAL - {'slab', 'opening'}:
            adopted.update(row.get('source_entity_ids', []))
    return adopted


def remainder_issues(document, classification, decisions):
    """A remainder declaration requires building material, not slab evidence."""
    declarations = decisions.get('source_dispositions', {})
    if not isinstance(declarations, dict):
        return []  # The existing contract owns malformed objects.
    wanted = {k for k, v in declarations.items() if isinstance(v, dict) and v.get('scope') == 'unmodeled_remainder'}
    if not wanted:
        return []
    building = material_sources(document, classification or {}, decisions)
    owners = {}
    for system in decisions.get('slabs', {}).get('systems', []):
        for key in system.get('source_entity_ids', []):
            owners.setdefault(key, []).append({'kind': 'system', 'system_id': system['id']})
    return [{'code': 'source_remainder_requires_material_provenance',
             'field': 'decisions.source_dispositions[' + key + '].scope', 'state': 'error', 'blocks': 'model',
             'source_entity_ids': [key], 'slab_owner_refs': owners[key],
             'next_step': 'source-report --underside; distinguish partial slab boundary evidence from full material provenance; edit-decisions or revise --draft-only'}
            for key in sorted(wanted & owners.keys() - building)]
