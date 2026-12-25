"""Associate slab marks with source-supported boundaries, then deduplicate cuts."""
from __future__ import annotations

import math
import re
from collections import defaultdict

from shapely import points, set_precision
from shapely.affinity import affine_transform
from shapely.geometry import LineString, MultiPoint, Point, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import encode_polygon as footprint, encode_polygon_parts, polygon_parts as parts, xy
from dwg_semantic.recognition.plan_geometry import dimensions, matches, shape_of, stable_id
from dwg_semantic.recognition.rules import STAIR_LAYER_TERMS


def _marked_proposal_boundaries(index, indices, ids, outline_ids, cells, search):
    """Resolve X graphics against a wall cell or a native outline on this plane."""
    tree = STRtree(cells)
    tolerance = index.precision
    eligible = {i for i in indices if index.line_ids[i] in outline_ids
                and index.by_id[index.line_ids[i]]["type"] in {"LINE", "LWPOLYLINE", "POLYLINE"}
                and index.lines[i].length >= search}
    for i in sorted(eligible):
        first = index.lines[i]
        for j in index.tree.query(first, predicate="crosses"):
            if j <= i or j not in eligible or index.line_ids[i] == index.line_ids[j]:
                continue
            second = index.lines[j]
            hit = first.intersection(second)
            if hit.geom_type != "Point" or not all(.2 <= line.project(hit, normalized=True) <= .8
                                                   for line in (first, second)):
                continue
            quad = MultiPoint([*first.coords, *second.coords]).convex_hull
            if (quad.geom_type != "Polygon" or len(quad.exterior.coords) != 5
                    or quad.minimum_clearance < search * .2):
                continue
            marks = {index.line_ids[i], index.line_ids[j]}
            side_tolerance = max(tolerance, min(search, dimensions(quad)[0] * .04))
            refs = set(index.refs(quad.boundary, ids - marks, tolerance=side_tolerance))
            edges = [index.lines[k] for k in index.tree.query(quad.boundary, predicate="dwithin",
                                                             distance=side_tolerance)
                     if index.line_ids[k] in refs]
            if edges and quad.boundary.difference(unary_union(edges).buffer(side_tolerance)).length <= tolerance:
                yield quad, refs | marks, "crossing_diagonals_and_four_supported_sides"
                continue
            # An X can extend across the jambs of a recess. Use the measured
            # enclosure when both diagonals predominantly cross that cell.
            fits = []
            for match in tree.query(hit, predicate="within"):
                face = cells[match]
                overlap = face.intersection(quad).area
                if overlap >= .7 * quad.area and overlap >= .85 * face.area and all(
                        line.intersection(face).length >= .7 * line.length for line in (first, second)):
                    fits.append((overlap / face.union(quad).area, face))
            if fits:
                _, face = max(fits, key=lambda pair: (pair[0], pair[1].normalize().wkb_hex))
                refs = set(index.refs(face.boundary, ids - marks))
                if refs:
                    yield face, refs | marks, "crossing_diagonals_in_measured_wall_cell"


def penetration_candidates(index, active, extent, automatic, *, source_plane=None,
                           occupied=None, known_outline_ids=frozenset(), slab_boundaries=(),
                           outline_ids=None, column_profiles=(), minimum_stair_width=None,
                           boundary_cells=(), mark_search=0, excluded_source_ids=frozenset()):
    """Inventory source-supported penetrations in the gross slab extent."""
    domain = unary_union([Polygon(part.exterior) for part in parts(extent)])
    tolerance = index.precision
    output = {}
    classified_outlines = STRtree(slab_boundaries)
    prepared_domain = domain.buffer(tolerance)
    columns = STRtree([polygon for _, polygon in column_profiles])

    def is_unmarked_candidate(polygon):
        if outline_ids is not None:
            width, length = dimensions(polygon)
            if width < mark_search or length > 10 * width or (
                    occupied is not None and polygon.intersection(occupied).area > .04 * polygon.area):
                return False
        return (polygon.boundary.intersection(domain.boundary).length <= tolerance
                and (occupied is None or not occupied.covers(polygon))
                and not any(polygon.equals(classified_outlines.geometries[i])
                            for i in classified_outlines.query(polygon)))

    def add(polygon, z, ids, kind, basis, alias=None, locator_only=False):
        if not ids or excluded_source_ids.intersection(ids) or polygon.is_empty or polygon.area <= tolerance**2:
            return
        if source_plane is not None and z is not None and not _same_source_plane(source_plane, z):
            return
        if locator_only:
            if not domain.intersects(polygon):
                return
        elif polygon.difference(prepared_domain).area > tolerance**2:
            return
        # Include nested outlines and trim lines inside a solid column. For a
        # compound footprint, require coverage by that column's actual shape.
        if any(_same_source_plane(column_profiles[i][0], z)
               and polygon.difference(columns.geometries[i]).area <= tolerance * polygon.length
               for i in columns.query(polygon)):
            return
        z = round(z, 6) if z is not None else None
        polygon = set_precision(polygon, tolerance).simplify(0, preserve_topology=True)
        if polygon.is_empty:
            return
        signature = (z, polygon.normalize().wkb_hex)
        row = output.setdefault(signature, {"polygon": polygon, "source_entity_ids": set(),
                                "source_plane_z_mm": z, "kinds": set(), "evidence": set(),
                                "recognition_ids": set(), "locator_only": locator_only})
        row["source_entity_ids"].update(ids)
        row["kinds"].add(kind)
        row["evidence"].add(basis)
        row["locator_only"] &= locator_only
        if alias:
            row["recognition_ids"].add(alias)

    for collection in ("elevator_shafts", "staircase_openings", "bounded_marks", "open_bent_marks",
                       "canonical_symbol_cut_regions", "stair_boundary_review_requests"):
        for row in automatic.get(collection, []):
            if collection == "canonical_symbol_cut_regions" and row.get("source_mark_ids"):
                continue
            locator_only = collection == "stair_boundary_review_requests"
            polygon = box(*row["locator_bounds_mm"]) if locator_only else shape_of(row)
            if locator_only and minimum_stair_width is not None:
                x0, y0, x1, y1 = polygon.bounds
                if min(x1 - x0, y1 - y0) < minimum_stair_width:
                    continue
                matches = [face for face in boundary_cells
                           if polygon.area <= 1.15 * face.area <= 1.8 * polygon.area
                           and polygon.difference(face.buffer(mark_search)).area < .04 * polygon.area]
                if len(matches) == 1:
                    polygon = matches[0]
                    refs = index.refs(polygon.boundary, active)
                    add(polygon, row.get("source_plane_z_mm"), set(refs) | set(row["source_entity_ids"]),
                        "whole_stair_enclosure", "stair_marks_inside_closed_source_wall_cell", row["id"])
                    continue
            add(polygon, row.get("source_plane_z_mm"), row["source_entity_ids"], row.get("kind", collection),
                row.get("boundary_basis", collection), row["id"], locator_only)

    planes = defaultdict(list)
    for i in index.tree.query(domain, predicate="intersects"):
        key = index.line_ids[i]
        plane = index.planes[key]
        if key in active and not plane["nonplanar"]:
            z = round(plane["plane_z_mm"], 6)
            if source_plane is None or _same_source_plane(source_plane, z):
                planes[z].append(int(i))
    for z, indices in sorted(planes.items()):
        ids = {index.line_ids[i] for i in indices}
        outline_sources = ids - known_outline_ids
        if outline_ids is not None:
            outline_sources &= outline_ids
        for key in sorted(outline_sources):
            if index.by_id[key].get("type") not in {"LWPOLYLINE", "POLYLINE", "CIRCLE"}:
                continue
            polygon = _closed_polygon(index, key)
            if polygon is not None and is_unmarked_candidate(polygon):
                add(polygon, z, [key], "enclosed_interior_void", "enclosed_native_outline")
        # Close the search domain with the current slab extent. Exclude
        # classified wall opening graphics and other slab outlines so that
        # their intersections cannot create a new unmarked void.
        network = unary_union([domain.boundary, *[set_precision(index.lines[i], tolerance) for i in indices
                                                  if index.line_ids[i] in outline_sources]])
        for face in polygonize(network):
            for ring in face.interiors:
                polygon = Polygon(ring)
                if outline_ids is not None and len(polygon.simplify(tolerance).exterior.coords) < 5:
                    continue
                if not is_unmarked_candidate(polygon):
                    continue
                boundary_ids = index.refs(ring, outline_sources)
                add(polygon, z, boundary_ids, "enclosed_interior_void", "enclosed_source_boundary_ring")

        if outline_ids is not None:
            for polygon, refs, proof in _marked_proposal_boundaries(
                    index, indices, ids, outline_sources, boundary_cells, mark_search):
                add(polygon, z, refs, "x_marked_penetration", proof)
            continue

        # A true X has four distinct endpoints and a complete source-supported
        # outline. The hull is only a query for the four actual boundary sides.
        plane_indices = set(indices)
        ordered = sorted(plane_indices)
        endpoints = points([point for i in ordered for point in index.lines[i].coords])
        # Each marked corner needs another source segment at that corner. The
        # search radius also covers lattice rounding and the side coverage tolerance.
        touches = index.tree.query(endpoints, predicate="dwithin", distance=3 * tolerance)
        supported = {int(endpoint) for endpoint, neighbor in zip(*touches)
                     if neighbor in plane_indices and neighbor != ordered[endpoint // 2]}
        diagonals = {i for offset, i in enumerate(ordered) if 2 * offset in supported and 2 * offset + 1 in supported}
        for i in sorted(diagonals):
            first = index.lines[i]
            for j in index.tree.query(first, predicate="crosses"):
                if j <= i or j not in diagonals:
                    continue
                second = index.lines[j]
                polygon = MultiPoint([*first.coords, *second.coords]).convex_hull
                if polygon.geom_type != "Polygon" or len(polygon.exterior.coords) != 5:
                    continue
                boundary_ids = set(index.refs(polygon.boundary, ids))
                if not boundary_ids:
                    continue
                boundary = unary_union([set_precision(index.lines[k], tolerance)
                                        for k in index.tree.query(polygon.boundary, predicate="dwithin", distance=tolerance)
                                        if index.line_ids[k] in boundary_ids])
                if polygon.boundary.difference(boundary.buffer(tolerance)).length > tolerance:
                    continue
                add(polygon, z, boundary_ids | {index.line_ids[i], index.line_ids[j]},
                    "x_marked_penetration", "crossing_diagonals_and_four_supported_sides")

    # A recognised exact stair or shaft enclosure supersedes its internal
    # marks/rings. Preserve those source IDs as evidence of the same opening.
    def kind_rank(row):
        if {"elevator_shaft", "whole_stair_enclosure"} & row["kinds"]:
            return 0
        if row["locator_only"]:
            return 1
        if row["kinds"] - {"enclosed_interior_void"}:
            return 2
        return 3

    rows = sorted(output.values(), key=lambda row: (kind_rank(row) if outline_ids is not None else 0,
                                                   -row["polygon"].area, row["polygon"].normalize().wkb_hex))
    merged = []
    for row in rows:
        polygon = row["polygon"]
        def same_opening(prior):
            if not _same_source_plane(prior["source_plane_z_mm"], row["source_plane_z_mm"]):
                return False
            previous = prior["polygon"]
            if {"elevator_shaft", "whole_stair_enclosure"} & prior["kinds"] and previous.covers(polygon):
                return True
            if outline_ids is None or not previous.intersects(polygon):
                return False
            # Near-equal overlapping outlines preserve the more specific
            # semantic boundary. A large room cannot absorb a marked shaft.
            overlap = previous.intersection(polygon).area
            if overlap >= .8 * max(previous.area, polygon.area):
                return True
            if kind_rank(row) == 3 and {"elevator_shaft", "whole_stair_enclosure"} & prior["kinds"]:
                if overlap >= .98 * previous.area and .45 * polygon.area <= previous.area:
                    return True
            return (kind_rank(row) == 3 and kind_rank(prior) < 3
                    and overlap >= .98 * polygon.area)

        enclosure = next((prior for prior in merged if same_opening(prior)), None)
        if enclosure is None:
            merged.append(row)
        else:
            for field in ("source_entity_ids", "recognition_ids", "evidence", "kinds"):
                enclosure[field].update(row[field])
    candidates = []
    for row in merged:
        polygon = row.pop("polygon")
        for field in ("source_entity_ids", "recognition_ids", "evidence", "kinds"):
            row[field] = sorted(row[field])
        kinds = set(row["kinds"])
        kind = ("elevator" if "elevator_shaft" in kinds else
                "stair" if {"whole_stair_enclosure", "stair_boundary_review_requests"} & kinds else
                "void" if kinds == {"enclosed_interior_void"} else "shaft")
        row.update(id=stable_id("SLAB-PENETRATION", [str(row["source_plane_z_mm"])], polygon), kind=kind,
                   footprint=footprint(polygon) if polygon.geom_type == "Polygon" else encode_polygon_parts(polygon),
                   bounds_mm=list(polygon.bounds))
        candidates.append(row)
    return sorted(candidates, key=lambda row: row["id"])


def _same_source_plane(first, second):
    # CAD insertion matrices leave nanometre-scale numerical Z noise. This is
    # not a genuine second plane and must not disable nesting/priority rules.
    if first is None or second is None:
        return first is None and second is None
    return abs(first-second) <= 1e-6


def _closed_polygon(index, key):
    if index.planes[key]["nonplanar"]:
        return None
    e=index.by_id[key]
    lines=index.lines_by_id[key]
    if not lines or not (e.get("closed") or math.dist(lines[0].coords[0],lines[-1].coords[-1])<=index.precision):
        return None
    faces=list(polygonize(unary_union([set_precision(line,index.precision)for line in lines])))
    if len(faces)!=1:
        return None
    return faces[0]


def lift_shafts(index, active):
    candidates=[]
    for key in sorted(active):
        e=index.by_id[key]
        layer=index.layers[key]
        if not matches(layer,["lift","elevator","電梯","电梯","井道"]):
            continue
        if matches(layer,["door","門","门"]):
            continue
        shape=_closed_polygon(index,key)
        if shape is None or shape.area<100000:
            continue
        candidates.append((key,shape,index.planes[key]["plane_z_mm"]))
    unique={}
    for key,shape,z in candidates:
        signature=(round(z,6),shape.normalize().wkb_hex)
        if signature not in unique:
            unique[signature]=[shape,[],z]
        unique[signature][1].append(key)
    output=[]
    for shape,ids,z in unique.values():
        enclosing=[other for other,_,other_z in unique.values()if abs(z-other_z)<1e-6 and other.area>shape.area+index.precision**2 and other.covers(shape)]
        if enclosing:
            continue
        marks=[]
        inside=[]
        for i in index.tree.query(shape):
            i=int(i)
            key=index.line_ids[i]
            if key in ids or key not in active or not matches(index.layers[key],["lift","elevator","電梯","电梯"]):
                continue
            if index.planes[key]["nonplanar"] or abs(index.planes[key]["plane_z_mm"]-z)>1e-6:
                continue
            line=index.lines[i]
            if shape.buffer(index.precision).covers(line):
                inside.append((key,line))
        for number,(key,line)in enumerate(inside):
            a,b=line.coords[0],line.coords[-1]
            if abs(a[0]-b[0])<index.precision or abs(a[1]-b[1])<index.precision:
                continue
            for other_id,other in inside[number+1:]:
                crossing=line.intersection(other)
                if crossing.geom_type=="Point" and shape.contains(crossing) and line.boundary.distance(crossing)>index.precision and other.boundary.distance(crossing)>index.precision:
                    marks.extend([key,other_id])
        output.append({"id":stable_id("LIFT-SHAFT",ids,shape),"kind":"elevator_shaft",
                       "footprint":footprint(shape),"source_entity_ids":sorted(set(ids+marks)),
                       "boundary_source_entity_ids":sorted(ids),"car_mark_source_entity_ids":sorted(set(marks)),
                       "area_mm2":shape.area,"duplicate_boundary_count":len(ids),
                       "source_plane_z_mm":z,
                       "boundary_basis":"entire_source_shaft_enclosure_not_internal_car_or_cross",
                       "status":"opening_candidate_requires_slab_owner","applies_to_system_id":None})
    return output


def _interval_length(intervals,tolerance):
    merged=[]
    for lo,hi in sorted(intervals):
        if merged and lo<=merged[-1][1]+tolerance:
            merged[-1]=(merged[-1][0],max(merged[-1][1],hi))
        else:
            merged.append((lo,hi))
    return sum(b-a for a,b in merged)


def infer_bent_boundary(index, key, active, *, search=100):
    """Use the symbol only to query four real source-supported sides.

    The endpoint rectangle is never accepted on its own. Every resulting edge
    must have positive, nearly complete collinear support in placed CAD leaves.
    """
    e=index.by_id[key]
    if index.planes[key]["nonplanar"]:
        return None
    z=index.planes[key]["plane_z_mm"]
    points=e.get("vertices_world")or e.get("vertices")or[]
    if e.get("closed") or len(points)!=3:
        return None
    a,knee,b=[xy(p)for p in points]
    diagonal=math.dist(a,b)
    if diagonal<200:
        return None
    nearby=index.tree.query(LineString([a,b]).envelope.buffer(search))
    allowed=[]
    for i in nearby:
        i=int(i);identity=index.line_ids[i]
        if identity==key or identity not in active:
            continue
        if index.planes[identity]["nonplanar"] or abs(index.planes[identity]["plane_z_mm"]-z)>1e-6:
            continue
        layer=index.layers[identity]
        if matches(layer,["furn","equipment","ceiling","light","家具","設備","设备","天花"]):
            continue
        allowed.append(i)
    angles={0.0}
    for i in allowed:
        line=index.lines[i]
        if line.length<min(200,diagonal/4):
            continue
        p,q=line.coords[0],line.coords[-1]
        angle=math.atan2(q[1]-p[1],q[0]-p[0])%(math.pi/2)
        angles.add(round(angle,6))
    solutions=[]
    for angle in sorted(angles):
        u=(math.cos(angle),math.sin(angle));n=(-u[1],u[0])
        matrix=[u[0],u[1],n[0],n[1],-a[0]*u[0]-a[1]*u[1],-a[0]*n[0]-a[1]*n[1]]
        local=lambda p:((p[0]-a[0])*u[0]+(p[1]-a[1])*u[1],(p[0]-a[0])*n[0]+(p[1]-a[1])*n[1])
        lb,lk=local(b),local(knee)
        x0,x1=sorted((0,lb[0]));y0,y1=sorted((0,lb[1]))
        if min(x1-x0,y1-y0)<200 or not x0<lk[0]<x1 or not y0<lk[1]<y1:
            continue
        first=(knee[0]-a[0],knee[1]-a[1]);second=(b[0]-knee[0],b[1]-knee[1])
        sine=abs(first[0]*second[1]-first[1]*second[0])/(math.hypot(*first)*math.hypot(*second))
        if sine<math.sin(math.radians(15)):
            continue
        local_lines=[(index.line_ids[i],affine_transform(index.lines[i],matrix))for i in allowed]
        side_audit=[];limits=[]
        for axis,fixed,lo,hi in ((0,y0,x0,x1),(0,y1,x0,x1),(1,x0,y0,y1),(1,x1,y0,y1)):
            bins=defaultdict(list)
            for identity,line in local_lines:
                p,q=line.coords[0],line.coords[-1]
                normal=1-axis
                if abs(p[normal]-q[normal])>index.precision*2:
                    continue
                station=(p[normal]+q[normal])/2
                if abs(station-fixed)>search:
                    continue
                start,end=sorted((p[axis],q[axis]))
                l,r=max(lo,start),min(hi,end)
                if r-l>index.precision:
                    bins[round(station/index.precision)].append((l,r,identity,station))
            supported=[]
            for rows in bins.values():
                coverage=_interval_length([(r[0],r[1])for r in rows],index.precision)
                if coverage>=hi-lo-max(index.precision*4,(hi-lo)*.001):
                    station=sum(r[3]*(r[1]-r[0])for r in rows)/sum(r[1]-r[0]for r in rows)
                    supported.append((abs(station-fixed),station,coverage,sorted({r[2]for r in rows})))
            if not supported:
                break
            error,station,coverage,refs=min(supported,key=lambda row:(row[0],row[1]))
            side_audit.append({"axis":axis,"symbol_station_mm":fixed,"source_station_mm":station,
                               "alignment_mm":station-fixed,"coverage_ratio":min(1,coverage/(hi-lo)),
                               "source_entity_ids":refs})
            limits.append(station)
        if len(side_audit)!=4:
            continue
        bottom,top,left,right=limits
        if not left<right or not bottom<top:
            continue
        local_shape=box(left,bottom,right,top)
        shape=affine_transform(local_shape,[u[0],n[0],u[1],n[1],a[0],a[1]])
        refs=sorted({key,*[identity for side in side_audit for identity in side["source_entity_ids"]]})
        solutions.append((sum(abs(row["alignment_mm"])for row in side_audit),shape,refs,side_audit))
    if not solutions:
        return None
    error,shape,refs,audit=min(solutions,key=lambda row:row[0])
    return {"id":stable_id("BENT-OPENING",refs,shape),"kind":"bent_slab_mark",
            "footprint":footprint(shape),"source_entity_ids":refs,"symbol_source_entity_ids":[key],
            "area_mm2":shape.area,"side_support_audit":audit,
            "source_plane_z_mm":z,
            "boundary_basis":"four_source_supported_sides_queried_by_open_bent_mark",
            "status":"opening_candidate_requires_slab_owner","applies_to_system_id":None}


def canonical_openings(rows,precision):
    """Overlapping/nested marks identify one cut, with all provenance retained."""
    output=[]
    pending=list(rows)
    while pending:
        cluster=[pending.pop(0)]
        shape=shape_of(cluster[0])
        changed=True
        while changed:
            changed=False
            for row in list(pending):
                if not _same_source_plane(row.get("source_plane_z_mm"), cluster[0].get("source_plane_z_mm")):
                    continue
                other=shape_of(row)
                if shape.intersection(other).area>precision**2:
                    shape=shape.union(other);cluster.append(row);pending.remove(row);changed=True
        for part in parts(shape):
            members=[r for r in cluster if part.intersection(shape_of(r)).area>precision**2]
            refs=sorted({key for row in members for key in row["source_entity_ids"]})
            output.append({"id":stable_id("SLAB-CUT",refs,part),"footprint":footprint(part),
                           "area_mm2":part.area,"source_entity_ids":refs,"source_mark_ids":[r["id"]for r in members],
                           "kinds":sorted({r["kind"]for r in members}),"applies_to_system_id":None,
                           "source_plane_z_mm":members[0].get("source_plane_z_mm"),
                           "status":"plan_opening_candidate_owner_and_elevation_independent"})
    return output


def recognize_slab_openings(index, active, settings, legacy_review=None,*,slab_decisions=None, wall_context=None, door_context=None):
    config=(slab_decisions or{}).get("slabs",slab_decisions or{})
    overrides=config.get("region_overrides",{})
    explicit_non_openings=[]
    decision_issues=[]
    def apply_explicit(rows):
        from dwg_semantic.recognition.slab_rules import _region_decision
        accepted=[]
        for row in rows:
            exact_ids=row.get("symbol_source_entity_ids",row.get("boundary_source_entity_ids",[]))
            polygon=shape_of(row)
            associated=[]
            for note in (legacy_review or{}).get("annotations",[]):
                position=note.get("position_mm")
                heads=[line.get("start_world")for line in note.get("leader_lines",[])]
                if (position and polygon.covers(Point(position)))or any(isinstance(p,dict)and "x"in p and "y"in p
                    and polygon.covers(Point(p["x"],p["y"]))for p in heads):
                    associated.append(note)
            decision=_region_decision(row["id"],[{"source_entity_ids":exact_ids}],associated,overrides)
            row["effective_decision"]=decision
            if decision["basis"]!="authorized_bounded_mark_default":
                row["explicit_decision"]=decision
            if decision["action"]!="opening":
                explicit_non_openings.append(row)
                continue
            accepted.append(row)
        return accepted
    shafts=lift_shafts(index,active)
    closed=[]
    for row in (legacy_review or {}).get("region_candidates",[]):
        if row.get("default_decision",{}).get("action")!="opening":
            if row.get("default_decision",{}).get("basis")in{"explicit_source_entity_override","explicit_no_opening_note","explicit_lowered_slab_note","invalid_or_conflicting_explicit_override","explicit_annotation_conflict"}:
                explicit_non_openings.append({"id":row["id"],"kind":"bounded_slab_mark",
                    "source_entity_ids":row["source_entity_ids"],"footprint":{"outer":row["outer"],"holes":[]},
                    "source_plane_z_mm":row.get("source_plane_z_mm"),
                    "explicit_decision":row["default_decision"]})
            continue
        shape=Polygon(row["outer"])
        closed.append({"id":row["id"],"kind":"bounded_slab_mark","footprint":footprint(shape),
                       "source_entity_ids":row["source_entity_ids"],"area_mm2":shape.area,
                       "effective_decision":row["default_decision"],
                       "source_plane_z_mm":row.get("source_plane_z_mm"),
                       "symbol_source_entity_ids":sorted({key for symbol in row.get("symbols",[])for key in symbol["source_entity_ids"]}),
                       "status":"opening_candidate_requires_slab_owner","applies_to_system_id":None})
    bent=[];unresolved=[]
    for key in sorted(active):
        e=index.by_id[key]
        if e.get("type")not in{"LWPOLYLINE","POLYLINE"} or e.get("closed"):
            continue
        if not matches(index.layers[key],settings.get("slab_mark_layer_terms",["surface","slab","opening","樓板","楼板","開口","开口"])):
            continue
        points=e.get("vertices_world")or e.get("vertices")or[]
        if len(points)!=3:
            continue
        found=infer_bent_boundary(index,key,active,search=settings["symbol_boundary_search_mm"])
        if found:
            if any(_same_source_plane(row.get("source_plane_z_mm"),found.get("source_plane_z_mm")) and shape_of(row).covers(shape_of(found))for row in closed):
                unresolved.append({"source_entity_ids":[key],"status":"covered_by_existing_bounded_symbol"})
            else:
                bent.append(found)
        else:
            unresolved.append({"source_entity_ids":[key],"status":"symbol_boundary_review_required",
                               "reason":"Open three-point path has no complete source-supported opening boundary"})
    shafts=apply_explicit(shafts)
    bent=apply_explicit(bent)
    def priority(row):
        decision=row.get("effective_decision",row.get("explicit_decision",{}))
        return (3 if decision.get("basis")=="explicit_source_entity_override" else
                2 if decision.get("basis")not in{None,"authorized_bounded_mark_default"}else 1)
    def respect_protected_regions(rows):
        kept=[]
        for row in rows:
            original=shape_of(row)
            same_plane=[region for region in explicit_non_openings if _same_source_plane(region.get("source_plane_z_mm"),row.get("source_plane_z_mm"))]
            conflicts=[region for region in same_plane if priority(region)==priority(row)
                       and original.intersection(shape_of(region)).area>index.precision**2]
            if conflicts:
                decision_issues.append({"code":"equal_priority_slab_region_decision_conflict","opening_mark_id":row["id"],
                    "source_entity_ids":sorted(set(row["source_entity_ids"])|{key for region in conflicts for key in region["source_entity_ids"]}),
                    "protected_region_ids":[region["id"]for region in conflicts]})
                continue
            protections=[region for region in same_plane if priority(region)>priority(row)
                         and original.intersection(shape_of(region)).area>index.precision**2]
            if not protections:
                kept.append(row)
                continue
            remaining=original.difference(unary_union([shape_of(region)for region in protections]))
            proof={"source_entity_ids":row["source_entity_ids"],"status":"default_cut_suppressed_by_higher_priority_retained_or_lowered_region",
                   "protected_region_ids":[region["id"]for region in protections],"suppressed_area_mm2":original.area-remaining.area}
            unresolved.append(proof)
            for part in parts(remaining):
                kept.append({**row,"id":stable_id("SLAB-MARK-REMAINDER",row["source_entity_ids"],part),
                             "footprint":footprint(part),"area_mm2":part.area,"priority_clip_audit":proof})
        return kept
    shafts=respect_protected_regions(shafts)
    closed=respect_protected_regions(closed)
    bent=respect_protected_regions(bent)
    canonical=canonical_openings(closed+bent,index.precision)
    stair_ids={key for key in active if matches(index.layers[key],STAIR_LAYER_TERMS)and index.lines_by_id[key]}
    stair_planes=defaultdict(set)
    stair_regions=[]
    for key in sorted(stair_ids):
        plane=index.planes[key]
        if plane['nonplanar']:
            stair_regions.append({'id':stable_id('STAIR-REVIEW',[key]),'source_entity_ids':[key],
                'source_plane_z_mm':None,'source_z_range_mm':plane['z_range_mm'],
                'locator_bounds_mm':list(unary_union(index.lines_by_id[key]).bounds),
                'status':'nonplanar_stair_source_requires_projection_evidence',
                'required_scope':'entire_enclosure_including_landings','automatically_subtracted':False})
        else:
            stair_planes[plane['plane_z_mm']].add(key)
    for z,plane_ids in sorted(stair_planes.items()):
        stair_lines=[line for key in plane_ids for line in index.lines_by_id[key]]
        # This buffer clusters source marks only; its envelope is a locator,
        # never a slab cut boundary. One native polyline may contain a complete
        # flight: counting placed objects cannot establish stair completeness.
        zones=parts(unary_union([line.buffer(100)for line in stair_lines]))
        for zone in zones:
            ids=sorted({key for key in plane_ids if any(line.intersects(zone)for line in index.lines_by_id[key])})
            stair_regions.append({"id":stable_id("STAIR-REVIEW",ids),"source_entity_ids":ids,
                                  'source_plane_z_mm':z,
                                  "locator_bounds_mm":list(unary_union([line for key in ids for line in index.lines_by_id[key]]).bounds),
                                  "status":"exact_stair_enclosure_boundary_and_slab_owner_require_review",
                                  'required_scope':'entire_enclosure_including_landings',
                                  "automatically_subtracted":False})
    stair_openings=[]
    if stair_regions and wall_context:
        # Closing an actual, measured door throat is a semantic boundary, not
        # an invented rectangle around the stair symbol. Enclosed free cells
        # include landings but exclude adjacent lobbies separated by walls.
        def context_plane(row):
            ids=[key for key in row.get('source_entity_ids',[])if key in index.planes and index.lines_by_id[key]]
            if ids:
                if any(index.planes[key]['nonplanar']for key in ids):
                    return None
                values=[index.planes[key]['plane_z_mm']for key in ids]
                return values[0]if max(values)-min(values)<=1e-6 else None
            value=row.get('source_plane_z_mm')
            return value if isinstance(value,(int,float))and not isinstance(value,bool)and math.isfinite(value)else None
        contexts={}
        def plane_cells(z):
            if z not in contexts:
                wall_rows=[row for row in wall_context if context_plane(row)is not None and abs(context_plane(row)-z)<=1e-6]
                door_rows=[row for row in (door_context or[])if row.get('status')=='plan_geometry_resolved'
                           and row.get('clearance_footprint')and context_plane(row)is not None
                           and abs(context_plane(row)-z)<=1e-6]
                material=unary_union([shape_of(row)for row in wall_rows]+
                                     [shape_of(row['clearance_footprint'])for row in door_rows])
                cells=list(polygonize(unary_union([row.boundary for row in parts(material)])))
                free=[row for row in cells if row.area>settings['minimum_material_area_mm2']
                      and row.intersection(material).area<=max(.001,index.precision*row.length)]
                contexts[z]=(free,wall_rows,door_rows)
            return contexts[z]
        unresolved_stairs=[]
        enclosures={}
        for region in stair_regions:
            z=region.get('source_plane_z_mm')
            if z is None:
                unresolved_stairs.append(region)
                continue
            free_cells,wall_rows,door_rows=plane_cells(z)
            lines=[line for key in region['source_entity_ids']for line in index.lines_by_id[key]]
            total=sum(line.length for line in lines)
            # A source-bound, explicitly reviewed symbol-membership tolerance
            # may accommodate drafting overhang into an actual wall. It NEVER
            # buffers the opening: the selected, unchanged free cell is cut.
            mark_tolerance=max(index.precision,settings.get('stair_mark_boundary_tolerance_mm',0))
            choices=[cell for cell in free_cells if sum(line.intersection(cell.buffer(mark_tolerance)).length for line in lines)
                     >=total*.99]
            if len(choices)!=1:
                unresolved_stairs.append({**region,'required_scope':'entire_enclosure_including_landings',
                    'reason':'source_wall_and_measured_door_throats_do_not_prove_one_complete_stair_enclosure'})
                continue
            cell=choices[0]
            same_plane={key for key in active if not index.planes[key]['nonplanar']
                        and abs(index.planes[key]['plane_z_mm']-z)<=1e-6}
            boundary_sources=set(index.refs(cell.boundary,same_plane))
            for wall in wall_rows:
                if shape_of(wall).boundary.intersection(cell.boundary).length>index.precision:
                    boundary_sources.update(wall['source_entity_ids'])
            threshold_ids=[]
            for door in door_rows:
                if door.get('clearance_footprint') and shape_of(door['clearance_footprint']).boundary.intersection(cell.boundary).length>index.precision:
                    boundary_sources.update(door['source_entity_ids']);threshold_ids.append(door['id'])
            signature=(z,cell.normalize().wkb_hex)
            if signature not in enclosures:
                enclosures[signature]={'shape':cell,'marks':set(),'boundary':set(),'thresholds':set(),
                                      'mark_tolerance':mark_tolerance,'mark_overhang':0.}
            enclosure=enclosures[signature]
            enclosure['marks'].update(region['source_entity_ids'])
            enclosure['boundary'].update(boundary_sources)
            enclosure['thresholds'].update(threshold_ids)
            enclosure['mark_overhang']=max(enclosure['mark_overhang'],
                max((Point(p).distance(cell)for line in lines for p in line.coords),default=0))
        for (z,_),enclosure in sorted(enclosures.items()):
            cell=enclosure['shape']
            refs=sorted(enclosure['boundary']|enclosure['marks'])
            stair_openings.append({'id':stable_id('STAIR-ENCLOSURE',refs,cell),'kind':'whole_stair_enclosure',
                'footprint':footprint(cell),'area_mm2':cell.area,'source_entity_ids':refs,
                'source_plane_z_mm':z,
                'stair_mark_source_entity_ids':sorted(enclosure['marks']),
                'boundary_source_entity_ids':sorted(enclosure['boundary']),
                'door_threshold_candidate_ids':sorted(enclosure['thresholds']),
                'mark_membership_tolerance_mm':enclosure['mark_tolerance'],
                'maximum_mark_vertex_outside_cell_mm':enclosure['mark_overhang'],
                'includes_landings':True,'boundary_basis':'actual_enclosed_wall_inner_faces_and_measured_door_throats_not_symbol_bbox',
                'status':'opening_candidate_requires_slab_owner','applies_to_system_id':None})
        stair_regions=unresolved_stairs
    return {"elevator_shafts":shafts,"bounded_marks":closed,"open_bent_marks":bent,
            "canonical_symbol_cut_regions":canonical,"unresolved_or_covered_marks":unresolved,
            "explicit_non_opening_regions":explicit_non_openings,
            "decision_issues":decision_issues,
            "staircase_openings":stair_openings,
            "stair_boundary_review_requests":stair_regions,
            "counts":{"elevator_shafts":len(shafts),"bounded_symbol_marks":len(closed),"open_bent_marks":len(bent),
                      "canonical_symbol_cut_regions":len(canonical),"staircase_openings":len(stair_openings),"stair_boundary_review_requests":len(stair_regions)},
            "floor_owner_status":"bind_each_opening_to_the_actual_slab_system_before_solid_subtraction"}
