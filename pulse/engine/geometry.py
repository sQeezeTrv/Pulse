"""Геометрия элементов сцены в координатах холста (через box-transform libobs)."""

from __future__ import annotations

Point = tuple[float, float]


def item_box(item) -> list[Point]:
    """Четыре угла элемента в координатах холста."""
    return item.box()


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


