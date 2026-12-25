"""Executable proposal/choice template. Uses sibling runtime; never edits a job."""
from copy import deepcopy
from pathlib import Path
import argparse
import json
import time


def load_context(job):
    from dwg_semantic.job_context import load_report_context
    from dwg_semantic.workflow_io import _source_freshness, WorkflowError
    context = load_report_context(job, require_decisions=True)
    issues = _source_freshness(context['document'])
    if issues:
        raise WorkflowError('Source/reference bytes changed: '+str(issues))
    return context


def prepare(job, draft_path, report_path, selections=None):
    from dwg_semantic.source_report_reuse import read_report
    from dwg_semantic.workflow_io import _read, WorkflowError, digest_file
    from dwg_semantic.data_contract import resolve_candidate_ref, candidate_records, finite_number
    draft = _read(Path(draft_path))
    underside = draft.get('schema') == 'dwg-underside-decision-draft-v1'
    context = load_context(job)
    if underside:
        from dwg_semantic.underside_preflight import draft_patch
        directory = Path(draft['report_directory'])
        result = read_report(context, directory/'underside-result.json' if draft.get('binding_kind') else directory,
                             _underside_only=bool(draft.get('binding_kind')))
        original = _read(directory/'underside-draft.json')
    else:
        from dwg_semantic.candidate_review import draft_patch
        directory = Path(report_path or Path(draft_path).parent)
        result = read_report(context, directory)
        original = _read(directory/'decision-draft.json')
    if draft != original:
        raise WorkflowError('Use the original bound draft; edit generated choices through edit-decisions.')
    check = deepcopy(draft)
    for row in check['entries']:
        row['selected'] = False
    draft_patch(context, check)  # Existing source/runtime/input/artifact checks, no geometry.
    chosen = selections or {'entries': []}
    if not isinstance(chosen, dict) or not isinstance(chosen.get('entries'), list) or any(not isinstance(r, dict) for r in chosen['entries']):
        raise WorkflowError('Selections require an entries array of exact objects.')
    if selections and (chosen.get('source_version_sha256') != draft['source_version_sha256'] or
            chosen.get('expected_decisions_file_sha256') != digest_file(Path(job)/'decisions.json')):
        raise WorkflowError('Selection source/version or decisions changed; regenerate the selection template.')
    choices = deepcopy(draft)
    choices['reason'] = chosen.get('reason')
    issues = []
    used = set()
    rows = candidate_records(result.get('classification', context['classification']))
    from dwg_semantic.modeling import model_entities, entity_key
    sources = {entity_key(r): r for r in model_entities(context['document'])}
    for entry in choices['entries']:
        identity = entry.get('candidate_ref') if not underside else {'id': entry['id'], 'kind': entry['kind']}
        matches = [r for r in chosen.get('entries', []) if
                   (r.get('candidate_ref') if not underside else {'id': r.get('id'), 'kind': r.get('kind')}) == identity]
        if len(matches) > 1:
            raise WorkflowError('Duplicate exact selection: '+str(identity))
        selected = matches[0] if matches else {}
        if not isinstance(selected.get('decision', {}), dict):
            raise WorkflowError('decision must be a schema-specific object.')
        allowed = {'id', 'kind', 'selected', 'decision'} if underside else {'candidate_ref', 'selected', 'decision'}
        if set(selected) - allowed:
            raise WorkflowError('Only exact selectors, selected and decision may be supplied.')
        if matches:
            used.add(id(selected))
        if 'selected' in selected and type(selected['selected']) is not bool:
            raise WorkflowError('selected must be an explicit boolean')
        entry['selected'] = selected.get('selected', False)
        known = {}
        if not underside:
            try:
                candidate = resolve_candidate_ref(rows, entry['candidate_ref'])
            except WorkflowError:
                if entry['selected']:
                    raise
                issues.append({'ref': identity, 'code':'candidate_unavailable_or_ambiguous',
                               'next_action':'Keep evidence pending; do not infer an ID or material role.'})
                continue
            override = context['decisions'].get('object_overrides', {}).get(candidate.get('id'), {})
            known.update({k: deepcopy(v) for k, v in override.items()
                          if k not in ('footprint_confirmed', 'selected', 'approved') and v is not None})
            entry['decision'].update(deepcopy(known))
            for field in ('category', 'primary_source_layer', 'base_z_mm', 'height_mm', 'reason'):
                value = override.get(field)
                configs = []
                for key in entry.get('source_entity_ids', []):
                    source = sources.get(key, {})
                    config = {**context['decisions'].get('layer_mapping', {}).get(source.get('layer'), {}),
                              **context['decisions'].get('object_overrides', {}).get(key, {})}
                    configs.append(config)
                if value is None and field in ('base_z_mm', 'height_mm') and configs and all(
                        c.get(field) is not None and c.get('category') == candidate.get('category') for c in configs):
                    values = [c[field] for c in configs]
                    if all(v == values[0] for v in values):
                        value = values[0]
                    else:
                        issues.append({'ref': identity, 'field': field, 'code': 'conflict'})
                if field in ('base_z_mm', 'height_mm') and (not finite_number(value) or field == 'height_mm' and value <= 0):
                    value = None
                if value is not None:
                    known[field] = value
        elif entry['kind'] == 'projection':
            refs = selected.get('decision', {}).get('roof_component_ids', [])
            regions = [r for r in result['underside']['roof_regions'] if r['ref'] in refs]
            if refs and len(regions) == len(refs) and len({r['bottom_z_mm'] for r in regions}) == 1:
                known = {'roof_component_ids': refs, 'cap_z_mm': regions[0]['bottom_z_mm'],
                         'source_entity_ids': sorted({s for r in regions for s in r['source_entity_ids']})}
            elif refs:
                issues.append({'ref': identity, 'field': 'roof_component_ids', 'code': 'missing_or_height_conflict'})
        # Never infer footprint_confirmed, selected, approved, source role or a new dimension.
        for field, value in known.items():
            if entry['decision'].get(field) is None or entry['decision'].get(field) == []:
                entry['decision'][field] = deepcopy(value)
        supplied = selected.get('decision', {})
        if not isinstance(supplied, dict) or set(supplied) - set(entry['decision']):
            raise WorkflowError('Use the original schema decision fields; value/decision are not interchangeable.')
        for field, value in supplied.items():
            if field in known and value != known[field] and field != 'reason':
                issues.append({'ref': identity, 'field': field, 'code': 'existing_value_preserved'})
                continue
            entry['decision'][field] = deepcopy(value)
        required = (entry.get('required_for_material', []) if entry['decision'].get('category') not in ('reference', 'exclude')
                    else ['category', 'reason']) if not underside else list(entry['decision'])
        missing = [k for k in required if entry['decision'].get(k) is None or entry['decision'].get(k) == []]
        if missing:
            issues.append({'ref': identity, 'code': 'missing', 'fields': missing})
    if len(used) != len(chosen.get('entries', [])):
        raise WorkflowError('Selection is absent, ambiguous or lacks an exact typed reference.')
    if any(e['selected'] for e in choices['entries']):
        try:
            draft_patch(context, choices)
        except WorkflowError as error:
            issues.append({'code': 'selected_choices_incomplete', 'detail': str(error)})
    template = {'source_version_sha256': draft['source_version_sha256'],
                'expected_decisions_file_sha256': digest_file(Path(job)/'decisions.json'),
                'reason': None, 'entries': []}
    return choices, template, issues, context


def present(job, report_path, proposal, bounds=None):
    from dwg_semantic.source_report_reuse import read_report
    from dwg_semantic.data_contract import candidate_records, resolve_candidate_ref, finite_number
    from dwg_semantic.workflow_io import WorkflowError
    from dwg_semantic.wall_under_roof import _projection_shape
    from dwg_semantic.source_map import svg_map, png_map
    context = load_context(job)
    report = read_report(context, report_path)
    if proposal.get('schema') != 'dwg-review-proposal-v1' or proposal.get('source_version_sha256') != context['view']['source_version_sha256']:
        raise WorkflowError('Proposal requires this job source version and explicit proposal schema.')
    if proposal.get('expected_input_file_hashes') != context['view']['file_hashes']:
        raise WorkflowError('Proposal input/intent changed; use current job inputs.')
    from dwg_semantic.modeling import model_entities, entity_key
    sources = {entity_key(r) for r in model_entities(context['document'])}
    candidates = candidate_records(report['classification'])
    entries = []
    proposed = deepcopy(proposal.get('entries', []))
    for system in proposal.get('slabs', {}).get('systems', []):
        reason = 'Explicit supplied slab proposal; not approved or native QA'
        proposed.append({'label': str(system['id'])+'/extent', 'footprint': system['extent'],
                         'source_entity_ids': system['source_entity_ids'], 'reason': reason})
        for opening in system.get('openings', []):
            proposed.append({'label': str(system['id'])+'/'+str(opening['id']), 'footprint': opening['footprint'],
                             'source_entity_ids': opening['source_entity_ids'], 'reason': reason, 'opening_display': True})
    for row in proposed:
        ids = row.get('source_entity_ids')
        if not isinstance(ids, list) or not ids or not set(ids) <= sources or not str(row.get('reason') or '').strip():
            raise WorkflowError('Every proposal needs exact current sources and an explicit proposal reason.')
        if row.get('candidate_ref'):
            candidate = resolve_candidate_ref(candidates, row['candidate_ref'])
            if candidate.get('footprint') != row['footprint'] or candidate.get('source_entity_ids') != ids:
                raise WorkflowError('Typed candidate geometry/source may not be replaced by a proposal.')
        shape = _projection_shape(row['footprint'])
        if not shape.is_valid or shape.is_empty:
            raise WorkflowError('Invalid/incomplete contour; retain evidence for interpretation, do not repair/fill it.')
        entries.append({'id': row['label'], 'kind': 'gap' if row.get('opening_display') else 'candidate', 'shape': shape})
    if not entries:
        raise WorkflowError('Supply explicit known proposal contours; no automatic perimeter inference.')
    if bounds is None:
        b = [e['shape'].bounds for e in entries]
        bounds = [min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b)]
        pad = max(bounds[2]-bounds[0], bounds[3]-bounds[1], 1)*.04
        bounds = [bounds[0]-pad, bounds[1]-pad, bounds[2]+pad, bounds[3]+pad]
    if len(bounds) != 4 or not all(finite_number(x) for x in bounds) or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        raise WorkflowError('Use finite increasing map bounds.')
    meta = {'bounds_mm': bounds, 'source_sha256': context['document']['intake']['source_sha256'],
            'input_file_hashes': context['view']['file_hashes'], 'material_evidence_state': 'PROPOSAL_ONLY',
            'notes': ['PROPOSAL ONLY. No approval or native QA.', 'Red gap style denotes supplied opening proposals, not detected defects.',
                      'Known contours only; unresolved roles remain pending.'],
            'counts': {kind:sum(e['kind']==kind for e in entries) for kind in ('candidate','gap')}, 'approval_granted': False, 'native_validation_performed': False}
    return entries, meta, svg_map(entries, meta), png_map


def main():
    # Use the existing portable bootstrap, preserving dependency/runtime resolution.
    import dwg_to_skp  # noqa: F401
    from dwg_semantic.workflow_io import _read, _write, WorkflowError
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['choices', 'present'])
    parser.add_argument('job', type=Path)
    parser.add_argument('--draft', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--selections', type=Path)
    parser.add_argument('--proposal', type=Path)
    parser.add_argument('--slabs-json', type=Path, help='Explicit manual slab proposal; preserve supplied extent and opening contours')
    parser.add_argument('--candidate-ref', type=json.loads, action='append', default=[])
    parser.add_argument('--bounds', nargs=4, type=float)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    started = time.perf_counter()
    try:
        if args.output.exists() or args.output.resolve() == args.job.resolve():
            raise WorkflowError('Use a new output directory; original drafts and job files are never overwritten.')
        if args.operation == 'choices':
            if args.draft is None:
                raise WorkflowError('choices requires --draft')
            choices, template, issues, context = prepare(args.job, args.draft, args.report,
                _read(args.selections) if args.selections else None)
            files = {'choices.json': choices, 'selection-template.json': template,
                     'proposal-template.json': {'schema':'dwg-review-proposal-v1',
                         'source_version_sha256':context['view']['source_version_sha256'],
                         'expected_input_file_hashes':context['view']['file_hashes'], 'entries':[]},
                     'issues.json': {'issues': issues, 'approval_granted': False}}
        else:
            if args.report is None or not (args.proposal or args.slabs_json or args.candidate_ref):
                raise WorkflowError('present requires --report and explicit --proposal/--slabs-json/--candidate-ref')
            context = load_context(args.job)
            proposal_bytes = args.proposal.read_bytes() if args.proposal else None
            proposal = _read(args.proposal) if args.proposal else {
                'schema':'dwg-review-proposal-v1', 'source_version_sha256':context['view']['source_version_sha256'],
                'expected_input_file_hashes':context['view']['file_hashes'], 'entries':[]}
            manual_bytes = args.slabs_json.read_bytes() if args.slabs_json else None
            if args.slabs_json:
                proposal['slabs'] = _read(args.slabs_json)
                proposal['manual_input'] = str(args.slabs_json.resolve())
            if args.candidate_ref:
                from dwg_semantic.source_report_reuse import read_report
                from dwg_semantic.data_contract import candidate_records, resolve_candidate_ref
                catalog = candidate_records(read_report(context, args.report)['classification'])
                for ref in args.candidate_ref:
                    row = resolve_candidate_ref(catalog, ref)
                    proposal['entries'].append({'candidate_ref':ref, 'label':str(row.get('id') or ref),
                        'footprint':row.get('footprint'), 'source_entity_ids':row.get('source_entity_ids'),
                        'reason':'Explicit typed candidate display only; role remains pending'})
            entries, meta, svg, png = present(args.job, args.report, proposal, args.bounds)
            context = load_context(args.job)
            files = {'proposal.json': proposal, 'evidence-map.json': meta}
            issues = []
        # Fresh snapshot check before publishing; no job sidecar or edit.
        current = load_context(args.job)
        if current['view']['file_hashes'] != context['view']['file_hashes']:
            raise WorkflowError('Job changed during preparation; no output published.')
        from dwg_semantic.source_report_reuse import read_report
        if args.operation == 'present':
            read_report(current, args.report)
            if args.proposal and args.proposal.read_bytes() != proposal_bytes:
                raise WorkflowError('Manual proposal changed; no output published.')
            if args.slabs_json and args.slabs_json.read_bytes() != manual_bytes:
                raise WorkflowError('Manual slab input changed; no output published.')
        else:
            directory = Path(choices.get('report_directory') or args.report or args.draft.parent)
            blocked = choices.get('binding_kind') == 'blocked_prepare_base'
            read_report(current, directory/'underside-result.json' if blocked else directory, _underside_only=blocked)
        args.output.mkdir(parents=True, exist_ok=False)
        for name, value in files.items():
            _write(args.output/name, value)
        if args.operation == 'present':
            (args.output/'evidence-map.svg').write_text(svg, encoding='utf-8')
            try:
                png(entries, meta, args.output/'evidence-map.png')
                meta['png_status'] = 'ready'
            except ImportError:
                meta['png_status'] = 'optional_matplotlib_unavailable'
            _write(args.output/'evidence-map.json', meta)
        print(json.dumps({'status': 'proposal_only', 'output': str(args.output.resolve()),
            'issue_count': len(issues), 'seconds': time.perf_counter()-started,
            'job_modified': False, 'approval_granted': False, 'native_validation_performed': False}))
        return 0
    except (WorkflowError, ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({'status': 'blocked', 'message': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
