"""Opt-in reconstruction of coupled, coplanar source wall/opening networks.

All dimensions, repairs and layer selections are source-bound job decisions.
This module prepares geometry; ordinary review, approval and native QA remain
mandatory. It contains no drawing handles, coordinates or expected case counts.
"""

import math
from collections import defaultdict
from copy import deepcopy

from shapely import set_precision
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import (
    encode_polygon as footprint,
    json_sha256 as digest,
    polygon_parts as parts,
)
from dwg_semantic.recognition.canonical_arrangement import SCHEMA, lattice_shape
from dwg_semantic.recognition.opening_recognition import (
    _axis_clusters,
    _source_assemblies,
    _world,
    frame_axes,
    host_footprint,
)
from dwg_semantic.recognition.plan_geometry import (
    collinear_gap_repairs,
    node_linework,
    shape_of,
    stable_id,
)


def _refs(index, shape, allowed):
    return index.refs(shape.boundary, allowed)


def _row(index, shape, refs, category, prefix, **extra):
    refs=sorted(set(refs));layers=sorted({index.layers[k]for k in refs})
    return {'id':stable_id(prefix,refs,shape),'category':category,'footprint':footprint(shape),
            'source_entity_ids':refs,'source_layers':layers,'area_mm2':shape.area,
            **({'source_layer':layers[0]}if len(layers)==1 else{}),
            'source_plane_z_mm':index.planes[refs[0]]['plane_z_mm'],
            'status':'automatic_plan_candidate_requires_review',**extra}


def source_symbol_voids(index,cfg):
    selected=set(cfg['wall_layers']+cfg['column_layers']+cfg['boundary_layers']+cfg['window_layers']+cfg['door_layers']+cfg.get('perimeter_support_layers',[]))
    diagonals=[];lines=[]
    for k in sorted(index.by_id):
        if index.layers[k]not in selected:continue
        e=index.by_id[k]
        if e['type']in ('ARC','CIRCLE','HATCH'):continue
        for line in index.lines_by_id[k]:
            a,b=line.coords[0],line.coords[-1]
            mark=(index.layers[k]in cfg['symbol_layers']and e['type']=='LINE'
                  and abs(a[0]-b[0])>cfg['minimum_diagonal_projection_mm']and abs(a[1]-b[1])>cfg['minimum_diagonal_projection_mm'])
            if mark:diagonals.append((k,line))
            else:lines.append(line)
    output=[]
    for p in polygonize(node_linework(lines,index.precision)):
        if p.area<cfg['minimum_region_area_mm2']:continue
        local=[(k,l)for k,l in diagonals if l.intersection(p).length>l.length*cfg['minimum_cross_inside_ratio']]
        marks=set()
        for no,(key,line)in enumerate(local):
            for other_id,other in local[no+1:]:
                hit=line.intersection(other)
                if hit.geom_type!='Point'or not p.contains(hit):continue
                u=[(line.coords[-1][a]-line.coords[0][a])/line.length for a in(0,1)]
                v=[(other.coords[-1][a]-other.coords[0][a])/other.length for a in(0,1)]
                if abs(u[0]*v[1]-u[1]*v[0])<.001:continue
                if max(Point(q).distance(p.boundary)for q in[*line.coords,*other.coords])<=max(cfg['cross_endpoint_membership_mm'],min(p.bounds[2]-p.bounds[0],p.bounds[3]-p.bounds[1])*.1):marks.update((key,other_id))
        if not marks:continue
        boundary=_refs(index,p,set(index.by_id))
        if boundary and all(index.layers[k]in cfg['column_layers']for k in boundary):continue
        output.append(_row(index,p,set(boundary)|marks,'opening','RAW-SOURCE-SYMBOL-VOID',
            mark_source_entity_ids=sorted(marks),boundary_source_entity_ids=boundary,
            boundary_basis='native_closed_source_cell_with_crossing_diagonal_marks_no_minimum_aspect_ratio'))
    from dwg_semantic.recognition.source_evidence import local_crossed_regions, merge_crossed_regions
    return merge_crossed_regions(output, local_crossed_regions(index,cfg), index.precision)


def wall_network(index, cfg):
    precision=index.precision
    wl=set(cfg['wall_layers']);cl=set(cfg['column_layers'])
    symbol_voids=source_symbol_voids(index,cfg)
    void_shape=unary_union([shape_of(row)for row in symbol_voids])
    ids={k for k in index.by_id if index.layers[k]in wl|cl and index.lines_by_id[k]}
    planes={index.planes[k]['plane_z_mm']for k in ids}
    if not planes or None in planes or any(index.planes[k]['nonplanar'] for k in ids) or max(planes)-min(planes)>precision:
        raise ValueError('Coupled source network requires one proven horizontal source plane')
    cids={k for k in ids if index.layers[k]in cl}
    cfaces=parts(unary_union(index.polygons(cids)))
    column_shape=unary_union(cfaces)
    columns=[_row(index,p,_refs(index,p,cids),'column','COLUMN',
                  semantic_subrole='source_closed_column',geometry_evidence='complete_native_column_profile')for p in cfaces]
    repairs=collinear_gap_repairs([l for k in sorted(ids) for l in index.lines_by_id[k]],
        cfg.get('maximum_collinear_gap_mm',0),precision,minimum_source_length=cfg.get('minimum_repair_source_length_mm',0))
    repairs=sorted(repairs,key=lambda line:line.normalize().wkb_hex)
    faces=index.polygons(ids,repairs=repairs)
    inner_tree=STRtree([Polygon(ring) for face in faces for ring in face.interiors])
    enclosed={id(face) for face in faces if len(inner_tree.query(face.representative_point(),predicate='within'))%2}
    domains=defaultdict(list)
    line_ids=ids-cids
    bylayer={layer:unary_union([l for k in sorted(line_ids) if index.layers[k]==layer for l in index.lines_by_id[k]])for layer in sorted(wl)}
    layer_bands={layer:shape.buffer(precision*1.5) for layer,shape in bylayer.items()}
    primitive_evidence=[]
    for face in faces:
        if id(face) in enclosed:
            continue
        if face.area<precision**2:continue
        if 2*face.area/face.length>cfg['maximum_material_hydraulic_width_mm'] or not face.buffer(-cfg['maximum_material_inradius_mm']).is_empty:
            continue
        refs=_refs(index,face,line_ids)
        if not refs:continue
        score={layer:face.boundary.intersection(band).length for layer,band in layer_bands.items()}
        primary=max(score,key=score.get)
        domains[primary].append(face)
        primitive_evidence.append({'method':'closed_coupled_source_cell','source_entity_ids':refs,
                                   'source_layer':primary,'footprint':footprint(face)})
    segments=[(k,l)for k in sorted(line_ids)for l in index.lines_by_id[k]if l.length>precision]
    segment_tree=STRtree([line for _,line in segments])
    for i,(first_id,first)in enumerate(segments):
        a,b=first.coords[0],first.coords[-1];length=first.length
        u=((b[0]-a[0])/length,(b[1]-a[1])/length);n=(-u[1],u[0])
        nearby=segment_tree.query(first.buffer(cfg['maximum_paired_width_mm']+precision,cap_style=2))
        for candidate in sorted(int(v) for v in nearby if int(v)>i):
            second_id,second=segments[candidate]
            c,d=second.coords[0],second.coords[-1]
            if abs(u[0]*(d[1]-c[1])-u[1]*(d[0]-c[0]))/second.length>1e-6:continue
            offset=(c[0]-a[0])*n[0]+(c[1]-a[1])*n[1]
            if not cfg['minimum_paired_width_mm']<=abs(offset)<=cfg['maximum_paired_width_mm']:continue
            lo,hi=sorted([(p[0]-a[0])*u[0]+(p[1]-a[1])*u[1]for p in(c,d)])
            lo,hi=max(0,lo),min(length,hi)
            if hi-lo<max(cfg['minimum_paired_length_mm'],abs(offset)*.5):continue
            intervening=False
            region=first.envelope.union(second.envelope).envelope.buffer(precision)
            for candidate in segment_tree.query(region):
                kid,other=segments[int(candidate)]
                if kid in(first_id,second_id):continue
                q,r=other.coords[0],other.coords[-1]
                if abs(u[0]*(r[1]-q[1])-u[1]*(r[0]-q[0]))/other.length>1e-6:continue
                dist=(q[0]-a[0])*n[0]+(q[1]-a[1])*n[1]
                if not min(0,offset)+precision<dist<max(0,offset)-precision:continue
                ol,oh=sorted([(p[0]-a[0])*u[0]+(p[1]-a[1])*u[1]for p in(q,r)])
                if min(hi,oh)-max(lo,ol)>(hi-lo)*.8:intervening=True;break
            if intervening:continue
            p=Polygon([(a[0]+u[0]*lo,a[1]+u[1]*lo),(a[0]+u[0]*hi,a[1]+u[1]*hi),
                       (a[0]+u[0]*hi+n[0]*offset,a[1]+u[1]*hi+n[1]*offset),
                       (a[0]+u[0]*lo+n[0]*offset,a[1]+u[1]*lo+n[1]*offset)])
            layers={index.layers[first_id],index.layers[second_id]}
            if len(layers)==1:primary=index.layers[first_id]
            else:
                support={layer:p.boundary.intersection(layer_bands[layer]).length for layer in layers}
                primary=max(sorted(layers),key=lambda layer:(support[layer],sum(l.length for k,l in segments if index.layers[k]==layer and l.intersects(p.buffer(precision)))))
            domains[primary].append(p)
            primitive_evidence.append({'method':'two_observed_parallel_boundaries','source_entity_ids':[first_id,second_id],
                'source_layer':primary,'measured_width_mm':abs(offset),'footprint':footprint(p)})
    shapes={layer:set_precision(unary_union(ps).difference(column_shape).difference(void_shape),precision)for layer,ps in domains.items()}
    cells=list(polygonize(unary_union([p.boundary for s in shapes.values()for p in parts(s)])))
    assigned=defaultdict(list);interfaces=[]
    for p in cells:
        candidates=[layer for layer,s in shapes.items()if s.covers(p.representative_point())]
        if not candidates:continue
        if len(candidates)==1:primary=candidates[0]
        else:
            # Geometric ownership at a source junction, with all secondary
            # evidence retained; no overlapping solids or global layer priority.
            scores={layer:p.boundary.intersection(layer_bands[layer]).length for layer in candidates}
            primary=max(candidates,key=lambda layer:(scores[layer],-p.representative_point().distance(bylayer[layer]),shapes[layer].area))
            interfaces.append({'footprint':footprint(p),'primary_source_layer':primary,'source_layers':candidates,
                'boundary_support_lengths_mm':scores,'basis':'source_boundary_support_then_nearest_observed_face'})
        assigned[primary].append(p)
    walls=[]
    for layer,polys in sorted(assigned.items()):
        for p in parts(unary_union(polys)):
            refs=_refs(index,p,ids)
            for primitive in primitive_evidence:
                if primitive['source_layer']==layer and shape_of(primitive).intersection(p).area>precision**2:
                    refs.extend(primitive['source_entity_ids'])
            walls.append(_row(index,p,refs,'architectural_wall','NETWORK-WALL',source_layer=layer,
                semantic_subrole='source_wall_material',geometry_evidence='coupled_source_topology_and_measured_boundary_pairs'))
    material=unary_union([shape_of(w)for w in walls])
    audit={'plane_z_mm':min(planes),'source_entity_ids':sorted(ids),'primitive_evidence':primitive_evidence,
        'repairs':[{'coordinates':list(l.coords),'length_mm':l.length,
                    'source_entity_ids':index.repair_refs(l,ids),
                    'method':'bounded_forward_collinear_connection'}for l in repairs],
        'maximum_repair_length_mm':max((l.length for l in repairs),default=0),
        'material_partition_interfaces':interfaces,'wall_area_mm2':material.area,
        'source_symbol_voids':symbol_voids,
        'column_area_mm2':column_shape.area,'wall_column_overlap_mm2':material.intersection(column_shape).area}
    return walls,columns,audit,segments


def rectangle_leaf_axes(index, ids, wall_segments, cfg):
    from dwg_semantic.recognition.opening_graphics import quarter_swing

    arcs=[(key, swing) for key in sorted(ids) if index.by_id[key]['type']=='ARC'
          if (swing := quarter_swing(index.by_id[key])) is not None]
    lines=[(k,l)for k in sorted(ids) if index.by_id[k]['type']in('LINE','LWPOLYLINE','POLYLINE')for l in index.lines_by_id[k]]
    leaves=[]
    for p in polygonize(node_linework([l for _,l in lines],index.precision)):
        coords=list(p.exterior.coords)[:-1]
        if len(coords)!=4 or p.interiors:continue
        edges=[(a,b,math.dist(a,b))for a,b in zip(coords,coords[1:]+coords[:1])]
        long=max(t[2]for t in edges);short=min(t[2]for t in edges)
        if not cfg['minimum_opening_span_mm']<=long<=cfg['maximum_leaf_span_mm']or not .01<short/long<.15:continue
        for aid, (center, ends, _) in arcs:
            short_edges=[LineString([a,b])for a,b,length in edges if length<=short+index.precision*2]
            endcap=min(short_edges,key=lambda line:line.distance(Point(center)))
            hinge=tuple(endcap.interpolate(endcap.project(Point(center))).coords[0])
            if math.dist(hinge,center)>max(10,short*.2):continue
            a,b,_=max(edges,key=lambda t:t[2])
            u=((b[0]-a[0])/long,(b[1]-a[1])/long)
            target=min(ends,key=lambda q:abs((q[0]-hinge[0])*u[0]+(q[1]-hinge[1])*u[1]))
            v=(target[0]-hinge[0],target[1]-hinge[1]);vl=math.hypot(*v);v=(v[0]/vl,v[1]/vl)
            directions=[]
            for _,line in wall_segments:
                if line.distance(Point(hinge))>cfg['host_search_mm']:continue
                aa,bb=line.coords[0],line.coords[-1];du=((bb[0]-aa[0])/line.length,(bb[1]-aa[1])/line.length)
                for q in(du,(-du[0],-du[1])):
                    if q[0]*v[0]+q[1]*v[1]>math.cos(math.radians(cfg['maximum_axis_alignment_degrees'])):directions.append(q)
            n=max(directions,key=lambda q:q[0]*v[0]+q[1]*v[1])if directions else v
            axis=[list(hinge),[hinge[0]+n[0]*long,hinge[1]+n[1]*long]]
            refs=[k for k,l in lines if l.intersection(p.boundary.buffer(index.precision)).length>index.precision]
            leaves.append({'axis':axis,'hinge':list(hinge),'length_mm':long,'source_entity_ids':sorted(set(refs+[aid])),
                'geometry_basis':'closed_native_leaf_rectangle_hinge_endcap_and_source_aligned_closed_direction',
                'arc_center_to_hinge_corner_mm':min(math.dist(q,center)for q in coords),
                'arc_center_to_hinge_endcap_mm':math.dist(hinge,center)})
    return _axis_clusters(leaves,max(.1,index.precision*2))


def opening_network(index, walls, columns, segments, cfg, *, verified_throats=None, initial_candidates=None):
    hosts=walls+columns;tol=cfg['host_face_alignment_tolerance_mm']
    host_shapes=[shape_of(row)for row in hosts]
    host_tree=STRtree(host_shapes)
    def host(axis, identity=None):
        from dwg_semantic.core.review_cache import cached_calculation
        region=LineString(axis).buffer(cfg['host_search_mm']+cfg['frame_recess_mm'])
        local=[hosts[int(i)]for i in sorted(host_tree.query(region))]
        override=cfg.get('opening_host_alignment_overrides',{}).get(identity)
        local_tol=override['tolerance_mm'] if override else tol
        result=cached_calculation('opening_host_faces',{'axis':axis,'hosts':local,
            'search':cfg['host_search_mm'],'recess':cfg['frame_recess_mm'],'tolerance':local_tol},
            lambda:host_footprint(axis,local,search=cfg['host_search_mm'],recess=cfg['frame_recess_mm'],
                                 tolerance=local_tol,allow_frame_bearing=True))
        if override:result={**result,'source_bound_local_alignment_decision':{k:v for k,v in override.items()if k!='native_endcap_throat'},'alignment_candidate_id':identity}
        return result
    leaves=[];unresolved=[]
    for path,entity,ids,bounds in _source_assemblies(index,set(index.by_id),set(),
            {'door_assembly_connection_mm':cfg['assembly_connection_mm'],
             'maximum_opening_component_extent_mm':cfg['maximum_opening_component_extent_mm'],
             'opening_source_layers':cfg['door_layers']+cfg['window_layers']}):
        if index.layers.get(entity.get('entity_id'))in cfg['window_layers']or entity.get('effective_layer',entity.get('layer'))in cfg['window_layers']:continue
        axes=rectangle_leaf_axes(index,ids,segments,cfg)
        if not axes:unresolved.append({'instance_path':path,'source_entity_ids':sorted(ids),'status':'door_geometry_review_required'})
        for a in axes:
            for leaf in a['leaf_matches']:leaves.append({**leaf,'assembly_path':path,'assembly_source_entity_ids':sorted(ids),
                'container_entity_id':entity.get('entity_id'),'source_layer':entity.get('effective_layer',entity.get('layer'))})
    doors=[]
    for a in _axis_clusters(leaves,max(.1,index.precision*2)):
        ids=sorted({k for leaf in a['leaf_matches']for k in leaf['assembly_source_entity_ids']})
        paths=sorted({leaf['assembly_path']for leaf in a['leaf_matches']});identity=stable_id('DOOR-ASSEMBLY',ids);h=host(a['axis'],identity)
        row={'id':identity,'source_entity_ids':ids,'instance_path':paths[0],
            'source_instance_paths':paths,'source_container_entity_ids':sorted({leaf['container_entity_id']for leaf in a['leaf_matches']if leaf['container_entity_id']}),
            'source_layer':a['leaf_matches'][0]['source_layer'],'opening_type':'door','geometry_method':'native_leaf_rectangles_and_all_connected_swing_leaves',
            'axis_world_mm':a['axis'],'leaf_span_mm':a['length_mm'],'leaf_count':a['hinge_count'],'leaf_matches':a['leaf_matches'],
            'host_audit':h,'status':'plan_geometry_resolved'if h.get('footprint')else'host_review_required'}
        if h.get('footprint'):row.update(clearance_footprint=h['footprint'],lintel_footprint=h['footprint'],lintel_footprint_basis=h['basis'])
        doors.append(row)
    windows=[];wids={k for k in index.by_id if index.layers[k]in cfg['window_layers']}
    zones=parts(unary_union([l.buffer(cfg['frame_connection_mm'])for k in sorted(wids) for l in index.lines_by_id[k]]))
    for zone in zones:
        ids={k for k in wids if any(l.intersects(zone)for l in index.lines_by_id[k])}
        identity=stable_id('WINDOW-ASSEMBLY',ids)
        options=[]
        for a in frame_axes(index,ids,hosts,tolerance=tol,
                            maximum_wall_distance=cfg['frame_recess_mm']):
            h=host(a['axis'],identity)
            if not h.get('footprint')or h.get('span_mm',0)<cfg['minimum_opening_span_mm']:continue
            depth=a['frame_depth_mm']
            if h['wall_thickness_mm']>depth*1.5 and a['frame_normal_stagger_mm']<tol:
                lo,hi=-depth/2,depth/2
                if all(iv[0]-tol<=lo and iv[1]+tol>=hi for iv in h['jamb_wall_normal_intervals_mm']):
                    h={**h,'uncropped_junction_support_footprint':h['footprint'],
                        'footprint':footprint(_world(box(h['jamb_stations_mm'][0],lo,h['jamb_stations_mm'][1],hi),a['axis'])),
                        'wall_normal_interval_mm':[lo,hi],'wall_thickness_mm':depth,
                        'basis':'complete_source_frame_depth_matching_adjacent_wall_width_with_full_jamb_bearing'}
            options.append((h.get('existing_material_overlap_ratio',1),-h['span_mm'],a,h))
        options.sort(key=lambda r:r[:2]);identity=stable_id('WINDOW-ASSEMBLY',ids)
        row={'id':identity,'source_entity_ids':sorted(ids),'instance_path':identity,'source_layer':index.layers[next(iter(ids))],
             'opening_type':'window','geometry_method':'entire_connected_source_frame_network','leaf_count':0}
        if options:
            _,_,a,h=options[0];row.update(axis_world_mm=a['axis'],leaf_span_mm=h['span_mm'],host_audit=h,
                clearance_footprint=h['footprint'],lintel_footprint=h['footprint'],lintel_footprint_basis=h['basis'],status='plan_geometry_resolved')
        else:row.update(status='host_review_required')
        windows.append(row)
    lids={k for k in index.by_id if index.layers[k]in cfg['elevator_layers']};lifts=[]
    for a in frame_axes(index,lids,hosts,tolerance=tol,
                        maximum_wall_distance=cfg['frame_recess_mm']):
        refs=sorted(set(a['source_entity_ids']));identity=stable_id('LIFT-PORTAL',refs)
        h=host(a['axis'],identity)
        if not h.get('footprint')or h.get('span_mm',0)<cfg['minimum_opening_span_mm']or h.get('existing_material_overlap_ratio',1)>.01:continue
        p=shape_of(h['footprint'])
        duplicate=next((r for r in lifts if p.hausdorff_distance(shape_of(r['clearance_footprint']))<=tol*2),None)
        if duplicate:
            duplicate['source_entity_ids']=sorted(set(duplicate['source_entity_ids'])|set(a['source_entity_ids']));continue
        lifts.append({'id':identity,'source_entity_ids':refs,'instance_path':identity,
            'source_layer':index.layers[refs[0]],'opening_type':'door','semantic_subrole':'elevator_portal',
            'geometry_method':'measured_native_elevator_front_frame_and_actual_wall_jambs','axis_world_mm':a['axis'],
            'leaf_span_mm':h['span_mm'],'leaf_count':0,'host_audit':h,'clearance_footprint':h['footprint'],
            'lintel_footprint':h['footprint'],'lintel_footprint_basis':h['basis'],'status':'plan_geometry_resolved'})
    represented={k for row in doors for k in row['source_entity_ids']}
    targets={row['id']:shape_of(row['clearance_footprint']).buffer(cfg['frame_recess_mm'])for row in doors if row.get('clearance_footprint')}
    combined=unary_union(list(targets.values()))
    for key in sorted(index.by_id):
        if key in represented or index.layers[key]not in cfg['door_layers']:continue
        linework=index.lines_by_id[key];total=sum(line.length for line in linework)
        if not total:continue
        if sum(line.difference(combined).length for line in linework)>max(.1,total*1e-6):continue
        for row in doors:
            band=targets.get(row['id'])
            if band is not None and sum(line.intersection(band).length for line in linework)>.1:
                row['source_entity_ids'].append(key)
    for row in doors:
        row['source_entity_ids']=sorted(set(row['source_entity_ids']))
        row['id']=stable_id('DOOR-ASSEMBLY',row['source_entity_ids'])
    result = _reconcile_graphic_openings(index, hosts, cfg, doors + windows, unresolved) + lifts
    if initial_candidates is not None:
        from copy import deepcopy
        initial_candidates.extend(deepcopy(result))
    consumed_verified=set()
    for row in result:
        if not verified_throats or row['id']not in verified_throats:continue
        consumed_verified.add(row['id'])
        verified=verified_throats[row['id']]
        row.update(clearance_footprint=verified['footprint'],lintel_footprint=verified['footprint'],
            lintel_footprint_basis=verified['proof']['basis'],native_endcap_throat_evidence=verified['proof'],
            status='plan_geometry_resolved')
    if verified_throats and set(verified_throats)!=consumed_verified:
        raise ValueError('A whole source opening changed or split after common construction; no binding was silently dropped')
    return result,unresolved


def _reconcile_graphic_openings(index, hosts, cfg, legacy, unresolved):
    """Augment configured assemblies while retaining their source-bound IDs."""
    from dwg_semantic.recognition.opening_recognition import recognize_doors
    from dwg_semantic.recognition.opening_graphics import apply_opening_tags

    settings = {"door_assembly_connection_mm": cfg["assembly_connection_mm"],
                "maximum_opening_component_extent_mm": cfg["maximum_opening_component_extent_mm"],
                "door_host_search_mm": cfg["host_search_mm"], "maximum_frame_recess_mm": cfg["frame_recess_mm"]}
    graphic = recognize_doors(index, set(index.by_id), hosts, set(), settings, legacy=False)
    output = list(legacy)
    by_source = defaultdict(list)
    for row in legacy:
        for key in row["source_entity_ids"]:
            by_source[key].append(row)
    for row in graphic:
        if not row.get("graphic_evidence", {}).get("type_basis") and not row.get("graphic_evidence", {}).get("explicit_tags"):
            continue
        overlaps = {other["id"]: other for key in row["source_entity_ids"] for other in by_source[key]}
        exact = [other for other in overlaps.values() if other.get("clearance_footprint")
                 and shape_of(other["clearance_footprint"]).hausdorff_distance(
                     shape_of(row["clearance_footprint"])) <= cfg["host_face_alignment_tolerance_mm"]]
        if exact:
            preferred = min(exact, key=lambda other: (other["opening_type"] != row["opening_type"], other["id"]))
            preferred.update(opening_type=row["opening_type"], graphic_evidence=row["graphic_evidence"])
            if preferred["opening_type"] in {"window", "full_height_glazing"}:
                preferred.update(leaf_count=0, leaf_matches=[])
                duplicate_ids = {item["id"] for item in exact if item is not preferred}
                output = [other for other in output if other["id"] not in duplicate_ids]
        elif not any(other.get("clearance_footprint") for other in overlaps.values()) or row["graphic_evidence"].get("casement_swing_in_frame"):
            # A casement's leaf may have resolved to a different (smaller)
            # apparent gap. Keep the frame assembly in preference to that leaf.
            removed = {other["id"] for other in overlaps.values()
                       if not other.get("clearance_footprint") or other["opening_type"] == "door"}
            output = [other for other in output if other["id"] not in removed]
            output.append(row)
    represented = {key for row in output if row.get("clearance_footprint") for key in row["source_entity_ids"]}
    unresolved[:] = [row for row in unresolved if not set(row["source_entity_ids"]) <= represented]
    apply_opening_tags(index, set(index.by_id), output, settings)
    return output


def source_regions(index, walls, columns, openings, cfg):
    tol=index.precision;solid=unary_union([shape_of(w)for w in walls+columns]+
        [shape_of(o['clearance_footprint'])for o in openings if o.get('clearance_footprint')and(o.get('opening_type') in {'window','full_height_glazing'}or o.get('semantic_subrole')=='elevator_portal')])
    extra={k for k in index.by_id if index.layers[k]in cfg['boundary_layers']}
    marker_ids=set()
    for k in extra:
        if index.layers[k]not in cfg['symbol_layers']or index.by_id[k]['type']!='LINE':continue
        for l in index.lines_by_id[k]:
            a,b=l.coords[0],l.coords[-1]
            if abs(a[0]-b[0])>cfg['minimum_diagonal_projection_mm']and abs(a[1]-b[1])>cfg['minimum_diagonal_projection_mm']:marker_ids.add(k)
    lines=[l for p in parts(solid)for l in parts(p.boundary,'LineString')]
    lines.extend(l for k in sorted(extra-marker_ids) for l in index.lines_by_id[k])
    for o in openings:
        if o.get('opening_type')!='door'or o.get('semantic_subrole')=='elevator_portal'or not o.get('clearance_footprint'):continue
        a,b=o['axis_world_mm'];length=math.dist(a,b);u=((b[0]-a[0])/length,(b[1]-a[1])/length);search=cfg['host_search_mm']
        lines.append(LineString([(a[0]-search*u[0],a[1]-search*u[1]),(b[0]+search*u[0],b[1]+search*u[1])]))
    network=unary_union(set_precision(unary_union(lines),tol))
    free=[p for p in polygonize(network)if p.area>cfg['minimum_region_area_mm2']and p.intersection(solid).area<=tol*p.length]
    stair_source_ids={k for k in index.by_id if index.layers[k]in cfg['stair_layers']}
    preliminary_stairs=[p for p in free if any(l.length>cfg['minimum_stair_mark_length_mm']
        and l.intersection(p.buffer(cfg['stair_mark_membership_mm'])).length>l.length*.9
        for k in stair_source_ids for l in index.lines_by_id[k])]
    stair_thresholds={o['id']for o in openings if o.get('opening_type')=='door'and o.get('axis_world_mm')
        and any(p.boundary.intersection(LineString(o['axis_world_mm']).buffer(tol*2)).length
                >cfg['minimum_opening_span_mm']*.5 for p in preliminary_stairs)}
    # A stair room ends at its actual frame threshold. Other functional rooms
    # can use the full measured wall throat as a separator. This keeps a T
    # junction's numerical open edge from joining a kitchen to a marked void,
    # without shrinking the landing behind a deep lintel support envelope.
    extra_throats=[shape_of(o['clearance_footprint'])for o in openings
                   if o.get('opening_type')=='door'and o.get('clearance_footprint')and o['id']not in stair_thresholds]
    if extra_throats:
        solid=unary_union([solid,*extra_throats])
        lines.extend(p.boundary for p in extra_throats)
        network=unary_union(set_precision(unary_union(lines),tol))
        free=[p for p in polygonize(network)if p.area>cfg['minimum_region_area_mm2']and p.intersection(solid).area<=tol*p.length]
    stairs=[];shafts=[];marks=[];stair_accounted=set()
    all_stair={k for k in index.by_id if index.layers[k]in cfg['stair_layers']}
    for p in free:
        stair={k for k in all_stair if any(l.length>cfg['minimum_stair_mark_length_mm']and l.intersection(p.buffer(cfg['stair_mark_membership_mm'])).length>l.length*.9 for l in index.lines_by_id[k])}
        lift={k for k in index.by_id if index.layers[k]in cfg['elevator_layers']and any(l.length>cfg['minimum_stair_mark_length_mm']and l.intersection(p).length>l.length*.9 for l in index.lines_by_id[k])}
        if stair:
            refs=set(_refs(index,p,set(index.by_id)))|stair;thresholds=[]
            for o in openings:
                axis=LineString(o['axis_world_mm'])if o.get('axis_world_mm')else LineString()
                if not axis.is_empty and p.boundary.intersection(axis.buffer(tol*2)).length>cfg['minimum_opening_span_mm']*.5:
                    refs.update(o['source_entity_ids']);thresholds.append(o['id'])
            row=_row(index,p,refs,'opening','STAIR-ENCLOSURE',kind='whole_stair_enclosure',includes_landings=True,
                stair_mark_source_entity_ids=sorted(stair),boundary_source_entity_ids=sorted(refs-stair),
                door_threshold_candidate_ids=thresholds,boundary_basis='actual_wall_inner_faces_and_source_frame_threshold_axis',
                mark_membership_tolerance_mm=cfg['stair_mark_membership_mm'])
            stairs.append(row);stair_accounted.update(stair)
        elif lift:
            refs=set(_refs(index,p,set(index.by_id)))|lift
            shafts.append(_row(index,p,refs,'opening','LIFT-SHAFT',kind='elevator_shaft',
                boundary_source_entity_ids=sorted(refs-lift),car_mark_source_entity_ids=sorted(lift),
                boundary_basis='entire_source_wall_enclosure_not_car_or_header'))
        else:
            diag=[(k,l)for k in index.by_id if index.layers[k]in cfg['symbol_layers']and index.by_id[k]['type']=='LINE'
                  for l in index.lines_by_id[k]if l.length>cfg['minimum_stair_mark_length_mm']
                  and abs(l.coords[-1][0]-l.coords[0][0])>cfg['minimum_diagonal_projection_mm']
                  and abs(l.coords[-1][1]-l.coords[0][1])>cfg['minimum_diagonal_projection_mm']
                  and l.intersection(p).length>l.length*cfg['minimum_cross_inside_ratio']]
            crosses=set()
            for no,(k,l)in enumerate(diag):
                for kid,other in diag[no+1:]:
                    hit=l.intersection(other)
                    if hit.geom_type!='Point'or not p.contains(hit):continue
                    u=[(l.coords[-1][a]-l.coords[0][a])/l.length for a in(0,1)]
                    v=[(other.coords[-1][a]-other.coords[0][a])/other.length for a in(0,1)]
                    if abs(u[0]*v[1]-u[1]*v[0])<.001:continue
                    if max(Point(q).distance(p.boundary)for q in[*l.coords,*other.coords])<=max(cfg['cross_endpoint_membership_mm'],min(p.bounds[2]-p.bounds[0],p.bounds[3]-p.bounds[1])*.1):crosses.update((k,kid))
            if crosses:
                refs=set(_refs(index,p,set(index.by_id)))|crosses
                marks.append(_row(index,p,refs,'opening','BOUNDED-SOURCE-MARK',kind='bounded_crossed_source_region',
                    mark_source_entity_ids=sorted(crosses),boundary_source_entity_ids=sorted(refs-crosses),
                    boundary_basis='actual_bounded_free_cell_with_crossing_native_diagonals'))
    unresolved=[]
    for k in all_stair-stair_accounted:
        lines_for=index.lines_by_id[k]
        if not lines_for:continue
        # Small disconnected arrow fragments may belong to an already proved
        # enclosure; retain identity and measured membership, never enlarge it.
        owners=[r for r in stairs if sum(l.intersection(shape_of(r).buffer(cfg['stair_mark_membership_mm'])).length for l in lines_for)>=sum(l.length for l in lines_for)*.99]
        if len(owners)==1:
            owners[0]['stair_mark_source_entity_ids'].append(k);owners[0]['source_entity_ids'].append(k)
        else:unresolved.append({'id':stable_id('STAIR-REVIEW',[k]),'source_entity_ids':[k],'status':'exact_stair_enclosure_boundary_requires_review','required_scope':'entire_enclosure_including_landings',
            'locator_bounds_mm':list(unary_union(lines_for).bounds)})
    # The gross perimeter comes from the source network, not a bbox or hull.
    perimeter_ids={k for k in index.by_id if index.layers[k]in set(cfg['wall_layers']+cfg['column_layers']+cfg['window_layers']+cfg['door_layers']+cfg['boundary_layers']+cfg.get('perimeter_support_layers',[]))}
    gross=unary_union([Polygon(p.exterior)for p in index.polygons(perimeter_ids)])
    extents=[_row(index,p,_refs(index,p,perimeter_ids),'slab','SOURCE-SLAB-EXTENT',
        boundary_basis='union_of_closed_source_plan_cells_preserving_source_exterior_concavities')for p in parts(gross)]
    for row in stairs:
        row['source_entity_ids']=sorted(set(row['source_entity_ids']))
        row['stair_mark_source_entity_ids']=sorted(set(row['stair_mark_source_entity_ids']))
    return {'elevator_shafts':shafts,'bounded_marks':marks,'open_bent_marks':[],'canonical_symbol_cut_regions':marks,
        'unresolved_or_covered_marks':[],'explicit_non_opening_regions':[],'decision_issues':[],
        'staircase_openings':stairs,'stair_boundary_review_requests':unresolved,
        'source_extent_candidates':extents,'counts':{'elevator_shafts':len(shafts),'bounded_symbol_marks':len(marks),
        'open_bent_marks':0,'canonical_symbol_cut_regions':len(marks),'staircase_openings':len(stairs),'stair_boundary_review_requests':len(unresolved)},
        'floor_owner_status':'bind_each_exact_source_candidate_to_confirmed_slab_systems'}


def reconstruct(index, cfg, *, source_document=None, decisions=None):
    walls,columns,audit,segments=wall_network(index,cfg)
    native_specs={k:r['native_endcap_throat']for k,r in cfg['opening_host_alignment_overrides'].items()
        if r.get('native_endcap_throat')is not None}
    verified_throats={}
    if native_specs:
        if source_document is None or decisions is None:
            raise ValueError('Native construction requires complete current source and decisions')
        initial=[]
        opening_network(index,walls,columns,segments,cfg,initial_candidates=initial)
        candidates={r['id']:r for r in initial if r['id']in native_specs}
        # Other complete dependency domains are handled by their own source
        # index; never pull a remote partial host into this construction.
        if candidates:
            from dwg_semantic.recognition.explicit_opening_binding import verify_common_network
            hosts,verified_throats,arrangement=verify_common_network(source_document,index,walls+columns,candidates,decisions,initial)
            wall_ids={r['id']for r in walls}
            walls=[r for r in hosts if r['id']in wall_ids]
            columns=[r for r in hosts if r['id']not in wall_ids]
            index._common_arrangement=arrangement
            audit['canonical_arrangement']=arrangement.receipt
    openings,unresolved=opening_network(index,walls,columns,segments,cfg,verified_throats=verified_throats)
    refinement=[]
    for iteration in range(2):
        ids=set(audit['source_entity_ids']);column_shape=unary_union([shape_of(w)for w in columns])
        closures=[shape_of(o['clearance_footprint'])for o in openings if o.get('status')=='plan_geometry_resolved']
        closure_shape=unary_union(closures)
        extra=[l for p in closures for l in parts(p.boundary,'LineString')]
        extra +=[LineString(row['coordinates'])for row in audit['repairs']]
        additions=[];old=unary_union([shape_of(w)for w in walls])
        void_shape=unary_union([shape_of(row)for row in audit.get('source_symbol_voids',[])])
        for face in index.polygons(ids,repairs=extra):
            for p in parts(face.difference(closure_shape).difference(column_shape).difference(void_shape)):
                if p.area<=index.precision**2:continue
                if p.buffer(-cfg['maximum_material_inradius_mm']).is_empty and 2*p.area/p.length<=cfg['maximum_material_hydraulic_width_mm']:
                    additions.extend(parts(p.difference(old)))
        addition=unary_union(additions)
        if addition.area<=.1:break
        bylayer={layer:unary_union([l for k in ids if index.layers[k]==layer for l in index.lines_by_id[k]])for layer in cfg['wall_layers']}
        layer_bands={layer:line.buffer(index.precision*1.5)for layer,line in bylayer.items()}
        domains=defaultdict(list)
        for w in walls:domains[w['source_layer']].append(shape_of(w))
        for p in parts(addition):
            scores={layer:p.boundary.intersection(band).length for layer,band in layer_bands.items()}
            layer=max(scores,key=lambda k:(scores[k],-p.representative_point().distance(bylayer[k])))
            domains[layer].append(p)
        previous=walls;walls=[]
        for layer,ps in sorted(domains.items()):
            for p in parts(set_precision(unary_union(ps),index.precision)):
                refs=set(_refs(index,p,ids))
                for prior in previous:
                    if prior['source_layer']==layer and shape_of(prior).intersection(p).area>index.precision**2:refs.update(prior['source_entity_ids'])
                walls.append(_row(index,p,refs,'architectural_wall','NETWORK-WALL',source_layer=layer,
                    semantic_subrole='source_wall_material',geometry_evidence='closed_source_material_network_with_verified_opening_throat_closures'))
        refinement.append({'iteration':iteration+1,'added_area_mm2':addition.area,
            'added_footprints':[footprint(p)for p in parts(addition)],
            'verified_closure_opening_ids':[o['id']for o in openings if o.get('status')=='plan_geometry_resolved'],
            'method':'polygonize_original_source_sides_with_measured_opening_closures_then_remove_openings_columns_and_existing_material'})
        openings,unresolved=opening_network(index,walls,columns,segments,cfg,verified_throats=verified_throats)
    audit['opening_closure_refinement']=refinement
    audit['wall_area_mm2']=unary_union([shape_of(w)for w in walls]).area
    full_material=unary_union([shape_of(w)for w in walls+columns]).buffer(index.precision)
    coverage_modifiers=[]
    for key in sorted(index.by_id):
        if index.layers[key]not in cfg['wall_layers']or not index.lines_by_id[key]:continue
        linework=index.lines_by_id[key];total=sum(line.length for line in linework)
        if sum(line.difference(full_material).length for line in linework)>max(.1,total*1e-6):continue
        for row in walls+columns:
            contact=sum(line.intersection(shape_of(row).buffer(index.precision)).length for line in linework)
            if contact<=.1 or key in row['source_entity_ids']:continue
            row['source_entity_ids'].append(key);row['source_entity_ids'].sort()
            row['source_layers']=sorted({index.layers[k]for k in row['source_entity_ids']})
            coverage_modifiers.append({'source_entity_id':key,'component_id':row['id'],'covered_length_mm':contact,
                'role':'source_boundary_part_physically_covered_by_existing_source_material'})
    audit['source_coverage_modifiers']=coverage_modifiers
    finalize(index,walls,columns,openings,audit)
    slab=source_regions(index,walls,columns,openings,cfg)
    # A native closed frame is authoritative for a marked slab opening. The
    # temporary functional-room separators must neither enlarge its perimeter
    # nor merge it with neighbouring unmarked floor. Keep exterior cut-outs as
    # explicit candidates too; the slab engine records their actual overlap.
    marked=[{**row,'kind':'bounded_crossed_source_region',
             'boundary_basis':'original_closed_native_source_frame_and_cross_marks'}for row in audit['source_symbol_voids']]
    slab['bounded_marks']=marked;slab['canonical_symbol_cut_regions']=marked
    slab['counts']['bounded_symbol_marks']=len(marked);slab['counts']['canonical_symbol_cut_regions']=len(marked)
    rails=[]
    rail_ids={k for k in index.by_id if index.layers[k]in cfg.get('railing_layers',[])}
    rail_lines=[(k,l)for k in sorted(rail_ids)for l in index.lines_by_id[k]]
    used=set();building=unary_union([shape_of(w)for w in walls+columns])
    for no,(key,line)in enumerate(rail_lines):
        if key in used:continue
        a,b=line.coords[0],line.coords[-1];u=((b[0]-a[0])/line.length,(b[1]-a[1])/line.length);n=(-u[1],u[0])
        choices=[]
        for other_id,other in rail_lines[no+1:]:
            if other_id in used or index.layers[key]!=index.layers[other_id]:continue
            c,d=other.coords[0],other.coords[-1]
            if abs(u[0]*(d[1]-c[1])-u[1]*(d[0]-c[0]))/other.length>1e-6:continue
            offset=(c[0]-a[0])*n[0]+(c[1]-a[1])*n[1]
            stations=sorted([(p[0]-a[0])*u[0]+(p[1]-a[1])*u[1]for p in(c,d)])
            if not cfg['minimum_paired_width_mm']<=abs(offset)<=cfg['maximum_paired_width_mm']:continue
            if abs(stations[0])>.1 or abs(stations[1]-line.length)>.1:continue
            choices.append((abs(offset),other_id,Polygon([a,b,(b[0]+n[0]*offset,b[1]+n[1]*offset),(a[0]+n[0]*offset,a[1]+n[1]*offset)])))
        if not choices:continue
        _,other_id,p=min(choices,key=lambda row:row[0]);used.update((key,other_id))
        for part in parts(set_precision(p.difference(building),index.precision)):
            rails.append(_row(index,part,[key,other_id],'curtain_accessory','SOURCE-RAILING',
                source_layer=index.layers[key],semantic_subrole='railing_independent',
                geometry_evidence='paired_native_railing_boundaries_with_coincident_end_stations'))
    return {'walls':walls,'columns':columns,'railings':rails,'openings':openings,'unresolved_openings':unresolved,'slab_openings':slab,'audit':audit}


def finalize(index,walls,columns,openings,audit):
    arrangement=index._common_arrangement
    if arrangement is None:return
    material=unary_union([shape_of(r)for r in walls+columns])
    cells=arrangement.cell_ids(material)
    grid=lattice_shape(material,index.precision,arrangement.origin)
    members=[(r,lattice_shape(shape_of(r),index.precision,arrangement.origin))for r in walls+columns]
    opening_contacts=[]
    for row in arrangement.receipt.get('region_audits',[]):
        if row['id'].startswith('native-void:')and set(cells)&set(arrangement.cell_ids(shape_of(row['canonical_footprint']))):
            raise ValueError('Source closure reconstruction fills a native inner void')
    for opening in openings:
        proof=opening.get('native_endcap_throat_evidence')
        if not proof:continue
        air=shape_of(opening['clearance_footprint'])
        air_cells=arrangement.cell_ids(air)
        if set(air_cells)&set(cells):raise ValueError('Source closure reconstruction intrudes into verified opening air')
        contacts=[]
        for cap in proof['canonical_cap_chains']:
            line=lattice_shape(LineString(cap),index.precision,arrangement.origin)
            if not grid.boundary.covers(line):
                raise ValueError('Source closure reconstruction lost actual finite cap exposure')
            contact=[r for r,p in members if p.boundary.intersection(line).length>0]
            if not contact:raise ValueError('Common native cap has no actual current material owner')
            contacts.append({'component_ids':sorted(r['id']for r in contact),
                'source_entity_ids':sorted({key for r in contact for key in r['source_entity_ids']}),
                'finite_cap_length_mm':line.length*index.precision})
        before=deepcopy(opening.get('host_audit')or{})
        opening['host_audit']={**before,'host_ids':sorted({key for c in contacts for key in c['component_ids']}),
            'host_source_entity_ids':sorted({key for c in contacts for key in c['source_entity_ids']}),
            'status':'opposite_jamb_faces_resolved','footprint':deepcopy(opening['clearance_footprint']),
            'basis':'exact_current_common_material_cap_contacts','source_axis_estimate_before_common_contact':before,
            'actual_common_cap_contacts':contacts}
        axis=opening.get('axis_world_mm')
        if axis and math.dist(*axis)>0:
            length=math.dist(*axis);ux=(axis[1][0]-axis[0][0])/length;uy=(axis[1][1]-axis[0][1])/length
            normals=[[(-(x-axis[0][0])*uy+(y-axis[0][1])*ux)for x,y in cap]for cap in proof['canonical_cap_chains']]
            stations=[((x-axis[0][0])*ux+(y-axis[0][1])*uy)for cap in proof['canonical_cap_chains']for x,y in cap]
            opening['host_audit'].update(wall_normal_interval_mm=[min(map(min,normals)),max(map(max,normals))],
                wall_thickness_mm=max(max(values)-min(values)for values in normals),
                jamb_wall_normal_intervals_mm=[[min(values),max(values)]for values in normals],
                jamb_stations_mm=[min(stations),max(stations)],span_mm=max(stations)-min(stations),
                measurement_basis='actual_common_cap_chains')
        opening_contacts.append({'opening_id':opening['id'],'cap_contacts':contacts})
        proof.update(material_cell_ids=cells,current_material_footprints=[footprint(shape_of(r))for r in walls+columns])
    ownership=[]
    for row in walls+columns:
        owned=arrangement.cell_ids(shape_of(row))
        ownership.append({'component_id':row['id'],'source_entity_ids':row['source_entity_ids'],
                          'source_layer':row.get('source_layer'),'source_layers':row['source_layers'],
                          'primary_layer_status':'source_unique_or_explicit'if row.get('source_layer')else'review_required',
                          'category':row['category'],'cell_ids':owned})
    state=digest(ownership)
    initial=next((r['source_planar_contract']for r in walls+columns if r.get('source_planar_contract')),None)
    if initial is None:
        ids=sorted({source for r in arrangement.rows.values()if r['role']=='native_source_line'
                    for source in r.get('source_entity_ids',[])})
        initial={'schema':SCHEMA,'precision_mm':index.precision,'source_entity_ids':ids,
                 'arrangement_sha256':arrangement.receipt['arrangement_sha256']}
    for row in walls+columns:
        row['source_planar_contract']={**deepcopy(initial),'host_id':row['id'],'material_ownership_sha256':state}
    audit['canonical_arrangement']['final_material_ownership']=ownership
    audit['canonical_arrangement']['final_material_ownership_sha256']=state
    audit['canonical_arrangement']['final_opening_material_contacts']=opening_contacts
