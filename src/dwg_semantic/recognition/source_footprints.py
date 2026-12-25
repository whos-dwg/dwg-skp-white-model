"""Read planar source geometry without assigning material roles."""
from __future__ import annotations

from dwg_semantic.core.primitives import _point


def _linework(entity):
    from dwg_semantic.core.pure_preparation import prepared
    return list(prepared('source_evidence_lines', entity, lambda:tuple(_build_linework(entity)), units=len))


def _build_linework(entity):
    LineString, *_ = _geometry()
    points = entity.get("curve_points_world") or entity.get("curve_points")
    has_bulges = any(isinstance(vertex, dict) and vertex.get("bulge") for vertex in entity.get("vertices_world", entity.get("vertices", []))) or any(entity.get("bulges") or [])
    if not points and (str(entity.get("type")).upper() == "ARC" or has_bulges):
        from dwg_semantic.recognition.source_geometry import entity_segments
        segments = entity_segments(entity)
        return [LineString([segment.p1, segment.p2]) for segment in segments if segment.length > 0]
    if not points:
        points = entity.get("vertices_world") or entity.get("vertices")
    if points:
        points = [_point(point) for point in points]
        if entity.get("closed") and points and points[0] != points[-1]:
            points.append(points[0])
        return [LineString([a, b]) for a, b in zip(points, points[1:]) if a != b]
    start = entity.get("start_world") or entity.get("start")
    end = entity.get("end_world") or entity.get("end")
    if start and end and _point(start) != _point(end):
        return [LineString([_point(start), _point(end)])]
    return []


def _footprint(entity, config):
    _, Polygon, *_ = _geometry()
    footprint = config.get("footprint") or entity.get("footprint_world") or entity.get("footprint")
    if footprint:
        if isinstance(footprint, dict):
            return Polygon([_point(p) for p in footprint["outer"]], [[_point(p) for p in ring] for ring in footprint.get("holes", [])]), "explicit_footprint"
        return Polygon([_point(p) for p in footprint]), "explicit_footprint"
    points = entity.get("curve_points_world") or entity.get("curve_points")
    if not points and (any(isinstance(vertex, dict) and vertex.get("bulge") for vertex in entity.get("vertices_world", entity.get("vertices", []))) or any(entity.get("bulges") or [])):
        lines = _linework(entity)
        points = [list(line.coords[0]) for line in lines]
    if not points:
        points = entity.get("vertices_world") or entity.get("vertices")
    if points and entity.get("closed"):
        return Polygon([_point(point) for point in points]), "source_closed_contour"
    return None, None


def _geometry():
    try:
        from shapely.geometry import LineString, Polygon
        from shapely.ops import polygonize, unary_union
        from shapely.geometry.polygon import orient
    except ImportError as exc:
        raise RuntimeError("Model preparation requires Shapely >= 2. Install the project modeling dependencies.") from exc
    return LineString, Polygon, polygonize, unary_union, orient
