"""Keep complete source-material RC selections attached across regeneration.

Only authenticated parent targets are inputs. Selecting every existing pre-cut
part of a source material proves a complete material selection. A partial part
selection remains exact; it is never silently expanded to its whole source.
"""
from copy import deepcopy

from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.workflow_observation import record_work


def belongs(group,identity):
    key=group.get('wall_under_roof_original_component_id',group['id'])
    return key==identity or key.startswith(identity+'/')or key.startswith(identity+'-under-roof-')


def complete_material_targets(payload):
    audit=payload['base_component_cut_audit']
    originals={g['id']:g for g in audit['original_groups']}
    outputs={key for row in audit['cuts']for key in row['result_component_ids']}
    before=[g for g in payload['groups']if g['category']!='slab'and g['id']not in outputs|originals.keys()]
    before+=list(originals.values())
    result=[]
    for raw in payload['opening_height_recipe']['materials']:
        parts=[g for g in before if belongs(g,raw['id'])]
        if parts and all(g['id']in originals for g in parts):
            result.append({'material_id':raw['id'],'category':raw['category'],
                'source_entity_ids':deepcopy(raw['source_entity_ids']),
                'original_target_component_ids':sorted(g['id']for g in parts)})
    proved={r['material_id']for r in result}
    # A shared source is a complete selector only if every raw material using
    # it was selected; otherwise a changed candidate could widen a partial cut.
    return [row for row in result if all(raw['id']in proved for raw in payload['opening_height_recipe']['materials']
        if set(raw['source_entity_ids'])&set(row['source_entity_ids']))]


def rebind_targets(decisions,previous,candidate,scope):
    evidence=scope.get('rc_cut_replay')
    if not evidence:return
    policy=decisions['building_slab_cuts']
    selected=set(scope['material_source_ids'])
    anchors=[row for row in evidence['complete_material_targets']if selected&set(row['source_entity_ids'])]
    if not anchors:return
    old_targets=set(previous['base_component_cut_audit']['target_component_ids'])
    targets=set(old_targets);changes=[]
    materials=candidate['opening_height_recipe']['materials']
    deleted=set(scope.get('source_delta',{}).get('deleted',[]))
    for row in anchors:
        authorized={s for anchor in anchors if anchor['category']==row['category']for s in anchor['source_entity_ids']}
        matches=[g for g in materials if set(g['source_entity_ids'])&set(row['source_entity_ids'])and
            set(g['source_entity_ids'])<=authorized and g['category']==row['category']]
        if not matches and not set(row['source_entity_ids'])<=deleted:
            raise WorkflowError('RC 完整來源材料目標缺可證明的目前來源域；須保留明確選取範圍。')
        current=[g['id']for g in candidate['groups']if any(belongs(g,raw['id'])for raw in matches)]
        targets.difference_update(row['original_target_component_ids']);targets.update(current)
        if sorted(current)!=row['original_target_component_ids']:
            changes.append({'old_material_id':row['material_id'],'current_material_ids':sorted(g['id']for g in matches),
                'source_entity_ids':row['source_entity_ids'],'old_target_component_ids':row['original_target_component_ids'],
                'current_target_component_ids':sorted(current),'basis':'every_authenticated_pre_cut_material_part_was_explicitly_selected'})
            record_work('rc_target_rebinding',row['material_id'])
    policy['target_component_ids']=sorted(targets)
    if not targets:policy['enabled']=False
    scope['rc_cut_replay'].update(target_rebindings=changes,current_target_component_ids=sorted(targets),
        removed_target_component_ids=sorted(old_targets-targets))
