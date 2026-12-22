"""Расширенные свойства звука: громкость, баланс, задержка, мониторинг, дорожки."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QHeaderView, QSlider, QSpinBox, QTableWidget,
    QVBoxLayout, QWidget, QHBoxLayout, QLabel,
)

from pulse.engine.audio_base import TRACK_COUNT, AudioManagerBase


def _centered(widget: QWidget) -> QWidget:
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(widget)
    return holder


class AdvancedAudioDialog(QDialog):
    HEADERS = ["Источник", "Громкость (дБ)", "Баланс", "Смещение (мс)", "Мониторинг"] + [
        f"Дор. {i}" for i in range(1, TRACK_COUNT + 1)
    ]

    def __init__(self, audio: AudioManagerBase, parent=None):
        super().__init__(parent)
        self._audio = audio
        self.setWindowTitle("Расширенные свойства звука")
        self.resize(900, 360)
        layout = QVBoxLayout(self)
        entries = audio.entries()
        self.table = QTableWidget(len(entries), len(self.HEADERS))
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 200)
        for column in range(1, len(self.HEADERS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for row, entry in enumerate(entries):
            self._fill_row(row, entry)
        layout.addWidget(self.table, 1)
        if not entries:
            layout.addWidget(QLabel("Нет источников со звуком."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

    def _fill_row(self, row: int, entry) -> None:
        source = entry.source
        self.table.setItem(row, 0, self._text_item(entry.name))

        db = QDoubleSpinBox()
        db.setRange(-100.0, 26.0)
        db.setDecimals(1)
        db.setSingleStep(0.5)
        db.setValue(max(-100.0, AudioManagerBase.db(entry)))
        db.setKeyboardTracking(False)
        db.valueChanged.connect(lambda v, e=entry: self._audio.set_db(e, v))
        self.table.setCellWidget(row, 1, db)

        balance = QSlider(Qt.Orientation.Horizontal)
        balance.setRange(0, 100)
        balance.setValue(round(source.balance * 100))
        balance.setMinimumWidth(110)
        balance.valueChanged.connect(lambda v, s=source: setattr(s, "balance", v / 100.0))
        self.table.setCellWidget(row, 2, balance)

        offset = QSpinBox()
        offset.setRange(-20000, 20000)
        offset.setSuffix(" мс")
        offset.setValue(round(source.sync_offset / 1_000_000))
        offset.setKeyboardTracking(False)
        offset.valueChanged.connect(lambda v, s=source: setattr(s, "sync_offset", int(v) * 1_000_000))
        self.table.setCellWidget(row, 3, offset)

        monitor = QCheckBox("Слушать")
        monitor.setChecked(source.monitoring_enabled)
        monitor.toggled.connect(lambda v, e=entry: self._audio.set_monitoring(e, v))
        self.table.setCellWidget(row, 4, _centered(monitor))

        mask = source.audio_mixers
        for track in range(TRACK_COUNT):
            box = QCheckBox()
            box.setChecked(bool(mask & (1 << track)))
            box.toggled.connect(lambda v, e=entry, t=track: self._toggle_track(e, t, v))
            self.table.setCellWidget(row, 5 + track, _centered(box))
        self.table.setRowHeight(row, 38)

    def _toggle_track(self, entry, track: int, enabled: bool) -> None:
        mask = entry.source.audio_mixers
        mask = mask | (1 << track) if enabled else mask & ~(1 << track)
        self._audio.set_tracks(entry, mask)

    @staticmethod
    def _text_item(text: str):
        from PySide6.QtWidgets import QTableWidgetItem
        return QTableWidgetItem(text)
