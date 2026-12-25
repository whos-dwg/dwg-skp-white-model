"""Source-bound defaults for fixed-standard stairs."""
from __future__ import annotations


def _fixed_stair_source_defaults(document, classification, decisions):
    """Known 2D stair marks remain evidence, not unsupported stair 3D bodies.

    Only unresolved source classifications are filled. An explicit conflicting
    material choice remains visible for review; walls and door thresholds are
    never swept into the stair-mark reference disposition.
    """
    from dwg_semantic.geometry.fixed_rules import active
    if not active(decisions):
        return
    from dwg_semantic.recognition.source_entities import entity_key, model_entities
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    automatic=classification.get('automatic_plan',{}).get('slab_openings',{})
    ids={identity for row in automatic.get('staircase_openings',[])
         for identity in row.get('stair_mark_source_entity_ids',[])}
    ids.update(identity for row in automatic.get('stair_boundary_review_requests',[])
               for identity in row.get('source_entity_ids',[]))
    for entity in model_entities(document):
        identity=entity_key(entity)
        if identity not in ids:
            continue
        layer=_raw_layer(entity,decisions.get('source_tag_policy','effective'))
        config={**(decisions.get('layer_mapping',{}).get(layer)or{}),
                **(decisions.get('object_overrides',{}).get(identity)or{})}
        if config.get('category') is None:
            decisions.setdefault('object_overrides',{}).setdefault(identity,{}).update(
                category='reference',reason='fixed_standard_source_bound_2d_stair_marks_retained_for_whole_enclosure_opening')
