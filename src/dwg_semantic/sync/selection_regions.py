"""Resolve selection footprints against source CAD."""
from __future__ import annotations

from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from dwg_semantic.core.live_plan_contract import LiveRepairError
from dwg_semantic.geometry.geometry_support import area_tolerance
from dwg_semantic.geometry.openings.selection_openings import _selection_errors, _source_entities
from dwg_semantic.native.live_coordinates import _parts, _xy


def _points(entity: dict) -> list[tuple[float, float]]:
    raw = (entity.get("curve_points_world") or entity.get("vertices_world") or
           entity.get("curve_points") or entity.get("vertices") or [])
    if not isinstance(raw, list):
        return []
    try:
        return [_xy(item) for item in raw]
    except LiveRepairError:
        return []


def _entity_lines(entity: dict) -> list[LineString]:
    lines: list[LineString] = []
    for item in entity.get("segments") or []:
        if not isinstance(item, dict):
            continue
        try:
            start = _xy(item.get("start_world") or item.get("start"))
            end = _xy(item.get("end_world") or item.get("end"))
        except LiveRepairError:
            continue
        if start != end:
            lines.append(LineString([start, end]))
    points = _points(entity)
    for first, second in zip(points, points[1:]):
        if first != second:
            lines.append(LineString([first, second]))
    if entity.get("closed") and len(points) > 2 and points[-1] != points[0]:
        lines.append(LineString([points[-1], points[0]]))
    if not lines and (entity.get("start_world") or entity.get("start")):
        start = _xy(entity.get("start_world") or entity["start"])
        end = _xy(entity.get("end_world") or entity["end"])
        if start != end:
            lines.append(LineString([start, end]))
    return lines


def _selection_regions(document: dict, selection: dict, *, tag_policy='effective') -> list[dict]:
    """Resolve exact source contours; a bounding box is never enough to add/replace."""
    drawing, _ = _selection_errors(selection, document)
    from dwg_semantic.core.primitives import source_plane, layer_of
    from dwg_semantic.recognition.plan_geometry import hatch_profiles, shape_of
    from dwg_semantic.core.primitives import raw_layer as _raw_layer
    selected = {}
    for obj in selection.get("objects", []):
        handle = str(obj.get("handle") or "")
        matched = _source_entities(document, drawing, handle)
        if not matched:
            raise LiveRepairError(f"CAD handle {handle or '(missing)'} 不在白模的正規化來源中。")
        for entity in matched:
            if str(entity.get("type", "")).upper() in {"INSERT", "BLOCK_REFERENCE"}:
                continue
            plane = source_plane(entity)
            if plane["nonplanar"]:
                raise LiveRepairError("CAD 選取含非共面來源，不能無記錄地投影到 XY。")
            selected[str(entity.get("entity_id"))] = (entity, plane["plane_z_mm"], _raw_layer(entity,tag_policy))
    # All explicitly selected compatible segments form one source network.
    # Even/odd nested rings preserve material cavities; never union the inner
    # polygonized face back into its surrounding wall.
    grouped = {}
    for identity, (entity, z, layer) in selected.items():
        grouped.setdefault((round(z, 6), layer), []).append((identity, entity))
    if len({z for z, _ in grouped}) > 1:
        raise LiveRepairError("CAD 選取跨不同 Z 平面；需分開修正。")
    rows = []
    accounted = set()
    for (_, layer), entries in sorted(grouped.items()):
        lines = [line for _, entity in entries for line in _entity_lines(entity)]
        profiles = []
        for _, entity in entries:
            if entity.get("type") == "HATCH":
                found, failures = hatch_profiles(entity)
                if failures:
                    raise LiveRepairError("所選 HATCH 有未支援邊界。")
                profiles.extend(shape_of(row) for row in found)
        faces = list(polygonize(unary_union(lines))) if lines else []
        rings = [Polygon(face.exterior) for face in faces]
        for face, ring in zip(faces, rings):
            if sum(other.area > ring.area + area_tolerance(other,ring) and other.covers(ring) for other in rings) % 2 == 0:
                profiles.append(face)
        parts = _parts(unary_union(profiles)) if profiles else []
        if not parts:
            raise LiveRepairError("CAD 選取沒有可證明的封閉輪廓；不能用外接框猜測。")
        for index, polygon in enumerate(parts):
            contributors = [(identity, entity) for identity, entity in entries if
                any(line.intersection(polygon.boundary.buffer(.00001)).length > .00001
                    for line in _entity_lines(entity)) or entity.get("type") == "HATCH"]
            accounted.update(identity for identity, _ in contributors)
            rows.append({"selection_handle": "+".join(sorted(str(obj["handle"]) for obj in selection["objects"])),
                         "part_index": index, "polygon": polygon,
                         "source_entity_ids": sorted(identity for identity, _ in contributors),
                         "source_handles": sorted({str(entity.get("source_handle") or entity.get("handle")) for _, entity in contributors}),
                         "source_layer": layer, "source_layers": [layer]})
    if not rows:
        raise LiveRepairError("CAD 選取沒有可證明的封閉輪廓。")
    if set(selected) - accounted:
        raise LiveRepairError("CAD 選取含未形成封閉材料界的來源：" + ", ".join(sorted(set(selected)-accounted)))
    return rows
