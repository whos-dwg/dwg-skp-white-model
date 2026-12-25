"""Find source lines and repeated solid profiles that merit role review."""

from collections import Counter, defaultdict
import math

from shapely import LineString, Polygon, STRtree, line_merge
from shapely.ops import polygonize, unary_union

from dwg_semantic.core.primitives import encode_polygon, json_sha256, polygon_parts
from dwg_semantic.recognition.plan_geometry import dimensions, entity_lines, node_linework
from dwg_semantic.recognition.rules import _matches
from dwg_semantic.recognition.slab_rules import SLAB_REGION_LAYER
from dwg_semantic.recognition.source_entities import _source, entity_key, model_entities


CODE = "slab_edge_and_facade_profile_role_review"
CONTACT_MM = 0.2


def _layer(row):
    return str(row.get("effective_layer") or row.get("layer") or "0")


def _xyz(vertex):
    if isinstance(vertex, dict):
        vertex = vertex.get("point", vertex)
        return float(vertex["x"]), float(vertex["y"]), float(vertex.get("z", 0))
    x, y, *z = vertex
    return float(x), float(y), float(z[0]) if z else 0.0


def _profile(row, *, minimum_area=8000):
    if row.get("type") not in {"LWPOLYLINE", "POLYLINE"}:
        return None
    vertices = row.get("vertices_world") or row.get("vertices") or []
    if (len(vertices) < 4 or row.get("unsupported") or any(row.get("bulges") or [])
            or any(isinstance(v, dict) and v.get("bulge") for v in vertices)):
        return None
    try:
        points = [_xyz(vertex) for vertex in vertices]
    except (KeyError, TypeError, ValueError):
        return None
    if any(not math.isfinite(v) for point in points for v in point):
        return None
    if row.get("closed") is not True and math.dist(points[0], points[-1]) > CONTACT_MM:
        return None
    zz = [point[2] for point in points]
    if max(zz)-min(zz) > CONTACT_MM:
        return None
    polygon = Polygon([point[:2] for point in points])
    if not polygon.is_valid or not minimum_area <= polygon.area <= 1_800_000:
        return None
    return polygon, points[0][2]


def _edge(row):
    if row.get("type") != "LINE" or row.get("unsupported"):
        return None
    a = row.get("start_world") or row.get("start")
    b = row.get("end_world") or row.get("end")
    if a is None or b is None:
        return None
    try:
        first, second = _xyz(a), _xyz(b)
    except (KeyError, TypeError, ValueError):
        return None
    if any(not math.isfinite(value) for point in (first, second) for value in point):
        return None
    line = LineString([first[:2], second[:2]])
    if abs(first[2]-second[2]) > CONTACT_MM or line.length < 2400:
        return None
    return line, first[2]


def _attachment(line, polygon):
    a, b = line.coords
    span = line.length
    ux, uy = (b[0]-a[0])/span, (b[1]-a[1])/span
    local = [((x-a[0])*ux+(y-a[1])*uy, -(x-a[0])*uy+(y-a[1])*ux) for x, y in polygon.exterior.coords[:-1]]
    start, end = min(p[0] for p in local), max(p[0] for p in local)
    low, high = min(p[1] for p in local), max(p[1] for p in local)
    width, depth = end-start, high-low
    if (start < -CONTACT_MM or end > span+CONTACT_MM or not 90 <= width <= 1600
            or not 125 <= depth <= 1600):
        return None
    if abs(low) <= CONTACT_MM:
        side = 1
    elif abs(high) <= CONTACT_MM:
        side = -1
    else:
        return None
    contact = [station for station, offset in local if abs(offset) <= CONTACT_MM]
    if len(contact) < 2 or max(contact)-min(contact) < .75*width:
        return None
    return side, start, end, (round(width/5), round(depth/5), len(local))


def _source_record(row):
    return {"entity_id":entity_key(row), "source_handle":row.get("source_handle") or row.get("handle"),
            "original_layer":row.get("original_layer", row.get("raw_layer", row.get("layer"))),
            "effective_layer":_layer(row), "instance_path":row.get("instance_path"),
            "source_file":row.get("source_file"), "source_id":row.get("source_id"),
            "block_name":row.get("source_block") or row.get("block_name")}


def mixed_role_requests(document, rules):
    """Report exact edge and façade cohorts for confirmation."""
    if (document.get("intake") or {}).get("units") != "mm":
        return []
    semantics = rules.get("layer_semantics", {})
    facade = semantics.get("curtain", []) + semantics.get("opening", [])
    wall = semantics.get("architectural_wall", [])
    profiles, edges = [], []
    for row in model_entities(document):
        name = _layer(row)
        owner = row.get("source_block") or row.get("block_name")
        if _matches(name, facade) or _matches(owner, facade):
            bounded = _profile(row)
            if bounded is not None:
                profiles.append((row, *bounded))
        if _matches(name, wall):
            axis = _edge(row)
            if axis is not None:
                edges.append((row, *axis))
    roles, _ = geometric_roles(document, rules)
    requests = _attached_profile_requests(edges, profiles)
    claimed = {key for row in requests for key in row["source_entity_ids"]}
    for key, evidence in roles.items():
        if key in claimed:
            continue
        row = evidence["entity"]
        requests.append({
            "id": "MIXED-ROLE:" + json_sha256([key, evidence["role"]])[:24], "code": CODE,
            "status": "user_confirmation_required", "layer": _layer(row),
            "source_entity_ids": [key], "source_instances": [_source_record(row)],
            "entity_role_candidates": {key: evidence["categories"]}, "suggested_role": evidence["role"],
            "geometry_evidence": {field: value for field, value in evidence.items() if field != "entity"},
            "required": "請依原圖幾何確認此圖元的用途，並以來源圖元 ID 綁定角色。",
        })
    return sorted(requests, key=lambda row: row["id"])


def _attached_profile_requests(edges, profiles):
    if len(profiles) < 3 or not edges:
        return []
    index = STRtree([polygon for _, polygon, _ in profiles])
    edge_index = STRtree([line for _, line, _ in edges])
    requests = {}
    for edge, line, z in edges:
        neighbors = (edges[i] for i in edge_index.query(line.buffer(700)))
        if _has_parallel_side(line, [other for row, other, oz in neighbors
                                     if row is not edge and _source(row) == _source(edge) and abs(z - oz) <= CONTACT_MM]):
            continue
        matched = defaultdict(list)
        for idx in index.query(line.buffer(CONTACT_MM), predicate="intersects"):
            row, polygon, elevation = profiles[idx]
            if _source(edge) != _source(row) or abs(z-elevation) > CONTACT_MM:
                continue
            attachment = _attachment(line, polygon)
            if attachment is not None:
                side, start, end, signature = attachment
                matched[(side,_layer(row))].append((start,end,signature,row,polygon))
        for (_, profile_layer), attached in matched.items():
            members = []
            end_of_last = -math.inf
            for member in sorted(attached,key=lambda item:(item[0],item[1],entity_key(item[3]))):
                start,end,*_ = member
                if start >= end_of_last-CONTACT_MM:
                    members.append(member)
                    end_of_last = end
            sizes = Counter(item[2] for item in members)
            repeated = [item for item in members if sizes[item[2]] >= 3]
            if not repeated:
                continue
            start, end = repeated[0][0], repeated[-1][1]
            # A nearby stepped cap can attach to the same line with a different profile.
            members = [item for item in members if item[1] >= start-1200 and item[0] <= end+1200]
            rows = [item[3] for item in members]
            ids = sorted(entity_key(row) for row in rows)
            edge_id = entity_key(edge)
            record = {
                "id":"MIXED-ROLE:"+json_sha256([edge_id,ids])[:24], "code":CODE,
                "status":"user_confirmation_required", "layer":_layer(edge), "profile_layer":profile_layer,
                "source_entity_ids":[edge_id,*ids], "source_instances":[_source_record(edge),*map(_source_record,rows)],
                "boundary_source_entity_id":edge_id, "profile_source_entity_ids":ids,
                "boundary_xy_mm":[list(point) for point in line.coords],
                "profile_bounds_mm":{entity_key(item[3]):list(item[4].bounds) for item in members},
                "profile_footprints_mm":{entity_key(item[3]):encode_polygon(item[4]) for item in members},
                "role_candidates":{"boundary":["slab_boundary","architectural_wall","reference"],
                                   "profiles":["decorative_column","opening","reference"]},
                "required":"同一條長邊的一側有重複的封閉輪廓。請在原圖定位核對板界與窗構件、裝飾柱的用途，並綁定個別圖元。",
            }
            previous = requests.get(tuple(ids))
            if previous is None or edge_id < previous["boundary_source_entity_id"]:
                requests[tuple(ids)] = record
    return list(requests.values())


def _has_parallel_side(line, neighbors):
    a, b = line.coords
    ux, uy = (b[0] - a[0]) / line.length, (b[1] - a[1]) / line.length
    for other in neighbors:
        c, d = other.coords
        offsets = [-(x - a[0]) * uy + (y - a[1]) * ux for x, y in (c, d)]
        if abs(offsets[1] - offsets[0]) > 2 or not 40 <= abs(sum(offsets) / 2) <= 700:
            continue
        lo, hi = sorted((x - a[0]) * ux + (y - a[1]) * uy for x, y in (c, d))
        if min(line.length, hi) - max(0, lo) >= line.length * .65:
            return True
    return False


def geometric_roles(document, rules):
    """Measure role conflicts against actual closed perimeter and wall linework."""
    if (document.get("intake") or {}).get("units") != "mm":
        return {}, []
    from dwg_semantic.core.pure_preparation import prepared

    entities = model_entities(document)
    semantics = rules.get("layer_semantics", {})
    return prepared("geometric_source_roles", (entities, semantics), lambda: _geometric_roles(entities, semantics))


def _geometric_roles(entities, semantics):
    wall_terms = semantics.get("architectural_wall", []) + semantics.get("structural", [])
    frame_terms = semantics.get("opening", []) + semantics.get("curtain", [])
    contexts = defaultdict(list)
    closed = defaultdict(list)
    for row in entities:
        key = entity_key(row)
        profile = _profile(row, minimum_area=1)
        if profile:
            polygon, z = profile
            closed[(_source(row), round(z / CONTACT_MM))].append((key, row, polygon))
        wall = _matches(_layer(row), wall_terms)
        if not wall and not _matches(_layer(row), semantics.get("slab", [])) and not SLAB_REGION_LAYER.search(_layer(row)):
            continue
        if row.get("type") not in {"LINE", "LWPOLYLINE", "POLYLINE"} or row.get("unsupported"):
            continue
        vertices = row.get("vertices_world") or row.get("vertices") or [
            row.get("start_world") or row.get("start"), row.get("end_world") or row.get("end")]
        try:
            elevations = [_xyz(vertex)[2] for vertex in vertices]
            lines = entity_lines(row)
        except (KeyError, TypeError, ValueError):
            continue
        if elevations and max(elevations) - min(elevations) <= CONTACT_MM:
            contexts[(_source(row), round(elevations[0] / CONTACT_MM))].extend(
                (key, row, line, wall) for line in lines)
    roles, references = {}, []
    for scope in sorted(contexts.keys() | closed.keys()):
        entries = contexts[scope]
        lines = [line for _, _, line, _ in entries]
        tree = STRtree(lines)
        noded = node_linework(lines, CONTACT_MM)
        perimeter = unary_union([face for face in polygonize(noded)
                                if face.area >= 1_000_000 and not face.buffer(-350).is_empty])
        by_source = defaultdict(list)
        for key, row, line, wall in entries:
            if wall and not row.get("closed"):
                by_source[key].append((row, line))
        if perimeter.is_empty:
            # Unpaired open chains can merit review even if the building has
            # no complete contour. The chord only measures the chain's scale.
            chains = [chain for chain in polygon_parts(line_merge(noded), "LineString")
                      if len(chain.coords) >= 3 and not chain.is_closed and chain.is_simple
                      and (profile := Polygon(chain.coords)).is_valid and profile.area >= 1_000_000
                      and not profile.buffer(-350).is_empty]
            boundary = unary_union(chains)
            basis = "unpaired_open_chain_with_building_scale_turns"
        else:
            boundary = perimeter.boundary
            basis = "unpaired_linework_on_measured_perimeter"
        if not boundary.is_empty:
            boundary = boundary.buffer(CONTACT_MM * 2)
            for key, members in by_source.items():
                if sum(line.length for _, line in members) < 1000:
                    continue
                if not all(boundary.covers(line) for _, line in members):
                    continue
                if any(_has_parallel_side(line, [lines[i] for i in tree.query(line.buffer(700))
                                                 if entries[i][0] != key or lines[i] is not line])
                       for _, line in members):
                    continue
                roles[key] = {"entity": members[0][0], "role": "slab_boundary",
                              "categories": ["slab", "architectural_wall", "structural_wall", "reference", "exclude"],
                              "basis": basis,
                              "perimeter_chain_xy_mm": [list(map(list, line.coords)) for _, line in members]}
        exterior = defaultdict(list)
        wallwork = unary_union([line for _, _, line, wall in entries if wall])
        for key, row, polygon in closed[scope]:
            short, long = dimensions(polygon)
            fill = polygon.area / (short * long)
            if (not perimeter.is_empty and 20 <= short <= 450 and long <= 650 and fill >= .995
                    and len(polygon.simplify(0).exterior.coords) == 5 and perimeter.disjoint(polygon)
                    and 20 <= polygon.distance(perimeter) <= 1200
                    and (wallwork.is_empty or polygon.distance(wallwork) > CONTACT_MM)):
                exterior[(round(short / 5), round(long / 5))].append((key, row, polygon))
                continue
            if not (_matches(_layer(row), frame_terms) or _matches(row.get("source_block"), frame_terms)):
                continue
            concave = polygon.convex_hull.area - polygon.area > CONTACT_MM * polygon.length
            contact = polygon.intersection(wallwork).length
            # An isolated closed outline can create its own polygonized face.
            # A façade edge requires nearby linework from another source.
            on_edge = (not perimeter.is_empty and polygon.distance(perimeter.boundary) <= CONTACT_MM
                       and any(entries[i][0] != key for i in tree.query(
                           polygon.boundary, predicate="dwithin", distance=CONTACT_MM)))
            nearby = polygon.buffer(max(20, short * .15))
            frame_context = any(entries[i][0] != key and not polygon.boundary.buffer(CONTACT_MM).covers(lines[i])
                                and lines[i].intersection(nearby).length > short * .5
                                for i in tree.query(nearby))
            if (125 <= short <= long <= 1600 and long / short <= 3.5 and contact <= long + CONTACT_MM
                    and not frame_context and (concave or on_edge)):
                roles[key] = {"entity": row, "role": "decorative_column",
                              "categories": ["column", "curtain_accessory", "opening", "reference", "exclude"],
                              "source_footprint_mm": encode_polygon(polygon), "concave": concave}
        for cohort in exterior.values():
            if len({polygon.normalize().wkb_hex for _, _, polygon in cohort}) < 2:
                continue
            ids = sorted(key for key, _, _ in cohort)
            for key, row, polygon in cohort:
                references.append({"id": "FACADE-REFERENCE:" + json_sha256(key)[:24],
                                   "category": "reference", "source_entity_ids": [key],
                                   "source_layer": _layer(row), "footprint": encode_polygon(polygon),
                                   "geometry_evidence": "repeated_small_rectangle_outside_closed_building_perimeter",
                                   "repeated_source_entity_ids": ids})
    return roles, references


def mixed_roles_decided(request, decisions):
    overrides = decisions.get("object_overrides")
    slabs = decisions.get("slabs")
    overrides = overrides if isinstance(overrides, dict) else {}
    slabs = slabs if isinstance(slabs, dict) else {}
    systems = slabs.get("systems")
    systems = systems if isinstance(systems, list) else []
    slab_ids = {key for system in systems
                if isinstance(system, dict) and isinstance(system.get("source_entity_ids"), list)
                for key in system["source_entity_ids"]} if slabs.get("confirmed_scope") is True else set()

    def decided(key, categories):
        value = overrides.get(key)
        return (isinstance(value, dict) and value.get("category") in categories
                and isinstance(value.get("reason"), str) and bool(value["reason"].strip()))

    if "entity_role_candidates" in request:
        return all(("slab" in categories and key in slab_ids) or decided(key, categories)
                   for key, categories in request["entity_role_candidates"].items())
    edge = request["boundary_source_entity_id"]
    return (edge in slab_ids or decided(edge, {"slab","architectural_wall","structural_wall","reference","exclude"})) and all(
        decided(key, {"curtain_accessory","column","opening","reference","exclude"})
        for key in request["profile_source_entity_ids"])


def facade_reference_by_source(classification, decisions):
    """Limit the geometric reference suggestion to exact, unoverridden IDs."""
    if decisions.get("use_automatic_plan_recognition", True) is False:
        return {}
    overrides = decisions.get("object_overrides", {})
    return {key: row for row in (classification or {}).get("automatic_plan", {}).get("facade_reference_candidates", [])
            for key in row["source_entity_ids"] if not overrides.get(key, {}).get("category")}
