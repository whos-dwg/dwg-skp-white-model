"""Validate source-bound opening sill partitions."""
from __future__ import annotations


def is_source_bound_opening_sill(group, opening_records):
    """A wall below a real window stops at the window bottom, not the roof.

    Match actual geometry and the approved opening identity/height, never the
    group's name or a caller's self-declared short-wall role.
    """
    from dwg_semantic.recognition.plan_geometry import shape_of
    if group.get('opening_part_role') not in (None,'sill') or not group.get('opening_ids'):
        return False
    top=group.get('base_z_mm',0)+group.get('height_mm',0)
    for opening in opening_records:
        if (opening.get('id') not in group['opening_ids'] or not opening.get('clearance_footprint')
                or not isinstance(opening.get('base_z_mm'),(int,float))
                or abs(top-opening['base_z_mm'])>.01):
            continue
        if shape_of(group).difference(shape_of(opening['clearance_footprint'])).area<=.001:
            return True
    return False


def is_supported_opening_partition(group, groups, opening_records):
    """An actual adjacent derived prism owns the material above this slice.

    A role/provenance flag alone is insufficient. The complete footprint must
    meet same-material source-bound opening material at its current top. The
    upper slice remains subject to the ordinary underside requirement.
    """
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.geometry.geometry_support import area_tolerance
    from shapely.ops import unary_union
    known = {o.get('id') for o in opening_records if o.get('clearance_footprint')}
    ids = set(group.get('opening_ids', []))
    if (group.get('opening_part_role') not in ('sill', 'lintel') or not ids or not ids <= known
            or not (group.get('opening_air_clip') or group.get('opening_material_union'))):
        return False
    top = group['base_z_mm'] + group['height_mm']
    fields = ('category', 'tag', 'material', 'source_id', 'source_layer', 'component_assembly', 'source_material_family_id')
    sources = set(group.get('source_entity_ids', [])) - set(group.get('reference_source_entity_ids', []))
    above = [g for g in groups if g['id'] != group['id'] and g.get('mode') == 'solid_extrusion'
             and g.get('opening_part_role') in ('sill', 'lintel')
             and set(g.get('opening_ids', [])) & ids and set(g.get('opening_ids', [])) <= known
             and all(g.get(k) == group.get(k) for k in fields)
             and sources & (set(g.get('source_entity_ids', [])) - set(g.get('reference_source_entity_ids', [])))
             and abs(g['base_z_mm'] - top) <= 1e-6 and g['height_mm'] > 0]
    if not above:
        return False
    polygon = shape_of(group)
    return polygon.difference(unary_union([shape_of(g) for g in above])).area <= area_tolerance(
        polygon, absolute=1e-6, relative=0)
