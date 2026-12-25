"""Construct and validate proposed replacement geometry."""
from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

from shapely.geometry import MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import orient, triangulate, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.live_plan_contract import LiveRepairError
from dwg_semantic.core.primitives import json_sha256 as _digest
from dwg_semantic.geometry.geometry_support import area_tolerance, positive_material
from dwg_semantic.native.live_coordinates import (
    SUPPORTED_CATEGORIES,
    _number,
    _parts,
    _payload_polygon,
    _polygon_payload,
)
from dwg_semantic.native.live_snapshot import _actual_footprint, _provenance


HEIGHT_TOLERANCE_MM = 0.01


def _mesh(polygon: Polygon, bottom: float, height: float) -> dict:
    """Create a welded manifold prism mesh in model/world millimeters."""
    polygon = orient(polygon, sign=1.0)
    micro = polygon.area <= .1
    if micro and polygon.minimum_clearance < 1e-6:
        raise LiveRepairError('實材小於目前同步座標精度可保持的範圍；保留來源並停止，不能捨棄或改形。')
    top = bottom + height
    triangles = [triangle for triangle in triangulate(polygon)
                 if triangle.area > 0 and polygon.covers(triangle)]
    covered = unary_union(triangles) if triangles else Polygon()
    if abs(covered.area - polygon.area) > area_tolerance(polygon,relative=1e-8):
        # Unconstrained Delaunay can straddle a nearly-collinear cavity edge.
        # Constrain the triangulation to the exact ring, without buffering or
        # dropping positive-area source triangles to make a failed cap pass.
        try:
            from shapely import constrained_delaunay_triangles
            triangles=[t for t in constrained_delaunay_triangles(polygon).geoms if t.area>0]
        except (ImportError,AttributeError) as error:
            raise LiveRepairError("輪廓需要可用的約束三角化支援。") from error
        covered=unary_union(triangles) if triangles else Polygon()
        if covered.symmetric_difference(polygon).area>area_tolerance(polygon,relative=1e-8):
            raise LiveRepairError("輪廓無法可靠三角化為 SketchUp 實體。")
    vertices: list[list[float]] = []
    lookup: dict[tuple[float, float, float], int] = {}

    def vertex(x: float, y: float, z: float) -> int:
        key = tuple(float(v) if micro else round(float(v),6) for v in (x,y,z))
        if key not in lookup:
            lookup[key] = len(vertices)
            vertices.append([*key])
        return lookup[key]

    faces: list[list[int]] = []
    for triangle in triangles:
        ring = list(orient(triangle, sign=1.0).exterior.coords)[:-1]
        faces.append([vertex(x, y, bottom) for x, y in reversed(ring)])
        faces.append([vertex(x, y, top) for x, y in ring])
    for ring in [polygon.exterior, *polygon.interiors]:
        points = list(ring.coords)[:-1]
        for first, second in zip(points, points[1:] + points[:1]):
            x0, y0 = first
            x1, y1 = second
            faces.append([
                vertex(x0, y0, bottom), vertex(x1, y1, bottom),
                vertex(x1, y1, top), vertex(x0, y0, top),
            ])
    # Ordinary meshes retain the existing six-decimal lattice. Micro-bodies
    # retain native world doubles: rounding their origin is not source repair.
    cap = unary_union([Polygon([vertices[i][:2] for i in face]) for face in faces
                       if len(face)==3 and all(vertices[i][2]==(bottom if micro else round(bottom,6)) for i in face)])
    if (not positive_material(cap) or
            cap.symmetric_difference(polygon).area > area_tolerance(polygon,relative=1e-8)):
        raise LiveRepairError('實材小於目前同步座標精度可保持的範圍；保留來源並停止，不能捨棄或改形。')
    return {
        "coordinate_space": "model_mm",
        "vertices": vertices,
        "faces": faces,
        "expected_volume_mm3": polygon.area * height,
        "minimum_clearance_mm": polygon.minimum_clearance,
    }


def require_native_conditioning(snapshot, create):
    if snapshot.get('native_mesh_conditioning_version')=='1.0':return
    for row in create:
        mesh=row['mesh'];vertices=mesh['vertices']
        lengths=[math.dist(vertices[a],vertices[face[(i+1)%len(face)]])
                 for face in mesh['faces']for i,a in enumerate(face)]
        hints=[mesh.get('minimum_clearance_mm',1.),*[v for v in lengths if v>0]]
        if min(hints)<.0254:
            raise LiveRepairError('目前橋接未宣告微材局部建構能力；請載入配對新版橋接後重讀，不能嘗試可能丟失材面的套用。')


def _container(snapshot: dict, category: str) -> str:
    matches = [item for item in snapshot.get("containers", []) if item.get("name") == category]
    if len(matches) != 1:
        raise LiveRepairError(f"目前模型找不到唯一的 {category} 分類容器。")
    return str(matches[0]["entity_id"])


def _create_row(group: dict, template: dict | None, parent_entity_id: str) -> dict:
    polygon = Polygon(group["outer"], group.get("holes", []))
    if not positive_material(polygon):
        raise LiveRepairError(f"修正結果 {group.get('id')} 沒有有效輪廓。")
    category = str(group.get("category") or "")
    if category not in SUPPORTED_CATEGORIES:
        raise LiveRepairError(f"即時幾何修正尚未支援類別：{category}")
    bottom = _number(group.get("base_z_mm"), "修正基底")
    height = _number(group.get("height_mm"), "修正高度", positive=True)
    footprint = _polygon_payload(polygon)
    provenance = deepcopy(group)
    # A sliced right jamb may have the opposite ring winding. The row and its
    # saved provenance must bind the same normalized exact geometry, not two
    # equivalent-but-differently-ordered rings (or the old unsliced host).
    provenance.update(outer=deepcopy(footprint["outer"]), holes=deepcopy(footprint["holes"]),
                      base_z_mm=bottom, height_mm=height)
    if "footprint" in provenance:
        provenance["footprint"] = deepcopy(footprint)
    return {
        "group_id": str(group["id"]),
        "name": str(group.get("name") or group["id"]),
        "category": category,
        "tag": str(group.get("tag") or group.get("source_layer") or "Untagged"),
        "material": (template or {}).get("material") if template else "DWG white model",
        "parent_entity_id": parent_entity_id,
        "footprint": footprint,
        "base_z_mm": bottom,
        "height_mm": height,
        "mesh": _mesh(polygon, bottom, height),
        "provenance": provenance,
    }


def _overlap_blockers(create: list[dict], snapshot: dict, ignored_targets: set[str]) -> list[dict]:
    from dwg_semantic.native.live_snapshot import _actual_footprint

    if not create:
        return []
    from dwg_semantic.geometry.mesh_union import section_from_triangles

    blockers = []
    new_shapes = [_payload_polygon(row["footprint"]) for row in create]
    new_tree = STRtree(new_shapes)
    for index, (row, first_shape) in enumerate(zip(create, new_shapes)):
        for other_index in sorted(new_tree.query(first_shape)):
            if other_index <= index:
                continue
            other, second_shape = create[other_index], new_shapes[other_index]
            depth = min(row["base_z_mm"] + row["height_mm"], other["base_z_mm"] + other["height_mm"]) - max(row["base_z_mm"], other["base_z_mm"])
            if depth > HEIGHT_TOLERANCE_MM and first_shape.intersection(second_shape).area > area_tolerance(first_shape,second_shape):
                blockers.append({"code": "live_repair_new_solids_overlap", "group_ids": [row["group_id"], other["group_id"]]})

    lowest = min(row["base_z_mm"] for row in create)
    highest = max(row["base_z_mm"] + row["height_mm"] for row in create)
    remaining = []
    for entity in snapshot.get("entities", []):
        if entity.get("entity_id") in ignored_targets:
            continue
        lo = _number(entity.get("base_z_mm"), "既有構件基底")
        hi = lo + _number(entity.get("height_mm"), "既有構件高度", positive=True)
        if min(highest, hi) - max(lowest, lo) > HEIGHT_TOLERANCE_MM:
            remaining.append((entity, lo, hi, _actual_footprint(entity)))
    existing_tree = STRtree([footprint for _, _, _, footprint in remaining])

    section_precision = 1e-5
    protected_rows, envelopes = [], []
    for protected in snapshot.get("protected_entities", []):
        triangles = protected.get("triangles_mm")
        if protected.get("manifold") is not True or not triangles:
            raise LiveRepairError("受保護構件缺少實際封閉材料證據，不能檢查修正碰撞。")
        xs, ys, zs = zip(*(point[:3] for triangle in triangles for point in triangle))
        # Section coordinates are rounded on the native readback precision grid.
        envelopes.append(box(min(xs) - section_precision, min(ys) - section_precision,
                             max(xs) + section_precision, max(ys) + section_precision))
        protected_rows.append((protected, triangles, {float(z) for z in zs}, {}))
    protected_tree = STRtree(envelopes)

    for row, polygon in zip(create, new_shapes):
        lo, hi = row["base_z_mm"], row["base_z_mm"] + row["height_mm"]
        for index in sorted(existing_tree.query(polygon)):
            entity, other_lo, other_hi, actual_shape = remaining[index]
            z_overlap = min(hi, other_hi) - max(lo, other_lo)
            if z_overlap <= HEIGHT_TOLERANCE_MM:
                continue
            area = polygon.intersection(actual_shape).area
            if area > area_tolerance(polygon,actual_shape):
                blockers.append({
                    "code": "live_repair_positive_solid_overlap",
                    "new_group_id": row["group_id"],
                    "existing_entity_id": entity.get("entity_id"),
                    "existing_group_id": entity.get("group_id"),
                    "overlap_area_mm2": area,
                    "overlap_height_mm": z_overlap,
                })
        for index in sorted(protected_tree.query(polygon)):
            protected, triangles, levels, sections = protected_rows[index]
            events = sorted(levels | {lo, hi})
            for bottom, top in zip(events, events[1:]):
                if bottom < lo-.00001 or top > hi+.00001 or top-bottom <= HEIGHT_TOLERANCE_MM:
                    continue
                z = (bottom+top)/2
                if z not in sections:
                    sections[z] = section_from_triangles(triangles, z, precision=section_precision)
                material = sections[z]
                area = polygon.intersection(material).area
                if area > area_tolerance(polygon,material):
                    blockers.append({"code":"live_repair_protected_material_overlap","new_group_id":row["group_id"],
                        "protected_entity_id":protected["entity_id"],"overlap_area_mm2":area,"z_interval_mm":[bottom,top]})
    return blockers


def _fixed_live_standard(snapshot: dict) -> dict | None:
    """A saved standard is an invariant, not a fresh caller height preference."""
    from dwg_semantic.geometry.fixed_rules import FIXED
    root = snapshot.get("root") or {}
    marker, audit = root.get("modeling_standard"), root.get("fixed_standard_audit")
    if marker is None and audit is None:
        return None  # Historical native deliveries remain unchanged.
    if (marker != FIXED or not isinstance(audit, dict) or audit.get("standard") != FIXED
            or audit.get("all_pass") is not True or audit.get("issues")):
        raise LiveRepairError("目前模型的固定白模規範／稽核缺失或不一致；不能降級為舊版修正。")
    return deepcopy(FIXED)


def _fixed_roof_regions(snapshot: dict) -> list[tuple[float, BaseGeometry, list[str]]]:
    """Lowest horizontal cap regions from actual read-back roof surfaces only."""
    levels: dict[float, list[Polygon]] = {}
    identities: dict[float, set[str]] = {}
    for entity in snapshot.get("protected_entities", []):
        provenance = _provenance(entity)
        role = provenance.get("slab_role") or provenance.get("semantic_role")
        if entity.get("category", provenance.get("category")) != "slab" or not (
                role == "overhead_slab" or provenance.get("host_slab_role") == "overhead_slab"):
            continue
        triangles = entity.get("triangles_mm")
        if entity.get("manifold") is not True or not isinstance(triangles, list) or not triangles:
            raise LiveRepairError("上方樓板缺少實際封閉 mesh，不能以保存的板域代替當地板底。")
        for triangle in triangles:
            if not isinstance(triangle, list) or len(triangle) != 3:
                raise LiveRepairError("上方樓板實際 mesh 不是完整三角網。")
            points = [[_number(v, "板底 mesh 座標") for v in point] for point in triangle]
            if any(len(point) != 3 for point in points):
                raise LiveRepairError("上方樓板 mesh 缺少 XYZ。")
            zs = [point[2] for point in points]
            if max(zs) - min(zs) > 1e-6:
                continue
            polygon = Polygon([point[:2] for point in points])
            if not positive_material(polygon):
                continue
            cap = round(sum(zs) / 3, 6)
            levels.setdefault(cap, []).append(polygon)
            identities.setdefault(cap, set()).add(str(entity["entity_id"]))
    claimed = Polygon()
    regions = []
    for cap, shapes in sorted(levels.items()):
        region = unary_union(shapes).difference(claimed)
        if region.area > 0:
            regions.append((cap, region, sorted(identities[cap])))
        claimed = unary_union([claimed, unary_union(shapes)])
    return regions


def _fit_fixed_live_create(create: list[dict], snapshot: dict, standard: dict,
                           action: str, document: dict) -> list[dict]:
    if action not in {"add_missing", "replace_from_cad"}:
        return create  # Cutting preserves the explicitly requested opening clearance.
    from dwg_semantic.geometry.modeling_standard import fire_body_source_ids
    fire_ids = fire_body_source_ids(document)
    fire_ids.update((snapshot["root"].get("fixed_standard_audit") or {}).get("fire_body_source_entity_ids", []))
    regions = _fixed_roof_regions(snapshot)
    result = []
    for row in create:
        group = deepcopy(row["provenance"])
        replaced = group.get("live_repair_replaced_group_ids", [])
        actual_targets = [entity for entity in snapshot.get("entities", []) if entity.get("group_id") in replaced]
        sill_targets = [entity for entity in actual_targets if _provenance(entity).get("opening_part_role") == "sill"]
        claims_sill = group.get("opening_part_role") == "sill"
        trusted_sill = (action == "replace_from_cad" and len(replaced) == 1 and len(actual_targets) == 1
                        and len(sill_targets) == 1 and claims_sill
                        and sill_targets[0].get("category") == row["category"]
                        and bool(_provenance(sill_targets[0]).get("opening_ids"))
                        and group.get("opening_ids") == _provenance(sill_targets[0]).get("opening_ids"))
        if claims_sill or sill_targets:
            if not trusted_sill:
                raise LiveRepairError("只有唯一已開洞且明示 sill 的實際洞下段可保留窗台頂；不能以自稱 sill 繞過板底規範。")
            if set(group.get("source_entity_ids", [])) & fire_ids:
                raise LiveRepairError("固定規範不建立防火門／捲簾 3D 本體；洞下段角色不授權建立其本體。")
            target = sill_targets[0]
            base = _number(target.get("base_z_mm"), "實際洞下段基底")
            height = _number(target.get("height_mm"), "實際洞下段高度", positive=True)
            if abs(row["base_z_mm"]-base) > HEIGHT_TOLERANCE_MM:
                raise LiveRepairError("保留已開洞下段時不得改變其實際基底。")
            group.update(base_z_mm=base, height_mm=height, area_mm2=_payload_polygon(row["footprint"]).area,
                         volume_mm3=_payload_polygon(row["footprint"]).area*height)
            group["fixed_live_height_audit"] = {
                "standard_version": standard["version"], "basis": "preserved_actual_source_bound_sill_top",
                "cap_z_mm": base+height, "preserved_base_z_mm": base,
                "original_group_id": target["group_id"], "opening_ids": deepcopy(group["opening_ids"]),
            }
            # The sill is existing host material below an already-established
            # opening. Extending it to the roof would refill that clear space.
            result.append(_create_row(group, row, row["parent_entity_id"]))
            continue
        original_lintels = [entity for entity in snapshot.get("entities", [])
                            if entity.get("group_id") in replaced
                            and _provenance(entity).get("semantic_role") == "door_lintel"
                            and entity.get("category") == row["category"]]
        trusted_lintel = (action == "replace_from_cad" and len(replaced) == 1 and len(original_lintels) == 1
                          and group.get("semantic_role") == "door_lintel")
        if set(group.get("source_entity_ids", [])) & fire_ids and not trusted_lintel:
            raise LiveRepairError("固定規範不建立防火門／捲簾 3D 本體；其來源仍可用 cut_opening 留洞。")
        from dwg_semantic.geometry.vertical_extent import bounded_extent
        try:
            extent=bounded_extent(group)
            previous=[bounded_extent({**_provenance(t),'base_z_mm':t['base_z_mm'],
                       'height_mm':t['height_mm'],'category':t['category']})for t in actual_targets]
        except (KeyError,TypeError,ValueError)as error:
            raise LiveRepairError('有界配件高度與實際來源／構件不符：'+str(error))from error
        if extent is not None or any(value is not None for value in previous):
            if (action!='replace_from_cad' or not previous or extent is None
                    or any(value!=extent for value in previous)):
                raise LiveRepairError('有界配件只能保留實讀既有來源的相同高度意圖；新增、刪除或變更高度需重新審查。')
            result.append(row)
            continue
        subrole = str(group.get("semantic_subrole", "")).lower()
        if row["category"] == "curtain_accessory" and subrole.startswith(("railing", "欄杆", "栏杆")):
            result.append(row)
            continue
        shape = _payload_polygon(row["footprint"])
        remaining = shape
        pieces = []
        for cap, domain, roof_ids in regions:
            material = remaining.intersection(domain)
            if material.area <= 0:
                continue
            if cap <= row["base_z_mm"] + HEIGHT_TOLERANCE_MM:
                raise LiveRepairError("實際上方板底不高於構件基底，不能生成零高／負高實體。")
            pieces.extend((part, cap, roof_ids) for part in _parts(material))
            remaining = remaining.difference(domain)
        if remaining.area > area_tolerance(_payload_polygon(row['footprint'])) or not pieces:
            raise LiveRepairError("固定規範要求收到當地上方板底；此修正範圍缺實際板底覆蓋或位於板孔內，不能沿用任意高度。")
        for index, (part, cap, roof_ids) in enumerate(pieces):
            fitted = deepcopy(group)
            fitted.update(outer=_polygon_payload(part)["outer"], holes=_polygon_payload(part)["holes"],
                          base_z_mm=row["base_z_mm"], height_mm=cap-row["base_z_mm"],
                          area_mm2=part.area, volume_mm3=part.area*(cap-row["base_z_mm"]))
            if len(pieces) != 1:
                fitted["id"] = row["group_id"] + "/fixed-roof:" + _digest([cap, _polygon_payload(part)])[:16]
                fitted["name"] = row["name"] + f" roof segment {index+1}"
            fitted["fixed_live_height_audit"] = {
                "standard_version": standard["version"], "basis": "actual_protected_roof_horizontal_mesh_lowest_cap",
                "cap_z_mm": cap, "roof_entity_ids": roof_ids,
                "original_plan_height_mm": row["height_mm"], "preserved_base_z_mm": row["base_z_mm"],
                "original_group_id": row["group_id"],
            }
            result.append(_create_row(fitted, row, row["parent_entity_id"]))
    return result
