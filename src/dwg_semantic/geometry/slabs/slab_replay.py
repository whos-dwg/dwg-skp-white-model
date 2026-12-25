"""Canonical slab audit merging; construction stays in slab_modeling."""

from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256 as fingerprint
from dwg_semantic.core.workflow_observation import measured
from dwg_semantic.geometry.slabs.whole_slabs import compact_whole_audit, source_prism_groups

SCHEMA='dwg-slab-replay-v1'


def _rows(rows):
    return sorted({fingerprint(r):deepcopy(r)for r in rows}.values(),key=lambda r:(str(r.get('id',r.get('component_id',''))),fingerprint(r)))


def _intersections(groups):
    from shapely.geometry import Polygon
    from shapely.strtree import STRtree
    shapes=[Polygon(g['outer'],g.get('holes',[]))for g in groups]
    tree=STRtree(shapes);overlaps=[];joins=[]
    for i,shape in enumerate(shapes):
        for j in sorted(int(k)for k in tree.query(shape)):
            if j<=i:continue
            a,b=groups[i],groups[j];area=shape.intersection(shapes[j]).area
            height=min(a['top_z_mm'],b['top_z_mm'])-max(a['base_z_mm'],b['base_z_mm'])
            pair={'component_ids':[a['id'],b['id']],'system_ids':[a['slab_system_id'],b['slab_system_id']]}
            if area>1e-6 and height>1e-6:overlaps.append({**pair,'area_mm2':area,'height_mm':height,'volume_mm3':area*height})
            elif a['slab_system_id']!=b['slab_system_id']:
                if area>1e-6 and abs(height)<=1e-6:joins.append({**pair,'contact':'horizontal_face','area_mm2':area})
                elif area<=1e-6 and height>1e-6:
                    edge=shape.boundary.intersection(shapes[j].boundary).length
                    if edge>1e-6:joins.append({**pair,'contact':'vertical_face','edge_length_mm':edge,'contact_height_mm':height})
    return overlaps,joins


def canonical_result(result,config):
    result=deepcopy(result)
    compact_whole_audit(result)
    whole=result.get('whole_slab_audit')
    if whole is not None:
        whole['systems']=_rows(whole['systems'])
    groups=sorted(source_prism_groups(result),key=lambda row:row['id']) if whole else result['groups']
    overlaps,joins=measured('global_slab_join_validation',_intersections,groups)
    result['blockers']=[b for b in result.get('blockers',[])if not isinstance(b,dict)or b.get('code')!='slab_positive_volume_overlap']
    result['blockers'].extend({'code':'slab_positive_volume_overlap',**r}for r in overlaps)
    try:
        decisions_digest = fingerprint(config)
    except ValueError:
        # Keep the field-level blockers while withholding a replay recipe for
        # configuration that cannot be serialized as canonical JSON.
        decisions_digest = None
        result['blockers'].append({'code': 'slab_config_not_canonical_json'})
    audit=result['slab_audit'];audit.update(decisions_digest=decisions_digest,unresolved_overlaps=overlaps,accepted_joins=joins)
    for key,value in audit.items():
        if isinstance(value,list)and all(isinstance(r,dict)for r in value):audit[key]=_rows(value)
    result['groups'].sort(key=lambda r:r['id']);result['tag_mapping']=_rows(result['tag_mapping'])
    audit['counts']={**audit.get('counts',{}),**{k:len(audit.get(k,[]))for k in ('systems','assemblies','zones','openings')},
        'groups':len(groups),'blockers':len(result['blockers'])}
    audit['all_pass']=not result['blockers']
    if 'step_risers'in audit:audit['step_riser_count']=len(audit['step_risers'])
    if whole is not None:whole['all_pass']=not result['blockers']
    if decisions_digest is not None:
        result['slab_replay_recipe']={'schema':SCHEMA,'config':deepcopy(config)}
    else:
        result.pop('slab_replay_recipe', None)
    return result


def select_result(result,systems):
    result=deepcopy(result)
    result['groups']=[g for g in result['groups']if g.get('slab_system_id')in systems]
    audit=result['slab_audit']
    for key,value in audit.items():
        if not isinstance(value,list):continue
        if key in ('unresolved_overlaps','accepted_joins'):audit[key]=[];continue
        audit[key]=[r for r in value if (r.get('system_id',r.get('id'))in systems
            or not any(k in r for k in ('system_id','id','system_ids')))]
    if 'whole_slab_audit'in result:
        whole=result['whole_slab_audit'];whole['systems']=[r for r in whole['systems']if r['system_id']in systems]
    result.pop('slab_replay_recipe',None)
    return result


def merge_results(previous,delta,systems,config):
    all_ids={r['id']for r in previous['slab_audit']['systems']}
    old=select_result(previous,all_ids-set(systems))
    old_config=previous.get('slab_replay_recipe',{}).get('config')
    if old_config:
        rebind_unchanged_slab_metadata(old,{'slabs':old_config,'source_tag_policy':old_config.get('source_tag_policy','effective')},
            {'slabs':config,'source_tag_policy':config.get('source_tag_policy','effective')})
    result=deepcopy(delta)
    result['groups']=old['groups']+result['groups']
    result['blockers']=old.get('blockers',[])+result.get('blockers',[])
    result['warnings']=old.get('warnings',[])+result.get('warnings',[])
    for key,value in old['slab_audit'].items():
        if isinstance(value,list):result['slab_audit'][key]=_rows(value+result['slab_audit'].get(key,[]))
    if 'whole_slab_audit'in old or 'whole_slab_audit'in delta:
        a=old.get('whole_slab_audit');b=delta.get('whole_slab_audit')
        if a and b:
            result['whole_slab_audit']={**b,'systems':a['systems']+b['systems']}
        elif a:result['whole_slab_audit']=a
    return canonical_result(result,config)


def from_payload(payload):
    groups=[deepcopy(g)for g in payload['groups']if g['category']=='slab']
    tags={g['tag']for g in groups}
    result={k:deepcopy(payload[k])for k in ('slab_audit','whole_slab_audit','annotation_binding_audit','slab_replay_recipe')if k in payload}
    result.update(groups=groups,tag_mapping=[deepcopy(r)for r in payload['tag_mapping']if r['tag']in tags],blockers=[],warnings=[])
    compact_whole_audit(result)
    return result


def rebind_unchanged_slab_metadata(payload,old_decisions,decisions):
    """Only called on an ID-only rewrite of authenticated, unchanged cells."""
    from dwg_semantic.core.primitives import json_sha256 as digest
    from dwg_semantic.geometry.slabs.whole_slabs import gross_configuration
    groups={g['id']:g for g in payload['groups']}
    for row in payload.get('whole_slab_audit',{}).get('systems',[]):
        row['construction_cells_sha256']=digest(groups[row['component_id']]['construction_cells'])
        if 'original_prisms'in row:
            row['original_prisms_sha256']=digest(row['original_prisms'])
    configs=[]
    for value in (old_decisions,decisions):
        config=deepcopy(value.get('slabs',{}));config['source_tag_policy']=value.get('source_tag_policy','effective')
        configs.append([fingerprint(config),*[fingerprint(gross_configuration(config,s))for s in config.get('systems',[])]])
    digests=dict(zip(configs[0],configs[1]))
    def rebind(value):
        if isinstance(value,dict):
            if value.get('schema')=='dwg-slab-audit-v1'and value.get('decisions_digest')in digests:value['decisions_digest']=digests[value['decisions_digest']]
            for v in value.values():rebind(v)
        elif isinstance(value,list):
            for v in value:rebind(v)
    rebind(payload)
