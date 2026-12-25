"""Narrow, installed DWG/SKP sync entry point; never invokes initial modeling."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dwg_semantic.core.workflow_io import source_digest_scope
from dwg_semantic.workflow.shared_cli import (
    COMMON_COMMANDS,
    add_common_commands,
    run_common_command,
)


def doctor() -> dict:
    """Check local shared dependencies without connecting to either application."""
    from dwg_semantic.sync.live_workflow import _live_bridge_source
    from dwg_semantic.core.live_plan_contract import PLAN_SCHEMA
    from dwg_semantic.native.live_snapshot import SNAPSHOT_SCHEMA
    from dwg_semantic.geometry.fixed_rules import VERSION
    import shapely
    from dwg_semantic.core.validation_receipts import authority_status

    return {
        "status": "ready", "skill": "dwg-skp-sync",
        "core": "dwg_semantic", "shapely_version": shapely.__version__,
        "bridge_source": str(_live_bridge_source()),
        "bridge_protocol_version": "2.0", "fixed_modeling_standard_version": VERSION,
        "contract": {
            "document": "existing job/document.json (immutable)",
            "snapshot_schema": SNAPSHOT_SCHEMA, "plan_schema": PLAN_SCHEMA,
            "wall_system_scope_schema": "cad-wall-system-scope-v1",
            "live_cad_revision": "separate plan.source.live_cad_revision overlay",
            "selection_max_age_seconds": 30,
            "snapshot_mode": "local_geometry", "component_index": False,
            "inventory_mode": "stateless_actual_bounds", "partial_snapshot_version": "1.0",
            "whole_model_sync_version": "1.0", "saved_source_advance_version": "1.0",
            "mode": "whole_model_if_saved_source_pending_or_empty_selection",
            "slab_sync_version": "1.0", "slab_scope": "whole_model_only_source_bound_whole_shell",
            "decision_context_version": "1.0", "whole_model_component_index_version": "1.0",
            "whole_model_native_geometry_read": "complete_actual_geometry_every_plan_and_apply",
        },
        "applications_contacted": False, "model_modified": False,
        "readiness": {"validation_scope": "local_dependencies_and_declared_contracts_only",
            "live_capabilities_verified": False, "native_validation_performed": False,
            "output_write_tested": False, "modeling_ready": None,
            "authority": authority_status(),
            "next_action": "status --context; locate job via source/intent identity; fresh preflight before plan/apply"},
    }


def status_context(*, port=51236):
    """Expose the existing G2 identity observer before a job is known."""
    from dwg_semantic.native.sketchup_live import live_status, inspect_active_white_model_context
    result = {'schema': 'dwg-current-model-discovery-v1', 'status': 'blocked',
        'discovery_only': True, 'geometry_read': False, 'model_modified': False,
        'plan_allowed': False, 'apply_allowed': False,
        'next_action': 'Locate job using source_manifest and decision_context; select-base with explicit current/intent; fresh preflight before plan/apply'}
    try:
        health = live_status(port=port)
        operations = health.get('supported_operations')
        if not isinstance(operations, list) or 'inspect_white_model_context' not in operations:
            return {**result, 'code': 'current_model_context_capability_missing',
                'next_action': 'Use the known source/job and select-base; arrange an explicitly authorized compatible bridge update if context discovery is needed; do not install or restart automatically'}
        context = inspect_active_white_model_context(port=port)
        if (context.get('geometry_read') is not False or context.get('status') != 'ready'
                or not isinstance(context.get('root'), dict) or not isinstance(context.get('model'), dict)):
            return {**result, 'code': 'current_model_context_unconfirmed',
                'next_action': 'Preserve the current session; obtain valid identity-only context before locating the job'}
        root = context.get('root', {})
        return {**result, 'status': 'discovered', 'observed_at_utc': context.get('observed_at_utc'),
            'model': context.get('model'), 'source_leaf_edit_open': context.get('source_leaf_edit_open'),
            'root': {key: root.get(key) for key in ('entity_id', 'name', 'locked', 'schema',
                'payload_sha256', 'live_geometry_state', 'decision_context', 'source_manifest',
                'active_source_sha256', 'active_source_version_guid',
                'source_tag_policy', 'modeling_standard', 'world_transform')}}
    except (RuntimeError, OSError) as error:
        return {**result, 'status': 'error', 'code': 'current_model_context_read_unavailable',
            'message': str(error),
            'next_action': 'Preserve the current session and resolve the reported bridge/read error; use an explicitly known job if available; do not retry apply or restart automatically'}


def _add_plan_arguments(parser):
    parser.add_argument("job", type=Path)
    parser.add_argument("--selection-json", type=Path)
    parser.add_argument("--mode", choices=["auto", "selection", "model"], default="auto")
    parser.add_argument("--cad-model-json", type=Path)
    parser.add_argument("--action", choices=["cut_opening", "add_missing", "replace_from_cad", "remove_wrong"],
                        default="replace_from_cad")
    parser.add_argument("--height-mm", type=float)
    parser.add_argument("--base-z-mm", type=float)
    parser.add_argument("--category", choices=["architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory"])
    parser.add_argument("--tag")
    parser.add_argument("--opening-type", choices=["opening", "door", "window"], default="opening")
    parser.add_argument("--target-entity-id", action="append", default=[])
    parser.add_argument("--port", type=int)
    parser.add_argument("--live-cad-geometry", action="store_true")
    parser.add_argument("--auto-match-position", action="store_true")


def _confirm_sync():
    if not sys.stdin.isatty():
        print("目前終端無法互動確認，恕不套用。")
        return False
    try:
        return input("套用此計畫至目前 SketchUp 模型？ [y/N] ").strip().casefold() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        return False


@source_digest_scope()
def main(argv: list[str] | None = None, *, before_command=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(
        prog="dwg-skp-sync", description="dwg-skp-sync：有選取局部同步，無選取整模比對並僅更新差異")
    sub = parser.add_subparsers(dest="command", required=True)
    add_common_commands(sub, sync=True)
    from dwg_semantic.sync.route_preflight import add_options
    status = sub.add_parser("status", help="Read the current SketchUp bridge health")
    status.add_argument("--port", type=int, default=51236)
    status.add_argument('--context', action='store_true', help='Read current source/intent/root/model identity only, without mesh; discovery does not authorize plan/apply')
    install = sub.add_parser("install-bridge", help="Explicit bridge maintenance; never restarts SketchUp")
    install.add_argument("--sketchup-version")
    cad_read=sub.add_parser('cad-read',help='Read complete current CAD database without selecting or saving')
    cad_read.add_argument('job',type=Path)
    cad_read.add_argument('--output',type=Path,required=True)
    cad_read.add_argument('--cad-context-json', type=Path, help='Fresh native document/edit context before compiling or submitting a complete read')
    plan = sub.add_parser("plan", help="Inspect and plan a bounded sync without editing the model")
    _add_plan_arguments(plan)
    add_options(plan)
    plan.add_argument("--output", type=Path, required=True)
    plan.set_defaults(port=51236)
    plan.add_argument("--wall-system-scope-json", type=Path)
    plan.add_argument("--full-model", action="store_true", help="Explicit legacy full-read diagnostics; default reads local geometry only")
    sync = sub.add_parser("sync", help="Discover, plan, confirm and apply one reviewed sync without saving")
    _add_plan_arguments(sync)
    sync.add_argument("--dry-run", action="store_true")
    sync.add_argument("--yes", "-y", action="store_true")
    sync.add_argument("--stale-refresh-seconds", type=float, default=15.0)
    sync.add_argument("--source-entity-id", action="append", default=[], help="Adopted source ID for add_missing")
    apply = sub.add_parser("apply", help="Apply one reviewed hash-bound plan as a single Undo; no save")
    apply.add_argument("plan", type=Path)
    apply.add_argument("--confirm-sha256", required=True)
    apply.add_argument("--receipt", type=Path, required=True)
    apply.add_argument("--port", type=int, default=51236)
    apply.add_argument("--current-selection-json", type=Path)
    apply.add_argument('--current-cad-model-json',type=Path)
    apply.add_argument('--cad-context-json', type=Path, help='Fresh native edit/owner context; apply never reuses a preflight receipt')
    args = parser.parse_args(argv)
    if before_command is not None:
        before_command()
    try:
        from dwg_semantic.sync.live_workflow import _live_bridge_source, live_repair_plan_job, live_repair_apply_job

        if args.command in COMMON_COMMANDS:
            result = run_common_command(args, doctor=doctor, workflow='sync')
        elif args.command == "status":
            from dwg_semantic.native.sketchup_live import live_status
            result = status_context(port=args.port) if args.context else live_status(port=args.port)
        elif args.command == "install-bridge":
            from dwg_semantic.native.sketchup_live import install_live_bridge
            result = install_live_bridge(_live_bridge_source(), sketchup_version=args.sketchup_version)
        elif args.command=='cad-read':
            from dwg_semantic.intake.cad_model import capture_model
            from dwg_semantic.core.workflow_io import _read
            document=_read(args.job/'document.json')
            from dwg_semantic.sync.route_preflight import capture_cad_context, check_cad
            check_cad(_read(args.cad_context_json) if args.cad_context_json else
                      capture_cad_context(document['intake']['source_path']), document)
            value=capture_model(document,args.output,allow_pickfirst=True)
            result={'status':'ready','snapshot':str(args.output.resolve()),'observed_at_utc':value['observed_at_utc'],
                'entity_count':value['entity_count'],'resolved_instance_count':value['resolved_instance_count'],
                'selection_count':value['selection_count'],'source_modified':False}
        elif args.command == "sync":
            from dwg_semantic.sync.single_step import single_step_sync

            result = single_step_sync(
                args.job, mode=args.mode, action=args.action, port=args.port, selection_json=args.selection_json,
                cad_model_json=args.cad_model_json, dry_run=args.dry_run, stale_refresh_seconds=args.stale_refresh_seconds,
                approve=(lambda: True) if args.yes else _confirm_sync, report=print,
                height_mm=args.height_mm, base_z_mm=args.base_z_mm, category=args.category, tag=args.tag,
                opening_type=args.opening_type, source_entity_ids=args.source_entity_id,
                target_entity_ids=args.target_entity_id, live_cad_geometry=args.live_cad_geometry,
                auto_match_position=args.auto_match_position,
            )
        elif args.command == "plan":
            from dwg_semantic.core.workflow_io import _read
            from dwg_semantic.sync.route_preflight import evidence_args, preflight
            task = 'repair-missing' if args.action == 'add_missing' and args.task == 'geometry-sync' else args.task
            evidence = evidence_args(args) if task != 'intent-revision' else {}
            route = preflight(args.job, task=task, scope=args.mode, cad_scope=args.cad_scope,
                              source_entity_ids=args.source_entity_id, port=args.port, _observations=evidence,
                              _selection_path=args.selection_json if args.action != 'remove_wrong' else None,
                              height_mm=args.height_mm, base_z_mm=args.base_z_mm, **evidence)
            if not route['plan_allowed']:
                print(json.dumps(route, ensure_ascii=False, indent=2))
                return 2
            pending_save = route.get('saved_source_pending') is True
            selected = _read(args.selection_json) if args.selection_json is not None and not pending_save else None
            whole=args.mode=='model' or pending_save or (args.mode=='auto' and args.action!='remove_wrong' and
                isinstance(selected,dict) and selected.get('selection_count')==0)
            if whole:
                if 'model' not in route['supported_scopes']:
                    raise ValueError('實際空選取需要整模／板同步能力；不改用局部模式。')
                local_flags = args.full_model or args.live_cad_geometry or args.auto_match_position
                if args.action!='replace_from_cad' or (local_flags and not pending_save) or args.wall_system_scope_json or args.target_entity_id or any(v is not None for v in (args.category,args.tag,args.height_mm,args.base_z_mm)):
                    raise ValueError('整模差異同步不接受局部目標、動作、高度覆寫或舊版完整讀取旗標。')
                from dwg_semantic.sync.live_workflow import live_model_plan_job
                result=live_model_plan_job(args.job,args.output,selection_path=args.selection_json,
                    cad_model_path=args.cad_model_json,port=args.port, route_inputs=evidence,mode=args.mode)
            else:
                if 'selection' not in route['supported_scopes']:
                    raise ValueError('所選範圍需要局部同步能力；不擴大整模讀取。')
                if args.cad_model_json is not None:raise ValueError('有 CAD 選取時維持局部同步，不接受整模快照擴大範圍。')
                result = live_repair_plan_job(
                args.job, args.output, action=args.action, selection_path=args.selection_json,
                height_mm=args.height_mm, base_z_mm=args.base_z_mm, category=args.category,
                tag=args.tag, opening_type=args.opening_type, target_entity_ids=args.target_entity_id,
                port=args.port, live_cad_geometry=args.live_cad_geometry,
                auto_match_position=args.auto_match_position, wall_system_scope_path=args.wall_system_scope_json,
                require_current_selection=True,
                partial_snapshot=not args.full_model,
                route_inputs=evidence, route_task=task,
                repair_source_ids=args.source_entity_id,
            )
        else:
            result = live_repair_apply_job(
                args.plan, confirmation_sha256=args.confirm_sha256, receipt_path=args.receipt,
                port=args.port, current_selection_path=args.current_selection_json,
                current_cad_model_path=args.current_cad_model_json,
                cad_context_path=args.cad_context_json,
            )
        if getattr(args, 'summary', False):
            from dwg_semantic.core.command_summary import summarize
            output = summarize(result, getattr(args, 'job', None))
        else:
            output = result
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 2 if result.get("status") in {"blocked", "fail", "error"} else 0
    except (ValueError, RuntimeError, OSError, ImportError) as error:
        from dwg_semantic.core.issues import WorkflowError
        print(json.dumps(error.as_dict() if isinstance(error, WorkflowError) else
                         {"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
