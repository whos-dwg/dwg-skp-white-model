"""Plan bounded, undoable repairs for the active SketchUp white model.

The planner is deliberately separate from the SketchUp write bridge.  It
relates an explicit AutoCAD Pickfirst selection to the source-bound groups in
the active model snapshot, computes complete replacement prisms, and emits a
hash-bound plan.  The bridge may apply only that plan after rechecking model,
target, parent, and geometry signatures.
"""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from typing import Any

from shapely.geometry import LineString, MultiPolygon, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import orient, polygonize, triangulate, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.live_plan_contract import LiveRepairError, PLAN_SCHEMA, seal_live_repair_plan
from dwg_semantic.core.primitives import json_sha256 as _digest
from dwg_semantic.geometry.geometry import apply_selection_opening_patches
from dwg_semantic.geometry.openings.selection_openings import (
    SelectionOpeningError,
    propose_selection_openings,
)
from dwg_semantic.native.live_coordinates import (
    SUPPORTED_CATEGORIES,
    _number,
    _parts,
    _polygon_payload,
)
from dwg_semantic.native.live_snapshot import (
    _group_from_entity,
    _identifiers,
    _live_payload,
    _provenance,
    _target_row,
    _validate_snapshot,
)
from dwg_semantic.sync.live_mesh import (
    _container,
    _create_row,
    _fit_fixed_live_create,
    _overlap_blockers,
    require_native_conditioning,
)
from dwg_semantic.sync.selection_regions import _selection_regions


SUPPORTED_ACTIONS = {"cut_opening", "add_missing", "replace_from_cad", "remove_wrong"}
AREA_TOLERANCE_MM2 = 0.1


def _common_template(targets: list[dict], *, category: str | None, tag: str | None,
                     base_z_mm: float | None, height_mm: float | None) -> dict:
    groups = [_group_from_entity(entity) for entity in targets]
    categories = {group["category"] for group in groups}
    tags = {group["tag"] for group in groups}
    bases = {group["base_z_mm"] for group in groups}
    heights = {group["height_mm"] for group in groups}
    chosen_category = category or (next(iter(categories)) if len(categories) == 1 else None)
    chosen_tag = tag or (next(iter(tags)) if len(tags) == 1 else None)
    chosen_base = base_z_mm if base_z_mm is not None else (next(iter(bases)) if len(bases) == 1 else None)
    chosen_height = height_mm if height_mm is not None else (next(iter(heights)) if len(heights) == 1 else None)
    if chosen_category not in SUPPORTED_CATEGORIES or not chosen_tag or chosen_base is None or chosen_height is None:
        raise LiveRepairError("多個 SketchUp 目標的類別、Tag、基底或高度不一致；請明確指定。")
    template = deepcopy(groups[0])
    template.update(category=chosen_category, tag=chosen_tag, source_layer=chosen_tag,
                    base_z_mm=_number(chosen_base, "修正基底"),
                    height_mm=_number(chosen_height, "修正高度", positive=True))
    return template


def _require_partition_replay(rows):
    from dwg_semantic.geometry.material_partition import preserves_owner_sources
    for row in rows:
        if preserves_owner_sources(_provenance(row)):
            raise LiveRepairError('獨立來源覆蓋的分割材料需要完整來源綁定重審；不能局部替換而遺失交集相依。')


def _require_partition_targets(snapshot,targets):
    ids={target['entity_id']for target in targets}
    _require_partition_replay([row for row in snapshot.get('entities',[])if row.get('entity_id')in ids])


def build_live_repair_plan(document: dict, selection: dict | None, snapshot: dict, *,
                           action: str, height_mm: float | None = None,
                           base_z_mm: float | None = None, category: str | None = None,
                           tag: str | None = None, opening_type: str = "opening",
                           target_entity_ids: list[str] | None = None,
                           live_cad_geometry: bool = False, auto_match_position: bool = False,
                           wall_system_scope: dict | None = None, geometry_context:dict|None=None) -> dict:
    """Create a hash-bound plan for one active-model repair operation."""
    from dwg_semantic.sync.live_mesh import _fixed_live_standard
    from dwg_semantic.sync.local_contract_plan import build_local_contract_plan
    try:common_plan=build_local_contract_plan(document,selection,snapshot,action=action,
                context=geometry_context,target_entity_ids=target_entity_ids)
    except (KeyError,TypeError,ValueError)as error:raise LiveRepairError('共用平面契約局部同步停止：'+str(error))from error
    if common_plan is not None and common_plan.get('native_material_family_contract'):
        from dwg_semantic.sync.local_read_contract import bind_local_read
        require_native_conditioning(snapshot,common_plan['create'])
        return seal_live_repair_plan(bind_local_read(common_plan,snapshot))
    if action!='remove_wrong':
        cad_ids={str(obj.get(k,''))for obj in (selection or {}).get('objects',[])for k in ('handle','entity_id','source_entity_id')}-{''}
        _require_partition_replay([row for row in snapshot.get('entities',[])
            if (_identifiers(row)|{key
                for p in _provenance(row).get('partition_source_coverage',[])
                for field in ('source_entity_ids','source_handles')for key in p.get(field,[])})&cad_ids])
    if common_plan is not None:
        _require_partition_targets(snapshot,common_plan['targets'])
        from dwg_semantic.sync.local_read_contract import bind_local_read
        require_native_conditioning(snapshot,common_plan['create'])
        return seal_live_repair_plan(bind_local_read(common_plan,snapshot))
    if wall_system_scope is not None:
        if action!='replace_from_cad' or not live_cad_geometry or any(v is not None for v in (height_mm,base_z_mm,category,tag)) or target_entity_ids:
            raise LiveRepairError('牆系範圍只用於依實際來源定位、保留既有分類與洞口的 CAD 輪廓替換。')
        from dwg_semantic.sync.local_read_contract import bind_local_read
        scoped = build_wall_system_plan(document, selection, snapshot, wall_system_scope)
        _require_partition_targets(snapshot,scoped['targets'])
        require_native_conditioning(snapshot,scoped['create'])
        return seal_live_repair_plan(bind_local_read(scoped, snapshot))
    _validate_snapshot(snapshot)
    fixed_standard = _fixed_live_standard(snapshot)
    from dwg_semantic.intake.cad_environment import _path_key
    intake = document.get("intake") or {}
    manifest = snapshot["root"].get("source_manifest") or {}
    if (not intake.get("source_sha256") or manifest.get("source_sha256") != intake["source_sha256"]
            or _path_key(manifest.get("source_path")) != _path_key(intake.get("source_path"))
            or manifest.get("dependencies", []) != intake.get("dependencies", [])):
        raise LiveRepairError("目前 SketchUp 白模與本次 DWG／外部參照來源不一致。")
    if action not in SUPPORTED_ACTIONS:
        raise LiveRepairError("不支援的即時修正動作。")
    if action != "remove_wrong" and selection is None:
        raise LiveRepairError("此修正動作需要 AutoCAD Pickfirst 選取快照。")
    payload, by_group_id = _live_payload(snapshot)
    entities = list(snapshot["entities"])
    entity_by_id = {str(entity["entity_id"]): entity for entity in entities}
    explicit_ids = [str(value) for value in (target_entity_ids or [])]
    selected_ids = [str(value) for value in snapshot.get("selection_entity_ids", [])]
    targets: list[dict] = []
    create: list[dict] = []
    source_trace: list[dict] = []
    live_revision = None
    position_audit = None
    if live_cad_geometry and action != 'replace_from_cad':
        raise LiveRepairError('CAD 改後輪廓目前只用於 replace_from_cad。')
    if auto_match_position and action != 'replace_from_cad':
        raise LiveRepairError('自動定位目前只用於替換牆體。')
    def source_tag(layer):
        choices = [row["tag"] for row in snapshot["root"].get("tag_mapping", []) or []
                   if row.get("source_layer") == layer and
                   (not row.get("source_id") or _path_key(row["source_id"]) == _path_key(intake.get("source_path")))]
        if len(set(choices)) > 1:
            raise LiveRepairError("來源圖層有多個 Tag 對照，不能任選。")
        if choices:
            if tag and tag != choices[0]:
                raise LiveRepairError("指定 Tag 與既有來源圖層對照不一致。")
            return choices[0]
        if layer.casefold() in {"untagged", "layer0", "0"} and tag is None:
            raise LiveRepairError("來源保留層名需明確可逆 Tag 對照。")
        return tag or layer

    if action == "cut_opening":
        try:
            proposal = propose_selection_openings(
                document, payload, selection, height_mm=height_mm,
                base_z_mm=0 if base_z_mm is None else base_z_mm,
                opening_type=opening_type,
            )
        except SelectionOpeningError as error:
            raise LiveRepairError(str(error)) from error
        if proposal["blockers"]:
            raise LiveRepairError("CAD 選取無法唯一對應開口宿主：" +
                                  json.dumps(proposal["blockers"], ensure_ascii=False))
        decisions = {
            "source_sha256": (document.get("intake") or {}).get("source_sha256"),
            "opening_patches": proposal["patches"],
        }
        updated = apply_selection_opening_patches(payload, decisions)
        if updated.get("blockers"):
            raise LiveRepairError("開口修正會留下衝突實體：" +
                                  json.dumps(updated["blockers"], ensure_ascii=False))
        original_ids = {group["id"] for group in payload["groups"]}
        final_ids = {group["id"] for group in updated["groups"]}
        removed_ids = original_ids - final_ids
        target_entities = [by_group_id[identity] for identity in sorted(removed_ids)]
        if not target_entities:
            raise LiveRepairError("開口方案沒有命中目前 SketchUp 模型中的牆體。")
        parent_ids = {entity["parent_entity_id"] for entity in target_entities}
        if len(parent_ids) != 1:
            raise LiveRepairError("開口跨越不同 SketchUp 分類容器；不能在單一 Undo 中猜測重組。")
        parent_id = next(iter(parent_ids))
        for group in updated["groups"]:
            if group["id"] in original_ids:
                continue
            lineage = set(group.get("host_lineage_ids", []))
            templates = [entity for entity in target_entities if entity["group_id"] in lineage]
            template = templates[0] if templates else target_entities[0]
            create.append(_create_row(group, template, parent_id))
        targets = [_target_row(entity) for entity in target_entities]
        source_trace = proposal["items"]

    elif action in {"add_missing", "replace_from_cad"}:
        if live_cad_geometry:
            from dwg_semantic.sync.live_cad_geometry import live_regions
            regions = live_regions(document,selection)
            live_revision = deepcopy(regions[0]['live_cad_revision'])
        else:
            regions = _selection_regions(document, selection, tag_policy=snapshot['root'].get('source_tag_policy','effective'))
        source_trace = [{key: value for key, value in row.items() if key != "polygon"} for row in regions]
        source_ids = {value for row in regions for value in row["source_entity_ids"]}
        source_handles = {value for row in regions for value in row["source_handles"]}
        auto_targets = [entity for entity in entities if _identifiers(entity) & (source_ids | source_handles)]
        if explicit_ids:
            missing = [identity for identity in explicit_ids if identity not in entity_by_id]
            if missing:
                raise LiveRepairError("指定的 SketchUp 目標不存在：" + ", ".join(missing))
            target_entities = [entity_by_id[identity] for identity in explicit_ids]
        elif action == 'replace_from_cad' and auto_match_position:
            from dwg_semantic.sync.live_cad_geometry import match_wall_by_position
            target_entities,position_audit = match_wall_by_position(regions,entities)
        elif action == "replace_from_cad" and selected_ids:
            target_entities = [entity_by_id[identity] for identity in selected_ids if identity in entity_by_id]
        else:
            target_entities = auto_targets

        if action == "add_missing":
            if target_entities or auto_targets:
                raise LiveRepairError("CAD 選取已對應到目前模型實體；不能以『漏建』重複新增。")
            if category not in SUPPORTED_CATEGORIES:
                raise LiveRepairError("補漏建需要明確指定支援的白模構件類別。")
            if height_mm is None and (fixed_standard is None or category == "curtain_accessory"):
                raise LiveRepairError("補漏建需要明確高度。")
            bottom = 0 if base_z_mm is None else _number(base_z_mm, "修正基底")
            height = _number(height_mm if height_mm is not None else 1, "修正高度", positive=True)
            parent_id = _container(snapshot, category)
            for index, row in enumerate(regions):
                identity = "cadsel-live:" + _digest([
                    (document.get("intake") or {}).get("source_sha256"),
                    row["selection_handle"], row["part_index"], row["source_layer"],
                    row["source_entity_ids"], _polygon_payload(row["polygon"]), action,
                ])[:20]
                polygon = row["polygon"]
                group = {
                    "id": identity, "name": f"CAD selection {row['selection_handle']} missing {category}",
                    "category": category, "tag": source_tag(row["source_layer"]),
                    "source_layer": row["source_layer"],
                    "source_layers": row["source_layers"],
                    "source_entity_ids": row["source_entity_ids"],
                    "source_handles": row["source_handles"],
                    "outer": _polygon_payload(polygon)["outer"],
                    "holes": _polygon_payload(polygon)["holes"],
                    "base_z_mm": bottom, "height_mm": height,
                    "mode": "solid_extrusion", "area_mm2": polygon.area,
                    "volume_mm3": polygon.area * height,
                    "evidence": ["user_selected_autocad_pickfirst_object", "active_model_missing_component_repair"],
                }
                create.append(_create_row(group, None, parent_id))
        else:
            if not target_entities:
                raise LiveRepairError("找不到要由 CAD 正確輪廓替換的 SketchUp 實體；請在 SketchUp 選取錯誤構件。")
            if live_revision is not None:
                if len(target_entities)!=1:
                    raise LiveRepairError('即時 CAD 輪廓變更一次只替換一個已定位牆體。')
                proof=_provenance(target_entities[0])
                if (proof.get('opening_ids') or proof.get('opening_part_role')
                        or proof.get('semantic_role') in ('lintel', 'door_lintel')):
                    raise LiveRepairError('目標屬於門窗分段；不能用單一新輪廓填回洞口，需先確認完整開口修訂範圍。')
            parent_ids = {entity["parent_entity_id"] for entity in target_entities}
            if len(parent_ids) != 1:
                raise LiveRepairError("替換目標位於不同 SketchUp 分類容器。")
            template = _common_template(target_entities, category=category, tag=tag,
                                        base_z_mm=base_z_mm, height_mm=height_mm)
            combined = unary_union([row["polygon"] for row in regions])
            parts = _parts(combined)
            source_entity_ids = sorted({value for row in regions for value in row["source_entity_ids"]})
            source_handles_all = sorted({value for row in regions for value in row["source_handles"]})
            for index, polygon in enumerate(parts):
                identity = (template["id"] if len(parts) == 1 and len(target_entities) == 1 else
                            "live-replace:" + _digest([sorted(entity["group_id"] for entity in target_entities),
                                                       source_handles_all, index])[:20])
                group = {
                    **template,
                    "id": identity,
                    "name": template.get("name") or identity,
                    "source_entity_ids": source_entity_ids,
                    "source_handles": source_handles_all,
                    "outer": _polygon_payload(polygon)["outer"],
                    "holes": _polygon_payload(polygon)["holes"],
                    "area_mm2": polygon.area,
                    "volume_mm3": polygon.area * template["height_mm"],
                    "live_repair_replaced_group_ids": sorted(entity["group_id"] for entity in target_entities),
                    "evidence": [*template.get("evidence", []), "user_selected_cad_replacement_contour"],
                }
                if live_revision is not None:
                    group['cad_live_revision']=deepcopy(live_revision)
                    group['replaced_source_binding']={key:deepcopy(template.get(key))for key in
                        ('source_entity_ids','source_handles','source_layer','source_layers','outer','holes','cad_live_revision')}
                    group['source_layers']=sorted(set(template.get('source_layers',[])+[live_revision['source_layer']]))
                    group['source_layer_policy']='inherit_matched_target_primary_tag_for_geometry_only_revision'
                    group['position_match_audit']=deepcopy(position_audit)
                create.append(_create_row(group, target_entities[0], next(iter(parent_ids))))
            targets = [_target_row(entity) for entity in target_entities]

    else:  # remove_wrong
        chosen = explicit_ids or selected_ids
        if not chosen:
            raise LiveRepairError("刪除錯建需要先在 SketchUp 選取白模構件。")
        missing = [identity for identity in chosen if identity not in entity_by_id]
        if missing:
            raise LiveRepairError("選取包含非白模葉群組或不存在的目標：" + ", ".join(missing))
        targets = [_target_row(entity_by_id[identity]) for identity in chosen]

    if fixed_standard is not None:
        create = _fit_fixed_live_create(create, snapshot, fixed_standard, action, document)
    ignored = {target["entity_id"] for target in targets}
    blockers = _overlap_blockers(create, snapshot, ignored)
    if blockers:
        raise LiveRepairError("即時修正會與其他既有實體正體積重疊：" +
                              json.dumps(blockers, ensure_ascii=False))
    if not targets and not create:
        raise LiveRepairError("修正方案沒有任何變更。")
    if action!='remove_wrong':
        _require_partition_targets(snapshot,targets)
    plan = {
        "schema": PLAN_SCHEMA,
        "status": "ready_to_apply",
        "action": action,
        "modeling_standard": fixed_standard,
        "fixed_standard_audit": deepcopy(snapshot["root"].get("fixed_standard_audit")),
        "model": {
            "guid": snapshot["model"]["guid"],
            "path": snapshot["model"]["path"],
            "root_entity_id": snapshot["root"]["entity_id"],
            "root_payload_sha256": snapshot["root"].get("payload_sha256"),
            "snapshot_context": {"root": deepcopy(snapshot["root"]),
                                 "containers": deepcopy(snapshot.get("containers", [])),
                                 "entities": deepcopy(snapshot["entities"]),
                                 "protected_entities":deepcopy(snapshot.get("protected_entities",[]))},
        },
        "source": {
            "path": (document.get("intake") or {}).get("source_path") if document else None,
            "sha256": (document.get("intake") or {}).get("source_sha256") if document else None,
            "selection_sha256": _digest(selection) if selection else None,
            "manifest": deepcopy(intake),
            "items": source_trace,
        },
        "targets": targets,
        "create": create,
        "write_policy": {
            "active_model_only": True,
            "create_new_skp": False,
            "save_model": False,
            "single_undo_operation": True,
            "verify_before_commit": True,
        },
    }
    if live_revision is not None:
        plan['source']['live_cad_revision']=live_revision
        plan['source']['position_match_audit']=position_audit
    from dwg_semantic.sync.local_read_contract import bind_local_read
    require_native_conditioning(snapshot,create)
    return seal_live_repair_plan(bind_local_read(plan, snapshot))


def build_wall_system_plan(document, selection, snapshot, scope):
    from dwg_semantic.sync.live_wall_system import _build_wall_system_plan

    return _build_wall_system_plan(document, selection, snapshot, scope, plan_repair=build_live_repair_plan)
