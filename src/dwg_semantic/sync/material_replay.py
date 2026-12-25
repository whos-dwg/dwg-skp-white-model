"""Selected native-face families replayed through the normal solid producer.

One catalog lives on a family anchor; leaves carry only its stable identifier.
The catalog is construction data, never an approval or a verified-state flag.
"""

from copy import deepcopy

from dwg_semantic.core.primitives import encode_polygon as footprint
from dwg_semantic.geometry.material_catalog import (
    REF,
    catalog_for,
    intent,
    semantic_equal,
    source_rows,
    stamp,
    validate_catalog,
)
from dwg_semantic.recognition.source_construction import IDENTITY_FIELDS
from dwg_semantic.recognition.source_faces import replay


def _document(document,sources):
    from dwg_semantic.recognition.source_entities import entity_key
    result=deepcopy(document)
    # Keep all unrelated native inputs for normal Tag allocation/roof rules.
    for field in ('entities','resolved_instances'):
        result[field]=[deepcopy(sources.get(entity_key(e),e))for e in document.get(field,[])]
    existing=source_rows(result)
    result.setdefault('entities',[]).extend(deepcopy(e)for k,e in sources.items()if k not in existing)
    return result


def _classification(document,catalog,*,allow_delete=False):
    current=source_rows(document);materials=[];inactive=set()
    fresh=deepcopy(catalog)
    for candidate in fresh['materials']:
        ids=set(candidate['source_entity_ids']);found=ids&current.keys()
        if not found and allow_delete:
            inactive.add(candidate['id']);continue
        if found!=ids:raise ValueError('Partial native constructor source deletion is unsupported; complete source family required')
        shape,contract=replay(document,candidate['source_face_construction'])
        candidate.update(footprint=footprint(shape),source_face_construction=contract)
        materials.append(candidate)
    for opening in catalog['openings']:
        if not set(opening['source_entity_ids'])<=current.keys():
            raise ValueError('Bound opening source is missing; explicit opening rebinding required')
    automatic={'source_composite_materials':materials,'door_assemblies':[],
               'stage':catalog['automatic_stage'],'settings':deepcopy(catalog['automatic_settings'])}
    return {'automatic_plan':automatic},fresh,inactive


def _produce(document,catalog,rules,decisions,snapshot,standard,*,allow_delete):
    from dwg_semantic.geometry.building_geometry import prepare_building_geometry
    from dwg_semantic.sync.live_mesh import _create_row, _fit_fixed_live_create, _fixed_roof_regions
    from dwg_semantic.sync.model_leaves import _parent
    from dwg_semantic.geometry.component_assembly import descriptor, saved_parent
    # Automatic openings use the same current-source recognizer as the other
    # planar constructors. Match by complete source ownership, never proximity.
    work=deepcopy(catalog);saved_doors=work['opening_candidates'];work['opening_candidates']=[]
    classification,fresh,inactive=_classification(document,work,allow_delete=allow_delete)
    if saved_doors:
        from dwg_semantic.recognition.current_recognition import _current_recognition
        automatic=_current_recognition(document,rules,decisions)
        for saved in saved_doors:
            matches=[o for o in automatic['door_assemblies']if set(o['source_entity_ids'])==set(saved['source_entity_ids'])]
            if len(matches)!=1:raise ValueError('Current opening has no unique complete source/host construction')
            door=deepcopy(matches[0]);door['id']=saved['id']
            classification['automatic_plan']['door_assemblies'].append(door)
    fresh['opening_candidates']=deepcopy(saved_doors)
    scoped=intent(decisions)
    config=scoped.get('material_partition')
    if config:
        available={r['id']for r in classification['automatic_plan']['source_composite_materials']}
        config['preserve_owner_source_bindings']=[c for c in config.get('preserve_owner_source_bindings',[])
            if c['owner_component_id']in available and c['candidate_id']in available]
    keys=set(catalog['sources'])
    # This is only the existing producer's temporary height envelope. Final
    # material is fit below by the common actual-mesh underside/void guard;
    # never turn a whole/stepped slab into an assumed uniform prism.
    slabs=[{'id':'actual-roof-envelope:'+str(n),'slab_role':'overhead_slab','base_z_mm':cap}
           for n,(cap,_,_)in enumerate(_fixed_roof_regions(snapshot))]if standard else[]
    base=prepare_building_geometry(document,classification,scoped,
        _scope={'material_source_ids':sorted(keys),'opening_source_ids':[],
                'opening_ids':[o['id']for o in catalog['openings']]},_slab_groups=slabs)
    if base['blockers']:raise ValueError('Common family producer refused: '+str(base['blockers']))
    result=[]
    actual=[r for r in snapshot['entities']if r.get('provenance',{}).get(REF)==catalog['id']]
    for group in base['groups']:
        candidates=[r for r in actual if r['group_id']==group['id']]
        if not candidates:
            candidates=[r for r in actual if r['category']==group['category'] and
                r.get('provenance',{}).get('automatic_recognition_id')==group.get('automatic_recognition_id') and
                r.get('provenance',{}).get('opening_part_role')==group.get('opening_part_role')]
        if not candidates:candidates=[r for r in actual if r['category']==group['category']]
        if len({r['parent_entity_id']for r in candidates})>1:
            raise ValueError('Constructed material has no unique actual parent lineage')
        template=next(iter(candidates),None)
        assembly=descriptor(group)
        if assembly:
            parents={saved_parent(r,snapshot)for r in actual if descriptor(r.get('provenance',{}))==assembly}
            if len(parents)!=1 or None in parents:raise ValueError('Constructed family assembly parent is unavailable/ambiguous')
            parent=next(iter(parents))
        else:parent=template['parent_entity_id']if template else _parent(group['category'],snapshot)
        group['live_repair_replaced_group_ids']=[r['group_id']for r in candidates]
        result.append(_create_row(group,template,parent))
    if standard:result=_fit_fixed_live_create(result,snapshot,standard,'replace_from_cad',document)
    # Keep inactive constructor recipes as source-bound tombstones while this
    # family still has material. No stale overlap/proof enters fresh solids.
    fresh['sources']={k:deepcopy(source_rows(document)[k])for k in catalog['sources']if k in source_rows(document)}
    fresh['inactive_material_ids']=sorted(inactive)
    stamp([r['provenance']for r in result],fresh)
    return result


def desired(members,document,snapshot,rules,decisions,standard,*,history_snapshot=None):
    from dwg_semantic.sync.model_leaves import _equal
    c=catalog_for(members)
    validate_catalog(c,document,rules,decisions)
    current=source_rows(document)
    if any(current[k].get(f)!=old.get(f)for k,old in c['sources'].items()if k in current for f in IDENTITY_FIELDS):
        raise ValueError('Constructed family placed source identity/type/layer changed')
    baseline_doc=_document(document,c['sources'])
    # A saved catalog may represent a previous whole-domain deletion. Exclude
    # its missing sources from the old replay rather than reviving intake data.
    inactive=set(c.get('inactive_material_ids',[]))
    absent={k for r in c['materials']if r['id']in inactive for k in r['source_entity_ids']}-set(c['sources'])
    from dwg_semantic.recognition.source_entities import entity_key
    for field in ('entities','resolved_instances'):
        baseline_doc[field]=[e for e in baseline_doc.get(field,[])if entity_key(e)not in absent]
    expected=_produce(baseline_doc,c,rules,decisions,history_snapshot or snapshot,standard,allow_delete=bool(inactive))
    remaining=list(members)
    for row in expected:
        matches=[m for m in remaining if _equal(m,row,metadata=False) and semantic_equal(m,row,catalog=False)
                 and m['parent_entity_id']==row['parent_entity_id']]
        if len(matches)!=1:raise ValueError('Actual native family material/source/Tag/Z/coverage differs from saved source construction')
        remaining.remove(matches[0])
    if remaining:raise ValueError('Actual native family has extra/unproved members')
    if not set(c['sources'])&current.keys():return []
    return _produce(document,c,rules,decisions,snapshot,standard,allow_delete=True)
