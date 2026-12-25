"""Common solid surface and volume calculations."""
from __future__ import annotations

import math


def _signed_area(ring):
    if not ring:return 0.
    x,y=ring[0]
    return math.fsum((a[0]-x)*(b[1]-y)-(b[0]-x)*(a[1]-y)
                     for a,b in zip(ring,ring[1:]+ring[:1]))/2


def _extrusion(group):
    outer = [list(point) for point in group["outer"]]
    holes = [[list(point) for point in ring] for ring in group.get("holes", [])]
    if _signed_area(outer) < 0:
        outer.reverse()
    for ring in holes:
        if _signed_area(ring) > 0:
            ring.reverse()
    base = group["base_z_mm"]
    top = base + group["height_mm"]
    bottom = lambda ring: [[*point, base] for point in ring]
    upper = lambda ring: [[*point, top] for point in ring]
    faces = [(list(reversed(bottom(outer))), [list(reversed(bottom(ring))) for ring in holes]), (upper(outer), [upper(ring) for ring in holes])]
    for ring in [outer, *holes]:
        for a, b in zip(ring, ring[1:] + ring[:1]):
            faces.append(([[*a, base], [*b, base], [*b, top], [*a, top]], []))
    return faces


def _volume(triangles):
    points = [point for triangle in triangles for point in triangle]
    if not points:
        return 0.0
    origin = [sum(point[i] for point in points) / len(points) for i in range(3)]
    volume = 0.0
    for triangle in triangles:
        a, b, c = [[point[i] - origin[i] for i in range(3)] for point in triangle]
        cross = [b[1] * c[2] - b[2] * c[1], b[2] * c[0] - b[0] * c[2], b[0] * c[1] - b[1] * c[0]]
        volume += sum(a[i] * cross[i] for i in range(3)) / 6
    return volume
