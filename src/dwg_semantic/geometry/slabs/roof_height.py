"""Resolve construction height before composing slab cuts."""
from __future__ import annotations

import copy

from dwg_semantic.geometry.fixed_rules import CATEGORIES, active


def roof_height_seed(document, decisions, *, slab_groups=None):
    """Derive a temporary vertical envelope from actual roofs, never a default Z.

    Every final top is subsequently fit/verified at the actual local underside.
    The temporary maximum is source-derived preparation, not a confirmed height.
    """
    result = copy.deepcopy(decisions)
    if not active(decisions) or not decisions.get('slabs', {}).get('enabled'):
        return result
    from dwg_semantic.geometry.slabs.slab_modeling import prepare_slabs
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    roofs = [row for row in expand_groups(prepare_slabs(document, decisions['slabs'])['groups'] if slab_groups is None else slab_groups)
             if row.get('slab_role') == 'overhead_slab' or row.get('host_slab_role') == 'overhead_slab']
    if not roofs:
        return result
    cap = max(row['base_z_mm'] for row in roofs)
    for mapping in (result.get('layer_mapping', {}), result.get('object_overrides', {})):
        for config in mapping.values():
            if config.get('category') in CATEGORIES and config.get('height_mm') is None:
                base = config.get('base_z_mm', 0)
                if isinstance(base, (int, float)) and cap > base:
                    config['height_mm'] = cap-base
                    config['height_basis'] = 'temporary_actual_roof_envelope_before_required_local_underside_fit'
    return result
