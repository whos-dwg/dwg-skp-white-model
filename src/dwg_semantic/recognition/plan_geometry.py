"""Source-preserving planar topology shared by the semantic recognizers.

Nothing in this module approves a footprint or changes a DWG.  In particular,
Z-separated linework is never pooled into one polygonization network.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict

from shapely import get_coordinates, get_num_coordinates, linestrings, points, set_precision, snap
from shapely.affinity import affine_transform, translate
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiLineString,
    MultiPoint,
    Point,
    Polygon,
    box,
)
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from dwg_semantic.core.primitives import (
    encode_polygon as footprint,
    layer_of,
    polygon_parts as parts,
    source_plane,
    xy,
)
from dwg_semantic.recognition.source_geometry import entity_segments


def stable_id(prefix, sources, geometry=None):
    value = [sorted(set(sources)), geometry.normalize().wkb_hex if geometry is not None else None]
    return prefix + ":" + hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:20]


def matches(value, terms):
    # One interpretation for classification and topology, including explicit
    # glob: profile patterns.
    from dwg_semantic.recognition.rules import _matches_layer
    return _matches_layer(value, tuple(terms))


def shape_of(record):
    value = record.get("footprint", record)
    from dwg_semantic.core.pure_preparation import prepared
    rings = [value['outer'], value.get('holes', [])]
    return prepared('polygon', rings, lambda:Polygon(*rings), units=lambda _:1)


def geometry_in_axis_frame(shape, axis):
    a, b = axis
    length = math.dist(a, b)
    u = ((b[0]-a[0])/length, (b[1]-a[1])/length)
    n = (-u[1], u[0])
    return affine_transform(shape, [u[0], u[1], n[0], n[1], -a[0]*u[0]-a[1]*u[1], -a[0]*n[0]-a[1]*n[1]])


def dimensions(polygon):
    center=polygon.centroid
    local=translate(polygon,xoff=-center.x,yoff=-center.y)
    ring = list(local.minimum_rotated_rectangle.exterior.coords)
    lengths = [math.dist(a, b) for a, b in zip(ring, ring[1:])]
    return min(lengths), max(lengths)


def entity_lines(entity, error=1.0):
    from dwg_semantic.core.pure_preparation import prepared
    return list(prepared('source_lines', [entity, error],
        lambda:tuple(LineString([s.p1, s.p2]) for s in entity_segments(entity, max_curve_error_mm=error) if s.length > 1e-9), units=len))


def node_linework(lines,precision):
    """Snap the whole network to common endpoint nodes before grid rounding.

    Rounding each diagonal segment independently can move a T endpoint off the
    line it met. Shared endpoint targets are inserted into all incident lines
    first, preserving that topology while keeping the displacement measured.
    """
    if not lines:
        return GeometryCollection()
    targets=sorted({(round(p[0]/precision)*precision,round(p[1]/precision)*precision)
                    for line in lines for p in(line.coords[0],line.coords[-1])})
    tolerance = precision * 1.01
    if len(lines) * len(targets) < 1_000_000:
        common = snap(MultiLineString(lines), MultiPoint(targets), tolerance)
    else:
        common = _snap_local_targets(lines, targets, tolerance)
    return unary_union(set_precision(unary_union(common),precision))


def _snap_local_targets(lines, targets, tolerance):
    """Keep complete tolerance-connected coordinate runs for each input line."""
    def bands(axis):
        coordinates = sorted({point[axis] for point in targets})
        starts, ends = [coordinates[0]], []
        for first, second in zip(coordinates, coordinates[1:]):
            if second - first > tolerance:
                starts.append(second)
                ends.append(first)
        return starts, [*ends, coordinates[-1]]

    def target_extent(low, high, starts, ends):
        first = bisect_left(ends, math.nextafter(low - tolerance, -math.inf))
        last = bisect_right(starts, math.nextafter(high + tolerance, math.inf)) - 1
        return (starts[first], ends[last]) if first <= last else None

    x_bands, y_bands = bands(0), bands(1)
    target_tree = STRtree(points(targets))
    snapped = []
    for line in lines:
        x0, y0, x1, y1 = line.bounds
        x_extent = target_extent(x0, x1, *x_bands)
        y_extent = target_extent(y0, y1, *y_bands)
        if x_extent is None or y_extent is None:
            snapped.append(line)
            continue
        # GEOS can snap a moved vertex or segment again. Complete bands keep
        # all reachable targets even when they lie outside the original bbox.
        neighbors = sorted(target_tree.query(box(x_extent[0], y_extent[0], x_extent[1], y_extent[1])))
        snapped.append(snap(line, MultiPoint([targets[i] for i in neighbors]), tolerance) if neighbors else line)
    return MultiLineString(snapped)


def _linework_displacement(raw, snapped):
    """Symmetric discrete Hausdorff distance using the same XY vertices as GEOS."""
    if snapped.is_empty:
        return 0.0
    line_types = {'LineString', 'MultiLineString'}
    if (raw.geom_type not in line_types or snapped.geom_type not in line_types or
            get_num_coordinates(raw) * get_num_coordinates(snapped) < 1_000_000):
        return raw.hausdorff_distance(snapped)

    def directed(vertices, linework):
        tree = STRtree(parts(linework, 'LineString'))
        _, distances = tree.query_nearest(points(get_coordinates(vertices)), return_distance=True,
                                          all_matches=False)
        return float(distances.max())

    return max(directed(raw, snapped), directed(snapped, raw))


def hatch_profiles(entity, precision=.01):
    """Use true native loops; External loops may be disjoint, not holes."""
    if entity.get("boundary_truncated"):
        return [], [{"reason": "native_hatch_boundary_truncated",
                     "loop_count": entity["loop_count"],
                     "extracted_loop_count": entity["extracted_loop_count"]}]
    loops = []
    failures = []
    for index, loop in enumerate(entity.get("boundary_loops", [])):
        if not loop.get("supported"):
            failures.append({"loop_index": index, "reason": "unsupported_native_hatch_curve"})
            continue
        if loop.get("vertices_world") or loop.get("vertices"):
            edges = entity_lines({"type": "LWPOLYLINE", "closed": True,
                                  "vertices": loop.get("vertices_world") or loop["vertices"],
                                  "bulges": loop.get("bulges", [])})
        else:
            edges = []
            for curve in loop.get("curves", []):
                points = [xy(p) for p in curve.get("curve_points_world", curve.get("curve_points", []))]
                edges += [LineString([a, b]) for a, b in zip(points, points[1:]) if a != b]
        faces = list(polygonize(node_linework(edges,precision))) if edges else []
        if not faces:
            failures.append({"loop_index": index, "reason": "native_loop_does_not_close_at_precision"})
        for face in faces:
            loops.append({"loop_index": index, "loop_type": loop.get("loop_type"), "shape": face})
    # Native External flags are not an instruction to merge disjoint loops,
    # nor to fill an enclosed inner loop. Preserve the even/odd loop topology.
    output=[]
    for row in loops:
        shape=row["shape"]
        enclosing=[other for other in loops if other is not row and other["shape"].area>shape.area+precision**2
                   and other["shape"].covers(shape)]
        if len(enclosing)%2:
            continue
        children=[other for other in loops if other["shape"].area<shape.area-precision**2 and shape.covers(other["shape"])
                  and not any(middle is not row and middle is not other and middle["shape"].area<shape.area-precision**2
                              and middle["shape"].area>other["shape"].area+precision**2
                              and shape.covers(middle["shape"])and middle["shape"].covers(other["shape"])
                              for middle in loops)]
        material=shape.difference(unary_union([child["shape"]for child in children]))
        for profile in parts(material):
            output.append({"loop_index":row["loop_index"],"loop_type":row["loop_type"],
                           "inner_loop_indices":[child["loop_index"]for child in children],"footprint":footprint(profile)})
    return output, failures


def _aligned_span(segment, edge, tolerance):
    """Project the common tangent extent onto the source segment."""
    start, end = segment.coords
    first, last = edge.coords
    length = segment.length
    ux, uy = (end[0]-start[0])/length, (end[1]-start[1])/length
    offsets = [(point[0]-start[0], point[1]-start[1]) for point in (first, last)]
    (a, da), (b, db) = sorted((x*ux+y*uy, -x*uy+y*ux) for x, y in offsets)
    lo, hi = max(0, a), min(length, b)
    if hi <= lo:
        return None
    # Permit grid-rounding error over the shorter edge, with an independent
    # angle limit so short chords cannot turn transverse contacts into support.
    sine = abs(db-da)/edge.length
    if sine > min(.25, 2*tolerance/min(length, edge.length)):
        return None
    # Check the entire common projection before any distance clipping.
    slope = (db-da)/(b-a)
    if max(abs(da+(lo-a)*slope), abs(da+(hi-a)*slope)) > tolerance:
        return None
    return lo, hi


class SourceIndex:
    def __init__(self, document, *, precision=.01, curve_error=1.0, include_planes=True, line_source_ids=None):
        from dwg_semantic.recognition.source_entities import entity_key, model_entities
        self.precision = precision
        self.entities = model_entities(document)
        self.by_id = {entity_key(e): e for e in self.entities}
        self.normalization_audits = []
        self._common_arrangement = None
        from dwg_semantic.core.pure_preparation import prepared
        from copy import deepcopy
        intake = document.get('intake', {})
        # The DWG SHA can remain unchanged after normalized records are edited.
        unit_context = tuple(intake.get(key) for key in ('units', 'input_units', 'scale_to_mm'))
        line_source_ids = tuple(sorted(line_source_ids)) if line_source_ids is not None else None
        source_inputs = (self.entities, unit_context, precision, curve_error, include_planes, line_source_ids)
        base=prepared('source_index', source_inputs,
                      lambda:self._prepare_source_index(curve_error, include_planes, line_source_ids), units=lambda _:1)
        self.layers = dict(base['layers'])
        self.planes = {key: {**plane, 'z_range_mm': list(plane['z_range_mm']),
                             'polyline_kind': deepcopy(plane['polyline_kind'])}
                       for key, plane in base['planes'].items()}
        self.geometry_errors=deepcopy(base['errors'])
        self.lines_by_id={key:list(lines)for key,lines in base['lines_by_id'].items()}
        self.lines=list(base['lines']);self.line_ids=list(base['line_ids']);self.tree=base['tree']
        self.containers = {}
        for e in [*document.get("entities", []), *document.get("resolved_instances", [])]:
            if e.get("type") not in {"INSERT", "BLOCK_REFERENCE"}:
                continue
            if e.get("owner_block") != "*Model_Space" and e.get("root_space") != "*Model_Space":
                continue
            path = str(e.get("instance_path") or e.get("handle") or "")
            self.containers[path] = e

    def _prepare_source_index(self, curve_error, include_planes, line_source_ids):
        counts = {}
        coordinates = []
        errors = []
        line_source_ids = set(line_source_ids) if line_source_ids is not None else self.by_id.keys()
        for key,e in self.by_id.items():
            if key not in line_source_ids:
                continue
            try:
                edges = [(s.p1, s.p2) for s in entity_segments(e, max_curve_error_mm=curve_error) if s.length > 1e-9]
            except (KeyError,TypeError,ValueError,OverflowError) as error:
                edges = []
                errors.append({"source_entity_ids":[key],"reason":str(error)})
            counts[key] = len(edges)
            coordinates.extend(edges)
        lines = tuple(linestrings(coordinates)) if coordinates else ()
        lines_by_id = {}
        offset = 0
        for key, count in counts.items():
            lines_by_id[key] = lines[offset:offset + count]
            offset += count
        tree=STRtree(lines)
        tree.geometries.flags.writeable=False
        return {'layers':{key:layer_of(e)for key,e in self.by_id.items()},
                'planes':{key:source_plane(e)for key,e in self.by_id.items()} if include_planes else {},
                'lines_by_id':lines_by_id,'lines':lines,
                'line_ids':tuple(key for key, edges in lines_by_id.items() for _ in edges), 'tree':tree,'errors':errors}

    def ancestors(self, entity):
        path = str(entity.get("instance_path") or "")
        return [(part, self.containers[part]) for count in range(1, len(path.split("/"))+1)
                if (part := "/".join(path.split("/")[:count])) in self.containers]

    def named_system(self, entity, terms):
        for path, ancestor in self.ancestors(entity):
            text = " ".join(str(ancestor.get(key, "")) for key in ("block_name", "dynamic_block_name", "original_layer", "layer"))
            if matches(text, terms):
                return path
        if matches(str(entity.get("source_block", "")), terms):
            return str(entity.get("instance_path") or entity.get("source_block"))
        return None

    def refs(self, boundary, allowed=None, tolerance=None):
        tolerance = self.precision*1.5 if tolerance is None else tolerance
        # Linear rings are not LineStrings in Shapely's type hierarchy.
        edges = [LineString([a, b]) for kind in ('LineString', 'LinearRing')
                 for line in parts(boundary, kind)
                 for a, b in zip(line.coords, list(line.coords)[1:]) if a != b]
        if not edges:
            return []
        edge_tree = STRtree(edges)
        minimum = max(self.precision, 1e-6)
        result = set()
        for i in self.tree.query(boundary, predicate='dwithin', distance=tolerance):
            key = self.line_ids[i]
            if key in result or (allowed is not None and key not in allowed):
                continue
            segment = self.lines[i]
            if segment.length <= minimum:
                continue
            spans = sorted(span for j in edge_tree.query(segment, predicate='dwithin', distance=tolerance)
                           if (span := _aligned_span(segment, edges[j], tolerance)) is not None)
            length = end = 0.0
            for lo, hi in spans:
                length += max(0, hi-max(lo, end))
                end = max(end, hi)
            if length > minimum:
                result.add(key)
        return sorted(result)

    def repair_refs(self, repair, allowed):
        """Return native lines incident to the endpoints of a proposed gap repair."""
        return sorted({self.line_ids[i] for point in repair.coords
                       for i in self.tree.query(Point(point), predicate='dwithin', distance=self.precision)
                       if self.line_ids[i] in allowed})

    def polygons(self, ids, *, precision=None, repairs=()):
        precision = self.precision if precision is None else precision
        lines = [line for key in sorted(ids) for line in self.lines_by_id[key]]+list(repairs)
        if not lines:
            return []
        if self._common_arrangement is not None:
            arrangement=self._common_arrangement
            if precision!=arrangement.precision:
                raise ValueError('Source polygons cannot change an active common precision contract')
            missing=[key for key in ids if any(f'native:{key}:{i}'not in arrangement.routes
                     for i in range(len(self.lines_by_id[key])))]
            if missing:raise ValueError('Common arrangement lacks current source polygon dependencies: '+str(sorted(missing)))
            shared=[arrangement.line(f'native:{key}:{i}')for key in sorted(ids)
                    for i in range(len(self.lines_by_id[key]))]
            # Closure rings here are already common-arrangement output. Any
            # extra repair remains an explicit producer input and is audited.
            network=node_linework(shared+list(repairs),precision)
            if any(line.difference(arrangement.geometry).length>0 for line in shared):
                raise ValueError('Source-to-chain mapping is outside the actual common graph')
        else:
            network=node_linework(lines,precision)
        raw=unary_union(lines)
        displacement=_linework_displacement(raw, network)
        self.normalization_audits.append({"source_entity_ids":sorted(ids),"line_count":len(lines),
                                          "method":"shared_endpoint_nodes_then_whole_network_precision",
                                          "precision_mm":precision,"measured_hausdorff_mm":displacement})
        return list(polygonize(network))


def active_plan_ids(index,classification):
    domains=(classification or {}).get("audits",{}).get("plan_domains",[])
    domain=unary_union([box(row["bbox"]["min"]["x"],row["bbox"]["min"]["y"],
                            row["bbox"]["max"]["x"],row["bbox"]["max"]["y"])for row in domains])
    if domain.is_empty:
        return set(index.by_id)
    active=set()
    for key,entity in index.by_id.items():
        ext=entity.get("world_extents")or entity.get("local_extents")
        if any(line.intersects(domain)for line in index.lines_by_id[key])or(ext and box(ext["min"]["x"],ext["min"]["y"],ext["max"]["x"],ext["max"]["y"]).intersects(domain)):
            active.add(key)
    return active


def topology_faces(index, ids, *, max_inradius=375, max_hydraulic_width=700, min_area=5000):
    """Preserve holes before any width-based face selection.

    Fully enclosed cells in a connected wall network are voids. A cell touching
    the outer perimeter is a material candidate only when its shape has wall
    width evidence. Closed room loops remain unresolved rather than filled.
    """
    faces = [p for p in index.polygons(ids) if p.is_valid and p.area >= min_area]
    gross = unary_union([Polygon(face.exterior) for face in faces])
    gross_parts = parts(gross)
    def inradius(face):
        lo, hi = 0.0, max(face.bounds[2]-face.bounds[0], face.bounds[3]-face.bounds[1])
        for _ in range(18):
            mid = (lo+hi)/2
            if face.buffer(-mid).is_empty:
                hi = mid
            else:
                lo = mid
        return (lo+hi)/2
    radii = {id(face): inradius(face) for face in faces}
    exposed_radii = {}
    for gross_part in gross_parts:
        exterior_cells = [f for f in faces if gross_part.covers(f.representative_point())
                          and f.exterior.intersection(gross_part.exterior.buffer(index.precision*1.5)).length > index.precision*2]
        exposed_radii[id(gross_part)] = max((radii[id(f)] for f in exterior_cells), default=0)
    material, voids, unresolved = [], [], []
    for face in faces:
        exterior_contact = face.exterior.intersection(gross.boundary.buffer(index.precision*1.5)).length
        enclosed = exterior_contact <= index.precision*2
        nesting_depth = sum(Polygon(ring).covers(face.representative_point()) for other in faces
                            if other is not face for ring in other.interiors)
        explicitly_inner = nesting_depth%2==1
        explicit_island = nesting_depth>0 and nesting_depth%2==0
        width = 2*face.area/face.length
        owner = next((g for g in gross_parts if g.covers(face.representative_point())), None)
        material_radius = exposed_radii.get(id(owner), 0)
        evidence = {"source_entity_ids": index.refs(face.boundary, set(ids)), "footprint": footprint(face),
                    "area_mm2": face.area, "hydraulic_width_mm": width,
                    "exterior_contact_mm": exterior_contact, "inradius_mm": radii[id(face)],
                    "exterior_material_inradius_mm": material_radius,"closed_loop_nesting_depth":nesting_depth}
        is_void = explicitly_inner or (not explicit_island and enclosed and radii[id(face)] > material_radius+index.precision*2)
        if is_void:
            voids.append({**evidence, "reason": "inner_cell_enclosed_by_wall_boundary", "slab_opening_status": "independent_semantic_decision_required"})
        elif explicit_island or face.interiors or (face.buffer(-max_inradius).is_empty and width <= max_hydraulic_width):
            material.append({**evidence, "reason": "outer_minus_inner_wall_topology" if face.interiors else "bounded_wall_width_evidence"})
        else:
            unresolved.append({**evidence, "reason": "closed_face_has_no_wall_width_evidence"})
    # A polygonizer returns adjacent cells separately. Subtract the enclosing
    # void cells before union, so union can never refill an internal shaft.
    void_shape = unary_union([shape_of(v) for v in voids])
    material_shape = unary_union([shape_of(m) for m in material]).difference(void_shape)
    return material_shape, voids, unresolved


def collinear_gap_repairs(lines, maximum_gap, precision, *, minimum_source_length=0):
    """Propose only forward collinear endpoint-to-source connections."""
    if maximum_gap <= 0:
        return []
    tree = STRtree(lines)
    dangling = [Point(point) for point in dangling_endpoints(lines, precision)]
    endpoint_tree = STRtree(dangling)
    output = {}
    for line in lines:
        if line.length < minimum_source_length:
            continue
        coords = list(line.coords)
        for a, b in ((coords[-2], coords[-1]), (coords[1], coords[0])):
            if not len(endpoint_tree.query(Point(b).buffer(precision*1.5))):
                continue
            length = math.dist(a, b)
            if length <= precision:
                continue
            u = ((b[0]-a[0])/length, (b[1]-a[1])/length)
            ray = LineString([b, (b[0]+u[0]*maximum_gap, b[1]+u[1]*maximum_gap)])
            targets = []
            for number in tree.query(ray.buffer(precision)):
                other = lines[int(number)]
                if other is line:
                    continue
                hit = ray.intersection(other)
                for point in parts(hit, "Point"):
                    d = Point(b).distance(point)
                    if precision*2 < d <= maximum_gap+precision:
                        targets.append((d, point))
                # Native transforms can put the target endpoint a few microns
                # off the supporting line. Keep that measured precision error
                # distinct from the authorized millimetre-scale forward gap.
                for candidate in (other.coords[0],other.coords[-1]):
                    along=(candidate[0]-b[0])*u[0]+(candidate[1]-b[1])*u[1]
                    offset=abs((candidate[0]-b[0])*(-u[1])+(candidate[1]-b[1])*u[0])
                    if precision*2<along<=maximum_gap and offset<=precision:
                        targets.append((math.dist(b,candidate),Point(candidate)))
            if targets:
                distance, point = min(targets, key=lambda row: row[0])
                repair = LineString([b, (point.x, point.y)])
                output[repair.normalize().wkb_hex] = repair
    return list(output.values())


def dangling_endpoints(lines, precision, *, graph=None):
    if graph is None:
        graph = node_linework(lines,precision)
    degrees = defaultdict(int)
    for line in parts(graph, "LineString"):
        for point in (line.coords[0], line.coords[-1]):
            degrees[tuple(point)] += 1
    return [list(point) for point, degree in sorted(degrees.items()) if degree == 1]
