"""Typed, source-bound AFF review without nearest-text or floor-role guessing."""
from __future__ import annotations

import copy
import math
import re

from shapely.geometry import Polygon

from dwg_semantic.core.primitives import finite_number

OPENING_HEIGHT_SCHEMA = 'dwg-opening-height-bindings-v1'


def opening_height_targets(document, classification, decisions, *, metadata_only=False, _sources=None):
    """Catalog adoption intent separately from geometry and height validity.

    A confirmed assembly wins over a reference layer. Unadopted candidates
    retain their role evidence instead of silently acquiring physical heights.
    """
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    from dwg_semantic.recognition.source_footprints import _footprint
    from dwg_semantic.core.primitives import encode_polygon as footprint
    from dwg_semantic.recognition.candidate_config import candidate_config
    by_id = {entity_key(e): e for e in model_entities(document)} if _sources is None else _sources
    entities = by_id.values()
    automatic = classification.get('automatic_plan', {}) or {}
    targets = []
    consumed = set()
    for candidate in automatic.get('door_assemblies', []):
        row = copy.deepcopy(candidate)
        config, primary, ids, layers, _, conflicts = candidate_config(row, by_id, decisions)
        roles = {key: {**decisions.get('layer_mapping', {}).get(_raw_layer(by_id[key], decisions.get('source_tag_policy', 'effective')), {}),
                        **decisions.get('object_overrides', {}).get(key, {})}.get('category') for key in ids}
        local = decisions.get('object_overrides', {}).get(row['id'], {})
        enabled = decisions.get('use_automatic_plan_recognition', True) is not False
        if not enabled:
            status = 'automatic_disabled'
        elif config.get('category') == 'opening' and config.get('footprint_confirmed') and primary in layers and not conflicts:
            status = 'adopted'
        elif (local.get('category') in {'reference', 'exclude'} and str(local.get('reason') or '').strip()
              or ids and len(ids) == len(row.get('source_entity_ids', [])) and
              all(role in {'reference', 'exclude'} for role in roles.values()) and config.get('category') != 'opening'):
            status = 'reference_unused'
        else:
            status = 'role_unresolved'
        # A hosted contour owns its exact evidence while its parent role is
        # pending. Incomplete recognition does not claim raw openings.
        owned = set()
        if enabled and row.get('clearance_footprint') and (
                status == 'adopted' or
                status == 'role_unresolved' and row.get('status') == 'plan_geometry_resolved'):
            owned = {key for field in ('constituent_source_ids', 'source_ids', 'source_entity_ids')
                     for key in row.get(field, []) if key in by_id
                     and not decisions.get('object_overrides', {}).get(key, {}).get('footprint')}
            consumed.update(owned)
        row.update(adoption_status=status, source_roles=roles, effective_config=config,
                   decision_issues=conflicts, owned_constituent_ids=sorted(owned))
        targets.append(row)
    # A raw object is independently physical only through its own decision.
    from collections import Counter
    from dwg_semantic.recognition.mixed_roles import facade_reference_by_source
    from dwg_semantic.recognition.source_composites import inherited_leaf_dispositions
    consumed.update(inherited_leaf_dispositions(classification, by_id, decisions))
    consumed.update(facade_reference_by_source(classification, decisions))
    handles = Counter(e.get('handle') or e.get('source_handle') for e in entities)
    for key, entity in by_id.items():
        if key in consumed:
            continue
        layer = _raw_layer(entity, decisions.get('source_tag_policy', 'effective'))
        overrides = decisions.get('object_overrides', {})
        local = overrides.get(key)
        handle = entity.get('handle') or entity.get('source_handle')
        if local is None and handles[handle] == 1:
            local = overrides.get(handle)
        config = {**decisions.get('layer_mapping', {}).get(layer, {}), **(local or {})}
        if config.get('category') != 'opening':
            continue
        row = {'id': key, 'source_entity_ids': [key], 'source_layer': layer,
               'adoption_status': 'adopted', 'source_roles': {key: 'opening'}, 'effective_config': config}
        if not metadata_only:
            try:
                shape, _ = _footprint(entity, config)
                if shape is not None and shape.is_valid and shape.area > 0:
                    row['clearance_footprint'] = footprint(shape)
            except (KeyError, TypeError, ValueError):
                pass  # Geometry still has its ordinary independent blocker.
        targets.append(row)
    return targets


def _finite(value, *, positive=False):
    if not finite_number(value) or (positive and value<=0):
        raise ValueError('finite '+('positive 'if positive else'')+'number required')
    return float(value)


def opening_note_tokens(document, config):
    """Interpret only declared source syntax; never infer code semantics or units."""
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    notes={entity_key(e):e for e in model_entities(document)if e.get('type')in
           {'TEXT','MTEXT','ATTRIB','MLEADER','MULTILEADER','DIMENSION'}and not e.get('unsupported')and e.get('is_instance_value')is not False}
    conventions={};tokens=[];issues=[]
    for rule in config.get('conventions',[]):
        try:
            key=rule['id']
            if not isinstance(key,str)or not key or key in conventions:raise ValueError('unique convention ID required')
            if rule['meaning']not in {'clear_height','sill_above_floor','head_above_floor'}:raise ValueError('typed opening surface required')
            regex=re.compile(rule['pattern'])
            if 'value'not in regex.groupindex:raise ValueError('named value capture required')
            _finite(rule.get('value_scale',1),positive=True)
            if rule.get('width_basis','clearance')not in {'clearance','assembly_axis','leaf_span'}:raise ValueError('declared opening width basis is unsupported')
            if 'width'in regex.groupindex:_finite(rule.get('width_scale_mm'),positive=True)
            conventions[key]=rule
            for identity,note in notes.items():
                if rule.get('source_layers')and note.get('effective_layer',note.get('layer'))not in rule['source_layers']:continue
                raw=str(note.get('text')or note.get('text_override')or'').strip()
                match=regex.fullmatch(raw)
                if match is None:continue
                unit=match.groupdict().get('unit')or rule.get('unit')
                if unit not in {'mm','cm','m'}:raise ValueError('source annotation unit unresolved')
                if match.groupdict().get('unit')and rule.get('unit')and match.group('unit')!=rule['unit']:
                    raise ValueError('literal unit contradicts declared convention')
                value=_finite(float(match.group('value')))*_finite(rule.get('value_scale',1),positive=True)*{'mm':1,'cm':10,'m':1000}[unit]
                if value<0 or(rule['meaning']=='clear_height'and value==0):raise ValueError('invalid opening height')
                width=float(match.group('width'))*rule['width_scale_mm']if match.groupdict().get('width')is not None else None
                if width is not None:_finite(width,positive=True)
                tokens.append({'annotation_source_id':identity,'convention_id':key,'raw_text':raw,'meaning':rule['meaning'],
                    'value_mm':value,'unit':unit,'width_mm':width,'convention':copy.deepcopy(rule)})
        except (KeyError,TypeError,ValueError,re.error,OverflowError)as error:
            issues.append({'code':'invalid_opening_height_convention','convention_id':rule.get('id')if isinstance(rule,dict)else None,'detail':str(error)})
    return notes,tokens,issues


def propose_opening_height_bindings(document, candidates, config):
    """Width plus bounded, unique geometric scope is evidence, never adoption."""
    from shapely.geometry import Point
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.core.primitives import xy, source_plane
    from dwg_semantic.recognition.source_entities import model_entities, entity_key
    notes,tokens,issues=opening_note_tokens(document,config);settings=config.get('proposal_settings');rows=[]
    source_planes={entity_key(e):source_plane(e)['plane_z_mm']for e in model_entities(document)}
    if not settings:return {'schema':OPENING_HEIGHT_SCHEMA,'proposals':[],'issues':issues,'tokens':tokens}
    try:
        distance=_finite(settings['maximum_distance_mm'],positive=True);error=_finite(settings['maximum_width_error_mm'],positive=True)
        margin=_finite(settings['minimum_score_margin_mm'],positive=True)
        for token in tokens:
            if token['width_mm']is None:continue
            note=notes[token['annotation_source_id']];position=note.get('position_world')or note.get('position')
            if position is None:continue
            point=Point(xy(position));matches=[]
            for target in candidates:
                ids=target['source_entity_ids']
                if not ids or any(k.split(':')[0]!=token['annotation_source_id'].split(':')[0]for k in ids):continue
                planes=[source_planes.get(k,target.get('source_plane_z_mm'))for k in ids]
                note_plane=source_plane({'vertices_world':[position]})['plane_z_mm']
                if note_plane is None or any(z is None or abs(z-note_plane)>.01 for z in planes):continue
                footprint=target.get('clearance_footprint')or target.get('footprint')
                if not footprint:continue
                shape=shape_of(footprint);basis=token['convention'].get('width_basis','clearance')
                if basis=='clearance':
                    ring=list(shape.minimum_rotated_rectangle.exterior.coords)
                    width=max(math.dist(a,b)for a,b in zip(ring,ring[1:]))
                elif basis=='assembly_axis':
                    axis=target.get('axis_world_mm')
                    if not axis:continue
                    width=math.dist(*axis)
                else:
                    width=target.get('leaf_span_mm')
                    if width is None:continue
                _finite(width,positive=True)
                drift=abs(width-token['width_mm']);gap=point.distance(shape)
                if drift<=error and gap<=distance:
                    matches.append({'candidate_id':target['id'],'distance_mm':gap,'width_error_mm':drift,'score_mm':gap+drift,
                                    'width_basis':basis,'observed_width_mm':width})
            matches.sort(key=lambda r:(r['score_mm'],r['candidate_id']))
            unique=bool(matches)and(len(matches)==1 or matches[1]['score_mm']-matches[0]['score_mm']>=margin)
            rows.append({**token,'candidates':matches,'status':'unique_source_supported_candidate'if unique else'ambiguous_or_unassigned',
                'proposed_target_id':matches[0]['candidate_id']if unique else None,'requires_review':True})
    except (KeyError,TypeError,ValueError,OverflowError)as exception:
        issues.append({'code':'invalid_opening_height_proposal_scope','detail':str(exception)})
    return {'schema':OPENING_HEIGHT_SCHEMA,'proposals':rows,'issues':issues,'tokens':tokens}


def resolve_opening_heights(document, candidates, decisions):
    """Apply reviewed source bindings to a copy; retain coverage and contradictions."""
    config=decisions.get('opening_annotation_bindings')
    if config is None:return decisions,None
    result=copy.deepcopy(decisions);audit={'schema':OPENING_HEIGHT_SCHEMA,'records':[],'issues':[],'coverage':[]}
    if not isinstance(config,dict)or config.get('schema')!=OPENING_HEIGHT_SCHEMA:
        audit['issues'].append({'code':'invalid_opening_height_binding_schema'});return result,audit
    if not isinstance(config.get('conventions'),list)or not isinstance(config.get('bindings'),list):
        audit['issues'].append({'code':'invalid_opening_height_binding_collections'});return result,audit
    audit['annotation_extraction']=copy.deepcopy(document.get('annotation_extraction',{'status':'legacy_coverage_unknown'}))
    try:notes,tokens,issues=opening_note_tokens(document,config)
    except (TypeError,AttributeError)as error:
        audit['issues'].append({'code':'invalid_opening_height_conventions','detail':str(error)});return result,audit
    audit['issues'].extend(issues)
    for row in candidates:
        status = row.get('adoption_status', 'adopted')
        if status != 'adopted':
            audit['coverage'].append({'candidate_id': row['id'], 'status': status,
                                      'source_entity_ids': row.get('source_entity_ids', []),
                                      'source_roles': row.get('source_roles', {})})
            if status == 'role_unresolved':
                audit['issues'].append({'code': 'opening_source_role_unresolved', 'candidate_id': row['id'],
                    'source_entity_ids': row.get('source_entity_ids', []), 'source_roles': row.get('source_roles', {}),
                    'next_step': 'source-report --candidate-id; edit-decisions or revise --decisions-patch; review and current preview approval'})
    candidates = [c for c in candidates if c.get('adoption_status', 'adopted') == 'adopted']
    targets={c['id']:c for c in candidates};bound={};seen=set()
    proposals=propose_opening_height_bindings(document,candidates,config);audit['issues'].extend(proposals['issues'])
    for binding in config.get('bindings',[]):
        try:
            identity=binding['id']
            if not isinstance(identity,str)or not identity or identity in seen:raise ValueError('unique binding ID required')
            seen.add(identity);note_id=binding['annotation_source_id'];rule=binding['convention_id']
            matches=[t for t in tokens if t['annotation_source_id']==note_id and t['convention_id']==rule]
            if len(matches)!=1:raise ValueError('exact source token missing or ambiguous')
            token=matches[0];relation=binding['relation'];ids=binding['target_ids']
            if not isinstance(ids,list)or not ids or len(ids)!=len(set(ids))or not set(ids)<=targets.keys():raise ValueError('complete unique target IDs required')
            if not str(relation.get('reason')or'').strip():raise ValueError('source relationship reason required')
            if relation.get('kind')not in {'explicit_source_scope','measured_width_and_scope','leader_attachment'}:raise ValueError('supported source relationship required')
            reference=_finite(binding['reference_z_mm']);policy=binding['policy']
            if policy not in {'follow_source','confirmed_override'}:raise ValueError('explicit adoption policy required')
            for target_id in ids:
                target=targets[target_id]
                if any(k.split(':')[0]!=note_id.split(':')[0]for k in target['source_entity_ids']):raise ValueError('cross-source binding prohibited')
                if relation['kind']=='measured_width_and_scope':
                    rows=[r for r in proposals['proposals']if r['annotation_source_id']==note_id and r['convention_id']==rule]
                    if len(rows)!=1 or rows[0]['proposed_target_id']!=target_id:raise ValueError('measured relationship no longer unique')
                if relation['kind']=='leader_attachment':
                    from shapely.geometry import Point
                    from dwg_semantic.core.primitives import xy
                    from dwg_semantic.recognition.plan_geometry import shape_of
                    points=[line['start_world']for line in notes[note_id].get('leader_lines',[])if line.get('start_world')is not None]
                    owners=[t['id']for t in candidates if any(shape_of(t.get('clearance_footprint')or t['footprint']).buffer(.001).covers(Point(xy(p)))for p in points)]
                    if owners!=[target_id]:raise ValueError('leader attachment is missing or ambiguous')
                key=token['meaning'];bucket=bound.setdefault(target_id,{})
                if key in bucket:raise ValueError('multiple annotations for one opening surface require explicit conflict resolution')
                value=token['value_mm']+(reference if key!='clear_height'else 0)
                bucket[key]={'value':value,'token':token,'binding':copy.deepcopy(binding)}
                audit['records'].append({'binding_id':identity,'candidate_id':target_id,'annotation_source_id':note_id,'meaning':key,'value_mm':value,'status':'source_bound'})
        except (KeyError,TypeError,ValueError,OverflowError)as error:
            audit['issues'].append({'code':'opening_height_binding_unresolved','binding_id':binding.get('id')if isinstance(binding,dict)else None,'detail':str(error)})
    for candidate in candidates:
        identity=candidate['id'];local=result.setdefault('object_overrides',{}).setdefault(identity,{})
        effective = {**candidate.get('effective_config', {}), **local}
        fields=bound.get(identity,{})
        related=[p for p in proposals['proposals']if p['proposed_target_id']==identity or
                 (p['proposed_target_id']is None and identity in {r['candidate_id']for r in p['candidates']})]
        used_notes={f['token']['annotation_source_id']for f in fields.values()}
        extra_notes={p['annotation_source_id']for p in related}-used_notes
        if extra_notes:audit['issues'].append({'code':'unbound_opening_height_annotation','candidate_id':identity,'annotation_source_ids':sorted(extra_notes)})
        if fields:
            try:
                base=_finite(local.get('base_z_mm',next(iter(fields.values()))['binding']['reference_z_mm']))
                fallback=local.get('height_mm',result.get('opening_height_mm'))
                height=fields['clear_height']['value']if 'clear_height'in fields else fields['head_above_floor']['value']-base if 'head_above_floor'in fields else _finite(fallback,positive=True)
                base=fields.get('sill_above_floor',{}).get('value',base)
                height=fields.get('clear_height',{}).get('value',height)
                if 'head_above_floor'in fields:
                    head=fields['head_above_floor']['value']
                    if 'clear_height'in fields and abs(head-base-height)>.001:raise ValueError('head, sill and clear height contradict')
                    height=head-base
                _finite(height,positive=True)
                policies={f['binding']['policy']for f in fields.values()}
                if len(policies)!=1:raise ValueError('mixed source and override policies')
                if 'confirmed_override'in policies:
                    if not str(local.get('reason')or'').strip():raise ValueError('override reason required')
                    adopted_base=_finite(local['base_z_mm']);adopted_height=_finite(local['height_mm'],positive=True)
                else:adopted_base,adopted_height=base,height
                proof={'schema':OPENING_HEIGHT_SCHEMA,'candidate_id':identity,'source_entity_ids':sorted({f['token']['annotation_source_id']for f in fields.values()}),
                    'fields':copy.deepcopy(fields),'source_range_mm':[base,base+height],'adopted_range_mm':[adopted_base,adopted_base+adopted_height],
                    'target_source_entity_ids':candidate['source_entity_ids'],'target_footprint':candidate.get('clearance_footprint')or candidate['footprint'],
                    'target_geometry':{k:copy.deepcopy(candidate[k])for k in ['axis_world_mm','leaf_span_mm','source_plane_z_mm']if k in candidate},
                    'policy':next(iter(policies)),'proposal_settings':copy.deepcopy(config.get('proposal_settings'))}
                local.update(base_z_mm=adopted_base,height_mm=adopted_height,opening_height_binding=proof)
                audit['coverage'].append({'candidate_id':identity,'status':'source_bound'if proof['policy']=='follow_source'else'explicit_job_override','base_z_mm':adopted_base,'height_mm':adopted_height})
            except (KeyError,TypeError,ValueError,OverflowError)as error:
                audit['issues'].append({'code':'opening_height_value_unresolved','candidate_id':identity,'detail':str(error)})
        elif related:
            audit['issues'].append({'code':'unbound_opening_height_annotation','candidate_id':identity,'annotation_source_ids':sorted({p['annotation_source_id']for p in related})})
            audit['coverage'].append({'candidate_id':identity,'status':'annotation_unresolved'})
        elif isinstance(effective.get('height_mm'),(int,float)) and not isinstance(effective.get('height_mm'),bool) and math.isfinite(effective['height_mm']) and effective['height_mm'] > 0 and str(effective.get('reason')or'').strip():
            audit['coverage'].append({'candidate_id':identity,'status':'explicit_job_decision','height_mm':effective['height_mm'],'base_z_mm':effective.get('base_z_mm',0)})
        else:
            audit['issues'].append({'code':'opening_height_coverage_missing','candidate_id':identity})
            audit['coverage'].append({'candidate_id':identity,'status':'unresolved'})
    audit['all_pass']=not audit['issues'];return result,audit


def applied_opening_height_bindings(proofs, snapshot):
    """Native provenance is applied state; reference records are legacy fallback."""
    from datetime import datetime,timezone
    records={};versions={}
    for proof in proofs:
        revision=proof.get('model_sync_source_state',{}).get('observed_at_utc')
        if revision is None:version=datetime.min.replace(tzinfo=timezone.utc)
        else:
            version=datetime.fromisoformat(revision.replace('Z','+00:00'))
            if version.tzinfo is None:raise ValueError('applied source revision needs timezone')
            version=version.astimezone(timezone.utc)
        for key,value in proof.get('opening_height_bindings',{}).items():
            if key in records and versions[key]==version and records[key]!=value:
                raise ValueError('conflicting applied opening height evidence in the same source revision')
            if key not in records or version>versions[key]:records[key]=copy.deepcopy(value);versions[key]=version
    opening_ids={key for proof in proofs for key in proof.get('opening_ids',[])}
    for row in snapshot.get('references',[]):
        proof=row.get('provenance',row);key=row.get('group_id',proof.get('id'))
        if key in opening_ids and key not in records and proof.get('opening_height_binding'):
            records[key]=copy.deepcopy(proof['opening_height_binding'])
    return records


def refresh_opening_height_bindings(records, current):
    """Re-evaluate exact source annotations against the accepted interpretation."""
    targets=[{'id':key,'source_entity_ids':proof['target_source_entity_ids'],'clearance_footprint':proof['target_footprint'],**proof.get('target_geometry',{})}
             for key,proof in records.items()]
    output={};changes=[]
    document={'entities':[e for e in current.values()if not e.get('instance_path')],
              'resolved_instances':[e for e in current.values()if e.get('instance_path')]}
    for key,proof in records.items():
        if proof.get('schema')!=OPENING_HEIGHT_SCHEMA:raise ValueError('unsupported applied opening height schema')
        cfg={'schema':OPENING_HEIGHT_SCHEMA,'conventions':[],'bindings':[],'proposal_settings':proof.get('proposal_settings')}
        for field in proof['fields'].values():
            rule=field['token']['convention'];binding=copy.deepcopy(field['binding']);binding['target_ids']=[key]
            cfg['conventions'].append(rule);cfg['bindings'].append(binding)
        cfg['conventions']=list({r['id']:r for r in cfg['conventions']}.values())
        oldlo,oldhi=proof['adopted_range_mm']
        dec={'opening_annotation_bindings':cfg,'object_overrides':{
            t['id']:{'base_z_mm':oldlo,'height_mm':oldhi-oldlo,'reason':'Existing verified applied opening range'}for t in targets}}
        adopted,audit=resolve_opening_heights(document,targets,dec)
        # Other openings provide competing geometric targets, not a requirement
        # to rebind their independent annotations in this single-record replay.
        issues=[r for r in audit['issues']if r.get('candidate_id',key)==key]
        if issues:raise ValueError('changed opening annotation requires review: '+str(issues))
        updated=adopted['object_overrides'][key].get('opening_height_binding')
        if updated is None:raise ValueError('opening source binding disappeared')
        if proof['policy']=='confirmed_override'and updated['source_range_mm']!=proof['source_range_mm']:
            raise ValueError('changed source contradicts confirmed opening override')
        output[key]=updated
        if updated['adopted_range_mm']!=proof['adopted_range_mm']:
            changes.append({'candidate_id':key,'footprint':proof['target_footprint'],
                            'old_range_mm':proof['adopted_range_mm'],'new_range_mm':updated['adopted_range_mm']})
    return output,changes


def _structural_elevation(binding, notes, source_ids, systems, number, config):
    """An explicit datum mapping for a literal slab-top token, never AFF."""
    if (binding.get('target_surface') != 'structural_top' or
            binding.get('target_field') != 'default_top_z_mm' or
            binding.get('reference_surface') != 'source_datum' or binding.get('policy') != 'follow_source'):
        raise ValueError('Structural elevation requires an explicit slab-top field, source datum and follow_source policy')
    key = binding['source_entity_id']; note = notes[key]
    system = systems[binding['applies_to_system_id']]
    if (key not in source_ids or key not in system.get('annotation_source_ids', []) or
            system.get('role') not in {'floor', 'overhead'}):
        raise ValueError('Structural elevation must belong to this explicit source-bound slab system')
    index = binding.get('token_index')
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ValueError('Invalid structural elevation token index')
    token = note['levels'][index]
    if token.get('level_kind') != 'structural_top' or not token.get('eligible_for_slab_elevation'):
        raise ValueError('Binding contradicts the literal structural slab-top token')
    override = binding.get('unit')
    if override is not None and (override not in {'mm', 'cm', 'm'} or
            (token.get('unit') is not None and override != token['unit'])):
        raise ValueError('A unit override cannot replace the literal source unit')
    unit = token.get('unit') or override
    if unit not in {'mm', 'cm', 'm'}:
        raise ValueError('Structural elevation requires its own known source unit')
    if 'source_to_model_z_offset_mm' in binding:
        offset = number(binding['source_to_model_z_offset_mm'], 'Source datum to model datum offset')
    elif config.get('floor_datum_m') is not None:
        offset = -number(config['floor_datum_m'], 'Source floor datum in meters') * 1000
    else:
        raise ValueError('Structural elevation requires an explicit source-to-model datum transformation')
    value = number(token['numeric_value'], 'Structural source elevation') * {'mm': 1, 'cm': 10, 'm': 1000}[unit]
    return {'id': binding['id'], 'token_kind': 'elevation', 'target_surface': 'structural_top',
            'target_field': 'default_top_z_mm', 'reference_surface': 'source_datum',
            'source_value_mm': value, 'value_z_mm': value+offset,
            'applies_to_system_id': system['id'], 'footprint': copy.deepcopy(system['extent']),
            'basis': binding['basis'], 'reason': binding['reason'],
            'source_entity_ids': sorted({key, *system.get('source_entity_ids', [])}),
            'annotation_source_ids': [key], 'source_token': copy.deepcopy(token), 'unit_used': unit,
            'source_to_model_z_offset_mm': offset, 'accepted_for_modeling': False,
            'status': 'resolved_source_bound_elevation_candidate_not_approval'}


def resolve_annotation_bindings(annotations, entities, config):
    notes = {row['entity_id']: row for row in annotations}
    source_ids = {row['entity_id'] for row in entities}
    issues, resolved, records = [], [], []
    bindings = config.get('annotation_bindings', [])
    regions = config.get('functional_regions', [])
    systems = config.get('systems', [])
    if not isinstance(bindings, list) or not isinstance(regions, list) or not isinstance(systems, list):
        return {'all_pass': False, 'issues': [{'code': 'invalid_annotation_binding_collections'}], 'records': []}, []
    region_index = {row.get('id'): row for row in regions if isinstance(row, dict)}
    system_index = {row.get('id'): row for row in systems if isinstance(row, dict)}
    ids = set()

    def number(value, label):
        if not finite_number(value):
            raise ValueError(label + ' must be a finite model-relative millimeter value')
        return float(value)

    for binding in bindings:
        identity = binding.get('id') if isinstance(binding, dict) else None
        try:
            if not identity or identity in ids:
                raise ValueError('Binding identity must be unique')
            ids.add(identity)
            if binding.get('basis') not in {'source_explicit', 'confirmed_job_decision'} or not str(binding.get('reason', '')).strip():
                raise ValueError('Binding requires its source/confirmed decision basis and reason')
            if binding.get('token_kind') == 'elevation':
                row = _structural_elevation(binding, notes, source_ids, system_index, number, config)
                records.append({'id': identity, 'status': 'resolved', 'binding': copy.deepcopy(binding)})
                resolved.append(row)
                continue
            if binding.get('token_kind') != 'aff_height' or binding.get('reference_surface') != 'finished_floor':
                raise ValueError('AFF must remain a height referenced to the finished floor')
            note = notes[binding['source_entity_id']]
            index = binding.get('token_index')
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ValueError('Invalid AFF token index')
            token = note['height_candidates'][index]
            target = binding.get('target_surface')
            if target not in {'structural_bottom', 'finished_ceiling', 'railing_top', 'curtain_top', 'door_head'}:
                raise ValueError('Target surface is unresolved or unsupported')
            if token['target_surface'] not in {'unresolved', target}:
                raise ValueError('Binding contradicts the literal source surface')
            if binding['basis'] == 'source_explicit' and token['target_surface'] != target:
                raise ValueError('A source-explicit binding needs a literal typed source surface')
            override_unit = binding.get('unit')
            if override_unit is not None and (override_unit not in {'mm', 'cm', 'm'} or
                    (token['unit'] is not None and override_unit != token['unit'])):
                raise ValueError('A unit override cannot replace the literal source unit')
            unit = token['unit'] or override_unit
            if unit not in {'mm', 'cm', 'm'}:
                raise ValueError('AFF unit is independent of H elevation units and remains unresolved')
            value = number(token['numeric_value'], 'AFF distance') * {'mm': 1, 'cm': 10, 'm': 1000}[unit]
            if value <= 0:
                raise ValueError('AFF distance must be positive')
            system = system_index[binding['applies_to_system_id']]
            if system.get('role') not in {'floor', 'overhead'}:
                raise ValueError('The actual floor/overhead owner must be explicitly bound')
            region = region_index[binding['functional_region_id']]
            if not region.get('source_entity_ids') or not set(region['source_entity_ids']) <= source_ids:
                raise ValueError('Functional region lacks complete source-bound evidence')
            footprint = region['footprint']
            domain = Polygon(footprint['outer'], footprint.get('holes', []))
            extent = Polygon(system['extent']['outer'], system['extent'].get('holes', []))
            if not domain.is_valid or domain.area <= .1 or not extent.buffer(.001).covers(domain):
                raise ValueError('Functional region must be valid and contained by its bound slab extent')
            references = binding['reference_annotation_source_ids']
            if not references or not isinstance(references, list):
                raise ValueError('FFL reference requires exact source annotation IDs')
            ffl = [level for key in references for level in notes[key]['levels']
                   if level['level_kind'] == 'finished_level' and level.get('eligible_for_slab_elevation', False)]
            if len(ffl) != len(references) or any(level['value_mm'] is None for level in ffl):
                raise ValueError('Each reference must resolve to one typed, unit-known FFL token')
            reference = number(binding['reference_z_mm'], 'Finished floor model Z')
            if 'source_to_model_z_offset_mm' in binding:
                offset = number(binding['source_to_model_z_offset_mm'], 'Source datum to model datum offset')
            elif config.get('floor_datum_m') is not None:
                offset = -number(config['floor_datum_m'], 'Source floor datum in meters') * 1000
            else:
                raise ValueError('Source FFL to model Z requires an explicit datum transformation')
            if any(abs(level['value_mm']+offset-reference) > .001 for level in ffl):
                raise ValueError('FFL model Z contradicts the bound source token and datum transformation')
            row = {'id': identity, 'target_surface': target, 'reference_surface': 'finished_floor',
                   'reference_z_mm': reference, 'aff_distance_mm': value, 'value_z_mm': reference+value,
                   'applies_to_system_id': system['id'], 'functional_region_id': region['id'],
                   'footprint': copy.deepcopy(footprint), 'basis': binding['basis'], 'reason': binding['reason'],
                   'source_entity_ids': sorted({note['entity_id'], *references, *region['source_entity_ids']}),
                   'source_token': copy.deepcopy(token), 'unit_used': unit,
                   'source_to_model_z_offset_mm': offset, 'accepted_for_modeling': False,
                   'status': 'resolved_source_bound_height_candidate_not_approval'}
            if target == 'structural_bottom':
                row['bottom_z_mm'] = reference+value
            records.append({'id': identity, 'status': 'resolved', 'binding': copy.deepcopy(binding)})
            resolved.append(row)
        except (KeyError, TypeError, ValueError, IndexError, OverflowError) as error:
            code = 'invalid_structural_elevation_binding' if isinstance(binding, dict) and binding.get('token_kind') == 'elevation' else 'invalid_aff_annotation_binding'
            issues.append({'code': code, 'binding_id': identity, 'detail': str(error)})
            records.append({'id': identity, 'status': 'unresolved', 'binding': copy.deepcopy(binding)})
    # No contradictory overlapping height fields may be used as a candidate.
    for index, first in enumerate(resolved):
        for second in resolved[index+1:]:
            if (first['applies_to_system_id'] == second['applies_to_system_id'] and first['target_surface'] == second['target_surface']
                    and abs(first['value_z_mm']-second['value_z_mm']) > .001):
                a,b = first['footprint'],second['footprint']
                if Polygon(a['outer'],a.get('holes',[])).intersection(Polygon(b['outer'],b.get('holes',[]))).area > .1:
                    issues.append({'code':'conflicting_aff_functional_height_regions','binding_ids':[first['id'],second['id']]})
    return {'schema': 'dwg-annotation-binding-audit-v1', 'all_pass': not issues,
            'issues': issues, 'records': records}, [] if issues else resolved
