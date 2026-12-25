"""Reuse drawing-independent conventions as source-bound decision drafts."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import finite_number, json_sha256, raw_layer
from dwg_semantic.core.workflow_io import _read, _write, job_temporary_directory
from dwg_semantic.geometry.material_partition import CATEGORIES as PARTITION_CATEGORIES
from dwg_semantic.recognition.annotation_bindings import opening_height_targets
from dwg_semantic.recognition.candidate_contract import MATERIAL_KINDS, candidate_records, role_records
from dwg_semantic.recognition.job_context import REPORT_INPUT_FILES, load_report_context
from dwg_semantic.workflow.batch_decisions import plan_domain_exclusion_reason, preview_batch_plan
from dwg_semantic.workflow.schema_catalog import ROLE_CHOICES
from dwg_semantic.workflow.source_review import edit_decisions
from dwg_semantic.workflow.triage import (
    DISPOSITION_BLOCKERS, current_classification, current_inputs, inventory, load_triage, source_rows,
)


SCHEMA = 'dwg-firm-profile-v1'
ROLES = ROLE_CHOICES - {'slab', 'lintel'}
NONPHYSICAL = {'reference', 'exclude'}
MIXED_NOTE = 'Mixed roles in source job; review per drawing'
CANDIDATE_KINDS = MATERIAL_KINDS | {'facade_unresolved_faces', 'door_assemblies', 'opening_source'}
PROFILE_BLOCKERS = {'opening_source_role_unresolved', 'candidate_form_requires_semantic_review',
                    'opening_jambs_or_lintel_ambiguous', 'height_requires_decision'}


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _fields(value, path, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise WorkflowError('圖層慣例欄位無效：' + path)


def _require(condition, path):
    if not condition:
        raise WorkflowError('圖層慣例值無效：' + path)


def _choices(value, allowed):
    return (isinstance(value, list) and all(_text(item) and item in allowed for item in value)
            and len(set(value)) == len(value))


def _opening_dimensions(sill, height):
    return (finite_number(sill) and finite_number(height) and height > 0
            and finite_number(sill + height) and sill + height > sill)


def validate_profile(profile):
    """Allow only named conventions and typed scalars, including in nested rows."""
    sections = ('layer_dispositions', 'mixed_layer_notes', 'opening_height_conventions')
    _fields(profile, 'profile', ('schema', 'profile_name', 'created_at_utc', *sections),
            ('material_partition_convention', 'slab_notes'))
    _require(profile['schema'] == SCHEMA, 'schema')
    _require(_text(profile['profile_name']), 'profile_name')
    try:
        stamp = datetime.fromisoformat(profile['created_at_utc'])
    except (TypeError, ValueError) as error:
        raise WorkflowError('圖層慣例時間需要 ISO-8601 UTC。') from error
    _require(stamp.utcoffset() == timedelta(0), 'created_at_utc')
    for section in sections:
        _require(isinstance(profile[section], dict) and all(map(_text, profile[section])), section)
    for layer, row in profile['layer_dispositions'].items():
        _fields(row, layer, ('role', 'reason'))
        _require(_text(row['role']) and row['role'] in ROLES and _text(row['reason']), layer)
    for layer, row in profile['mixed_layer_notes'].items():
        _fields(row, layer, ('observed_roles', 'note'))
        _require(_choices(row['observed_roles'], ROLE_CHOICES) and len(row['observed_roles']) > 1
                 and _text(row['note']), layer)
    for layer, row in profile['opening_height_conventions'].items():
        _fields(row, layer, ('sill_mm', 'height_mm', 'reason'), ('lintel_primary_source_layer',))
        _require(_opening_dimensions(row['sill_mm'], row['height_mm']) and _text(row['reason'])
                 and ('lintel_primary_source_layer' not in row or _text(row['lintel_primary_source_layer'])), layer)
    if 'material_partition_convention' in profile:
        row = profile['material_partition_convention']
        _fields(row, 'material_partition_convention', ('priority_categories', 'reason', 'requires_explicit_confirmation'))
        _require(_choices(row['priority_categories'], PARTITION_CATEGORIES) and bool(row['priority_categories'])
                 and _text(row['reason']) and row['requires_explicit_confirmation'] is True,
                 'material_partition_convention')
    if 'slab_notes' in profile:
        row = profile['slab_notes']
        _fields(row, 'slab_notes', ('default_thickness_mm',), ('floor_to_floor_hint_mm',))
        _require(all(finite_number(value) and value > 0 for value in row.values()), 'slab_notes')


def _role(value):
    if isinstance(value, dict):
        value = value.get('category') or value.get('role') or value.get('status')
    return value if _text(value) else None


def _source_overrides(sources, overrides):
    handles = Counter(row.get('handle') or row.get('source_handle') for row in sources.values())
    exact = {}
    for key, row in sources.items():
        handle = row.get('handle') or row.get('source_handle')
        if key in overrides:
            exact[key] = overrides[key]
        elif handle and handles[handle] == 1 and handle in overrides:
            exact[key] = overrides[handle]
    return exact


def _source_roles(sources, decisions, overrides):
    layer_overrides = decisions.get('layer_overrides', {})
    mapping = decisions.get('layer_mapping', {})
    declarations = decisions.get('source_dispositions', {})
    result = {}
    for key, row in sources.items():
        local = _role(overrides.get(key))
        layer = raw_layer(row, decisions.get('source_tag_policy', 'effective'))
        declared = declarations.get(key, {})
        exact = {value for value in (local, _role(declared) if not declared.get('scope') else None) if value}
        category = _role(layer_overrides.get(layer)) or _role(mapping.get(layer))
        result[key] = exact or ({category} if category else set())
    return result


def _domain_exclusions(classification, overrides):
    """Recognize the saved batch reason only in the corresponding unselected domains."""
    domains = {plan_domain_exclusion_reason(row['id']): set(row.get('source_entity_ids', []))
               for row in classification.get('audits', {}).get('plan_domains', [])}
    if len(domains) < 2:
        return set()
    members = set().union(*domains.values())
    scoped = {}
    for key, row in overrides.items():
        reason = row.get('reason')
        if _role(row) == 'reference' and isinstance(reason, str):
            selected = domains.get(reason.partition(' | ')[0])
            if selected is not None:
                scoped[key] = selected
    excluded = {key for key, selected in scoped.items() if key in members and key not in selected}
    for row in candidate_records(classification, copy_rows=False):
        key = row.get('id')
        if key not in scoped:
            continue
        leaves = set(row.get('source_entity_ids', []))
        if leaves and leaves <= members and not leaves & scoped[key]:
            excluded.add(key)
    return excluded


def _opening_layer(row, sources):
    ids = row.get('source_entity_ids', [])
    if not ids or not all(key in sources for key in ids):
        return None
    layers = {raw_layer(sources[key], 'effective') for key in ids}
    return next(iter(layers)) if len(layers) == 1 else None


def _export_layers(context, classification, sources, openings):
    decisions = context['decisions']
    overrides = decisions.get('object_overrides', {})
    excluded = _domain_exclusions(classification, overrides)
    roles = _source_roles(sources, decisions, _source_overrides(sources, overrides))
    adopted = {row['candidate_id']: row['effective_category'] for row in
               role_records(context['document'], classification, decisions)
               if row['role_state'] in {'adopted', 'adopted_via_material_candidates'}}
    adopted.update((key, 'opening') for key, row in openings.items() if row['adoption_status'] == 'adopted')
    for row in candidate_records(classification, copy_rows=False):
        key = row.get('id')
        if key in excluded:
            continue
        role = _role(overrides.get(key)) or adopted.get(key)
        if role:
            for leaf in row.get('source_entity_ids', []):
                if leaf in roles:
                    roles[leaf].add(role)
    by_layer = defaultdict(set)
    undecided = set()
    for key, row in sources.items():
        if key in excluded:
            continue
        layer = raw_layer(row, 'effective')
        by_layer[layer].update(roles[key])
        if not roles[key]:
            undecided.add(layer)
    dispositions, mixed = {}, {}
    for layer, observed in sorted(by_layer.items()):
        if len(observed) > 1 and observed <= ROLE_CHOICES:
            mixed[layer] = {'observed_roles': sorted(observed), 'note': MIXED_NOTE}
        elif len(observed) == 1 and observed <= ROLES and layer not in undecided:
            dispositions[layer] = {'role': next(iter(observed)), 'reason': 'Unanimous source layer decisions'}
    return dispositions, mixed


def _slab_notes(slabs):
    default = slabs.get('default_thickness_mm', slabs.get('thickness_mm'))
    thicknesses = [row.get('default_thickness_mm', default) for row in slabs.get('systems', [])] or [default]
    if not all(finite_number(v) and v > 0 and v == thicknesses[0] for v in thicknesses):
        return None
    notes = {'default_thickness_mm': thicknesses[0]}
    hint = slabs.get('floor_to_floor_hint_mm')
    if finite_number(hint) and hint > 0:
        notes['floor_to_floor_hint_mm'] = hint
    return notes


def _output_path(path, context, *inputs):
    path = Path(path).resolve()
    job = Path(context['job'])
    intake = context['document']['intake']
    source_paths = [row.get('path') for row in intake.get('dependencies', [])]
    protected = {Path(value).resolve() for value in (*inputs, intake.get('source_path'), *source_paths) if value}
    reserved = {*REPORT_INPUT_FILES, 'layers.json', 'issues.json', '.decision-edit.lock'}
    if (path in protected or path in {job / name for name in reserved}
            or path.is_relative_to(job / 'decision-edits') or path.name == 'approval.json'):
        raise WorkflowError('請使用獨立輸出檔，避免覆寫工作證據或核定。')
    return path


def export_firm_profile(job_dir, output_path, *, name=None):
    context = load_report_context(job_dir, require_decisions=True)
    current_inputs(context)
    classification = current_classification(context)
    document, decisions = context['document'], context['decisions']
    sources = source_rows(context)
    openings = {row['id']: row for row in opening_height_targets(
        document, classification, decisions, metadata_only=True)}
    dispositions, mixed = _export_layers(context, classification, sources, openings)
    heights = defaultdict(list)
    for row in openings.values():
        if row['adoption_status'] != 'adopted':
            continue
        layer = _opening_layer(row, sources)
        if layer and layer not in mixed:
            config = row['effective_config']
            sill = config.get('base_z_mm', 0)
            height = config.get('height_mm')
            if height is None:
                height = decisions.get('opening_height_mm')
            lintel = config.get('lintel_primary_source_layer')
            rule = None
            if _opening_dimensions(sill, height) and (lintel is None or _text(lintel)):
                rule = {'sill_mm': sill, 'height_mm': height, 'reason': 'Unanimous decided opening dimensions'}
                if lintel is not None:
                    rule['lintel_primary_source_layer'] = lintel
            heights[layer].append(rule)
    profile = {'schema': SCHEMA, 'profile_name': Path(context['job']).name if name is None else name,
               'created_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
               'layer_dispositions': dispositions, 'mixed_layer_notes': mixed,
               'opening_height_conventions': {layer: rows[0] for layer, rows in sorted(heights.items())
                                              if rows[0] and all(row == rows[0] for row in rows)}}
    partition = decisions.get('material_partition') or {}
    if partition.get('enabled') is True:
        profile['material_partition_convention'] = {
            'priority_categories': partition.get('priority_categories'),
            'reason': 'Explicit material priority in source decisions', 'requires_explicit_confirmation': True}
    notes = _slab_notes(decisions.get('slabs', {}))
    if notes:
        profile['slab_notes'] = notes
    validate_profile(profile)
    path = _output_path(output_path, context)
    current_inputs(context)
    _write(path, profile)
    return {'status': 'firm_profile_exported', 'profile': str(path), 'profile_name': profile['profile_name'],
            'layer_count': len(dispositions), 'mixed_layer_count': len(mixed),
            'opening_height_count': len(profile['opening_height_conventions']),
            'has_material_partition': 'material_partition_convention' in profile, 'has_slab_notes': bool(notes)}


def _cluster_targets(cluster):
    if cluster.get('evidence_state') == 'stale':
        return []
    if cluster['kind'] == 'blocker' and cluster.get('code') in DISPOSITION_BLOCKERS:
        return cluster.get('disposition_target_ids', [])
    if cluster['kind'] == 'candidate' or (cluster['kind'] in {'blocker', 'vertical'}
                                         and cluster.get('code') in PROFILE_BLOCKERS):
        return cluster.get('candidate_ids', [])
    return []


def _match_cluster(cluster, candidates, sources, protected):
    ids = _cluster_targets(cluster)
    layers = set()
    if not ids or protected.intersection(ids):
        return None
    for key in ids:
        row = candidates.get(key)
        if row and row['kind'] not in CANDIDATE_KINDS:
            return None
        leaves = row['source_ids'] if row else [key]
        if not leaves or not all(leaf in sources and leaf not in protected for leaf in leaves):
            return None
        layers.update(raw_layer(sources[leaf], 'effective') for leaf in leaves)
    if len(layers) == 1:
        layer = next(iter(layers))
        named = cluster.get('effective_layer') or cluster.get('layer_or_family')
        if not named or named == layer:
            return layer, ids
    return None


def _opening_operation(cluster, ids, height, role, openings, known_layers, decisions):
    targets = [openings[key] for key in ids]
    sill, size = height['sill_mm'], height['height_mm']
    lintel = height.get('lintel_primary_source_layer')
    if (decisions.get('opening_annotation_bindings') or decisions.get('opening_height_mm') not in (None, size)
            or (lintel is not None and lintel not in known_layers)
            or any(row.get('decision_issues') for row in targets)):
        return None
    overrides = decisions.get('object_overrides', {})
    for row in targets:
        config = row['effective_config']
        local = [overrides.get(key, {}) for key in (row['id'], *row['source_entity_ids'])]
        if (any(item.get('base_z_mm') not in (None, sill) for item in local)
                or config.get('base_z_mm') not in (None, 0, sill)
                or config.get('height_mm') not in (None, size)
                or (lintel is not None and config.get('lintel_primary_source_layer') not in (None, lintel))):
            return None
    states = {row['adoption_status'] for row in targets}
    op = {'sill_mm': sill, 'head_mm': sill + size}
    if states == {'adopted'}:
        op['action'] = 'set-opening-height'
    elif states == {'role_unresolved'} and role == 'opening' and cluster['kind'] != 'vertical':
        op.update(action='stage-role', role='opening')
    else:
        return None
    if lintel is not None:
        op['lintel_primary_source_layer'] = lintel
    return op


def _matching_operation(cluster, ids, layer, profile, roles, families, openings, known_layers, decisions):
    disposition = profile['layer_dispositions'].get(layer)
    role = disposition['role'] if disposition else None
    height = profile['opening_height_conventions'].get(layer)
    if role and role not in NONPHYSICAL and families - {role}:
        return None, None
    if (height and role in {None, 'opening'} and all(key in openings and roles[key] <= {'opening'} for key in ids)):
        op = _opening_operation(cluster, ids, height, role, openings, known_layers, decisions)
        return (op, {k: height[k] for k in ('sill_mm', 'height_mm')}) if op else (None, None)
    if (not role or cluster.get('code') in {'height_requires_decision', 'opening_jambs_or_lintel_ambiguous'}
            or any(roles[key] - {role} for key in ids)):
        return None, None
    if cluster['kind'] == 'blocker' and cluster.get('code') in DISPOSITION_BLOCKERS and role in NONPHYSICAL:
        return {'action': 'dispose-blockers', 'role': role}, role
    return {'action': 'stage-role', 'role': role}, role


def _source_disposition_operations(sources, profile, mixed, unavailable):
    by_role = defaultdict(list)
    matched_counts = Counter()
    dispositions = {layer: row['role'] for layer, row in profile['layer_dispositions'].items()
                    if row['role'] in NONPHYSICAL and layer not in mixed}
    for key, row in sources.items():
        layer = raw_layer(row, 'effective')
        if layer in dispositions and key not in unavailable:
            by_role[dispositions[layer]].append(key)
            matched_counts[layer] += 1
    operations = [{'action': 'stage-role', 'source_ids': ids, 'role': role} for role, ids in sorted(by_role.items())]
    matched = [{'layer': layer, 'role': dispositions[layer], 'source_count': count}
               for layer, count in sorted(matched_counts.items())]
    return operations, matched


def _profile_plan(context, profile, data, candidates, classification):
    decisions = context['decisions']
    sources = source_rows(context)
    overrides = decisions.get('object_overrides', {})
    local_overrides = _source_overrides(sources, overrides)
    roles = _source_roles(sources, decisions, local_overrides)
    explicit = overrides.keys() | local_overrides.keys() | decisions.get('source_dispositions', {}).keys()
    decided = explicit | {key for key, values in roles.items() if values}
    for key in explicit & candidates.keys():
        decided.update(candidates[key]['source_ids'])
    excluded = _domain_exclusions(classification, overrides)
    layer_roles, families = defaultdict(set), defaultdict(set)
    for key, row in sources.items():
        layer = raw_layer(row, 'effective')
        layer_roles[layer].update(roles[key] if key not in excluded else ())
    candidate_roles = {}
    for key, row in candidates.items():
        exact = _role(overrides.get(key))
        candidate_roles[key] = ({exact} if exact else set()) | roles.get(key, set())
        for leaf in row['source_ids']:
            candidate_roles[key].update(roles.get(leaf, ()))
        if key in excluded or (row['source_ids'] and excluded.issuperset(row['source_ids'])):
            continue
        for layer in row['source_layers']:
            layer_roles[layer].update(candidate_roles[key])
            if row['kind'] in CANDIDATE_KINDS:
                families[layer].add(row['family'])
    roles.update(candidate_roles)
    mixed = set(profile['mixed_layer_notes'])
    mixed.update(layer for counts in (layer_roles, families) for layer, values in counts.items() if len(values) > 1)
    protected = excluded | {
        key for cluster in data['clusters'] if cluster['kind'] in {'stair', 'scheme'}
        for key in (*cluster.get('source_ids', []), *cluster.get('candidate_ids', []), cluster.get('candidate_id'))
        if key}
    stairs = (classification.get('automatic_plan') or {}).get('slab_openings') or {}
    for kind in ('staircase_openings', 'stair_boundary_review_requests'):
        for row in stairs.get(kind, []):
            protected.update(row.get('source_entity_ids', []))
            protected.add(row['id'])
    for key in protected & candidates.keys():
        protected.update(candidates[key]['source_ids'])
    openings = {row['id']: row for row in opening_height_targets(
        context['document'], classification, decisions, metadata_only=True)}
    matched, unmatched, grouped, covered = [], [], {}, set()
    for cluster in data['clusters']:
        identity = cluster['cluster_id']
        match = _match_cluster(cluster, candidates, sources, protected)
        if match and match[0] not in mixed:
            layer, ids = match
            leaves = {leaf for key in ids for leaf in (candidates[key]['source_ids'] if key in candidates else [key])}
            operation, value = _matching_operation(cluster, ids, layer, profile, roles, families[layer],
                                                   openings, layer_roles.keys(), decisions)
            if operation and (operation['action'] == 'stage-role' and explicit.intersection(ids)
                              or operation.get('role') in NONPHYSICAL and (
                                  decided.intersection(ids) or decided.intersection(leaves))):
                operation = None
            if operation:
                grouped.setdefault(tuple(sorted(operation.items())), {**operation, 'clusters': []})['clusters'].append(identity)
                matched.append({'cluster_id': identity, 'layer': layer, 'action': operation['action'],
                                'role_or_height': value, 'item_count': len(ids)})
                covered.update(leaves)
                continue
        unmatched.append({'cluster_id': identity, 'kind': cluster['kind'], 'code': cluster.get('code'),
                          'layer_or_family': (match[0] if match else cluster.get('effective_layer')
                                              or cluster.get('layer_or_family') or cluster.get('family')
                                              or ', '.join(cluster.get('layers', [])) or None),
                          'count': cluster['count']})
    source_operations, matched_source_layers = _source_disposition_operations(
        sources, profile, mixed, protected | decided | covered)
    return [*grouped.values(), *source_operations], matched, unmatched, sorted(mixed), matched_source_layers


def apply_firm_profile(job_dir, profile_path, triage_path, *, output_patch=None, apply=False, dry_run=False,
                       include_material_partition=False, reason=None, summary=False):
    if apply and dry_run:
        raise WorkflowError('--apply 與 --dry-run 請擇一。')
    profile = _read(Path(profile_path))
    validate_profile(profile)
    context = load_report_context(job_dir, require_decisions=True)
    job = Path(context['job'])
    if apply and (job / 'approval.json').exists():
        raise WorkflowError('已核定工作請使用 revise。')
    data = load_triage(context, triage_path)
    if data.get('source_sha256') != context['document']['intake']['source_sha256']:
        raise WorkflowError('triage 與新案來源雜湊不符，請重跑 triage。')
    classification = current_classification(context)
    candidates = inventory(context, classification)
    operations, matched, unmatched, mixed, matched_source_layers = _profile_plan(
        context, profile, data, candidates, classification)
    suggested = {key: profile[key] for key in ('material_partition_convention', 'slab_notes') if key in profile}
    if include_material_partition and 'material_partition_convention' in suggested:
        partition = suggested.pop('material_partition_convention')
        operations.append({'action': 'set-material-partition', 'priority_categories': partition['priority_categories']})
    basis = f"Firm profile {profile['profile_name']} (sha256 {json_sha256(profile)})"
    plan = {'reason': f'{reason.strip()} | {basis}' if _text(reason) else basis, 'operations': operations}
    result = {'status': 'firm_profile_preview', 'profile_name': profile['profile_name'],
              'matched_clusters': matched, 'unmatched_clusters': unmatched, 'skipped_mixed_layers': mixed,
              'matched_source_layers': matched_source_layers,
              'matched_layer_count': len({row['layer'] for row in (*matched, *matched_source_layers)}),
              'matched_source_count': 0, 'matched_candidate_count': 0,
              'suggested_conventions': suggested, 'approval_granted': False, 'job_inputs_modified': False,
              'patch': None}
    if output_patch:
        output_patch = _output_path(output_patch, context, profile_path, triage_path)
    if operations:
        snapshot = {'triage': data, 'inventory': candidates}
        preview = preview_batch_plan(context, Path(triage_path), snapshot, plan)
        patch = preview['patch']
        result['patch'] = patch
        result['matched_source_count'] = len(patch['selection']['source_ids'])
        result['matched_candidate_count'] = len(patch['selection']['candidate_ids'])
        if output_patch:
            _write(output_patch, patch)
            result['patch_file'] = str(output_patch)
        if apply:
            with job_temporary_directory(job, prefix='dwg-firm-profile-') as scratch:
                path = scratch / 'patch.json'
                _write(path, patch)
                receipt = edit_decisions(job, path, _bound_context=context)
            result.update({key: receipt[key] for key in ('status', 'edit_id', 'audit_file', 'audit_state')},
                          job_inputs_modified=True)
        if summary:
            result['patch'] = {key: preview[key] for key in ('target_count', 'changed_path_count', 'pending_issue_count')}
            result['patch']['edit_count'] = len(patch['edits'])
    if summary:
        for key in ('matched_clusters', 'unmatched_clusters', 'skipped_mixed_layers', 'matched_source_layers'):
            result[key + '_count'] = len(result[key])
            result[key] = result[key][:8]
    return result
