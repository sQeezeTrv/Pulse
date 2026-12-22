"""Индикатор уровня звука в дБ (как в микшере OBS)."""

from __future__ import annotations

import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from pulse.ui import theme

MIN_DB = -60.0
MAX_DB = 0.0
TICKS = (-60, -50, -40, -30, -20, -10, -5, 0)
PEAK_HOLD_SECONDS = 1.2


def db_to_fraction(db: float) -> float:
    return max(0.0, min(1.0, (db - MIN_DB) / (MAX_DB - MIN_DB)))


class LevelMeter(QWidget):
    """Два канала (L/R) с плавным спадом и удержанием пика."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._level = [MIN_DB, MIN_DB]
        self._peak = [MIN_DB, MIN_DB]
        self._hold = [MIN_DB, MIN_DB]
        self._hold_time = [0.0, 0.0]
        self._muted = False
        self._decay_db_per_s = 20.0
        self._last = time.monotonic()

    def set_decay(self, db_per_second: float) -> None:
        self._decay_db_per_s = max(1.0, db_per_second)

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        self.update()

    def update_levels(self, magnitude: list[float], peak: list[float]) -> None:
        now = time.monotonic()
        dt = max(0.0, now - self._last)
        self._last = now
        for i in range(2):
            m = magnitude[i] if i < len(magnitude) else magnitude[0]
            p = peak[i] if i < len(peak) else peak[0]
            fall = self._decay_db_per_s * dt
            self._level[i] = max(m, self._level[i] - fall)
            self._peak[i] = max(p, self._peak[i] - fall * 1.5)
            if p >= self._hold[i]:
                self._hold[i] = p
                self._hold_time[i] = now
            elif now - self._hold_time[i] > PEAK_HOLD_SECONDS:
                self._hold[i] = max(p, self._hold[i] - fall)
        self.update()

    def reset(self) -> None:
        self._level = [MIN_DB, MIN_DB]
        self._peak = [MIN_DB, MIN_DB]
        self._hold = [MIN_DB, MIN_DB]
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        pal = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        bar_h = 7.0
        gap = 2.0
        top = 1.0
        width = rect.width()
        gradient = QLinearGradient(0, 0, width, 0)
        gradient.setColorAt(0.0, QColor(pal.ok))
        gradient.setColorAt(db_to_fraction(-20), QColor(pal.ok))
        gradient.setColorAt(db_to_fraction(-9), QColor(pal.warn))
        gradient.setColorAt(1.0, QColor(pal.danger))
        for channel in range(2):
            y = top + channel * (bar_h + gap)
            bg = QRectF(0, y, width, bar_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.meter_bg))
            painter.drawRoundedRect(bg, 3, 3)
            if self._muted:
                continue
            fraction = db_to_fraction(self._level[channel])
            if fraction > 0:
                painter.setBrush(gradient)
                painter.drawRoundedRect(QRectF(0, y, width * fraction, bar_h), 3, 3)
            hold = db_to_fraction(self._hold[channel])
            if hold > 0.01:
                painter.setBrush(QColor(pal.text))
                painter.drawRect(QRectF(max(0.0, width * hold - 2), y, 2, bar_h))
        painter.setPen(QColor(pal.muted))
        font = painter.font()
        font.setPointSizeF(7.0)
        painter.setFont(font)
        scale_y = top + 2 * (bar_h + gap)
        for tick in TICKS:
            x = width * db_to_fraction(tick)
            painter.drawLine(int(x), int(scale_y), int(x), int(scale_y + 2))
            text = str(tick)
            metrics = painter.fontMetrics()
            text_w = metrics.horizontalAdvance(text)
            tx = min(max(0.0, x - text_w / 2), width - text_w)
            painter.drawText(int(tx), int(scale_y + 2 + metrics.ascent()), text)
        painter.end()
