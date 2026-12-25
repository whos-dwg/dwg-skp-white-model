"""Source-bound whole-model difference planning; one shared native transaction.

The immutable intake is the base, the complete live CAD database is an overlay.
Existing approved material cuts and door/window Z clearances remain recipes.
Unchanged native groups are never replaced merely to refresh bookkeeping.
"""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from time import perf_counter

from shapely.geometry import GeometryCollection, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.live_plan_contract import LiveRepairError, seal_live_repair_plan
from dwg_semantic.core.issues import WorkflowError
from dwg_semantic.core.primitives import json_sha256 as _digest, layer_of, source_plane
from dwg_semantic.geometry.openings.selection_openings import _entity_polygon
from dwg_semantic.intake.cad_environment import _path_key
from dwg_semantic.intake.cad_model import (
    SAVED_SOURCE_SCHEMA, normalized_model, read_source_disk, validate_model_snapshot, validate_saved_identity,
)
from dwg_semantic.native.live_coordinates import _parts, _payload_polygon, _polygon_payload
from dwg_semantic.native.live_snapshot import (
    _actual_footprint,
    _provenance,
    _target_row,
    _validate_snapshot,
    active_source_sha256,
)
from dwg_semantic.recognition.plan_geometry import shape_of
from dwg_semantic.sync.live_mesh import (
    _create_row,
    _fit_fixed_live_create,
    _fixed_live_standard,
    _overlap_blockers,
)
from dwg_semantic.sync.model_leaves import _equal, _parent, _profile, _tag
from dwg_semantic.sync.model_sources import (
    _families,
    _historical_sources,
    _index,
    _opening_source_keys,
    _source_refs,
)
from dwg_semantic.sync.sync_observation import SourceGeometrySyncError, _fail, _rules, _state_time

AREA=.1
from dwg_semantic.geometry.geometry_support import area_tolerance


def _source_handles(entities):
    return sorted({str(handle) for entity in entities
                   if (handle := entity.get('source_handle', entity.get('handle', ''))) not in ('', None)})


def _category(layer,snapshot,rules=None,config=None):
    from dwg_semantic.recognition.classifier import _is_layer
    from dwg_semantic.recognition.rules import _matches
    rules=rules if rules is not None else _rules()
    choices={r['category']for r in snapshot['entities']if _provenance(r).get('source_layer')==layer}
    if config and config.get('category'):
        category=config['category']
        if choices and choices!={category}:_fail('已核定圖層決策與實際構件分類衝突：'+layer)
        return category if category in ('architectural_wall','structural_wall','column','curtain','curtain_accessory') else None
    if len(choices)==1:return next(iter(choices))
    if _is_layer(layer,'curtain_accessory',rules):return 'curtain_accessory'
    if _is_layer(layer,'structural',rules):return 'column' if _matches(layer,['column','col','柱'])else 'structural_wall'
    if _is_layer(layer,'curtain',rules):return 'curtain'
    if _is_layer(layer,'architectural_wall',rules):return 'architectural_wall'
    return None


def _recipe(row):
    proof=deepcopy(_provenance(row))
    if not proof.get('outer') and proof.get('footprint'):proof.update(proof['footprint'])
    if not proof.get('outer'):_fail('構件缺少已綁定的原始輪廓 recipe：'+row['group_id'])
    p=_payload_polygon(proof)
    lo=float(proof.get('base_z_mm',row['base_z_mm']));height=float(proof.get('height_mm',row['height_mm']))
    if height<=0:_fail('來源構件 recipe 高度無效。')
    return p,lo,lo+height


def _prisms(slices):
    """Partition XY once; merge identical occupancy intervals vertically.

    This keeps sides full height, actual lintels above clear openings, and
    source-bound sills below them rather than filling holes or adding overlaps.
    """
    shapes=[p for _,_,p in slices if not p.is_empty]
    if not shapes:return []
    cells=list(polygonize(unary_union([p.boundary for p in shapes])))
    if len(cells)>50000:_fail('整模差異拓樸過大，無法完整驗證。')
    intervals={}
    for cell in cells:
        spans=[]
        for lo,hi,shape in slices:
            if shape.intersection(cell).area>=cell.area-area_tolerance(shape,cell,absolute=1e-6,relative=1e-9):
                if spans and abs(spans[-1][1]-lo)<1e-6:spans[-1]=(spans[-1][0],hi)
                else:spans.append((lo,hi))
        for span in spans:intervals.setdefault(span,[]).append(cell)
    return [(lo,hi,p)for (lo,hi),cells in sorted(intervals.items())for p in _parts(unary_union(cells))]


def _approved_initial_owners(document,snapshot,context,cache):
    """Read approval-bound original ownership, never an external verified flag."""
    if not context or context.get('status')!='aligned'or not context.get('approval_sha256'):return False
    if 'approved_groups'in cache:return True
    from dwg_semantic.core.workflow_io import _read
    path=Path(context['job'])/'model.plan.json'
    if not path.is_file():return False
    payload=_read(path)
    if (_digest(payload)!=snapshot['root'].get('payload_sha256')or payload.get('blockers')or
        payload.get('document_digest')!=_digest(document)or
        payload.get('decisions_digest')!=_digest(context['decisions'])or
        payload.get('source_manifest')!=snapshot['root'].get('source_manifest')or
        payload.get('decision_context')!=snapshot['root'].get('decision_context')):return False
    cache['approved_groups']={g['id']:g for g in payload['groups']if g['category']!='slab'}
    cache['approved_references']={r['id']:r for r in payload.get('references',[])}
    return True


def _approved_unchanged_references(entries,old,snapshot,document,context,cache):
    if not _approved_initial_owners(document,snapshot,context,cache):return set()
    expected=cache['approved_references'];actual=snapshot.get('references',[])
    if len(actual)!=len(expected)or {r.get('group_id')for r in actual}!=set(expected):return set()
    if any(_provenance(r)!=expected[r['group_id']]for r in actual):return set()
    sources={k for r in expected.values()if r['category']=='reference'for k in r.get('source_entity_ids',[])}
    return {e['entity_id']for e in entries if e['entity_id']in sources and old.get(e['entity_id'])==e}


def _approved_unchanged_family(members,keys,old,current,snapshot,working,document,context,cache):
    """Retain proven initial owners; never merge their material semantics.

    Shared boundary/coverage sources can connect different approved owners.
    An unchanged family needs no single-category reconstruction, but every
    actual leaf and dependency must still match the root-bound approved plan.
    Native-face/closed-profile and revised families keep their replay qualifications.
    """
    if len({m.get('material')for m in members})!=1:return None
    proofs=[_provenance(m)for m in members]
    if any(p.get('source_material_family_id')or p.get('source_material_family')or
           p.get('source_face_construction')or
           p.get('model_sync_source_state')or p.get('cad_live_revision')or
           p.get('source_planar_contract',{}).get('method')=='native_closed_profiles_v1'for p in proofs):return None
    if not _approved_initial_owners(document,snapshot,context,cache):return None
    from dwg_semantic.sync.component_index import family_id, record_dependencies
    if 'approved_families'not in cache:
        groups=cache['approved_groups']
        expected={'entities':[{'group_id':g['id'],'category':g['category'],'provenance':g}for g in groups.values()]}
        cache['approved_families']={family_id(k):{m['group_id']for m in rows}for rows,k in _families(expected,old,current)}
        cache['dependencies']=record_dependencies(snapshot,old,current,context)
    identity=family_id(keys)
    if cache['approved_families'].get(identity)!={m['group_id']for m in members}:return None
    dependencies=set(cache['dependencies'][identity]['sources'])
    for proof in proofs:
        construction=proof.get('source_construction')or{}
        for field in ('source_entity_ids','boundary_source_entity_ids'):
            dependencies.update(construction.get(field,[]))
        if construction.get('source_entity_id'):dependencies.add(construction['source_entity_id'])
    if any(k not in old or k not in current or old[k]!=current[k]for k in dependencies):return None
    result=[]
    for member in members:
        group=cache['approved_groups'].get(member['group_id'])
        if group!=_provenance(member):return None
        row=_create_row(group,None,_parent(group['category'],snapshot,preferred=member))
        if (member.get('material')!=row['material']or member.get('parent_entity_id')!=row['parent_entity_id']or
            not _equal(member,row)):return None
        result.append(row)
    if 'roof_changes'not in cache:
        from dwg_semantic.sync.live_mesh import _fixed_roof_regions
        before={z:p for z,p,_ in _fixed_roof_regions(snapshot)}
        after={z:p for z,p,_ in _fixed_roof_regions(working)}
        cache['roof_changes']=[before.get(z,Polygon()).symmetric_difference(after.get(z,Polygon()))for z in before.keys()|after.keys()]
    for member in members:
        actual=_actual_footprint(member)
        if any(actual.intersection(change).area>area_tolerance(actual,change)for change in cache['roof_changes']):return None
    return result


def _leaf_binding(p,lo,hi,members,recipes,dz,opening_regions,prior_opening_regions=()):
    """Bind a new prism to current cuts and actual contributing old leaves."""
    role=None;opening_ids=[]
    if opening_regions:
        caps=[]
        for identity,cut,bottom,top in opening_regions:
            if p.intersection(cut).area<=area_tolerance(p,cut):continue
            if p.difference(cut).area>area_tolerance(p,cut):
                _fail('新葉件跨開口側材與 cap，無法唯一證明逐葉角色。')
            if hi<=bottom+1e-6:cap='sill'
            elif lo>=top-1e-6:cap='lintel'
            else:_fail('新葉件侵入已綁定開口淨空。')
            caps.append(cap);opening_ids.append(identity)
        if len(set(caps))>1:_fail('新葉件跨不同開口 cap 角色，需明確分件。')
        role=caps[0]if caps else'side'
        if not caps:opening_ids=[identity for identity,_,_,_ in opening_regions]
    contributors=[]
    for member,(shape,a,b)in zip(members,recipes):
        if min(hi,b+dz)-max(lo,a+dz)<=1e-6 or p.intersection(shape).area<=area_tolerance(p,shape):continue
        proof=_provenance(member)
        if role is not None:
            if proof.get('opening_part_role')!=role:continue
            claimed=set(proof.get('opening_ids',[]));wanted=set(opening_ids)
            if len(claimed)!=len(proof.get('opening_ids',[])):continue
            if claimed!=wanted:
                # Initial sequential cuts retain earlier, spatially disjoint
                # opening IDs. Prove which old cap is actually present; never
                # discard an unknown ID or another opening touching this leaf.
                if role not in ('sill','lintel') or not wanted or not wanted<=claimed:continue
                prior={identity:(cut,bottom,top)for identity,cut,bottom,top in prior_opening_regions}
                if len(prior)!=len(prior_opening_regions) or not claimed<=prior.keys():continue
                if any(shape.intersection(prior[k][0]).area>area_tolerance(shape,prior[k][0])for k in claimed-wanted):continue
                if any(shape.difference(prior[k][0]).area>area_tolerance(shape,prior[k][0]) or
                       (b+dz>prior[k][1]+1e-6 if role=='sill'else a+dz<prior[k][2]-1e-6)
                       for k in wanted):continue
        contributors.append(member)
    if role is None:
        bindings={( _provenance(m).get('opening_part_role'),tuple(sorted(_provenance(m).get('opening_ids',[]))))for m in contributors}
        if len(bindings)>1:_fail('新葉件沒有唯一可證明的既有開口角色，不能沿用家族模板。')
        if bindings:role,opening_ids=next(iter(bindings));opening_ids=list(opening_ids)
    if role=='sill':
        if (len(contributors)!=1 or not opening_ids or
                abs(contributors[0]['base_z_mm']-lo)>1e-6 or
                abs(contributors[0]['height_mm']-(hi-lo))>1e-6):
            _fail('窗台替換缺少唯一同開口與原 cap 的實際舊葉件。')
    return role,sorted(set(opening_ids)),contributors


def _replay_source_difference(document, rules, job_decisions, proofs, keys, categories, primary, members, old, current, existing, topology_shapes, snapshot, history_snapshot):
    construction_profile=None
    shared_profile=None
    if any(p.get('source_planar_contract')for p in proofs):
        if any(p.get('source_construction') is not None for p in proofs):_fail('來源線帶與共同平面契約不能混用。')
        if len(primary)!=1:_fail('共用平面契約的主要圖層不唯一。')
        from dwg_semantic.sync.shared_geometry_contract import sync_family_profile
        try:shared_profile=sync_family_profile(document,rules,job_decisions,proofs,keys,next(iter(categories)),next(iter(primary)),members=members,baseline=old,snapshot=history_snapshot if history_snapshot is not None else snapshot)
        except (KeyError,TypeError,ValueError)as error:_fail('共用幾何契約需要重新核對：'+str(error))
    # A recorded wall-system role map separates material boundaries from 2D
    # opening evidence. Preserve the map instead of treating symbols as walls.
    saved=[p.get('model_sync_source_state')for p in proofs if p.get('model_sync_source_state')]
    if shared_profile is not None and 'previous_state'in shared_profile:
        # Closed families prove their applied construction against actual native
        # material slices. A timestamp cannot promote an unproved source state.
        saved=[shared_profile['previous_state']]if shared_profile['previous_state']is not None else[]
    elif saved:
        latest=max(saved,key=_state_time)
        if any(s!=latest and _state_time(s)==_state_time(latest)for s in saved):_fail('同一家族的最新來源修訂基線不一致。')
        if (not isinstance(latest.get('material'),list)or not latest['material']or
            not isinstance(latest.get('entities'),dict)or isinstance(latest.get('plane_z_mm'),bool)or
            not isinstance(latest.get('plane_z_mm'),(int,float))):
            _fail('已套用的來源修訂基線缺少材料、平面或來源內容，需重新核對。')
        saved=[latest]
    if any(p.get('source_construction') is not None for p in proofs):
        from dwg_semantic.recognition.source_construction import sync_line_strip_profile
        try:construction_profile=sync_line_strip_profile(document,proofs,keys,job_decisions,
            saved[0]['entities'] if saved else old)
        except (KeyError,TypeError,ValueError)as error:_fail('來源線帶構造需要重新核對：'+str(error))
    scope=next((p.get('cad_live_revision',{}).get('scope')or p.get('model_sync_source_state',{}).get('wall_system_scope')
        for p in proofs if p.get('cad_live_revision',{}).get('scope')or p.get('model_sync_source_state',{}).get('wall_system_scope')),None)
    role_maps=[(scope or {}).get('roles',{})]
    roles={h:r for mapping in role_maps for h,r in mapping.items()}
    opening_keys=_opening_source_keys(proofs,snapshot,old,current,rules)
    prior_entities=saved[0]['entities']if saved else old
    if any(p.get('opening_ids')for p in proofs):
        for key in keys-opening_keys:
            previous=prior_entities.get(key);latest=current.get(key)
            if previous==latest:continue
            source=previous or latest or {}
            role=roles.get(str(source.get('source_handle')))
            # Two-dimensional jamb/symbol edits cannot supply new vertical
            # clearances. Preserve approved cuts and require explicit pairing.
            if shared_profile is None and (role in ('door_jamb','opening_edge','opening_symbol') or
                (not roles and (layer_of(source)not in primary or source.get('type')in ('LINE','INSERT')))):
                _fail('既有門窗牆系的側界、洞口邊或符號已變更；需以明確開口範圍重新核對淨空，不能沿用舊洞。')
    if roles:
        existing=[e for e in existing if roles.get(str(e.get('source_handle'))) in ('outer_boundary','inner_boundary','door_jamb','duplicate_boundary_reference')]
    elif len(primary)==1:
        main=next(iter(primary));filtered=[e for e in existing if layer_of(e)==main]
        if filtered:existing=filtered
    if construction_profile is not None:
        new_shape=construction_profile['material'];new_z=construction_profile['plane_z_mm']
    elif shared_profile is not None:
        new_shape=shared_profile['material'];new_z=shared_profile['plane_z_mm']
    elif topology_shapes and len(topology_shapes)==len(proofs):
        new_shape=unary_union(topology_shapes);new_z=source_plane(existing[0])['plane_z_mm']
    else:new_shape,new_z=_profile(existing)
    revision=next((p.get('cad_live_revision')for p in proofs if p.get('cad_live_revision')),None)
    baseline=[old[k]for k in sorted(keys)if k in old]
    if roles:baseline=[e for e in baseline if roles.get(str(e.get('source_handle')))in ('outer_boundary','inner_boundary','door_jamb','duplicate_boundary_reference')]
    elif len(primary)==1:
        filtered=[e for e in baseline if layer_of(e)==next(iter(primary))]
        if filtered:baseline=filtered
    if saved:
        old_shape=unary_union([_payload_polygon(p)for p in saved[0]['material']]);old_z=saved[0]['plane_z_mm']
    elif revision:
        old_shape=_payload_polygon(revision.get('native_footprint')or revision['footprint']);old_z=revision['source_plane_z_mm']
    elif construction_profile is not None:
        old_shape=construction_profile['previous_material'];old_z=construction_profile['plane_z_mm']
    elif shared_profile is not None:
        old_shape=unary_union([_actual_footprint(m)for m in members]);old_z=proofs[0].get('source_plane_z_mm',new_z)
    elif topology_shapes and len(topology_shapes)==len(proofs):
        old_shape=unary_union([_payload_polygon(p)for p in proofs]);old_z=proofs[0].get('source_plane_z_mm',new_z)
    else:old_shape,old_z=_profile(baseline)
    from dwg_semantic.geometry.native_lattice import sync_material_lattice
    try:old_shape,new_shape,lattice_receipt=sync_material_lattice(old_shape,new_shape,proofs)
    except (KeyError,TypeError,ValueError)as error:_fail('既有材料精度契約需要重新核對：'+str(error))
    return existing, old_shape, new_shape, old_z, new_z, shared_profile, lattice_receipt, scope, opening_keys, saved, construction_profile


def _rebind_opening_intervals(document, rules, job_decisions, proofs, snapshot, keys, old, shared_profile, members, old_shape, new_shape, old_z, new_z, height_bindings, refreshed_heights, height_changes, opening_keys, current, saved):
    from dwg_semantic.sync.shared_geometry_contract import whole_opening_pairs
    try:assembly_pairs=whole_opening_pairs(document,rules,job_decisions,proofs,snapshot,keys,old,
        saved[0]if saved else None,shared_profile['automatic']if shared_profile else None)
    except (KeyError,TypeError,ValueError)as error:_fail('整組開口來源需要重新核對：'+str(error))
    assembly_sources={k for pair in assembly_pairs for k in pair['source_entity_ids']}
    if assembly_pairs:
        old_shape=old_shape.union(unary_union([p['old']for p in assembly_pairs]))
        new_shape=new_shape.union(unary_union([p['new']for p in assembly_pairs]))
    recipes=[_recipe(m)for m in members]
    from dwg_semantic.sync.shared_geometry_contract import validate_closed_opening_clearances
    try:recipes=validate_closed_opening_clearances(proofs,assembly_pairs,recipes,old_shape)
    except (KeyError,TypeError,ValueError)as error:_fail(str(error))
    bottom=min(lo for _,lo,_ in recipes);top=max(hi for _,_,hi in recipes)
    if height_bindings:
        # A newer applied evidence generation supersedes stale side metadata,
        # but it must still agree with the actual cut material in this family.
        domain=old_shape.union(unary_union([p for p,_,_ in recipes]))
        levels=sorted({bottom,top,*[z for _,a,b in recipes for z in (a,b)],
                       *[z for proof in height_bindings.values()for z in proof['adopted_range_mm']]})
        for key,proof in height_bindings.items():
            clearance=_payload_polygon(proof['target_footprint']).intersection(domain)
            for a,b in zip(levels,levels[1:]):
                sample=(a+b)/2
                if not bottom<=sample<top:continue
                occupied=unary_union([p for p,lo,hi in recipes if lo<=sample<hi])
                actual=clearance.difference(occupied).area
                lo,hi=proof['adopted_range_mm'];expected=clearance.area if lo<=sample<hi else 0
                if abs(actual-expected)>area_tolerance(clearance):_fail('高度證據與實際門窗淨空不符，不能以來源修訂時間取代幾何驗證：'+key)
    dz=new_z-old_z
    if dz and height_bindings:_fail('來源平面已改變，既有高度標註基準需要重新核對。')
    for change in height_changes:
        lo,hi=change['new_range_mm']
        if lo<bottom-.001 or hi>top+.001:_fail('新的來源洞高超出已確認宿主高度。')
    return old_shape, new_shape, recipes, assembly_pairs, assembly_sources, bottom, top, dz


def _build_desired_leaves(existing, proofs, categories, primary, members, snapshot, new_shape, new_z, observed_at_utc, current, old, document, rules, standard, keys, lattice_receipt, shared_profile, scope, saved, opening_keys, assembly_pairs, assembly_sources, construction_profile, refreshed_heights, bottom, top, recipes, dz, old_shape, topology_shapes, topology_index, height_changes):
    layers={layer_of(e)for e in existing}
    if len(layers)!=1:_fail('構件材料來源圖層不唯一，不能任選 Tag。')
    layer=next(iter(layers));category=next(iter(categories))
    if primary and layer not in primary:
        category=_category(layer,snapshot,rules)
        if category is None:_fail('變更後圖層沒有可證明的白模分類：'+layer)
    template=deepcopy(proofs[0]);template.update(id=members[0]['group_id'],category=category,tag=_tag(layer,snapshot),
        source_layer=layer,source_layers=[layer],source_entity_ids=sorted(keys),source_handles=_source_handles(existing),
        base_z_mm=bottom+dz,height_mm=top-bottom,**_polygon_payload(new_shape) if isinstance(new_shape,Polygon) else {})
    # Fit each full source domain to actual protected soffits before subtracting
    # approved openings. Per-slice roof fitting would incorrectly fill windows.
    full=[]
    for n,p in enumerate(_parts(new_shape)):
        group=deepcopy(template);group.update(id=members[0]['group_id']+'/domain/'+str(n),**_polygon_payload(p))
        # This is the full source host before reopening its cuts. A persisted
        # leaf replacement pointer may name a sill and is not this domain's
        # identity; bounded accessories set their actual targets explicitly.
        group.pop('live_repair_replaced_group_ids',None)
        if any(proof.get('bounded_vertical_extent')is not None for proof in proofs):
            group['live_repair_replaced_group_ids']=[m['group_id']for m in members]
        for k in ('opening_part_role','opening_ids','semantic_role'):group.pop(k,None)
        row=_create_row(group,members[0],_parent(category,snapshot,members[0]))
        full.extend(_fit_fixed_live_create([row],snapshot,standard,'replace_from_cad',document)if standard else [row])
    source_state={'material':[_polygon_payload(p)for p in _parts(new_shape)],'plane_z_mm':new_z,'observed_at_utc':observed_at_utc,
        'entities':{k:deepcopy(current[k])for k in sorted(keys)if k in current}}
    if lattice_receipt is not None:source_state['native_lattice_source_preparation']=lattice_receipt
    if shared_profile is not None:
        source_state['planar_contract_entities']=deepcopy(shared_profile['current_native_entities'])
    if scope:source_state['wall_system_scope']=deepcopy(scope)
    prior_openings=(saved[0].get('opening_entities',{})if saved else {})
    source_state['opening_entities']={k:deepcopy(current[k])for k in sorted(opening_keys)if k in current}
    if assembly_pairs:source_state['whole_opening_regions']={p['id']:p['current_footprint']for p in assembly_pairs}
    if refreshed_heights:
        source_state['height_annotation_entities']={k:deepcopy(current[k])for value in refreshed_heights.values()for k in value['source_entity_ids']if k in current}
    cuts=sorted({bottom,top,*[z for _,lo,hi in recipes for z in (lo,hi)]})
    desired=[]
    for domain in full:
        p=_payload_polygon(domain['footprint']);lo=domain['base_z_mm'];hi=lo+domain['height_mm']
        for change in height_changes:
            if p.intersection(_payload_polygon(change['footprint'])).area>area_tolerance(p,_payload_polygon(change['footprint'])) and (change['new_range_mm'][0]<lo-.001 or change['new_range_mm'][1]>hi+.001):
                _fail('新的來源洞高超出當地實際板底／宿主範圍。')
        zs=sorted({lo,hi,*[z+dz for z in cuts if lo<z+dz<hi],
                   *[z for change in height_changes for z in change['new_range_mm']if lo<z<hi]});slices=[]
        for a,b in zip(zs,zs[1:]):
            sample=(a+b)/2-dz
            occupied=unary_union([shape for shape,l,h in recipes if l-1e-6<=sample<=h+1e-6])
            # Above a former short wall the standard extends material to soffit.
            if sample>=top:occupied=old_shape
            void=old_shape.difference(occupied)
            for change in height_changes:
                shape=_payload_polygon(change['footprint'])
                if change['old_range_mm'][0]<=sample<change['old_range_mm'][1]:void=void.difference(shape)
                if change['new_range_mm'][0]<=sample<change['new_range_mm'][1]:void=void.union(shape.intersection(old_shape))
            for pair in assembly_pairs:
                old_cut=pair['old'];covered=void.intersection(old_cut)
                if covered.area>area_tolerance(void,old_cut):
                    if old_shape.intersection(old_cut).difference(void).area>area_tolerance(old_shape,old_cut):
                        _fail('整組來源開口的實際淨空垂直角色不完整。')
                    void=void.difference(old_cut).union(pair['new'])
            for key in opening_keys-assembly_sources:
                original=prior_openings.get(key)or old.get(key)
                if original is None:_fail('既有開口缺少來源輪廓基線。')
                old_cut,_=_profile([original]);covered=void.intersection(old_cut)
                if covered.area>area_tolerance(void,old_cut):
                    if old_shape.intersection(old_cut).difference(void).area>area_tolerance(old_shape,old_cut):_fail('開口淨空的垂直角色不完整。')
                    void=void.difference(old_cut)
                    if key in current:
                        new_cut,_=_profile([current[key]]);void=void.union(new_cut)
            slices.append((a,b,p.difference(void)))
        desired.extend(_prisms(slices))
    # Per-leaf identity is not a family template. The current source contract
    # supplies opening roles; 3D material overlap supplies replacement lineage.
    from dwg_semantic.recognition.closed_profile_evidence import closed_opening_bindings
    bindings=closed_opening_bindings(proofs)
    opening_regions=[(pair['id'],pair['new'],binding['base_z_mm']+dz,binding['top_z_mm']+dz)
        for pair in assembly_pairs
        if (binding:=bindings.get(tuple(sorted(pair['source_entity_ids']))))is not None]
    prior_opening_regions=[(pair['id'],pair['old'],binding['base_z_mm']+dz,binding['top_z_mm']+dz)
        for pair in assembly_pairs
        if (binding:=bindings.get(tuple(sorted(pair['source_entity_ids']))))is not None]
    result=[];used=set()
    for lo,hi,p in desired:
        role,opening_ids,contributors=_leaf_binding(p,lo,hi,members,recipes,dz,opening_regions,prior_opening_regions)
        candidates=[m for m in contributors if abs(m['base_z_mm']+dz-lo)<1e-6 and abs(m['base_z_mm']+m['height_mm']+dz-hi)<1e-6]
        exact=[m for m in candidates if _actual_footprint(m).symmetric_difference(p).area<=area_tolerance(_actual_footprint(m),p)]
        preferred=(exact or contributors or members)[0]
        group=deepcopy(_provenance(preferred));identity=preferred['group_id']if len(contributors)==1 else'model-sync:'+_digest([sorted(keys),lo,hi,_polygon_payload(p)])[:24]
        if identity in used:identity='model-sync:'+_digest([sorted(keys),lo,hi,_polygon_payload(p)])[:24]
        used.add(identity)
        for field in ('opening_part_role','opening_ids','live_repair_replaced_group_ids'):
            group.pop(field,None)
        if role is not None:group.update(opening_part_role=role,opening_ids=opening_ids)
        if group.get('semantic_role')in ('sill','side','lintel','door_lintel')and group.get('semantic_role')not in (role,'door_lintel'if role=='lintel'else role):group.pop('semantic_role')
        group.update(id=identity,name=preferred.get('name')or identity,category=category,tag=template['tag'],
            source_layer=layer,source_layers=[layer],source_entity_ids=sorted(keys),source_handles=_source_handles(source_state['entities'].values()),
            base_z_mm=lo,height_mm=hi-lo,area_mm2=p.area,volume_mm3=p.area*(hi-lo),**_polygon_payload(p),model_sync_source_state=deepcopy(source_state),
            live_repair_replaced_group_ids=sorted(m['group_id']for m in contributors),geometry_basis='complete_live_cad_source_bound_difference')
        from dwg_semantic.geometry.source_gap_material import inherited_reference_sources
        references=inherited_reference_sources(proofs)
        if references or 'reference_source_entity_ids'in group:
            group['reference_source_entity_ids']=references
        group.pop('cad_live_revision',None)
        if construction_profile is not None:group['source_construction']=deepcopy(construction_profile['source_construction'])
        if shared_profile is not None:group['source_planar_contract']=deepcopy(shared_profile['contract'])
        if refreshed_heights:group['opening_height_bindings']=deepcopy(refreshed_heights)
        result.append(_create_row(group,preferred,_parent(category,snapshot,preferred)))
    return result


def _desired(members,keys,old,current,snapshot,document,standard,observed_at_utc,rules=None,job_decisions=None,*,history_snapshot=None):
    """Recompute native CAD material while keeping the approved vertical cuts."""
    if any(_provenance(m).get('source_material_family_id')or _provenance(m).get('source_material_family')for m in members):
        from dwg_semantic.sync.material_replay import desired
        try:return desired(members,document,snapshot,rules,job_decisions,standard,history_snapshot=history_snapshot)
        except (KeyError,TypeError,ValueError)as error:_fail('原線網材料家族重放停止：'+str(error))
    existing=[current[k]for k in sorted(keys)if k in current]
    if not existing:return []
    proofs=[_provenance(m)for m in members]
    from dwg_semantic.geometry.material_partition import preserves_owner_sources
    if any(preserves_owner_sources(p)for p in proofs):
        _fail('獨立來源覆蓋的分割材料需要完整來源綁定重審；不能合併回主要來源或略過交集相依。')
    if any(p.get('source_composite_evidence') and not any(p.get(k) for k in
        ('source_construction','source_topology_evidence','source_planar_contract')) for p in proofs):
        _fail('歷史自訂基底只有成品輪廓，缺少可重算來源構造；保留歷史核定，本次同步需重新審查。')
    from dwg_semantic.geometry.component_assembly import descriptor as assembly_descriptor, saved_parent
    try:
        assemblies=[assembly_descriptor(p)for p in proofs]
        if any(a is not None for a in assemblies):
            parents={saved_parent(m,snapshot)for m in members}
            if len(parents)!=1 or None in parents or any(a!=assemblies[0]for a in assemblies):
                _fail('來源家族跨不同組織總成，需明示審查；不能自動搬組或合併。')
    except (TypeError,ValueError)as error:_fail(str(error))
    topology_shapes=[]; topology_index=None
    for proof in proofs:
        if proof.get('source_endpoint_evidence'):
            from dwg_semantic.recognition.local_topology import verify_endpoint_adoption
            from dwg_semantic.recognition.plan_geometry import SourceIndex
            try:
                if topology_index is None:topology_index=SourceIndex(document)
                endpoint=verify_endpoint_adoption(topology_index,proof['source_endpoint_evidence'])
                if not proof.get('source_topology_evidence'):topology_shapes.append(shape_of(endpoint['replacement_footprint']))
            except (KeyError,TypeError,ValueError)as error:_fail('原牆端來源證據已變更，需局部確認：'+str(error))
        if proof.get('source_topology_evidence'):
            from dwg_semantic.recognition.local_topology import verify_local_topology_witness
            from dwg_semantic.recognition.plan_geometry import SourceIndex
            evidence=proof['source_topology_evidence']
            reserved=[{'footprint':r['footprint']}for r in snapshot.get('protected_entities',[])if r.get('category')!='slab'and r.get('footprint')]
            try:
                if topology_index is None:topology_index=SourceIndex(document)
                witness=verify_local_topology_witness(topology_index,evidence,evidence['context_material_footprints'],forbidden=reserved)
                topology_shapes.append(shape_of(witness))
            except (KeyError,TypeError,ValueError)as error:_fail('局部拓撲來源已變更，需重新確認：'+str(error))
    from dwg_semantic.recognition.annotation_bindings import applied_opening_height_bindings, refresh_opening_height_bindings
    try:
        height_bindings=applied_opening_height_bindings(proofs,snapshot)
        for binding in height_bindings.values():
            targets=binding['target_source_entity_ids']
            if not targets or any(key not in current for key in targets):
                raise ValueError('高度標註綁定的開口目標來源已刪除或不完整，需局部重新綁定；不能留下失去目標的高度證據。')
            if any(key not in old or old[key]!=current[key]for key in targets):
                raise ValueError('高度標註綁定的開口目標來源已變更，需局部重新核對目標輪廓與作用範圍。')
        refreshed_heights,height_changes=refresh_opening_height_bindings(height_bindings,current)
    except (KeyError,TypeError,ValueError)as error:_fail(str(error))
    categories={m['category']for m in members};materials={m.get('material')for m in members}
    if len(categories)!=1 or len(materials)!=1:_fail('來源家族跨不同分類或材質；不能自動合併其語意。')
    primary={p.get('source_layer') for p in proofs}-{None,''}
    (existing, old_shape, new_shape, old_z, new_z, shared_profile, lattice_receipt, scope,
     opening_keys, saved, construction_profile) = _replay_source_difference(
        document, rules, job_decisions, proofs, keys, categories, primary, members, old,
        current, existing, topology_shapes, snapshot, history_snapshot,
    )
    old_shape, new_shape, recipes, assembly_pairs, assembly_sources, bottom, top, dz = _rebind_opening_intervals(
        document, rules, job_decisions, proofs, snapshot, keys, old, shared_profile, members,
        old_shape, new_shape, old_z, new_z, height_bindings, refreshed_heights, height_changes, opening_keys, current, saved,
    )
    result = _build_desired_leaves(existing, proofs, categories, primary, members, snapshot, new_shape, new_z, observed_at_utc, current, old, document, rules, standard, keys, lattice_receipt, shared_profile, scope, saved, opening_keys, assembly_pairs, assembly_sources, construction_profile, refreshed_heights, bottom, top, recipes, dz, old_shape, topology_shapes, topology_index, height_changes)
    return result


def _new_rows(entries,snapshot,document,standard,observed_at_utc,rules=None,decisions=None, *, saved_changes=()):
    grouped={};ignored=[]
    decisions=decisions or {};configs={};unsupported=[]
    for e in entries:
        if e.get('_sync_container_evidence_only'):ignored.append(e['entity_id']);continue
        config={**(decisions.get('layer_mapping',{}).get(layer_of(e))or{}),
                **(decisions.get('object_overrides',{}).get(e['entity_id'])or{})}
        category=_category(layer_of(e),snapshot,rules,config)
        if category is None:ignored.append(e['entity_id']);continue
        if str(e.get('type')) in ('TEXT','MTEXT','ATTRIB','ATTDEF','DIMENSION','POINT'):ignored.append(e['entity_id']);continue
        plane=source_plane(e)
        if plane['nonplanar']:
            if e['entity_id'] not in saved_changes:_fail('新構件來源不是共面輪廓。')
            unsupported.append(_saved_source_issue(e['entity_id'],e,'新構件來源不是共面輪廓'))
            continue
        config_key=_digest(config);configs[config_key]=config
        grouped.setdefault((layer_of(e),category,plane['plane_z_mm'],config_key),[]).append(e)
    output=[]
    for (layer,category,z,config_key),items in sorted(grouped.items()):
        config=configs[config_key]
        try:
            material,_=_profile(items, require_complete_for=saved_changes)
        except LiveRepairError as error:
            failed_ids = error.source_entity_ids if isinstance(error, SourceGeometrySyncError) else saved_changes
            changed_items = [item for item in items if item['entity_id'] in failed_ids]
            if not changed_items:raise
            unsupported.extend(_saved_source_issue(item['entity_id'],item,str(error)) for item in changed_items)
            continue
        templates=[r for r in snapshot['entities']if r['category']==category]
        specific=[r for r in templates if _provenance(r).get('source_layer')==layer]
        templates=specific or templates
        heights={r['height_mm']for r in templates if not _provenance(r).get('opening_ids')}
        if config.get('height_mm') is not None:
            from dwg_semantic.native.live_coordinates import _number
            heights={_number(config['height_mm'],'已核定構件高度',positive=True)}
        if not standard and len(heights)!=1:
            changed_items = [item for item in items if item['entity_id'] in saved_changes]
            if not changed_items:_fail('補建新構件缺少唯一的既有分類高度或實際板底：'+layer)
            unsupported.extend(_saved_source_issue(item['entity_id'],item,'缺少唯一分類高度或實際板底')
                               for item in changed_items)
            continue
        for p in _parts(material):
            keys=sorted(e['entity_id']for e in items);identity='model-sync:'+_digest([keys,_polygon_payload(p)])[:24]
            group={'id':identity,'name':identity,'category':category,'tag':_tag(layer,snapshot),
                'source_layer':layer,'source_layers':[layer],'source_entity_ids':keys,
                'source_handles':_source_handles(items),**_polygon_payload(p),
                'base_z_mm':config.get('base_z_mm',z),'height_mm':next(iter(heights)) if heights else 1,'mode':'solid_extrusion',
                'area_mm2':p.area,'volume_mm3':p.area*(next(iter(heights))if heights else 1),
                'model_sync_source_state':{'material':[_polygon_payload(q)for q in _parts(material)],'plane_z_mm':z,'observed_at_utc':observed_at_utc,
                    'entities':{e['entity_id']:deepcopy(e)for e in items},'opening_entities':{}},
                'geometry_basis':'new_complete_live_cad_source_contour','evidence':['complete_live_cad_model_read','existing_category_height_or_actual_protected_soffit']}
            row=_create_row(group,templates[0]if templates else None,_parent(category,snapshot))
            output.extend(_fit_fixed_live_create([row],snapshot,standard,'add_missing',document)if standard else [row])
    _require_supported_saved_sources(unsupported)
    return output,ignored


def _graft_inner_rings(families, current, claimed):
    unclaimed_rings = []
    for key, entity in current.items():
        if key not in claimed:
            inner = _entity_polygon(entity)
            if inner is not None:
                unclaimed_rings.append((key, entity, inner))
    if not unclaimed_rings:
        return families

    polygons = {}
    candidates = []
    for index, (members, keys) in enumerate(families):
        if members[0]['category'] not in ('architectural_wall', 'structural_wall'):
            continue
        for key in keys:
            if key in current:
                if key not in polygons:
                    polygons[key] = _entity_polygon(current[key])
                if polygons[key] is not None:
                    candidates.append((index, current[key], polygons[key]))
    tree = STRtree([polygon for _, _, polygon in candidates])

    grafts = {}
    for key, entity, inner in unclaimed_rings:
        matches = set()
        for candidate in sorted(tree.query(inner)):
            index, outer, polygon = candidates[candidate]
            if index in matches:
                continue
            if (polygon.area > inner.area + AREA and polygon.contains(inner)
                    and polygon.boundary.disjoint(inner.boundary)
                    and layer_of(outer) == layer_of(entity)
                    and outer.get('source_file') == entity.get('source_file')
                    and outer.get('instance_path', '') == entity.get('instance_path', '')
                    and source_plane(outer)['plane_z_mm'] == source_plane(entity)['plane_z_mm']):
                matches.add(index)
        if len(matches) > 1:
            _fail('新增內圈同時落在多個來源家族，不能推測材料歸屬。')
        if matches:
            grafts.setdefault(matches.pop(), set()).add(key)
    return [(members, keys | grafts.get(index, set()))
            for index, (members, keys) in enumerate(families)]


def _unsupported_saved_sources(old, current, claimed, protected, changed, snapshot, rules, decisions):
    """Reject changed source rows that have no supported material or opening route."""
    from dwg_semantic.intake.intake import GEOMETRY_TYPES
    from dwg_semantic.recognition.classifier import _is_layer

    issues = []
    known_layers = {layer_of(row) for row in old.values()}
    for key in sorted(changed):
        before, after = old.get(key), current.get(key)
        row = after or before
        layer = layer_of(row)
        if key in protected:
            reason = '受保護構件的來源已變更'
        elif row.get('unsupported'):
            reason = 'CAD 擷取器標示此實體構造不支援'
        elif before and after and (before.get('type') != after.get('type') or layer_of(before) != layer):
            reason = '實體類型或來源圖層改變，需重新判讀構件用途'
        elif key in claimed:
            continue
        elif _is_layer(layer, 'opening', rules):
            reason = '未綁定的門窗變更，缺少宿主與淨空證據'
        elif row.get('type') not in GEOMETRY_TYPES | {'HATCH'}:
            reason = '未綁定的 CAD 實體類型不支援整模同步'
        elif after is None:
            reason = '已刪除的來源未綁定可同步的白模構件'
        else:
            config = {**(decisions.get('layer_mapping', {}).get(layer) or {}),
                      **(decisions.get('object_overrides', {}).get(key) or {})}
            if (layer in known_layers or config.get('category')) and _category(layer, snapshot, rules, config) is not None:
                continue
            reason = '未分類、未映射為實體或參考圖層的變更'
        issues.append(_saved_source_issue(key, row, reason))
    _require_supported_saved_sources(issues)


def _saved_source_issue(key, row, reason):
    return {'code': 'unsupported_saved_source_change', 'source_entity_ids': [key],
            'layer': layer_of(row), 'entity_type': row.get('type'), 'message': reason}


def _require_supported_saved_sources(issues):
    if issues:
        raise WorkflowError('DWG 存檔含整模同步無法處理的結構性變更；請走 revise 或重新審查。', issues=issues)


def build_model_sync_plan(document,cad_model,snapshot,*,slab_decisions=None,decision_context=None,
                          component_index=None,index_status='disabled',allow_pickfirst=False):
    started=perf_counter()
    from dwg_semantic.sync.component_index import affected_components, family_id, intersects, bounds, validate_index, source_influence
    from dwg_semantic.geometry.source_delta import source_delta
    if decision_context and decision_context['status']!='aligned':
        _fail('決策差異尚未核定，不能建立可套用的整模同步計畫。')
    rules=decision_context['rules'] if decision_context else _rules()
    if decision_context:
        slab_decisions=decision_context['decisions'].get('slabs')
    _validate_snapshot(snapshot);standard=_fixed_live_standard(snapshot)
    from dwg_semantic.geometry.component_assembly import saved_parent
    try:
        for member in snapshot.get('entities',[]):saved_parent(member,snapshot)
    except (TypeError,ValueError)as error:_fail(str(error))
    manifest=document['intake'];bound=snapshot['root'].get('source_manifest',{})
    if (bound.get('source_sha256')!=manifest.get('source_sha256') or _path_key(bound.get('source_path'))!=_path_key(manifest.get('source_path'))or bound.get('dependencies',[])!=manifest.get('dependencies',[])):
        _fail('整模同步的 CAD／SKP 來源與參照綁定不一致。')
    proof=snapshot.get('global_read')or{}
    if proof.get('schema')!='dwg-skp-global-read-v1' or len(proof.get('inventory_sha256',''))!=64:_fail('缺少完整 SKP 幾何與參考清單的漂移證據。')
    disk_sha256 = read_source_disk(document)
    baseline = active_source_sha256(snapshot['root'])
    advancing = disk_sha256 != baseline
    if allow_pickfirst and not advancing and not cad_model.get('document', {}).get('fingerprint_guid'):
        raise WorkflowError('整模同步需要 CAD FingerprintGuid 實讀身分。')
    signature = validate_model_snapshot(cad_model, document, allow_pickfirst=advancing or allow_pickfirst, disk_sha256=disk_sha256)
    advance = None
    if advancing:
        if cad_model.get('source_disk_sha256') != disk_sha256:
            raise WorkflowError('缺少目前磁碟 DWG 的版本證據，請重新讀取整模。')
        validate_saved_identity(cad_model, document, bound)
        advance = {'schema': SAVED_SOURCE_SCHEMA, 'previous_sha256': baseline, 'current_sha256': disk_sha256,
                   'fingerprint_guid': cad_model['document'].get('fingerprint_guid'),
                   'version_guid': cad_model['document'].get('version_guid')}
    live = normalized_model(cad_model, document, allow_pickfirst=advancing or allow_pickfirst, disk_sha256=disk_sha256)
    old,current=_index(document),_index(live)
    old=_historical_sources(snapshot,old,current)
    if component_index is not None:
        component_index,index_status=validate_index(component_index,document,snapshot,decision_context)
    affected,delta=affected_components(component_index,current)
    if delta is None:delta=source_delta(old,current)
    # Coverage comes from source rows and native bindings. The disposable
    # component index only decides which material families need recomputation.
    saved_changes = set()
    if advance:
        saved_changes = {key for keys in source_delta(old, current).values() for key in keys}
    if decision_context and rules.get('source_profile_conventions'):
        from dwg_semantic.recognition.source_profiles import profile_review_requests, profile_review_blockers
        changed=set(delta['added']+delta['modified'])
        requests=[r for r in profile_review_requests(live,rules) if changed.intersection(r['source_entity_ids'])]
        blockers=profile_review_blockers(requests,decision_context['decisions'])
        if blockers:_fail('來源規則無法確定新增／變更構件用途，須確認本案決策：'+json.dumps(blockers,ensure_ascii=False))
    reusable_slabs={r['entity_ids'][0] for k,r in (component_index or {}).get('components',{}).items()
                    if r['kind']=='slab' and k not in affected}
    recognized=perf_counter()
    from dwg_semantic.sync.slab_sync import plan_slabs, overlap_blockers
    try:
        slabs=plan_slabs(live,snapshot,old,current,cad_model['observed_at_utc'],slab_decisions,
                         reusable_entity_ids=reusable_slabs)
    except SourceGeometrySyncError as error:
        _require_supported_saved_sources([_saved_source_issue(key, current.get(key) or old[key], str(error))
                                           for key in sorted(saved_changes.intersection(error.source_entity_ids))])
        raise
    working=deepcopy(snapshot)
    working['protected_entities']=[r for r in snapshot.get('protected_entities',[])if r['category']!='slab']+slabs['post']
    families=_families(snapshot,old,current);claimed=set(slabs['claimed']);targets=list(slabs['targets']);create=list(slabs['create']);unchanged=list(slabs['unchanged']);audit=list(slabs['audit'])
    from dwg_semantic.geometry.material_catalog import catalog_for, validate_catalog
    for members,keys in families:
        if any(_provenance(m).get('source_material_family_id')for m in members):
            try:validate_catalog(catalog_for(members),live,rules,decision_context['decisions']if decision_context else {})
            except (KeyError, TypeError, ValueError) as error:
                _require_supported_saved_sources([_saved_source_issue(key, current.get(key) or old[key], str(error))
                                                   for key in sorted(keys & saved_changes)])
                _fail('原線網材料家族資格停止：'+str(error))
    owned={k for _,keys in families for k in keys}
    bound_openings=set().union(*(_opening_source_keys([_provenance(m)for m in members],snapshot,old,current,rules)
                                for members,_ in families))
    owned|=bound_openings
    from dwg_semantic.recognition.annotation_bindings import applied_opening_height_bindings
    try:
        annotation_keys={key for members,_ in families for value in applied_opening_height_bindings(
            [_provenance(m)for m in members],snapshot).values()for key in value['source_entity_ids']}
    except (KeyError,TypeError,ValueError)as error:_fail(str(error))
    owned|=annotation_keys;claimed|=annotation_keys
    endpoint_keys={key for members,_ in families for m in members for key in _provenance(m).get('source_endpoint_evidence',{}).get('source_entity_ids',[])}
    owned|=endpoint_keys;claimed|=endpoint_keys
    # A new native closed inner ring on the same source layer and instance is
    # a topological material boundary, not an independent solid inside a wall.
    # Require a unique containing source family; never rank by distance.
    families = _graft_inner_rings(families, current, owned | set(slabs['claimed']))
    # Unsupported/protected objects remain immutable; changed source evidence
    # must block rather than silently claim the complete model is synchronized.
    protected_keys=set()
    for row in snapshot.get('protected_entities',[]):
        if row['category']=='slab':continue
        keys=_source_refs(_provenance(row),old,current);protected_keys|=keys
        if not advance and any(old.get(k)!=current.get(k)for k in keys):_fail('受保護樓板或未支援構件的 CAD 來源已變更；需專屬修訂流程。')
    decisions = decision_context['decisions'] if decision_context else {}
    if advance:
        _unsupported_saved_sources(old, current, claimed | owned | set().union(*(keys for _, keys in families)),
                                   protected_keys, saved_changes, snapshot, rules, decisions)
    recomputed=0;reused=0;approved_cache={}
    # Include both former and new roof influence. A moved/new soffit can affect
    # a family that was not a dependency of the former source extent.
    changed_roofs=[bounds(r) for r in snapshot.get('protected_entities',[])
                   if r['entity_id'] in {t['entity_id'] for t in slabs['targets']}
                   and _provenance(r).get('slab_role')=='overhead_slab']
    changed_roofs += [bounds(r) for r in slabs['create'] if _provenance(r).get('slab_role')=='overhead_slab']
    for members,keys in families:
        claimed|=keys
        identity=family_id(keys)
        cached=(component_index or {}).get('components',{}).get(identity)
        if (cached and identity not in affected and
            not any(intersects(b,bounds(m)) for b in changed_roofs for m in members)):
            unchanged.extend(m['entity_id'] for m in members);reused+=1
            audit.append({'source_entity_ids':sorted(keys),'original_group_ids':[m['group_id']for m in members],
                'unchanged_count':len(members),'remove_count':0,'create_count':0})
            continue
        desired=_approved_unchanged_family(members,keys,old,current,snapshot,working,document,decision_context,approved_cache)
        if desired is None:
            recomputed+=1
            try:
                desired=_desired(members,keys,old,current,working,live,standard,cad_model['observed_at_utc'],rules,
                                 decision_context['decisions']if decision_context else None,history_snapshot=snapshot)
            except LiveRepairError as error:
                if advance:
                    _require_supported_saved_sources([_saved_source_issue(key, current.get(key) or old[key], str(error))
                                                       for key in sorted(keys & saved_changes)])
                _fail(str(error)+' '+json.dumps({'family_id':identity,'member_count':len(members),
                    'categories':sorted({m['category']for m in members}),
                    'materials':sorted({m.get('material')for m in members},key=str)},ensure_ascii=False))
        else:reused+=1
        remaining=list(members);pending=[]
        for row in desired:
            matches=[m for m in remaining if _equal(m,row)]
            if len(matches)>1:_fail('多個原生構件同時符合相同差異候選，來源實例不唯一。')
            if matches:remaining.remove(matches[0]);unchanged.append(matches[0]['entity_id'])
            else:pending.append(row)
        retained_ids={m['group_id']for m in members if m not in remaining};assigned=set(retained_ids)
        for row in pending:
            if row['group_id']in assigned:
                identity='model-sync:'+_digest([sorted(keys),row['base_z_mm'],row['height_mm'],row['footprint']])[:24]
                row['group_id']=identity;row['provenance']['id']=identity
            assigned.add(row['group_id'])
        targets.extend(_target_row(m)for m in remaining);create+=pending
        audit.append({'source_entity_ids':sorted(keys),'original_group_ids':[m['group_id']for m in members],
            'unchanged_count':len(members)-len(remaining),'remove_count':len(remaining),'create_count':len(pending)})
    deleted_openings=[m for members,keys in families if not any(k in current for k in keys)for m in members
        if _provenance(m).get('opening_ids')]
    for e in current.values():
        if e['entity_id']in claimed|protected_keys:continue
        p=_entity_polygon(e)
        if p is not None and any(p.intersection(_actual_footprint(m)).area>area_tolerance(p,_actual_footprint(m)) for m in deleted_openings):
            _fail('重新繪製的新來源與已刪除的門窗牆家族交會；缺少來源接續證據，不能填回開口。')
    unclaimed=[e for k,e in current.items()if k not in claimed|protected_keys|bound_openings]
    if any(_provenance(m).get('source_material_family_id')for m in snapshot['entities']):
        for e in unclaimed:
            if e['entity_id']in old or e.get('type')not in ('LINE','LWPOLYLINE','POLYLINE','HATCH'):continue
            decisions=decision_context['decisions']if decision_context else{}
            cfg={**(decisions.get('layer_mapping',{}).get(layer_of(e))or{}),**(decisions.get('object_overrides',{}).get(e['entity_id'])or{})}
            if cfg.get('category')is None:_fail('新增來源用途未決；需既有正式分類決策，不能由舊家族猜測。')
    from dwg_semantic.recognition.classifier import _is_layer
    if any(_is_layer(layer_of(e),'opening',rules)and old.get(e['entity_id'])!=e for e in unclaimed):
        _fail('新增或變更的未綁定門窗來源缺少宿主與淨空證據；請先用局部開口同步確認。')
    retained_references=_approved_unchanged_references(unclaimed,old,snapshot,document,decision_context,approved_cache)
    new,ignored=_new_rows([e for e in unclaimed if e['entity_id']not in retained_references],working,live,standard,cad_model['observed_at_utc'],rules,
                          decisions, saved_changes=saved_changes)
    ignored+=sorted(retained_references)
    if advance:
        _require_supported_saved_sources([_saved_source_issue(key, current[key], '圖元變更未產生可同步的白模差異')
                                           for key in sorted(saved_changes.intersection(ignored))])
    create+=new
    blockers=overlap_blockers(create,snapshot,{t['entity_id']for t in targets})if slabs['targets']or slabs['create']else _overlap_blockers(create,snapshot,{t['entity_id']for t in targets})
    if blockers:_fail('整模差異更新有構件或受保護樓板碰撞：'+json.dumps(blockers,ensure_ascii=False))
    ids=[r['group_id']for r in create]
    if len(set(ids))!=len(ids):_fail('整模更新結果有重複構件 ID。')
    new_categories=sorted({r['category']for r in create if r['parent_entity_id'].startswith('new-category:')})
    from dwg_semantic.sync.live_mesh import require_native_conditioning
    require_native_conditioning(snapshot,create)
    from dwg_semantic.sync.sync_decisions import public_resolution
    return seal_live_repair_plan({'schema':'dwg-skp-live-repair-plan-v1','status':'ready_to_apply'if targets or create or advance else'up_to_date',
        **({'decision_resolution':public_resolution(decision_context),
            'component_index_update':{'path':str(Path(decision_context['job'])/'sync-component-index.json'),
                                      'document_sha256':_digest(document),'sources':deepcopy(current)}} if decision_context else {}),
        'action':'synchronize_model','slab_sync_version':'1.0','modeling_standard':standard,'fixed_standard_audit':deepcopy(snapshot['root'].get('fixed_standard_audit')),
        'model':{'guid':snapshot['model']['guid'],'path':snapshot['model']['path'],'root_entity_id':snapshot['root']['entity_id'],
            'root_payload_sha256':snapshot['root'].get('payload_sha256'),'global_read':deepcopy(proof),
            'snapshot_context':{'root':deepcopy(snapshot['root']),'containers':deepcopy(snapshot.get('containers',[])),
                'entities':deepcopy(snapshot['entities']),'protected_entities':deepcopy(snapshot.get('protected_entities',[]))}},
        'source':{'path':manifest['source_path'],'sha256':manifest['source_sha256'],'manifest':deepcopy(manifest),
            **({'saved_source_advance': advance} if advance else {}),
            'sync_model':{'schema':'dwg-cad-model-observation-v1','geometry_signature':signature,'document':deepcopy(cad_model['document']),
                'observed_at_utc':cad_model['observed_at_utc'],'selection_count':cad_model['selection_count'],
                **({'allow_pickfirst': True} if allow_pickfirst else {})},'items':audit},
        'targets':targets,'create':create,'create_containers':[{'entity_id':'new-category:'+c,'name':c,'parent_entity_id':snapshot['root']['entity_id']}for c in new_categories],
        'difference_summary':{'unchanged_count':len(unchanged),'unchanged_entity_ids':sorted(unchanged),'remove_count':len(targets),
            'create_count':len(create),'reference_only_source_count':len(ignored),'reference_only_source_ids':sorted(ignored),'family_audit':audit},
        'incremental_recognition':{'index_status':index_status,'source_delta':delta,
            'source_influence':source_influence(component_index['sources'] if component_index else old,current,delta),
            'affected_component_ids':sorted(affected) if affected is not None else None,
            'recomputed_families':recomputed,'reused_families':reused,
            'recomputed_slabs':slabs['recomputed_count'],'reused_slabs':slabs['reused_count'],
            'recognition_seconds':recognized-started,'recomputation_seconds':perf_counter()-recognized,
            'native_full_read_required':True},
        'write_policy':{'active_model_only':True,'create_new_skp':False,'save_model':False,'single_undo_operation':True,'verify_before_commit':True}})
