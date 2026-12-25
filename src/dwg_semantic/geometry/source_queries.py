"""Read existing source/decision/accounting evidence; never classify or build it."""
import ntpath
from collections import Counter
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, finite_number, json_sha256 as digest
from dwg_semantic.core.workflow_io import _read
from dwg_semantic.recognition.candidate_contract import candidate_records, resolve_candidate_ref


def location(artifact, pointer):
    return {'artifact': artifact, 'pointer': pointer}


def _reject(code, field, message):
    raise WorkflowError(message, issues=[{'code': code, 'field': field, 'state': 'error'}])


def instance_ref(entity, document):
    source = entity.get('source_file') or document['intake'].get('source_path')
    path = entity.get('instance_path')
    return {'source_file': source, 'instance_path': path} if source and isinstance(path, str) and path else None


def _instance_key(ref):
    return ntpath.normcase(ntpath.normpath(ref['source_file'])), ref['instance_path']


def select_scope(document, classification, index, *, source_ids=(), layers=(), candidate_ids=(),
                 candidate_refs=(), instance_refs=(), _copy_candidates=True):
    """OR within each selector class; AND between classes on each candidate."""
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.core.primitives import layer_of
    for field, values in [('source_ids', source_ids), ('layers', layers), ('candidate_ids', candidate_ids)]:
        if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v.strip() for v in values):
            _reject('selector_format_invalid', field, '選取必須為非空字串清單：' + field)
    unknown = set(source_ids) - index.by_id.keys()
    if unknown:
        _reject('source_selector_unknown', 'source_ids', '來源 ID 不存在：' + str(sorted(unknown)))
    if not isinstance(instance_refs, (list, tuple)):
        _reject('instance_selector_invalid', 'instance_refs', 'instance_refs 必須為引用清單。')
    instances = {key: instance_ref(row, document) for key, row in index.by_id.items()} if instance_refs else {}
    requested_instances = set()
    known_instances={(_instance_key(r)[0],'/'.join(r['instance_path'].split('/')[:i]))
        for r in instances.values() if r for i in range(1,len(r['instance_path'].split('/'))+1)}
    for ref in instance_refs:
        if (not isinstance(ref, dict) or set(ref) != {'source_file', 'instance_path'} or
            any(not isinstance(v, str) or not v.strip() for v in ref.values())):
            _reject('instance_selector_invalid', 'instance_refs', '圖塊實例需 source_file 與完整 instance_path；不能只用 handle。')
        key = _instance_key(ref)
        if key not in known_instances:
            _reject('instance_selector_unknown', 'instance_refs', '圖塊實例不存在：' + str(ref))
        requested_instances.add(key)
    rows = candidate_records(classification, copy_rows=_copy_candidates)
    missing = set(candidate_ids) - {r.get('id') for r in rows}
    if missing:
        _reject('candidate_selector_unknown', 'candidate_ids', '候選 ID 不存在：' + str(sorted(missing)))
    refs=[]
    for reference in [*candidate_ids,*candidate_refs]:
        try:refs.append(resolve_candidate_ref(rows,reference)['candidate_ref'])
        except WorkflowError as error:
            _reject('candidate_selector_unresolved','candidate_refs',str(error))
    requested_layers = set(layers)
    requested_sources = set(source_ids)
    conflicting = {key for e in [*document.get('entities', []), *document.get('resolved_instances', [])]
                   if (key := entity_key(e)) in index.layers and layer_of(e) != index.layers[key]} if requested_layers else set()
    def candidate_layers(row):
        declared = row.get('source_layers')
        values = list(declared) if isinstance(declared, (list, tuple)) else []
        values.append(row.get('source_layer'))
        direct = {v for v in values if isinstance(v, str) and v.strip()}
        if direct:
            return direct
        keys = row.get('source_entity_ids')
        if (not isinstance(keys, list) or not keys or any(not isinstance(k, str) or
                not index.layers.get(k) or k in conflicting for k in keys)):
            _reject('candidate_layer_unresolved', 'layers', '候選圖層無法判定：' + str(row.get('candidate_ref')))
        return {index.layers[k] for k in keys}
    def in_instance(key):
        if not instances.get(key):return False
        file,path=_instance_key(instances[key])
        return any(file==source and(path==parent or path.startswith(parent+'/'))for source,parent in requested_instances)
    selected = [r for r in rows if
        (not refs or r.get('candidate_ref') in refs) and
        (not requested_sources or bool(requested_sources.intersection(r.get('source_entity_ids') or []))) and
        (not requested_instances or any(in_instance(k) for k in r.get('source_entity_ids', []))) and
        (not requested_layers or bool(candidate_layers(r) & requested_layers))]
    candidate_sources = {k for r in selected for k in r.get('source_entity_ids', []) if isinstance(k, str)}
    direct_ids = [key for key in index.by_id if
        (not requested_sources or key in requested_sources) and (not requested_layers or index.layers[key] in requested_layers) and
        (not requested_instances or in_instance(key)) and (not refs or key in candidate_sources)]
    dependencies = sorted((candidate_sources & index.by_id.keys()) - set(direct_ids))
    return {'candidates': selected, 'direct_source_ids': direct_ids, 'dependency_source_ids': dependencies,
            'unresolved_candidate_source_ids': sorted(candidate_sources - index.by_id.keys()),
            'selectors': {'source_ids': list(source_ids), 'layers': list(layers), 'instance_refs': list(instance_refs),
                          'candidate_ids': list(candidate_ids), 'candidate_refs': deepcopy(list(candidate_refs))},
            'combination': 'OR_within_class_AND_between_classes_on_each_candidate',
            'unmatched_layers': sorted(set(layers) - set(index.layers.values())),
            'filtered': bool(source_ids or layers or instance_refs or candidate_ids or candidate_refs)}


def saved_payload(context, review):
    """Bind observations to current inputs; missing old evidence remains unverified."""
    job = Path(context['job']); path = job/'model.plan.json'
    before = context['view']['file_hashes'].get(path.name)
    if path.is_file() != (before is not None):
        _reject('query_input_changed', path.name, '查詢讀取期間 model.plan.json 已改變。')
    if before is None:
        return None, {'kind': 'saved_model_plan', 'state': 'unavailable', 'reasons': ['model.plan.json_missing']}
    payload = _read(path)
    if digest_file(path) != before:
        _reject('query_input_changed', 'model.plan.json', '查詢讀取期間 model.plan.json 已改變。')
    mismatches, missing = [], []
    if not isinstance(payload, dict):
        _reject('saved_payload_invalid', 'model.plan.json', 'model.plan.json 必須是物件。')
    hashes = review.get('input_hashes', {})
    required = {'document.json', 'classification.json', 'decisions.json', 'rules.json', 'model.plan.json'}
    full_review = isinstance(hashes, dict) and required <= hashes.keys()
    if full_review:
        for name, expected in hashes.items():
            p = job/name
            if Path(name).name != name or not p.is_file() or digest_file(p) != expected:
                mismatches.append(name)
        if review.get('review_sha256') != digest({k: v for k, v in review.items() if k not in ('created_utc', 'review_sha256')}):
            mismatches.append('review_digest')
    else:
        missing.append('complete_review_input_binding')
    for name, value in [('document_digest', context['document']), ('classification_digest', context['classification']),
                        ('decisions_digest', context['decisions'])]:
        if payload.get(name) is not None:
            if value is None or payload[name] != digest(value):
                mismatches.append(name)
    source = payload.get('source_manifest', {}).get('source_sha256') or review.get('source_sha256')
    if source is None:
        missing.append('saved_source_identity')
    elif source != context['document']['intake'].get('source_sha256'):
        mismatches.append('source_sha256')
    runtime = review.get('runtime_sha256')
    if runtime is None:
        missing.append('runtime_identity')
    else:
        from dwg_semantic.core.runtime_hashes import _runtime_digest
        if runtime != _runtime_digest():
            mismatches.append('runtime_sha256')
    state = 'stale' if mismatches else 'unverified' if missing else 'current'
    return payload, {'kind': 'saved_model_plan', 'state': state, 'file': str(path), 'sha256': before,
        'source_sha256': source, 'runtime_sha256': runtime, 'mismatches': sorted(set(mismatches)),
        'missing_evidence': missing, 'input_file_hashes': deepcopy(hashes),
        'current_geometry_recomputed': False, 'approval_granted': False}


def decision_view(identity, entity, decisions, handles):
    """Describe declared decisions and their exact locations; do not decide a role."""
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    layer = _raw_layer(entity, decisions.get('source_tag_policy', 'effective'))
    mapping = decisions.get('layer_mapping', {})
    local = deepcopy(mapping.get(layer) or {})
    paths = {k: ['layer_mapping', layer, k] for k in local}
    overrides = decisions.get('object_overrides', {})
    handle = str(entity.get('source_handle') or entity.get('handle') or '')
    key = identity if identity in overrides else handle if handles[handle] == 1 and handle in overrides else None
    if key is not None:
        for name, value in overrides[key].items():
            if value is not None:
                local[name] = deepcopy(value); paths[name] = ['object_overrides', key, name]
    height = local.get('height_mm')
    height_path = paths.get('height_mm', ['layer_mapping', layer, 'height_mm'])
    if height is None:
        fallback = 'opening_height_mm' if local.get('category') == 'opening' else 'default_height_mm'
        height = decisions.get(fallback)
        if height is not None:
            height_path = [fallback]
    base = local.get('base_z_mm')
    return {'category': local.get('category'), 'state': 'declared' if local.get('category') else 'unresolved',
        'reason': local.get('reason'), 'decision_paths': paths, 'height_path': height_path,
        'requested_height_mm': height if finite_number(height) else None,
        'height_value_state': 'missing' if height is None else 'valid' if finite_number(height) and height>0 else 'invalid',
        'requested_base_z_mm': base if finite_number(base) else None,
        'basis': 'existing_job_decision_only_not_a_new_role_or_approval',
        'ambiguous_handle_override_ignored': handle in overrides and handles[handle] != 1 and key != identity}


def coverage_view(record, basis, pointer):
    result = {'status': 'unknown', 'source_length_mm': None, 'uncovered_length_mm': None,
              'evidence': pointer, 'validity': basis['state']}
    if record is None:
        result['reason'] = 'no_source_accounting_record'
        return result
    validation = record.get('geometry_validation')
    result['observed_record'] = {'status': record.get('status'), 'reason': record.get('reason'),
                                 'authorized_rc_subtraction_original_ids':deepcopy(record.get('authorized_rc_subtraction_original_ids',[])),
                                 'geometry_validation': deepcopy(validation)}
    if basis['state'] != 'current':
        result.update(status='unavailable', reason='saved_result_' + basis['state'])
        return result
    if not isinstance(validation, dict):
        result['reason'] = 'no_lineal_coverage_evidence'
        return result
    total, uncovered = validation.get('source_length_mm'), validation.get('uncovered_length_mm')
    if not all(finite_number(v) and v >= 0 for v in (total, uncovered)) or uncovered > total + 1e-6:
        result['reason'] = 'no_valid_lineal_coverage_numbers'
        return result
    result.update(source_length_mm=total, uncovered_length_mm=uncovered,
        status='not_lineal' if total == 0 else 'complete' if uncovered == 0 else 'partial',
        reason='existing_accounting_measurement', plan_boundary_tolerance_mm=validation.get('plan_boundary_tolerance_mm'))
    return result


def source_evidence(context, index, scope, payload, basis, *, dependency_ids=(), artifact='model_plan'):
    decisions = context['decisions'] or {}
    handles = Counter(str(e.get('source_handle') or e.get('handle') or '') for e in index.by_id.values())
    by_source = {}
    for i, row in enumerate((payload or {}).get('final_source_accounting', {}).get('records', [])):
        by_source.setdefault(row.get('source_entity_id'), []).append((i, row))
    ids = list(dict.fromkeys([*scope['direct_source_ids'], *scope['dependency_source_ids'], *dependency_ids]))
    direct_ids = set(scope['direct_source_ids'])
    result = []
    for identity in ids:
        if identity not in index.by_id:
            continue
        entity = index.by_id[identity]; matches = by_source.get(identity, [])
        row = matches[0][1] if len(matches) == 1 else None
        pointer = location(artifact, '/final_source_accounting/records/' + str(matches[0][0])) if row else None
        coverage = coverage_view(row, basis, pointer)
        if len(matches) > 1:
            coverage.update(status='unavailable', reason='ambiguous_source_accounting_records')
        result.append({'source_ref': {'kind': 'source', 'source_entity_id': identity},
            'selection': 'direct' if identity in direct_ids else 'dependency',
            'source_layer': index.layers[identity], 'instance_ref': instance_ref(entity, context['document']),
            'source_file': entity.get('source_file') or context['document']['intake'].get('source_path'),
            'decision': decision_view(identity, entity, decisions, handles), 'coverage': coverage,
            'disposition': {'status': row.get('status') if row else 'unavailable', 'reason': row.get('reason') if row else None,
                            'validity': basis['state'], 'evidence': pointer},
            'component_or_boundary_ids': deepcopy(row.get('component_or_boundary_ids', [])) if row else [],
            'source_geometry_issues': [e for e in index.geometry_errors if identity in e.get('source_entity_ids', [])]})
    return result


def remainder_records(evidence):
    result = []
    for row in evidence:
        if row['selection'] != 'direct' or (row['coverage']['status'] in {'complete', 'not_lineal'}and row['disposition']['status']!='pending'):
            continue
        coverage = row['coverage']
        result.append({'source_entity_id': row['source_ref']['source_entity_id'], 'source_layer': row['source_layer'],
            'status': row['disposition']['status'], 'coverage_status': coverage['status'],
            'component_ids': row['component_or_boundary_ids'],
            'geometry_validation': (coverage.get('observed_record') or {}).get('geometry_validation'),
            'authorized_rc_subtraction_original_ids':(coverage.get('observed_record')or{}).get('authorized_rc_subtraction_original_ids',[]),
            'uncovered_length_mm': coverage['uncovered_length_mm'], 'evidence': coverage['evidence'],
            'validity': coverage['validity'], 'reason': row['disposition']['reason'],
            'disposition': 'requires_semantic_review' if coverage['status'] == 'partial' else 'coverage_evidence_required'})
    return result
