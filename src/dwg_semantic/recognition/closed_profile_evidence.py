"""Describe exact native closed profiles and bound openings."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.recognition.canonical_arrangement import SCHEMA


def _closed_native(entity):
    return (entity.get('type') in ('LWPOLYLINE','POLYLINE') and entity.get('closed') is True
            and not entity.get('unsupported') and not any(entity.get('bulges') or []))


def _native_insunits(document):
    """Native metadata is independent of the confirmed geometry unit/scale."""
    from dwg_semantic.intake.intake import INSUNITS
    value=(document.get('database') or {}).get('insunits')
    return value if type(value) is int and value in INSUNITS else None


def attach_closed_profile_contracts(document,index,automatic,rules,recognition):
    """Bind actual closed source families produced by the existing recognizer.

    No contour is a constructor here: raw placed native objects and the actual
    recognizer's unambiguous host relation are retained for independent replay.
    Other source types keep their existing construction/legacy paths.
    """
    from dwg_semantic.recognition.source_construction import MANIFEST_FIELDS
    from dwg_semantic.recognition.decision_binding import runtime_identity
    manifest={k:deepcopy(document.get('intake',{}).get(k)) for k in MANIFEST_FIELDS}
    if manifest['units']!='mm' or not manifest['source_sha256'] or not manifest['source_path']:return
    materials=automatic.get('wall_materials',[])+automatic.get('columns',[])
    by_id={m['id']:m for m in materials}
    openings=automatic.get('door_assemblies',[])
    eligible={m['id'] for m in materials if not m.get('source_planar_contract')
              and m['source_entity_ids'] and all(k in index.by_id and _closed_native(index.by_id[k])
                  and not index.planes[k]['nonplanar'] for k in m['source_entity_ids'])}
    relations=[]
    for opening in openings:
        audit=opening.get('host_audit',{})
        hosts=set(audit.get('host_ids',[]))
        if not hosts or not hosts<=eligible:continue
        ids=opening['source_entity_ids']
        if (opening.get('status')!='plan_geometry_resolved' or audit.get('status') not in
                ('continuous_host_requires_full_opening_cut','opposite_jamb_faces_resolved')
            or set(audit.get('host_source_entity_ids',[]))!={k for h in hosts for k in by_id[h]['source_entity_ids']} or not ids or
            not all(k in index.by_id and _closed_native(index.by_id[k]) and not index.planes[k]['nonplanar'] for k in ids)):
            eligible-=hosts
            continue
        relations.append((hosts,opening))
    # Shared hosts/openings form one complete dependency family, independent of
    # nearby unrelated walls and of the mutable model's declared source list.
    pending=[(h,o) for h,o in relations if h<=eligible]
    identity=None
    while pending:
        hosts,opening=pending.pop(0);hosts=set(hosts);bound=[opening]
        changed=True
        while changed:
            changed=False
            for h,o in list(pending):
                if hosts&h:hosts|=h;bound.append(o);pending.remove((h,o));changed=True
        material_ids=sorted({k for h in hosts for k in by_id[h]['source_entity_ids']})
        ids=sorted(set(material_ids)|{k for o in bound for k in o['source_entity_ids']})
        raw={k:deepcopy(index.by_id[k]) for k in ids}
        if len({index.planes[k]['plane_z_mm'] for k in ids})!=1:continue
        if identity is None:
            identity={'rules_sha256':digest(rules),'recognition_sha256':digest(recognition or {}),
                'generator_sha256':runtime_identity(),'native_insunits':_native_insunits(document)}
        contract={'schema':SCHEMA,'method':CLOSED_PROFILES,'precision_mm':index.precision,
            'source_manifest':manifest,'source_entity_ids':ids,'material_source_entity_ids':material_ids,
            'source_entities':raw,'source_geometry_sha256':digest(raw),
            **identity,
            'opening_bindings':[{'id':o['id'],'source_entity_ids':deepcopy(o['source_entity_ids']),
                'host_source_entity_ids':sorted({k for h in hs for k in by_id[h]['source_entity_ids']}),
                'geometry_method':o['geometry_method'],'opening_type':o.get('opening_type','door')}
                for hs,o in relations if o in bound]}
        for h in hosts:by_id[h]['source_planar_contract']={**deepcopy(contract),'host_id':h}


def bind_closed_profile_vertical(materials,openings):
    """Only confirmed source records can give the planar family vertical intent."""
    by_id={o['id']:o for o in openings}
    for material in materials:
        contract=material.get('source_planar_contract') or {}
        if contract.get('method')!=CLOSED_PROFILES:continue
        bindings=contract['opening_bindings']
        family=[m for m in materials if set(m['source_entity_ids'])&set(contract['material_source_entity_ids'])]
        if (material['config'].get('footprint') or any(b['id'] not in by_id for b in bindings)
                or any(m['config'].get('footprint') for m in family)
                or any(by_id[b['id']]['config'].get('footprint') for b in bindings)):
            material.pop('source_planar_contract',None)
            continue
        contract['material_vertical_intent']=[{'source_entity_ids':m['source_entity_ids'],
            'base_z_mm':m['base_z_mm'],'top_z_mm':m['base_z_mm']+m['height_mm']} for m in family]
        for b in bindings:
            opening=by_id[b['id']]
            b.update(base_z_mm=opening['base_z_mm'],top_z_mm=opening['base_z_mm']+opening['height_mm'])
        contract['decision_bindings_sha256']=digest([contract['material_vertical_intent'],bindings])


def _source_constructor(e):
    """Compare actual source construction, independently of curve sampling."""
    from dwg_semantic.core.primitives import source_plane
    kind=e.get('type')
    def xyz(p):
        return [float(p.get(a,e.get('elevation',0)))for a in ('x','y','z')]if isinstance(p,dict)else[float(p[0]),float(p[1]),float(p[2])if len(p)>2 else float(e.get('elevation',0))]
    if kind=='LINE':geometry={'ends':[xyz(e.get(k+'_world')or e[k])for k in ('start','end')]}
    elif kind in ('LWPOLYLINE','POLYLINE'):
        vertices=e.get('vertices_world')or e.get('vertices')or[]
        bulges=list(e.get('bulges')or[])
        geometry={'vertices':list(map(xyz,vertices)),'closed':bool(e.get('closed')),
                  'bulges':[float(bulges[i])if i<len(bulges)else 0.0 for i in range(len(vertices))]}
    elif kind=='ARC':
        import math
        geometry={'center':xyz(e.get('center_world')or e['center']),
            'ends':[xyz(e[k])for k in ('start_world','end_world')],
            'radius':float(e.get('radius_mm',e.get('radius'))),
            'angles':[float(e[k])if k in e else math.radians(e[k+'_deg'])for k in ('start_angle','end_angle')]}
    else:raise ValueError('Unsupported bound opening native constructor')
    return digest({'type':kind,'layer':e.get('original_layer',e.get('layer')),
        'instance_path':e.get('instance_path'),'plane':source_plane(e),
        'geometry':geometry})


def closed_opening_bindings(proofs):
    """Read complete approved opening intent, without requiring reference edges."""
    bindings={};identities={}
    for proof in proofs:
        contract=proof.get('source_planar_contract') or {}
        if contract.get('method')!=CLOSED_PROFILES:continue
        rows=contract.get('opening_bindings')
        if not isinstance(rows,list) or not rows:
            raise ValueError('Closed-profile approved opening bindings are incomplete')
        for row in rows:
            sources=row.get('source_entity_ids');hosts=row.get('host_source_entity_ids')
            if (not isinstance(sources,list) or not sources or len(set(sources))!=len(sources)
                    or not isinstance(hosts,list) or not hosts or not set(hosts)<=set(contract['material_source_entity_ids'])
                    or not set(sources)<=set(contract['source_entity_ids'])
                    or not all(row.get(k) for k in ('id','geometry_method','opening_type'))
                    or not isinstance(row.get('base_z_mm'),(int,float))
                    or not isinstance(row.get('top_z_mm'),(int,float))
                    or not row['base_z_mm']<row['top_z_mm']):
                raise ValueError('Closed-profile approved opening binding is incomplete')
            key=tuple(sorted(sources))
            if (key in bindings and bindings[key]!=row) or (row['id']in identities and identities[row['id']]!=key):
                raise ValueError('Conflicting closed-profile approved opening bindings')
            bindings[key]=row;identities[row['id']]=key
    return bindings


CLOSED_PROFILES = 'native_closed_profiles_v1'
