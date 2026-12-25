"""Geometry and scope of a local slab change."""

from copy import deepcopy


def changed_stair_targets(old,new):
    from dwg_semantic.geometry.intent_impact import _targets
    before=old.get('slabs',{}).get('stair_opening_bindings',{})
    after=new.get('slabs',{}).get('stair_opening_bindings',{})
    if not isinstance(before,dict)or not isinstance(after,dict):return set()
    return {key for key in before.keys()|after.keys()if _targets(before.get(key))!=_targets(after.get(key))}


def refresh_stair_owner_mirrors(old,new,classification,*,document=None):
    """Drop only unchanged, authenticated generated mirrors for moved owners.

    The original standard binder recreates them from current source candidates.
    An edited mirror is evidence conflict and remains visible to that binder.
    Callers must authenticate the historical decisions before using this helper.
    """
    changed=changed_stair_targets(old,new)
    if not changed:return new
    def generated(value):
        return {r['id']:r for s in value.get('slabs',{}).get('systems',[])for r in s.get('openings',[])
            if r.get('evidence',{}).get('method')=='fixed_standard_entire_source_bound_stair_enclosure'}
    prior=generated(old);replay=deepcopy(old)
    for system in replay['slabs']['systems']:
        system['openings']=[r for r in system.get('openings',[])if r.get('id')not in prior]
    from dwg_semantic.geometry.modeling_standard import apply_standard_decisions
    if apply_standard_decisions(replay,classification,document=document)or generated(replay)!=prior:return new
    current=generated(new)
    related={key for key,row in prior.items()if row['evidence']['source_candidate_id']in changed}
    if any(current.get(key)!=prior[key]for key in related):return new
    if any(r['evidence']['source_candidate_id']in changed and key not in prior for key,r in current.items()):return new
    result=deepcopy(new)
    for system in result['slabs']['systems']:
        system['openings']=[r for r in system.get('openings',[])if r.get('id')not in related]
    return result


def building_scope(base,previous,old_slabs,new_slabs,scope,decisions):
    from dwg_semantic.geometry.slabs.whole_slabs import expand_groups
    from dwg_semantic.recognition.plan_geometry import shape_of
    from shapely.ops import unary_union
    changed=set(scope['slab_system_ids'])
    regions=[g for g in expand_groups(old_slabs+new_slabs)if g.get('slab_system_id')in changed]
    old_regions=[g for g in expand_groups(old_slabs)if g.get('slab_system_id')in changed]
    new_regions=[g for g in expand_groups(new_slabs)if g.get('slab_system_id')in changed]
    events=sorted({z for g in regions for z in (g['base_z_mm'],g['top_z_mm'])})
    affected=[]
    for low,high in zip(events,events[1:]):
        z=(low+high)/2
        before=unary_union([shape_of(g)for g in old_regions if g['base_z_mm']<z<g['top_z_mm']])
        after=unary_union([shape_of(g)for g in new_regions if g['base_z_mm']<z<g['top_z_mm']])
        difference=before.symmetric_difference(after)
        if difference.area>.001:affected.append(difference)
    influence=unary_union(affected)
    recipe=base['opening_height_recipe']
    selected={g['id']for g in recipe['materials']if shape_of(g).intersection(influence).area>.001}
    def cap(groups):return max((g['base_z_mm']for g in expand_groups(groups)if g.get('slab_role')=='overhead_slab'),default=None)
    if cap(old_slabs)!=cap(new_slabs):
        implicit=[]
        for g in recipe['materials']:
            config={**decisions.get('layer_mapping',{}).get(g['source_layer'],{}),**decisions.get('object_overrides',{}).get(g['id'],{})}
            if config.get('height_mm')is None:implicit.append(g['id'])
        selected.update(implicit);scope['global_temporary_roof_envelope_dependents']=implicit
    if scope.get('cut_policy_changed'):
        target_sources={s for g in previous.get('base_component_cut_audit',{}).get('original_groups',[])for s in g['source_entity_ids']}
        targets=set((decisions.get('building_slab_cuts')or{}).get('target_component_ids',[]))
        for g in [*previous['groups'],*previous.get('wall_under_roof_audit',{}).get('original_groups',[])]:
            if g['id']in targets or g.get('wall_under_roof_original_component_id')in targets:
                target_sources.update(g.get('source_entity_ids',[]))
        selected.update(g['id']for g in recipe['materials']if g['id']in targets or target_sources&set(g['source_entity_ids']))
    materials={g['id']:g for g in recipe['materials']};openings={o['id']:o for o in recipe['openings']}
    active=set()
    while True:
        before=(len(selected),len(active))
        sources={s for k in selected for s in materials[k]['source_entity_ids']}
        selected.update(k for k,g in materials.items()if sources&set(g['source_entity_ids']))
        active.update(k for k,o in openings.items()if selected&set(o['neighbor_material_ids']))
        selected.update(k for o in active for k in openings[o]['neighbor_material_ids'])
        if before==(len(selected),len(active)):break
    sources={s for k in selected for s in materials[k]['source_entity_ids']}
    opening_sources={s for k in active for s in openings[k]['source_entity_ids']}
    invalid=[g['id']for g in previous['groups']if g['category']!='slab'and(sources&set(g.get('source_entity_ids',[]))or active&set(g.get('opening_ids',[])))]
    scope.update(source_change=True,material_source_ids=sorted(sources),opening_source_ids=sorted(opening_sources),
        opening_ids=sorted(active),host_material_ids=sorted(selected),invalidated_component_ids=invalid,old_candidate_ids=[],
        slab_influence_regions=[{'id':g['id'],'system_id':g['slab_system_id'],'base_z_mm':g['base_z_mm'],
            'top_z_mm':g['top_z_mm'],'outer':deepcopy(g['outer']),'holes':deepcopy(g.get('holes',[]))}for g in regions])
    return scope
