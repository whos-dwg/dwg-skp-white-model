"""Verify observations used by sync bridge calls."""
from __future__ import annotations

from typing import Any

from dwg_semantic.core.live_plan_contract import pack_live_repair_plan, unwrap_live_repair_plan
from dwg_semantic.native import sketchup_live
from dwg_semantic.native.sketchup_live import (
    DEFAULT_APPLY_TIMEOUT,
    SketchUpLiveError,
    _request_limit,
    _require_partial_capability,
    _require_whole_capability,
)


def inspect_active_white_model(*, local_query: dict | None = None, whole_model: bool = False, **connection: Any) -> dict:
    health = sketchup_live._require_current_bridge(**connection)
    if whole_model:
        if local_query is not None:raise SketchUpLiveError('局部查詢與整模讀取不可同時指定。')
        _require_whole_capability(health)
        return sketchup_live._call('inspect_white_model_global', {}, **connection)
    if local_query is None:
        return sketchup_live._call("inspect_white_model", {}, **connection)
    _require_partial_capability(health)
    snapshot = sketchup_live._call('inspect_white_model_local', {'query': local_query},
                                   request_limit_bytes=_request_limit(health), **connection)
    from dwg_semantic.sync.local_read_contract import validate_local_snapshot
    validate_local_snapshot(snapshot, local_query)
    return snapshot


def apply_live_repair_plan(plan: dict, *, confirmation_sha256: str,
                           current_selection: dict | None = None, current_cad_model: dict | None = None, **connection: Any) -> dict:
    envelope = pack_live_repair_plan(plan)
    actual = envelope["plan_sha256"]
    if confirmation_sha256 != actual:
        raise SketchUpLiveError("確認雜湊與即時修正計畫不一致。")
    plan = unwrap_live_repair_plan(envelope)
    from dwg_semantic.sync.selection_recheck import validate_current_selection
    validate_current_selection(plan,current_selection)
    from dwg_semantic.intake.cad_model import validate_current_model, model_signature
    validate_current_model(plan,current_cad_model)
    from dwg_semantic.sync.sync_slab_contract import validate_slab_rows
    validate_slab_rows(plan)
    health = sketchup_live._require_current_bridge(**connection)
    advance = plan.get('source', {}).get('saved_source_advance')
    if advance and health.get('saved_source_advance_version') != '1.0':
        raise SketchUpLiveError('橋接器缺少存檔基準推進能力；請更新後重新規劃。')
    if plan.get('decision_resolution') and health.get('decision_context_version') != '1.0':
        raise SketchUpLiveError('橋接器缺少統一決策綁定能力；請更新橋接器後重新規劃。')
    if plan.get('component_index_update') and health.get('component_index_version') != '1.0':
        raise SketchUpLiveError('橋接器缺少驗證後索引回讀能力；請更新橋接器後重新規劃。')
    if plan.get('model', {}).get('local_read') is not None:
        _require_partial_capability(health)
    params = {
        "plan": envelope,
        "confirmation_sha256": confirmation_sha256,
    }
    if plan.get('model',{}).get('global_read') is not None:
        _require_whole_capability(health)
        if plan.get('slab_sync_version')and health.get('slab_sync_version')!='1.0':
            raise SketchUpLiveError('目前橋接器缺少樓板整模同步能力，請更新後再執行。')
        ignore_pickfirst = advance is not None or plan['source']['sync_model'].get('allow_pickfirst') is True
        params['current_cad_model']={'schema':'dwg-cad-model-observation-v1','geometry_signature':model_signature(current_cad_model, ignore_pickfirst=ignore_pickfirst),
            'document':current_cad_model['document'],'observed_at_utc':current_cad_model['observed_at_utc'],'selection_count':current_cad_model['selection_count']}
    return sketchup_live._call('apply_live_repair', params, request_limit_bytes=_request_limit(health),
                               **{'timeout': DEFAULT_APPLY_TIMEOUT, **connection})
