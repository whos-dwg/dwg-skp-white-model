"""Validate and bind the observed local geometry."""
from __future__ import annotations

import math
from copy import deepcopy


QUERY_SCHEMA = 'dwg-skp-local-query-v1'

READ_SCHEMA = 'dwg-skp-local-read-v1'

MARGIN_MM = .02


def _bounds(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 4 or
            any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value) or
            value[2] <= value[0] or value[3] <= value[1]):
        raise ValueError('局部讀取缺少有效的世界座標 XY 範圍。')
    return list(value)


def validate_local_snapshot(snapshot, query=None):
    proof = snapshot.get('local_read')
    if not isinstance(proof, dict) or proof.get('schema') != READ_SCHEMA:
        raise ValueError('橋接器未提供完整局部讀取證明；不能靜默改用全模型快照。')
    actual_query = proof.get('query')
    if (not isinstance(actual_query, dict) or actual_query.get('schema') != QUERY_SCHEMA or
            not isinstance(actual_query.get('include_selected'), bool) or
            any(not isinstance(actual_query.get(k), list) or
                any(not isinstance(v, str) or not v for v in actual_query[k])
                for k in ('source_identifiers', 'target_entity_ids')) or
            actual_query.get('wall_layer') is not None and not isinstance(actual_query['wall_layer'], str)):
        raise ValueError('局部讀取缺少完整查詢契約。')
    if query is not None and actual_query != query:
        raise ValueError('局部讀取查詢與回傳證明不一致。')
    bounds = _bounds(proof.get('bounds_xy_mm'))
    if actual_query.get('bounds_xy_mm') is not None:
        requested = _bounds(actual_query['bounds_xy_mm'])
        if not (bounds[0] <= requested[0]+MARGIN_MM and bounds[1] <= requested[1]+MARGIN_MM and
                bounds[2] >= requested[2]-MARGIN_MM and bounds[3] >= requested[3]-MARGIN_MM):
            raise ValueError('局部讀取證明未涵蓋原始查詢範圍。')
    digest = proof.get('inventory_sha256')
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('局部讀取缺少模型清單簽章。')
    for key, rows in [('entity_ids', snapshot.get('entities', [])),
                      ('protected_entity_ids', snapshot.get('protected_entities', []))]:
        ids = [r['entity_id'] for r in rows]
        if not isinstance(proof.get(key), list) or len(set(ids)) != len(ids) or sorted(proof[key]) != sorted(ids):
            raise ValueError('局部讀取構件清單不完整。')
    return proof


def bind_local_read(plan, snapshot):
    """Bind the server scope to canonical bytes and forbid out-of-scope writes."""
    if 'local_read' not in snapshot:
        return plan
    proof = validate_local_snapshot(snapshot)
    bounds = proof['bounds_xy_mm']
    if any(t['entity_id'] not in proof['entity_ids'] for t in plan['targets']):
        raise ValueError('修正目標超出局部讀取範圍。')
    for row in plan['create']:
        for point in row['mesh']['vertices']:
            if not (bounds[0]-MARGIN_MM <= point[0] <= bounds[2]+MARGIN_MM and
                    bounds[1]-MARGIN_MM <= point[1] <= bounds[3]+MARGIN_MM):
                raise ValueError('新構件超出已驗證的局部讀取範圍；需擴大查詢並重新規劃。')
    plan['model']['local_read'] = deepcopy(proof)
    return plan
