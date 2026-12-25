"""Conservative local read queries and coverage proofs for the shared planner.

The bridge recomputes actual bounds/membership and local meshes at apply time.
This module never caches geometry or replaces source/selection freshness.
"""
from __future__ import annotations

import math
from copy import deepcopy

from dwg_semantic.sync.local_read_contract import QUERY_SCHEMA, _bounds


def _construction_regions(document, selection, decisions, classification):
    """Query XY only, replaying explicit job intent on the fresh native LINE."""
    if not decisions:
        return [], set()
    from dwg_semantic.geometry.openings.selection_openings import _selection_errors, _source_entities
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    from dwg_semantic.sync.local_cad_document import _current_local_document
    from dwg_semantic.recognition.source_construction import reconstruct_line_strip
    drawing, _ = _selection_errors(selection, document)
    overrides = decisions.get('object_overrides', {})
    composites = (classification or {}).get('automatic_plan', {}).get('source_composite_materials', [])
    intents = {}
    for obj in selection['objects']:
        for entity in _source_entities(document, drawing, str(obj['handle'])):
            key = entity_key(entity)
            owners = [c for c in composites if key in c.get('source_entity_ids', [])] or [
                {'id': key, 'source_entity_ids': [key]}]
            for owner in owners:
                layer = _raw_layer(entity, decisions.get('source_tag_policy', 'effective'))
                config = {**(decisions.get('layer_mapping', {}).get(layer) or {}),
                          **(overrides.get(key) or {}), **(overrides.get(owner['id']) or {})}
                if config.get('source_construction') is not None:
                    intents[owner['id']] = (owner['source_entity_ids'], config['source_construction'])
    if not intents:
        return [], set()
    required = {key for ids, _ in intents.values() for key in ids}
    current, _ = _current_local_document(document, selection, required)
    regions = []
    for owner, (ids, spec) in intents.items():
        # Z is not part of an XY query. This temporary unit-height proof is
        # discarded; actual native Z cuts remain solely the planner's concern.
        polygon, _ = reconstruct_line_strip(current, ids, spec, 0, 1, decision_id=owner)
        regions.append(polygon)
    return regions, required | set(intents)


def make_local_query(document, selection, *, action, target_entity_ids=None,
                     live_cad_geometry=False, auto_match_position=False, wall_system_scope=None,
                     planar_native_scope=False, construction_decisions=None, classification=None):
    """Reuse the existing CAD geometry readers; do not derive walls from bboxes."""
    from dwg_semantic.geometry.openings.selection_openings import _selection_errors, _source_entities, _selection_polygon
    regions = []
    native_extents=[]
    identifiers = set()
    if action != 'remove_wrong':
        drawing, scale = _selection_errors(selection, document)
        for obj in selection['objects']:
            identifiers.add(str(obj['handle']))
            if not live_cad_geometry:
                for entity in _source_entities(document, drawing, str(obj['handle'])):
                    identifiers.update(str(entity[k]) for k in ('entity_id', 'source_handle', 'handle') if entity.get(k))
        if live_cad_geometry and action == 'replace_from_cad':
            regions, construction_ids = _construction_regions(document, selection, construction_decisions, classification)
            identifiers.update(construction_ids)
        if (planar_native_scope or regions) and live_cad_geometry:
            # Bounds locate actual native neighbours only. The source-bound
            # common constructor still validates every selected leaf and the
            # complete dependency scope before any geometry can be applied.
            for obj in selection['objects']:
                b=obj.get('bounding_box')or{};lo=b.get('minimum');hi=b.get('maximum')
                if (b.get('coordinate_system')!='WCS'or not isinstance(lo,list)or not isinstance(hi,list)
                    or len(lo)!=3 or len(hi)!=3 or any(isinstance(v,bool)or not isinstance(v,(int,float))
                    or not math.isfinite(v)for v in lo+hi)or any(a>z for a,z in zip(lo,hi))):
                    raise ValueError('Common source query requires every actual complete native WCS bound')
                native_extents.append([lo[0]*scale,lo[1]*scale,hi[0]*scale,hi[1]*scale])
                for entity in _source_entities(document,drawing,str(obj['handle'])):
                    identifiers.update(str(entity[k])for k in ('entity_id','source_handle','handle')if entity.get(k))
        elif wall_system_scope is not None:
            from dwg_semantic.sync.live_wall_system import prepare_wall_system
            regions = [prepare_wall_system(document, selection, wall_system_scope)['material']]
        elif live_cad_geometry:
            from dwg_semantic.sync.live_cad_geometry import live_regions
            regions = [r['polygon'] for r in live_regions(document, selection)]
        elif action in {'add_missing', 'replace_from_cad'}:
            from dwg_semantic.sync.selection_regions import _selection_regions
            rows = _selection_regions(document, selection)
            regions = [r['polygon'] for r in rows]
            for row in rows:
                identifiers.update(row['source_entity_ids'])
                identifiers.update(row['source_handles'])
        else:
            for obj in selection['objects']:
                polygon, reason = _selection_polygon(obj, _source_entities(document, drawing, str(obj['handle'])), scale)
                if polygon is None:
                    raise ValueError('局部開口讀取缺少可驗證範圍：' + reason)
                regions.append(polygon)
        if not regions and not native_extents:
            raise ValueError('局部讀取沒有可驗證的 CAD 範圍。')
        extents = [*native_extents, *[r.bounds for r in regions]]
        bounds = _bounds([min(b[0] for b in extents), min(b[1] for b in extents),
                          max(b[2] for b in extents), max(b[3] for b in extents)])
    else:
        bounds = None
    return {
        'schema': QUERY_SCHEMA, 'bounds_xy_mm': bounds,
        'source_identifiers': sorted(identifiers), 'target_entity_ids': sorted(set(target_entity_ids or [])),
        'include_selected': wall_system_scope is None and not target_entity_ids and (
            action == 'remove_wrong' or (action == 'replace_from_cad' and not auto_match_position)),
        'wall_layer': wall_system_scope.get('wall_layer') if wall_system_scope else None,
    }
