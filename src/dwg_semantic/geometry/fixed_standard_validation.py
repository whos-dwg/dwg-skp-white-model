"""Read-only checks for fixed-standard plans at prepared and native boundaries."""
from __future__ import annotations


def before_verified_rc_cuts(payload):
    """Roof/bounded dimensions apply before exact authorized RC subtraction."""
    audit=payload.get('base_component_cut_audit')or{}
    if not audit.get('enabled'):return payload.get('groups',[]),[]
    from dwg_semantic.geometry.slabs.slab_validation import validate_building_cut_payload
    errors=validate_building_cut_payload(payload)
    if errors:return payload.get('groups',[]),errors
    from dwg_semantic.geometry.slabs.slab_contacts import resolve_building_slab_cuts
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from dwg_semantic.core.primitives import json_sha256 as fingerprint
    from dwg_semantic.core.workflow_observation import measured
    config={k:audit[k]for k in ('enabled','operation','target_component_ids','target_categories')}
    slabs=[g for g in payload['groups']if g['category']=='slab']
    rebuilt=measured('global_rc_geometry_validation',resolve_building_slab_cuts,audit['original_groups'],expand_groups(slabs),config,_validation=True)
    actual={g['id']:g for g in payload['groups']}
    if rebuilt['blockers']or any(fingerprint(actual.get(g['id']))!=fingerprint(g)for g in rebuilt['groups'])or fingerprint(rebuilt['audit']['cuts'])!=fingerprint(audit['cuts']):
        return payload['groups'],[{'code':'fixed_standard_rc_subtraction_differs_from_actual_material'}]
    ids={key for row in audit['cuts']for key in row['result_component_ids']}
    return [g for g in payload['groups']if g['id']not in ids]+audit['original_groups'],[]


def validate_fixed_payload(payload):
    import math
    from shapely.errors import GEOSException
    from dwg_semantic.geometry.fixed_rules import FIXED, CATEGORIES
    if 'modeling_standard' not in payload:
        return []  # Historical low-level recipes are not retroactively rewritten.
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from shapely.ops import unary_union
    issues = []
    def block(code, **detail):
        issues.append({'code': code, **detail})
    if payload.get('modeling_standard') != FIXED:
        block('fixed_standard_version_or_settings_invalid')
    audit = payload.get('fixed_standard_audit') or {}
    if audit.get('standard') != FIXED or not audit.get('all_pass') or audit.get('issues'):
        block('fixed_standard_complete_passing_audit_required')
    groups,cut_issues=before_verified_rc_cuts(payload)
    issues.extend(cut_issues)
    slabs = [g for g in groups if g.get('category') == 'slab']
    for slab in slabs:
        if slab.get('mode') != 'boundary_mesh' or slab.get('assembly_mode') != 'whole_uniform_thickness':
            block('fixed_standard_requires_whole_uniform_slab', component_id=slab.get('id'))
    fire_ids = set(audit.get('fire_body_source_entity_ids', []))
    for group in groups:
        ids = set(group.get('source_entity_ids', []))
        if ids and ids <= fire_ids and group.get('semantic_role') != 'door_lintel':
            block('fixed_standard_fire_body_present', component_id=group.get('id'))
    openings=[*payload.get('opening_audit',[]),*payload.get('selection_opening_audit',[])]
    from dwg_semantic.geometry.vertical_extent import fixed_vertical_scope
    verticals,bounded,extent_issues=fixed_vertical_scope(groups,openings)
    issues.extend(extent_issues)
    if bounded!=audit.get('bounded_accessory_extents',[]):
        block('fixed_standard_bounded_accessory_audit_differs_from_actual_groups')
    if not verticals:
        return issues
    fit = payload.get('wall_under_roof_audit') or {}
    if not fit.get('enabled') or not fit.get('all_pass'):
        block('fixed_standard_complete_underside_fit_audit_required')
    roofs = [g for g in expand_groups(slabs) if g.get('slab_role') == 'overhead_slab'
             or g.get('host_slab_role') == 'overhead_slab']
    projections = fit.get('height_projection_regions', [])
    # These inputs do not change while checking the verticals. Reuse only
    # their pure XY geometry within this call, never a validation result.
    # Build lazily to preserve the existing invalid-input/error order.
    roof_shapes = {}
    projection_shapes = {}
    try:
        for group in verticals:
            unclaimed = shape_of(group)
            top = group['base_z_mm'] + group['height_mm']
            if not unclaimed.is_valid or unclaimed.area <= 0 or not math.isfinite(top) or group['height_mm'] <= 0:
                block('fixed_standard_invalid_vertical_geometry_or_height', component_id=group.get('id'))
                continue
            for cap in sorted({r['base_z_mm'] for r in roofs}):
                if cap not in roof_shapes:
                    roof_shapes[cap] = unary_union([shape_of(r) for r in roofs if r['base_z_mm'] == cap])
                area = unclaimed.intersection(roof_shapes[cap])
                if area.area > .001 and abs(top - cap) > .01:
                    block('fixed_standard_actual_top_not_at_local_underside', component_id=group['id'], cap_z_mm=cap)
                unclaimed = unclaimed.difference(area)
            for index, region in enumerate(projections):
                if index not in projection_shapes:
                    projection_shapes[index] = shape_of(region['footprint'])
                area = unclaimed.intersection(projection_shapes[index])
                refs = region.get('roof_component_ids', [])
                valid = bool(refs) and all(any(r['id'] == key and abs(r['base_z_mm'] - region['cap_z_mm']) < .01
                                               for r in roofs) for key in refs)
                if area.area > .001 and (not valid or abs(top - region['cap_z_mm']) > .01):
                    block('fixed_standard_invalid_height_projection', component_id=group['id'])
                unclaimed = unclaimed.difference(area) if valid else unclaimed
            if unclaimed.area > .001:
                block('fixed_standard_underside_coverage_required', component_id=group['id'])
    except (KeyError, TypeError, ValueError, GEOSException) as error:
        block('fixed_standard_invalid_geometry_or_height_evidence', detail=str(error))
    return issues
