"""Run the existing sync planners and apply with a fresh native observation."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.live_plan_contract import unwrap_live_repair_plan
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.geometry.openings.selection_openings import _selection_errors
from dwg_semantic.intake.cad_environment import _path_key
from dwg_semantic.intake.cad_model import capture_model
from dwg_semantic.intake.cad_selection import capture_selection
from dwg_semantic.native.sketchup_live import resolve_live_session
from dwg_semantic.sync.live_workflow import live_model_plan_job, live_repair_apply_job, live_repair_plan_job
from dwg_semantic.sync.route_preflight import capture_cad_context, preflight


def _summarize(plan, *, path, whole, upgraded, report):
    targets, created = plan["targets"], plan["create"]
    before = {row["group_id"] for row in targets}
    after = {row["group_id"] for row in created}
    previous = {row["entity_id"]: row for row in
                plan["model"].get("snapshot_context", {}).get("entities", [])}
    affected = [*created, *(previous.get(row["entity_id"], row) for row in targets)]
    layers = set()
    for row in affected:
        provenance = row.get("provenance") or {}
        layers.update(provenance.get("source_layers") or
                      [provenance.get("source_layer") or row.get("tag")])
    categories = {row.get("category") for row in affected}
    clauses = [
        f"模式 {'整模' if whole else '局部'}",
        f"新增 {len(after - before)}、修改 {len(before & after)}、刪除 {len(before - after)}",
        f"圖層 {', '.join(sorted(layers - {None, ''})) or '無'}",
        f"類別 {', '.join(sorted(categories - {None, ''})) or '無'}",
        f"Ctrl+S 升級整模 {'是' if upgraded else '否'}",
        f"推進存檔基準 {'是' if plan['source'].get('saved_source_advance') else '否'}",
    ]
    report("｜".join(clauses))
    report(f"計畫 {path}")


def _selection_snapshot(selection_json, document, output, count):
    selection = (_read(selection_json) if selection_json is not None else
                 capture_selection(document["intake"]["source_path"], output))
    _selection_errors(selection, document)
    if selection["selection_count"] != count:
        raise WorkflowError("CAD Pickfirst 數量已改變，請重跑 sync。")
    return selection


def single_step_sync(job, *, mode, action, port, selection_json, cad_model_json, dry_run,
                     stale_refresh_seconds, approve, report, height_mm=None, base_z_mm=None,
                     category=None, tag=None, opening_type="opening", source_entity_ids=(),
                     target_entity_ids=(), live_cad_geometry=False, auto_match_position=False):
    if not math.isfinite(stale_refresh_seconds) or stale_refresh_seconds <= 0:
        raise WorkflowError("--stale-refresh-seconds 必須是有限正數。")
    if selection_json is not None and cad_model_json is not None:
        raise WorkflowError("請提供與同步模式相符的一份 CAD 快照覆寫。")
    job = Path(job).resolve()
    document = _read(job / "document.json")
    source_path = document["intake"]["source_path"]
    session = resolve_live_session(job=job, port=port)
    port = session["port"]
    evidence = {}
    task = "repair-missing" if action == "add_missing" else "geometry-sync"
    route = preflight(job, task=task, scope="auto", port=port, skp_context=session["context"],
                      height_mm=height_mm, base_z_mm=base_z_mm, source_entity_ids=source_entity_ids,
                      _observations=evidence)
    if not route["plan_allowed"]:
        return route
    count = evidence["cad_context"].get("selection_count")
    if type(count) is not int or count < 0:
        raise WorkflowError("目前 CAD 未回傳有效的 Pickfirst 數量，請重新讀取。")
    saved = route.get("saved_source_pending") is True
    whole = saved or mode == "model" or (count == 0 and action != "remove_wrong")
    if ("model" if whole else "selection") not in route["supported_scopes"]:
        raise WorkflowError("目前 SketchUp 橋接器缺少所選模式的同步能力。")
    if whole and (action != "replace_from_cad" or opening_type != "opening" or target_entity_ids
                  or source_entity_ids or live_cad_geometry or auto_match_position
                  or any(value is not None for value in (height_mm, base_z_mm, category, tag))):
        raise WorkflowError("整模同步需要 replace_from_cad 與原核定構件設定，請移除局部動作及覆寫。")
    if not whole and cad_model_json is not None:
        raise WorkflowError("局部同步需要 Pickfirst 選取快照，請用 --selection-json。")
    if whole and selection_json is not None and (saved or mode == "model"):
        raise WorkflowError("此整模路徑請用 --cad-model-json 覆寫完整 CAD 快照。")
    if action == "remove_wrong" and selection_json is not None:
        raise WorkflowError("remove_wrong 以 SketchUp 所選葉件或 --target-entity-id 定位。")

    runs = job / ".sync-runs"
    runs.mkdir(exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    plan_path = runs / f"{timestamp}-plan.json"
    receipt_path = runs / f"{timestamp}-receipt.json"
    with TemporaryDirectory(prefix=".cad-", dir=runs) as temporary:
        scratch = Path(temporary)
        if whole:
            model_path = cad_model_json
            if model_path is None:
                model_path = scratch / "planning-model.json"
                capture_model(document, model_path, allow_pickfirst=saved or mode == "model")
            planned = live_model_plan_job(job, plan_path, selection_path=selection_json, cad_model_path=model_path,
                                          port=port, use_native_selection_count=True,
                                          explicit_whole_scope=mode == "model",
                                          mode="model" if mode == "model" else "auto")
        else:
            selection_path = None
            route_inputs = None
            if action != "remove_wrong":
                selection_path = selection_json or scratch / "planning-selection.json"
                selection = _selection_snapshot(selection_json, document, selection_path, count)
                route_inputs = {"cad_context": capture_cad_context(
                    source_path, [row["handle"] for row in selection["objects"]])}
            planned = live_repair_plan_job(job, plan_path, action=action, selection_path=selection_path,
                port=port, height_mm=height_mm, base_z_mm=base_z_mm, category=category, tag=tag,
                opening_type=opening_type, target_entity_ids=list(target_entity_ids),
                live_cad_geometry=live_cad_geometry, auto_match_position=auto_match_position,
                require_current_selection=True, partial_snapshot=True, route_inputs=route_inputs,
                route_task=task, repair_source_ids=list(source_entity_ids))
        if planned["status"] not in {"ready_to_apply", "up_to_date"}:
            return planned
        plan = unwrap_live_repair_plan(_read(plan_path))
        model = plan["model"]
        if (plan["plan_sha256"] != planned["plan_sha256"] or model["guid"] != session["model_guid"]
                or _path_key(model["path"]) != _path_key(session["model_path"])
                or model.get("root_payload_sha256") != session["root_payload_sha256"]):
            raise WorkflowError("SketchUp 視窗或計畫在規劃期間已變更，請重跑 sync。")
        _summarize(plan, path=plan_path, whole=whole, upgraded=saved and mode != "model", report=report)
        result = {"plan": str(plan_path), "plan_sha256": plan["plan_sha256"], "port": port,
                  "snapshot_mode": planned["snapshot_mode"]}
        if dry_run or not approve():
            return {**result, "status": "dry_run" if dry_run else "cancelled", "model_modified": False}

        # The apply contract requires a later observation even for immediate
        # confirmation. Keep the reviewed bytes and use the new read as proof.
        source = plan["source"]
        observation = source.get("sync_model") or source.get("sync_selection", {}).get("selection_snapshot")
        if observation:
            stamp = datetime.fromisoformat(observation["observed_at_utc"].replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - stamp).total_seconds() > stale_refresh_seconds:
                report("確認已超過快照更新門檻，正在重抓 CAD 並核對原計畫。")
        current_selection = current_model = None
        if whole:
            current_model = scratch / "current-model.json"
            capture_model(document, current_model,
                          allow_pickfirst=bool(source.get("saved_source_advance")) or mode == "model")
        elif action != "remove_wrong":
            current_selection = scratch / "current-selection.json"
            current = _selection_snapshot(None, document, current_selection, count)
            previous_units = observation.get("context", {}).get("insertion_units_code")
            if previous_units is not None and previous_units != current.get("context", {}).get("insertion_units_code"):
                raise WorkflowError("CAD 單位在規劃後已改變，請重跑 sync。")
        receipt = live_repair_apply_job(plan_path, confirmation_sha256=plan["plan_sha256"],
            receipt_path=receipt_path, port=port, current_selection_path=current_selection,
            current_cad_model_path=current_model)
        return {**result, **receipt, "receipt": str(receipt_path) if receipt_path.is_file() else None}
