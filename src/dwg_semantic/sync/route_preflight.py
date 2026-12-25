"""Small read-only route check. No selection geometry, planning, save or approval."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_io import _read, _source_freshness
from dwg_semantic.intake.cad_environment import _path_key
from dwg_semantic.intake.cad_model import read_source_disk

TASKS = ('geometry-sync', 'repair-missing', 'intent-revision')
SAVED_SOURCE_REQUIRES_MODEL = ('DWG 已存檔變更，局部選取模式無法保證非選取區一致，'
                               '請使用整模同步（--mode auto 或 --mode model）。')


def adopted_material_sources(job):
    payload_path = Path(job) / 'model.plan.json'
    payload = _read(payload_path) if payload_path.is_file() else {}
    physical = set()
    for row in payload.get('groups', []):
        if row.get('category') in ('architectural_wall', 'structural_wall', 'column', 'curtain', 'curtain_accessory') and row.get('mode') != 'reference_edges':
            physical.update(row.get('source_entity_ids', row.get('provenance', {}).get('source_entity_ids', [])))
    return physical


def fresh(value, label):
    try:
        stamp = datetime.fromisoformat(value['observed_at_utc'].replace('Z', '+00:00'))
        age = (datetime.now(timezone.utc) - stamp).total_seconds()
        if stamp.tzinfo is None or not -5 <= age <= 30:
            raise ValueError('stale')
    except (KeyError, TypeError, ValueError, AttributeError):
        raise WorkflowError(label + ' 需30秒內、具時區的當次實讀證據；請重讀，不修改舊時間。')


def capture_cad_context(source_path, handles=()):
    """Native identity/edit/owner reads only, without Select/SendCommand or vertices."""
    shell = shutil.which('pwsh') or shutil.which('powershell.exe')
    if os.name != 'nt' or not shell:
        raise WorkflowError('需讀取 CAD 文件／BLOCKEDITOR／REFEDITNAME／ActiveSpace／CMDACTIVE；目前唯讀 adapter 需 Windows PowerShell。')
    helper = Path(__file__).parents[1] / 'intake/adapters' / 'ReadCadContext2026.ps1'
    try:
        process = subprocess.run([shell, '-NoProfile', '-File', str(helper), '-SourcePath', str(source_path),
                                  '-HandlesJson', json.dumps(list(handles))],
                                 capture_output=True, text=True, encoding='utf-8-sig', timeout=15,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (subprocess.TimeoutExpired, OSError) as error:
        raise WorkflowError('CAD 唯讀 context 未完成；文件／編輯／owner 狀態仍未知。保留目前原狀，重新取得上述證據後再前檢。') from error
    if process.returncode:
        raise WorkflowError('CAD 唯讀前檢未完成，保留編輯／選取狀態：' + process.stderr.strip())
    try:
        return json.loads(process.stdout)
    except ValueError as error:
        raise WorkflowError('CAD 前檢未回傳有效 JSON；需重新讀取文件與編輯狀態。') from error


def check_cad(context, document):
    fresh(context, 'CAD context')
    if _path_key(context.get('document', {}).get('path')) != _path_key(document['intake']['source_path']):
        raise WorkflowError('CAD 文件與工作主來源不符；保留目前文件，先定位正確工作基底。')
    state = context.get('context', {})
    if state.get('block_editor') is True:
        raise WorkflowError('CAD 正在 BEDIT，定義座標不能作放置實例世界座標；此 live 路徑不支援。保留編輯／選取；可先走 revise/review 判讀修訂，或由使用者完成編輯後再重讀 context。')
    if state.get('block_editor') is not False or not isinstance(state.get('refedit_name'), str):
        raise WorkflowError('需讀取 CAD BLOCKEDITOR 與 REFEDITNAME；未讀不等於未在圖塊編輯。')
    if state['refedit_name']:
        raise WorkflowError('CAD 正在參照就地編輯；此 live 路徑不支援，保留編輯狀態並先確認正式修訂路線。')
    if type(state.get('active_space_code')) is not int or state['active_space_code'] != 1:
        raise WorkflowError('需實讀 CAD ActiveSpace=1 的模型空間；不能只從 handle 推定。')
    if type(state.get('command_active')) is not int or state['command_active'] != 0:
        raise WorkflowError('需實讀 CAD CMDACTIVE=0；原生命令中或狀態未知時不要求重選。')


def check_placements(selection, context, document, *, live_geometry=False):
    """Only native model-space owners are supported. Definition handles never qualify."""
    check_cad(context, document)
    if 'selection_count' in context and context['selection_count'] != selection.get('selection_count'):
        raise WorkflowError('CAD Pickfirst 在選取及 owner 讀取之間已改變，請重新規劃。')
    rows = context.get('placements', [])
    for obj in selection.get('objects', []):
        found = [r for r in rows if str(r.get('handle', '')).casefold() == str(obj.get('handle', '')).casefold()]
        if len(found) != 1 or found[0].get('owner_block', '').casefold() != '*model_space':
            raise WorkflowError('需實讀每個所選 handle 的唯一原生 owner／完整放置實例路徑與世界變換；定義物件、多實例或缺變換不支援此選取路徑。請保留選取，先走正式來源 revise/review，不用最近距離／bbox 猜。')
        # The current selection reader does not expose an INSERT's complete
        # native instance transform, even when its top-level owner is known.
        if obj.get('object_type') == 'AcDbBlockReference':
            raise WorkflowError('目前選取 reader 未提供 INSERT 完整實例路徑／世界變換；不能只憑唯一 handle 或 WCS bbox 接受。保留選取，先用正式來源 revise/review；不要求重選同一條不支援路徑。')
    return selection


def _observed_selection_handles(path, document):
    """Use an existing Pickfirst snapshot to request owner evidence in the same read."""
    from dwg_semantic.intake.cad_selection import require_fresh_selection
    from dwg_semantic.geometry.openings.selection_openings import _selection_errors

    try:
        selection = _read(path)
        require_fresh_selection(selection)
        _selection_errors(selection, document)
    except (OSError, ValueError, TypeError, AttributeError):
        return []
    return [str(obj["handle"]) for obj in selection["objects"]]


def preflight(job, *, task='geometry-sync', scope='auto', cad_context=None, skp_context=None,
              bridge_health=None, port=51236, current=None, scheme=None, intent=None,
              confirmed_base=None, cad_scope='model-entities', source_entity_ids=(), _observations=None,
              height_mm=None, base_z_mm=None, _selection_path=None):
    if task not in TASKS or scope not in ('auto', 'selection', 'model', 'saved-copy'):
        raise WorkflowError('不支援的任務或作用範圍。')
    result = {'schema': 'dwg-skp-route-preflight-v1', 'status': 'blocked', 'task': task,
              'route': None, 'selection_required': False, 'plan_allowed': False,
              'approval_granted': False, 'model_modified': False, 'model_saved': False,
              'new_skp_created': False, 'applications_contacted': False,
              'evidence_needed': [], 'next_action': None}
    if task == 'intent-revision':
        result.update(route='revise_review_approve', next_action='使用既有 job 的 revise 建立新版本；保留已採用基底，重做受影響 review／當版預覽與真人核定。此任務不走同意圖 live plan，不需先選 CAD。')
        return result
    job = Path(job).resolve()
    document = _read(job / 'document.json')
    # Keep intent-revision above all job/app reads. Other routes reject known
    # decision/parameter errors before capturing CAD context or bridge health.
    from dwg_semantic.geometry.data_contract import check_context, check_inputs, require_ready
    require_ready(check_context({'job': str(job), 'document': document,
        'decisions': _read(job/'decisions.json') if (job/'decisions.json').is_file() else None,
        'classification': _read(job/'classification.json') if (job/'classification.json').is_file() else {}},
        payload=_read(job/'model.plan.json') if (job/'model.plan.json').is_file() else None, require_decisions=False))
    require_ready(check_inputs(document, {'source_sha256': document['intake'].get('source_sha256'),
        'layer_mapping': {}, 'height_mm': height_mm, 'base_z_mm': base_z_mm}, require_decisions=False))
    if scope == 'saved-copy' and _source_freshness(document):
        raise WorkflowError('工作來源／參照已漂移；先核對來源版本，不以 live 選取豁免。')
    disk_sha256 = read_source_disk(document) if scope != 'saved-copy' else None
    if cad_context is None and scope != 'saved-copy':
        handles = []
        if _selection_path is not None and scope != 'model' and cad_scope == 'model-entities':
            handles = _observed_selection_handles(_selection_path, document)
        source_path = document['intake']['source_path']
        cad_context = capture_cad_context(source_path, handles) if handles else capture_cad_context(source_path)
        result['applications_contacted'] = True
    if scope != 'saved-copy':
        check_cad(cad_context, document)
        if cad_scope != 'model-entities':
            result.update(evidence_needed=['所請圖塊／巢狀作用範圍的唯一完整 instance_path 與逐級世界變換；目前選取 reader 未提供'],
                          next_action='此選取路徑不支援所請圖塊範圍；保留原狀，先用正式來源 revise/review，不請真人重選此路徑。')
            return result
    from dwg_semantic.native.sketchup_live import live_status, inspect_active_white_model_context
    if bridge_health is None:
        bridge_health = live_status(port=port)
        result['applications_contacted'] = True
    from dwg_semantic.geometry.fixed_rules import VERSION
    if (bridge_health.get('protocol') != 'dwg-live-repair' or bridge_health.get('protocol_version') != '2.0' or
            bridge_health.get('fixed_modeling_standard_version') != VERSION or
            'inspect_white_model_context' not in bridge_health.get('supported_operations', [])):
        result.update(evidence_needed=['相容橋接器的 inspect_white_model_context（guid/path/modified、根來源／意圖與編輯狀態）'],
                      next_action='安排既有橋接器的相容更新後重讀；本命令不安裝、不重啟、不換模。')
        return result
    fresh(bridge_health, 'bridge health')
    if skp_context is None:
        skp_context = inspect_active_white_model_context(port=port)
        result['applications_contacted'] = True
    if _observations is not None:
        _observations.update(cad_context=cad_context, skp_context=skp_context, bridge_health=bridge_health)
    fresh(skp_context, 'SKP context')
    model = skp_context.get('model', {})
    result['active_model'] = model
    if not model.get('guid') or not isinstance(model.get('path'), str) or type(model.get('modified')) is not bool:
        result.update(evidence_needed=['目前 SKP model.guid/path/modified 實讀'], next_action='重讀目前已開啟模型；不改用磁碟副本。')
        return result
    if not model['path']:
        result.update(evidence_needed=['已命名儲存且來源／意圖相符的目前 SKP'], next_action='目前模型尚未儲存；保留未儲存內容，由使用者決定儲存基底後重新前檢，不自動另開或覆寫。')
        return result
    if skp_context.get('source_leaf_edit_open') is not False:
        result.update(evidence_needed=['目前 SKP source_leaf_edit_open=false 實讀'], next_action='保留目前編輯狀態；來源葉件編輯中或未讀時不能規劃。')
        return result
    transform = skp_context.get('root', {}).get('world_transform', {})
    if any(key not in transform for key in ('origin_mm', 'xaxis', 'yaxis', 'zaxis')):
        result.update(evidence_needed=['目前 SKP 根完整 world_transform'], next_action='重讀目前根座標；缺變換不推定 identity。')
        return result
    from dwg_semantic.native.live_snapshot import _validate_snapshot, active_source_sha256
    _validate_snapshot(skp_context)
    if skp_context['root'].get('locked') is not False:
        result.update(evidence_needed=['目前 SKP 根 unlocked 實讀'], next_action='根鎖定或狀態未知；保留原狀，先確認可操作範圍。')
        return result
    from dwg_semantic.recognition.job_context import load_job_context
    from dwg_semantic.recognition.base_selection import _matches_live, select_base
    loaded = load_job_context(job, document)
    if not loaded['approved'] or not _matches_live(loaded, skp_context):
        result.update(route='revise_review_approve', next_action='來源／意圖綁定不符或缺有效核定；核對目前已綁 job。新增採用／參考改實體走 revise、review 與當版預覽核定，不切換目前模型。')
        return result
    if task == 'repair-missing':
        if not source_entity_ids:
            result.update(evidence_needed=['本次補建材料的已採用 source_entity_ids（可從 source-report 取得，無須真人選取）'],
                          next_action='先從既有配方 source-report 定位本次材料，帶 --source-entity-id 重做前檢；不要先請真人選 CAD。')
            return result
        if not set(source_entity_ids) <= adopted_material_sources(job):
            result.update(route='revise_review_approve',
                          next_action='本次來源未列為本版已採用實體材料；參考改實體／新增採用意圖需 revise、review、當版預覽核定，不先要求選取。')
            return result
    if current is not None:
        selected = select_base(document['intake']['source_path'], current=current, scheme=scheme, intent=intent,
                               task='live-sync', live_snapshot=skp_context)
        result['base_selection'] = selected
        if selected['status'] != 'selected' or _path_key(selected['selected']['job']) != _path_key(job):
            result['next_action'] = 'G1 選版未唯一匹配目前開啟模型與指定 job；先釐清明示基底，不按較新指標換模。'
            return result
    if scope == 'saved-copy':
        # Recorded QA/file hash and the unchanged open native model must agree.
        from dwg_semantic.recognition.job_snapshot import JobSnapshot
        from dwg_semantic.recognition.base_selection import _delivery
        guard = JobSnapshot(job)
        guard.track(['approval.json'])
        delivery, issue = _delivery(job, loaded, guard)
        guard.verify()
        if (model['modified'] or not confirmed_base or not delivery or
                _path_key(confirmed_base) != _path_key(model['path']) or
                _path_key(delivery['path']) != _path_key(model['path'])):
            result.update(evidence_needed=['明確確認且實讀相符的 saved 基底、既有 delivery QA／檔案 SHA，及目前 modified=false'],
                          next_action='保留目前模型；不可拿磁碟舊副本代替未儲存修改。先確認基底與內容後，才走另版 revise/review。')
            return result
        result.update(status='ready', route='saved_copy_revise_review', next_action='以已確認基底建立新 revise 版本，再 review／當版預覽核定；本前檢不開檔、不生成、不核定。')
        return result
    supported = []
    ops = bridge_health.get('supported_operations', [])
    if bridge_health.get('partial_snapshot_version') == '1.0' and 'inspect_white_model_local' in ops:
        supported.append('selection')
    if (bridge_health.get('whole_model_sync_version') == '1.0' and bridge_health.get('slab_sync_version') == '1.0' and
            'inspect_white_model_global' in ops):
        supported.append('model')
    saved_source_pending = disk_sha256 != active_source_sha256(skp_context['root'])
    if saved_source_pending:
        if scope == 'selection' or task != 'geometry-sync':
            result.update(next_action=SAVED_SOURCE_REQUIRES_MODEL)
            return result
        if bridge_health.get('saved_source_advance_version') != '1.0':
            result.update(evidence_needed=['saved_source_advance_version: 1.0'],
                          next_action='需要支援存檔基準推進的 SketchUp 橋接器；更新後重讀目前模型。')
            return result
        scope = 'model'
    if bridge_health.get('decision_context_version') != '1.0' or not supported or (scope != 'auto' and scope not in supported):
        result.update(evidence_needed=['所請範圍的局部／整模／板與決策綁定橋接能力'], next_action='使用相容橋接器重讀；不擅自換成其他作用範圍。')
        return result
    result.update(status='ready', route='live_bound_geometry' if task == 'geometry-sync' else 'live_adopted_material_repair',
                  supported_scopes=supported, selection_required=True, plan_allowed=True,
                  supported_cad_scope='model_space_native_entities_with_verified_owner_identity_to_world',
                  next_action='現在才取得完整新鮮 Pickfirst／實際空選取；plan 會重新前檢及實讀來源／模型，apply 仍需另一份更新實讀與單 Undo。')
    if saved_source_pending:
        result.update(saved_source_pending=True, selection_required=False,
                      next_action='DWG 已存檔變更，將完整比較 CAD 與 SKP，包含未選取的構件。')
    return result


def require_route_selection(selection, document, context=None, *, live_geometry=False):
    """Re-read edit/owner proof for the selected handles without reading geometry."""
    if context is None or context.get('placement_read') is not True:
        context = capture_cad_context(document['intake']['source_path'],
                                      [o.get('handle') for o in (selection or {}).get('objects', [])])
    check_placements(selection, context, document, live_geometry=live_geometry)
    return context


def require_later_context(context, plan):
    """A still-fresh plan-time observation is not an apply-time read."""
    source = plan.get('source', {})
    stamps = [source.get('cad_context_observed_at_utc'),
              source.get('sync_selection', {}).get('selection_snapshot', {}).get('observed_at_utc'),
              source.get('sync_model', {}).get('observed_at_utc'),
              source.get('live_cad_revision', {}).get('observed_at_utc')]
    try:
        parsed = [datetime.fromisoformat(s.replace('Z', '+00:00')) for s in stamps if s]
        current = datetime.fromisoformat(context['observed_at_utc'].replace('Z', '+00:00'))
        if not parsed or any(s.tzinfo is None for s in parsed) or current <= max(parsed):
            raise ValueError('not a later native observation')
    except (KeyError, TypeError, ValueError, AttributeError):
        raise WorkflowError('套用需重新讀取比本計畫 CAD／context 證據更新的文件、編輯與 owner 狀態；30秒內的規劃前 context 也不能重放。')


def add_parser(sub):
    p = sub.add_parser('preflight', help='Read-only task/edit/binding/capability routing before requesting selection or planning')
    p.add_argument('job', type=Path)
    add_options(p)
    p.add_argument('--scope', choices=('auto', 'selection', 'model', 'saved-copy'), default='auto')
    p.add_argument('--confirmed-base', type=Path)
    p.add_argument('--current', type=Path)
    p.add_argument('--scheme')
    p.add_argument('--intent')
    p.add_argument('--port', type=int, default=51236)
    return p


def add_options(parser):
    parser.add_argument('--task', choices=TASKS, default='geometry-sync')
    parser.add_argument('--cad-scope', choices=('model-entities', 'placed-block', 'nested-definition'), default='model-entities',
                        help='Requested CAD coordinate scope, declared before asking for selection')
    parser.add_argument('--source-entity-id', action='append', default=[], help='Exact already adopted material source scope for repair-missing, before selection')
    parser.add_argument('--cad-context-json', type=Path, help='Fresh native document/edit/owner evidence; no selection geometry')
    parser.add_argument('--skp-context-json', type=Path, help='Fresh native model/root context only; never an apply receipt')
    parser.add_argument('--bridge-health-json', type=Path, help='Observed bridge capabilities paired with the context')


def from_args(args):
    if args.task == 'intent-revision':
        return preflight(args.job, task=args.task, scope=args.scope)
    return preflight(args.job, task=args.task, scope=args.scope, port=args.port,
                     current=args.current, scheme=args.scheme, intent=args.intent, confirmed_base=args.confirmed_base,
                     cad_scope=args.cad_scope,
                     source_entity_ids=args.source_entity_id,
                     **evidence_args(args))


def evidence_args(args):
    return {name: _read(path) if path else None for name, path in (
        ('cad_context', args.cad_context_json), ('skp_context', args.skp_context_json),
        ('bridge_health', args.bridge_health_json))}
