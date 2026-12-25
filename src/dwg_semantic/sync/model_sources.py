"""Source rows and dependency families for complete-model sync."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.primitives import layer_of
from dwg_semantic.native.live_snapshot import _provenance
from dwg_semantic.recognition.source_entities import model_entities
from dwg_semantic.sync.sync_observation import _fail, _rules, _state_time


def _historical_sources(snapshot,old,current):
    """Keep deletions traceable after an earlier unsaved add/local revision."""
    archived={}
    present_handles={str(e.get('source_handle',e.get('handle','')))for e in (*old.values(),*current.values())}
    for row in snapshot['entities']:
        proof=_provenance(row);state=proof.get('model_sync_source_state')or{}
        for k,e in (proof.get('source_material_family')or{}).get('sources',{}).items():
            if k not in old and k not in current:archived.setdefault(k,(_state_time({}),deepcopy(e)))
        for key,e in {**state.get('entities',{}),**state.get('opening_entities',{}),**state.get('height_annotation_entities',{})}.items():
            if key in old or key in current:continue
            if key not in archived or _state_time(state)>archived[key][0]:archived[key]=(_state_time(state),deepcopy(e))
        revision=proof.get('cad_live_revision')or{}
        for obj in revision.get('selection_snapshot',{}).get('objects',[]):
            h=str(obj.get('handle',''))
            if not h or h in present_handles:continue
            key='cad-live:'+str(revision.get('base_source_sha256',''))[:16]+':'+h+':'+str(revision.get('geometry_signature',''))[:20]
            archived.setdefault(key,(_state_time({}),{'entity_id':key,'source_handle':h,'layer':obj.get('properties',{}).get('Layer'),
                'type':obj.get('object_type'),'historical_live_selection':True}))
    return {**old,**{k:e for k,(_,e)in archived.items()}}


def _index(document):
    rows=model_entities(document);result={}
    for e in rows:
        key=e.get('entity_id')
        if not key or key in result:_fail('CAD 整模有缺少或重複的來源實例 ID。')
        result[key]=e
    # Resolved INSERT containers are not material primitives, but their own
    # source identity remains necessary to track a bound opening symbol.
    containers=[e for e in document.get('entities',[])if e.get('owner_block')in ('*Model_Space','Model','model','MODEL_SPACE')]
    containers += [e for e in document.get('resolved_instances',[])if e.get('root_space','*Model_Space')=='*Model_Space']
    for e in containers:
        if e.get('type')in ('INSERT','BLOCK_REFERENCE')and e.get('entity_id')not in result:
            result[e['entity_id']]={**deepcopy(e),'_sync_container_evidence_only':True}
    return result


def _source_refs(proof,old,current):
    available={**old,**current};found={x for x in proof.get('source_entity_ids',[])if x in available}
    family=proof.get('source_material_family')or{}
    found.update(k for r in family.get('materials',[])for k in r['source_entity_ids'])
    found.update(family.get('sources',{}))
    for coverage in proof.get('partition_source_coverage',[]):
        ids=coverage.get('source_entity_ids')if isinstance(coverage,dict)else None
        if not isinstance(ids,list)or not ids or any(not isinstance(k,str)or k not in available for k in ids):
            _fail('分割材料的獨立來源覆蓋相依不完整；需要來源綁定的重新審查。')
        found.update(ids)
    handles=set(map(str,proof.get('source_handles',[])))
    for h in handles:
        if any(str(available[k].get('source_handle',available[k].get('handle','')))==h for k in found):continue
        matches={k for k,e in available.items()if str(e.get('source_handle',e.get('handle','')))==h}
        if len(matches)!=1:_fail('來源 handle 沒有唯一實例對應，不能用最近位置猜測：'+h)
        found.update(matches)
    if not found:_fail('白模構件缺少可追溯的來源實例。')
    return found


def _families(snapshot,old,current):
    result=[]
    for row in snapshot['entities']:
        refs=_source_refs(_provenance(row),old,current)
        contract=_provenance(row).get('source_planar_contract') or {}
        if contract.get('method')=='native_closed_profiles_v1':
            refs.update(contract['material_source_entity_ids'])
        family=_provenance(row).get('source_material_family_id')
        overlaps=[i for i,(others,keys)in enumerate(result)if keys&refs or
                  (family and any(_provenance(o).get('source_material_family_id')==family for o in others))]
        members=[row]
        for i in reversed(overlaps):
            others,keys=result.pop(i);members+=others;refs|=keys
        result.append((members,refs))
    return sorted(result,key=lambda r:sorted(r[1]))


def _opening_source_keys(proofs,snapshot,old,current,rules=None):
    """Resolve both initial-build and live-cut opening bindings by identity.

    Initial builds store the opening record ID in opening_ids; live cuts store
    selection_opening_source_entity_ids. Never treat a bound initial window's
    reference outline as a newly added curtain solid.
    """
    available={**old,**current}
    keys={k for p in proofs for k in p.get('selection_opening_source_entity_ids',[])}
    from dwg_semantic.recognition.closed_profile_evidence import closed_opening_bindings
    try:bindings=closed_opening_bindings(proofs)
    except (KeyError,TypeError,ValueError)as error:_fail(str(error))
    keys|={k for binding in bindings.values()for k in binding['source_entity_ids']}
    for identity in {k for p in proofs for k in p.get('opening_ids',[])}:
        references=[r for r in snapshot.get('references',[]) if r.get('group_id')==identity
                    and _provenance(r).get('category')=='opening']
        if len(references)>1:_fail('開口來源參考 ID 不唯一，不能猜測來源綁定：'+identity)
        if references:
            keys|=_source_refs(_provenance(references[0]),old,current)
        elif identity in available:
            from dwg_semantic.recognition.classifier import _is_layer
            if any(_is_layer(layer_of(e),'opening',rules if rules is not None else _rules()) for e in (old.get(identity),current.get(identity)) if e):
                keys.add(identity)
    return keys
