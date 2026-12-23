"""Геометрия элементов сцены в координатах холста (через box-transform libobs)."""

from __future__ import annotations

from typing import Any

Point = tuple[float, float]


def item_box(item: Any) -> list[Point]:
    """Четыре угла элемента в координатах холста."""
    native_box = getattr(item, "box", None)
    if callable(native_box):
        return native_box()
    from pylibobs._ffi import ffi, get_lib

    matrix = ffi.new("float[16]")  # struct matrix4 = 4 × vec4 (x, y, z, t)
    get_lib().obs_sceneitem_get_box_transform(item._ptr, ffi.cast("struct matrix4 *", matrix))
    corners = []
    for u, v in ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)):
        x = matrix[0] * u + matrix[4] * v + matrix[12]
        y = matrix[1] * u + matrix[5] * v + matrix[13]
        corners.append((float(x), float(y)))
    return corners


def bounding_rect(corners: list[Point]) -> tuple[float, float, float, float]:
    """(left, top, right, bottom)."""
    xs = [p[0] for p in corners]
    ys = [p[1] for p in corners]
    return min(xs), min(ys), max(xs), max(ys)


def point_in_polygon(point: Point, polygon: list[Point]) -> bool:
    x, y = point
    inside = False
    count = len(polygon)
    j = count - 1
    for i in range(count):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if (yi > y) != (yj > y):
            denom = (yj - yi) or 1e-9
            if x < (xj - xi) * (y - yi) / denom + xi:
                inside = not inside
        j = i
    return inside


def item_id(item: Any) -> int:
    native_id = getattr(item, "id", None)
    if native_id is not None:
        return int(native_id)
    from pylibobs._ffi import get_lib

    return int(get_lib().obs_sceneitem_get_id(item._ptr))
