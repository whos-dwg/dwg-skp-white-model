"""Bind material replay evidence to the source and geometry."""
from __future__ import annotations

from copy import deepcopy

from dwg_semantic.core.primitives import encode_polygon as footprint, json_sha256 as digest
from dwg_semantic.recognition.plan_geometry import shape_of
from dwg_semantic.recognition.source_construction import MANIFEST_FIELDS
from dwg_semantic.recognition.source_faces import capture, implementation_identity


SCHEMA='dwg-native-material-family-v1'

REF='source_material_family_id'

CATALOG='source_material_family'

SEMANTICS=('source_id','source_layer','source_layers','source_entity_ids','source_handles',
           'source_provenance','reference_source_entity_ids','source_face_construction','partition_source_coverage',
           'partition_covered_candidate_ids','material_partition_evidence','opening_ids',
           'opening_part_role','semantic_role','semantic_subrole','component_assembly')


def intent(decisions):
    from dwg_semantic.geometry.assembly_contract import DERIVED_FIELDS
    return {k:deepcopy(v)for k,v in decisions.items()if k not in DERIVED_FIELDS}


def source_rows(document):
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    return {entity_key(e):e for e in model_entities(document)}


def qualify_materials(document,materials,config):
    """Capture actual connected owners before partition changes provenance."""
    known={r['id']for r in materials if r.get('source_face_construction')}
    if not known:return materials
    choices=config.get('preserve_owner_source_bindings',[])if isinstance(config,dict)else[]
    if not isinstance(choices,list)or any(not isinstance(c,dict)for c in choices):return materials
    changed=True
    while changed:
        changed=False
        for a in materials:
            for b in materials:
                if a['id']not in known or b['id']in known:continue
                linked=(set(a['source_entity_ids'])&set(b['source_entity_ids']) or
                    any({p.get('owner_component_id'),p.get('candidate_id')}=={a['id'],b['id']}for p in choices) or
                    (min(a['base_z_mm']+a['height_mm'],b['base_z_mm']+b['height_mm'])>max(a['base_z_mm'],b['base_z_mm'])
                     and shape_of(a).intersection(shape_of(b)).area>0))
                if not linked:continue
                f=a['source_face_construction']
                proof=capture(document,b['source_entity_ids'],b['footprint'],precision_mm=f['precision_mm'],decision_id=b['id'])
                proof['rules_sha256']=f['rules_sha256'];b['source_face_construction']=proof
                known.add(b['id']);changed=True
    for r in materials:
        if r['id']in known:r['footprint']=footprint(shape_of(r).normalize())
    return materials


def partition_config(materials, config):
    """A constructed pair is a policy; only its current intersection is proof.

    Legacy pairs retain their strict qualification. Missing/partial candidates
    are never converted to a disjoint pair by this path.
    """
    if not isinstance(config,dict)or not config.get('preserve_owner_source_bindings'):return config
    if not isinstance(config['preserve_owner_source_bindings'],list)or any(not isinstance(c,dict)for c in config['preserve_owner_source_bindings']):return config
    from dwg_semantic.geometry.material_partition import _binding_choices
    try:_binding_choices(materials,config)
    except (KeyError,TypeError,ValueError):return config
    rows={r['id']:r for r in materials};result=deepcopy(config);choices=[]
    for choice in config['preserve_owner_source_bindings']:
        a=rows.get(choice.get('owner_component_id'));b=rows.get(choice.get('candidate_id'))
        if a and b and (a.get('source_face_construction') or b.get('source_face_construction')):
            if (min(a['base_z_mm']+a['height_mm'],b['base_z_mm']+b['height_mm'])<=max(a['base_z_mm'],b['base_z_mm'])
                    or shape_of(a).intersection(shape_of(b)).area==0):continue
        choices.append(choice)
    result['preserve_owner_source_bindings']=choices
    return result


def bind(payload, document, classification, decisions, inputs):
    """Capture only source/partition/opening-connected constructed families."""
    materials=inputs.get('materials',[])
    if not any(r.get('source_face_construction')for r in materials):return
    rows={r['id']:r for r in materials};families=[{k}for k in rows]
    def join(ids):
        touched=[f for f in families if f&set(ids)]
        if len(touched)>1:
            merged=set().union(*touched)
            for f in touched:families.remove(f)
            families.append(merged)
    for i,a in enumerate(materials):
        for b in materials[i+1:]:
            if (set(a['source_entity_ids'])&set(b['source_entity_ids']) or
                    (min(a['base_z_mm']+a['height_mm'],b['base_z_mm']+b['height_mm'])>max(a['base_z_mm'],b['base_z_mm'])
                     and shape_of(a).intersection(shape_of(b)).area>0)):
                join({a['id'],b['id']})
    for pair in decisions.get('material_partition',{}).get('preserve_owner_source_bindings',[]):
        join({pair['owner_component_id'],pair['candidate_id']})
    opening_recipe=payload.get('opening_height_recipe')or{}
    post={r['id']:r for r in opening_recipe.get('materials',[])}
    def original(key):
        r=post.get(key,{})
        return r.get('automatic_recognition_id')or r.get('material_partition_evidence',{}).get('source_candidate_id')or key
    for opening in opening_recipe.get('openings',[]):
        join({original(k)for k in opening['host_material_ids']})
    originals=source_rows(document)
    automatic=classification.get('automatic_plan',{})
    for family in families:
        faces=[rows[k]['source_face_construction']for k in sorted(family)if rows[k].get('source_face_construction')]
        if not faces:continue
        precision=faces[0]['precision_mm'];rules_hash=faces[0]['rules_sha256']
        if any(f['precision_mm']!=precision or f['rules_sha256']!=rules_hash for f in faces):
            raise ValueError('Family constructors have conflicting precision/rules')
        recipes=[]
        for key in sorted(family):
            row=rows[key]
            constructor=deepcopy(row.get('source_face_construction'))
            if constructor is None:
                constructor=capture(document,row['source_entity_ids'],row['footprint'],
                    precision_mm=precision,decision_id=key)
                constructor['rules_sha256']=rules_hash
            candidate={k:deepcopy(row[k])for k in ('id','category','source_layer','source_layers','source_entity_ids',
                       'footprint','semantic_subrole')if k in row}
            candidate.update(source_face_construction=constructor,
                geometry_origin='explicit_job_source_composites',geometry_evidence=row.get('source_composite_evidence')or
                'Current native source cells captured for the connected material family')
            candidate['footprint']=footprint(shape_of(row).normalize())
            recipes.append(candidate)
        openings=[deepcopy(o)for o in opening_recipe.get('openings',[])
                  if {original(k)for k in o['host_material_ids']}&family]
        keys={k for r in recipes for k in r['source_entity_ids']}|{k for o in openings for k in o['source_entity_ids']}
        if not keys<=originals.keys():raise ValueError('Family source construction is incomplete')
        opening_ids={o['id']for o in openings}
        groups=[g for g in payload['groups']if g.get('automatic_recognition_id')in family or
                g.get('material_partition_evidence',{}).get('source_candidate_id')in family or
                bool(set(g.get('opening_ids',[]))&opening_ids)]
        if not groups:raise ValueError('Constructed family has no actual material anchor')
        from dwg_semantic.recognition.decision_binding import runtime_identity
        catalog={'schema':SCHEMA,'id':digest([sorted(family),sorted(opening_ids)]),
            'materials':recipes,'openings':openings,
            'opening_candidates':[deepcopy(o)for o in automatic.get('door_assemblies',[])if o['id']in opening_ids],
            'automatic_stage':automatic.get('stage'),'automatic_settings':deepcopy(automatic.get('settings',{})),
            'sources':{k:deepcopy(originals[k])for k in sorted(keys)},
            'source_manifest':{k:deepcopy(document['intake'].get(k))for k in MANIFEST_FIELDS},
            'decisions_sha256':digest(intent(decisions)),'rules_sha256':rules_hash,
            'implementation_sha256':implementation_identity(),'generator_sha256':runtime_identity(),'inactive_material_ids':[]}
        stamp(groups,catalog)


def stamp(groups,catalog):
    for g in groups:
        g[REF]=catalog['id'];g.pop(CATALOG,None)
    if groups:
        anchor=min(groups,key=lambda g:digest([g['category'],g['tag'],float(g['base_z_mm']),float(g['height_mm']),
            sorted(g['source_entity_ids']),shape_of({'outer':g['outer'],'holes':g.get('holes',[])}).normalize().wkb_hex]))
        anchor[CATALOG]=deepcopy(catalog)


def refresh_anchors(payload):
    """Keep a single catalog after the existing roof/manifold splits."""
    groups=payload.get('groups',[])
    originals=(payload.get('wall_under_roof_audit')or{}).get('original_groups',[])
    catalogs={}
    for row in [*originals,*groups]:
        c=row.get(CATALOG)
        if c is None:continue
        if c['id']in catalogs and catalogs[c['id']]!=c:
            raise ValueError('Conflicting copied native family catalogs after common composition')
        catalogs[c['id']]=c
    for identity in {g[REF]for g in groups if REF in g}:
        if identity not in catalogs:raise ValueError('Common composition lost the native family catalog anchor')
        stamp([g for g in groups if g.get(REF)==identity],catalogs[identity])


def catalog_for(members):
    proofs=[m.get('provenance',m)for m in members]
    catalogs=[p[CATALOG]for p in proofs if CATALOG in p]
    if len(catalogs)!=1:raise ValueError('Complete constructed family requires exactly one actual catalog anchor')
    c=deepcopy(catalogs[0])
    if c.get('schema')!=SCHEMA or any(p.get(REF)!=c.get('id')for p in proofs):
        raise ValueError('Constructed family membership/schema is inconsistent')
    return c


def semantic_equal(row,candidate,*,catalog=True):
    p=row.get('provenance',row);q=candidate.get('provenance',candidate)
    keys=(*SEMANTICS,REF,CATALOG)if catalog else SEMANTICS
    return all(_comparison(p.get(k))==_comparison(q.get(k))for k in keys)


def _comparison(value):
    if isinstance(value,list):return [_comparison(v)for v in value]
    if not isinstance(value,dict):return value
    if value.get('type')in ('LINE','LWPOLYLINE','POLYLINE')and value.get('entity_id'):
        from dwg_semantic.recognition.closed_profile_evidence import _source_constructor
        # Whole extraction includes local+WCS aliases/derived bounds; Pickfirst
        # supplies WCS geometry. Compare the same existing native constructor,
        # not optional duplicate tessellations/length/extents in those readers.
        aliases={'start','end','start_world','end_world','vertices','vertices_world','curve_points',
                 'curve_points_world','segments','length','area','local_extents','world_extents','bulges','closed'}
        return {k:_comparison(v)for k,v in value.items()if k not in aliases}|{'native_constructor_sha256':_source_constructor(value)}
    return {k:_comparison(v)for k,v in value.items()}


def validate_catalog(c,document,rules,decisions):
    from dwg_semantic.recognition.decision_binding import runtime_identity
    from dwg_semantic.recognition.recognition_settings import recognition_settings
    from dwg_semantic.recognition.closed_profile_evidence import _native_insunits
    if (c.get('schema')!=SCHEMA or c['implementation_sha256']!=implementation_identity()
            or c['generator_sha256']!=runtime_identity() or c['rules_sha256']!=digest(rules)
            or c['decisions_sha256']!=digest(intent(decisions))):
        raise ValueError('Constructed family generator, rules or approved decisions changed; review required')
    if {k:document['intake'].get(k)for k in MANIFEST_FIELDS}!=c['source_manifest']:
        raise ValueError('Constructed family source identity/units/scale changed')
    if c['id']!=digest([sorted(r['id']for r in c['materials']),sorted(o['id']for o in c['openings'])]):
        raise ValueError('Constructed family identities changed')
    for candidate in c['materials']:
        f=candidate['source_face_construction']
        if (f['rules_sha256']!=c['rules_sha256'] or f['source_manifest']!=c['source_manifest']
                or f['decision_id']!=candidate['id'] or f['source_entity_ids']!=sorted(candidate['source_entity_ids'])
                or f.get('native_insunits')is None or f['native_insunits']!=_native_insunits(document)
                or f['implementation_sha256']!=implementation_identity()):
            raise ValueError('Constructor source/rules/native units binding is inconsistent')
        if f['precision_mm']!=recognition_settings(rules,decisions.get('recognition'))['precision_mm']:
            raise ValueError('Native face precision differs from actual approved settings')
        if candidate['id']not in c.get('inactive_material_ids',[]):
            if f['source_entities']!=[c['sources'][k]for k in f['source_entity_ids']]:
                raise ValueError('Saved family and constructor source snapshots differ')
