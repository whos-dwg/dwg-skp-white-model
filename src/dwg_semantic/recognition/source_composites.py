"""Recognize explicitly supplied source composites."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.core.workflow_io import _read


COMPOSITE_FILE = 'source-composites.json'

COMPOSITE_SCHEMA = 'dwg-source-composites-v1'


def inherited_leaf_dispositions(classification, sources, decisions):
    """Derive nonphysical leaf roles only from explicitly disposed sole owners."""
    from collections import Counter, defaultdict
    from dwg_semantic.recognition.candidate_contract import candidate_records

    overrides = decisions.get('object_overrides', {})
    disposed = {key: value for key, value in overrides.items()
                if value.get('category') in {'reference', 'exclude'}
                and isinstance(value.get('reason'), str) and value['reason'].strip()}
    if not disposed:
        return {}
    declarations = decisions.get('source_dispositions', {})
    owners = defaultdict(list)
    unresolved_or_active = set()
    fields = ('source_entity_ids', 'constituent_source_ids', 'source_ids')
    for candidate in candidate_records(classification, copy_rows=False):
        key = candidate.get('id')
        leaves = {source for field in fields for source in (candidate.get(field) or [])
                  if isinstance(source, str)} & sources.keys()
        if isinstance(key, str) and key in disposed:
            for source in leaves:
                owners[source].append(key)
        elif key:
            unresolved_or_active.update(leaves)
    result = {}
    handles = Counter(str(row.get('handle') or row.get('source_handle') or '') for row in sources.values())
    for source, parents in owners.items():
        entity = sources[source]
        handle = str(entity.get('handle') or entity.get('source_handle') or '')
        if (source in unresolved_or_active or source in overrides or (handles[handle] == 1 and handle in overrides)
                or isinstance(declarations, dict) and source in declarations):
            continue
        choices = [disposed[key] for key in parents]
        result[source] = {'category': 'reference' if any(choice['category'] == 'reference'
                                                         for choice in choices) else 'exclude',
                          'reason': ' | '.join(dict.fromkeys(choice['reason'] for choice in choices)),
                          'parent_candidate_ids': sorted(set(parents))}
    return result


def apply_source_composites(document, classification, recipe, *, rules=None, decisions=None):
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    from dwg_semantic.recognition.plan_geometry import shape_of
    from shapely.errors import ShapelyError
    if not isinstance(recipe,dict) or recipe.get('schema') != COMPOSITE_SCHEMA or recipe.get('source_sha256') != document.get('intake',{}).get('source_sha256'):
        raise WorkflowError('補充輪廓格式或來源身分不符。')
    rows = recipe.get('components')
    if not isinstance(rows,list):raise WorkflowError('補充輪廓缺少 components 清單。')
    known = {entity_key(e) for e in model_entities(document)}
    automatic = classification.setdefault('automatic_plan',{})
    existing = [*automatic.get('wall_materials',[]),*automatic.get('columns',[]),
                *automatic.get('curtain_accessories',[]),*automatic.get('door_assemblies',[]),
                *[s for f in automatic.get('facade_systems',[]) for s in f.get('sections',[])]]
    ids = {r['id'] for r in existing}; candidates = []; topology_index = None
    for row in rows:
        if not isinstance(row,dict):raise WorkflowError('補充輪廓必須逐件提供物件資料。')
        identity, sources = row.get('id'), row.get('source_entity_ids')
        if (not isinstance(identity,str) or not identity or identity in ids or
            not isinstance(sources,list) or not sources or not all(isinstance(k,str) and k for k in sources) or
            len(set(sources)) != len(sources) or not set(sources) <= known or
            not isinstance(row.get('category'),str) or row.get('category') not in
            {'architectural_wall','structural_wall','column','curtain','curtain_accessory'}):
            raise WorkflowError('補充輪廓 ID、分類或來源綁定無效。')
        reason = row.get('reason')
        if not isinstance(reason,str) or not reason.strip():raise WorkflowError('補充輪廓須有本案來源依據。')
        try:
            if not isinstance(row.get('footprint'),dict):raise ValueError('missing footprint object')
            polygon = shape_of(row['footprint'])
            if polygon.geom_type != 'Polygon' or not polygon.is_valid or polygon.is_empty or polygon.area <= 0:
                raise ValueError('invalid polygon')
        except (KeyError,TypeError,ValueError,ShapelyError) as error:
            raise WorkflowError('補充輪廓不是有效的有界材料域。') from error
        # No height, Tag or confirmation may enter through the geometry file.
        allowed = {'id','category','source_entity_ids','source_layers','source_layer','footprint','reason','semantic_subrole','topology_evidence','construction'}
        if set(row)-allowed:raise WorkflowError('補充輪廓含未支援欄位；尺寸與分類確認請存於本案 decisions。')
        if row.get('topology_evidence')is not None:
            from dwg_semantic.recognition.local_topology import verify_local_topology_witness, topology_forbidden
            from dwg_semantic.recognition.plan_geometry import SourceIndex
            witness=row['topology_evidence']
            try:
                if set(witness['source_entity_ids'])!=set(sources)or shape_of(witness).symmetric_difference(polygon).area>.0001:
                    raise ValueError('composite differs from its exact topology witness')
                if topology_index is None:topology_index = SourceIndex(document)
                verify_local_topology_witness(topology_index,witness,automatic.get('wall_materials',[]),forbidden=topology_forbidden(automatic))
            except (KeyError,TypeError,ValueError)as error:raise WorkflowError('局部拓撲來源證據不符：'+str(error))from error
        candidate = deepcopy(row)
        candidate['source_layers'] = candidate.get('source_layers',[])
        candidate['geometry_evidence'] = reason
        candidate['geometry_origin'] = 'explicit_job_source_composites'
        if row.get('construction') is not None:
            from dwg_semantic.recognition.source_faces import capture, METHOD
            spec=row['construction']
            if (not isinstance(spec,dict) or set(spec)!={'method','precision_mm'} or spec['method']!=METHOD
                    or rules is None or row.get('topology_evidence')):
                raise WorkflowError('Native face construction requires its method, precision and actual job rules')
            try:
                from dwg_semantic.recognition.recognition_settings import recognition_settings
                if spec['precision_mm'] != recognition_settings(rules,(decisions or {}).get('recognition'))['precision_mm']:
                    raise ValueError('Constructor precision differs from the actual recognition rules/decisions')
                candidate['source_face_construction']=capture(document,sources,row['footprint'],
                    precision_mm=spec['precision_mm'],decision_id=identity)
                candidate['source_face_construction']['rules_sha256']=digest(rules)
            except (KeyError,TypeError,ValueError)as error:
                raise WorkflowError('Native face construction refused: '+str(error))from error
        candidates.append(candidate); ids.add(identity)
    automatic['source_composite_materials'] = candidates
    return classification


def attach_job_composites(job, document, classification):
    path = Path(job)/COMPOSITE_FILE
    if not path.is_file():return classification
    from dwg_semantic.recognition.source_profiles import load_job_rules
    decisions=_read(Path(job)/'decisions.json') if (Path(job)/'decisions.json').is_file() else None
    return apply_source_composites(document,classification,_read(path),rules=load_job_rules(Path(job)),decisions=decisions)


def contour_patch_recipe(context, decisions, patch):
    """Recheck an exported contour patch against the frozen source candidates."""
    if 'source_composites' not in patch:
        return None
    from dwg_semantic.core.primitives import finite_number
    from dwg_semantic.recognition.candidate_contract import candidate_records, material_binding
    from dwg_semantic.recognition.source_entities import model_entities, entity_key

    additions = patch['source_composites']
    if 'job_input_binding' not in patch or not isinstance(additions, dict) or not additions:
        raise WorkflowError('補充輪廓補丁需要本版工作輸入與精確候選。')
    document = context['document']
    classification = context['classification']
    faces = {}
    for row in candidate_records(classification, copy_rows=False):
        if row['kind'] == 'facade_unresolved_faces' and row.get('id') in additions:
            if row['id'] in faces:
                raise WorkflowError('補充輪廓候選 ID 不唯一：' + row['id'])
            faces[row['id']] = row
    path = Path(context['job']) / COMPOSITE_FILE
    recipe = _read(path) if path.is_file() else {
        'schema': COMPOSITE_SCHEMA, 'source_sha256': document['intake']['source_sha256'], 'components': []}
    if (not isinstance(recipe, dict) or recipe.get('schema') != COMPOSITE_SCHEMA
            or recipe.get('source_sha256') != document['intake']['source_sha256']
            or not isinstance(recipe.get('components'), list)
            or any(not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in recipe['components'])):
        raise WorkflowError('現有補充輪廓格式或來源身分不符。')
    components = {row['id']: row for row in recipe['components']}
    if len(components) != len(recipe['components']):
        raise WorkflowError('現有補充輪廓 ID 重複。')
    sources = {entity_key(row): row for row in model_entities(document)}
    overrides = decisions.get('object_overrides', {})
    selected = set()
    for identity, component in additions.items():
        face = faces.get(identity)
        if not face or not isinstance(component, dict):
            raise WorkflowError('補充輪廓缺當版的精確帷幕候選：' + identity)
        fields = ('source_entity_ids', 'category', 'footprint')
        ids = component.get('source_entity_ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(k, str) or k not in sources for k in ids):
            raise WorkflowError('補充輪廓需要精確置入來源 ID：' + identity)
        if not face.get('footprint') or any(component.get(k) != face.get(k) for k in fields):
            raise WorkflowError('補充輪廓需保留原始候選的閉合輪廓、用途與置入 ID：' + identity)
        key = component.get('id')
        if not isinstance(key, str) or key in selected or key in faces:
            raise WorkflowError('補充輪廓 ID 重複或與現有輪廓不符：' + identity)
        previous = components.get(key, {})
        mutable = {'reason', 'source_layer'}
        fixed = {'id', *fields} | previous.keys()
        if (set(component) - fixed - mutable or previous and
                any(component.get(k) != previous.get(k) for k in fixed - mutable)):
            raise WorkflowError('補充輪廓不可變更既有幾何或加入其他構造資料：' + identity)
        ref = {'kind': 'source_composite_materials', 'id': key}
        local = overrides.get(key, {})
        if (overrides.get(identity, {}).get('material_candidate_refs') != [ref]
                or not finite_number(local.get('base_z_mm')) or not finite_number(local.get('height_mm'))
                or local['height_mm'] <= 0):
            raise WorkflowError('補充輪廓須有精確材料候選引用及有效基底／高度：' + identity)
        components[key] = component
        selected.add(key)
    recipe['components'] = list(components.values())
    # Use the same strict polygon and source validation as full review.
    automatic = (classification or {}).get('automatic_plan') or {}
    checked = apply_source_composites(document, {'automatic_plan': dict(automatic)}, recipe,
                                      rules=context['rules'], decisions=decisions)
    rows = candidate_records(checked, copy_rows=False)
    for identity in additions:
        binding = material_binding(faces[identity], overrides[identity], rows, sources, decisions)
        if binding['state'] != 'resolved':
            raise WorkflowError(f'補充輪廓材料綁定無效：{identity} ({binding["reason"]})')
    return recipe
