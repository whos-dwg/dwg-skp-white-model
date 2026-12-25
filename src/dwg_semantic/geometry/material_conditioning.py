"""Condition approved planar material for native geometry."""
from __future__ import annotations

from dwg_semantic.core.primitives import json_sha256 as fingerprint


def prepare_review_geometry(payload):
    from dwg_semantic.geometry.native_lattice import prepare_material_lattice
    from dwg_semantic.geometry.material_manifold import prepare_manifold_material
    payload.setdefault('blockers', [])
    groups = []
    lattice = list(payload.get('native_lattice_preparation_audit', []))
    manifold = list(payload.get('material_manifold_partition_audit', []))
    for group in payload.get('groups', []):
        from dwg_semantic.core.workflow_observation import record_work
        record_work('material_conditioning', group['id'])
        row = {'groups': [group], 'blockers': []}
        try:
            prepare_material_lattice(row)
            prepare_manifold_material(row)
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            payload['blockers'].append({'code': 'native_geometry_preparation_invalid',
                                        'component_id': group.get('id'), 'detail': str(error)})
            groups.append(group)
            continue
        groups.extend(row['groups'])
        payload['blockers'].extend(row['blockers'])
        lattice.extend(row.get('native_lattice_preparation_audit', []))
        manifold.extend(row.get('material_manifold_partition_audit', []))
    payload.update(groups=groups, native_lattice_preparation_audit=list({fingerprint(r):r for r in lattice}.values()),
                   material_manifold_partition_audit=list({fingerprint(r):r for r in manifold}.values()))
    from dwg_semantic.geometry.material_catalog import refresh_anchors
    refresh_anchors(payload)
    return payload
