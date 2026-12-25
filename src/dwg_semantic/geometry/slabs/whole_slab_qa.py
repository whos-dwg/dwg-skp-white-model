"""Saved-surface verification for whole RC slabs (not a planner rerun)."""
from __future__ import annotations

import math

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from dwg_semantic.core.primitives import polygon_parts as parts
from dwg_semantic.geometry.mesh_union import encoded, section_from_triangles, shape, topology


def _ray_contact(geometry, ray, origin, normal):
    hit = geometry.intersection(ray)
    segments = [hit] if hit.geom_type == "LineString" else getattr(hit, "geoms", ())
    lengths = []
    for segment in segments:
        if segment.geom_type != "LineString" or segment.is_empty:
            continue
        values = [(p[0]-origin[0])*normal[0]+(p[1]-origin[1])*normal[1] for p in segment.coords]
        if min(values) <= .001 and max(values) >= -.001:
            lengths.append(max(values) - min(values))
    return max(lengths, default=0)


def nominal_step_probes(recipe, sections):
    """Measure transverse material at the midpoint of each straight interval."""
    if recipe.get("mode") != "whole_uniform_thickness":
        return []
    sources = recipe["gross_source_prisms"]
    width = recipe["nominal_thickness_mm"]
    top_controlled = recipe.get("boundary_control") == "top"
    cutter = unary_union([shape(row) for row in recipe.get("source_openings", [])])
    domain = unary_union([shape(row) for row in sources]).difference(cutter)
    rows = []
    for number, first in enumerate(sources):
        for second in sources[number+1:]:
            lower, upper = sorted((first, second), key=lambda row: row["base_z_mm"])
            lo, hi = lower["base_z_mm"]+width, upper["base_z_mm"]
            if hi-lo <= .01:
                continue
            shared = shape(first).boundary.intersection(shape(second).boundary)
            lines = [shared] if shared.geom_type == "LineString" else [p for p in getattr(shared, "geoms", ()) if p.geom_type == "LineString"]
            for line in lines:
                points = list(line.coords)
                for a, b in zip(points, points[1:]):
                    length = math.dist(a, b)
                    if length < .01:
                        continue
                    tangent = ((b[0]-a[0])/length, (b[1]-a[1])/length)
                    normal = (-tangent[1], tangent[0])
                    stations = {0.0, length}
                    relevant = [row for row in sections if row["base_z_mm"] < hi-.01 and row["top_z_mm"] > lo+.01]
                    for section in relevant:
                        for polygon in parts(shape(section["footprint"])):
                            for ring in [polygon.exterior, *polygon.interiors]:
                                for p in ring.coords:
                                    along = (p[0]-a[0])*tangent[0]+(p[1]-a[1])*tangent[1]
                                    offset = abs((p[0]-a[0])*normal[0]+(p[1]-a[1])*normal[1])
                                    if 0 < along < length and offset <= width*2.01:
                                        stations.add(along)
                    stations = sorted(stations)
                    # Midpoints avoid return faces at interval ends. Edge
                    # incidence and adjacent section contact verify the turns.
                    for start, end in zip(stations, stations[1:]):
                        if end-start <= .01:
                            continue
                        station = (start + end) / 2
                        origin = (a[0]+station*tangent[0], a[1]+station*tangent[1])
                        if cutter.covers(Point(origin)):
                            continue
                        ends = [(origin[0]+sign*normal[0]*width*2, origin[1]+sign*normal[1]*width*2)
                                for sign in (-1, 1)]
                        ray = LineString(ends)
                        if top_controlled:
                            # Only the high side is allowed to carry a riser.
                            # An actual hole or exterior may terminate that side.
                            higher = shape(upper)
                            reaches = [_ray_contact(higher, LineString([origin, end]), origin, normal)
                                       for end in ends]
                            ray = LineString([origin, ends[reaches.index(max(reaches))]])
                        for section in relevant:
                            z0, z1 = max(lo, section["base_z_mm"]), min(hi, section["top_z_mm"])
                            if z1-z0 <= .01:
                                continue
                            available = domain
                            if top_controlled:
                                available = available.difference(unary_union([
                                    shape(row) for row in sources if row["base_z_mm"] + width <= z0]))
                            expected = min(width, _ray_contact(available, ray, origin, normal)) if top_controlled else width
                            actual = _ray_contact(shape(section["footprint"]), ray, origin, normal)
                            rows.append({"source_component_ids": [lower["id"], upper["id"]],
                                "source_edge_mm": [list(a), list(b)], "source_station_interval_mm": [start, end],
                                "station_mm": station, "z_interval_mm": [z0, z1],
                                "normal_origin_xy_mm": list(origin), "normal_xy": list(normal),
                                "actual_transverse_material_mm": actual, "nominal_thickness_mm": width,
                                "source_available_thickness_mm": expected,
                                "pass": actual >= expected-.02})
    return rows


def horizontal_normal_checks(recipe, sections):
    """Check all XY cells of the horizontal skin, excluding vertical risers.

    Every source contour and actual Z-section boundary participates in the
    planar difference. This is a continuous area proof, not a few ray samples.
    The ray direction is the horizontal surface normal (global Z).
    """
    if recipe.get('mode')!='whole_uniform_thickness':
        return []
    sources=recipe['gross_source_prisms'];width=recipe['nominal_thickness_mm']
    cutter=unary_union([shape(row)for row in recipe['source_openings']])
    bars=[]
    for i,first in enumerate(sources):
        for second in sources[i+1:]:
            if abs(first['base_z_mm']-second['base_z_mm'])<.001:
                continue
            shared=shape(first).boundary.intersection(shape(second).boundary)
            if shared.length>.001:
                bars.append(shared.buffer(width,cap_style='flat',join_style='mitre'))
                if recipe.get("boundary_control") == "top":
                    lower, upper = sorted((first, second), key=lambda row: row["base_z_mm"])
                    offset = width + recipe.get("corner_relief_mm", 0)
                    bars.append(shape(lower).buffer(offset, join_style="mitre").intersection(shape(upper)))
    riser_domain=unary_union(bars)
    rows=[]
    for source in sources:
        domain=shape(source).difference(cutter).difference(riser_domain)
        for section in sections:
            z=(section['base_z_mm']+section['top_z_mm'])/2
            active=source['base_z_mm']<z<source['base_z_mm']+width
            actual=shape(section['footprint']).intersection(domain)
            expected=domain if active else Polygon()
            missing=expected.difference(actual.buffer(.001)).area
            extra=actual.difference(expected.buffer(.001)).area
            rows.append({'source_component_id':source['id'],'normal_xyz':[0,0,1],
                'source_bottom_z_mm':source['base_z_mm'],'source_top_z_mm':source['base_z_mm']+width,
                'normal_thickness_mm':width,'continuously_checked_area_mm2':domain.area,
                'actual_z_interval_mm':[section['base_z_mm'],section['top_z_mm']],
                'missing_area_mm2':missing,'extra_area_mm2':extra,'pass':missing+extra<=.1})
    return rows


def _source_section_checks(recipe, sections, check):
    holes = unary_union([shape(row) for row in recipe.get("source_openings", [])])
    if "source_domain" in recipe:
        domain = shape(recipe["source_domain"]).buffer(.001)
        outside = max((shape(section["footprint"]).difference(domain).area for section in sections), default=0)
        check("saved sections respect the source extent and its interior rings", outside <= .1,
              {"outside_source_material_area_mm2": outside})
    for row in recipe.get("source_openings", []):
        hole = shape(row)
        filled = max((shape(section["footprint"]).intersection(hole.buffer(-.001)).area
                      for section in sections), default=0)
        check("saved through-opening is clear at every source Z interval", filled <= .1,
              {"opening_id": row["id"], "filled_area_mm2": filled})
    if recipe.get("boundary_control") != "top":
        return
    width = recipe["nominal_thickness_mm"]
    by_top = {}
    for row in recipe["gross_source_prisms"]:
        by_top.setdefault(row["base_z_mm"] + width, []).append(shape(row))
    for z, source_regions in sorted(by_top.items()):
        expected = unary_union(source_regions).difference(holes)
        below = unary_union([shape(row["footprint"]) for row in sections if abs(row["top_z_mm"] - z) <= .001])
        above = unary_union([shape(row["footprint"]) for row in sections if abs(row["base_z_mm"] - z) <= .001])
        actual = below.difference(above)
        missing = expected.difference(actual.buffer(.001)).area
        extra = actual.difference(expected.buffer(.001)).area
        check("saved upward face matches the declared source top boundary", missing + extra <= .1,
              {"source_top_z_mm": z, "missing_area_mm2": missing, "extra_area_mm2": extra})


def verify_saved_whole(group, triangles, actual_faces=None):
    """Compare all actual Z intervals against reviewed material and source holes."""
    checks = []
    def check(name, passed, detail=None):
        checks.append({"check": name, "pass": bool(passed), "detail": detail})
    cells = group["construction_cells"]
    recipe = group["evidence"]["construction_recipe"]
    source_tops = {row["base_z_mm"] + recipe["nominal_thickness_mm"]
                   for row in recipe.get("gross_source_prisms", [])}
    events = sorted({float(p[2]) for triangle in triangles for p in triangle}
                    | source_tops
                    | {float(z) for cell in cells for z in (cell["base_z_mm"], cell["base_z_mm"]+cell["height_mm"])})
    # C API coordinates may differ from source by floating point roundoff.
    clean = []
    for value in events:
        if not clean or value-clean[-1] > .001:
            clean.append(value)
    actual_cells, sections, virtual = [], [], []
    for low, high in zip(clean, clean[1:]):
        if high-low <= .001:
            continue
        z = (low+high)/2
        actual = section_from_triangles(triangles, z)
        active = [cell for cell in cells if cell["base_z_mm"] < z < cell["base_z_mm"]+cell["height_mm"]]
        expected = unary_union([shape(cell) for cell in active])
        missing = expected.difference(actual.buffer(.001)).area
        extra = actual.difference(expected.buffer(.001)).area
        check("saved whole slab material and holes match source at every Z event interval",
              missing+extra <= .1, {"id": group["id"], "z_interval_mm": [low, high],
                                   "missing_area_mm2": missing, "extra_area_mm2": extra})
        sections.append({"base_z_mm": low, "top_z_mm": high, "footprint": encoded(actual)})
        for polygon in parts(actual):
            actual_cells.append({**group, "mode": "solid_extrusion", **encoded(polygon),
                                 "id": group["id"]+":actual-cell:"+str(len(actual_cells)),
                                 "base_z_mm": low, "height_mm": high-low, "top_z_mm": high})
    for cell in cells:
        expected = shape(cell)
        portions, volume = [], 0.0
        for row in sections:
            lo = max(cell["base_z_mm"], row["base_z_mm"])
            hi = min(cell["base_z_mm"]+cell["height_mm"], row["top_z_mm"])
            if hi-lo > .001:
                actual = shape(row["footprint"]).intersection(expected)
                portions.append(actual)
                volume += actual.area*(hi-lo)
        virtual.append({"id": cell["id"], "category": "slab", "tag": cell["tag"],
                        "footprint": unary_union(portions), "base_z_mm": cell["base_z_mm"],
                        "top_z_mm": cell["base_z_mm"]+cell["height_mm"], "volume_mm3": volume,
                        "zone_attribution_only": True, "physical_whole_component_id": group["id"]})
    if actual_faces is not None:
        closed = topology(actual_faces)
        check("saved whole slab is one connected closed shell", closed["all_closed"] and closed["shell_count"] == 1, closed)
        axis_valid=True
        for face in actual_faces:
            ring=face['outer']
            if max(p[2]for p in ring)-min(p[2]for p in ring)<=.001:
                continue
            points=list({(round(p[0],6),round(p[1],6))for p in ring})
            if len(points)<2:
                axis_valid=False;break
            a,b=max(((a,b)for a in points for b in points),key=lambda ab:math.dist(*ab))
            length=math.dist(a,b)
            if any(abs((b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0]))/length>.001 for p in points):
                axis_valid=False;break
        check('saved whole slab has only source-supported horizontal and vertical material faces',axis_valid)
    _source_section_checks(recipe, sections, check)
    probes = nominal_step_probes(recipe, sections)
    check("saved whole slab has no thin riser body at source subdivisions returns and hole edges",
          all(row["pass"] for row in probes), {"id": group["id"], "probe_count": len(probes),
                                               "failures": [row for row in probes if not row["pass"]]})
    horizontal=horizontal_normal_checks(recipe,sections)
    check('saved whole slab horizontal normal thickness is continuous over all non-riser material cells',
          all(row['pass']for row in horizontal),{'id':group['id'],'interval_cell_checks':len(horizontal),
          'failures':[row for row in horizontal if not row['pass']]})
    return {"checks": checks, "actual_sections": sections, "actual_cells": actual_cells,
            "virtual_source_rows": virtual, "normal_thickness_probes": probes,
            "horizontal_normal_thickness_checks":horizontal,
            "all_pass": all(row["pass"] for row in checks)}
