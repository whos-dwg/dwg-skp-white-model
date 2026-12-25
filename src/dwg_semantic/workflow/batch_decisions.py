"""Generate source-bound decision patches from explicitly selected evidence."""

import json
from collections import Counter, defaultdict
from copy import copy, deepcopy
from pathlib import Path
from types import SimpleNamespace

from dwg_semantic.core.decision_edit import prepare_patch
from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import finite_number, json_sha256, raw_layer
from dwg_semantic.core.workflow_io import _read, _write, job_temporary_directory
from dwg_semantic.geometry.data_contract import check_context, require_ready
from dwg_semantic.geometry.intent_impact import patch_impact
from dwg_semantic.geometry.material_partition import CATEGORIES as PARTITION_CATEGORIES
from dwg_semantic.geometry.source_report_reuse import read_report
from dwg_semantic.geometry.underside_preflight import refine_partial_boundaries
from dwg_semantic.recognition.annotation_bindings import opening_height_targets
from dwg_semantic.recognition.candidate_contract import MATERIAL_KINDS, resolve_slab_ref, slab_references
from dwg_semantic.recognition.job_context import REPORT_INPUT_FILES, job_input_binding, load_report_context
from dwg_semantic.recognition.source_composites import COMPOSITE_FILE, contour_patch_recipe
from dwg_semantic.workflow.schema_catalog import ROLE_CHOICES, patch_envelope, set_edit
from dwg_semantic.workflow.source_review import edit_decisions
from dwg_semantic.workflow.triage import (
    LINKED_BLOCKERS, DISPOSITION_BLOCKERS, REMAINDER_BLOCKER, current_classification, current_inputs, fast_report,
    inventory, load_triage, locate_underside, read_underside_draft,
    review_underside, select_clusters, source_rows,
)


ACTIONS = ('select-material', 'mark-reference', 'set-role', 'exclude-scheme', 'select-plan-domain',
           'set-opening-height', 'bind-partial-boundary', 'dispose-blockers', 'set-material-partition',
           'stage-role', 'dispose-unmodeled-remainder')


def _context(args):
    job = Path(args.job).resolve()
    if args.apply and (job / 'approval.json').exists():
        raise WorkflowError('已核定工作請使用 revise。')
    if args.apply and not (args.reason or '').strip():
        raise WorkflowError('--apply 需要 --reason，記錄真人已確認的決策。')
    if not (args.apply or args.dry_run or args.output_patch):
        raise WorkflowError('請指定 --dry-run、--output-patch 或 --apply。')
    context = load_report_context(job, require_decisions=True)
    current_inputs(context)
    return context


def _reason(args):
    return ' | '.join(s.strip() for s in (args.reason, args.source_basis) if s and s.strip())


def _finish(context, args, edits, ids, *, roof=False, skipped=(), rows=(), clusters=(), contours=None,
            selection=None, operations=(), return_patch=False):
    if not edits:
        raise WorkflowError('所選證據沒有可產生的決策；請檢查來源群組及參數。')
    if args.output_patch and not _reason(args):
        raise WorkflowError('--output-patch 需要 --reason 或 --source-basis。')
    source = context['document']['intake']['source_sha256']
    expected = context['view']['file_hashes']['decisions.json']
    binding = job_input_binding(context)
    patch = patch_envelope(source, expected, _reason(args) or 'Draft preview of explicit selections', edits)
    patch['job_input_binding'] = binding
    is_batch = getattr(args, 'command', None) == 'batch-decide'
    if is_batch:
        patch['selection'] = selection
        if operations:
            patch['batch_operations'] = operations
    edited, changes = prepare_patch(context['decisions'], patch, source_sha256=source,
                                     decisions_file_sha256=expected, job_input_binding=binding)
    if contours:
        patch['source_composites'] = contours
    composites = contour_patch_recipe(context, edited, patch)
    model = Path(context['job']) / 'model.plan.json'
    checked = check_context({**context, 'decisions': edited}, payload=_read(model) if model.is_file() else None,
                            composites=composites)
    require_ready({**checked, 'issues': [row for row in checked['issues'] if row['state'] == 'error']})
    if roof:
        _validate_roof(context, edited)
    current_inputs(context)
    result = {'status': 'decision_patch_preview', 'target_count': len(ids),
              'target_ids': sorted(ids), 'skipped_group_ids': sorted(skipped),
              'changed_path_count': sum(row['changed'] for row in changes),
              'pending_issue_count': sum(row['state'] == 'pending' for row in checked['issues']),
              'approval_granted': False, 'job_inputs_modified': False}
    if return_patch:
        result['patch'] = patch
    if args.dry_run or (getattr(args, 'summary', False) and not args.apply):
        result['change_impact'] = patch_impact(context['job'], context['decisions'], edited, changes)
    if contours:
        result['source_composites_count'] = len(contours)
        result['source_composites_file'] = str(Path(context['job']) / COMPOSITE_FILE)
    if args.output_patch:
        path = Path(args.output_patch).resolve()
        if path.parent == Path(context['job']) and path.name in REPORT_INPUT_FILES:
            raise WorkflowError('--output-patch 請使用獨立檔名，避免與工作輸入衝突。')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8') as stream:
            json.dump(patch, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write('\n')
        result['patch_file'] = str(path)
    if args.apply:
        with job_temporary_directory(context['job'], prefix='dwg-batch-decision-') as directory:
            path = directory / 'patch.json'
            _write(path, patch)
            result.update(edit_decisions(context['job'], path, _bound_context=context), job_inputs_modified=True)
    if is_batch:
        result['source_ids'] = patch['selection']['source_ids']
        if args.summary:
            sources = source_rows(context)
            layers = Counter(row['effective_layer'] or 'unknown' for row in rows)
            candidate_sources = {key for row in rows for key in row['source_ids']}
            layers.update(raw_layer(sources[key], 'effective') for key in selection['source_ids']
                          if key not in candidate_sources)
            return _batch_summary(result, args, rows, clusters, layers, selection, context['job'], operations)
    return result


def _count_summary(counts):
    top = dict(counts.most_common(8))
    return {'counts': top, 'other_count': counts.total() - sum(top.values())}


def _batch_summary(result, args, rows, clusters, layers, selection, job, operations):
    detail = {'target_ids', 'source_ids', 'skipped_group_ids', 'change_impact', 'patch_impact'}
    impact = result.get('patch_impact') or result['change_impact']
    candidates, sources = selection['candidate_ids'], selection['source_ids']
    sample_candidates = candidates[:10 - min(5, len(sources))]
    sample_sources = sources[:10 - len(sample_candidates)]
    actions = defaultdict(set)
    for operation in operations:
        actions[operation['action']].update(operation['target_ids'])
    return {**{k: v for k, v in result.items() if k not in detail},
            'patch_target': str(Path(job) / 'decisions.json'),
            'counts_by_action': {key: len(ids) for key, ids in actions.items()}
            if operations else {args.action: result['target_count']},
            'counts_by_cluster': _count_summary(Counter({r['cluster_id']: r['count'] for r in clusters})),
            'counts_by_layer': _count_summary(layers),
            'counts_by_family': _count_summary(Counter(row['family'] for row in rows)),
            'source_count': len(sources),
            'sample_candidate_ids': sample_candidates, 'sample_source_ids': sample_sources,
            'truncated_count': len(candidates) + len(sources) - len(sample_candidates) - len(sample_sources),
            'change_impact': {**{k: v for k, v in impact.items() if k != 'changes'},
                              'changed_paths_by_kind': dict(Counter(row['kind'] for row in impact['changes']))}}


def _explicit_ids(path, option='--candidate-ids-file'):
    value = _read(Path(path))
    if not isinstance(value, list) or not value or any(not isinstance(k, str) or not k.strip() for k in value):
        raise WorkflowError(option + ' 需要非空 JSON 字串清單。')
    return set(value)


def _filter_candidates(rows, args):
    exact = _explicit_ids(args.candidate_ids_file) if args.candidate_ids_file else getattr(args, 'candidate_ids', None)
    if exact is not None and exact - rows.keys():
        raise WorkflowError('候選 ID 不存在：' + ', '.join(sorted(exact - rows.keys())))
    lower, upper = args.min_thickness_mm, args.max_thickness_mm
    if (any(v is not None and (not finite_number(v) or v < 0) for v in (lower, upper))
            or lower is not None and upper is not None and lower > upper):
        raise WorkflowError('厚度範圍無效。')
    rows = [r for r in rows.values()
            if (exact is None or r['id'] in exact)
            and (args.layer is None or r['effective_layer'] == args.layer)
            and (args.family is None or args.family in (r['family'], r['kind']))
            and (args.instance_path is None or r['instance_path'] == args.instance_path or
                 r['instance_path'].startswith(args.instance_path.rstrip('/') + '/'))
            and (lower is None or r['size_mm'] is not None and lower <= r['size_mm'])
            and (upper is None or r['size_mm'] is not None and r['size_mm'] <= upper)]
    if exact is not None and exact != {r['id'] for r in rows}:
        raise WorkflowError('明示候選 ID 與其他篩選條件不符。')
    if not rows:
        raise WorkflowError('沒有符合篩選的候選。')
    if exact is None and len({(r['kind'], r['family']) for r in rows}) != 1:
        raise WorkflowError('條件涵蓋多個構件家族；請選同質群組或使用精確候選 ID 清單。')
    return rows


def _candidate_selection(context, args, snapshot):
    plan_operation = getattr(args, 'plan_operation', False)
    if args.triage and (args.cluster or not plan_operation):
        data = snapshot['triage']
        if any(getattr(args, arg) is not None for arg in ('layer', 'family', 'instance_path',
                                                         'min_thickness_mm', 'max_thickness_mm',
                                                         'candidate_ids_file', 'candidate_ids')):
            raise WorkflowError('triage 群組與來源報告篩選請分別使用。')
        kinds = {'scheme'} if args.action == 'exclude-scheme' else {'candidate', 'scheme', 'blocker'}
        if args.action == 'set-opening-height':
            kinds.add('vertical')
        clusters = select_clusters(data, args.cluster, kinds)
        if any(r['kind'] in {'blocker', 'vertical'} and (r['code'] not in LINKED_BLOCKERS or not r.get('candidate_ids')
                or r.get('evidence_state') == 'stale') for r in clusters):
            raise WorkflowError('阻擋群組需要當版且可唯一定位的候選。')
        ids = {key for r in clusters for key in r['candidate_ids']}
        rows = snapshot['inventory']
        if ids - rows.keys():
            raise WorkflowError('群組含目前分類中不存在的候選，請重取 inspect 分類與 triage。')
        if not ids:
            raise WorkflowError('群組沒有可編修的精確候選。')
        return [rows[key] for key in sorted(ids)], clusters
    if args.cluster:
        raise WorkflowError('--cluster 需要 --triage。')
    if not args.from_report and not (args.triage and plan_operation):
        raise WorkflowError('候選動作需要 --triage 或 --from-report。')
    if args.action == 'exclude-scheme' and not (args.candidate_ids_file or args.candidate_ids or args.instance_path):
        raise WorkflowError('來源方案需要明示放置實例範圍或精確候選 ID。')
    if not any(v is not None for v in (args.layer, args.instance_path, args.family, args.min_thickness_mm,
                                       args.max_thickness_mm, args.candidate_ids_file, args.candidate_ids)):
        raise WorkflowError('--from-report 需要至少一項明確篩選。')
    return sorted(_filter_candidates(snapshot['inventory'], args), key=lambda r: r['id']), []


def _primary_layer(context, row, requested, sources):
    policy = context['decisions'].get('source_tag_policy', 'effective')
    layers = {raw_layer(sources[k], policy) for k in row['source_ids'] if k in sources}
    if requested is not None:
        if requested not in layers:
            raise WorkflowError('主要 Tag 必須屬於候選的來源圖層：' + row['id'])
        return requested
    if len(layers) == 1:
        return next(iter(layers))
    raise WorkflowError('多圖層候選需要 --primary-source-layer：' + row['id'])


def _candidate_edits(context, args, rows):
    reason = _reason(args) or 'Draft preview of explicit candidate choice'
    role = args.material or args.role
    if args.material and args.role and args.role != args.material:
        raise WorkflowError('--role 與 --material 需要相同的白模用途。')
    if args.action == 'select-material' and role in (None, 'reference', 'exclude', 'opening'):
        raise WorkflowError('select-material 需要明確 --material 實體用途。')
    if args.action == 'set-role' and role is None:
        raise WorkflowError('set-role 需要 --role。')
    if args.action in ('mark-reference', 'exclude-scheme'):
        if role not in (None, 'reference'):
            raise WorkflowError('此動作將指定候選保留為 reference。')
        role = 'reference'
    adopted = {}
    if args.action == 'set-opening-height':
        if not (finite_number(args.sill_mm) and finite_number(args.head_mm) and args.head_mm > args.sill_mm):
            raise WorkflowError('開口需要有效 --sill-mm 及較大的 --head-mm。')
        adopted = {r['id']: r for r in opening_height_targets(context['document'], context['classification'],
                                                             context['decisions'], metadata_only=True)}
    if args.thickness_mm is not None and (not finite_number(args.thickness_mm) or args.thickness_mm <= 0):
        raise WorkflowError('--thickness-mm 必須大於零。')
    edits, contours = [], {}
    sources = source_rows(context)
    existing = {}
    if args.action == 'select-material' and any(row['kind'] == 'facade_unresolved_faces' for row in rows):
        recipe_file = Path(context['job']) / COMPOSITE_FILE
        if recipe_file.is_file():
            recipe = _read(recipe_file)
            existing = {row['id']: row for row in recipe.get('components', [])}
    for row in rows:
        key = row['id']
        fields = {}
        if args.action == 'set-opening-height':
            if adopted.get(key, {}).get('adoption_status') != 'adopted':
                raise WorkflowError('開口尚未採用；請先確認實體角色與淨空輪廓：' + key)
            fields = {'base_z_mm': args.sill_mm, 'height_mm': args.head_mm - args.sill_mm}
        elif role in {'reference', 'exclude'}:
            fields = {'category': role, 'reason': reason}
        else:
            contour = args.action == 'select-material' and row['kind'] == 'facade_unresolved_faces'
            if (role != row['family'] or not row['footprint'] or
                    not (contour or row['kind'] in MATERIAL_KINDS | {'door_assemblies'})):
                raise WorkflowError('此候選缺已確認可成材輪廓或用途不符；請補正式來源配方：' + key)
            if not (finite_number(args.base_z_mm) and finite_number(args.height_mm) and args.height_mm > 0):
                raise WorkflowError('材料採用需明確 --base-z-mm、正值 --height-mm 與來源依據。')
            if contour and (not row['source_ids'] or set(row['source_ids']) - sources.keys()):
                raise WorkflowError('補充輪廓需要精確置入來源 ID：' + key)
            fields = {'category': role, 'footprint_confirmed': True, 'reason': reason,
                      'primary_source_layer': _primary_layer(context, row, args.primary_source_layer, sources),
                      'base_z_mm': args.base_z_mm, 'height_mm': args.height_mm}
            if args.thickness_mm is not None:
                fields['thickness_mm'] = args.thickness_mm
            if contour:
                local = context['decisions'].get('object_overrides', {}).get(key, {})
                refs = local.get('material_candidate_refs')
                if refs:
                    if (not isinstance(refs, list) or len(refs) != 1 or not isinstance(refs[0], dict)
                            or refs[0].get('kind') != 'source_composite_materials'
                            or refs[0].get('id') not in existing):
                        raise WorkflowError('現有材料引用需要逐件確認：' + key)
                    component_id = refs[0]['id']
                else:
                    component_id = 'BATCH-CONTOUR:' + json_sha256(row['candidate_ref'])[:24]
                contours[key] = {**existing.get(component_id, {}), 'id': component_id, 'category': role,
                                 'source_entity_ids': row['source_ids'], 'footprint': row['footprint'],
                                 'source_layer': fields['primary_source_layer'], 'reason': reason}
                edits.extend(set_edit(['object_overrides', key, field], value) for field, value in {
                    'category': role, 'reason': reason,
                    'material_candidate_refs': [{'kind': 'source_composite_materials', 'id': component_id}],
                }.items())
                key = component_id
        if args.lintel_primary_source_layer is not None:
            if (not args.lintel_primary_source_layer.strip() or row['family'] != 'opening'
                    or role in {'reference', 'exclude'}
                    or args.action not in {'set-role', 'set-opening-height'}):
                raise WorkflowError('--lintel-primary-source-layer 需要採用的開口角色或高度決策。')
            fields['lintel_primary_source_layer'] = args.lintel_primary_source_layer
        edits.extend(set_edit(['object_overrides', key, field], value) for field, value in fields.items())
    return edits, contours


def _fresh_underside(context):
    with job_temporary_directory(context['job'], prefix='dwg-underside-') as temporary:
        path = temporary / 'report'
        fast_report(context, path, underside=True)
        return read_report(context, path)['underside']


def _partial_edits(context, diagnostics, ids, reason, edits, *, target=None):
    partial = defaultdict(set)
    for row in diagnostics.get('boundary_supports', []):
        if row['partial_boundary_support'] and not row['building_material_adopted']:
            partial[row['source_entity_id']].add(row['owner_ref']['system_id'])
    if ids - partial.keys() or (target and any(target not in partial[key] for key in ids)):
        raise WorkflowError('部分板界來源無效、已作為實體，或與明示作用板不符。')
    edits.extend(set_edit(['source_dispositions', key], {'status': 'reference', 'reason': reason})
                 for key in sorted(ids))
    return refine_partial_boundaries(context['decisions'], diagnostics, ids, edits, reason)


def _remainder_edits(context, args, snapshot):
    if (not args.triage or not (args.reason or '').strip()
            or any(getattr(args, key) is not None for key in
                   (SELECTORS - {'layer', 'source_ids'}) | (PARAMETERS - {'source_basis'}) | {'candidate_ids_file'})
            or not any((args.cluster, args.layer, args.source_ids_file, args.source_ids))):
        raise WorkflowError('dispose-unmodeled-remainder 需要 --triage、明示群組／圖層／來源 ID 及 --reason。')
    triage = snapshot['triage']
    clusters = select_clusters(triage, args.cluster, {'blocker'}) if args.cluster else []
    eligible = [row for row in clusters or triage['clusters']
                if row.get('code') == REMAINDER_BLOCKER and row.get('remainder_source_ids')
                and row.get('evidence_state') in {'current', 'source_report'}]
    if clusters and eligible != clusters:
        raise WorkflowError('群組缺當版部分成材來源的覆蓋證據。')
    sources = source_rows(context)
    ids = {key for row in eligible for key in row['remainder_source_ids'] if key in sources
           and (args.layer is None or raw_layer(sources[key], 'effective') == args.layer)}
    exact = _explicit_ids(args.source_ids_file, '--source-ids-file') if args.source_ids_file else args.source_ids
    if exact is not None:
        if exact - ids:
            raise WorkflowError('明示來源 ID 超出當版未建模餘段的篩選範圍。')
        ids = exact
    if not ids:
        raise WorkflowError('沒有符合篩選的未建模餘段。')
    declaration = {'status': 'reference', 'scope': 'unmodeled_remainder', 'reason': _reason(args)}
    edits = [set_edit(['source_dispositions', key], declaration) for key in sorted(ids)]
    return edits, [], clusters, {}, ids


def plan_domain_exclusion_reason(domain_id):
    return f'保留 {domain_id}，其餘平面圖域來源作為參考'


def _select_plan_domain(context, args, snapshot):
    if (not args.triage or args.source_ids_file or args.source_ids is not None
            or any(getattr(args, key) is not None for key in SELECTORS | (PARAMETERS - {'source_basis'}) | {'candidate_ids_file'})):
        raise WorkflowError('select-plan-domain 需要 --triage 與單一平面圖域 --cluster。')
    selected = select_clusters(snapshot['triage'], args.cluster, {'plan_domain'})
    if len(selected) != 1:
        raise WorkflowError('select-plan-domain 每次只能選擇一個平面圖域。')
    domain = selected[0]
    others = [row for row in snapshot['triage']['clusters']
              if row['kind'] == 'plan_domain' and row['cluster_id'] != domain['cluster_id']]
    selected_ids = set(domain['source_ids'])
    ids = {key for row in others for key in row['source_ids']}
    if not selected_ids or not ids or selected_ids & ids or (ids | selected_ids) - source_rows(context).keys():
        raise WorkflowError('圖域缺少互不重疊的當版來源 ID，請重新辨識與執行 triage。')
    # An adopted candidate can override its leaf roles. Disposition therefore
    # also applies to exact candidates supported wholly by the other domains.
    rows = [row for row in snapshot['inventory'].values()
            if row['id'] not in ids and row['source_ids'] and set(row['source_ids']) <= ids]
    reason = plan_domain_exclusion_reason(domain['plan_domain_id'])
    if _reason(args):
        reason += ' | ' + _reason(args)
    edits = [set_edit(['object_overrides', key, field], value)
             for key in sorted(ids | {row['id'] for row in rows})
             for field, value in {'category': 'reference', 'reason': reason}.items()]
    return edits, rows, selected, {}, ids


def _batch_operation(context, args, snapshot):
    filters = any(getattr(args, key) is not None for key in SELECTORS | {'candidate_ids_file'})
    if args.action == 'dispose-unmodeled-remainder':
        return _remainder_edits(context, args, snapshot)
    if args.action == 'select-plan-domain':
        return _select_plan_domain(context, args, snapshot)
    if args.action == 'stage-role':
        return _stage_role(context, args, snapshot)
    if args.source_ids_file or args.source_ids is not None:
        raise WorkflowError('來源 ID 篩選適用於 dispose-unmodeled-remainder。')
    if args.action == 'set-material-partition':
        if args.cluster or filters or not args.reason or not args.reason.strip() or not args.priority_categories:
            raise WorkflowError('set-material-partition 需要明示 --priority-categories 及 --reason。')
        priority = args.priority_categories
        if (not isinstance(priority, list) or any(not isinstance(value, str) for value in priority)
                or len(priority) != len(set(priority)) or not set(priority) <= PARTITION_CATEGORIES):
            raise WorkflowError('材料優先序須為不重複的支援材料清單。')
        fields = {'enabled': True, 'priority_categories': priority, 'reason': _reason(args)}
        return [set_edit(['material_partition', field], value) for field, value in fields.items()], [], [], {}, set()
    if args.action == 'dispose-blockers':
        if filters or not args.triage or args.role not in {'reference', 'exclude'} or not _reason(args):
            raise WorkflowError('dispose-blockers 需要 --triage、--cluster、--role reference|exclude 及確認理由。')
        clusters = select_clusters(snapshot['triage'], args.cluster, {'blocker'})
        if any(row['code'] not in DISPOSITION_BLOCKERS or not row.get('disposition_target_ids')
               or row.get('evidence_state') == 'stale' for row in clusters):
            raise WorkflowError('阻擋群組缺當版精確處置 ID，或不支援此動作。')
        ids = {key for row in clusters for key in row['disposition_target_ids']}
        inventory_rows = snapshot['inventory']
        rows = [inventory_rows[key] for key in sorted(ids & inventory_rows.keys())]
        direct = ids - inventory_rows.keys()
        edits = [set_edit(['object_overrides', key, field], value) for key in sorted(ids)
                 for field, value in {'category': args.role, 'reason': _reason(args)}.items()]
        return edits, rows, clusters, {}, direct
    if args.action != 'bind-partial-boundary':
        rows, clusters = _candidate_selection(context, args, snapshot)
        edits, contours = _candidate_edits(context, args, rows)
        return edits, rows, clusters, contours, set()
    use_clusters = args.triage and (args.cluster or not getattr(args, 'plan_operation', False))
    if (args.family or args.instance_path or args.min_thickness_mm is not None or args.max_thickness_mm is not None
            or (use_clusters and filters) or (args.from_report and args.cluster)):
        raise WorkflowError('部分板界請選群組，或以來源報告的圖層及精確來源 ID 篩選。')
    clusters = []
    if use_clusters:
        data = snapshot['triage']
        clusters = select_clusters(data, args.cluster, {'partial_boundary'})
        diagnostics = data['underside_diagnostics']
        ids = {key for row in clusters for key in row['source_ids']}
    else:
        diagnostics = (snapshot['triage']['underside_diagnostics'] if args.triage else
                       snapshot.get('report', {}).get('underside'))
        if not diagnostics or not any((args.layer, args.candidate_ids_file, args.candidate_ids, args.slab_system_id)):
            raise WorkflowError('部分板界需有效 --underside 報告與圖層、作用板或精確來源 ID 篩選。')
        sources = source_rows(context)
        ids = {row['source_entity_id'] for row in diagnostics['boundary_supports']
               if row['partial_boundary_support'] and not row['building_material_adopted']
               and (args.slab_system_id is None or row['owner_ref']['system_id'] == args.slab_system_id)
               and (args.layer is None or raw_layer(sources[row['source_entity_id']], 'effective') == args.layer)}
        if args.candidate_ids_file or args.candidate_ids:
            exact = _explicit_ids(args.candidate_ids_file) if args.candidate_ids_file else args.candidate_ids
            if exact - ids:
                raise WorkflowError('部分板界明示 ID 超出篩選範圍。')
            ids = exact
    reason = _reason(args) or 'Draft preview of explicit partial boundary source role'
    edits = _partial_edits(context, diagnostics, ids, reason, [], target=args.slab_system_id)
    return edits, [], clusters, {}, ids


def _stage_role(context, args, snapshot):
    """Record a role on exact targets while leaving contour confirmation pending."""
    if not args.triage or args.role not in ROLE_CHOICES or not _reason(args):
        raise WorkflowError('stage-role 需要 --triage、角色及理由。')
    if args.source_ids_file or any(getattr(args, key) is not None for key in (SELECTORS - {'source_ids'}) | {
            'candidate_ids_file', 'material', 'primary_source_layer', 'thickness_mm', 'base_z_mm', 'height_mm',
            'slab_system_id', 'priority_categories'}):
        raise WorkflowError('stage-role 需要群組或決策計畫的精確來源 ID。')
    if args.source_ids is not None:
        if (args.cluster or args.role not in {'reference', 'exclude'}
                or any(value is not None for value in (args.sill_mm, args.head_mm, args.lintel_primary_source_layer))
                or args.source_ids - source_rows(context).keys()):
            raise WorkflowError('精確來源 stage-role 需要當版來源 ID、reference|exclude 角色及理由。')
        edits = [set_edit(['object_overrides', key, field], value) for key in sorted(args.source_ids)
                 for field, value in {'category': args.role, 'reason': _reason(args)}.items()]
        return edits, [], [], {}, args.source_ids
    clusters = select_clusters(snapshot['triage'], args.cluster, {'blocker', 'candidate'})
    if any(row.get('evidence_state') == 'stale' for row in clusters):
        raise WorkflowError('stage-role 需要當版群組。')
    direct_blockers = [row for row in clusters if row.get('code') in DISPOSITION_BLOCKERS]
    ids = {key for row in direct_blockers for key in row.get('disposition_target_ids', [])}
    if any(not row.get('disposition_target_ids') for row in direct_blockers):
        raise WorkflowError('stage-role 阻擋群組缺精確處置 ID。')
    candidates = snapshot['inventory']
    selected = [row['cluster_id'] for row in clusters if row.get('code') not in DISPOSITION_BLOCKERS]
    if selected:
        rows, _ = _candidate_selection(context, SimpleNamespace(**(vars(args) | {'cluster': selected})), snapshot)
        ids.update(row['id'] for row in rows)
    sources = source_rows(context)
    direct = ids - candidates.keys()
    rows = [candidates[key] for key in sorted(ids & candidates.keys())]
    if direct - sources.keys() or (args.role not in {'reference', 'exclude'}
                                   and any(row['family'] != args.role for row in rows)):
        raise WorkflowError('stage-role 目標缺精確來源或候選用途不符。')
    fields = {'category': args.role, 'reason': _reason(args)}
    if any(v is not None for v in (args.sill_mm, args.head_mm, args.lintel_primary_source_layer)):
        if (args.role != 'opening' or direct
                or not (finite_number(args.sill_mm) and finite_number(args.head_mm) and args.head_mm > args.sill_mm)):
            raise WorkflowError('stage-role 的開口尺寸需綁定開口候選並提供有效窗台及頂高。')
        fields.update(base_z_mm=args.sill_mm, height_mm=args.head_mm - args.sill_mm)
        if args.lintel_primary_source_layer is not None:
            fields['lintel_primary_source_layer'] = args.lintel_primary_source_layer
    edits = [set_edit(['object_overrides', key, field], value)
             for key in sorted(ids) for field, value in fields.items()]
    return edits, rows, clusters, {}, direct


SELECTORS = {'layer', 'family', 'instance_path', 'min_thickness_mm', 'max_thickness_mm', 'candidate_ids', 'source_ids'}
PARAMETERS = {'role', 'material', 'primary_source_layer', 'lintel_primary_source_layer', 'priority_categories',
              'slab_system_id', 'sill_mm', 'head_mm', 'thickness_mm', 'base_z_mm', 'height_mm', 'source_basis'}


def _operation_args(args, plan=None):
    args.candidate_ids = None
    args.source_ids = None
    if plan is None and not args.plan:
        return [args]
    if args.cluster or args.candidate_ids_file or args.source_ids_file or any(getattr(args, key) is not None for key in
                                                    (SELECTORS | PARAMETERS) - {'source_basis'}):
        raise WorkflowError('--plan 的選取與動作參數請放在各 operation。')
    if plan is None:
        plan = _read(args.plan)
    if isinstance(plan, dict) and not set(plan) - {'reason', 'operations'}:
        if 'reason' in plan and (not isinstance(plan['reason'], str) or not plan['reason'].strip()):
            raise WorkflowError('plan.reason 需要非空字串。')
        args.reason = args.reason or plan.get('reason')
        plan = plan.get('operations')
    if not isinstance(plan, list) or not plan:
        raise WorkflowError('--plan 需要非空 operations 清單。')
    operations = []
    for operation in plan:
        if not isinstance(operation, dict) or set(operation) - (SELECTORS | PARAMETERS | {
                'action', 'reason', 'clusters', 'selector'}):
            raise WorkflowError('plan operation 含不支援的欄位。')
        selector = operation.get('selector', {})
        if not isinstance(selector, dict) or set(selector) - SELECTORS or set(selector) & operation.keys():
            raise WorkflowError('plan selector 含未知或重複欄位。')
        fields = {**selector, **{key: value for key, value in operation.items() if key != 'selector'}}
        clusters = fields.pop('clusters', [])
        if (fields.get('action') not in ACTIONS or not isinstance(clusters, list) or
                any(not isinstance(key, str) or not key.strip() for key in clusters)):
            raise WorkflowError('plan operation 需要有效 action 及 clusters 格式。')
        for key in {'candidate_ids', 'source_ids'} & fields.keys():
            ids = fields[key]
            if not isinstance(ids, list) or not ids or any(not isinstance(k, str) or not k.strip() for k in ids):
                raise WorkflowError('plan operation 需要非空的精確 ID 清單：' + key)
            fields[key] = set(ids)
        for key in SELECTORS | PARAMETERS | {'reason'}:
            if key in fields and key not in {'candidate_ids', 'source_ids', 'priority_categories'} and not key.endswith('_mm'):
                if not isinstance(fields[key], str) or not fields[key].strip():
                    raise WorkflowError('plan operation 欄位需要非空字串：' + key)
        for key in ('role', 'material'):
            if key in fields and fields[key] not in ROLE_CHOICES:
                raise WorkflowError('不支援的用途：' + fields[key])
        operations.append(copy(args))
        vars(operations[-1]).update(fields, cluster=clusters, plan_operation=True)
    if not args.reason and all(op.reason for op in operations):
        args.reason = ' | '.join(dict.fromkeys(op.reason for op in operations))
    return operations


def batch_decide(args):
    operations = _operation_args(args)
    context = _context(args)
    snapshot = {}
    if args.triage:
        snapshot.update(triage=load_triage(context, args.triage),
                        inventory=inventory(context, current_classification(context)))
    elif args.from_report:
        path = Path(args.from_report).resolve()
        report = read_report(context, path)
        directory = path if path.is_dir() else path.parent
        snapshot.update(report=report, inventory=inventory(
            context, report['classification'], rows=_read(directory / 'candidates.json')['candidates'],
            forms=_read(directory / 'candidate-forms.json')['records']))
    return _run_operations(context, args, snapshot, operations,
                           audit_plan=bool(args.plan) or args.action in {'dispose-unmodeled-remainder', 'select-plan-domain'})


def preview_batch_plan(context, triage_path, snapshot, plan):
    """Expand an in-memory plan with the same validation and audit as --plan."""
    args = SimpleNamespace(**dict.fromkeys(SELECTORS | PARAMETERS), command='batch-decide',
                           plan=None, action=None, reason=None, cluster=[], candidate_ids_file=None, source_ids_file=None,
                           triage=triage_path, from_report=None, output_patch=None, apply=False, dry_run=False,
                           summary=False)
    operations = _operation_args(args, plan)
    return _run_operations(context, args, snapshot, operations, audit_plan=True, return_patch=True)


def _run_operations(context, args, snapshot, operations, *, audit_plan, return_patch=False):
    domain_choices = {tuple(dict.fromkeys(op.cluster)) for op in operations if op.action == 'select-plan-domain'}
    if len(domain_choices) > 1:
        raise WorkflowError('plan operations 的平面圖域選擇互相衝突。')
    edits, rows, clusters, contours, sources, audit = {}, {}, {}, {}, set(), []
    for operation in operations:
        local_edits, local_rows, local_clusters, local_contours, direct = _batch_operation(context, operation, snapshot)
        if not local_edits:
            raise WorkflowError('plan operation 沒有可產生的決策：' + operation.action)
        for edit in local_edits:
            path = tuple(edit['path'])
            if path in edits and edits[path] != edit:
                raise WorkflowError('plan operations 的決策互相衝突：' + str(edit['path']))
            edits[path] = edit
        for key, contour in local_contours.items():
            if key in contours and contours[key] != contour:
                raise WorkflowError('plan operations 的來源輪廓互相衝突：' + key)
            contours[key] = contour
        local_candidates = {row['id'] for row in local_rows}
        local_sources = direct | {key for row in local_rows for key in row['source_ids']}
        audit.append({'action': operation.action, 'reason': _reason(operation),
                      'cluster_ids': [row['cluster_id'] for row in local_clusters],
                      'candidate_ids': sorted(local_candidates), 'source_ids': sorted(local_sources),
                      'target_ids': sorted(local_candidates | direct) or ['material_partition']})
        rows.update((row['id'], row) for row in local_rows)
        clusters.update((row['cluster_id'], row) for row in local_clusters)
        sources.update(local_sources)
    for operation in audit:
        if operation['action'] == 'set-opening-height' and any(
                edits.get(('object_overrides', key, 'category'), {}).get('value') in {'reference', 'exclude'}
                for key in operation['candidate_ids']):
            raise WorkflowError('plan operations 的開口角色與高度互相衝突。')
    ids = {key for operation in audit for key in operation['target_ids']}
    return _finish(context, args, list(edits.values()), ids, rows=list(rows.values()), clusters=list(clusters.values()),
                   contours=contours, selection={'candidate_ids': sorted(rows), 'source_ids': sorted(sources)},
                   operations=audit if audit_plan else (), return_patch=return_patch,
                   roof=any(op.action == 'bind-partial-boundary' for op in operations))


def _validate_roof(context, edited):
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
    from dwg_semantic.geometry.slabs.roof_inputs import check_roof_inputs
    decisions = deepcopy(edited)
    apply_standard_decisions(decisions, context['classification'], document=context['document'])
    checked, _ = check_roof_inputs(context['document'], context['classification'], decisions, required=True)
    issues = [r for r in (checked or {}).get('issues', []) if r['state'] == 'error'
              and r['field'].startswith(('decisions.wall_under_roof', 'decisions.slabs'))]
    if issues:
        raise WorkflowError('板底決策未通過實際樓板區域驗證。', issues=issues)


def _projection_edits(context, diagnostics, ids, args):
    from shapely.ops import unary_union
    from dwg_semantic.geometry.slabs.wall_under_roof import _encoded, _projection_shape
    from dwg_semantic.recognition.plan_geometry import shape_of
    gaps = {r['component_id']: r for r in diagnostics.get('uncovered_regions', [])}
    if ids - gaps.keys():
        raise WorkflowError('投影群組包含目前診斷未列出的缺口。')
    if not ids:
        return [], set(), set()
    systems = slab_references(context['decisions'].get('slabs'))
    regions = diagnostics.get('roof_regions', [])
    catalog = [*systems, *(r['ref'] for r in regions)]
    if args.target_slab_system:
        resolve_slab_ref(args.target_slab_system, 'system', catalog)
        regions = [r for r in regions if r['ref']['system_id'] == args.target_slab_system]
    if args.roof_component_ids:
        exact = [resolve_slab_ref(key, 'region', catalog) for key in args.roof_component_ids]
        regions = [r for r in regions if r['ref'] in exact]
        if any(ref not in [r['ref'] for r in regions] for ref in exact):
            raise WorkflowError('命名的水平 roof region 與作用板不符。')
    if not regions or not (args.target_slab_system or args.roof_component_ids):
        raise WorkflowError('投影需要 --target-slab-system 或實際 --roof-component-ids。')
    if any(r['role'] != 'overhead_slab' or not finite_number(r['bottom_z_mm']) for r in regions):
        raise WorkflowError('投影只接受有效水平上方樓板區域。')
    known_sources = source_rows(context)
    region_shapes = [(r, shape_of(r['footprint'])) for r in regions]
    proposals, skipped = defaultdict(list), set()
    for key in sorted(ids):
        gap = _projection_shape(gaps[key]['footprint'])
        adjacent = [r for r, shape in region_shapes if gap.distance(shape) <= .01]
        # A confirmed single-height slab can support a remote gap. Mixed
        # elevations require local contact or an explicit homogeneous subset.
        candidates = adjacent or regions
        heights = {r['bottom_z_mm'] for r in candidates}
        if len(heights) != 1 or any(not set(r['source_entity_ids']) or
                                    not set(r['source_entity_ids']) <= known_sources.keys()
                                    for r in candidates):
            skipped.add(key)
            continue
        refs = tuple(sorted((r['ref']['system_id'], r['ref']['component_id']) for r in candidates))
        proposals[(next(iter(heights)), refs)].append((key, gap))
    if skipped and not args.all_resolvable:
        raise WorkflowError('指定缺口缺唯一有來源板底；請選明確 --roof-component-ids：' + ', '.join(sorted(skipped)))
    mapped = {(r['ref']['system_id'], r['ref']['component_id']): r for r in regions}
    projections = deepcopy(context['decisions'].get('wall_under_roof', {}).get('height_projection_regions', []))
    shapes = [(_projection_shape(row['footprint']), row['cap_z_mm']) for row in projections]
    for (height, refs), entries in sorted(proposals.items()):
        shape = unary_union([gap for _, gap in entries])
        if any(abs(height - cap) > 1e-6 and shape.intersection(other).area > 1e-6 for other, cap in shapes):
            raise WorkflowError('投影與不同板底高度的既有或本次區域重疊；請縮小群組選擇。')
        shapes.append((shape, height))
        projections.append({'id': 'projection-' + json_sha256([refs, [key for key, _ in entries]])[:20],
                            'footprint': _encoded(shape), 'cap_z_mm': height,
                            'roof_component_ids': [mapped[ref]['ref'] for ref in refs],
                            'source_entity_ids': sorted({key for ref in refs for key in mapped[ref]['source_entity_ids']}),
                            'reason': _reason(args) or 'Draft preview of explicit underside projection'})
    edits = [set_edit(['wall_under_roof', field], value) for field, value in {
        'uncovered_policy': 'height_projection_regions', 'require_projected_coverage': True,
        'height_projection_regions': projections}.items()] if proposals else []
    return edits, ids - skipped, skipped


def underside_project(args):
    context = _context(args)
    data = load_triage(context, args.triage) if args.triage else None
    if args.underside_draft or args.from_review:
        diagnostics = (review_underside(context, args.from_review) if args.from_review
                       else read_underside_draft(context, args.underside_draft))
        if data and data['underside_diagnostics'] != diagnostics:
            raise WorkflowError('triage 與板底草案代表不同觀察。')
    elif data:
        diagnostics = data['underside_diagnostics']
    else:
        _, diagnostics = locate_underside(context)
        if diagnostics is None:
            diagnostics = _fresh_underside(context)
    if not diagnostics or diagnostics.get('spatial_check') != 'performed_2d_only':
        raise WorkflowError('當版無可用板底診斷；請使用 triage --include-underside。')
    groups = set(args.group_ids or [])
    if args.cluster:
        if not data:
            raise WorkflowError('--cluster 需要 --triage。')
        groups.update(key for row in select_clusters(data, args.cluster, {'underside'}) for key in row['group_ids'])
    if args.all_resolvable:
        groups.update(r['component_id'] for r in diagnostics['uncovered_regions'])
    boundary = set()
    for key in args.boundary_reference_only or []:
        if key.startswith('CL-PARTIAL-'):
            if not data:
                raise WorkflowError('部分板界群組需要 --triage。')
            boundary.update(select_clusters(data, [key], {'partial_boundary'})[0]['source_ids'])
        else:
            boundary.add(key)
    if not (groups or boundary):
        raise WorkflowError('需明示投影群組、--all-resolvable 或 --boundary-reference-only。')
    edits, accepted, skipped = _projection_edits(context, diagnostics, groups, args)
    reason = _reason(args) or 'Draft preview of explicit partial boundary source role'
    if boundary:
        edits = _partial_edits(context, diagnostics, boundary, reason, edits)
    return _finish(context, args, edits, accepted | boundary, roof=True, skipped=skipped)
