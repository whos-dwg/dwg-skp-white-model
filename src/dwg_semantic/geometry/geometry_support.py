"""Planar geometry helpers."""
from __future__ import annotations

import math

from dwg_semantic.recognition.source_footprints import _geometry


def _audit_footprint(value):
    _, Polygon, _, unary_union, _ = _geometry()
    from dwg_semantic.recognition.plan_geometry import shape_of
    from dwg_semantic.core.pure_preparation import prepared
    parts = value.get("parts") if isinstance(value, dict) else None
    parts = parts if parts is not None else [value]
    contours=[{'outer':part['outer'],'holes':part.get('holes',[])}for part in parts]
    polygons = [shape_of(part)for part in contours]
    if not polygons or any(not polygon.is_valid or polygon.area <= 0 for polygon in polygons):
        raise ValueError("Audit footprint must contain valid material polygons")
    # Every caller still executes the validity/area judgement above. Only the
    # immutable current material representation is shared across validators.
    return prepared('material_union', contours, lambda:unary_union(polygons), units=lambda _:1)


SMALL_AREA_MM2 = .1


def positive_material(polygon):
    return (not polygon.is_empty and polygon.is_valid and
            math.isfinite(polygon.area) and polygon.area > 0)


def area_tolerance(*polygons, absolute=.1, relative=0):
    areas = [abs(float(p.area)) for p in polygons if not p.is_empty and math.isfinite(p.area) and p.area > 0]
    if areas and min(areas) <= SMALL_AREA_MM2:
        return min(areas)*1e-6
    return max([absolute, *[a*relative for a in areas]])


def volume_tolerance(expected, area, *, absolute=1., relative=1e-5):
    expected = abs(float(expected))
    return expected*1e-6 if 0 < area <= SMALL_AREA_MM2 else max(absolute, expected*relative)
