"""Identity and indexing of source-bound review candidates."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError


PHYSICAL = {'architectural_wall', 'structural_wall', 'column', 'curtain',
            'curtain_accessory', 'lintel', 'opening', 'slab'}


def candidate_records(classification, *, copy_rows=True):
    """Keep heterogeneous identity fields; read-only callers can share nested evidence."""
    automatic = classification.get('automatic_plan') if isinstance(classification, dict) else {}
    if not isinstance(automatic, dict):
        automatic = {}
    def records(value):
        return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []
    def evidence(row):
        return deepcopy(row) if copy_rows else row
    rows = []
    for kind in ('wall_materials', 'columns', 'curtain_accessories', 'wall_voids',
                 'door_assemblies', 'source_composite_materials'):
        rows.extend({**evidence(row), 'kind': kind} for row in records(automatic.get(kind)))
    for system in records(automatic.get('facade_systems')):
        for kind in ('sections', 'hatch_profiles', 'unresolved_faces'):
            rows.extend({**evidence(row), 'kind': 'facade_' + kind, 'system_id': system.get('id')}
                        for row in records(system.get(kind)))
    slab_openings = automatic.get('slab_openings')
    for kind, values in (slab_openings if isinstance(slab_openings, dict) else {}).items():
        if isinstance(values, list):
            rows.extend({**evidence(row), 'kind': kind} for row in records(values))
    for row in rows:
        ref = {'kind': row['kind']}
        if _text(row.get('system_id')):
            ref['system_id'] = row['system_id']
        if _text(row.get('id')):
            ref['id'] = row['id']
        elif (isinstance(row.get('loop_index'), int) and not isinstance(row['loop_index'], bool)
              and row['loop_index'] >= 0 and 'system_id' in ref):
            ref['loop_index'] = row['loop_index']
        else:
            ref = None
        row['candidate_ref'] = ref
    return rows


def resolve_candidate_ref(rows, reference):
    if isinstance(reference, str):
        matches = [row for row in rows if row.get('id') == reference]
    elif isinstance(reference, dict) and _text(reference.get('kind')):
        valid=(set(reference) <= {'kind','id','system_id','loop_index'} and
            all(_text(reference[k])for k in ('id','system_id')if k in reference) and
            ('loop_index'not in reference or(isinstance(reference['loop_index'],int)and
                not isinstance(reference['loop_index'],bool)and reference['loop_index']>=0)))
        matches = [row for row in rows if valid and row.get('candidate_ref') == reference]
    else:
        matches = []
    if len(matches) != 1:
        raise WorkflowError('候選引用不存在、型別無效或不唯一：' + str(reference))
    return matches[0]


def slab_references(config=None, payload=None):
    """Catalog observed systems, whole shells and actual expanded material cells."""
    rows = []
    systems = (config or {}).get('systems')
    for system in systems if isinstance(systems, list) else []:
        if not isinstance(system, dict):
            continue
        rows.append({'kind': 'system', 'system_id': system.get('id')})
    for group in (payload or {}).get('groups', []):
        if group.get('category') != 'slab':
            continue
        system = group.get('slab_system_id')
        if group.get('mode') == 'boundary_mesh':
            rows.append({'kind': 'shell', 'system_id': system, 'component_id': group.get('id')})
            cells = group.get('construction_cells', [])
        else:
            cells = [group]
        for cell in cells:
            rows.append({'kind': 'region', 'system_id': system, 'component_id': cell.get('id')})
    return rows


def resolve_slab_ref(reference, expected_kind, catalog):
    """Legacy strings work only when their identity has exactly one meaning."""
    if expected_kind not in {'system', 'shell', 'region'}:
        raise WorkflowError('未知樓板引用種類：' + str(expected_kind))
    if isinstance(reference, str) and _text(reference):
        matches = [row for row in catalog if row.get('component_id', row.get('system_id')) == reference]
    elif isinstance(reference, dict):
        matches = [row for row in catalog if row == reference]
    else:
        matches = []
    if len(matches) != 1 or matches[0]['kind'] != expected_kind:
        raise WorkflowError('樓板引用不存在、歧義或種類不符；需要 ' + expected_kind + '：' + str(reference))
    return deepcopy(matches[0])


def role_issues(document, classification, decisions, composites=None, *, _sources=None):
    return [{'code': r['issue_code'], 'field': 'decisions.object_overrides[' + r['candidate_id'] + ']',
        'state': 'pending', 'blocks': 'model', 'candidate_id': r['candidate_id'],
        'candidate_ref': r['candidate_ref'], 'source_entity_ids': r['source_entity_ids'],
        'expected_category': r['expected_category'], 'source_role': r['effective_category'],
        'detail':(r.get('material_binding')or{}).get('reason'),
        'next_step': r['next_action']} for r in role_records(document, classification, decisions, composites,
                                                          _sources=_sources) if r['issue_code']]


def _text(value):
    return isinstance(value, str) and bool(value.strip())


MATERIAL_KINDS = {'wall_materials', 'columns', 'curtain_accessories', 'facade_sections',
                  'source_composite_materials'}


def with_recipe_candidates(document, classification, recipe):
    """Expose declared recipe contours, without capture, recognition or approval."""
    return deepcopy(_recipe_candidate_view(document, classification, recipe))


def _recipe_candidate_view(document, classification, recipe):
    result = classification or {}
    if (isinstance(recipe,dict) and recipe.get('schema')=='dwg-source-composites-v1' and
        recipe.get('source_sha256')==document['intake']['source_sha256'] and
        isinstance(recipe.get('components'),list) and all(isinstance(r,dict)for r in recipe['components'])):
        result = {**result, 'automatic_plan': {**result.get('automatic_plan', {}),
                                              'source_composite_materials': recipe['components']}}
    return result


def material_binding(row, local, rows, sources, decisions):
    """Resolve an explicit semantic link, not a new material generation path."""
    refs=local.get('material_candidate_refs')
    if not isinstance(refs,list)or not refs:return {'state':'unresolved','reason':'material_candidate_refs_required'}
    if local.get('category')!=row.get('category')or not str(local.get('reason')or'').strip():
        return {'state':'unresolved','reason':'exact_form_role_and_reason_required'}
    from dwg_semantic.recognition.candidate_config import candidate_config
    from dwg_semantic.recognition.source_map import geometry
    from shapely.ops import unary_union
    selected=[];shapes=[];seen=[]
    for ref in refs:
        try:target=resolve_candidate_ref(rows,ref)
        except WorkflowError:return {'state':'unresolved','reason':'material_candidate_ref_unknown_or_ambiguous'}
        if target['kind']not in MATERIAL_KINDS or ref in seen:
            return {'state':'unresolved','reason':'distinct_supported_material_candidates_required'}
        seen.append(ref)
        config,primary,ids,layers,references,conflicts=candidate_config(target,sources,decisions)
        if (not ids or not set(ids)<=set(row.get('source_entity_ids',[])) or conflicts or
            config.get('category')!=row.get('category') or not config.get('footprint_confirmed') or
            primary not in layers or set(ids)<=set(references)):
            return {'state':'unresolved','reason':'linked_material_not_adopted_or_source_role_conflict'}
        shape=geometry(config.get('footprint') or target)
        if shape is None:return {'state':'unresolved','reason':'linked_material_contour_invalid'}
        shapes.append(shape);selected.append(deepcopy(ref))
    original=geometry(row)
    if original is None or not unary_union(shapes).covers(original):
        return {'state':'unresolved','reason':'linked_material_does_not_cover_complete_form'}
    return {'state':'resolved','material_candidate_refs':selected,
        'reason':'explicit_adopted_source_bound_material_contours_cover_form',
        'validation_scope':'semantic_link_and_XY_contours_only_full_recipe_and_native_review_still_required'}


def role_records(document, classification, decisions, composites=None, *, _sources=None):
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    from dwg_semantic.recognition.candidate_config import candidate_config
    sources = {entity_key(e): e for e in model_entities(document)} if _sources is None else _sources
    overrides = decisions.get('object_overrides', {})
    mapping = decisions.get('layer_mapping', {})
    records = []
    rows=candidate_records(_recipe_candidate_view(document,classification,composites), copy_rows=False)
    for row in rows:
        if row['kind'] not in MATERIAL_KINDS | {'facade_unresolved_faces'} or not row.get('id'):
            continue
        local = overrides.get(row['id'], {})
        config, primary, ids, layers, references, conflicts = candidate_config(row, sources, decisions)
        exact_exclusion = (local.get('category') in {'reference', 'exclude'} and
                           isinstance(local.get('reason'), str) and bool(local['reason'].strip()))
        adopted = config.get('category') == row.get('category') and config.get('footprint_confirmed') is True
        inherited_adoption = any(mapping.get(_raw_layer(sources[k], decisions.get('source_tag_policy', 'effective')), {}).get('category') == row.get('category')
            and mapping.get(_raw_layer(sources[k], decisions.get('source_tag_policy', 'effective')), {}).get('footprint_confirmed') is True for k in ids)
        code = None
        binding=None
        if not exact_exclusion:
            if row['kind'] == 'facade_unresolved_faces':
                binding=material_binding(row,local,rows,sources,decisions)
                if binding['state']!='resolved':code = 'candidate_form_requires_semantic_review'
            elif conflicts or (inherited_adoption and not adopted) or (adopted and ids and set(ids) <= set(references)):
                code = 'candidate_role_conflict'
        records.append({'candidate_ref': row['candidate_ref'], 'candidate_id': row['id'],
            'source_entity_ids': ids, 'source_layers': layers, 'primary_source_layer': primary,
            'expected_category': row.get('category'), 'effective_category': config.get('category'),
            'semantic_subrole': row.get('semantic_subrole'), 'exact_decision': deepcopy(local) or None,
            'source_reference_ids': references, 'source_decision_conflicts': conflicts,
            'role_state': 'explicitly_not_material' if exact_exclusion else 'requires_semantic_review' if code else 'adopted_via_material_candidates' if binding else 'adopted' if adopted else 'not_adopted',
            'material_binding':binding,
            'issue_code': code, 'reason': local.get('reason'),
            'next_action': 'source-report --candidate-id; select exact candidate in decision-draft.json; edit-decisions; review current preview'})
    return records
