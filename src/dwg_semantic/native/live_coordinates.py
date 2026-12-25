"""Read and encode live geometry coordinates."""
from __future__ import annotations

from typing import Any

from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import orient

from dwg_semantic.core.live_plan_contract import LiveRepairError
from dwg_semantic.core.primitives import coerce_number, encode_polygon, finite_number, polygon_parts
from dwg_semantic.geometry.geometry_support import positive_material


SUPPORTED_CATEGORIES = {
    "architectural_wall", "structural_wall", "column", "curtain", "curtain_accessory",
}


def _number(value: Any, label: str, *, positive: bool = False) -> float:
    try:
        number = coerce_number(value, label)
    except (TypeError, ValueError) as error:
        raise LiveRepairError(f"{label} 必須是數值。") from error
    if not finite_number(number) or (positive and number <= 0):
        raise LiveRepairError(f"{label} 必須是{'正數' if positive else '有限數值'}。")
    return number


def _xy(value: Any) -> tuple[float, float]:
    if isinstance(value, dict):
        value = value.get("point", value)
        if isinstance(value, dict):
            return _number(value.get("x"), "X"), _number(value.get("y"), "Y")
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        raise LiveRepairError("來源幾何包含無效座標。")
    return _number(value[0], "X"), _number(value[1], "Y")


def _parts(geometry: BaseGeometry) -> list[Polygon]:
    values = polygon_parts(geometry, recursive=False)
    if any(not positive_material(part) for part in values):
        raise LiveRepairError('材料分割產生無效或非正面積材域；不能靜默略過。')
    return [orient(part, sign=1.0) for part in values]


def _polygon_payload(polygon: Polygon) -> dict:
    polygon = orient(polygon, sign=1.0)
    def ring_values(ring):
        points = [[float(x), float(y)] for x, y in list(ring.coords)[:-1]]
        start = min(range(len(points)), key=lambda index: points[index])
        return points[start:] + points[:start]
    return encode_polygon(polygon, ring_coordinates=ring_values)


def _payload_polygon(value: dict) -> Polygon:
    try:
        polygon = Polygon(value["outer"], value.get("holes", []))
    except (KeyError, TypeError, ValueError) as error:
        raise LiveRepairError("SketchUp 即時快照包含無效的平面輪廓。") from error
    if not positive_material(polygon):
        raise LiveRepairError("SketchUp 即時快照包含空白或自交輪廓。")
    return orient(polygon, sign=1.0)
