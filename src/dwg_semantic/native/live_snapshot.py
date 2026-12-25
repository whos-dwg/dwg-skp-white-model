"""Validate and read SketchUp geometry snapshots."""
from __future__ import annotations

import json
import math
import re
from copy import deepcopy

from shapely.geometry import Polygon
from shapely.ops import orient, unary_union

from dwg_semantic.core.live_plan_contract import LiveRepairError
from dwg_semantic.geometry.geometry_support import (
    area_tolerance,
    positive_material,
    volume_tolerance,
)
from dwg_semantic.native.live_coordinates import (
    SUPPORTED_CATEGORIES,
    _number,
    _payload_polygon,
    _polygon_payload,
    _xy,
)


SNAPSHOT_SCHEMA = "dwg-skp-live-snapshot-v1"


def active_source_sha256(root: dict) -> str:
    value = root.get('active_source_sha256')
    if value is None:
        value = (root.get('source_manifest') or {}).get('source_sha256')
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise LiveRepairError('SKP 根缺少有效的 DWG 雜湊基準；請重讀目前模型。')
    return value


def _validate_snapshot(snapshot: dict) -> None:
    if not isinstance(snapshot, dict) or snapshot.get("schema") != SNAPSHOT_SCHEMA:
        raise LiveRepairError("需要 DWG 即時修正橋接器產生的 SketchUp 快照。")
    if snapshot.get("status") != "ready":
        raise LiveRepairError("目前 SketchUp 模型不是可修正狀態。")
    model = snapshot.get("model") or {}
    if not model.get("guid") or not model.get("path"):
        raise LiveRepairError("目前 SketchUp 模型尚未儲存或缺少穩定 GUID。")
    if not snapshot.get("root") or not isinstance(snapshot.get("entities"), list):
        raise LiveRepairError("目前模型沒有可辨識的 DWG white-model 根節點。")
    transform = snapshot["root"].get("world_transform") or {}
    origin = transform.get("origin_mm", [0, 0, 0])
    axes = [transform.get(name) for name in ("xaxis", "yaxis", "zaxis")]
    identity = ([round(_number(value, "根節點位移"), 6) for value in origin] == [0, 0, 0] and
                all(isinstance(axis, (list, tuple)) and len(axis) == 3 and
                    all(math.isclose(_number(value, "根節點軸向"), float(i == j),
                                     rel_tol=0.0, abs_tol=1e-9)
                        for j, value in enumerate(axis))
                    for i, axis in enumerate(axes)))
    if not identity:
        raise LiveRepairError("DWG model 根群組已被移動、旋轉或縮放；目前版本不猜測 CAD 與模型座標對應。")


def _provenance(entity: dict) -> dict:
    value = entity.get("provenance") or {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = {}
    return value if isinstance(value, dict) else {}


def _actual_footprint(entity: dict) -> Polygon:
    if "bottom_triangles_mm" in entity:
        # Native face loops may contain zero-area backtracking seams. Use the
        # actual bottom-face tessellation, not a buffer, snapped contour or
        # stale construction footprint. World volume is checked below.
        triangles = entity["bottom_triangles_mm"]
        if not isinstance(triangles, list) or not triangles:
            raise LiveRepairError("目前實體沒有可驗證的底面三角網。")
        faces = []
        for points in triangles:
            if not isinstance(points, list) or len(points) != 3:
                raise LiveRepairError("目前實體的底面三角網資料不完整。")
            face = Polygon([_xy(point) for point in points])
            # Numerical residue along a tessellation seam carries no material.
            if face.area <= 1e-12:
                continue
            if not face.is_valid:
                raise LiveRepairError("目前實體的底面三角網包含退化三角形。")
            faces.append(face)
        if not faces:
            raise LiveRepairError("目前實體的底面三角網沒有材料面積。")
        polygon = unary_union(faces)
        if not isinstance(polygon, Polygon) or not positive_material(polygon):
            raise LiveRepairError("目前實體的實際底面不是單一閉合材料區。")
        if abs(sum(face.area for face in faces)-polygon.area) > area_tolerance(polygon,relative=1e-8):
            raise LiveRepairError("目前實體的實際底面三角網重疊。")
        polygon = orient(polygon, sign=1.0)
    else:
        polygon = _payload_polygon(entity.get("footprint"))
    return polygon


def _group_from_entity(entity: dict) -> dict:
    provenance = deepcopy(_provenance(entity))
    polygon = _actual_footprint(entity)
    if entity.get("manifold") is not True or entity.get("volume_mm3") is None:
        raise LiveRepairError("目前白模葉件不是可驗證的封閉擠出實體。")
    expected = polygon.area * _number(entity.get("height_mm"), "SketchUp 實體高度", positive=True)
    actual = _number(entity["volume_mm3"], "SketchUp 實體材積", positive=True)
    if abs(actual - expected) > volume_tolerance(expected,polygon.area):
        raise LiveRepairError("目前實體不再符合精確稜柱輪廓，不能沿用過期 footprint。")
    group = {
        **provenance,
        "id": str(entity.get("group_id") or provenance.get("id") or ""),
        "name": str(entity.get("name") or provenance.get("name") or "live group"),
        "category": str(entity.get("category") or provenance.get("category") or ""),
        "tag": str(entity.get("tag") or provenance.get("tag") or "Untagged"),
        "source_layer": str(provenance.get("source_layer") or entity.get("tag") or "0"),
        "source_layers": list(provenance.get("source_layers") or [provenance.get("source_layer") or entity.get("tag") or "0"]),
        "source_entity_ids": list(provenance.get("source_entity_ids") or []),
        "source_handles": list(provenance.get("source_handles") or []),
        "outer": _polygon_payload(polygon)["outer"],
        "holes": _polygon_payload(polygon)["holes"],
        "base_z_mm": _number(entity.get("base_z_mm"), "SketchUp 實體基底"),
        "height_mm": _number(entity.get("height_mm"), "SketchUp 實體高度", positive=True),
        "mode": "solid_extrusion",
        "area_mm2": polygon.area,
        "volume_mm3": polygon.area * _number(entity.get("height_mm"), "SketchUp 實體高度", positive=True),
    }
    if not group["id"] or not group["category"]:
        raise LiveRepairError("SketchUp 實體缺少白模 ID 或構件類別。")
    return group


def _live_payload(snapshot: dict) -> tuple[dict, dict[str, dict]]:
    groups, by_id = [], {}
    for entity in snapshot.get("entities", []):
        from dwg_semantic.geometry.component_assembly import saved_parent
        try:saved_parent(entity,snapshot)
        except (TypeError,ValueError)as error:raise LiveRepairError(str(error))from error
        group = _group_from_entity(entity)
        if group["id"] in by_id:
            raise LiveRepairError(f"目前 SketchUp 模型含重複白模 ID：{group['id']}")
        groups.append(group)
        by_id[group["id"]] = entity
    payload = {
        "schema": "dwg-skp-model-v2", "units": "mm", "groups": groups,
        "references": [], "excluded": [], "blockers": [], "warnings": [],
        "tag_mapping": [], "opening_audit": [],
    }
    return payload, by_id


def _identifiers(entity: dict) -> set[str]:
    provenance = _provenance(entity)
    return {
        str(entity.get("group_id") or ""),
        *[str(value) for value in provenance.get("host_lineage_ids", [])],
        *[str(value) for value in provenance.get("source_entity_ids", [])],
        *[str(value) for value in provenance.get("source_handles", [])],
    } - {""}


def _target_row(entity: dict) -> dict:
    if entity.get("category") not in SUPPORTED_CATEGORIES:
        raise LiveRepairError("即時修正不支援此目標類別。")
    if entity.get("locked"):
        raise LiveRepairError(f"SketchUp 目標 {entity.get('entity_id')} 已鎖定。")
    return {
        "entity_id": entity["entity_id"],
        "group_id": entity["group_id"],
        "parent_entity_id": entity["parent_entity_id"],
        "signature": entity["signature"],
        "name": entity.get("name"),
        "category": entity.get("category"),
        "tag": entity.get("tag"),
    }
