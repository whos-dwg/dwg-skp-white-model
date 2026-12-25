"""Identify and compare CAD source across revisions."""
from __future__ import annotations

import ntpath
import re
from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256
from dwg_semantic.core.workflow_observation import measured, record_work
from dwg_semantic.geometry.source_delta import LocalUnavailable, source_changes, source_rows


def replace_ids(value,mapping,*,source_change=None,_pattern=None):
    if _pattern is None:
        keys='|'.join(re.escape(k)for k in sorted(mapping,key=len,reverse=True))
        _pattern=re.compile(r'(?:(?<!\S)|(?<=/)|(?<=lintel:))('+keys+r')(?=$|[/ :]|-(?:rc-cut|under-roof)-\d)')if keys else re.compile(r'(?!)')
    if isinstance(value,dict):
        anchors={'handle','source_handle','source_handles','source_file','source_path','instance_path','source_instance_paths',
                 'system_instance_path','source_layer','source_layers','original_layer','effective_layer','block_layer','layer',
                 'category','semantic_role','semantic_subrole','opening_type','type','schema','units','input_units','status',
                 'mode','kind','operation','method','geometry_method','policy','tag','primary_tag','source_tags','original_zone_tags',
                 'primary_source_layer','boundary_source_layers','notes','reason','text','caption','title','label','description'}
        result={
            replace_ids(k, mapping, _pattern=_pattern): (
                deepcopy(v) if k in anchors else replace_ids(v, mapping, source_change=source_change, _pattern=_pattern)
            )
            for k, v in value.items()
        }
        # Generators publish this association as a sorted ID set. Candidate
        # hashes may change their lexical order after an identity-only rebind.
        # Restore the current representation before recipes/indexes are bound.
        for name in ('opening_ids','door_ids','door_opening_ids'):
            if isinstance(result.get(name),list)and all(isinstance(key,str)for key in result[name]):
                result[name]=sorted(result[name])
        if source_change and value.get('method') == 'native_closed_profiles_v1':
            old_sha, new_sha = source_change
            raw = value['source_entities']
            if value['source_manifest']['source_sha256'] == old_sha and value['source_geometry_sha256'] == json_sha256(raw):
                result['source_manifest']['source_sha256'] = new_sha
                result['source_geometry_sha256'] = json_sha256(result['source_entities'])
                result['opening_bindings'].sort(key=lambda row: row['id'])
                if 'decision_bindings_sha256' in value:
                    before = [value['material_vertical_intent'], value['opening_bindings']]
                    if value['decision_bindings_sha256'] == json_sha256(before):
                        after = [result['material_vertical_intent'], result['opening_bindings']]
                        result['decision_bindings_sha256'] = json_sha256(after)
        for name in ('instance_path','system_instance_path'):
            path=result.get(name)
            if isinstance(path,str)and path.startswith('SOURCE-OPENING-NETWORK:')and path in mapping:
                result[name]=mapping[path]
        return result
    if isinstance(value,list):
        return [replace_ids(v, mapping, source_change=source_change, _pattern=_pattern) for v in value]
    if isinstance(value,str):
        if value in mapping:return mapping[value]
        return _pattern.sub(lambda match:mapping[match.group(1)],value)
    return value


def candidate_rows(value):
    if isinstance(value,dict):
        if isinstance(value.get('id'),str)and isinstance(value.get('source_entity_ids'),list):yield value
        for v in value.values():yield from candidate_rows(v)
    elif isinstance(value,list):
        for v in value:yield from candidate_rows(v)


def identity_map(old,new,classification):
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.recognition.plan_geometry import stable_id, shape_of
    before,after=source_rows(old),source_rows(new)
    mapping={entity_key(before[k]):entity_key(after[k])for k in before.keys()&after.keys()}
    for key in before.keys()&after.keys():
        if before[key].get('source_id')and after[key].get('source_id'):
            if before[key]['source_id']in mapping and mapping[before[key]['source_id']]!=after[key]['source_id']:
                raise LocalUnavailable('ambiguous_source_hash_identity_rebinding_requires_full_review')
            mapping[before[key]['source_id']]=after[key]['source_id']
    # Candidate IDs are hashes of source IDs, sometimes also the exact footprint.
    # Recompute identities from certified geometry; do not recognize far sources.
    for row in candidate_rows(classification.get('automatic_plan',{})):
        identity=row['id'];refs=row['source_entity_ids'];updated=[mapping.get(s,s)for s in refs]
        if refs==updated or ':'not in identity:continue
        prefix=identity.split(':')[0]
        path=row.get('instance_path')
        if path==stable_id('SOURCE-OPENING-NETWORK',refs):
            mapping[path]=stable_id('SOURCE-OPENING-NETWORK',updated)
        options=[None]
        for name in ('footprint','clearance_footprint'):
            if row.get(name):options.append(shape_of(row[name]))
        matched=False
        for shape in options:
            if stable_id(prefix,refs,shape)==identity:
                mapping[identity]=stable_id(prefix,updated,shape);matched=True;break
        if not matched and len(identity.rsplit(':',1)[-1])==20:
            raise LocalUnavailable('candidate_identity_recipe_cannot_be_rebased:'+identity)
    return mapping


def delta_and_scope(old,new,previous,decisions,classification,*,current_classification=None):
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.recognition.plan_geometry import SourceIndex, active_plan_ids
    from shapely.ops import unary_union
    before,after,changed,delta,old_ids,new_ids=source_changes(old,new)
    slab_sources={s for g in previous['groups']if g['category']=='slab'for s in g.get('source_entity_ids',[])}
    if (old_ids|new_ids)&slab_sources:raise LocalUnavailable('slab_source_delta_requires_slab_dependency_path')
    from dwg_semantic.geometry.slabs.slab_cut_evidence import cut_replay_evidence
    cut_replay,cut_reason=cut_replay_evidence(previous,decisions)
    if cut_reason:raise LocalUnavailable(cut_reason)
    if decisions.get('opening_patches')or decisions.get('opening_selection_reviews'):raise LocalUnavailable('selection_opening_source_revision_requires_full_review')
    if not previous.get('opening_height_recipe'):raise LocalUnavailable('certified_pre_cut_source_recipe_required')
    indices=[measured('source_extent_index',SourceIndex,d)for d in (old,new)]
    active_before=measured('global_primary_plan_membership',active_plan_ids,indices[0],classification)
    active_after=measured('global_primary_plan_membership',active_plan_ids,indices[1],
        current_classification if current_classification is not None else classification)
    domain_changed=active_before^active_after
    shapes={}
    for index in indices:
        for key,lines in index.lines_by_id.items():
            record_work('source_extent_read',key)
            if lines:shapes.setdefault(key,[]).append(unary_union(lines).envelope)
    if any(k not in shapes for k in old_ids|new_ids):raise LocalUnavailable('changed_source_has_no_supported_planar_extent')
    settings=classification.get('automatic_plan',{}).get('settings',{})
    network=classification.get('automatic_plan',{}).get('source_network_config',{})
    radius=max(settings.get('door_host_search_mm',450)+settings.get('maximum_frame_recess_mm',150),
               network.get('host_search_mm',0)+network.get('frame_recess_mm',0),.6)
    selected=(old_ids|new_ids|domain_changed)-slab_sources
    recipes=previous['opening_height_recipe']
    rows=list(candidate_rows(classification.get('automatic_plan',{})))+recipes['materials']+recipes['openings']
    context_sources=domain_changed&slab_sources
    while True:
        prior=set(selected)
        domain=unary_union([shape.buffer(radius)for key in selected for shape in shapes.get(key,[])])
        selected.update(key for key,items in shapes.items()if key not in slab_sources and any(domain.intersects(p)for p in items))
        for row in rows:
            ids=set(row.get('source_entity_ids',[]))
            if ids&selected:selected.update(ids-slab_sources)
        _,needed=dependency_domain(classification.get('automatic_plan',{}),selected)
        selected.update(needed-slab_sources);context_sources.update(needed&slab_sources)
        if prior==selected:break
    materials=[g for g in recipes['materials']if set(g['source_entity_ids'])&selected]
    openings=[o for o in recipes['openings']if set(o['source_entity_ids'])&selected or set(o['neighbor_material_ids'])&{g['id']for g in materials}]
    selected.update(s for o in openings for s in o['source_entity_ids'])
    if not any(not(set(g['source_entity_ids'])&selected)for g in recipes['materials']):
        raise LocalUnavailable('no_unchanged_material_domain_outside_source_closure')
    candidates=[r['id']for r in rows if set(r.get('source_entity_ids',[]))&selected]
    invalid=[g['id']for g in previous['groups']if g['category']!='slab'and(set(g.get('source_entity_ids',[]))&selected or set(g.get('opening_ids',[]))&{o['id']for o in openings})]
    def extent(index,key):
        lines=index.lines_by_id.get(key,[])
        return list(unary_union(lines).bounds)if lines else None
    influence=[{'old_source_id':entity_key(before[k])if k in before else None,
        'new_source_id':entity_key(after[k])if k in after else None,'stable_instance':list(k),
        'old_bounds_mm':extent(indices[0],entity_key(before[k]))if k in before else None,
        'new_bounds_mm':extent(indices[1],entity_key(after[k]))if k in after else None}for k in sorted(changed)]
    return {'source_change':True,**({'rc_cut_replay':cut_replay}if cut_replay is not None else{}),
        'source_delta':{kind:[entity_key((after if kind!='deleted'else before)[k])for k in sorted(changed)if str(k)in keys]for kind,keys in delta.items()},
        'source_influence':influence,'scope_source_ids':sorted(selected),'material_source_ids':sorted(selected),
        'recognition_scope_source_ids':sorted(selected|domain_changed),
        'primary_plan_domain_change':{'previous_domains':classification.get('audits',{}).get('plan_domains',[]),
            'current_domains':(current_classification or classification).get('audits',{}).get('plan_domains',[]),
            'became_active_source_ids':sorted(active_after-active_before),
            'became_outside_source_ids':sorted(active_before-active_after)},
        'candidate_context_source_ids':sorted(context_sources),
        'opening_source_ids':sorted({s for o in openings for s in o['source_entity_ids']}),
        'opening_ids':sorted({o['id']for o in openings}),'host_material_ids':[g['id']for g in materials],
        'old_candidate_ids':sorted(set(candidates)),'invalidated_component_ids':invalid,
        'dependency_reason':'uncropped_old_and_new_source_extents_then_shared_candidate_and_opening_sources',
        'search_radius_mm':radius}


REFERENCES=frozenset({'host_ids','wall_id','wall_ids','door_ids','door_opening_ids','uncut_wall_material_id',
    'component_id','void_id','column_id','column_ids','source_candidate_id','alignment_candidate_id',
    'associated_shaft_id','host_material_ids','neighbor_material_ids'})


def candidate_references(value):
    result=set()
    if isinstance(value,dict):
        for key,item in value.items():
            if key in REFERENCES:
                if isinstance(item,str):result.add(item)
                elif isinstance(item,list):result.update(s for s in item if isinstance(s,str))
            if isinstance(item,(dict,list)):result.update(candidate_references(item))
    elif isinstance(value,list):
        for item in value:result.update(candidate_references(item))
    return result


def dependency_domain(plan,source_ids,initial_ids=()):
    """Expand actual candidate ownership/reference edges, never all source rows."""
    definitions={};edges=[]
    def walk(value):
        if isinstance(value,dict):
            identity=value.get('id');sources=set(value.get('source_entity_ids',[]))
            if isinstance(identity,str)and sources:
                definitions.setdefault(identity,set()).update(sources)
                edges.append((identity,candidate_references(value)))
            elif any(key in REFERENCES for key in value):edges.append((None,candidate_references(value)))
            for key,item in value.items():
                if key not in {'qa','counts','settings','source_accounting','precision_audits'}:walk(item)
        elif isinstance(value,list):
            for item in value:walk(item)
    walk(plan)
    current=set(initial_ids)|{key for key,sources in definitions.items()if sources&set(source_ids)}
    while True:
        prior=set(current)
        for owner,refs in edges:
            if owner in current or refs&current:
                if owner is not None:current.add(owner)
                current.update(refs&definitions.keys())
        if prior==current:break
    sources=set(source_ids)|{s for key in current for s in definitions.get(key,())}
    return current,sources
