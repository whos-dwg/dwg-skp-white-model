"""Plan a scoped repair using the current source construction."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.recognition.canonical_arrangement import SCHEMA
from dwg_semantic.recognition.closed_profile_evidence import CLOSED_PROFILES
from dwg_semantic.recognition.current_recognition import _initial_scope_dependencies
from dwg_semantic.sync.local_cad_document import _current_local_document, local_scope_guard


def build_local_contract_plan(document,selection,snapshot,*,action,context,target_entity_ids=None):
    """Return None for legacy scopes; never route a selection to whole-model."""
    from dwg_semantic.native.live_snapshot import _provenance, _validate_snapshot, _target_row
    from dwg_semantic.sync.live_mesh import _overlap_blockers, _fixed_live_standard
    from dwg_semantic.core.live_plan_contract import seal_live_repair_plan
    from dwg_semantic.core.primitives import json_sha256 as _digest
    from dwg_semantic.sync.model_sources import _families, _index
    from dwg_semantic.sync.model_sync import _desired
    from dwg_semantic.sync.model_leaves import _equal
    if selection is None or action!='replace_from_cad':return None
    handles={str(o.get('handle')or'')for o in selection.get('objects',[])}
    explicit=set(target_entity_ids or[])|set(snapshot.get('selection_entity_ids',[]))
    bound=[r for r in snapshot.get('entities',[])if (_provenance(r).get('source_planar_contract') or _provenance(r).get('source_construction') or _provenance(r).get('source_material_family_id'))
           and (set(map(str,_provenance(r).get('source_handles',[])))&handles or r['entity_id']in explicit)]
    if not bound:return None
    _validate_snapshot(snapshot)
    if action!='replace_from_cad':
        raise ValueError('A common-planar source family requires source-bound replacement; opening edits need explicit rebinding')
    if not context or context.get('status')!='aligned':raise ValueError('Current approved job context required')
    old=_index(document)
    family_rows=_families(snapshot,old,old)
    identities={r['entity_id']for r in bound}
    selected=[(members,keys)for members,keys in family_rows if identities&{m['entity_id']for m in members}]
    proofs=[_provenance(m)for members,_ in selected for m in members]
    closed_profiles=any(p.get('source_planar_contract',{}).get('method')==CLOSED_PROFILES for p in proofs)
    required=set().union(*(set((p.get('source_planar_contract') or p.get('source_construction') or {}).get('source_entity_ids',[]))for p in proofs))
    from dwg_semantic.geometry.material_catalog import catalog_for, SCHEMA as FAMILY_SCHEMA
    native_family=any(p.get('source_material_family_id')for p in proofs)
    if native_family:
        if not all(p.get('source_material_family_id')for p in proofs):
            raise ValueError('Constructed material local scope cannot mix unqualified legacy families')
        for members,keys in selected:
            c=catalog_for(members)
            required.update(c['sources'])
            required.update(k for r in c['materials']for k in r['source_entity_ids'])
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    actual_selected={entity_key(e)for e in model_entities(document)
        if str(e.get('source_handle',e.get('handle','')))in handles}
    classification=None
    from pathlib import Path
    from dwg_semantic.core.workflow_io import _read
    path=Path(context['job'])/'classification.json'
    if path.is_file():classification=_read(path)
    if any(p.get('source_planar_contract') for p in proofs):
        required|=_initial_scope_dependencies(document,context['rules'],context['decisions'],actual_selected,classification,closed_profiles=closed_profiles)
    extra=actual_selected-required
    slab_sources={key for system in context['decisions'].get('slabs',{}).get('systems',[])
                  for key in system.get('source_entity_ids',[])}
    if extra&slab_sources:
        raise ValueError('Selected whole-slab source requires its own explicit slab scope; selection was not filtered')
    for key in extra:
        e=next(e for e in model_entities(document)if entity_key(e)==key)
        config={**(context['decisions'].get('layer_mapping',{}).get(e.get('layer'))or{}),
                **(context['decisions'].get('object_overrides',{}).get(key)or{})}
        if config.get('category')not in ('reference','exclude'):
            raise ValueError('Selected extra source has no approved unchanged-reference role; selection was not filtered')
    current_doc,selected_ids=_current_local_document(document,selection,required,closed_profiles=closed_profiles,native_units=native_family)
    local_scope_guard(proofs,selected_ids)
    current=_index(current_doc);standard=_fixed_live_standard(snapshot)
    targets=[];create=[];unchanged=[]
    for members,keys in selected:
        desired=_desired(members,keys,old,current,snapshot,current_doc,standard,selection['observed_at_utc'],
                         context['rules'],context['decisions'])
        remaining=list(members)
        for row in desired:
            same=[m for m in remaining if _equal(m,row)]
            if len(same)>1:raise ValueError('Ambiguous actual local common-planar target')
            if same:remaining.remove(same[0]);unchanged.append(same[0]['entity_id'])
            else:create.append(row)
        targets.extend(_target_row(m)for m in remaining)
    blockers=_overlap_blockers(create,snapshot,{r['entity_id']for r in targets})
    if blockers:raise ValueError('Local common material collides with an unselected/protected actual target')
    from dwg_semantic.intake.cad_selection import selection_geometry_signature
    return seal_live_repair_plan({'schema':'dwg-skp-live-repair-plan-v1',
        'status':'ready_to_apply'if targets or create else'up_to_date','action':action,
        'modeling_standard':standard,'fixed_standard_audit':deepcopy(snapshot['root'].get('fixed_standard_audit')),
        'model':{'guid':snapshot['model']['guid'],'path':snapshot['model']['path'],
            'root_entity_id':snapshot['root']['entity_id'],'root_payload_sha256':snapshot['root'].get('payload_sha256'),
            'snapshot_context':{'root':deepcopy(snapshot['root']),'containers':deepcopy(snapshot.get('containers',[])),
                'entities':deepcopy(snapshot['entities']),'protected_entities':deepcopy(snapshot.get('protected_entities',[]))}},
        'source':{'path':document['intake']['source_path'],'sha256':document['intake']['source_sha256'],
            'manifest':deepcopy(document['intake']),'selection_sha256':_digest(selection),'items':[],
            'sync_selection':{'geometry_signature':selection_geometry_signature(selection),'selection_snapshot':deepcopy(selection)}},
        'targets':targets,'create':create,
        'difference_summary':{'unchanged_entity_ids':unchanged,'remove_count':len(targets),'create_count':len(create)},
        **({'native_material_family_contract':FAMILY_SCHEMA}if native_family else{}),
        'write_policy':{'active_model_only':True,'create_new_skp':False,'save_model':False,
            'single_undo_operation':True,'verify_before_commit':True},'planar_geometry_contract':SCHEMA})
