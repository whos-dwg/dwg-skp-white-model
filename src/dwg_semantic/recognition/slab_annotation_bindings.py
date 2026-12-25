"""Identify source-bound slab annotations."""
from __future__ import annotations

import copy
import math


def bind_structural_height_zones(document, config):
    """Prepare only explicitly source/datum/system/region-bound RC soffits.

    Candidate preparation is not an approval. The normal confirmed_scope,
    current review digest and user approval still gate native output.
    """
    from dwg_semantic.recognition.slabs import prepare_slab_review
    review = prepare_slab_review(document, {}, slab_decisions=config, include_automatic_recognition=False)
    audit = review['annotation_binding_audit']
    result = copy.deepcopy(config)
    if not audit['all_pass']:
        return result, audit
    systems = {row['id']: row for row in result.get('systems', [])}
    for region in review['resolved_height_regions']:
        if region.get('token_kind') == 'elevation':
            systems[region['applies_to_system_id']][region['target_field']] = region['value_z_mm']
            continue
        if region['target_surface'] != 'structural_bottom':
            continue
        system = systems[region['applies_to_system_id']]
        thickness = system.get('default_thickness_mm')
        if thickness is None and system.get('thickness_policy', result.get('thickness_policy', 'default_200')) == 'default_200':
            thickness = 200.0
        if isinstance(thickness, bool) or not isinstance(thickness, (int,float)) or not math.isfinite(thickness) or thickness <= 0:
            audit['issues'].append({'code':'aff_bound_zone_requires_valid_nominal_thickness','binding_id':region['id']})
            continue
        system.setdefault('zones', []).append({'id':'aff-height:'+region['id'], 'method':'explicit_bottom',
            'bottom_z_mm':region['bottom_z_mm'], 'thickness_mm':thickness,
            'footprint':copy.deepcopy(region['footprint']), 'source_entity_ids':region['source_entity_ids'],
            'annotation_source_ids': [key for key in region['source_entity_ids']
                                      if key in {note['entity_id']for note in review['annotations']}],
            'evidence':{'method':'typed_aff_finished_floor_and_functional_region_binding','binding':region}})
    audit['all_pass'] = not audit['issues']
    audit['resolved_height_regions'] = review['resolved_height_regions']
    return result, audit
