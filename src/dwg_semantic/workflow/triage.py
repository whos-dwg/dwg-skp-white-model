"""Read-only aggregation of source evidence and decisions for a consolidated review."""

from collections import Counter, defaultdict
from copy import deepcopy
import re
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError, issue_identities, issue_records
from dwg_semantic.core.primitives import digest_file, finite_number, json_sha256, raw_layer
from dwg_semantic.core.workflow_io import (
    _read, _source_freshness, _write_bytes_if_changed, _write_compact,
    job_temporary_directory, scoped_temporary_directory,
)
from dwg_semantic.geometry.source_report_reuse import bind_report, read_report
from dwg_semantic.recognition.annotation_bindings import opening_height_targets
from dwg_semantic.recognition.candidate_contract import (
    _recipe_candidate_view, candidate_records, role_records, with_recipe_candidates,
)
from dwg_semantic.recognition.job_context import job_input_binding, load_report_context, verify_report_inputs
from dwg_semantic.recognition.source_entities import entity_key, model_entities
from dwg_semantic.workflow.schema_catalog import threshold_binding


SCHEMA = 'dwg-job-triage-v1'
DISPOSITION_BLOCKERS = {'missing_or_invalid_category', 'unresolved_footprint'}
LINKED_BLOCKERS = {'opening_source_role_unresolved', 'candidate_form_requires_semantic_review',
                   'opening_jambs_or_lintel_ambiguous', 'height_requires_decision'}
REMAINDER_BLOCKER = 'source_disposition_incomplete'


def current_classification(context, *, copy_result=True):
    recipe = Path(context['job']) / 'source-composites.json'
    build_view = with_recipe_candidates if copy_result else _recipe_candidate_view
    return build_view(context['document'], context['classification'], _read(recipe) if recipe.is_file() else None)


def _saved_review(context):
    if 'saved_review' in context:
        return context['saved_review']
    path = Path(context['job']) / 'review.json'
    return _read(path) if path.is_file() else {}


def fast_report(context, directory, *, underside=False):
    """Use the source-report binding without preparing its maps and relation inventory."""
    from dwg_semantic.geometry.data_contract import check_context
    from dwg_semantic.geometry.source_queries import saved_payload
    from dwg_semantic.geometry.underside_preflight import decision_draft, report_diagnostics
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions

    job = Path(context['job'])
    classification = current_classification(context, copy_result=False)
    document = context['document']
    decisions = context['decisions'] or {}
    review = _saved_review(context)
    saved, basis = saved_payload(context, review)
    basic = check_context(context, payload=saved if basis['state'] == 'current' else None)
    raw = review.get('blockers', [])
    origins = [{'kind': 'saved_review'} for _ in raw]
    diagnostics = None
    if underside:
        effective = deepcopy(decisions)
        apply_standard_decisions(effective, classification, document=document)
        prepared = job / 'prepared-building-base.plan.json'
        observed = _read(prepared) if prepared.is_file() else None
        if observed is not None and (
                observed.get('document_digest') != json_sha256(document) or
                observed.get('source_manifest', {}).get('source_sha256') != document['intake']['source_sha256'] or
                not observed.get('groups') or any(g.get('category') == 'slab' for g in observed['groups'])):
            raise WorkflowError('觀察基底需屬於同一來源及 document 的純建築基底。')
        diagnostics = report_diagnostics(context, classification, effective, base=observed)
        if observed is not None:
            diagnostics['observed_base'] = {
                'path': str(prepared), 'sha256': context['view']['file_hashes'][prepared.name],
                'qualified': False,
            }
    result = {'schema': 'dwg-source-report-v1', 'report_scope': 'triage', 'selection': {'filtered': False},
              'preflight': basic, 'evidence_basis': basis}
    directory.parent.mkdir(parents=True, exist_ok=True)
    with scoped_temporary_directory(prefix='.triage-report-', directory=directory.parent) as temporary:
        stage = temporary / 'report'
        _write_compact(stage / 'candidates.json', {'candidates': candidate_records(classification, copy_rows=False)})
        _write_compact(stage / 'candidate-forms.json', {'records': role_records(document, classification, decisions)})
        _write_compact(stage / 'issues.json', {'raw_issues': raw, 'issue_origins': origins})
        if classification != context['classification']:
            _write_compact(stage / 'queried-classification.json', classification)
        if diagnostics is not None:
            _write_compact(stage / 'underside-diagnostics.json', diagnostics)
            _write_compact(stage / 'underside-draft.json', decision_draft(context, diagnostics, directory))
        bind_report(result, context, stage)
        current_inputs(context)
        _write_compact(stage / 'source-report.json', result)
        try:
            stage.rename(directory)
        except FileExistsError:
            # A concurrent reader may already have published the same key.
            read_report(context, directory)


def current_inputs(context):
    verify_report_inputs(context)
    if _source_freshness(context['document']):
        raise WorkflowError('CAD 來源或參照已變更；請重新讀取來源。')


def load_triage(context, path):
    data = _read(Path(path))
    if not isinstance(data, dict) or data.get('schema') != SCHEMA:
        raise WorkflowError('需要 triage.json。')
    if data.get('job_input_binding') != job_input_binding(context):
        raise WorkflowError('job_inputs_changed：triage 輸入已漂移，請重跑 triage。')
    if data.get('triage_digest') != json_sha256({k: v for k, v in data.items() if k != 'triage_digest'}):
        raise WorkflowError('triage.json 內容已改變，請重跑 triage。')
    observed = (data.get('underside_diagnostics') or {}).get('observed_base')
    if observed and (not Path(observed['path']).is_file() or
                     digest_file(Path(observed['path'])) != observed['sha256']):
        raise WorkflowError('job_inputs_changed：triage 的觀察基底已漂移。')
    current_inputs(context)
    return data


def select_clusters(data, ids, kinds):
    by_id = {row['cluster_id']: row for row in data['clusters']}
    if not ids or any(key not in by_id or by_id[key]['kind'] not in kinds for key in ids):
        raise WorkflowError('群組不存在，或群組種類不支援此動作。')
    return [by_id[key] for key in dict.fromkeys(ids)]


def source_rows(context):
    return {entity_key(row): row for row in model_entities(context['document'])}


def inventory(context, classification=None, *, rows=None, forms=(), sources=None):
    if classification is None:
        classification = current_classification(context)
    sources = source_rows(context) if sources is None else sources
    decisions = context['decisions'] or {}
    forms = {row['candidate_id']: row for row in forms}
    openings = {r['id']: r for r in opening_height_targets(context['document'], classification,
                                                          decisions, metadata_only=True, _sources=sources)}
    candidates = rows if rows is not None else candidate_records(classification, copy_rows=False)
    candidates = [*candidates, *({**row, 'kind': 'opening_source', 'category': 'opening'}
                                for key, row in openings.items() if key in sources)]
    result = {}
    for row in candidates:
        key = row.get('id')
        if not key:
            continue
        if key in result:
            raise WorkflowError('候選 ID 不唯一：' + key)
        ids = row.get('source_entity_ids', [])
        form = forms.get(key, {})
        layer_set = sorted({raw_layer(sources[k], 'effective') for k in ids if k in sources})
        source_layer = row.get('source_layer')
        form_layer = form.get('primary_source_layer')
        layer = (form_layer if form_layer in layer_set else None) or (
            source_layer if source_layer in layer_set else None) or (
            layer_set[0] if len(layer_set) == 1 else None)
        paths = {str(sources[k].get('instance_path') or '') for k in ids if k in sources}
        path = str(row.get('instance_path') or common_path(paths))
        size = next((row[k] for k in ('thickness_mm', 'measured_thickness_mm', 'width_mm',
                                     'clear_width_mm', 'opening_width_mm')
                     if finite_number(row.get(k)) and row[k] > 0), None)
        bounds = row.get('bbox_mm') or row.get('source_bbox_mm') or row.get('locator_bounds_mm')
        xy = row.get('footprint') or row.get('clearance_footprint')
        if xy:
            from dwg_semantic.recognition.source_map import geometry
            shape = geometry(xy)
            if shape is not None:
                bounds = list(shape.bounds)
                if size is None and shape.geom_type == 'Polygon' and shape.area > 0:
                    from math import dist
                    rect = list(shape.minimum_rotated_rectangle.exterior.coords)
                    size = min(dist(a, b) for a, b in zip(rect, rect[1:]))
        opening = openings.get(key, {})
        host = row.get('host_overlap_status') or form.get('host_overlap_status')
        if not host and any(k in row for k in ('host_ids', 'host_material_ids', 'host_material_id')):
            host = 'host_evidence' if any(row.get(k) for k in
                                          ('host_ids', 'host_material_ids', 'host_material_id')) else 'host_missing'
        result[key] = {'id': key, 'kind': row['kind'], 'family': row.get('category') or
                       ('opening' if key in openings else row['kind']),
                       'effective_layer': layer, 'source_layers': layer_set,
                       'instance_path': path, 'source_ids': ids,
                       'size_mm': size, 'bbox_mm': bounds, 'host_overlap_status': host or 'unreported',
                       'role_state': form.get('role_state') or opening.get('adoption_status') or row.get('status'),
                       'candidate_ref': row.get('candidate_ref'), 'footprint': xy}
    return result


def common_path(paths):
    if not paths:
        return ''
    parts = [path.split('/') for path in sorted(paths)]
    shared = []
    for level in zip(*parts):
        if len(set(level)) != 1:
            break
        shared.append(level[0])
    return '/'.join(shared)


def bbox(rows):
    values = [r['bbox_mm'] for r in rows if isinstance(r.get('bbox_mm'), (tuple, list)) and
              len(r['bbox_mm']) == 4 and all(finite_number(n) for n in r['bbox_mm'])]
    if values:
        return [min(v[0] for v in values), min(v[1] for v in values),
                max(v[2] for v in values), max(v[3] for v in values)]
    return None


def candidate_group(rows):
    rows = sorted(rows, key=lambda r: r['id'])
    return {'count': len(rows), 'candidate_ids': [r['id'] for r in rows],
            'source_ids': sorted({key for r in rows for key in r['source_ids']}),
            'bbox_mm': bbox(rows), 'sample_metrics': [
                {k: r[k] for k in ('id', 'size_mm', 'bbox_mm', 'role_state')} for r in rows[:3]]}


def candidate_clusters(rows, pending):
    buckets = defaultdict(list)
    for row in rows.values():
        if row['id'] not in pending:
            continue
        size = row['size_mm']
        path = None if row['kind'] == 'door_assemblies' else row['instance_path']
        key = (row['kind'], row['family'], row['effective_layer'], path,
               int(size // 25) * 25 if size is not None else None, row['host_overlap_status'])
        buckets[key].append(row)
    fields = ('candidate_type', 'family', 'effective_layer', 'instance_path_prefix',
              'thickness_or_width_bucket_mm', 'host_overlap_status')
    return [{**dict(zip(fields, key)), **candidate_group(buckets[key]),
             'instance_path_prefix': common_path({row['instance_path'] for row in buckets[key]}),
             'hint': 'batch-decide --triage TRIAGE --cluster ID 或 schema object_overrides'}
            for key in sorted(buckets, key=str)]


def scheme_clusters(classification, rows, sources):
    auto = classification.get('automatic_plan') or {}
    groups = []
    for family in ('facade_systems', 'wall_systems'):
        systems = sorted(auto.get(family, []), key=lambda s: s['id'])
        legacy_extents = {}
        if family == 'facade_systems' and any('alternative_scheme_ids' not in s for s in systems):
            from dwg_semantic.recognition.plan_geometry import entity_lines
            from dwg_semantic.recognition.plan_recognition import facade_extent, facade_extents_compete

            def source_lines(keys):
                for key in keys:
                    if key in sources:
                        try:
                            yield from entity_lines(sources[key])
                        except (KeyError, TypeError, ValueError, OverflowError):
                            continue

            legacy_extents = {s['id']: facade_extent(source_lines(s.get('source_entity_ids', [])), .01)
                              for s in systems}
        for system in systems:
            ids = sorted(set(system.get('source_entity_ids', [])))
            members = [r for r in rows.values() if (r['candidate_ref'] or {}).get('system_id') == system['id']]
            alternatives = system.get('alternative_scheme_ids')
            if alternatives is None:
                alternatives = [s['id'] for s in systems if s['id'] != system['id'] and (
                    family == 'wall_systems' or set(ids).intersection(s.get('source_entity_ids', []))
                    or facade_extents_compete(legacy_extents[system['id']], legacy_extents[s['id']]))]
            groups.append({**candidate_group(members), 'family': family, 'scheme_id': system['id'],
                           'alternative_scheme_ids': alternatives,
                           'closed_perimeter_status': (system.get('perimeter_audit') or {}).get('status', system.get('status')),
                           'status': system.get('status'), 'entity_count': len(ids), 'source_ids': ids,
                           'layers': sorted({raw_layer(sources[k], 'effective') for k in ids if k in sources}),
                           'hint': ('比較來源區界並確認採用方案，再 batch-decide --action exclude-scheme 選定未採候選'
                                    if alternatives else '確認來源周界與構件角色')})
    return groups


def plan_domain_clusters(classification):
    domains = classification.get('audits', {}).get('plan_domains', [])
    if len(domains) < 2:
        return []
    return [{'plan_domain_id': row['id'], 'source': row['source'], 'bbox': row['bbox'],
             'root_insert_handle': row.get('root_insert_handle'), 'root_block_name': row.get('root_block_name'),
             'source_ids': row.get('source_entity_ids', []), 'entity_count': row.get('entity_count', 0),
             'count': row.get('entity_count', 0),
             'hint': '用 batch-decide --action select-plan-domain 選擇本圖域'}
            for row in domains]


def stair_clusters(context, classification, *, sources=None):
    from copy import deepcopy
    from shapely.geometry import box
    from shapely.ops import unary_union
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
    from dwg_semantic.recognition.plan_geometry import SourceIndex
    decisions = context['decisions'] or {}
    stairs = (classification.get('automatic_plan') or {}).get('slab_openings', {})
    pending = stairs.get('stair_boundary_review_requests', [])
    if not (pending or stairs.get('staircase_openings')):
        return []
    issues = apply_standard_decisions(deepcopy(decisions), classification, document=context['document'])
    unresolved = {r.get('candidate_id'): r for r in issues if r['code'].startswith(
        ('stair_projection', 'whole_stair_enclosure', 'whole_stair_opening'))}
    bindings = decisions.get('slabs', {}).get('stair_opening_bindings', {})
    result = []
    for row in stairs.get('staircase_openings', []):
        key = row['id']
        if key in unresolved:
            from dwg_semantic.recognition.plan_geometry import shape_of
            result.append({'candidate_id': key, 'count': 1, 'bbox_mm': list(shape_of(row).bounds),
                           'source_ids': row.get('source_entity_ids', []),
                           'stair_opening_bindings': {key: {'applies_to_system_ids': [], 'reason': ''}},
                           'hint': 'schema stair_opening_bindings，確認作用樓板'})
    if not pending:
        return result
    from dwg_semantic.core.primitives import layer_of

    def wall_source(key, source):
        layer = layer_of(source)
        role = decisions.get('object_overrides', {}).get(key, {}).get('category') or (
            decisions.get('layer_mapping', {}).get(layer, {}).get('category'))
        return role in {'architectural_wall', 'structural_wall', 'opening'} or any(
            marker in layer.casefold() for marker in ('wall', 'jamb', 'threshold', 'door', '牆', '墙', '門', '门'))

    sources = source_rows(context) if sources is None else sources
    wall_ids = {key for key, source in sources.items() if wall_source(key, source)}
    index = SourceIndex(context['document'], include_planes=False, line_source_ids=wall_ids | {
        key for row in pending for key in row['source_entity_ids']})
    for row in sorted(pending, key=lambda r: r['id']):
        key, ids = row['id'], row['source_entity_ids']
        if isinstance(bindings, dict) and key in bindings and key not in unresolved and decisions.get('modeling_standard'):
            continue
        flight_ids = set(ids)
        lines = unary_union([line for k in flight_ids for line in index.lines_by_id.get(k, [])])
        bounds = row.get('locator_bounds_mm') or row.get('bbox_mm') or list(lines.bounds)
        nearby = {}
        flights = []
        if len(bounds) == 4 and all(finite_number(n) for n in bounds):
            window = box(*bounds).buffer(300)
            for i in index.tree.query(window, predicate='intersects'):
                k, line = index.line_ids[i], index.lines[i]
                if k in flight_ids:
                    flights.append(k)
                    continue
                if k in wall_ids:
                    distance = line.distance(lines) if not lines.is_empty else line.distance(window)
                    nearby[k] = min(nearby.get(k, float('inf')), distance)
        walls = sorted(nearby, key=lambda k: (nearby[k], k))
        result.append({'candidate_id': key, 'count': 1, 'bbox_mm': bounds, 'source_ids': ids,
                       'source_wall_entity_ids': walls,
                       'intersecting_stair_flight_entity_ids': sorted(set(flights) or set(ids)),
                       'gap_hints': {'scope': row.get('required_scope'), 'search_mm': 300,
                                     'nearest_linework_mm': round(nearby[walls[0]], 3) if walls else None},
                       'approved_threshold_projection': {key: threshold_binding()},
                       'hint': 'schema approved_threshold_projection，確認整間界線、門檻及作用樓板'})
    return result


def blocker_clusters(raw, rows, sources, remainder_sources=()):
    buckets = defaultdict(list)
    owners = defaultdict(set)
    for key, candidate in rows.items():
        for source in candidate['source_ids']:
            owners[source].add(key)
    for row in issue_records(raw):
        detail = row.get('detail') if isinstance(row.get('detail'), dict) else {}
        identities = issue_identities(row)
        candidate = next((k for k in identities if k in rows), None)
        ids = set(identities) & sources.keys()
        item = rows.get(candidate, {})
        category = row.get('category') or item.get('family') or detail.get('category') or ''
        layer = row.get('source_layer') or row.get('layer') or item.get('effective_layer')
        if not layer:
            layers = {raw_layer(sources[k], 'effective') for k in ids if k in sources}
            layer = next(iter(layers)) if len(layers) == 1 else category
        # Field indices and identities describe individual items, not root causes.
        field = re.sub(r'\[[^\]]+\]', '[]', str(row.get('field') or ''))
        reason = row.get('sub_reason') or row.get('reason_code') or row.get('reason') or detail.get('reason') or field
        if row['code'] == 'message':
            reason = str(row.get('message', '')).split(':', 1)[0][:100]
        key = tuple(str(v or '') for v in (row['code'], category, layer, reason))
        # A directly named leaf is the disposition target even if a candidate
        # happens to contain it. Dependency IDs must not turn into leaf edits.
        named = {r.get(field) for r in (row, detail)
                 for field in ('entity_id', 'source_entity_id', 'candidate_id', 'component_id', 'opening_id')
                 if isinstance(r.get(field), str)}
        exact = named & rows.keys()
        if not exact:
            exact = {k for k in identities if k in rows} | set().union(*(owners[k] for k in ids))
        targets = {key for key in named if key in rows or key in sources} if named else ids
        categories = row.get('categories') or detail.get('categories')
        pair = tuple(sorted(categories)) if isinstance(categories, list) and len(categories) == 2 and all(
            isinstance(value, str) for value in categories) else None
        buckets[key].append((row['index'], identities, exact, targets, pair))
    result = []
    for (code, category, layer, reason), entries in sorted(buckets.items()):
        hint = 'source-report JOB --issue-index INDEX --output DIR --evidence-map'
        if 'stair' in code:
            hint = 'schema approved_threshold_projection'
        elif 'roof' in code or 'underside' in code or 'partial_boundary' in code:
            hint = 'triage JOB --include-underside，確認後使用 underside-project'
        elif 'height' in code or 'slab_value' in code:
            hint = 'schema opening_height_rules 或 schema slabs'
        extra = {}
        if code in DISPOSITION_BLOCKERS:
            hint = 'batch-decide --action dispose-blockers --cluster ID --role reference|exclude'
            extra['disposition_target_ids'] = sorted(set.union(*(entry[3] for entry in entries))) if all(
                entry[3] for entry in entries) else []
        if code == REMAINDER_BLOCKER:
            exact = set(remainder_sources).intersection(k for entry in entries for k in entry[1])
            if exact:
                extra['remainder_source_ids'] = sorted(exact)
                hint = '確認未成材餘段後使用 batch-decide --triage TRIAGE --action dispose-unmodeled-remainder --cluster ID --reason REASON'
        if code in LINKED_BLOCKERS:
            extra['candidate_ids'] = sorted(set.union(*(entry[2] for entry in entries))) if all(
                len(entry[2]) == 1 for entry in entries) else []
        if code == 'overlapping_solid_components':
            hint = 'schema material_partition / batch-decide --action set-material-partition'
            pairs = Counter(entry[4] for entry in entries if entry[4])
            extra['category_pairs'] = [{'categories': list(pair), 'count': count}
                                       for pair, count in sorted(pairs.items())]
        result.append({'code': code, 'category': category, 'layer_or_family': layer, 'sub_reason': reason,
                       'count': len(entries), 'issue_indices': [entry[0] for entry in entries],
                       'representative_ids': list(dict.fromkeys(k for entry in entries for k in entry[1]))[:5],
                       'hint': hint.replace('INDEX', str(entries[0][0])), **extra})
    return result


def _remainder_sources(payload):
    """Identify pending coverage with both actual material and an uncovered span."""
    modeled = {key for group in payload.get('groups', []) for key in group.get('source_entity_ids', [])}
    result = set()
    for row in payload.get('final_source_accounting', {}).get('records', []):
        key = row['source_entity_id']
        if key not in modeled or row.get('reason') != 'declared_source_geometry_not_covered_by_final_material':
            continue
        measured = row.get('geometry_validation') or {}
        total, uncovered = measured.get('source_length_mm'), measured.get('uncovered_length_mm')
        if finite_number(total) and finite_number(uncovered) and 0 < uncovered < total:
            result.add(key)
    return result


def underside_clusters(context, diagnostics, rows, *, sources=None):
    from dwg_semantic.geometry.slabs.wall_under_roof import _projection_shape
    from dwg_semantic.recognition.plan_geometry import shape_of
    sources = source_rows(context) if sources is None else sources
    systems = [(s['id'], shape_of(s['extent'])) for s in (context['decisions'] or {}).get('slabs', {}).get('systems', [])
               if s.get('extent')]
    gaps, partial = defaultdict(list), defaultdict(set)
    for row in diagnostics.get('uncovered_regions', []):
        key = row['component_id']
        item = rows.get(key, {})
        ids = row.get('source_entity_ids', [])
        layers = {raw_layer(sources[k], 'effective') for k in ids if k in sources}
        layer = item.get('effective_layer') or row.get('effective_layer') or (next(iter(layers)) if len(layers) == 1 else '')
        shape = _projection_shape(row['footprint'])
        overlap = tuple(sorted(k for k, domain in systems if domain.intersection(shape).area > 0))
        group = (row.get('reason_code') or 'uncovered_by_roof_or_projection', layer,
                 row.get('category') or item.get('family') or 'unreported', overlap)
        gaps[group].append({**row, 'bbox_mm': list(shape.bounds)})
    for row in diagnostics.get('boundary_supports', []):
        if row['partial_boundary_support'] and not row['building_material_adopted']:
            key = row['source_entity_id']
            partial[raw_layer(sources.get(key, {}), 'effective'), 'partial_boundary_support'].add(key)
    under = [{'reason_code': reason, 'effective_layer': layer, 'host_family': family,
              'overlapping_slab_system_ids': list(overlap), 'count': len(group),
              'group_ids': sorted(r['component_id'] for r in group), 'bbox_mm': bbox(group),
              'area_mm2': sum(r['area_mm2'] for r in group),
              'hint': 'underside-project --triage TRIAGE --cluster ID --target-slab-system SYSTEM'}
             for (reason, layer, family, overlap), group in sorted(gaps.items())]
    boundary = [{'effective_layer': layer, 'reason': reason, 'count': len(ids), 'source_ids': sorted(ids),
                 'hint': 'underside-project --triage TRIAGE --boundary-reference-only ID'}
                for (layer, reason), ids in sorted(partial.items())]
    return under, boundary


def read_underside_draft(context, path):
    path = Path(path).resolve()
    draft = _read(path)
    if draft.get('schema') != 'dwg-underside-decision-draft-v1' or draft.get('binding_kind') not in (
            None, 'blocked_prepare_base'):
        raise WorkflowError('需要正式來源報告或 prepare-base 的板底草案。')
    directory = Path(draft.get('report_directory') or path.parent)
    if (path.parent / 'underside-draft.json').is_file() and (
            (path.parent / 'source-report.json').is_file() or (path.parent / 'underside-result.json').is_file()):
        directory = path.parent
    manifest = directory / ('underside-result.json' if draft.get('binding_kind') else 'source-report.json')
    binding = job_input_binding(context)
    if (draft.get('source_version_sha256') != binding['source_version_sha256'] or
            draft.get('runtime_sha256') != binding['runtime_sha256'] or
            draft.get('expected_input_file_hashes') != binding['input_file_hashes']):
        raise WorkflowError('job_inputs_changed：板底草案已漂移，請取得當版診斷。')
    observed = read_report(context, manifest, _underside_only=bool(draft.get('binding_kind')))
    original = directory / 'underside-draft.json'
    if draft != _read(original) or observed.get('underside') is None:
        raise WorkflowError('需使用當版原始板底草案。')
    return observed['underside']


def locate_underside(context):
    job = Path(context['job'])
    root = job / 'underside-draft.json'
    matches = []
    paths = [root] if root.is_file() else []
    paths += sorted((job / 'performance').glob('underside-blocked-*/underside-draft.json'))
    for path in paths:
        try:
            matches.append((path, read_underside_draft(context, path)))
        except (WorkflowError, FileNotFoundError):
            continue
    if len(matches) > 1 and any(d != matches[0][1] for _, d in matches):
        raise WorkflowError('有多份當版板底觀察；請明示 --underside-draft 或 --from-report。')
    if matches:
        return matches[0]
    review = job / 'review.json'
    if review.is_file():
        diagnostics = review_underside(context, review, required=False)
        if diagnostics:
            return review, diagnostics
    return None, None


def review_underside(context, path, *, required=True):
    job = Path(context['job'])
    path = Path(path).resolve()
    if path == job / '.blocked-diagnostics' or path == job / '.blocked-diagnostics' / 'prepare_base.json':
        if not path.exists():
            raise WorkflowError('指定的阻擋診斷路徑不存在。')
        _, diagnostics = locate_underside(context)
        if diagnostics is not None:
            return diagnostics
        raise WorkflowError('阻擋診斷沒有當版板底草案或模型缺口。')
    if path == job / '.blocked-diagnostics' / 'review.json' and path.is_file():
        path = job / 'review.json'
    if path.is_dir() and (path / 'underside-result.json').is_file():
        path /= 'underside-draft.json'
    if path.name in {'underside-result.json', 'underside-diagnostics.json', 'underside-draft.json'}:
        return read_underside_draft(context, path.parent / 'underside-draft.json')
    if path not in (job / 'review.json', job / 'model.plan.json') or not path.is_file():
        raise WorkflowError('--from-review 需要本工作 review.json、model.plan.json 或正式板底診斷。')
    review = _saved_review(context)
    if review.get('status') == 'blocked' and not review.get('preflight_only'):
        from dwg_semantic.geometry.source_queries import saved_payload
        from dwg_semantic.geometry.underside_preflight import SAVED_GAP_CODES, saved_review_diagnostics
        if any(isinstance(row, dict) and row.get('code') in SAVED_GAP_CODES for row in review.get('blockers', [])):
            payload, basis = saved_payload(context, review)
            if basis['state'] == 'current':
                return saved_review_diagnostics(review, payload)
    if required:
        raise WorkflowError('指定審查缺當版模型綁定或沒有可用的組裝後板底缺口。')
    return None


def _cluster_id(prefix, kind, row):
    fields = {
        'scheme': ('family', 'scheme_id'),
        'plan_domain': ('plan_domain_id',),
        'vertical': ('code', 'category', 'layer_or_family', 'sub_reason'),
        'stair': ('candidate_id',),
        'candidate': ('candidate_type', 'family', 'effective_layer', 'instance_path_prefix',
                      'thickness_or_width_bucket_mm', 'host_overlap_status'),
        'underside': ('reason_code', 'effective_layer', 'host_family', 'overlapping_slab_system_ids'),
        'partial_boundary': ('effective_layer', 'reason'),
        'blocker': ('code', 'category', 'layer_or_family', 'sub_reason'),
    }[kind]
    return f'CL-{prefix}-{json_sha256([row[key] for key in fields])[:10].upper()}'


def _collect(context, directory, report, diagnostics, draft_path):
    job = Path(context['job'])
    payload = report['report']
    classification = report['classification']
    forms = _read(directory / 'candidate-forms.json')['records']
    sources = source_rows(context)
    rows = inventory(context, classification, rows=_read(directory / 'candidates.json')['candidates'],
                     forms=forms, sources=sources)
    detail = _read(directory / 'issues.json')
    preflight = payload['preflight']['issues']
    pending = {r['candidate_id'] for r in forms if r.get('issue_code') or r.get('role_state') == 'not_adopted'}
    pending.update(r.get('candidate_id') for r in issue_records(preflight) if r.get('state') == 'pending')
    pending.update(key for key, row in rows.items() if row['role_state'] == 'role_unresolved')
    vertical = [r for r in issue_records(preflight) if any(
        word in r['code'] for word in ('height', 'slab_value', 'elevation', 'datum', 'underside'))]
    vertical_clusters = blocker_clusters(vertical, rows, sources)
    for r in vertical_clusters:
        r['hint'] = '確認標高／樓板厚度／局部板底或洞口尺寸，使用 schema slabs 或 schema opening_height_rules'
    raw = detail.get('raw_issues', [])
    origins = detail.get('issue_origins', [])
    blocker_stage = 'unknown'
    # Prefer the published review over a report snapshot and verify its version.
    if (job / 'review.json').is_file():
        review = _saved_review(context)
        raw = review.get('blockers', [])
        blocker_basis = payload.get('evidence_basis', {}).get('state', 'unverified')
        if review.get('preflight_only') is True:
            blocker_stage = 'preflight'
        elif review.get('schema') == 'dwg-skp-review-v2' or review.get('preflight_only') is False:
            blocker_stage = 'post_assembly'
        previous = review.get('input_hashes', {}).get('decisions.json')
        if previous is not None and previous != context['view']['file_hashes'].get('decisions.json'):
            blocker_basis = 'stale'
    elif (job / 'issues.json').is_file():
        issue_file = _read(job / 'issues.json')
        raw = issue_file.get('raw_issues', issue_file.get('issue_records', issue_file.get('issues', [])))
        blocker_basis = 'unverified_job_issues'
    else:
        raw = [r for r, o in zip(raw, origins) if o.get('kind') in ('saved_review', 'current_diagnostic')]
        blocker_basis = 'source_report'
    under, partial = underside_clusters(context, diagnostics or {}, rows, sources=sources)
    remainder_sources = set()
    if blocker_basis == 'current' and any(isinstance(row, dict) and row.get('code') == REMAINDER_BLOCKER
                                          for row in raw):
        from dwg_semantic.geometry.source_queries import saved_payload
        observed, basis = saved_payload(context, review)
        if basis['state'] == 'current':
            remainder_sources = _remainder_sources(observed)
    elif blocker_basis == 'source_report' and report['base'] is not None:
        remainder_sources = _remainder_sources(report['base'])
    blockers = blocker_clusters(raw, rows, sources, remainder_sources)
    pending.update(key for row in blockers for key in row.get('candidate_ids', []))
    groups = [('DOMAIN', 'plan_domain', plan_domain_clusters(classification)),
              ('SCHEME', 'scheme', scheme_clusters(classification, rows, sources)),
              ('VERT', 'vertical', vertical_clusters), ('STAIR', 'stair', stair_clusters(context, classification, sources=sources)),
              ('CAND', 'candidate', candidate_clusters(rows, pending)),
              ('UNDER', 'underside', under), ('PARTIAL', 'partial_boundary', partial),
              ('BLOCK', 'blocker', [dict(row, stage=blocker_stage, evidence_state=blocker_basis,
                                          active=blocker_basis == 'current')
                                     for row in blockers])]
    clusters = [{'cluster_id': _cluster_id(prefix, kind, row), 'kind': kind, **row}
                for prefix, kind, group in groups for row in group]
    candidate_clusters_by_id = defaultdict(set)
    for cluster in clusters:
        if cluster['kind'] == 'candidate':
            for key in cluster['candidate_ids']:
                candidate_clusters_by_id[key].add(cluster['cluster_id'])
    for cluster in clusters:
        if cluster['kind'] == 'blocker' and cluster['code'] in LINKED_BLOCKERS:
            cluster['linked_candidate_cluster_ids'] = sorted({
                linked for key in cluster['candidate_ids'] for linked in candidate_clusters_by_id[key]})
    return {'schema': SCHEMA, 'status': 'triage_ready', 'job_input_binding': job_input_binding(context),
            'source_sha256': context['document']['intake']['source_sha256'],
            'approval_granted': False, 'clusters': clusters, 'blocker_count': len(raw),
            'blocker_basis': blocker_basis, 'blocker_stage': blocker_stage,
            'active_blocker_count': len(raw) if blocker_basis == 'current' else 0,
            'cluster_counts': dict(Counter(r['kind'] for r in clusters)),
            'underside_basis': (diagnostics or {}).get('basis'),
            'underside_state': (diagnostics or {}).get('reason') or (diagnostics or {}).get('spatial_check'),
            'underside_draft': str(draft_path) if draft_path and draft_path.name == 'underside-draft.json' else None,
            'underside_review': str(draft_path) if draft_path and draft_path.name == 'review.json' else None,
            'underside_diagnostics': diagnostics}


def render_markdown(data):
    blocker_label = {'preflight': '前置檢查阻擋', 'post_assembly': '組裝後阻擋'}.get(
        data['blocker_stage'], '阻擋紀錄')
    if data['blocker_basis'] == 'stale':
        blocker_label = '歷史' + blocker_label
    lines = ['# 白模決策盤點', '', f'{blocker_label} {data["blocker_count"]} 項，歸為 '
             f'{data["cluster_counts"].get("blocker", 0)} 組。證據狀態 {data["blocker_basis"]}。']
    if not data['underside_basis']:
        lines += ['', '板底證據待查。使用 `triage --include-underside`。']
    labels = {'plan_domain': '平面圖域', 'scheme': '來源方案', 'vertical': '標高與高度', 'stair': '樓梯孔界', 'candidate': '構件角色',
              'underside': '板底投影', 'partial_boundary': '部分板界', 'blocker': blocker_label}
    for kind, label in labels.items():
        rows = [r for r in data['clusters'] if r['kind'] == kind]
        if not rows:
            continue
        lines += ['', f'## {label}（{len(rows)} 組）', '']
        shown = rows if kind == 'plan_domain' else rows[:12]
        for row in shown:
            identity = (row.get('plan_domain_id') or row.get('scheme_id') or row.get('candidate_id')
                        or row.get('code') or row.get('reason_code') or '')
            layer = row.get('effective_layer') or row.get('layer_or_family') or ', '.join(row.get('layers', []))
            details = ' · '.join(str(v).replace('\n', ' ') for v in
                                 (identity, layer, row.get('family'), row.get('sub_reason')) if v)
            suffix = ''
            if kind == 'scheme':
                suffix = f'，{row["entity_count"]} 個來源，周界 {row["closed_perimeter_status"] or "待查"}'
            elif kind == 'plan_domain':
                bounds = row['bbox']
                suffix = '，XY ' + ', '.join(f'{bounds[side][axis]:.1f}' for side in ('min', 'max') for axis in ('x', 'y'))
                if row['root_insert_handle']:
                    suffix += f'，圖塊 {row["root_block_name"] or "—"} / INSERT {row["root_insert_handle"]}'
            elif kind == 'stair' and row.get('bbox_mm'):
                suffix = '，XY ' + ', '.join(f'{v:.1f}' for v in row['bbox_mm'])
            elif kind == 'candidate' and row.get('thickness_or_width_bucket_mm') is not None:
                low = row['thickness_or_width_bucket_mm']
                suffix = f'，厚／寬 {low}–{low + 25} mm'
            elif kind == 'underside' and row['overlapping_slab_system_ids']:
                suffix = '，交疊板 ' + ', '.join(row['overlapping_slab_system_ids'])
            elif kind == 'blocker' and row.get('category_pairs'):
                suffix = '，' + '、'.join('/'.join(pair['categories']) + ' × ' + str(pair['count'])
                                        for pair in row['category_pairs'][:3])
            lines.append(f'- `{row["cluster_id"]}` {details}（{row["count"]} 項{suffix}）  {row["hint"]}')
        if len(rows) > len(shown):
            lines.append(f'- 其餘 {len(rows) - len(shown)} 組及完整來源 ID 見 `triage.json`。')
    return '\n'.join(lines) + '\n'


def triage_job(job, *, from_report=None, output=None, summary=False, markdown=False, include_underside=False):
    context = load_report_context(job, include_saved_review=True)
    binding = job_input_binding(context)
    job = Path(context['job'])
    output = Path(output).resolve() if output else None if summary else job / 'triage'
    if output == job:
        raise WorkflowError('triage 需獨立輸出目錄。')
    with job_temporary_directory(job, prefix='dwg-triage-') as temporary:
        draft_path, diagnostics = (None, None) if from_report else locate_underside(context)
        prepared = job / 'prepared-building-base.plan.json'
        if from_report:
            directory = Path(from_report).resolve()
            directory = directory if directory.is_dir() else directory.parent
        else:
            key = json_sha256([binding, include_underside,
                               digest_file(prepared) if prepared.is_file() else None])[:16]
            cached = (output or job / 'triage') / 'source-report' / key
            directory = cached if output or cached.is_dir() else Path(temporary) / key
            if not directory.exists():
                spatial = diagnostics is None and (include_underside or prepared.is_file() or
                                                    (job / 'underside-diagnostics.json').is_file() or
                                                    (job / 'underside-draft.json').is_file())
                fast_report(context, directory, underside=spatial)
        report = read_report(context, from_report or directory)
        if report.get('underside') is not None:
            diagnostics = report['underside']
            draft_path = directory / 'underside-draft.json' if from_report or output else None
        elif include_underside and diagnostics is None:
            if from_report:
                extra = Path(temporary) / 'underside'
                fast_report(context, extra, underside=True)
                diagnostics = read_report(context, extra)['underside']
            else:
                raise WorkflowError('板底診斷未產生，請檢查 source-report。')
        data = _collect(context, directory, report, diagnostics, draft_path)
        report_path = Path(from_report).resolve() if from_report and Path(from_report).is_file() else directory / 'source-report.json'
        data['source_report'] = str(report_path) if not directory.is_relative_to(temporary) else None
        if data['job_input_binding'] != binding:
            raise WorkflowError('job_inputs_changed：執行盤點期間 runtime 已漂移。')
        data['triage_digest'] = json_sha256(data)
        current_inputs(context)
    markdown_text = render_markdown(data) if output or markdown else None
    if output:
        _write_compact(output / 'triage.json', data)
        _write_bytes_if_changed(output / 'triage.md', markdown_text.encode('utf-8'))
    if markdown:
        return markdown_text
    result = {k: data[k] for k in ('status', 'job_input_binding', 'source_sha256', 'cluster_counts', 'blocker_count',
                                  'blocker_basis', 'blocker_stage', 'active_blocker_count',
                                  'underside_state', 'source_report', 'approval_granted')} | {
        'triage': str(output / 'triage.json') if output else None,
        'markdown': str(output / 'triage.md') if output else None}
    if summary and not output:
        sample = defaultdict(list)
        for row in data['clusters']:
            if len(sample[row['kind']]) < 3:
                sample[row['kind']].append({k: row[k] for k in ('cluster_id', 'count', 'hint')})
        result['cluster_preview'] = dict(sample)
    return result
