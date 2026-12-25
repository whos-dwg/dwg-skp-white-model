"""Common source evidence and environment commands for both entry points."""
import json
from pathlib import Path

COMMON_COMMANDS = frozenset({
    "doctor", "select-base", "preflight", "edit-decisions", "decision-history", "source-report", "diagnose",
})


def add_common_commands(sub, *, sync=False):
    from dwg_semantic.recognition.base_selection import add_parser as add_base_selection_parser
    add_base_selection_parser(sub)

    from dwg_semantic.sync.route_preflight import add_parser as add_preflight_parser
    add_preflight_parser(sub)
    sub.add_parser("doctor", help="Check local shared runtime without contacting CAD or SketchUp")
    edits=sub.add_parser('edit-decisions',help='Edit a source/version-bound unapproved job draft; live model is untouched')
    edits.add_argument('job',type=Path)
    edits.add_argument('--patch-json',type=Path,required=True)
    history=sub.add_parser('decision-history',help='Read source/version-bound before/after deltas')
    history.add_argument('job',type=Path)
    history.add_argument('--edit-id')
    diagnostic = sub.add_parser('diagnose', help='Read-only frozen job diagnostics; live evidence is still required for plan/apply')
    diagnostic.add_argument('job', type=Path)
    evidence=sub.add_parser('source-report',help='Shared source evidence only; never replaces fresh CAD/SKP plan/apply observation')
    evidence.add_argument('job',type=Path)
    evidence.add_argument('--output',type=Path,required=True)
    evidence.add_argument('--diagnostic-base',action='store_true')
    evidence.add_argument('--prepared-base-plan',type=Path,help='Explicit retained building geometry for underside observation only; never qualifies the base')
    evidence.add_argument('--underside',action='store_true',help='Planar roof/boundary diagnostics and bound decision draft; no native model')
    evidence.add_argument('--from-report',type=Path,help='Reuse a dependency-bound unfiltered report without recognition or assembly')
    evidence.add_argument('--source-id',action='append',default=[])
    evidence.add_argument('--candidate-id',action='append',default=[])
    evidence.add_argument('--candidate-ref',type=json.loads,action='append',default=[],help='Typed candidate reference JSON')
    evidence.add_argument('--layer',action='append',default=[])
    evidence.add_argument('--instance-ref',type=json.loads,action='append',default=[],help='Exact source_file and instance_path JSON')
    evidence.add_argument('--include-sources',action='store_true',help='Embed source rows in an unfiltered report instead of referencing the job document')
    evidence.add_argument('--evidence-map',action='store_true')
    evidence.add_argument('--map-bounds',type=float,nargs=4)
    evidence.add_argument('--issue-index',type=int,action='append',default=[])
    if sync:
        for name in COMMON_COMMANDS:
            sub.choices[name].add_argument('--summary', action='store_true')


def run_common_command(args, *, doctor, workflow):
    if args.command == "doctor":
        result = doctor()
    elif args.command == 'select-base':
        from dwg_semantic.recognition.base_selection import from_args
        result = from_args(args)
    elif args.command == 'preflight':
        from dwg_semantic.sync.route_preflight import from_args
        result = from_args(args)
    elif args.command=='edit-decisions':
        from dwg_semantic.workflow.source_review import edit_decisions
        result=edit_decisions(args.job,args.patch_json)
    elif args.command=='decision-history':
        from dwg_semantic.core.decision_audit import decision_history
        result=decision_history(args.job,edit_id=args.edit_id)
    elif args.command=='source-report':
        from dwg_semantic.workflow.source_review import source_report
        result=source_report(args.job,args.output,diagnostic_base=args.diagnostic_base,
            source_ids=args.source_id,candidate_ids=args.candidate_id,candidate_refs=args.candidate_ref,layers=args.layer,instance_refs=args.instance_ref,
            evidence_map=args.evidence_map,map_bounds=args.map_bounds,issue_indices=args.issue_index,from_report=args.from_report,underside=args.underside,
            prepared_base_plan=args.prepared_base_plan,include_sources=args.include_sources)
    elif args.command == 'diagnose':
        from dwg_semantic.geometry.job_diagnostics import diagnose_job
        result = diagnose_job(args.job, workflow=workflow)
    return result
