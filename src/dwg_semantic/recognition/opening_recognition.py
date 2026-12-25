"""Whole door assemblies and host-face lintel footprints.

Swing arcs locate every leaf; sliding/folding symbols use frame pairs. Neither
leaf bounding boxes nor swing sweeps are used as wall material footprints.
"""
from __future__ import annotations

import math
from collections import defaultdict

from shapely.affinity import affine_transform
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import (
    encode_polygon as footprint,
    layer_of,
    polygon_parts as parts,
    xy,
)
from dwg_semantic.recognition.plan_geometry import geometry_in_axis_frame as _local, matches, shape_of, stable_id
from dwg_semantic.recognition.opening_graphics import (
    apply_opening_tags, frame_evidence, graphic_groups, graphic_scope, quarter_swing, straight_graphics,
)


DOOR_TERMS = ["door", "門", "门", "sliding", "folding"]


def _world(shape, axis):
    a, b = axis
    length = math.dist(a, b)
    u = ((b[0]-a[0])/length, (b[1]-a[1])/length)
    n = (-u[1], u[0])
    return affine_transform(shape, [u[0], n[0], u[1], n[1], a[0], a[1]])


def _axis_clusters(axes, tolerance):
    clusters = []
    for row in sorted(axes, key=lambda r: (-r["length_mm"], r["source_entity_ids"])):
        axis = row["axis"]
        placed = False
        for cluster in clusters:
            local = _local(LineString(axis), cluster[0]["axis"])
            if abs(local.coords[-1][1]-local.coords[0][1]) <= max(tolerance,local.length*.01) and max(abs(p[1]) for p in local.coords) <= tolerance:
                cluster.append(row)
                placed = True
                break
        if not placed:
            clusters.append([row])
    output = []
    for cluster in clusters:
        base = cluster[0]["axis"]
        projected = [_local(LineString(row["axis"]), base) for row in cluster]
        intervals = sorted((min(p[0]for p in line.coords),max(p[0]for p in line.coords))for line in projected)
        chains = []
        for lo, hi in intervals:
            if chains and lo <= chains[-1][1]+tolerance:
                chains[-1] = (chains[-1][0], max(hi,chains[-1][1]))
            else:
                chains.append((lo,hi))
        for lo, hi in chains:
            line = _world(LineString([(lo,0),(hi,0)]),base)
            members = [r for r,p in zip(cluster,projected) if p.bounds[0] >= lo-tolerance and p.bounds[2] <= hi+tolerance]
            output.append({"axis": [list(line.coords[0]),list(line.coords[-1])], "length_mm": line.length,
                           "leaf_matches": members, "source_entity_ids": sorted({k for r in members for k in r["source_entity_ids"]}),
                           "hinge_count": len({tuple(round(v,2)for v in r["hinge"])for r in members})})
    return output


def swing_axes(index, ids, tolerance=2.0, maximum_edge_offset=100):
    arcs = [(key,index.by_id[key]) for key in ids if index.by_id[key].get("type")=="ARC"]
    lines = [(key,line) for key in ids if index.by_id[key].get("type")in{"LINE","LWPOLYLINE","POLYLINE"} for line in index.lines_by_id[key]]
    leaves = []
    seen = set()
    for arc_id, arc in arcs:
        swing = quarter_swing(arc)
        if swing is None:
            continue
        hinge, ends, radius = swing
        edge_tolerance=max(tolerance,min(maximum_edge_offset,radius*.05))
        for leaf_id,line in lines:
            if abs(line.length-radius)>max(tolerance,radius*.04):
                continue
            for fixed,free in ((line.coords[0],line.coords[-1]),(line.coords[-1],line.coords[0])):
                if math.dist(fixed,hinge)>edge_tolerance:
                    continue
                distance,which = min((math.dist(free,p),i)for i,p in enumerate(ends))
                if distance>edge_tolerance:
                    continue
                target = ends[1-which]
                key = (arc_id,leaf_id,tuple(hinge),tuple(target))
                if key in seen:
                    continue
                seen.add(key)
                leaves.append({"axis":[list(hinge),list(target)],"hinge":list(hinge),
                               "source_entity_ids":[arc_id,leaf_id],"length_mm":math.dist(hinge,target),
                               "free_endpoint_match_error_mm":distance,
                               "hinge_to_leaf_edge_offset_mm":math.dist(fixed,hinge),
                               "leaf_edge_matching_limit_mm":edge_tolerance})
    return _axis_clusters(leaves,tolerance)


def frame_axes(index, ids, walls, maximum_depth=600, tolerance=2.0, maximum_wall_distance=150, *, _wall_union=None):
    """Opposite frame crosspieces, each supported by nearby wall material."""
    wall_union = unary_union([shape_of(w) for w in walls]) if _wall_union is None else _wall_union
    if wall_union.is_empty:return []
    candidates = []
    for key in sorted(ids):
        for line in index.lines_by_id[key]:
            length = line.length
            if 5 <= length <= maximum_depth:
                start, end = line.coords[0], line.coords[-1]
                candidates.append((key, line, length, end[0] - start[0], end[1] - start[1]))
    output = []
    for i, (first_id, first, first_length, dx, dy) in enumerate(candidates):
        u = (dx / first_length, dy / first_length)
        for second_id, second, second_length, other_dx, other_dy in candidates[i+1:]:
            if first_id==second_id and first.equals(second):
                continue
            if abs(u[0] * other_dy - u[1] * other_dx) > second_length * .01:
                continue
            if abs(first_length - second_length) > max(tolerance, first_length * .1):
                continue
            axis = [list(first.interpolate(.5,normalized=True).coords[0]),list(second.interpolate(.5,normalized=True).coords[0])]
            length = math.dist(*axis)
            if length<max(300,first_length*1.5):
                continue
            stagger=(axis[1][0]-axis[0][0])*u[0]+(axis[1][1]-axis[0][1])*u[1]
            if abs(stagger)>max(tolerance,max(first_length,second_length)*1.05):
                continue
            # Sliding leaves can have staggered crosspieces. Project their
            # stations onto the common direction normal to the frame pieces.
            normal=(-u[1],u[0]);station=sum((axis[1][j]-axis[0][j])*normal[j]for j in(0,1))
            midpoint=[(axis[0][j]+axis[1][j])/2 for j in(0,1)]
            axis=[[midpoint[j]-normal[j]*station/2 for j in(0,1)],
                  [midpoint[j]+normal[j]*station/2 for j in(0,1)]]
            length=math.dist(*axis)
            contacts = [Point(p).distance(wall_union)for p in axis]
            if any(not math.isfinite(value)or value>maximum_wall_distance for value in contacts):
                continue
            output.append({"axis":axis,"length_mm":length,"leaf_matches":[],"hinge_count":0,
                           "source_entity_ids":sorted({first_id,second_id}),
                           "frame_depth_mm":(first_length+second_length)/2,
                           "frame_normal_stagger_mm":abs(stagger),
                           "frame_wall_distances_mm":contacts})
    # Several frame edges can occupy one jamb. Preserve their source evidence,
    # then let host-face matching choose the physical wall opening.
    unique = {}
    for row in output:
        line = LineString(row["axis"])
        unique[line.normalize().wkb_hex] = row
    return list(unique.values())


def host_footprint(axis, walls, *, frame_lines=(), search=450, recess=150, tolerance=.1, allow_frame_bearing=False):
    """Find facing jamb endcaps and both parallel wall faces in local axes."""
    length = math.dist(*axis)
    if length<=0:
        return {"status":"zero_length_axis"}
    left,right = [],[]
    side_faces=[]
    bearing=recess if allow_frame_bearing else tolerance
    normal_recess=recess if allow_frame_bearing else tolerance
    local_hosts = []
    for wall in walls:
        # Noding may insert collinear vertices on one physical jamb face.
        # They are provenance nodes, not separate partial-height jambs.
        shape = _local(shape_of(wall).simplify(0,preserve_topology=True),axis)
        if shape.distance(LineString([(0,0),(length,0)]))>search:
            continue
        local_hosts.append((wall,shape))
        for ring in [shape.exterior,*shape.interiors]:
            for a,b in zip(ring.coords,list(ring.coords)[1:]):
                if abs(a[1]-b[1])<=tolerance and abs(a[0]-b[0])>=40:
                    side_faces.append({'host_id':wall['id'],'normal':(a[1]+b[1])/2,
                                       'range':sorted((a[0],b[0]))})
                if abs(a[0]-b[0])>tolerance or abs(a[1]-b[1])<40:
                    continue
                t = (a[0]+b[0])/2
                lo,hi = sorted((a[1],b[1]))
                if min(abs(lo),abs(hi))>normal_recess and not lo<=0<=hi:
                    continue
                row = {"station_mm":t,"normal_interval_mm":[lo,hi],"host":wall}
                if -search<=t<=bearing:
                    left.append(row)
                if length-bearing<=t<=length+search:
                    right.append(row)
    def consolidated(rows):
        groups=defaultdict(list)
        for row in rows:
            groups[(row["host"]["id"],round(row["station_mm"]/tolerance))].append(row)
        output=[]
        for group in groups.values():
            intervals=[]
            for row in sorted(group,key=lambda r:r["normal_interval_mm"]):
                lo,hi=row["normal_interval_mm"]
                if intervals and lo<=intervals[-1][1]+tolerance:
                    intervals[-1][1]=max(intervals[-1][1],hi)
                else:
                    intervals.append([lo,hi])
            output += [{**group[0],"normal_interval_mm":interval}for interval in intervals]
        return output
    left,right=consolidated(left),consolidated(right)
    pairs = []
    for a in left:
        for b in right:
            lo1,hi1=a["normal_interval_mm"];lo2,hi2=b["normal_interval_mm"]
            mismatch = max(abs(lo1-lo2),abs(hi1-hi2))
            common=max(0,min(hi1,hi2)-max(lo1,lo2))
            if common<min(hi1-lo1,hi2-lo2)*.98 or common<40:
                continue
            normal_distance=max(0,max(lo1,lo2),-min(hi1,hi2))
            score=abs(a["station_mm"])+abs(b["station_mm"]-length)+normal_distance*2
            lo,hi=max(lo1,lo2),min(hi1,hi2)
            normals=[]
            for face in side_faces:
                value=face['normal']
                if not lo+tolerance<value<hi-tolerance:continue
                supported=True
                for cap in (a,b):
                    if not any(other['host_id']==cap['host']['id'] and abs(other['normal']-value)<=tolerance
                               and other['range'][0]-search<=cap['station_mm']<=other['range'][1]+search
                               for other in side_faces):supported=False;break
                if supported:normals.append(value)
            levels=sorted({lo,hi,*normals})
            bands=[(x,y)for x,y in zip(levels,levels[1:])if 40<=y-x<=search*2
                   and max(0,x,-y)<=normal_recess]
            # A long junction cap can bear a thin wall. Two room/shaft-wide
            # caps alone do not establish a wall band, even when the symbol
            # crosses both. Require a measured shared side-face interval.
            if not bands:continue
            band=min(bands,key=lambda xy:(max(0,xy[0],-xy[1]),xy[1]-xy[0]))
            pairs.append((score,{**a,'paired_normal_interval_mm':band},{**b,'paired_normal_interval_mm':band}))
    if pairs:
        pairs.sort(key=lambda row:(row[0],row[1]["host"]["id"],row[2]["host"]["id"]))
        score,a,b=pairs[0]
        def pair_shape(pair):
            _,left_cap,right_cap=pair
            lo,hi=left_cap['paired_normal_interval_mm']
            return box(left_cap["station_mm"],lo,right_cap["station_mm"],hi)
        chosen=pair_shape(pairs[0])
        competing=[p for p in pairs[1:]if abs(p[0]-score)<=tolerance
                   and chosen.symmetric_difference(pair_shape(p)).area>max(tolerance**2,chosen.area*1e-6)]
        if competing:
            return {"status":"ambiguous_opposite_jamb_hosts","candidate_host_pairs":[[p[1]["host"]["id"],p[2]["host"]["id"]]for p in pairs],
                    "candidate_footprints":[{"host_ids":[p[1]["host"]["id"],p[2]["host"]["id"]],
                                              "score_mm":p[0],"footprint":footprint(_world(pair_shape(p),axis)),
                                              "categories":[p[1]["host"]["category"],p[2]["host"]["category"]]}for p in pairs]}
        lo,hi=a['paired_normal_interval_mm']
        target=_world(box(a["station_mm"],lo,b["station_mm"],hi),axis)
        existing_overlap=target.intersection(unary_union([shape_of(wall)for wall in walls])).area/target.area
        equivalent=[p for p in pairs if abs(p[0]-score)<=tolerance
                    and chosen.symmetric_difference(pair_shape(p)).area<=max(tolerance**2,chosen.area*1e-6)]
        host_ids=sorted({cap["host"]["id"]for p in equivalent for cap in(p[1],p[2])})
        host_sources=sorted({key for p in equivalent for cap in(p[1],p[2])for key in cap["host"]["source_entity_ids"]})
        return {"status":"opposite_jamb_faces_resolved","footprint":footprint(target),
                "host_ids":host_ids,
                "host_source_entity_ids":host_sources,
                "jamb_stations_mm":[a["station_mm"],b["station_mm"]],"wall_normal_interval_mm":[lo,hi],
                "wall_thickness_mm":hi-lo,"span_mm":b["station_mm"]-a["station_mm"],
                "existing_material_overlap_ratio":existing_overlap,
                "frame_to_wall_band_distance_mm":max(0,lo,-hi),
                "jamb_wall_normal_intervals_mm":[a["normal_interval_mm"],b["normal_interval_mm"]],
                "normal_band_rule":"shared_full_wall_band_including_thicker_junction_support",
                "basis":"door_frame_location_with_two_facing_wall_endcaps_and_wall_side_faces"}
    # A continuous source wall can cross a door symbol. Use its measured side
    # faces and actual frame crosspieces to propose a full-depth cut.
    frame_stations=[]
    for line in frame_lines:
        p=_local(line,axis)
        a,b=p.coords[0],p.coords[-1]
        if abs(a[0]-b[0])<=tolerance and 30<=abs(a[1]-b[1])<=search*2:
            t=(a[0]+b[0])/2
            if -recess<=t<=tolerance or length-tolerance<=t<=length+recess:
                frame_stations.append(t)
    start=min([0,*[t for t in frame_stations if t<=0]])
    end=max([length,*[t for t in frame_stations if t>=length]])
    candidates=[]
    for wall,shape in local_hosts:
        probe=LineString([(length/2,-search),(length/2,search)])
        cross=shape.intersection(probe)
        for band in parts(cross,"LineString"):
            lo,hi=band.bounds[1],band.bounds[3]
            if hi-lo>=40 and lo-tolerance<=0<=hi+tolerance:
                target=box(start,lo,end,hi)
                overlap=shape.intersection(target).area/target.area
                if overlap>=.5:
                    candidates.append((overlap,wall,target,lo,hi))
    if candidates:
        candidates.sort(key=lambda row:(-row[0],row[1]["id"]))
        _,wall,target,lo,hi=candidates[0]
        target=_world(target,axis)
        return {"status":"continuous_host_requires_full_opening_cut","footprint":footprint(target),
                "host_ids":[wall["id"]],"host_source_entity_ids":wall["source_entity_ids"],
                "jamb_stations_mm":[start,end],"wall_normal_interval_mm":[lo,hi],
                "wall_thickness_mm":hi-lo,"span_mm":end-start,
                "existing_material_overlap_ratio":candidates[0][0],
                "basis":"complete_door_axis_frame_edges_and_measured_continuous_wall_side_faces"}
    return {"status":"host_faces_unresolved","nearby_host_ids":[row[0]["id"]for row in local_hosts],
            "left_endcap_candidates":[{k:v for k,v in row.items()if k!="host"}|{"host_id":row["host"]["id"]}for row in left],
            "right_endcap_candidates":[{k:v for k,v in row.items()if k!="host"}|{"host_id":row["host"]["id"]}for row in right],
            "reason":"No consistent opposite jamb pair or measured continuous host cross-section"}


def _source_assemblies(index,active,facade_ids,settings):
    maximum=settings.get('maximum_opening_component_extent_mm',12000)
    if isinstance(maximum,bool)or not isinstance(maximum,(int,float))or not math.isfinite(maximum)or maximum<40:
        raise ValueError('Opening component search extent must be finite and at least40mm')
    selected_paths=set()
    represented=set()
    eligible = active - facade_ids
    descendants = defaultdict(set)
    for key in eligible:
        parts_of_path = str(index.by_id[key].get('instance_path') or '').split('/')
        for depth in range(1, len(parts_of_path) + 1):
            parent = '/'.join(parts_of_path[:depth])
            if parent in index.containers:
                descendants[parent].add(key)
    for path,entity in sorted(index.containers.items(),key=lambda row:(row[0].count("/"),row[0])):
        text=" ".join(str(entity.get(k,""))for k in ("block_name","dynamic_block_name","original_layer","layer"))
        if not matches(text,DOOR_TERMS+["window","win","窗"]) and layer_of(entity) not in settings.get('opening_source_layers',[]):
            continue
        ids = descendants.get(path)
        if not ids or any(path.startswith(parent+"/")for parent in selected_paths):
            continue
        lines=[line for key in ids for line in index.lines_by_id[key]]
        if not lines:
            continue
        bounds=unary_union(lines).bounds
        span=max(bounds[2]-bounds[0],bounds[3]-bounds[1])
        if not 40<=span<=maximum:
            continue
        zones=parts(unary_union([line.buffer(settings.get("door_assembly_connection_mm",150)/2)for line in lines]))
        groups=[]
        for zone in sorted(zones,key=lambda p:p.bounds):
            group={key for key in ids if any(line.intersects(zone)for line in index.lines_by_id[key])}
            if group:
                groups.append((zone,group))
        for key in ids:
            if index.lines_by_id[key]:
                continue
            e=index.by_id[key]
            position=e.get("position_world")or e.get("position")
            owner=min(groups,key=lambda row:row[0].distance(Point(xy(position))))if position else(groups[0]if groups else None)
            if owner:
                owner[1].add(key)
        selected_paths.add(path)
        for _,group in groups:
            bounds=unary_union([line for key in group for line in index.lines_by_id[key]]).bounds
            if max(bounds[2]-bounds[0],bounds[3]-bounds[1])>=40:
                represented.update(group)
                yield path,entity,group,bounds
    # Native opening evidence may be drawn directly in model space rather
    # than inside an INSERT. Use the same bounded connectivity criteria, while
    # retaining source file, placed instance, layer and horizontal plane scope.
    # The grouping descriptor is not presented as an actual native container.
    loose=defaultdict(set)
    explicit=set(settings.get('opening_source_layers',[]))
    for key in sorted(eligible-represented):
        e=index.by_id[key];layer=layer_of(e);plane=index.planes[key]
        if not index.lines_by_id[key]or plane['nonplanar']:continue
        if (layer not in explicit if explicit else not matches(layer,DOOR_TERMS+['window','win','窗'])):continue
        scope=(str(e.get('source_file','')),str(e.get('instance_path')or''),layer,round(plane['plane_z_mm'],6))
        loose[scope].add(key)
    for scope,ids in sorted(loose.items()):
        distance=settings.get('door_assembly_connection_mm',150)/2
        zones=parts(unary_union([line.buffer(distance)for k in ids for line in index.lines_by_id[k]]))
        for zone in sorted(zones,key=lambda p:p.bounds):
            group={k for k in ids if any(line.intersects(zone)for line in index.lines_by_id[k])}
            if not group:continue
            bounds=unary_union([line for k in group for line in index.lines_by_id[k]]).bounds
            if not 40<=max(bounds[2]-bounds[0],bounds[3]-bounds[1])<=maximum:continue
            path=stable_id('SOURCE-OPENING-NETWORK',group)
            yield path,{'layer':scope[2],'original_layer':scope[2],
                        'geometry_origin':'connected_native_opening_leaves_no_native_container'},group,bounds


def recognize_doors(index, active, walls, facade_ids, settings, *, legacy=True):
    """Propose hosted opening types from graphic evidence, including loose CAD."""
    eligible = active - facade_ids
    legacy_groups = list(_source_assemblies(index, active, facade_ids, settings)) if legacy else []
    groups = {frozenset(ids): (path, entity, bounds) for path, entity, ids, bounds in legacy_groups}
    for ids in graphic_groups(index, eligible, walls, settings):
        key = min(ids)
        bounds = unary_union([line for source_id in ids for line in index.lines_by_id[source_id]]).bounds
        groups.setdefault(frozenset(ids), (stable_id("SOURCE-OPENING-NETWORK", ids),
                                           {"layer": index.layers[key]}, bounds))
    legacy_ids = {frozenset(ids) for _, _, ids, _ in legacy_groups}
    host_shapes = [shape_of(wall) for wall in walls]
    host_tree = STRtree(host_shapes)
    search = settings["door_host_search_mm"]
    recess = settings["maximum_frame_recess_mm"]
    tolerance = max(.1, index.precision * 2)
    assemblies = []
    for ids, (path, entity, bounds) in groups.items():
        hinted = ids in legacy_ids
        scopes = {graphic_scope(index, key) for key in ids}
        if len(scopes) != 1 or any(elevation is None for _, elevation in scopes):
            continue
        local = [walls[i] for i in sorted(host_tree.query(box(*bounds).buffer(search + recess)))
                 if any(key in index.by_id and graphic_scope(index, key) in scopes
                        for key in walls[i]["source_entity_ids"])]
        rows = _evaluate_graphic_group(index, ids, entity, local, settings, search, recess, tolerance)
        if not rows and not hinted:
            continue
        row = {"id": stable_id("DOOR-ASSEMBLY", ids), "instance_path": path,
               "source_entity_ids": sorted(ids), "source_block": entity.get("dynamic_block_name") or entity.get("block_name"),
               "source_container_entity_id": entity.get("entity_id"), "source_bbox_mm": list(bounds),
               "source_layer": layer_of(entity), "height_status": "source_or_user_dimension_required"}
        if rows:
            row.update(rows)
        else:
            row.update(opening_type="door_or_window", geometry_method="opposite_frame_crosspieces",
                       status="door_geometry_review_required", reason="No complete swing or supported opposite frame pair")
        assemblies.append(row)
    # A block/layer hint may identify only part of a richer cross-layer symbol.
    # Suppress covered fragment proposals, including unhosted arc-only fragments.
    strong = [row for row in assemblies if row.get("clearance_footprint") and row.get("graphic_evidence", {}).get("type_basis")]
    strong_by_source = defaultdict(list)
    for row in strong:
        for key in row["source_entity_ids"]:
            strong_by_source[key].append(row)
    assemblies = [row for row in assemblies if not any(
        other is not row and set(row["source_entity_ids"]) < set(other["source_entity_ids"])
        for other in strong_by_source[min(row["source_entity_ids"])])]
    apply_opening_tags(index, set(index.by_id), assemblies, settings)
    return [row for row in assemblies if row["opening_type"] != "door_or_window"
            or frozenset(row["source_entity_ids"]) in legacy_ids]


def _jamb_bound_swing(frame, arcs, recess):
    """A swing can use transversely drawn jambs as its hinge/strike evidence."""
    axis = frame["axis"]
    span = frame["length_mm"]
    limit = max(20, span * .045)
    singles = []
    pairs = {}
    for key, (hinge, ends, radius) in arcs.items():
        a, b, c = _local(LineString([hinge, *ends]), axis).coords
        side = 0 if abs(a[0]) <= limit else 1 if abs(a[0] - span) <= limit else None
        if side is None or abs(a[1]) > min(recess, frame["frame_depth_mm"] / 2 + limit):
            continue
        target = min((b, c), key=lambda p: abs(p[1] - a[1]))
        if abs(target[1] - a[1]) > limit:
            continue
        reaches_strike = abs(target[0] - span * (1 - side)) <= limit
        station = span * (1 - side) if reaches_strike else span / 2
        leaf = {"axis": [list(axis[side]), list(_world(Point(station, 0), axis).coords[0])],
                "hinge": list(hinge), "source_entity_ids": [key, *frame["source_entity_ids"]],
                "length_mm": radius, "geometry_basis": "quarter_swing_hinge_and_opposite_frame_crosspieces"}
        if reaches_strike:
            singles.append(leaf)
        elif abs(target[0] - span / 2) <= limit:
            pairs[side] = leaf
    if len(pairs) == 2:
        return [pairs[0], pairs[1]]
    return singles[:1]


def _evaluate_graphic_group(index, ids, entity, walls, settings, search, recess, tolerance):
    straight = list(straight_graphics(index, ids))
    frame_lines = [line for _, line in straight]
    swings = swing_axes(index, ids, tolerance=max(2, tolerance),
                        maximum_edge_offset=settings.get("maximum_swing_edge_offset_mm", 100))
    frames = frame_axes(index, ids, walls, tolerance=tolerance, maximum_wall_distance=recess)
    text = " ".join(str(entity.get(key, "")) for key in ("block_name", "dynamic_block_name"))
    # A specialized symbol name supports frame-only sliding/folding doors.
    named = ("sliding_door" if matches(text, ["slide", "sliding", "滑門", "推拉"]) else
             "folding_door" if matches(text, ["fold", "folding", "折門", "摺門"]) else
             "door" if matches(text, DOOR_TERMS) else "door_or_window")
    evaluated = []
    valid_arcs = {key: swing for key in ids if index.by_id[key].get("type") == "ARC"
                  if (swing := quarter_swing(index.by_id[key])) is not None}
    tracks = []
    for _, line in straight:
        if line.length >= 300:
            axis = list(map(list, line.coords))
            graphic = frame_evidence(straight, axis, tolerance)
            if graphic["continuous_frame"]:
                tracks.append({"axis": axis, "length_mm": line.length, "hinge_count": 0, "leaf_matches": [],
                               "track_graphic": graphic})
    for candidate in [*frames, *swings, *tracks]:
        axis = candidate["axis"]
        measured_leaf = bool(candidate["hinge_count"])
        host = host_footprint(axis, walls, frame_lines=frame_lines, search=search, recess=recess,
                              tolerance=tolerance, allow_frame_bearing=not measured_leaf)
        if not host.get("footprint"):
            continue
        gap = host["status"] == "opposite_jamb_faces_resolved" and host["existing_material_overlap_ratio"] <= .05
        graphic = candidate.get("track_graphic") or frame_evidence(straight, axis, tolerance)
        graphic["wall_gap_confirmed"] = gap
        graphic["adjacent_wall_source_entity_ids"] = host["host_source_entity_ids"]
        leaf_matches = candidate["leaf_matches"]
        if not measured_leaf and "frame_depth_mm" in candidate:
            leaf_matches = _jamb_bound_swing(candidate, valid_arcs, recess)
        is_swing = bool(leaf_matches)
        inside = []
        if graphic["continuous_frame"]:
            span = candidate["length_mm"]
            low, high = graphic["track_offsets_mm"][0], graphic["track_offsets_mm"][-1]
            inside = [key for key, (hinge, ends, radius) in sorted(valid_arcs.items())
                      if (radius < span * .8 or radius <= 650)
                      and box(0, low, span, high).buffer(max(tolerance, 10)).covers(_local(Point(hinge), axis))
                      and any(-tolerance <= _local(Point(end), axis).x <= span + tolerance
                              for end in ends)]
        if graphic["continuous_frame"] and (gap or inside):
            graphic.update(type_basis="continuous_parallel_tracks_across_wall_gap" if gap else "casement_swing_within_parallel_glazing_tracks",
                           casement_swing_in_frame=bool(inside), casement_arc_source_entity_ids=inside)
            kind = named if named in {"sliding_door", "folding_door"} and not inside else "window"
            strength = 3
        elif is_swing and (gap or named != "door_or_window"):
            graphic["type_basis"] = "quarter_swing_leaves_with_opposite_jambs" if gap else "quarter_swing_and_named_door_symbol"
            kind = "door"
            strength = 2
        else:
            kind = named
            strength = 1 if named != "door_or_window" else 0
        mode = ("all_swing_leaves_and_arcs" if is_swing else
                "parallel_glazing_tracks" if "track_graphic" in candidate else "opposite_frame_crosspieces")
        span_error = abs(host["span_mm"] - candidate["length_mm"])
        evaluated.append(((-strength, span_error, -len(leaf_matches), -int(measured_leaf), -candidate["length_mm"]),
                          candidate, host, graphic, kind, mode, leaf_matches))
    if not evaluated:
        return None
    _, candidate, host, graphic, kind, mode, leaf_matches = min(evaluated, key=lambda row: row[0])
    return {"opening_type": kind, "geometry_method": mode, "graphic_evidence": graphic,
            "axis_world_mm": candidate["axis"], "leaf_span_mm": candidate["length_mm"],
            "leaf_count": len(leaf_matches) if kind != "window" else 0,
            "leaf_matches": leaf_matches if kind != "window" else [],
            "host_audit": host, "status": "plan_geometry_resolved",
            "clearance_footprint": host["footprint"], "lintel_footprint": host["footprint"],
            "lintel_footprint_basis": host["basis"]}


def canonical_door_assemblies(rows,tolerance=.1):
    """Coincident source versions of one measured wall opening share one cut."""
    rows = list(rows)
    shapes = [shape_of(row["clearance_footprint"]) if row.get("clearance_footprint") else None
              for row in rows]
    tree = STRtree(shapes)
    consumed = set()
    output = []
    for index, (first, shape) in enumerate(zip(rows, shapes)):
        if index in consumed:
            continue
        if shape is None:
            output.append(first)
            continue
        matches_rows = [first]
        if shape.is_empty or tolerance < 0 or math.isnan(tolerance):
            neighbors = ()
        elif math.isinf(tolerance):
            neighbors = range(index + 1, len(rows))
        else:
            xmin, ymin, xmax, ymax = shape.bounds
            # Round the search envelope outward, leaving the original exact
            # Hausdorff and area criteria to decide the match.
            envelope = box(math.nextafter(xmin - tolerance, -math.inf),
                           math.nextafter(ymin - tolerance, -math.inf),
                           math.nextafter(xmax + tolerance, math.inf),
                           math.nextafter(ymax + tolerance, math.inf))
            neighbors = sorted(tree.query(envelope))
        for other in neighbors:
            if other <= index or other in consumed or shapes[other] is None:
                continue
            second = shapes[other]
            if shape.hausdorff_distance(second)<=tolerance and abs(shape.area-second.area)<=tolerance*max(shape.length,second.length):
                matches_rows.append(rows[other])
                consumed.add(other)
        chosen=max(matches_rows,key=lambda r:(r.get("leaf_count",0),r.get("leaf_span_mm",0),r["id"]))
        if len(matches_rows)>1:
            chosen=dict(chosen)
            source_ids=sorted({key for row in matches_rows for key in row["source_entity_ids"]})
            chosen.update(id=stable_id("DOOR-ASSEMBLY",source_ids,shape),source_entity_ids=source_ids,
                          source_instance_paths=sorted({row["instance_path"]for row in matches_rows}),
                          source_container_entity_ids=sorted({row["source_container_entity_id"]for row in matches_rows if row.get("source_container_entity_id")}),
                          coincident_source_assembly_ids=[row["id"]for row in matches_rows],
                          duplicate_source_version_count=len(matches_rows))
        output.append(chosen)
    return output


def cut_wall_plan(walls, doors):
    """Plan-only door cuts; upper wall material remains a separate Z decision."""
    located_doors = [d for d in doors if d.get("clearance_footprint")]
    footprints = [Polygon(d["clearance_footprint"]["outer"]) for d in located_doors]
    tree = STRtree(footprints)
    output=[]
    cuts=[]
    for wall in walls:
        shape=shape_of(wall)
        indices = [i for i in sorted(tree.query(shape)) if shape.intersection(footprints[i]).area > .1]
        indices.sort(key=lambda i: located_doors[i]['id'])
        modifiers = [located_doors[i] for i in indices]
        cut = unary_union([footprints[i] for i in indices])
        remaining=shape.difference(cut)
        for part in sorted(parts(remaining),key=lambda p:p.normalize().wkb_hex):
            part=part.normalize()
            # Parent identity preserves source ownership; the suffix binds the
            # actual fragment independently of GEOS/ring/list enumeration.
            identity=wall['id']+'/door-cut/'+stable_id('DOOR-CUT',[],part).rsplit(':',1)[-1]
            output.append({**wall,"id":identity,"footprint":footprint(part),
                           "area_mm2":part.area,"door_opening_ids":[d["id"]for d in modifiers],
                           "uncut_wall_material_id":wall["id"]})
        if modifiers:
            cuts.append({"wall_id":wall["id"],"door_ids":[d["id"]for d in modifiers],
                         "removed_plan_area_mm2":shape.area-remaining.area,
                         "remaining_opening_overlap_mm2":remaining.intersection(cut).area})
    return output,cuts
