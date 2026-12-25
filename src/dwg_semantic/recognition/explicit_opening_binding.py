"""Recomputable native opening constructors and their common planar images.

Bindings identify inputs, never grant approval. Native support is proved before
normalization. Model material and opening air are then compared in one labelled
arrangement; neither raw material substitution nor nearest-edge matching occurs.
"""

import copy
import math
from copy import deepcopy

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from dwg_semantic.core.primitives import encode_polygon as footprint, json_sha256 as digest
from dwg_semantic.recognition.canonical_arrangement import (
    CanonicalArrangement,
    SCHEMA,
    face_covers_tile,
    finite_boundary_support,
    intersection,
    native_faces,
    on_segment,
    point,
    region_rows,
)
from dwg_semantic.recognition.plan_geometry import SourceIndex, shape_of
from dwg_semantic.recognition.source_entities import entity_key, model_entities
from dwg_semantic.recognition.source_geometry import entity_segments

BINDING_SCHEMA = 'dwg-native-opening-construction-v2'
DERIVED = ('component_height_rules', 'prepared_base_height_rules', 'prepared_categories_by_primary_layer')
SEGMENT_IDENTITY_FIELDS=('entity_id','type','source_file','source_id','source_handle','handle',
    'instance_path','layer','original_layer','effective_layer','normal','normal_world','transform','transform_world')


def decision_context(decisions):
    result = copy.deepcopy(decisions)
    for key in DERIVED: result.pop(key, None)
    for cfg in result.get('object_overrides', {}).values():
        if isinstance(cfg, dict): cfg.pop('source_footprint_override_binding', None)
    for cfg in result.get('source_network', {}).get('opening_host_alignment_overrides', {}).values():
        spec = cfg.get('native_endcap_throat') if isinstance(cfg, dict) else None
        if isinstance(spec, dict):
            for k in ('footprint', 'canonical_contract_sha256', 'source_footprint_override_binding'):
                spec.pop(k, None)
    return digest(result)


def candidate_context(candidate):
    return digest({k: candidate.get(k) for k in
                   ('id', 'source_entity_ids', 'axis_world_mm', 'leaf_span_mm', 'host_audit')})


def source_geometry(document, ids):
    by_id = {entity_key(e): e for e in model_entities(document)}
    if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or not all(k in by_id for k in ids):
        raise ValueError('Actual distinct current native geometry IDs required')
    for key in ids:
        rows={digest(e)for field in ('entities','resolved_instances')for e in document.get(field,[])if entity_key(e)==key}
        if len(rows)>1:raise ValueError('Native source parent identity has conflicting placed records')
    return by_id, digest([by_id[k] for k in sorted(ids)])


def verify(document, candidate, decisions, config):
    """Legacy explicit footprints remain strict, source-bound proposals."""
    b = config.get('source_footprint_override_binding')
    if not isinstance(b, dict) or b.get('schema') != 'dwg-source-opening-override-binding-v1':
        raise ValueError('Explicit source override binding schema required')
    if b.get('source_sha256') != document.get('intake', {}).get('source_sha256'):
        raise ValueError('Stale source binding')
    # Keep the legacy candidate digest for existing explicit job proposals.
    old_candidate = digest({k: candidate.get(k) for k in
                            ('id', 'source_entity_ids', 'clearance_footprint', 'axis_world_mm', 'host_audit')})
    if b.get('candidate_id') != candidate.get('id') or b.get('candidate_sha256') != old_candidate:
        raise ValueError('Stale explicit candidate binding')
    if b.get('decision_context_sha256') != decision_context(decisions) or b.get('footprint_sha256') != digest(config.get('footprint')):
        raise ValueError('Stale explicit footprint or decisions')
    ids = b.get('source_geometry_entity_ids'); by_id, actual = source_geometry(document, ids)
    bound = b.get('maximum_source_correction_mm')
    if b.get('source_geometry_sha256') != actual or not set(candidate.get('source_entity_ids', [])) <= set(ids):
        raise ValueError('Stale or incomplete native geometry')
    if isinstance(bound, bool) or not isinstance(bound, (int, float)) or not math.isfinite(bound) or bound <= 0:
        raise ValueError('Measured finite source correction bound required')
    if not str(b.get('reason') or '').strip() or not str(config.get('reason') or '').strip():
        raise ValueError('Source interpretation reason required')
    segments = [{'source_entity_id': k, 'start': list(s.p1), 'end': list(s.p2)}
                for k in sorted(ids) for s in entity_segments(by_id[k]) if s.length > 0]
    if not segments: raise ValueError('Actual finite native lines required')
    return {**copy.deepcopy(b), 'verified_against_current_document_and_decisions': True,
            'native_source_segments': segments}


def _recipe_selectors(recipe):
    if recipe.get('mode') in ('native_t_jamb','extended_t_jamb'):
        return [recipe['anchor_cap_source_entity_id'], recipe['opposed_face_source_entity_id'],
                *recipe['anchor_side_source_entity_ids']]
    return [*recipe['cap_source_entity_ids'], *[k for g in recipe['host_side_source_entity_ids'] for k in g]]


def _selector_parent(value):
    if isinstance(value,str)and value:return value
    if (isinstance(value,dict)and set(value)=={'source_entity_id','segment_index','vertex_count','closed','parent_identity_sha256'}
            and isinstance(value['source_entity_id'],str)and value['source_entity_id']
            and type(value['segment_index'])is int and type(value['vertex_count'])is int
            and type(value['closed'])is bool and isinstance(value['parent_identity_sha256'],str)
            and len(value['parent_identity_sha256'])==64):return value['source_entity_id']
    raise ValueError('An exact native LINE ID or complete native polyline segment selector is required')


def _recipe_ids(recipe):
    return sorted({_selector_parent(s)for s in _recipe_selectors(recipe)})


def _native_segment(index,selector):
    parent=_selector_parent(selector);entity=index.by_id.get(parent)
    if entity is None or entity.get('unsupported'):raise ValueError('Native selector parent source is missing or unsupported')
    if index.planes[parent]['nonplanar']or index.planes[parent]['plane_z_mm']is None:
        raise ValueError('Native selected segment must retain a horizontal source plane')
    routes=index.lines_by_id[parent]
    if isinstance(selector,str):
        if entity.get('type')!='LINE'or len(routes)!=1 or len(routes[0].coords)!=2:raise ValueError('Whole-source selector requires one native LINE; select the actual polyline segment explicitly')
        coords=list(routes[0].coords)
        n=0
    else:
        if selector['parent_identity_sha256']!=digest({k:entity.get(k)for k in SEGMENT_IDENTITY_FIELDS}):
            raise ValueError('Native parent instance/layer/transform identity changed; explicit segment rebinding required')
        vertices=entity.get('vertices_world',entity.get('vertices',[]))
        if entity.get('type')not in ('LWPOLYLINE','POLYLINE')or any(entity.get('bulges',[]))or any(isinstance(v,dict)and v.get('bulge',0)for v in vertices):
            raise ValueError('Only original straight native polyline segments are supported; curves are not tessellated into LINEs')
        if len(vertices)!=selector['vertex_count']or bool(entity.get('closed'))!=selector['closed']:
            raise ValueError('Native polyline vertex topology changed; explicit segment rebinding required')
        n=selector['segment_index'];count=len(vertices)if selector['closed']else len(vertices)-1
        if len(routes)==count and all(len(r.coords)==2 for r in routes):
            if any(routes[i].coords[-1]!=routes[i+1].coords[0]for i in range(len(routes)-1)):
                raise ValueError('Native polyline segment routes are not in one complete source order')
            coords=[routes[0].coords[0],*[r.coords[-1]for r in routes]]
        elif len(routes)==1:coords=list(routes[0].coords)
        else:raise ValueError('Native selector has no complete original polyline segment route')
        if n<0 or n>=count or len(coords)!=count+1:raise ValueError('Native segment index or complete parent vertex route is invalid')
    a,b=coords[n:n+2]
    if a==b:raise ValueError('Selected native segment has zero length')
    return LineString([a,b]),{'source_entity_id':parent,'selector':copy.deepcopy(selector),
        'start_world_mm':list(a),'end_world_mm':list(b),
        'parent_identity':{k:copy.deepcopy(entity.get(k))for k in SEGMENT_IDENTITY_FIELDS}}


def native_polyline_segment_selector(document,source_entity_id,segment_index):
    """Capture a zero-based native segment identity, without creating an entity."""
    by_id,_=source_geometry(document,[source_entity_id]);e=by_id[source_entity_id]
    selector={'source_entity_id':source_entity_id,'segment_index':segment_index,
              'vertex_count':len(e.get('vertices_world',e.get('vertices',[]))),'closed':bool(e.get('closed')),
              'parent_identity_sha256':digest({k:e.get(k)for k in SEGMENT_IDENTITY_FIELDS})}
    _native_segment(SourceIndex(document),selector)
    return selector


def _unresolved_material_hosts(index,candidate,recipe,hosts,cfg,decisions):
    """Prove source ownership from current material, without trusting nearby IDs."""
    if candidate.get('status')!='host_review_required' or not isinstance(decisions,dict):
        raise ValueError('Unresolved construction requires current source decisions and a complete opening candidate')
    selectors=_recipe_selectors(recipe);parents=_recipe_ids(recipe)
    contexts={(index.by_id[k].get('source_file')or index.by_id[k].get('source_id'),
               str(index.by_id[k].get('instance_path')or''))for k in parents if k in index.by_id}
    if len(contexts)!=1:raise ValueError('Unresolved constructor sources must share one actual file and placed instance')
    source,instance=next(iter(contexts))
    for key in candidate.get('source_entity_ids',[]):
        e=index.by_id.get(key,{})
        path=str(e.get('instance_path')or'')
        if ((e.get('source_file')or e.get('source_id'))!=source
                or instance and path!=instance and not path.startswith(instance+'/')):
            raise ValueError('Opening and proposed host sources have incompatible file/instance scope')
    choices=decisions.get('object_overrides',{});owners={};contributions=[]
    roles=set(cfg['wall_layers']+cfg['column_layers'])
    for selector in selectors:
        key=_selector_parent(selector);line,_=_native_segment(index,selector)
        if index.layers[key]not in roles or choices.get(key,{}).get('category')in ('reference','exclude'):
            raise ValueError('Unresolved constructor source has no current physical wall/column role')
        matches=[]
        for host in hosts:
            if key not in host['source_entity_ids'] or key in host.get('reference_source_entity_ids',[]):continue
            choice=choices.get(host['id'],{})
            if choice.get('category',host['category'])not in ('architectural_wall','structural_wall','column'):continue
            if any(choice.get(k)is not None for k in ('footprint','source_construction','endpoint_evidence')):
                raise ValueError('Unresolved host has another adopted constructor; complete current material replay required')
            length=line.intersection(shape_of(host).boundary.buffer(index.precision*math.sqrt(2))).length
            if length>index.precision:matches.append((host,length))
        if len(matches)!=1:raise ValueError('Native selector must contribute a positive finite boundary to exactly one current material host')
        host,length=matches[0];owners[key]=host
        contributions.append({'selector':copy.deepcopy(selector),'host_id':host['id'],
            'current_boundary_contribution_mm':length,'native_segment_length_mm':line.length})
    if len({h['id']for h in owners.values()})!=2:
        raise ValueError('Exactly two distinct current material hosts are required')
    if recipe.get('mode')in ('native_t_jamb','extended_t_jamb'):
        anchor=[owners[_selector_parent(s)]['id']for s in [recipe['anchor_cap_source_entity_id'],*recipe['anchor_side_source_entity_ids']]]
        if len(set(anchor))!=1 or owners[_selector_parent(recipe['opposed_face_source_entity_id'])]['id']==anchor[0]:
            raise ValueError('Complete anchor cap/sides and the opposed face require distinct proven owners')
    else:
        if len({owners[_selector_parent(s)]['id']for s in recipe['cap_source_entity_ids']})!=2:
            raise ValueError('Two native caps require distinct current material hosts')
    actual={h['id']:h for h in owners.values()}
    return {'host_ids':sorted(actual),'source_entity_ids':sorted({k for h in actual.values()for k in h['source_entity_ids']}),
        'current_material_sha256':digest([actual[k]for k in sorted(actual)]),
        'source_boundary_contributions':contributions,
        'basis':'current_material_source_membership_and_positive_finite_boundary_not_nearby_host_ids'}


def _wall_opening_extent(index,candidate,recipe,polygon,axis,cfg):
    """An exact job interpretation of material caps versus reference inner frames."""
    spec=recipe.get('wall_opening_extent')
    fields={'schema','candidate_id','material_source_entity_ids','inner_frame_source_entity_ids',
        'inner_frame_span_mm','interpretation','intent_reference','reason'}
    if (not isinstance(spec,dict)or set(spec)!=fields or spec.get('schema')!='dwg-material-cap-opening-extent-v1'
            or spec.get('candidate_id')!=candidate['id']
            or spec.get('interpretation')!='material_caps_define_wall_opening_inner_frames_are_reference'
            or any(not isinstance(spec.get(k),str)or not spec[k].strip()for k in ('intent_reference','reason'))):
        raise ValueError('Exact source/candidate material-cap opening intent and reference required')
    ids=spec['material_source_entity_ids'];frames=spec['inner_frame_source_entity_ids'];span=spec['inner_frame_span_mm']
    if (recipe.get('mode')!='native_t_jamb' or not isinstance(ids,list)or len(ids)!=len(set(ids))or set(ids)!=set(_recipe_ids(recipe))
            or not isinstance(frames,list)or len(frames)!=2 or len(set(frames))!=2 or not all(isinstance(k,str)and k in index.by_id for k in frames)
            or isinstance(span,bool)or not isinstance(span,(int,float))or not math.isfinite(span)or span<=0):
        raise ValueError('Material-cap extent requires exact constructor parents and two native reference inner frames')
    from dwg_semantic.recognition.opening_recognition import _local
    bound=index.precision*math.sqrt(2);reference_rows=[];frame_lines=[]
    context={(index.by_id[k].get('source_file')or index.by_id[k].get('source_id'),str(index.by_id[k].get('instance_path')or''))for k in ids}
    if len(context)!=1:raise ValueError('Material-cap extent has inconsistent native constructor context')
    for key in frames:
        e=index.by_id[key];routes=index.lines_by_id[key]
        if (e.get('type')not in ('LWPOLYLINE','POLYLINE')or e.get('closed')or any(e.get('bulges',[]))
                or any(v.get('bulge',0)for v in e.get('vertices_world',e.get('vertices',[]))if isinstance(v,dict))
                or len(routes)!=3 or any(len(r.coords)!=2 for r in routes)
                or any(routes[n].coords[-1]!=routes[n+1].coords[0]for n in (0,1))
                or index.planes[key]['nonplanar']or index.planes[key]['plane_z_mm']!=index.planes[ids[0]]['plane_z_mm']
                or (e.get('source_file')or e.get('source_id'),str(e.get('instance_path')or''))not in context):
            raise ValueError('Complete straight original same-context U inner frames required; no generated frame geometry')
        local=_local(routes[1],axis);ends=[p[0]for p in local.coords]
        if max(ends)-min(ends)>bound or not polygon.buffer(bound).covers(unary_union(routes)):
            raise ValueError('Reference inner-frame cap is not transverse and contained in the actual material-cap envelope')
        reference_rows.append({'source_entity_id':key,'inner_cap_world_mm':list(map(list,routes[1].coords)),
            'inner_cap_station_mm':sum(ends)/2,'role':'2d_reference_position_only_not_material'})
        frame_lines.extend(routes)
    reference_rows.sort(key=lambda r:r['inner_cap_station_mm']);stations=[r['inner_cap_station_mm']for r in reference_rows]
    length=math.dist(*axis)
    if (abs(stations[0])>bound or abs(stations[1]-length)>bound or abs(stations[1]-stations[0]-span)>bound
            or abs(candidate['leaf_span_mm']-span)>bound):
        raise ValueError('Current complete source axis and native inner frames do not match this bound inner-frame intent')
    corners=[_local(Point(p),axis).x for p in polygon.exterior.coords[:-1]]
    offsets=[min(abs(s-stations[0]),abs(s-stations[1]))for s in corners]
    if max(offsets)>cfg['frame_recess_mm']or min(corners)>stations[0]+bound or max(corners)<stations[1]-bound:
        raise ValueError('Material-cap envelope does not contain the bound inner frames within supported source recess')
    return {**copy.deepcopy(spec),'reference_frames':reference_rows,'measured_inner_frame_span_mm':stations[1]-stations[0],
        'source_axis_length_mm':length,'material_cap_axis_stations_mm':corners,'measured_cap_to_inner_frame_offsets_mm':offsets,
        'position_image_bound_mm':bound,'source_coordinates_modified':False,'material_from_reference_frames':False}


def native_evidence(index, candidate, recipe, hosts, cfg, *, decisions=None):
    """Finite native supports and unique local material, without grid predicates."""
    from dwg_semantic.recognition.opening_recognition import _local
    ids = _recipe_ids(recipe)
    original_recipe=copy.deepcopy(recipe)
    selected=_recipe_selectors(recipe)
    keys=[s if isinstance(s,str)else('segment',digest(s))for s in selected]
    allowed = set(candidate.get('host_audit', {}).get('host_source_entity_ids', []))
    unresolved_hosts=None
    if not allowed and candidate.get('status')=='host_review_required':
        unresolved_hosts=_unresolved_material_hosts(index,candidate,recipe,hosts,cfg,decisions)
        allowed=set(unresolved_hosts['source_entity_ids'])
    extended=recipe.get('mode')=='extended_t_jamb'
    extra={_selector_parent(recipe['anchor_cap_source_entity_id'])}if extended else set()
    if len(set(keys))!=len(keys)or any((k not in allowed and k not in extra)or k not in index.by_id for k in ids):
        raise ValueError('Native constructor IDs must be distinct current host sources')
    roles = set(cfg['wall_layers']+cfg['column_layers'])
    if any(index.layers[k] not in roles or index.planes[k]['nonplanar']for k in ids):
        raise ValueError('Finite straight native host role and horizontal plane required')
    if len({round(index.planes[k]['plane_z_mm'], 6) for k in ids}) != 1:
        raise ValueError('Native construction planes differ')
    segments={};segment_proofs=[]
    for key,selector in zip(keys,selected):
        segment,proof=_native_segment(index,selector);segments[key]=segment;segment_proofs.append(proof)
    if extended and any(not isinstance(s,str)for s in selected):
        raise ValueError('Bounded end extension still requires complete native LINE inputs')
    keyed=lambda s:s if isinstance(s,str)else('segment',digest(s))
    recipe=copy.deepcopy(recipe)
    if recipe.get('mode')in ('native_t_jamb','extended_t_jamb'):
        for field in ('anchor_cap_source_entity_id','opposed_face_source_entity_id'):recipe[field]=keyed(recipe[field])
        recipe['anchor_side_source_entity_ids']=[keyed(s)for s in recipe['anchor_side_source_entity_ids']]
    else:
        recipe['cap_source_entity_ids']=[keyed(s)for s in recipe['cap_source_entity_ids']]
        recipe['host_side_source_entity_ids']=[[keyed(s)for s in group]for group in recipe['host_side_source_entity_ids']]
    lines = {k:tuple(map(point,v.coords))for k,v in segments.items()}
    limit = cfg['opening_host_alignment_overrides'][candidate['id']]['tolerance_mm']
    if limit > cfg['frame_recess_mm']:
        raise ValueError('Declared local ownership exceeds supported frame recess')
    axis = candidate.get('axis_world_mm')
    if not axis or candidate.get('leaf_span_mm', 0) < cfg['minimum_opening_span_mm'] or (candidate.get('status') != 'plan_geometry_resolved'and unresolved_hosts is None):
        raise ValueError('Complete resolved source door span required')
    support_faces = [];native_tile=None;material_constructions=[];material_replacements=[];interval=None;tile_support_edges=[];opposed_constructor=None
    if recipe.get('mode') in ('native_t_jamb','extended_t_jamb'):
        cap, face = recipe['anchor_cap_source_entity_id'], recipe['opposed_face_source_entity_id']
        sides = recipe['anchor_side_source_entity_ids']
        if len(sides) != 2: raise ValueError('Two native anchor sides required')
        # An entire opposing cap and a longer wall face are different source
        # constructors. For a full cap use its ACTUAL finite endpoints; do not
        # first intersect a near-collinear carrier beyond a finite endpoint.
        opposed_points={}
        budget=index.precision*math.sqrt(2)
        if abs(segments[face].length-segments[cap].length)<=budget*2:
            assignments=[]
            for k in sides:
                a,b=lines[k];dx,dy=b[0]-a[0],b[1]-a[1];length=math.hypot(float(dx),float(dy))
                matches=[(n,p,float(abs(dx*(p[1]-a[1])-dy*(p[0]-a[0])))/length)
                         for n,p in enumerate(lines[face])
                         if float(abs(dx*(p[1]-a[1])-dy*(p[0]-a[0])))/length<=budget]
                if len(matches)!=1:break
                assignments.append(matches[0])
            if len(assignments)==2 and len({r[0]for r in assignments})==2:
                opposed_points={k:r[1]for k,r in zip(sides,assignments)}
                opposed_constructor={'kind':'complete_finite_source_cap_endpoints','source_entity_id':_selector_parent(original_recipe['opposed_face_source_entity_id']),
                    'endpoint_parameters':[r[0]for r in assignments],
                    'measured_carrier_deviation_mm':[r[2]for r in assignments],
                    'declared_grid_image_bound_mm':budget,'source_coordinates_modified':False}
        if extended:
            bound=recipe['maximum_extension_mm']
            if isinstance(bound,bool)or not isinstance(bound,(int,float))or not math.isfinite(bound)or not 0<bound<=cfg['frame_recess_mm']:
                raise ValueError('Bounded source-end construction exceeds supported finite scope')
            replacement,construction=bounded_endcap(index,candidate,hosts,cap,sides,bound)
            material_replacements.append(replacement);material_constructions.append(construction)
        corners, away_points, cap_parameters, support_starts = [], [], [], []
        extension_lines=[]
        for k in sides:
            if extended:
                choices=[(n,p)for n,p in enumerate(lines[cap])if segments[k].distance(Point(float(p[0]),float(p[1])))<=bound]
                if len(choices)!=1:raise ValueError('Source cap endpoint has no unique finite side-end construction')
                cap_parameter,near=choices[0]
            else:near, cap_parameter, _ = intersection(*lines[cap], *lines[k])
            support_start=near if on_segment(near,*lines[k])else min(lines[k],key=lambda p:math.dist(p,near))
            if extended and not on_segment(near,*lines[k]):
                extension_lines.append({'source_entity_id':k,'coordinates':[[str(v)for v in support_start],[str(v)for v in near]]})
            cap_parameters.append(cap_parameter)
            if k in opposed_points:far=opposed_points[k]
            else:far, _, _ = intersection(*lines[face], *lines[k], extend_second=True)
            direction=[float(b-a)for a,b in zip(*lines[k])]
            axis_direction=[b-a for a,b in zip(*axis)]
            sine=abs(direction[0]*axis_direction[1]-direction[1]*axis_direction[0])/(math.hypot(*direction)*math.hypot(*axis_direction))
            if sine>math.sin(math.radians(cfg['maximum_axis_alignment_degrees'])):
                raise ValueError('Native anchor side is not aligned to complete source door direction')
            # A finite material witness extends from the cap toward the actual
            # far side endpoint. Its support is a source interval constructor.
            away = max(lines[k], key=lambda p: math.dist(p, near))
            if near == away: raise ValueError('No finite anchor material interval')
            corners.append((near, far)); away_points.append(away);support_starts.append(support_start)
        if set(cap_parameters)!={0,1}:
            raise ValueError('Anchor side intersections must prove the entire finite native cap')
        # Both finite sides support the SAME depth behind the cap. Independent
        # midpoints can span a distant concavity when side lengths differ.
        # All parameters are exact and remain within each original segment;
        # native face/inner-void checks below still have to prove this tile.
        dimension=max(range(2),key=lambda j:abs(axis[1][j]-axis[0][j]))
        deltas=[away[dimension]-start[dimension]for start,away in zip(support_starts,away_points)]
        if not all(deltas)or deltas[0]*deltas[1]<=0:
            raise ValueError('Native anchor sides have no common signed material interval')
        depth=min(map(abs,deltas))/2
        parameters=[depth/abs(delta)for delta in deltas]
        behind=[tuple(a+(b-a)*t for a,b in zip(start,away))
                for start,away,t in zip(support_starts,away_points,parameters)]
        interval={'axis_dimension':dimension,'signed_source_depths':[str(d)for d in deltas],
                  'common_depth':str(depth),'side_parameters':[str(t)for t in parameters]}
        raw = [corners[0][0], corners[0][1], corners[1][1], corners[1][0]]
        tile=[corners[0][0],corners[1][0]]
        for p in [support_starts[1],behind[1]]:
            if p!=tile[-1]:tile.append(p)
        back_edge=len(tile)-1
        for p in [behind[0],support_starts[0]]:
            if p!=tile[-1]and p!=tile[0]:tile.append(p)
        tile_support_edges=[i for i in range(len(tile))if i!=back_edge]
        supports=[(tile[i],tile[(i+1)%len(tile)])for i in tile_support_edges]
        native_ids = [k for k in allowed if k in index.by_id and index.layers[k] in roles]
        constructed_routes=[]
        if extended:
            native_ids=sorted(set(native_ids)|set(ids))
            for n,row in enumerate(extension_lines):
                constructed_routes.append({'id':'constructed-end-support:'+str(n),'coordinates':row['coordinates']})
            cutback=[[str(v)for v in p]for p in(behind[0],behind[1])]
            constructed_routes.append({'id':'finite-material-interval-cutback','coordinates':cutback})
            material_constructions[0]['finite_side_extensions']=extension_lines
            material_constructions[0]['finite_interval_cutback']={'coordinates':cutback,
                'role':'internal_proof_limit_not_physical_model_boundary',
                'basis':'common_finite_parameters_on_two_observed_source_sides'}
        local_faces = [(p, rings) for p, rings in native_faces(index, native_ids,constructed_routes=constructed_routes)
                       if face_covers_tile(rings, tile)
                       and all(finite_boundary_support(rings, a, b) for a, b in supports)
                       and p.buffer(-cfg['maximum_material_inradius_mm']).is_empty
                       and 2*p.area/p.length <= cfg['maximum_material_hydraulic_width_mm']]
        if len(local_faces) != 1:
            raise ValueError('Exactly one source material face with full finite cap/side support required')
        support_faces = [local_faces[0][0]]
        native_tile=Polygon([(float(x),float(y))for x,y in tile])
    elif recipe.get('mode') is None:
        caps, sides = recipe['cap_source_entity_ids'], recipe['host_side_source_entity_ids']
        if len(caps) != 2 or len(sides) != 2 or any(not g for g in sides):
            raise ValueError('Two finite caps and two native side groups required')
        corners = []
        for cap in caps:
            pair = []
            for group in sides:
                p, _, _ = intersection(*lines[cap], *lines[group[0]], extend_second=True)
                if not any(on_segment(p, *lines[k]) for k in group):
                    raise ValueError('Cap intersection lacks finite native side support')
                a, b = lines[group[0]]
                from dwg_semantic.recognition.canonical_arrangement import cross, sub
                if any(cross(sub(q, a), sub(b, a)) for k in group for q in lines[k]):
                    raise ValueError('Native side group is not collinear')
                pair.append(p)
            corners.append(pair)
        raw = [corners[0][0], corners[1][0], corners[1][1], corners[0][1]]
    else:
        raise ValueError('Unknown native opening constructor')
    polygon = Polygon([(float(x), float(y)) for x, y in raw])
    if not polygon.is_valid or polygon.area <= 0:
        raise ValueError('Native constructor does not form one finite quadrilateral')
    local = _local(polygon, axis)
    length = math.dist(*axis)
    stations = [_local(Point(float(x), float(y)), axis).x for x, y in raw]
    extent=_wall_opening_extent(index,candidate,original_recipe,polygon,axis,cfg)if 'wall_opening_extent'in original_recipe else None
    if extent is None and any(min(abs(s), abs(s-length)) > limit for s in stations):
        raise ValueError('Native throat exceeds complete source door span/local ownership')
    lo, hi = candidate['host_audit'].get('wall_normal_interval_mm', (None, None))
    if lo is None and unresolved_hosts is not None:
        lo,hi=local.bounds[1],local.bounds[3]
    if lo is None or (recipe.get('mode')is None and max(abs(local.bounds[1]-lo), abs(local.bounds[3]-hi)) > index.precision*math.sqrt(2)):
        raise ValueError('Native throat does not span the complete measured host band')
    return {'polygon': polygon, 'support_faces': support_faces,'native_tile':native_tile,
            'material_constructions':material_constructions,'material_replacements':material_replacements,
            'finite_material_interval':interval,
            'native_tile_support_edges':tile_support_edges,
            'opposed_source_constructor':opposed_constructor,
            'source_entity_ids': ids, 'exact_corners': [[str(x), str(y)] for x, y in raw],
            'native_segment_selectors':segment_proofs,
            'host_source_entity_ids':sorted(allowed),'unresolved_material_host_construction':unresolved_hosts,
            'wall_opening_extent':extent,
            'recipe': {k: copy.deepcopy(v) for k, v in original_recipe.items() if k not in
                       ('footprint', 'canonical_contract_sha256', 'source_footprint_override_binding')},
            'basis': ('finite_native_and_bounded_source_end_constructors_shared_cells'if extended else
                      'finite_native_constructors_and_shared_labelled_material_air_cells')}


def common_network(index, hosts, candidates, recipes, decisions,all_openings=None,*,material_decisions=None):
    """Construct every host and throat in one verified arrangement."""
    rows, regions = [], {}
    cfg=decisions['source_network']
    layers=set().union(*(set(v)for k,v in cfg.items()if k.endswith('_layers')))
    domain_ids={k for k in index.by_id if index.layers[k]in layers and index.lines_by_id[k]}
    for k in sorted(domain_ids):
        for i, line in enumerate(index.lines_by_id[k]):
            rows.append({'id': f'native:{k}:{i}', 'role': 'native_source_line',
                         'source_entity_ids': [k], 'coordinates': list(map(list, line.coords))})
    evidence = {}
    for identity, recipe in sorted(recipes.items()):
        ev = native_evidence(index, candidates[identity], recipe, hosts, cfg,decisions=material_decisions or decisions)
        evidence[identity] = ev
        regions['air:'+identity] = ev['polygon']
        rows += region_rows('air:'+identity, ev['polygon'], role='verified_native_air_constructor',
                            source_ids=ev['source_entity_ids'], constructor={'recipe':ev['recipe'],
                                'opposed_source_constructor':ev['opposed_source_constructor']})
        for n, p in enumerate(ev['support_faces']):
            key = f'native-face:{identity}:{n}'
            regions[key] = p
            rows += region_rows(key, p, role='verified_source_constructed_material_face'if ev['material_constructions']else'verified_native_material_face',
                                source_ids=ev['host_source_entity_ids'],
                                constructor={'native_face_wkb': p.wkb_hex})
        if ev['native_tile']is not None:
            key='native-tile:'+identity;regions[key]=ev['native_tile']
            rows+=region_rows(key,ev['native_tile'],role='finite_native_material_witness',
                source_ids=ev['source_entity_ids'],constructor={'finite_cap_and_side_interval_recipe':ev['recipe'],
                    'exact_parameters':ev['finite_material_interval'],'bounded_material_constructions':ev['material_constructions']})
    # Preserve every producer's boundaries and each coordinated addition as
    # separate labels before constructing the single shared arrangement.
    original_hosts=hosts
    updates={}
    for identity,ev in evidence.items():
        for replacement,construction in zip(ev['material_replacements'],ev['material_constructions']):
            key='source-end:'+identity+':'+replacement['id']
            addition=shape_of(construction['raw_extension_footprint']);regions[key]=addition
            rows+=region_rows(key,addition,role='bounded_source_material_end_extension',
                source_ids=replacement['source_entity_ids'],constructor=construction)
            updates.setdefault(replacement['id'],[]).append(replacement)
    hosts=[]
    for original in original_hosts:
        copies=updates.get(original['id'],[])
        if not copies:hosts.append(original);continue
        material=unary_union([shape_of(original),*[shape_of(c)for c in copies]])
        if material.geom_type!='Polygon'or material.interiors:
            raise ValueError('Joint source-end constructions change host topology')
        hosts.append({**copy.deepcopy(original),'footprint':footprint(material),
            'area_mm2':material.area,'source_entity_ids':sorted(set(original['source_entity_ids']).union(
                *(set(c['source_entity_ids'])for c in copies)))})
    guards=[]
    for opening in all_openings or[]:
        if opening['id']in recipes or not opening.get('clearance_footprint'):continue
        key='other-opening:'+opening['id'];p=shape_of(opening['clearance_footprint']);regions[key]=p;guards.append(key)
        rows+=region_rows(key,p,role='current_source_opening_guard',source_ids=opening['source_entity_ids'],
                          constructor={'candidate_sha256':candidate_context(opening)})
    for h in hosts:
        key = 'host:'+h['id']; regions[key] = shape_of(h)
        rows += region_rows(key, regions[key], role='current_source_producer_material',
                            source_ids=h['source_entity_ids'], constructor={'current_host_sha256': digest(h)})
    # Preserve every native inner loop in the declared wall/column source
    # network, including loops away from this particular anchor. A canonical
    # material candidate cannot erase a small void before local proof begins.
    void_labels=[]
    material_ids={k for k in domain_ids if index.layers[k]in set(cfg['wall_layers']+cfg['column_layers'])}
    for face,rings in native_faces(index,material_ids):
        for ring in face.interiors:
            hole=Polygon(ring);key='native-void:'+digest(hole.normalize().wkb_hex)
            if key in regions:continue
            refs=index.refs(hole.boundary,material_ids)
            # Native SOLID HATCH evidence is already an explicit material
            # constructor; ambiguous/mismatched fills cannot waive a void.
            filled=[]
            from dwg_semantic.recognition.plan_geometry import hatch_profiles
            for source in material_ids:
                e=index.by_id[source]
                if e.get('type')!='HATCH'or not e.get('solid_fill'):continue
                profiles,errors=hatch_profiles(e,index.precision)
                if not errors and any(shape_of(p).equals(hole)for p in profiles):filled.append(source)
            if filled:continue
            regions[key]=hole;void_labels.append(key)
            rows+=region_rows(key,hole,role='native_inner_void',source_ids=refs,
                              constructor={'native_ring_sha256':digest(hole.wkb_hex)})
    arrangement = CanonicalArrangement(rows, index.precision, context={
        'current_source_geometry_sha256': digest(index.by_id),
        'decision_context_sha256': decision_context(decisions)})
    images = {k: arrangement.region(k, p) for k, p in regions.items()}
    from dwg_semantic.core.primitives import polygon_parts as parts
    audits=[{'id':k,'raw_producer_or_native_footprint':footprint(p),
             'canonical_footprint':footprint(images[k]),'raw_parts':len(parts(p)),
             'canonical_parts':len(parts(images[k])),'raw_holes':len(p.interiors),
             'canonical_holes':len(images[k].interiors),
             'measured_boundary_Hausdorff_mm':p.boundary.hausdorff_distance(images[k].boundary),
             'measured_material_symmetric_difference_mm2':p.symmetric_difference(images[k]).area}
            for k,p in sorted(regions.items())]
    arrangement.receipt['region_audits']=audits
    arrangement.receipt['arrangement_sha256']=digest({k:v for k,v in arrangement.receipt.items()if k!='arrangement_sha256'})
    material = unary_union([images['host:'+h['id']] for h in hosts])
    material_cells = set(arrangement.cell_ids(material))
    for identity,ev in evidence.items():
        for replacement in ev['material_replacements']:
            added_cells=set(arrangement.cell_ids(images['source-end:'+identity+':'+replacement['id']]))
            if any(added_cells.intersection(arrangement.cell_ids(images[k]))for k in guards):
                raise ValueError('Coordinated material end intrudes into another source opening')
    if any(material_cells.intersection(arrangement.cell_ids(images[k]))for k in void_labels):
        raise ValueError('Current common material fills an actual native inner void')
    from dwg_semantic.recognition.canonical_arrangement import lattice_shape
    grid_material=lattice_shape(material,index.precision,arrangement.origin)
    actual_hosts = [{**copy.deepcopy(h), 'footprint': footprint(images['host:'+h['id']]),
                     'area_mm2':images['host:'+h['id']].area,
                     'canonical_arrangement_sha256': arrangement.receipt['arrangement_sha256'],
                     'source_planar_contract':{'schema':SCHEMA,
                         'arrangement_sha256':arrangement.receipt['arrangement_sha256'],
                         'precision_mm':index.precision,'source_entity_ids':sorted(domain_ids),
                         'source_geometry_sha256':digest({k:index.by_id[k]for k in sorted(domain_ids)}),
                         'host_id':h['id']}}
                    for h in hosts]
    proofs = {}
    for identity, ev in evidence.items():
        air = images['air:'+identity]
        air_cells = arrangement.cell_ids(air)
        if not air_cells or material_cells.intersection(air_cells):
            raise ValueError('Current material occupies common-arrangement doorway air')
        if ev['native_tile']is not None:
            tile=images['native-tile:'+identity]
            if not set(arrangement.cell_ids(tile))<=material_cells:
                raise ValueError('Finite native material witness is absent from current common material')
            for edge in ev['native_tile_support_edges']:
                chain=arrangement.line(f'native-tile:{identity}:ring:0:edge:{edge}')
                if not grid_material.boundary.covers(lattice_shape(chain,index.precision,arrangement.origin)):
                    raise ValueError('Native cap or finite side is internal to a thicker/intervening material band')
        for n, native in enumerate(ev['support_faces']):
            image = images[f'native-face:{identity}:{n}']
            if not set(arrangement.cell_ids(image)) <= material_cells:
                raise ValueError('Native anchor material image lacks current producer material')
            for hole in image.interiors:
                if material_cells.intersection(arrangement.cell_ids(Polygon(hole))):
                    raise ValueError('Current producer material fills a real native inner void')
        proofs[identity] = {'footprint': footprint(air), 'proof': {
            'schema': BINDING_SCHEMA, 'basis': ev['basis'], 'human_confirmation': False,
            'canonical_arrangement_sha256': arrangement.receipt['arrangement_sha256'],
            'air_cell_ids': air_cells, 'material_cell_ids': sorted(material_cells),
            'native_source_entity_ids': ev['source_entity_ids'], 'native_exact_corners': ev['exact_corners']}}
        proofs[identity]['proof'].update(finite_material_interval=ev['finite_material_interval'],native_segment_selectors=ev['native_segment_selectors'],
            unresolved_material_host_construction=ev['unresolved_material_host_construction'],
            wall_opening_extent=ev['wall_opening_extent'],
            source_material_constructions=ev['material_constructions'],
            opposed_source_constructor=ev['opposed_source_constructor'])
        # These cap chains are produced by the same arrangement as the air
        # cells. They are not perpendicular rectangles refit to an averaged
        # wall band, and their coordinates are never independently rounded.
        cap_edges=(3,1)
        caps=[list(map(list,arrangement.line(f'air:{identity}:ring:0:edge:{i}').coords))for i in cap_edges]
        proofs[identity]['proof'].update(canonical_footprint_sha256=digest(footprint(air)),
            canonical_footprint_geometry_sha256=digest(footprint(air.normalize())),
            precision_mm=index.precision,grid_origin_world_mm=arrangement.receipt['grid_origin_world_mm'],
            canonical_cap_chains=caps,
            current_material_footprints=[footprint(images['host:'+h['id']])for h in hosts])
    return actual_hosts, proofs, arrangement


def _clean_recipes(cfg):
    return {k: row['native_endcap_throat'] for k, row in cfg['opening_host_alignment_overrides'].items()
            if row.get('native_endcap_throat') is not None}


def verify_common_network(document, index, hosts, candidates, decisions,all_openings=None):
    recipes = {k:v for k,v in _clean_recipes(decisions['source_network']).items() if k in candidates}
    actual_hosts, proofs, arrangement = common_network(index, hosts, candidates, recipes, decisions,all_openings)
    context = decision_context(decisions)
    for identity, spec in recipes.items():
        b = spec.get('source_footprint_override_binding')
        if not isinstance(b, dict) or b.get('schema') != BINDING_SCHEMA:
            raise ValueError('Native construction v2 binding required; legacy proposals must be regenerated')
        ids = b.get('source_geometry_entity_ids'); _, sha = source_geometry(document, ids)
        if (b.get('source_sha256') != document['intake']['source_sha256'] or
            b.get('source_geometry_sha256') != sha or
            b.get('decision_context_sha256') != context or
            b.get('candidate_sha256') != candidate_context(candidates[identity]) or
            digest(spec.get('footprint')) != digest(proofs[identity]['footprint']) or
            spec.get('canonical_contract_sha256') != proofs[identity]['proof']['canonical_arrangement_sha256']):
            raise ValueError('Stale or forged native source/candidate/decision/common-arrangement binding')
    return actual_hosts, proofs, arrangement


def bounded_endcap(index,candidate,hosts,cap_id,side_ids,maximum_extension_mm):
    if isinstance(maximum_extension_mm,bool)or not isinstance(maximum_extension_mm,(int,float))or not math.isfinite(maximum_extension_mm)or maximum_extension_mm<=0:
        raise ValueError('Finite positive source-end extension bound required')
    selected=[h for h in hosts if h['id']in candidate['host_audit'].get('host_ids',[])]
    cap=index.lines_by_id[cap_id][0];sides=[index.lines_by_id[k][0]for k in side_ids]
    grid_bound=index.precision*math.sqrt(2)
    choices=[]
    for original in selected:
        if not set(side_ids)<=set(original['source_entity_ids']):continue
        shape=shape_of(original)
        if shape.geom_type!='Polygon'or shape.interiors or len(shape.exterior.coords)!=5:continue
        coords=list(shape.exterior.coords);edges=[LineString([a,b])for a,b in zip(coords,coords[1:])]
        width=min(e.length for e in edges)
        for edge in edges:
            if edge.length>width+grid_bound or abs(edge.length-cap.length)>grid_bound*2:continue
            a,b=map(tuple,edge.coords);c,d=map(tuple,cap.coords)
            if math.dist(a,c)+math.dist(b,d)>math.dist(a,d)+math.dist(b,c):c,d=d,c
            if max(math.dist(a,c),math.dist(b,d))>maximum_extension_mm+grid_bound:continue
            if shape.covers(cap.centroid):continue
            # The complete current quadrilateral must be the declared grid
            # image of these two FINITE source sides. No MRR area epsilon,
            # nearest unrelated wall or unbounded carrier is substituted.
            assignments=[]
            for i,line in enumerate(sides):
                matched=[v for v in coords[:-1]if line.distance(Point(v))<=grid_bound]
                if len(matched)!=2:break
                assignments.append(matched)
            if len(assignments)!=2 or set(assignments[0])&set(assignments[1]):continue
            if {a,b}not in ({assignments[0][0],assignments[1][0]},
                           {assignments[0][0],assignments[1][1]},
                           {assignments[0][1],assignments[1][0]},
                           {assignments[0][1],assignments[1][1]}):continue
            carriers=True
            for old,new in((a,c),(b,d)):
                j=next(j for j,vertices in enumerate(assignments)if old in vertices)
                start,end=map(tuple,sides[j].coords)
                cross=(end[0]-start[0])*(new[1]-start[1])-(end[1]-start[1])*(new[0]-start[0])
                if abs(cross)/sides[j].length>grid_bound:carriers=False;break
            if not carriers:continue
            native_gap=max(min(line.distance(Point(v))for line in sides)for v in(c,d))
            if native_gap>maximum_extension_mm:continue
            bridge=Polygon([a,b,d,c])
            if bridge.is_valid and bridge.area>0:choices.append((original,shape,bridge,a,b,c,d,native_gap))
    if len(choices)!=1:raise ValueError('Source cap has no unique finite source-side material-end construction')
    original,shape,bridge,a,b,c,d,native_gap=choices[0]
    # A missing remote closing edge must not erase a closed inner contour.
    # Inspect uncropped native leaves intersecting this source-supported body;
    # an unresolved inner loop blocks, even if the old paired producer filled it.
    relevant={index.line_ids[int(i)]for i in index.tree.query(shape.envelope)}
    relevant={k for k in relevant if index.layers[k]in set(original['source_layers'])}
    hatch_sources=[k for k in relevant if index.by_id[k].get('type')=='HATCH'and index.by_id[k].get('solid_fill')]
    native_fills=[p for k in hatch_sources for p,_ in native_faces(index,[k])]
    for inner,_ in native_faces(index,relevant):
        if shape.covers(inner)and inner.boundary.distance(shape.boundary)>grid_bound:
            if not any(fill.equals(inner)for fill in native_fills):
                raise ValueError('Native closed inner contour conflicts with the finite paired-side material proof')
    replacement=shape.union(bridge)
    if replacement.geom_type!='Polygon'or not replacement.is_valid or replacement.interiors:
        raise ValueError('Bounded material end cannot alter topology or a native inner void')
    addition=replacement.difference(shape)
    if addition.is_empty or addition.geom_type!='Polygon':raise ValueError('Bounded material-end construction has no single positive source-supported extension')
    row=deepcopy(original)
    row.update(footprint=footprint(replacement),area_mm2=replacement.area,
               source_entity_ids=sorted(set(original['source_entity_ids'])|{cap_id}),
               source_layers=sorted(set(original['source_layers'])|{index.layers[cap_id]}))
    constructor={'kind':'finite_source_endcap_extension','cap_source_entity_id':cap_id,
        'original_current_host_sha256':digest(original),
        'maximum_extension_mm':maximum_extension_mm,'finite_old_edge':[list(a),list(b)],
        'finite_native_cap':[list(c),list(d)],'raw_extension_footprint':footprint(addition),
        'raw_material_footprint':footprint(replacement),'finite_side_source_entity_ids':side_ids,
        'measured_finite_source_gap_mm':native_gap,'declared_grid_image_bound_mm':grid_bound,
        'quantization':'deferred_to_common_arrangement','source_coordinates_modified':False}
    return row,constructor
