"""Candidate-level semantic evidence and opt-in decision drafts; no modeling."""

from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.recognition.candidate_contract import (
    MATERIAL_KINDS,
    PHYSICAL,
    candidate_records,
    resolve_candidate_ref,
    role_records,
    with_recipe_candidates,
)

DRAFT_SCHEMA = 'dwg-source-decision-draft-v1'


def form_evidence(document, classification, decisions, candidates, payload, basis, index):
    """Planar observation only. Boundary support and reference accounting aren't solids."""
    from shapely.ops import unary_union
    from dwg_semantic.recognition.source_map import geometry
    from dwg_semantic.core.primitives import encode_polygon as footprint, polygon_parts as parts
    roles = {r['candidate_id']: r for r in role_records(document, classification, decisions, _sources=index.by_id)}
    groups = [r for r in (payload or {}).get('groups', []) if r.get('category') in PHYSICAL - {'opening', 'slab'}]
    shapes = [(g, geometry(g)) for g in groups]
    result = []
    for candidate in candidates:
        identity = candidate.get('id')
        if identity not in roles:
            continue
        row = deepcopy(roles[identity]); original = geometry(candidate)
        ids = set(candidate.get('source_entity_ids', []))
        matching = [(g, s) for g, s in shapes if s is not None and ids & set(g.get('source_entity_ids', []))
                    and g.get('category') == candidate.get('category')]
        row.update(footprint=deepcopy(candidate.get('footprint')), coverage_basis=deepcopy(basis),
            coverage_scope='XY_same_category_shared_source_only_not_vertical_or_native_QA',
            source_dispositions=[{'source_entity_id': k, **deepcopy(decisions.get('source_dispositions', {}).get(k, {}))} for k in sorted(ids)],
            slab_boundary_supports=[])
        for system in decisions.get('slabs', {}).get('systems', []):
            shared = ids & set(system.get('source_entity_ids', []))
            extent = geometry({'footprint': system.get('extent')})
            if not shared or extent is None:
                continue
            for key in sorted(shared):
                line = unary_union(index.lines_by_id.get(key, []))
                supported = line.intersection(extent.boundary.buffer(index.precision)).length
                row['slab_boundary_supports'].append({'owner_ref': {'kind': 'system', 'system_id': system['id']},
                    'role': system.get('role'), 'source_entity_id': key,
                    'boundary_support_length_mm': supported, 'source_length_mm': line.length,
                    'partial_boundary_support': supported < line.length - index.precision,
                    'material_coverage_proven': False})
        row['observed_component_ids'] = [g['id'] for g, _ in matching]
        if original is None:
            row.update(coverage_state='unavailable', uncovered_area_mm2=None, uncovered_footprints=[])
        else:
            material = unary_union([s for _, s in matching])
            missing = original.difference(material)
            row.update(coverage_state=('current' if basis.get('state') == 'current' else 'historical_unverified'),
                candidate_area_mm2=original.area, observed_covered_area_mm2=original.intersection(material).area,
                uncovered_area_mm2=missing.area, uncovered_footprints=[footprint(p) for p in parts(missing)])
        # Never infer semantic completeness from a source disposition or an area number.
        row['semantic_complete'] = row['role_state'] == 'explicitly_not_material'
        row['approval_granted'] = False
        result.append(row)
    return result


def assembly_evidence(classification, candidates):
    selected = {r.get('system_id') for r in candidates if r.get('system_id')}
    return [{'system_id': s['id'], 'instance_path': s.get('instance_path'),
        'source_entity_ids': deepcopy(s.get('source_entity_ids', [])),
        'candidate_contours': [{'candidate_ref': r['candidate_ref'], 'footprint': deepcopy(r.get('footprint')),
                                'semantic_subrole': r.get('semantic_subrole')} for r in candidates if r.get('system_id') == s['id']],
        'open_source_endpoints_mm': deepcopy(s.get('open_source_endpoints_mm', [])),
        'perimeter_audit': deepcopy(s.get('perimeter_audit')),
        'status': 'contours_for_review_not_a_filled_solid_or_approval'}
        for s in (classification.get('automatic_plan') or {}).get('facade_systems', []) if s['id'] in selected]


def decision_draft(context, candidates, evidence, forms, slab_refs):
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    roles = {r['candidate_id']: r for r in forms}
    entries = []
    for candidate in candidates:
        identity = candidate.get('id')
        if not candidate.get('candidate_ref'):
            continue
        role = roles.get(identity, {})
        supported = candidate['kind'] in MATERIAL_KINDS
        entries.append({'selected': False, 'candidate_ref': deepcopy(candidate['candidate_ref']),
            'source_entity_ids': deepcopy(candidate.get('source_entity_ids', [])),
            'footprint': deepcopy(candidate.get('footprint')),
            'role_state': role.get('role_state', 'requires_semantic_review'),
            'material_edit_supported': supported,
            'decision': {'category': None, 'reason': None, 'footprint_confirmed': None,
                         'primary_source_layer': role.get('primary_source_layer'), 'base_z_mm': None, 'height_mm': None,
                         'material_candidate_refs':None},
            'material_binding_supported':candidate['kind']=='facade_unresolved_faces',
            'required_for_material': ['category', 'reason', 'footprint_confirmed', 'primary_source_layer', 'base_z_mm', 'height_mm'],
            'slab_owner_refs': deepcopy(slab_refs),
            'next_action': 'Choose exact role and fill required values. Unresolved faces require a source-bound material recipe; a candidate exclusion does not exclude its supporting sources.'})
    return {'schema': DRAFT_SCHEMA, 'source_sha256': context['document']['intake']['source_sha256'],
        'runtime_sha256': _runtime_digest(),
        'source_version_sha256': context['view']['source_version_sha256'],
        'expected_input_file_hashes': deepcopy(context['view']['file_hashes']),
        'reason': None, 'entries': entries,
        'source_provenance': [{k:deepcopy(r[k])for k in ('source_ref','source_layer','instance_ref','source_file','decision','disposition')if k in r}
                              for r in evidence], 'approval_granted': False}


def draft_patch(context, draft):
    """Adapt opt-in exact choices to the existing audited patch contract."""
    from dwg_semantic.recognition.job_context import source_version
    from dwg_semantic.core.primitives import digest_file
    from pathlib import Path
    from dwg_semantic.core.runtime_hashes import _runtime_digest
    if (draft.get('source_sha256') != context['document']['intake']['source_sha256'] or
        draft.get('source_version_sha256') != source_version(context['document']['intake']) or
        not isinstance(draft.get('expected_input_file_hashes'), dict) or
        draft.get('runtime_sha256') != _runtime_digest() or
        not {'document.json', 'classification.json', 'decisions.json', 'rules.json'} <= draft['expected_input_file_hashes'].keys()):
        raise WorkflowError('決策草案缺可靠來源／版本綁定；請重建 source-report。')
    job = Path(context['job'])
    actual = deepcopy(context['view']['file_hashes'])
    if (job/'model.plan.json').is_file():actual['model.plan.json'] = digest_file(job/'model.plan.json')
    if draft['expected_input_file_hashes'] != actual:
        raise WorkflowError('決策草案的工作輸入／選用相依已漂移；請重建 source-report。')
    for name, expected in draft['expected_input_file_hashes'].items():
        if Path(name).name != name or not (job/name).is_file() or digest_file(job/name) != expected:
            raise WorkflowError('決策草案的工作輸入已漂移：' + name)
    from dwg_semantic.core.workflow_io import _read
    recipe=_read(job/'source-composites.json')if(job/'source-composites.json').is_file()else None
    classification=with_recipe_candidates(context['document'],context['classification'],recipe)
    rows = candidate_records(classification); edits = []; seen = set()
    entries = draft.get('entries')
    if not isinstance(entries, list) or any(not isinstance(r, dict) or not isinstance(r.get('selected'), bool) for r in entries):
        raise WorkflowError('決策草案 entries 需明確 selected 布林值。')
    for entry in entries:
        if entry['selected'] is not True:
            continue
        row = resolve_candidate_ref(rows, entry.get('candidate_ref')); identity = row.get('id')
        if not identity or identity in seen:
            raise WorkflowError('本候選沒有可編修唯一 ID，或被重複選用。')
        seen.add(identity)
        if entry.get('source_entity_ids') != row.get('source_entity_ids', []) or entry.get('footprint') != row.get('footprint'):
            raise WorkflowError('候選輪廓／來源不可在草案中改寫；請重新判讀來源。')
        choice = deepcopy(entry.get('decision'))
        if (not isinstance(choice, dict) or not isinstance(choice.get('reason'), str) or not choice['reason'].strip() or
            choice.get('category') not in PHYSICAL | {'reference', 'exclude'}):
            raise WorkflowError('已選候選需明確用途與理由：' + identity)
        if choice['category'] in PHYSICAL:
            if row['kind']=='facade_unresolved_faces' and isinstance(choice.get('material_candidate_refs'),list) and choice['material_candidate_refs']:
                for ref in choice['material_candidate_refs']:resolve_candidate_ref(rows,ref)
                edits.append({'op':'set','path':['object_overrides',identity],
                              'value':{k:v for k,v in choice.items()if v is not None}})
                continue
            if row['kind'] not in MATERIAL_KINDS or choice['category'] != row.get('category'):
                raise WorkflowError('此輪廓尚非可直接成材候選；保留待判讀並以來源綁定材料配方續作：' + identity)
            from dwg_semantic.core.primitives import finite_number
            if (choice.get('footprint_confirmed') is not True or not choice.get('primary_source_layer') or
                not finite_number(choice.get('base_z_mm')) or not finite_number(choice.get('height_mm')) or choice['height_mm'] <= 0):
                raise WorkflowError('已選材料缺確認輪廓、主要圖層或有效基底／高度：' + identity)
        # Nulls in a template are unresolved fields, never destructive overrides.
        choice = {k: v for k, v in choice.items() if v is not None}
        edits.append({'op': 'set', 'path': ['object_overrides', identity], 'value': choice})
    return {'schema': 'dwg-job-decision-patch-v1', 'source_sha256': draft['source_sha256'],
        'expected_decisions_file_sha256': draft['expected_input_file_hashes']['decisions.json'],
        'reason': draft.get('reason'), 'edits': edits}
