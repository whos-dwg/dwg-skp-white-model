"""Published active-model sync actions shared by both command entry points.

No initial intake/review/build pipeline is imported here. Geometry, binding,
source freshness and transactional readback remain in the existing core.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_io import _read, _source_freshness
from dwg_semantic.core.workflow_observation import measured, workflow_scope


def _live_bridge_source() -> Path:
    module = Path(__file__).resolve()
    candidates = (
        module.parents[3] / "skills/dwg-layered-skp/scripts/sketchup/dwg_live_repair_bridge.rb",
        module.parents[3] / "sketchup/dwg_live_repair_bridge.rb",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise WorkflowError("找不到隨附的 SketchUp 即時修正橋接器。")


@workflow_scope("sync", "local_plan")
def live_repair_plan_job(job: Path | str, output: Path | str, *, action: str,
                         selection_path: Path | str | None = None,
                         height_mm: float | None = None, base_z_mm: float | None = None,
                         category: str | None = None, tag: str | None = None,
                         opening_type: str = "opening",
                         target_entity_ids: list[str] | None = None,
                         live_cad_geometry: bool = False, auto_match_position: bool = False,
                         wall_system_scope_path: Path | str | None = None,
                         require_current_selection: bool = False,
                         partial_snapshot: bool = False,
                         route_inputs: dict | None = None,
                         route_task: str | None = None,
                         repair_source_ids: list[str] | None = None,
                         port: int = 51236) -> dict:
    """Inspect the active model and persist a no-write, hash-bound repair plan."""
    from dwg_semantic.sync.live_repair import build_live_repair_plan
    from dwg_semantic.sync.bridge_operations import inspect_active_white_model

    job, output = Path(job).resolve(), Path(output).resolve()
    if output.exists():
        raise WorkflowError("即時修正計畫檔已存在；拒絕覆寫：" + str(output))
    document_path = job / "document.json"
    if not document_path.is_file():
        raise WorkflowError("工作資料夾缺少 document.json。")
    from dwg_semantic.sync.route_preflight import preflight, require_route_selection, SAVED_SOURCE_REQUIRES_MODEL
    route_inputs = dict(route_inputs or {})
    route = preflight(job, task=route_task or ('repair-missing' if action == 'add_missing' else 'geometry-sync'),
                      scope='selection', source_entity_ids=repair_source_ids or (),
                      port=port, _observations=route_inputs, height_mm=height_mm, base_z_mm=base_z_mm, **route_inputs)
    if not route['plan_allowed']:
        return route
    document = _read(document_path)
    from dwg_semantic.geometry.data_contract import check_inputs, require_ready
    from dwg_semantic.intake.cad_model import read_source_disk
    from dwg_semantic.native.live_snapshot import active_source_sha256
    baseline = active_source_sha256(route_inputs['skp_context']['root'])
    if read_source_disk(document) != baseline:
        raise WorkflowError(SAVED_SOURCE_REQUIRES_MODEL)
    selection = None
    if selection_path is not None:
        selection_path = Path(selection_path).resolve()
        if not selection_path.is_file():
            raise WorkflowError("找不到 AutoCAD 選取快照：" + str(selection_path))
        selection = _read(selection_path)
        if isinstance(selection, dict) and isinstance(selection.get('objects'), list):
            require_ready(check_inputs({'intake': document['intake'], 'entities': selection['objects']}, operation='source'))
    needs_fresh = live_cad_geometry or (require_current_selection and action != 'remove_wrong')
    if needs_fresh:
        from dwg_semantic.intake.cad_selection import require_fresh_selection
        require_fresh_selection(selection or {})
        from dwg_semantic.geometry.openings.selection_openings import _selection_errors
        _selection_errors(selection, document)
        # Native ownership proves top-level placement. BEDIT is not WCS even
        # when ActiveSpace=1 and the definition handle happens to be unique.
        cad_observation = require_route_selection(selection, document, route_inputs['cad_context'], live_geometry=live_cad_geometry)
    if action == 'add_missing':
        _require_adopted_missing(job, document, selection, repair_source_ids, category)
    wall_scope = _read(Path(wall_system_scope_path)) if wall_system_scope_path is not None else None
    query = None
    if partial_snapshot:
        from dwg_semantic.sync.local_snapshot import make_local_query
        from dwg_semantic.sync.local_read_contract import validate_local_snapshot
        query_decisions=_read(job/'decisions.json')if(job/'decisions.json').is_file()else{}
        native_contract=any(isinstance(row,dict)and isinstance(row.get('native_endcap_throat'),dict)
            for row in query_decisions.get('recognition',{}).get('source_network',{}).get('opening_host_alignment_overrides',{}).values())
        query_classification=_read(job/'classification.json')if(job/'classification.json').is_file()else{}
        automatic=query_classification.get('automatic_plan',{})
        native_contract=native_contract or any(r.get('source_planar_contract',{}).get('method')=='native_closed_profiles_v1'
            for r in automatic.get('wall_materials',[])+automatic.get('columns',[]))
        construction_decisions=None
        if action=='replace_from_cad' and live_cad_geometry and any(isinstance(row,dict) and row.get('source_construction') is not None
               for mapping in ('layer_mapping','object_overrides') for row in query_decisions.get(mapping,{}).values()):
            from dwg_semantic.recognition.job_context import load_job_context
            query_context=load_job_context(job,document,include_classification=True)
            if not query_context['approved']:
                raise WorkflowError('來源線帶的局部查詢需要本案已核定構造意圖；請先完成審查。')
            construction_decisions=query_context['decisions'];query_classification=query_context['classification']
        query = make_local_query(document, selection, action=action, target_entity_ids=target_entity_ids,
                                 live_cad_geometry=live_cad_geometry, auto_match_position=auto_match_position,
                                 wall_system_scope=wall_scope,planar_native_scope=native_contract,
                                 construction_decisions=construction_decisions,classification=query_classification)
    snapshot = measured('native_current_read',inspect_active_white_model,port=port, **({'local_query': query} if query is not None else {}))
    if read_source_disk(document) != active_source_sha256(snapshot['root']):
        raise WorkflowError(SAVED_SOURCE_REQUIRES_MODEL)
    if partial_snapshot:
        validate_local_snapshot(snapshot, query)
    if needs_fresh:
        require_fresh_selection(selection)
    from dwg_semantic.sync.sync_decisions import resolve_job_context, public_resolution
    context = measured('decision_context',resolve_job_context,job, document, snapshot)
    if context['status'] != 'aligned':
        return _decision_review_plan(job, output, document, snapshot, context, action)
    plan = measured('local_delta_plan',build_live_repair_plan,
        document, selection, snapshot, action=action,
        height_mm=height_mm, base_z_mm=base_z_mm,
        category=category, tag=tag, opening_type=opening_type,
        target_entity_ids=target_entity_ids,live_cad_geometry=live_cad_geometry,
        auto_match_position=auto_match_position,
        geometry_context=context,
        **({'wall_system_scope': wall_scope} if wall_scope is not None else {}),
    )
    if require_current_selection and action != 'remove_wrong':
        from dwg_semantic.intake.cad_selection import selection_geometry_signature
        from dwg_semantic.core.live_plan_contract import seal_live_repair_plan
        plan['source']['sync_selection'] = {
            'geometry_signature': selection_geometry_signature(selection),
            'selection_snapshot': deepcopy(selection),
        }
        seal_live_repair_plan(plan)
    from dwg_semantic.core.live_plan_contract import seal_live_repair_plan
    plan['decision_resolution'] = public_resolution(context)
    if needs_fresh:
        plan['source']['cad_context_observed_at_utc'] = cad_observation['observed_at_utc']
    seal_live_repair_plan(plan)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as stream:
        from dwg_semantic.core.live_plan_contract import pack_live_repair_plan
        json.dump(pack_live_repair_plan(plan), stream, ensure_ascii=False, indent=2, allow_nan=False)
    return {
        "status": "ready_to_apply",
        "plan": str(output),
        "plan_sha256": plan["plan_sha256"],
        "action": plan["action"],
        "target_count": len(plan["targets"]),
        "create_count": len(plan["create"]),
        "active_model": plan["model"],
        "new_skp_created": False,
        "model_modified": False,
        "read_stats": snapshot.get('read_stats', {}),
        "snapshot_mode": 'local_geometry' if partial_snapshot else 'full_model',
    }


@workflow_scope("sync", "apply", artifact=True)
def live_repair_apply_job(plan_path: Path | str, *, confirmation_sha256: str,
                          receipt_path: Path | str | None = None, port: int = 51236,
                          current_selection_path: Path | str | None = None,
                          current_cad_model_path: Path | str | None = None,
                          cad_context_path: Path | str | None = None) -> dict:
    """Apply one confirmed plan to the active model without saving or creating an SKP."""
    from dwg_semantic.sync.bridge_operations import apply_live_repair_plan

    plan_path = Path(plan_path).resolve()
    if not plan_path.is_file():
        raise WorkflowError("找不到即時修正計畫：" + str(plan_path))
    from dwg_semantic.core.live_plan_contract import unwrap_live_repair_plan
    raw_plan = _read(plan_path)
    plan = unwrap_live_repair_plan(raw_plan)
    from dwg_semantic.core.operation_guard import require_input_files
    require_input_files(current_selection_path,current_cad_model_path)
    from dwg_semantic.sync.sync_decisions import validate_plan_context
    validate_plan_context(plan)
    if receipt_path is not None:
        receipt_path = Path(receipt_path).resolve()
        if receipt_path.exists():
            raise WorkflowError("即時修正收據檔已存在；拒絕覆寫：" + str(receipt_path))
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        # Verify the destination before the remote operation. Never discover a
        # permissions/overwrite error only after committing the live model.
        import tempfile
        with tempfile.TemporaryFile(dir=receipt_path.parent):
            pass
    advance = plan.get('source', {}).get('saved_source_advance')
    planned_root = plan.get('model', {}).get('snapshot_context', {}).get('root', {})
    expected_sha256 = advance['current_sha256'] if advance else planned_root.get('active_source_sha256')
    manifest = plan.get("source", {}).get("manifest", {
        "source_path": plan.get("source", {}).get("path"),
        "source_sha256": plan.get("source", {}).get("sha256")})
    if expected_sha256:
        manifest = {**manifest, 'source_sha256': expected_sha256}
    freshness = _source_freshness({"intake": manifest})
    if freshness:
        raise WorkflowError("即時修正來源已失效：" + "; ".join(freshness))
    current_selection=_read(Path(current_selection_path)) if current_selection_path is not None else None
    current_model=_read(Path(current_cad_model_path)) if current_cad_model_path is not None else None
    from dwg_semantic.sync.selection_recheck import validate_current_selection
    from dwg_semantic.intake.cad_model import validate_current_model
    validate_current_selection(plan, current_selection)
    validate_current_model(plan, current_model)
    if any(plan.get('source', {}).get(key) for key in ('sync_selection', 'sync_model', 'live_cad_revision')):
        from dwg_semantic.sync.route_preflight import capture_cad_context, check_cad, check_placements, require_later_context
        document = {'intake': plan['source']['manifest']}
        current_context = _read(Path(cad_context_path)) if cad_context_path else capture_cad_context(
            document['intake']['source_path'], [o.get('handle') for o in (current_selection or {}).get('objects', [])])
        check_cad(current_context, document)
        require_later_context(current_context, plan)
        if current_selection is not None:
            check_placements(current_selection, current_context, document,
                             live_geometry=bool(plan.get('source', {}).get('live_cad_revision')))
    receipt = measured('native_apply_and_verify',apply_live_repair_plan,raw_plan, confirmation_sha256=confirmation_sha256, port=port,
                                    **({'current_cad_model':current_model}if plan.get('source',{}).get('sync_model')else{}),
                                    **({'current_selection':current_selection}if (
                                        plan.get('source',{}).get('live_cad_revision') or
                                        plan.get('source',{}).get('sync_selection'))else{}))
    if (not isinstance(receipt, dict) or receipt.get('schema') != 'dwg-skp-live-repair-receipt-v1'
            or receipt.get('verified') is not True or receipt.get('status') not in ('applied', 'unchanged')
            or receipt.get('plan_sha256') != plan['plan_sha256'] or receipt.get('action') != plan['action']
            or (advance and (receipt.get('status') != 'applied' or
                receipt.get('active_source_sha256') != advance['current_sha256'] or
                receipt.get('active_source_version_guid') != advance['version_guid']))):
        raise WorkflowError('SketchUp 未回傳與本計畫相符的已驗證收據，結果未確認；'
                            '請保留目前 session，先讀取真實狀態，勿重送或重新啟動。')
    update = plan.get('component_index_update')
    post = receipt.pop('component_index_snapshot', None)
    if update and receipt.get('verified') is True and receipt.get('status') in ('applied', 'unchanged'):
        from dwg_semantic.sync.component_index import make_index, persist_verified
        from dwg_semantic.sync.sync_decisions import resolve_job_context
        from dwg_semantic.core.primitives import json_sha256 as digest
        try:
            document = _read(Path(plan['decision_resolution']['job']) / 'document.json')
            if digest(document) != update['document_sha256']:
                raise WorkflowError('索引來源文件在套用期間已變更。')
            if not post:
                detail = receipt.get('component_index_error')
                raise WorkflowError('橋接器未提供已驗證的索引回讀；保留舊索引。' + (str(detail) if detail else ''))
            receipt['component_index_read_stats'] = deepcopy(post.get('read_stats', {}))
            context = resolve_job_context(plan['decision_resolution']['job'], document, post)
            if context['status'] != 'aligned':
                raise WorkflowError('套用後的決策綁定不符；保留舊索引。')
            index = make_index(document, update['sources'], post, context)
            persist_verified(update['path'], index)
            receipt['component_index'] = {'status': 'published', 'path': update['path'], 'sha256': index['sha256']}
        except (ValueError, OSError, KeyError, TypeError) as error:
            # The native edit is already complete. An index is disposable;
            # never replay the operation to repair a persistence failure.
            receipt['component_index'] = {'status': 'not_published', 'error': str(error)}
    if receipt_path is not None:
        try:
            # Exclusive creation also handles a destination appearing during
            # the remote call. Preserve the completed-operation receipt even
            # if persistence fails; never invite an unsafe retry of the edit.
            with receipt_path.open("x", encoding="utf-8") as stream:
                json.dump(receipt, stream, ensure_ascii=False, indent=2)
        except OSError as error:
            receipt = {**receipt, "receipt_persistence_error": str(error), "receipt_requested_path": str(receipt_path)}
    return receipt


@workflow_scope("sync", "whole_model_plan")
def live_model_plan_job(job,output,*,selection_path,cad_model_path=None,port=51236,route_inputs=None,mode='model',
                        use_native_selection_count=False, explicit_whole_scope=False):
    """Plan from complete CAD evidence, with Pickfirst allowed for a saved delta."""
    from dwg_semantic.intake.cad_model import require_empty_selection, capture_model, validate_model_snapshot
    from dwg_semantic.sync.model_sync import build_model_sync_plan
    from dwg_semantic.sync.bridge_operations import inspect_active_white_model
    job,output=Path(job).resolve(),Path(output).resolve()
    from dwg_semantic.core.operation_guard import require_input_files
    require_input_files(job/'document.json',selection_path,cad_model_path)
    if output.exists():raise WorkflowError('整模同步計畫已存在；拒絕覆寫。')
    from dwg_semantic.sync.route_preflight import preflight
    route_inputs = dict(route_inputs or {})
    route = preflight(job, scope='model', port=port, _observations=route_inputs, **route_inputs)
    if not route['plan_allowed']:return route
    document=_read(job/'document.json')
    from dwg_semantic.geometry.data_contract import check_inputs, require_ready
    pending_save = route.get('saved_source_pending') is True
    allow_pickfirst = pending_save or explicit_whole_scope
    if not allow_pickfirst and (selection_path is not None or not use_native_selection_count):
        empty=_read(Path(selection_path)) if selection_path is not None else None
        require_empty_selection(empty,document)
    if cad_model_path is not None:cad=_read(Path(cad_model_path))
    else:
        cad_model_path=output.with_name(output.stem+'-cad-model.json')
        cad=capture_model(document,cad_model_path, **({'allow_pickfirst': True} if allow_pickfirst else {}))
    validate_model_snapshot(cad,document,allow_pickfirst=allow_pickfirst)
    require_ready(check_inputs({**cad['native_extract'], 'intake': document['intake']}, operation='source'))
    from time import perf_counter
    started=perf_counter()
    snapshot=measured('native_complete_read',inspect_active_white_model,whole_model=True,port=port)
    native_seconds=perf_counter()-started
    from dwg_semantic.sync.sync_decisions import resolve_job_context, public_resolution
    from dwg_semantic.core.primitives import json_sha256 as digest
    from dwg_semantic.sync.component_index import load_index, INDEX_NAME
    from dwg_semantic.core.live_plan_contract import seal_live_repair_plan
    decision_started=perf_counter()
    context=measured('decision_context',resolve_job_context,job,document,snapshot)
    decision_seconds=perf_counter()-decision_started
    if context['status']!='aligned':
        return _decision_review_plan(job,output,document,snapshot,context,'synchronize_model')
    index_started=perf_counter()
    index,index_status=measured('component_index_validation',load_index,job/INDEX_NAME,document,snapshot,context)
    index_seconds=perf_counter()-index_started
    plan=measured('whole_model_delta_plan',build_model_sync_plan,document,cad,snapshot,decision_context=context,
                               component_index=index,index_status=index_status,
                               **({'allow_pickfirst': True} if explicit_whole_scope else {}))
    if bool(plan['source'].get('saved_source_advance')) != pending_save:
        raise WorkflowError('DWG 或 SKP 的存檔基準在前檢後已變，請重新規劃。')
    upgrade = pending_save and mode == 'auto'
    if upgrade:
        plan['difference_summary'].update(saved_source_upgraded_to_whole_model=True,
            saved_source_upgrade_reason='DWG 已存檔變更，整模比對包含未選取構件。')
    plan['decision_resolution']=public_resolution(context)
    plan['source']['cad_context_observed_at_utc'] = route_inputs['cad_context']['observed_at_utc']
    plan['incremental_recognition']['native_full_read_seconds']=native_seconds
    plan['incremental_recognition']['decision_resolution_seconds']=decision_seconds
    plan['incremental_recognition']['index_validation_seconds']=index_seconds
    seal_live_repair_plan(plan)
    output.parent.mkdir(parents=True,exist_ok=True)
    from dwg_semantic.core.live_plan_contract import pack_live_repair_plan
    with output.open('x',encoding='utf-8')as f:json.dump(pack_live_repair_plan(plan),f,ensure_ascii=False,indent=2,allow_nan=False)
    return {'status':plan['status'],'plan':str(output),'plan_sha256':plan['plan_sha256'],'action':plan['action'],
        'target_count':len(plan['targets']),'create_count':len(plan['create']),
        'difference_summary':{k:v for k,v in plan['difference_summary'].items()if not isinstance(v,list)},
        'new_skp_created':False,'model_modified':False,'snapshot_mode':'whole_model','read_stats':snapshot['read_stats'],
        'cad_model_snapshot':str(cad_model_path)}


def _require_adopted_missing(job, document, selection, requested_sources, category):
    """An add is repair only if its source already belongs to adopted material."""
    from dwg_semantic.geometry.openings.selection_openings import _source_entities
    from dwg_semantic.sync.route_preflight import adopted_material_sources
    physical = adopted_material_sources(job)
    selected = set()
    for obj in (selection or {}).get('objects', []):
        selected.update(e.get('entity_id') for e in _source_entities(document, document['intake']['source_path'], str(obj.get('handle', '')))
                        if e.get('type') not in ('INSERT', 'BLOCK_REFERENCE'))
    if not selected or not selected <= physical:
        raise WorkflowError('所選來源尚未證明為本版已採用實體材料；參考改實體／新增採用意圖需 revise、review、當版預覽核定，不能以 add_missing 冒同意圖補建。')
    if selected != set(requested_sources or ()):
        raise WorkflowError('實際選取來源與前檢明示的本次補建材料範圍不符；保留選取並核對來源，不擴大補建。')
    if category is not None:
        groups = _read(job / 'model.plan.json').get('groups', [])
        adopted_categories = {row.get('category') for row in groups
                              if selected.intersection(row.get('source_entity_ids', row.get('provenance', {}).get('source_entity_ids', [])))}
        if adopted_categories != {category}:
            raise WorkflowError('補建類別與本版已採用材料不同；這是意圖修訂，需 revise/review，不能用 category 覆寫冒漏件補建。')


def _decision_review_plan(job,output,document,snapshot,context,action):
    """Persist conflicts as a review artifact with no executable mutations."""
    from dwg_semantic.sync.sync_decisions import public_resolution
    from dwg_semantic.core.live_plan_contract import seal_live_repair_plan
    plan={'schema':'dwg-skp-live-repair-plan-v1','status':'review_required','action':action,
          'decision_resolution':public_resolution(context),'targets':[],'create':[],
          'model':{'guid':snapshot['model']['guid'],'path':snapshot['model']['path'],
                   'snapshot_context':{'root':snapshot['root']}},
          'source':{'manifest':document['intake']},
          'write_policy':{'save_model':False,'create_new_skp':False}}
    seal_live_repair_plan(plan)
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x',encoding='utf-8') as stream:
        from dwg_semantic.core.live_plan_contract import pack_live_repair_plan
        json.dump(pack_live_repair_plan(plan),stream,ensure_ascii=False,indent=2,allow_nan=False)
    return {'status':'review_required','plan':str(output),'plan_sha256':plan['plan_sha256'],
            'decision_conflicts':context['conflicts'],'model_modified':False,'new_skp_created':False}
