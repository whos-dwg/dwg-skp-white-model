"""Narrow saved-copy append contract for the existing revise/prepare/build path.

The adopted job, its recipe/QA and native file are immutable inputs. A new
review/approval still governs the additions. Unsupported old-leaf changes fail.
"""
import json
from copy import deepcopy
from pathlib import Path

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import digest_file, json_sha256 as digest
from dwg_semantic.core.workflow_io import _read

SCHEMA='dwg-additive-revision-v1'


def material_scope(value):
    if not isinstance(value,dict):raise ValueError('material_scope must be an object')
    for field in ('protected_candidate_ids','added_candidate_ids'):
        ids=value.get(field)
        if (not isinstance(ids,list) or not ids or any(not isinstance(k,str) or not k.strip() for k in ids)
                or len(ids)!=len(set(ids))):raise ValueError(field+' must contain unique exact IDs')
    if set(value['protected_candidate_ids'])&set(value['added_candidate_ids']):raise ValueError('protected/added candidates overlap')
    if not isinstance(value.get('relations'),list):raise ValueError('relations must be an explicit list')
    pairs=set()
    for relation in value['relations']:
        if not isinstance(relation,dict):raise ValueError('material relation must be an object')
        a,b=relation.get('protected_candidate_id'),relation.get('added_candidate_id')
        if (a not in value['protected_candidate_ids'] or b not in value['added_candidate_ids']
                or not isinstance(relation.get('reason'),str) or not relation['reason'].strip() or (a,b) in pairs):
            raise ValueError('material relation requires unique protected/added IDs and a reason')
        pairs.add((a,b))
    return value


def baseline(scope, document):
    from dwg_semantic.recognition.base_selection import select_base
    try:
        if scope['schema']!=SCHEMA:raise ValueError('unsupported additive schema')
        if digest_file(scope['current'])!=scope['current_sha256']:raise ValueError('current pointer changed')
        selected=select_base(document['intake']['source_path'],current=scope['current'],
                             scheme=scope['scheme'],intent=scope['intent'])
        row=selected['selected']
        if (selected['status']!='selected' or selected['reuse_level']!='delivered_artifact'
                or Path(row['job']).resolve()!=Path(scope['base_job']).resolve()):
            raise ValueError('G1 adopted delivered base is absent, ambiguous or changed')
        if set(scope['base_files'])!={*row['reuse_inputs'],'review.json','approval.json','model.plan.json','delivery_qa.json'}:
            raise ValueError('base input/recipe/QA protection is incomplete')
        for name,sha in scope['base_files'].items():
            if digest_file(Path(scope['base_job'])/name)!=sha:raise ValueError('base recipe/QA changed: '+name)
        if row['delivery']['path']!=scope['native_base']['path'] or row['delivery']['sha256']!=scope['native_base']['sha256']:
            raise ValueError('native base identity changed')
        payload=_read(Path(scope['base_job'])/'model.plan.json')
        if digest(payload)!=scope['native_base']['payload_sha256']:raise ValueError('base payload changed')
        old={r['id']:r for r in [*payload['groups'],*payload.get('references',[])]}
        original=payload.get('automatic_recognition_transfer',{}).get('material_candidate_ids',[])
        materials=material_scope(scope['material_scope'])
        if (set(materials['protected_candidate_ids'])!=set(original)
                or set(materials['added_candidate_ids'])&{*original,*old}):
            raise ValueError('new candidates may not impersonate adopted originals')
        if set(old)!=set(scope['protected_component_ids']) or set(old)!=set(scope['protected_native']):
            raise ValueError('protection must include every original physical/reference leaf')
        for key,r in old.items():
            if json.loads(scope['protected_native'][key]['attributes']['provenance'])!=r:
                raise ValueError('original native source provenance does not match adopted plan: '+key)
        return payload
    except (KeyError,TypeError,ValueError,OSError) as error:
        raise WorkflowError('只新增補件基底無效；保留原件，先釐清基底或走完整意圖修訂：'+str(error)) from error


def prepare_scope(job, request, document):
    from dwg_semantic.recognition.base_selection import select_base
    from dwg_semantic.sync.route_preflight import preflight
    from dwg_semantic.native.native_revision import read_protected_base
    if (not isinstance(request,dict) or request.get('schema')!=SCHEMA
            or any(not isinstance(request.get(k),str) or not request[k].strip()
                   for k in ('current','scheme','intent','confirmed_base','reason'))):
        raise WorkflowError('補件需明示 current／scheme／intent／confirmed_base／reason。')
    selected=select_base(document['intake']['source_path'],current=request['current'],
                         scheme=request['scheme'],intent=request['intent'])
    row=selected.get('selected')
    if (not row or selected['reuse_level']!='delivered_artifact' or Path(row['job']).resolve()!=Path(job).resolve()
            or Path(request['confirmed_base']).resolve()!=Path(row['delivery']['path']).resolve()):
        raise WorkflowError('補件須使用 G1 唯一採用且已有有效 QA 的明確交付基底。')
    payload=_read(Path(job)/'model.plan.json')
    ids=[r['id']for r in [*payload['groups'],*payload.get('references',[])]]
    if set(request.get('protected_component_ids',[]))!=set(ids):
        raise WorkflowError('補件保護範圍須明示全部原件，不得縮小或重疊新增範圍。')
    try:materials=deepcopy(material_scope(request.get('material_scope')))
    except ValueError as error:raise WorkflowError('補件 material_scope 無效：'+str(error)) from error
    original=payload.get('automatic_recognition_transfer',{}).get('material_candidate_ids',[])
    # Raw extrusion and prepartitioned/deleted candidates require full intent
    # revision; this path does not invent a general model migration engine.
    if (not original or set(materials['protected_candidate_ids'])!=set(original)
            or {*original,*ids}&set(materials['added_candidate_ids'])):
        raise WorkflowError('補件需完整已採用候選與獨立新增候選；不支援的舊構造請走完整意圖修訂。')
    # Actual G2 observation follows cheap scope validation; never replace an
    # unsaved active model with disk or ask for selection on this batch path.
    route=preflight(job,task='geometry-sync',scope='saved-copy',confirmed_base=request['confirmed_base'],
                    current=request['current'],scheme=request['scheme'],intent=request['intent'])
    if route['status']!='ready' or route['route']!='saved_copy_revise_review':
        raise WorkflowError('補件 saved-copy 前檢未通過：'+str(route))
    binding={'path':row['delivery']['path'],'sha256':row['delivery']['sha256'],'payload_sha256':digest(payload)}
    scope={'schema':SCHEMA,'base_job':str(Path(job).resolve()),'current':str(Path(request['current']).resolve()),
        'current_sha256':digest_file(request['current']),'scheme':request['scheme'],'intent':request['intent'],
        'reason':request['reason'],'material_scope':materials,'protected_component_ids':sorted(ids),
        'native_base':binding,'base_files':{name:digest_file(Path(job)/name)for name in
            {*row['reuse_inputs'],'review.json','approval.json','model.plan.json','delivery_qa.json'}},
        'protected_native':read_protected_base(binding,payload)}
    baseline(scope,document)
    return scope


def check_job(job, document, decisions):
    scope=decisions.get('additive_revision')
    if scope is not None:
        baseline(scope,document)
        config=decisions.get('material_partition')
        if not isinstance(config,dict) or config.get('enabled') is not True:
            raise WorkflowError('只新增補件需明示啟用 material_partition 與材料優先序。')


def attach(payload, document, decisions):
    scope=decisions.get('additive_revision')
    if not scope:return payload
    old=baseline(scope,document)
    expected={r['id']:r for r in [*old['groups'],*old.get('references',[])]}
    actual={r['id']:r for r in [*payload['groups'],*payload.get('references',[])]}
    changed=[key for key,row in expected.items() if actual.get(key)!=row]
    added=set(scope['material_scope']['added_candidate_ids'])
    def lineage(row):
        return {row['id'],row.get('automatic_recognition_id'),
                row.get('material_partition_evidence',{}).get('source_candidate_id'),*row.get('host_lineage_ids',[])}
    new=[r for r in payload['groups'] if r['id']not in expected]
    if changed or any(not lineage(r)&added for r in new) or any(r['id']not in expected for r in payload.get('references',[])):
        raise WorkflowError('只新增補件會改動原件／新增範圍不符；需完整意圖修訂：'+str(changed))
    payload['native_base']=deepcopy(scope['native_base'])
    payload['additive_preservation']=deepcopy(scope)
    return payload
