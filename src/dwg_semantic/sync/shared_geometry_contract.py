"""Shared current-source material reconstruction for initial build and sync.

Sync uses the same source constructors and arrangement, with actual live CAD
overlaid by the existing reader. No initial workflow, approval or writer is run.
"""

from copy import deepcopy

from shapely.ops import unary_union

from dwg_semantic.core.primitives import json_sha256 as digest
from dwg_semantic.recognition.canonical_arrangement import SCHEMA
from dwg_semantic.recognition.closed_profile_evidence import (
    CLOSED_PROFILES,
    _closed_native,
    _native_insunits,
    _source_constructor,
    closed_opening_bindings,
)
from dwg_semantic.recognition.current_recognition import _current_recognition
from dwg_semantic.recognition.plan_geometry import shape_of


def _validate_closed_contracts(document,rules,decisions,contracts):
    from dwg_semantic.recognition.source_entities import entity_key, model_entities
    from dwg_semantic.recognition.source_construction import MANIFEST_FIELDS, IDENTITY_FIELDS
    from dwg_semantic.recognition.decision_binding import runtime_identity
    current={entity_key(e):e for e in model_entities(document)}
    manifest={k:document.get('intake',{}).get(k) for k in MANIFEST_FIELDS}
    native_insunits=_native_insunits(document)
    identity=None
    for c in contracts:
        if c.get('method')!=CLOSED_PROFILES:raise ValueError('Conflicting planar source constructors')
        if c.get('source_manifest')!=manifest:raise ValueError('Closed-profile source manifest/units changed; review required')
        baseline=c.get('native_insunits')
        if type(baseline) is not int:
            raise ValueError('Closed-profile original native INSUNITS metadata is unavailable; sync capability requires source evidence')
        if native_insunits is None or baseline!=native_insunits:
            raise ValueError('Closed-profile actual native INSUNITS metadata is missing or changed')
        if identity is None:
            identity={'rules_sha256':digest(rules),'recognition_sha256':digest((decisions or {}).get('recognition') or {}),
                'generator_sha256':runtime_identity()}
        if any(c.get(key)!=value for key,value in identity.items()):
            raise ValueError('Closed-profile rules, recognition precision or generator identity changed; review required')
        raw=c.get('source_entities') or {}
        if set(raw)!=set(c['source_entity_ids']) or digest(raw)!=c.get('source_geometry_sha256'):
            raise ValueError('Closed-profile original native construction is incomplete')
        if (not c.get('material_vertical_intent') or not c.get('opening_bindings') or
            digest([c['material_vertical_intent'],c['opening_bindings']])!=c.get('decision_bindings_sha256')):
            raise ValueError('Closed-profile approved vertical bindings are incomplete')
        for key,old in raw.items():
            new=current.get(key)
            if not new or any(new.get(k)!=old.get(k) for k in IDENTITY_FIELDS):
                raise ValueError('Closed-profile source/instance identity changed: '+key)
            if not _closed_native(new):raise ValueError('Closed-profile source is no longer a complete native closed polyline: '+key)
    return current


def whole_opening_pairs(document,rules,decisions,proofs,snapshot,keys,baseline,stored=None,current_automatic=None):
    """Whole placed assemblies, not individually filled door leaves or arcs."""
    from dwg_semantic.recognition.source_entities import entity_key, model_entities
    from dwg_semantic.geometry.geometry_support import area_tolerance
    closed_bindings=closed_opening_bindings(proofs)
    wanted={k for p in proofs for k in p.get('opening_ids',[])}|{b['id']for b in closed_bindings.values()}
    references=[r for r in snapshot.get('references',[])if
        (r.get('group_id')in wanted and r.get('provenance',{}).get('opening_assembly_audit'))
        or r.get('group_id')in {b['id']for b in closed_bindings.values()}
        or tuple(sorted(r.get('provenance',{}).get('source_entity_ids',[])))in closed_bindings]
    if not references and not closed_bindings:return []
    if len({r['group_id']for r in references})!=len(references):
        raise ValueError('Bound whole opening reference identity is ambiguous')
    old_sources={**baseline,**(stored or{}).get('planar_contract_entities',{}),
                 **(stored or{}).get('entities',{}),**(stored or{}).get('opening_entities',{})}
    old_document=deepcopy(document)
    for field in ('entities','resolved_instances'):
        old_document[field]=[deepcopy(old_sources[entity_key(e)])for e in document.get(field,[])
                              if entity_key(e)in old_sources]
    old_auto=_current_recognition(old_document,rules,decisions)
    new_auto=current_automatic or _current_recognition(document,rules,decisions)
    # Closed contracts are the authority for omitted local references. Present
    # references remain independent evidence and must agree, never be replaced.
    specifications={key:deepcopy(b)for key,b in closed_bindings.items()}
    reference_baseline=old_auto if not stored else None
    for ref in references:
        proof=ref['provenance'];key=tuple(sorted(proof['source_entity_ids']))
        bound=next((b for b in closed_bindings.values()if b['id']==ref['group_id']),None)
        closed=closed_bindings.get(key)
        if bound is not None or closed is not None:
            if (bound!=closed or proof.get('id')!=closed['id']
                    or set((proof.get('opening_assembly_audit')or{}).get('host_audit',{}).get('host_source_entity_ids',[]))!=set(closed['host_source_entity_ids'])
                    or proof.get('base_z_mm')!=closed['base_z_mm']
                    or proof.get('height_mm')!=closed['top_z_mm']-closed['base_z_mm']):
                raise ValueError('Opening reference conflicts with the approved closed-profile binding')
            # References retain the immutable intake geometry after live sync;
            # check them against that native baseline, not an applied revision.
            if reference_baseline is None:
                original=deepcopy(document)
                for field in ('entities','resolved_instances'):
                    original[field]=[deepcopy(baseline[entity_key(e)])for e in document.get(field,[])if entity_key(e)in baseline]
                reference_baseline=_current_recognition(original,rules,decisions)
            original=[o for o in reference_baseline['door_assemblies']if set(o['source_entity_ids'])==set(key)
                      and o.get('status')=='plan_geometry_resolved']
            if len(original)!=1:
                raise ValueError('Opening reference has no unique original native source')
            actual=shape_of(proof['footprint']);expected=shape_of(original[0]['clearance_footprint'])
            if actual.symmetric_difference(expected).area>area_tolerance(actual,expected):
                raise ValueError('Opening reference geometry conflicts with its original native source')
        else:
            if key in specifications:raise ValueError('Bound whole opening source ownership is ambiguous')
            specifications[key]=proof
    current={entity_key(e):e for e in model_entities(document)}
    pairs=[]
    for proof in specifications.values():
        sources=set(proof['source_entity_ids'])
        if not sources or any(k not in old_sources or k not in current for k in sources):
            raise ValueError('Bound whole opening source target was deleted or is incomplete')
        closed=closed_bindings.get(tuple(sorted(sources)))
        if not closed and any(_source_constructor(old_sources[k])!=_source_constructor(current[k])for k in sources):
            raise ValueError('Bound native opening symbol changed; explicit whole-opening rebinding required')
        matched=[]
        for auto in (old_auto,new_auto):
            choices=[o for o in auto['door_assemblies']if set(o['source_entity_ids'])==sources
                and o.get('status')=='plan_geometry_resolved']
            if len(choices)!=1:raise ValueError('Whole opening source assembly has no unique complete current counterpart')
            opening=choices[0]
            if not set(opening['host_audit'].get('host_source_entity_ids',[]))<=set(keys):
                raise ValueError('Whole opening crosses an incomplete target family')
            if closed and (set(opening['host_audit'].get('host_source_entity_ids',[]))!=set(closed['host_source_entity_ids'])
                    or opening['geometry_method']!=closed['geometry_method']
                    or opening.get('opening_type','door')!=closed['opening_type']):
                raise ValueError('Closed opening no longer has its unique approved source host/role')
            matched.append(opening)
        pairs.append({'id':proof['id'],'source_entity_ids':sorted(sources),
                      'old':shape_of(matched[0]['clearance_footprint']),
                      'new':shape_of(matched[1]['clearance_footprint']),
                      'current_footprint':deepcopy(matched[1]['clearance_footprint'])})
    return pairs


def _closed_comparison_z(lo,hi,proof,boundaries=()):
    """Compare native Z to its recipe; align only unambiguous proven boundaries.

    The observation and proof stay untouched. Exact construction boundaries take
    precedence, so distinct thin positive intervals are never merged away.
    """
    from math import isfinite
    from dwg_semantic.sync.live_mesh import HEIGHT_TOLERANCE_MM
    tolerance=min(proof['source_planar_contract']['precision_mm'],HEIGHT_TOLERANCE_MM)
    expected=(proof['base_z_mm'],proof['base_z_mm']+proof['height_mm'])
    if (not all(isfinite(v)for v in (lo,hi,*expected,tolerance)) or tolerance<=0
            or not lo<hi or not expected[0]<expected[1]
            or any(abs(a-b)>tolerance for a,b in zip((lo,hi),expected))):
        raise ValueError('Closed-profile actual leaf disagrees with its historical material/Z recipe')
    anchors=set(boundaries)
    def aligned(value):
        if value in anchors:return value
        matches=[z for z in anchors if abs(value-z)<=tolerance]
        return matches[0]if len(matches)==1 else value
    result=tuple(aligned(v)for v in expected)
    return result if result[0]<result[1]else expected


def _closed_history_baseline(document,rules,decisions,members,baseline,keys,category,layer,*,snapshot=None):
    """Prove an applied family from constructors and actual slices, not its age.

    Reused leaves keep their original contracts. Every revised leaf must have
    the source state emitted with that contract; its material and opening claims
    are independently replayed. Exactly one such construction must explain the
    complete actual family. Nothing is written back to the model or its proofs.
    """
    from dwg_semantic.recognition.source_entities import entity_key
    from dwg_semantic.native.live_snapshot import _actual_footprint
    from dwg_semantic.sync.live_mesh import _fixed_live_standard, _fit_fixed_live_create
    from dwg_semantic.geometry.geometry_support import area_tolerance, volume_tolerance
    from dwg_semantic.core.primitives import source_plane
    from dwg_semantic.recognition.source_construction import IDENTITY_FIELDS
    if members is None or baseline is None:
        raise ValueError('Closed-profile applied history requires actual family and original source evidence')
    standard=_fixed_live_standard(snapshot)if snapshot is not None else None
    replayed={};candidates={};actual=[]
    def same(a,b):return a.symmetric_difference(b).area<=area_tolerance(a,b)
    def identity(raw):
        return digest({k:[{f:e.get(f)for f in IDENTITY_FIELDS},_source_constructor(e)]for k,e in raw.items()})
    for member in members:
        proof=member['provenance'];c=proof['source_planar_contract'];raw=c['source_entities']
        revision=identity(raw)
        if revision not in replayed:
            prior=deepcopy(document);sources={**baseline,**raw}
            for field in ('entities','resolved_instances'):
                prior[field]=[deepcopy(sources[entity_key(e)])for e in document.get(field,[])if entity_key(e)in sources]
            auto=_current_recognition(prior,rules,decisions)
            rows=[r for r in auto['wall_materials']+auto['columns']if r['category']==category
                  and set(r['source_entity_ids'])&set(keys)]
            if (not rows or {k for r in rows for k in r['source_entity_ids']}!=set(keys)
                    or any(set(r['source_entity_ids'])-set(keys)for r in rows)):
                raise ValueError('Closed-profile historical construction has ambiguous complete-family ownership')
            native=rows[0].get('source_planar_contract')or{}
            if native.get('precision_mm')!=c['precision_mm']:
                raise ValueError('Closed-profile historical construction precision changed')
            recognized={tuple(sorted(b['source_entity_ids'])):b for b in native.get('opening_bindings',[])}
            approved={tuple(sorted(b['source_entity_ids'])):b for b in c['opening_bindings']}
            if (set(recognized)!=set(approved)or any(
                    recognized[k]!={f:v for f,v in b.items()if f not in ('base_z_mm','top_z_mm')}
                    for k,b in approved.items())):
                raise ValueError('Closed-profile historical opening host/role construction conflicts')
            hosts=[]
            for intent in c['material_vertical_intent']:
                matches=[r for r in rows if set(r['source_entity_ids'])==set(intent['source_entity_ids'])]
                lo,hi=intent['base_z_mm'],intent['top_z_mm']
                if len(matches)!=1 or not lo<hi:
                    raise ValueError('Closed-profile historical host/Z intent is incomplete')
                shape=shape_of(matches[0])
                if standard:
                    # Replay the historical full host against the CURRENT
                    # actual roof mesh, before subtracting its bound openings.
                    # The future slab plan and a leaf's own Z claim are not
                    # evidence for the already applied family's vertical cap.
                    from dwg_semantic.sync.live_mesh import _create_row
                    from dwg_semantic.native.live_coordinates import _polygon_payload
                    group={'id':matches[0]['id'],'name':matches[0]['id'],'category':category,
                        'tag':member['tag'],'source_layer':layer,'source_entity_ids':deepcopy(intent['source_entity_ids']),
                        'base_z_mm':lo,'height_mm':hi-lo,**_polygon_payload(shape)}
                    row=_create_row(group,member,member['parent_entity_id'])
                    fitted=_fit_fixed_live_create([row],snapshot,standard,'replace_from_cad',prior)
                    hosts.extend((_actual_footprint(r),r['base_z_mm'],r['base_z_mm']+r['height_mm'])for r in fitted)
                else:hosts.append((shape,lo,hi))
            if {k for i in c['material_vertical_intent']for k in i['source_entity_ids']}!=set(keys):
                raise ValueError('Closed-profile historical vertical family is incomplete')
            openings={}
            for k,b in approved.items():
                matches=[o for o in auto['door_assemblies']if tuple(sorted(o['source_entity_ids']))==k
                         and o.get('status')=='plan_geometry_resolved']
                if len(matches)!=1:
                    raise ValueError('Closed-profile historical opening has no unique native construction')
                openings[b['id']]=(shape_of(matches[0]['clearance_footprint']),b['base_z_mm'],b['top_z_mm'])
            domain=unary_union([p for p,_,_ in hosts]+[p for p,_,_ in openings.values()])
            levels=sorted({z for _,lo,hi in hosts+list(openings.values())for z in (lo,hi)})
            slices=[]
            for lo,hi in zip(levels,levels[1:]):
                z=(lo+hi)/2;material=unary_union([p for p,a,b in hosts if a<=z<b])
                material=material.difference(unary_union([p for p,a,b in openings.values()if a<=z<b]))
                slices.append((lo,hi,material))
            replayed[revision]=(rows,domain,openings,slices,source_plane(next(iter(raw.values())))['plane_z_mm'])
        rows,domain,openings,slices,plane=replayed[revision]
        if (c.get('host_id')not in {r['id']for r in rows}
                or set(c['material_source_entity_ids'])!=set(keys)
                or any(r.get('source_layer',layer)!=layer for r in rows)):
            raise ValueError('Closed-profile historical host/source layer construction conflicts')
        p=_actual_footprint(member);lo=member['base_z_mm'];hi=lo+member['height_mm']
        recipe=shape_of(proof)
        if (not lo<hi or not same(p,recipe)or member.get('manifold')is not True
                or member.get('volume_mm3')is None
                or abs(member['volume_mm3']-p.area*(hi-lo))>volume_tolerance(p.area*(hi-lo),p.area,relative=1e-7)):
            raise ValueError('Closed-profile actual leaf disagrees with its historical material/Z recipe')
        lo,hi=_closed_comparison_z(lo,hi,proof,[z for a,b,_ in slices for z in (a,b)])
        levels=sorted({lo,hi,*[z for a,b,_ in slices for z in (a,b)if lo<z<hi]})
        for a,b in zip(levels,levels[1:]):
            z=(a+b)/2;expected=unary_union([q for l,h,q in slices if l<=z<h])
            if p.difference(expected).area>area_tolerance(p,expected):
                raise ValueError('Closed-profile actual leaf is outside its own historical host/opening/Z construction')
        actual.append((lo,hi,p))
        state=proof.get('model_sync_source_state')
        if state:
            opening_keys={k for b in c['opening_bindings']for k in b['source_entity_ids']}
            expected={'entities':{k:raw[k]for k in keys},'opening_entities':{k:raw[k]for k in opening_keys},
                      'planar_contract_entities':raw}
            if any(state.get(k)!=v for k,v in expected.items()):
                raise ValueError('Closed-profile applied source state conflicts with its historical contract')
            if (isinstance(state.get('plane_z_mm'),bool)or not isinstance(state.get('plane_z_mm'),(int,float))
                    or state['plane_z_mm']!=plane or not isinstance(state.get('material'),list)or not state['material']
                    or not same(unary_union([shape_of(q)for q in state['material']]),domain)
                    or set(state.get('whole_opening_regions',{}))!=set(openings)
                    or any(not same(shape_of(state['whole_opening_regions'][k]),v[0])for k,v in openings.items())):
                raise ValueError('Closed-profile applied material/opening/plane state fails native construction replay')
            candidates.setdefault(revision,deepcopy(state))
        elif any(k not in baseline for k in raw)or identity({k:baseline[k]for k in raw})!=revision:
            raise ValueError('Closed-profile non-original history lacks its applied source state')
    matched=[]
    for revision,state in candidates.items():
        slices=replayed[revision][3]
        levels=sorted({z for a,b,_ in actual+slices for z in (a,b)})
        valid=True
        for lo,hi in zip(levels,levels[1:]):
            z=(lo+hi)/2;parts=[p for a,b,p in actual if a<=z<b]
            occupied=unary_union(parts);expected=unary_union([p for a,b,p in slices if a<=z<b])
            if not same(occupied,expected)or sum(p.area for p in parts)-occupied.area>area_tolerance(occupied):
                valid=False;break
        if valid:matched.append(state)
    if len(matched)!=1:
        raise ValueError('Closed-profile applied history has no unique actual family material/Z baseline')
    return matched[0]


def _sync_closed_family_profile(document,rules,decisions,contracts,keys,category,layer,*,members=None,baseline=None,snapshot=None):
    current=_validate_closed_contracts(document,rules,decisions,contracts)
    automatic=_current_recognition(document,rules,decisions)
    primary={c.get('primary_source_layer') for c in contracts}
    if primary!={layer}:raise ValueError('Conflicting reviewed closed-profile primary source layers')
    rows=[]
    for candidate in automatic['wall_materials']+automatic['columns']:
        if candidate['category']!=category or not set(candidate['source_entity_ids'])&set(keys):continue
        actual_layer=candidate.get('source_layer') or (candidate['source_layers'][0] if len(candidate['source_layers'])==1 else layer if layer in candidate['source_layers'] else None)
        if actual_layer==layer:rows.append({**candidate,'source_layer':layer})
    if not rows or {k for r in rows for k in r['source_entity_ids']}!=set(keys):
        raise ValueError('Closed-profile current material has changed or ambiguous complete-family ownership')
    fresh=deepcopy(rows[0].get('source_planar_contract') or {})
    first=contracts[0]
    if fresh.get('method')!=CLOSED_PROFILES or fresh.get('precision_mm')!=first['precision_mm']:
        raise ValueError('Closed-profile precision or unique current native host evidence is absent')
    history_fields=('host_id','primary_source_layer','source_entities','source_geometry_sha256')
    if any({k:v for k,v in c.items() if k not in history_fields}!=
           {k:v for k,v in first.items() if k not in history_fields} for c in contracts):
        raise ValueError('Conflicting actual closed-profile family contracts')
    has_history=any(p.get('model_sync_source_state')for p in (m['provenance']for m in members or []))
    mixed=any(c['source_entities']!=first['source_entities']for c in contracts)
    previous=_closed_history_baseline(document,rules,decisions,members,baseline,keys,category,layer,snapshot=snapshot)if mixed or has_history else None
    old_bindings={tuple(sorted(b['source_entity_ids'])):b for b in first['opening_bindings']}
    bindings=fresh['opening_bindings']
    if set(old_bindings)!={tuple(sorted(b['source_entity_ids'])) for b in bindings}:
        raise ValueError('Closed-profile bound opening family was deleted, split or ambiguously hosted')
    for b in bindings:
        old=old_bindings[tuple(sorted(b['source_entity_ids']))]
        for field in ('host_source_entity_ids','geometry_method','opening_type'):
            if b[field]!=old[field]:raise ValueError('Closed-profile opening host/role changed; explicit review required')
        b.update(base_z_mm=old['base_z_mm'],top_z_mm=old['top_z_mm'])
    from dwg_semantic.core.primitives import source_plane
    if any(source_plane(current[k])!=source_plane(c['source_entities'][k]) for c in contracts for k in c['source_entity_ids']):
        raise ValueError('Closed-profile source plane changed; approved vertical clearance cannot be projected')
    fresh.update(primary_source_layer=layer,material_vertical_intent=deepcopy(first['material_vertical_intent']))
    fresh['decision_bindings_sha256']=digest([fresh['material_vertical_intent'],bindings])
    material=unary_union([shape_of(r) for r in rows])
    return {'material':material,'plane_z_mm':rows[0]['source_plane_z_mm'],
        'automatic':automatic,'contract':fresh,'current_native_entities':deepcopy(fresh['source_entities']),
        'previous_state':previous}


def validate_closed_opening_clearances(proofs,pairs,recipes,domain):
    """A saved Z claim must still agree with all actual native material slices."""
    from dwg_semantic.geometry.geometry_support import area_tolerance
    bindings=closed_opening_bindings(proofs)
    if not bindings:return recipes
    # Slice comparisons share the same proven recipe/opening boundaries used by
    # history replay. Do not mutate native values or discard positive material.
    anchors={z for b in bindings.values()for z in (b['base_z_mm'],b['top_z_mm'])}
    compared=[]
    for proof,(shape,lo,hi)in zip(proofs,recipes):
        if proof.get('source_planar_contract',{}).get('method')==CLOSED_PROFILES:
            lo,hi=_closed_comparison_z(lo,hi,proof,anchors)
        compared.append((shape,lo,hi))
    recipes=compared
    paired=[tuple(sorted(p['source_entity_ids']))for p in pairs]
    if len(set(paired))!=len(paired) or not set(bindings)<=set(paired):
        raise ValueError('Closed-profile opening pairs are incomplete; actual clearance cannot be skipped')
    bottom=min(lo for _,lo,_ in recipes);top=max(hi for _,_,hi in recipes)
    for pair in pairs:
        b=bindings.get(tuple(sorted(pair['source_entity_ids'])))
        if b is None:raise ValueError('Closed opening has no approved vertical source binding')
        lo,hi=b['base_z_mm'],b['top_z_mm']
        if not bottom<=lo<hi<=top:raise ValueError('Closed opening vertical binding lies outside its actual host')
        clearance=pair['old'].intersection(domain)
        levels=sorted({bottom,top,lo,hi,*[z for _,a,b in recipes for z in (a,b)]})
        for a,z in zip(levels,levels[1:]):
            sample=(a+z)/2
            occupied=unary_union([p for p,l,h in recipes if l<=sample<h])
            air=clearance.difference(occupied)
            error=clearance.difference(air).area if lo<=sample<hi else air.area
            if error>area_tolerance(clearance):
                raise ValueError('Closed opening actual native clearance disagrees with its approved vertical binding')
    return recipes


def sync_family_profile(document, rules, decisions, proofs, keys, category, layer,*,members=None,baseline=None,snapshot=None):
    contracts=[p['source_planar_contract']for p in proofs if p.get('source_planar_contract')]
    if not contracts:return None
    if any(c.get('schema')!=SCHEMA for c in contracts):
        raise ValueError('Unsupported planar contract; regeneration under current review required')
    if any(c.get('method')==CLOSED_PROFILES for c in contracts):
        return _sync_closed_family_profile(document,rules,decisions,contracts,keys,category,layer,members=members,baseline=baseline,snapshot=snapshot)
    if not decisions or not isinstance(decisions.get('recognition'),dict):
        raise ValueError('Current approved recognition decisions are required by planar-contract sync')
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    entities={entity_key(e):e for e in model_entities(document)}
    domain=set().union(*(set(c['source_entity_ids'])for c in contracts))
    if not domain<=set(entities):
        raise ValueError('Planar contract native dependency was deleted; explicit source continuity required')
    precision={c['precision_mm']for c in contracts}
    if len(precision)!=1:raise ValueError('Conflicting actual planar precision contracts')
    from dwg_semantic.recognition.opening_binding_proposal import bind_native_endcap_throat_recipes
    recognition=deepcopy(decisions['recognition'])
    overrides=recognition.get('source_network',{}).get('opening_host_alignment_overrides',{})
    recipes=[]
    for row in overrides.values():
        spec=row.get('native_endcap_throat')
        if spec is None:continue
        recipes.append({k:deepcopy(v)for k,v in spec.items()if k not in
            ('footprint','canonical_contract_sha256','source_footprint_override_binding')}|
            {'tolerance_mm':row['tolerance_mm']})
    if not recipes:raise ValueError('Planar contract constructors are absent from approved job intent')
    # IDs and semantic roles remain approved intent. Geometry and all evidence
    # bindings are regenerated from the current complete native observation.
    automatic=_current_recognition(document,rules,decisions)
    primary={c.get('primary_source_layer')for c in contracts if c.get('primary_source_layer')}
    if primary and primary!={layer}:
        raise ValueError('Conflicting reviewed primary-source-layer contracts')
    rows=[]
    for original in automatic['wall_materials']+automatic['columns']:
        if original['category']!=category or not set(original['source_entity_ids'])&set(keys):continue
        r=deepcopy(original)
        if not r.get('source_layer'):
            layers=r['source_layers']
            if len(layers)==1:r['source_layer']=layers[0]
            elif primary=={layer}and layer in layers:r['source_layer']=layer
            else:raise ValueError('Multi-layer current material requires its reviewed primary source layer')
        if r['source_layer']==layer:rows.append(r)
    if not rows or any(set(r['source_entity_ids'])-set(keys) for r in rows):
        raise ValueError('Current common arrangement has no unique unchanged source-family ownership')
    selected_ids={r['id']for r in rows}
    material=[shape_of(r)for r in rows]
    for opening in automatic['door_assemblies']:
        if not opening.get('native_endcap_throat_evidence'):continue
        host_ids=set(opening['host_audit'].get('host_ids',[]))
        if host_ids&selected_ids:
            if not host_ids<=selected_ids:
                raise ValueError('Opening common material crosses another target family; complete ownership required')
            # The full vertical domain includes the approved throat; actual
            # opening cuts are reapplied from the saved native vertical slices.
            material.append(shape_of(opening['clearance_footprint']))
    result=unary_union(material)
    if result.is_empty or not result.is_valid:raise ValueError('Invalid common source-family material')
    return {'material':result,'plane_z_mm':rows[0]['source_plane_z_mm'],
            'automatic':automatic,
            'contract':{**deepcopy(rows[0]['source_planar_contract']),'primary_source_layer':layer},
            'current_native_entities':{k:deepcopy(entities[k])for k in sorted(domain)}}
