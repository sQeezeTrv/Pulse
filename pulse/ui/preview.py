"""Область предпросмотра с интерактивным редактированием элементов сцены."""

from __future__ import annotations

from dataclasses import dataclass, replace

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QImage, QKeyEvent, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from pulse.engine.obs_types import BoundsType

from pulse.engine import geometry
from pulse.engine.runtime_base import Frame
from pulse.engine.scene_base import ItemRef, SceneCollectionBase as SceneCollection
from pulse.ui import theme

HANDLE_SIZE = 9.0
SNAP_PX = 8.0
MARGIN = 14.0

# (hx, hy): положение ручки в единичном квадрате элемента
_HANDLES = ((0.0, 0.0), (0.5, 0.0), (1.0, 0.0), (1.0, 0.5), (1.0, 1.0), (0.5, 1.0), (0.0, 1.0), (0.0, 0.5))
_CURSORS = {
    (0.0, 0.0): Qt.CursorShape.SizeFDiagCursor, (1.0, 1.0): Qt.CursorShape.SizeFDiagCursor,
    (1.0, 0.0): Qt.CursorShape.SizeBDiagCursor, (0.0, 1.0): Qt.CursorShape.SizeBDiagCursor,
    (0.5, 0.0): Qt.CursorShape.SizeVerCursor, (0.5, 1.0): Qt.CursorShape.SizeVerCursor,
    (0.0, 0.5): Qt.CursorShape.SizeHorCursor, (1.0, 0.5): Qt.CursorShape.SizeHorCursor,
}


@dataclass
class _Drag:
    mode: str                       # "move" | "resize"
    ref: ItemRef
    start_canvas: QPointF
    start_transform: object
    start_corners: list
    handle: tuple[float, float] = (0.0, 0.0)


def _unit_point(corners, u: float, v: float) -> tuple[float, float]:
    tl, tr, _br, bl = corners
    return (tl[0] + u * (tr[0] - tl[0]) + v * (bl[0] - tl[0]),
            tl[1] + u * (tr[1] - tl[1]) + v * (bl[1] - tl[1]))


class PreviewWidget(QWidget):
    context_menu_requested = Signal(object, object)   # ItemRef | None, QPoint (глобальная)
    delete_requested = Signal()
    properties_requested = Signal(object)

    def __init__(self, scenes: SceneCollection, parent=None):
        super().__init__(parent)
        self._scenes = scenes
        self._frame: Frame | None = None
        self._image: QImage | None = None
        self._smooth = True
        self._overlay = True
        self._snapping = True
        self._safe_area = False
        self._view = QRectF()
        self._drag: _Drag | None = None
        self._hover_id: int | None = None
        self._guides: list[tuple[str, float]] = []
        self._empty_text = "Добавьте источник кнопкой «+» на панели «Источники»"
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        scenes.selection_changed.connect(self.update)
        scenes.transform_changed.connect(self.update)
        scenes.items_changed.connect(self.update)

    # ------------------------------------------------------------------
    # Настройки
    # ------------------------------------------------------------------

    def configure(self, smooth: bool, overlay: bool, snapping: bool, safe_area: bool) -> None:
        self._smooth, self._overlay, self._snapping, self._safe_area = smooth, overlay, snapping, safe_area
        self.update()

    def set_overlay(self, enabled: bool) -> None:
        self._overlay = enabled
        self.update()

    def set_frame(self, frame: Frame) -> None:
        # QImage borrows the Python buffer; replace the old image before
        # dropping the Frame that owns its backing bytes.
        image = QImage(frame.data, frame.width, frame.height, frame.stride, QImage.Format.Format_RGB32)
        self._image = image
        self._frame = frame
        self.update()

    def last_image(self) -> QImage | None:
        return self._image.copy() if self._image is not None else None

    # ------------------------------------------------------------------
    # Геометрия представления
    # ------------------------------------------------------------------

    def _canvas(self) -> tuple[float, float]:
        width, height = self._scenes.canvas_size
        return float(width), float(height)

    def _update_view(self) -> None:
        cw, ch = self._canvas()
        avail = QRectF(self.rect()).adjusted(MARGIN, MARGIN, -MARGIN, -MARGIN)
        if avail.width() <= 0 or avail.height() <= 0:
            self._view = QRectF()
            return
        scale = min(avail.width() / cw, avail.height() / ch)
        w, h = cw * scale, ch * scale
        self._view = QRectF(avail.center().x() - w / 2, avail.center().y() - h / 2, w, h)

    @property
    def _scale(self) -> float:
        cw, _ = self._canvas()
        return self._view.width() / cw if cw and self._view.width() else 1.0

    def to_widget(self, x: float, y: float) -> QPointF:
        s = self._scale
        return QPointF(self._view.left() + x * s, self._view.top() + y * s)

    def to_canvas(self, point: QPointF) -> QPointF:
        s = self._scale or 1.0
        return QPointF((point.x() - self._view.left()) / s, (point.y() - self._view.top()) / s)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._update_view()
        super().resizeEvent(event)

    # ------------------------------------------------------------------
    # Отрисовка
    # ------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: N802
        self._update_view()
        pal = theme.current()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(pal.meter_bg))
        if self._view.isEmpty():
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self._smooth)
        painter.fillRect(self._view, QColor(0, 0, 0))
        if self._image is not None:
            painter.drawImage(self._view, self._image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor(pal.border), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(self._view)

        if self._safe_area:
            self._paint_safe_area(painter, pal)
        if self._overlay:
            self._paint_overlay(painter, pal)
        if not self._scenes.items():
            painter.setPen(QColor(pal.muted))
            painter.drawText(self._view, Qt.AlignmentFlag.AlignCenter, self._empty_text)
        painter.end()

    def _paint_safe_area(self, painter: QPainter, pal) -> None:
        painter.setPen(QPen(QColor(255, 255, 255, 70), 1, Qt.PenStyle.DashLine))
        for fraction in (0.9, 0.8):
            inset_x = self._view.width() * (1 - fraction) / 2
            inset_y = self._view.height() * (1 - fraction) / 2
            painter.drawRect(self._view.adjusted(inset_x, inset_y, -inset_x, -inset_y))

    def _polygon(self, corners) -> QPolygonF:
        return QPolygonF([self.to_widget(x, y) for x, y in corners])

    def _paint_overlay(self, painter: QPainter, pal) -> None:
        painter.save()
        painter.setClipRect(self.rect())
        selected = self._scenes.selected()
        if self._hover_id is not None and (selected is None or selected.id != self._hover_id):
            hover = self._scenes.find_item(self._hover_id)
            if hover is not None:
                painter.setPen(QPen(QColor(255, 255, 255, 150), 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(self._polygon(hover.box()))
        if selected is not None and selected.visible:
            corners = selected.box()
            accent = QColor(pal.danger)
            painter.setPen(QPen(accent, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(self._polygon(corners))
            if not selected.locked:
                painter.setBrush(QBrush(QColor("#ffffff")))
                painter.setPen(QPen(accent, 1.5))
                for hx, hy in _HANDLES:
                    center = self.to_widget(*_unit_point(corners, hx, hy))
                    painter.drawRect(QRectF(center.x() - HANDLE_SIZE / 2, center.y() - HANDLE_SIZE / 2,
                                            HANDLE_SIZE, HANDLE_SIZE))
        painter.setPen(QPen(QColor(pal.warn), 1, Qt.PenStyle.DashLine))
        for axis, value in self._guides:
            if axis == "x":
                x = self.to_widget(value, 0).x()
                painter.drawLine(QPointF(x, self._view.top()), QPointF(x, self._view.bottom()))
            else:
                y = self.to_widget(0, value).y()
                painter.drawLine(QPointF(self._view.left(), y), QPointF(self._view.right(), y))
        painter.restore()

    # ------------------------------------------------------------------
    # Поиск элементов и ручек
    # ------------------------------------------------------------------

    def _hit_item(self, canvas_point: QPointF) -> ItemRef | None:
        point = (canvas_point.x(), canvas_point.y())
        for ref in self._scenes.items():
            if not ref.visible or ref.locked:
                continue
            if geometry.point_in_polygon(point, ref.box()):
                return ref
        return None

    def _hit_handle(self, ref: ItemRef, pos: QPointF) -> tuple[float, float] | None:
        corners = ref.box()
        for handle in _HANDLES:
            center = self.to_widget(*_unit_point(corners, *handle))
            if abs(center.x() - pos.x()) <= HANDLE_SIZE and abs(center.y() - pos.y()) <= HANDLE_SIZE:
                return handle
        return None

    # ------------------------------------------------------------------
    # Мышь
    # ------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.setFocus()
        pos = event.position()
        canvas = self.to_canvas(pos)
        if event.button() == Qt.MouseButton.RightButton:
            ref = self._hit_item(canvas) or self._scenes.selected()
            if ref is not None and ref.id != self._scenes.selected_id:
                self._scenes.select(ref.id)
            self.context_menu_requested.emit(ref, event.globalPosition().toPoint())
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        selected = self._scenes.selected()
        if selected is not None and selected.visible and not selected.locked and self._overlay:
            handle = self._hit_handle(selected, pos)
            if handle is not None:
                self._begin_drag("resize", selected, canvas, handle)
                return
        ref = self._hit_item(canvas)
        if ref is None:
            self._scenes.select(None)
            return
        self._scenes.select(ref.id)
        self._begin_drag("move", ref, canvas)

    def _begin_drag(self, mode: str, ref: ItemRef, canvas: QPointF, handle=(0.0, 0.0)) -> None:
        self._drag = _Drag(mode, ref, canvas, ref.item.get_transform(), ref.box(), handle)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            ref = self._hit_item(self.to_canvas(event.position()))
            if ref is not None:
                self.properties_requested.emit(ref)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        if self._drag is None:
            self._update_hover(pos)
            return
        canvas = self.to_canvas(pos)
        if self._drag.mode == "move":
            self._do_move(canvas)
        else:
            self._do_resize(canvas, bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        self._scenes.transform_changed.emit()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._drag = None
            self._guides = []
            self._scenes.changed.emit()
            self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        if self._hover_id is not None:
            self._hover_id = None
            self.update()

    def _update_hover(self, pos: QPointF) -> None:
        selected = self._scenes.selected()
        cursor = Qt.CursorShape.ArrowCursor
        if selected is not None and selected.visible and not selected.locked and self._overlay:
            handle = self._hit_handle(selected, pos)
            if handle is not None:
                cursor = _CURSORS[handle]
        hover = self._hit_item(self.to_canvas(pos))
        hover_id = hover.id if hover is not None else None
        if cursor == Qt.CursorShape.ArrowCursor and hover is not None:
            cursor = Qt.CursorShape.SizeAllCursor
        self.setCursor(QCursor(cursor))
        if hover_id != self._hover_id:
            self._hover_id = hover_id
            self.update()

    # ------------------------------------------------------------------
    # Перемещение / масштабирование
    # ------------------------------------------------------------------

    def _do_move(self, canvas: QPointF) -> None:
        drag = self._drag
        dx = canvas.x() - drag.start_canvas.x()
        dy = canvas.y() - drag.start_canvas.y()
        self._guides = []
        if self._snapping:
            dx, dy = self._snap(drag.start_corners, dx, dy)
        tr = drag.start_transform
        drag.ref.item.pos = (tr.pos[0] + dx, tr.pos[1] + dy)

    def _snap(self, corners, dx: float, dy: float) -> tuple[float, float]:
        left, top, right, bottom = geometry.bounding_rect(corners)
        cw, ch = self._canvas()
        threshold = SNAP_PX / (self._scale or 1.0)

        def best(values: list[float], targets: list[float]) -> float | None:
            candidate = None
            for value in values:
                for target in targets:
                    delta = target - value
                    if abs(delta) <= threshold and (candidate is None or abs(delta) < abs(candidate)):
                        candidate = delta
            return candidate

        sx = best([left + dx, (left + right) / 2 + dx, right + dx], [0.0, cw / 2, cw])
        sy = best([top + dy, (top + bottom) / 2 + dy, bottom + dy], [0.0, ch / 2, ch])
        if sx is not None:
            dx += sx
            for target in (0.0, cw / 2, cw):
                if any(abs(v + dx - target) < 0.5 for v in (left, (left + right) / 2, right)):
                    self._guides.append(("x", target))
        if sy is not None:
            dy += sy
            for target in (0.0, ch / 2, ch):
                if any(abs(v + dy - target) < 0.5 for v in (top, (top + bottom) / 2, bottom)):
                    self._guides.append(("y", target))
        return dx, dy

    def _do_resize(self, canvas: QPointF, free: bool) -> None:
        drag = self._drag
        item = drag.ref.item
        hx, hy = drag.handle
        tl, tr_, _br, bl = drag.start_corners
        ex = (tr_[0] - tl[0], tr_[1] - tl[1])
        ey = (bl[0] - tl[0], bl[1] - tl[1])
        len_x2 = ex[0] ** 2 + ex[1] ** 2
        len_y2 = ey[0] ** 2 + ey[1] ** 2
        dm = (canvas.x() - drag.start_canvas.x(), canvas.y() - drag.start_canvas.y())
        du = (dm[0] * ex[0] + dm[1] * ex[1]) / len_x2 if len_x2 > 1e-6 else 0.0
        dv = (dm[0] * ey[0] + dm[1] * ey[1]) / len_y2 if len_y2 > 1e-6 else 0.0

        ratio_x = 1.0 if hx == 0.5 else max(0.02, 1.0 + du * (1 if hx == 1.0 else -1))
        ratio_y = 1.0 if hy == 0.5 else max(0.02, 1.0 + dv * (1 if hy == 1.0 else -1))
        corner = hx != 0.5 and hy != 0.5
        if corner and not free:
            ratio_x = ratio_y = max(ratio_x, ratio_y) if (du + dv) >= 0 else min(ratio_x, ratio_y)

        start = drag.start_transform
        new = replace(start)
        if start.bounds_type == int(BoundsType.NONE):
            new.scale = (start.scale[0] * ratio_x, start.scale[1] * ratio_y)
        else:
            new.bounds = (max(1.0, start.bounds[0] * ratio_x), max(1.0, start.bounds[1] * ratio_y))
        item.set_transform(new)
        item.force_update_transform()

        # Противоположная сторона остаётся на месте.
        anchor_u, anchor_v = 1.0 - hx if hx != 0.5 else 0.5, 1.0 - hy if hy != 0.5 else 0.5
        before = _unit_point(drag.start_corners, anchor_u, anchor_v)
        after = _unit_point(geometry.item_box(item), anchor_u, anchor_v)
        new.pos = (new.pos[0] + before[0] - after[0], new.pos[1] + before[1] - after[1])
        item.set_transform(new)

    # ------------------------------------------------------------------
    # Клавиатура
    # ------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        selected = self._scenes.selected()
        key = event.key()
        if key == Qt.Key.Key_Delete and selected is not None:
            self.delete_requested.emit()
            return
        step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        deltas = {Qt.Key.Key_Left: (-step, 0), Qt.Key.Key_Right: (step, 0),
                  Qt.Key.Key_Up: (0, -step), Qt.Key.Key_Down: (0, step)}
        if selected is not None and not selected.locked and key in deltas:
            dx, dy = deltas[key]
            x, y = selected.item.pos
            selected.item.pos = (x + dx, y + dy)
            self._scenes.transform_changed.emit()
            self._scenes.changed.emit()
            return
        super().keyPressEvent(event)
