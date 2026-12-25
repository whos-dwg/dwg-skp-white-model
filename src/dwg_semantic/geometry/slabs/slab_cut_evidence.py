"""Read and merge persisted slab cut geometry evidence."""
from __future__ import annotations

from copy import deepcopy


def refresh_roof_snapshots(audit,slabs):
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    actual={g['id']:g for g in expand_groups(slabs)}
    refs={key for row in audit.get('changes',[])for region in row.get('cap_regions',[])for key in region.get('roof_component_ids',[])}
    audit['roofs']=[deepcopy(actual[k])for k in sorted(refs)if k in actual]


def merge_cut_audit(previous,revision,result,scope,slabs,policy):
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from dwg_semantic.geometry.slabs.slab_contacts import resolve_building_slab_cuts
    old=previous.get('base_component_cut_audit')or{}
    current=revision.get('base_component_cut_audit')or{}
    if policy.get('enabled')is False:
        audit=resolve_building_slab_cuts([],[],policy)['audit']
        audit['untouched_component_ids']=sorted(g['id']for g in result['groups']if g['category']!='slab')
        return audit
    sources=set(scope['material_source_ids'])
    old_original={g['id']:g for g in old.get('original_groups',[])}
    affected={k for k,g in old_original.items()if set(g.get('source_entity_ids',[]))&sources}
    originals={k:deepcopy(g)for k,g in old_original.items()if k not in affected}
    originals.update({g['id']:deepcopy(g)for g in current.get('original_groups',[])})
    rows={r['original_component_id']:deepcopy(r)for r in old.get('cuts',[])if r['original_component_id']not in affected}
    rows.update({r['original_component_id']:deepcopy(r)for r in current.get('cuts',[])})
    audit=deepcopy(current or old)
    audit.update(enabled=True,target_component_ids=sorted(originals),target_categories=sorted(policy['target_categories']),
        original_groups=[originals[k]for k in sorted(originals)],cuts=[rows[k]for k in sorted(rows)])
    cutters={g['id']:g for g in expand_groups(slabs)}
    used={key for r in rows.values()for key in r['rc_cutter_component_ids']}
    audit['cutters']=[deepcopy(cutters[k])for k in sorted(used)if k in cutters]
    actual_ids={g['id']for g in result['groups']if g['category']!='slab'}
    rules={}
    for row in audit['cuts']:
        if row['status']!='untouched_no_positive_intersection':
            for key in row['result_component_ids']:
                group=next(g for g in result['groups']if g['id']==key)
                rules[key]={'base_z_mm':group['base_z_mm'],'height_mm':group['height_mm']}
    audit['height_rules']=rules
    removed={r['original_component_id']for r in rows.values()if r['status']!='untouched_no_positive_intersection'}
    pre_cut=[g['id']for g in result['groups']if g['category']!='slab'and not g.get('original_component_id')]
    pre_cut += [k for k in originals if k in removed]
    audit['untouched_component_ids']=sorted(set(pre_cut)-removed)
    audit.update(all_pass=bool(old.get('all_pass',True)and current.get('all_pass',True)),
        removed_volume_mm3=sum(r['removed_volume_mm3']for r in rows.values()),result_component_count=len(actual_ids))
    return audit


def cut_replay_evidence(payload,decisions):
    """Check replay prerequisites after the caller authenticates the parent.

    No JSON flag grants authority here. The parent HMAC and exact artifacts are
    checked by change_impact/source_revision before this structural qualification.
    """
    policy=decisions.get('building_slab_cuts')
    if policy is None or isinstance(policy,dict)and policy.get('enabled')is False:return None,None
    from dwg_semantic.geometry.slabs.slab_contacts import TARGET_CATEGORIES, cut_policy_for_groups
    if (not isinstance(policy,dict)or policy.get('enabled')is not True or
        set(policy)-{'enabled','operation','target_component_ids','target_categories'}or
        policy.get('operation')!='subtract_rc_material_only'):
        return None,'invalid_or_unknown_rc_cut_policy_requires_full_review'
    for key in ('target_component_ids','target_categories'):
        rows=policy.get(key)
        if not isinstance(rows,list)or not rows or any(not isinstance(r,str)or not r for r in rows)or len(set(rows))!=len(rows):
            return None,'explicit_distinct_rc_targets_and_categories_required'
    if not set(policy['target_categories'])<=TARGET_CATEGORIES:return None,'rc_target_category_not_supported'
    audit=payload.get('base_component_cut_audit')or{}
    recipe=payload.get('opening_height_recipe')or{}
    if (audit.get('schema')!='dwg-building-slab-cuts-v1'or audit.get('enabled')is not True or
        recipe.get('schema')!='dwg-opening-height-replay-v1'or not isinstance(recipe.get('materials'),list)):
        return None,'certified_rc_originals_and_source_material_recipe_required'
    originals=audit.get('original_groups',[])
    source_ids={s for g in recipe['materials']for s in g.get('source_entity_ids',[])}
    ids={g['id']for g in originals}
    if (len(ids)!=len(originals)or any(not g.get('source_entity_ids')or not set(g['source_entity_ids'])<=source_ids for g in originals)or
        set(cut_policy_for_groups(policy,originals)['target_component_ids'])!=ids or
        set(audit.get('target_component_ids',[]))!=ids or
        set(audit.get('target_categories',[]))!=set(policy['target_categories'])):
        return None,'rc_target_originals_do_not_match_authenticated_source_recipe'
    from dwg_semantic.geometry.slabs.slab_validation import validate_building_cut_payload
    if validate_building_cut_payload(payload):return None,'authenticated_rc_cut_structure_is_not_replayable'
    from dwg_semantic.geometry.rc_target_binding import complete_material_targets
    return {'schema':'dwg-local-rc-cut-replay-v1','original_target_component_ids':sorted(ids),
        'source_entity_ids':sorted({s for g in originals for s in g['source_entity_ids']}),
        'complete_material_targets':complete_material_targets(payload),
        'basis':'authenticated_originals_then_original_height_and_RC_engines'},None
