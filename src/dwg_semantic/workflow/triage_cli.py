"""Argument adapters for the initial modeling decision tools."""

from pathlib import Path

from dwg_semantic.workflow.batch_decisions import ACTIONS, batch_decide, underside_project
from dwg_semantic.workflow.firm_profile import apply_firm_profile, export_firm_profile
from dwg_semantic.workflow.schema_catalog import ROLE_CHOICES, SECTIONS, catalog, render_schema
from dwg_semantic.geometry.material_partition import CATEGORIES as PARTITION_CATEGORIES
from dwg_semantic.workflow.triage import triage_job


def add_triage_commands(sub):
    triage = sub.add_parser('triage', help='Group current evidence and decisions for consolidated review')
    triage.add_argument('job', type=Path)
    triage.add_argument('--from-report', type=Path)
    triage.add_argument('--output', type=Path)
    triage.add_argument('--markdown', action='store_true')
    triage.add_argument('--include-underside', action='store_true')
    schema = sub.add_parser('schema', help='Show validated decision paths and patch examples')
    schema.add_argument('section', nargs='?', default='all', choices=('all', *SECTIONS))
    schema.add_argument('--json', action='store_true')
    schema.add_argument('--job', type=Path, help='Fill the patch envelope from the current job')
    profile = sub.add_parser('profile', help='Reuse reviewed layer conventions in source-bound drafts')
    profile_actions = profile.add_subparsers(dest='profile_action', required=True)
    export = profile_actions.add_parser('export', help='Export reusable conventions from reviewed decisions')
    export.add_argument('job', type=Path)
    export.add_argument('--output', type=Path, required=True)
    export.add_argument('--name')
    apply_profile = profile_actions.add_parser('apply', help='Match conventions to the current job triage')
    apply_profile.add_argument('job', type=Path)
    apply_profile.add_argument('--profile', type=Path, required=True)
    apply_profile.add_argument('--triage', type=Path, required=True)
    apply_profile.add_argument('--include-material-partition', action='store_true')
    apply_profile.add_argument('--reason')
    apply_profile.add_argument('--output-patch', type=Path)
    apply_profile.add_argument('--summary', action='store_true')
    profile_mode = apply_profile.add_mutually_exclusive_group()
    profile_mode.add_argument('--dry-run', action='store_true')
    profile_mode.add_argument('--apply', action='store_true')
    batch = sub.add_parser('batch-decide', help='Expand explicitly selected candidates into audited edits')
    selection = batch.add_mutually_exclusive_group()
    selection.add_argument('--triage', type=Path)
    selection.add_argument('--from-report', type=Path)
    batch.add_argument('--layer')
    batch.add_argument('--instance-path')
    batch.add_argument('--family')
    batch.add_argument('--candidate-ids-file', type=Path)
    batch.add_argument('--source-ids-file', type=Path, help='Exact placed source IDs for dispose-unmodeled-remainder')
    action = batch.add_mutually_exclusive_group(required=True)
    action.add_argument('--action', choices=ACTIONS)
    action.add_argument('--plan', type=Path)
    batch.add_argument('--role', choices=sorted(ROLE_CHOICES))
    batch.add_argument('--material', choices=sorted(ROLE_CHOICES - {'reference', 'exclude', 'opening'}))
    batch.add_argument('--primary-source-layer')
    batch.add_argument('--lintel-primary-source-layer')
    batch.add_argument('--priority-categories', nargs='+', choices=sorted(PARTITION_CATEGORIES))
    batch.add_argument('--slab-system-id')
    for option in ('min-thickness', 'max-thickness', 'sill', 'head', 'thickness', 'base-z', 'height'):
        batch.add_argument('--' + option + '-mm', type=float)
    underside = sub.add_parser('underside-project', help='Bind reviewed height-only projections to actual roof regions')
    underside.add_argument('--triage', type=Path)
    observation = underside.add_mutually_exclusive_group()
    observation.add_argument('--underside-draft', type=Path)
    observation.add_argument('--from-review', type=Path)
    underside.add_argument('--all-resolvable', action='store_true')
    underside.add_argument('--group-ids', action='extend', nargs='+')
    underside.add_argument('--target-slab-system')
    underside.add_argument('--roof-component-ids', action='extend', nargs='+')
    underside.add_argument('--boundary-reference-only', action='extend', nargs='+')
    for parser in (batch, underside):
        parser.add_argument('job', type=Path)
        parser.add_argument('--cluster', action='append', default=[],
                            help='Triage cluster ID. select-plan-domain takes one CL-DOMAIN ID.')
        parser.add_argument('--reason')
        parser.add_argument('--source-basis')
        parser.add_argument('--output-patch', type=Path)
        modes = parser.add_mutually_exclusive_group()
        modes.add_argument('--dry-run', action='store_true')
        modes.add_argument('--apply', action='store_true')


def run_triage_command(args):
    if args.command == 'triage':
        return triage_job(args.job, from_report=args.from_report, output=args.output,
                          summary=args.summary, markdown=args.markdown, include_underside=args.include_underside)
    if args.command == 'schema':
        sections = catalog(args.section, job=args.job)
        return sections if args.json else render_schema(args.section, sections)
    if args.command == 'batch-decide':
        return batch_decide(args)
    if args.command == 'profile':
        if args.profile_action == 'export':
            return export_firm_profile(args.job, args.output, name=args.name)
        return apply_firm_profile(args.job, args.profile, args.triage, output_patch=args.output_patch,
                                  apply=args.apply, dry_run=args.dry_run, summary=args.summary,
                                  include_material_partition=args.include_material_partition, reason=args.reason)
    return underside_project(args)
