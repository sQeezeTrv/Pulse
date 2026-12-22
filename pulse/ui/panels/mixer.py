"""Аудиомикшер: полосы источников с индикатором уровня, фейдером и кнопкой отключения звука."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QScrollArea, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from pulse.engine import catalog
from pulse.engine.audio_base import AudioEntry, AudioManagerBase
from pulse.ui import theme
from pulse.ui.dialogs.audio_dialogs import AdvancedAudioDialog
from pulse.ui.dialogs.properties import edit_source_properties
from pulse.ui.dialogs.source_dialogs import FiltersDialog
from pulse.ui.widgets.meter import LevelMeter

FADER_STEPS = 1000


def _flat_button(icon_name: str, tooltip: str, checkable: bool = False) -> QToolButton:
    button = QToolButton()
    button.setObjectName("Flat")
    button.setToolTip(tooltip)
    button.setCheckable(checkable)
    button.setIconSize(QSize(18, 18))
    theme.bind_icon(button, icon_name)
    return button


class MixerStrip(QFrame):
    def __init__(self, audio: AudioManagerBase, entry: AudioEntry, parent=None):
        super().__init__(parent)
        self.setObjectName("Strip")
        self._audio = audio
        self.entry = entry
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.icon = QLabel()
        self.icon.setFixedWidth(20)
        self._icon_name = catalog.icon_for(entry.source.id)
        self.name = QLabel(entry.name)
        self.name.setObjectName("Heading")
        self.name.setStyleSheet("font-size:13px;")
        self.db_label = QLabel("0.0 дБ")
        self.db_label.setObjectName("Muted")
        self.mute = _flat_button("mdi6.volume-high", "Отключить звук", checkable=True)
        self.mute.toggled.connect(self._mute_toggled)
        self.menu_button = _flat_button("mdi6.dots-vertical", "Дополнительно")
        self.menu_button.clicked.connect(self._show_menu)
        head.addWidget(self.icon)
        head.addWidget(self.name, 1)
        head.addWidget(self.db_label)
        head.addWidget(self.mute)
        head.addWidget(self.menu_button)
        layout.addLayout(head)

        self.meter = LevelMeter()
        layout.addWidget(self.meter)
        self.fader = QSlider(Qt.Orientation.Horizontal)
        self.fader.setObjectName("Fader")
        self.fader.setRange(0, FADER_STEPS)
        self.fader.setValue(round(AudioManagerBase.deflection(entry) * FADER_STEPS))
        self.fader.valueChanged.connect(self._fader_changed)
        layout.addWidget(self.fader)
        self.retheme()
        self._sync_state(force=True)

    def retheme(self) -> None:
        self.icon.setPixmap(theme.icon(self._icon_name).pixmap(QSize(16, 16)))

    # ------------------------------------------------------------------

    def _fader_changed(self, value: int) -> None:
        self._audio.set_deflection(self.entry, value / FADER_STEPS)
        self._update_db()

    def _update_db(self) -> None:
        db = AudioManagerBase.db(self.entry)
        self.db_label.setText("−∞ дБ" if db <= -99 else f"{db:+.1f} дБ")

    def _mute_toggled(self, muted: bool) -> None:
        self._audio.set_muted(self.entry, muted)
        self._apply_mute_visual(muted)

    def _apply_mute_visual(self, muted: bool) -> None:
        name = "mdi6.volume-off" if muted else "mdi6.volume-high"
        theme.bind_icon(self.mute, name, "danger" if muted else None)
        self.mute.setToolTip("Включить звук" if muted else "Отключить звук")
        self.meter.set_muted(muted)

    def _sync_state(self, force: bool = False) -> None:
        source = self.entry.source
        muted = source.muted
        if force or muted != self.mute.isChecked():
            self.mute.blockSignals(True)
            self.mute.setChecked(muted)
            self.mute.blockSignals(False)
            self._apply_mute_visual(muted)
        if not self.fader.isSliderDown():
            target = round(AudioManagerBase.deflection(self.entry) * FADER_STEPS)
            if target != self.fader.value():
                self.fader.blockSignals(True)
                self.fader.setValue(target)
                self.fader.blockSignals(False)
        self._update_db()
        if self.name.text() != self.entry.name:
            self.name.setText(self.entry.name)

    def tick(self) -> None:
        magnitude, peak = self.entry.levels
        self.meter.update_levels(magnitude, peak)
        self._sync_state()

    # ------------------------------------------------------------------

    def _show_menu(self) -> None:
        menu = QMenu(self)
        window = self.window()
        menu.addAction(theme.icon("mdi6.cog-outline"), "Свойства…",
                       lambda: edit_source_properties(self.entry.source, window))
        menu.addAction(theme.icon("mdi6.filter-outline"), "Фильтры…",
                       lambda: FiltersDialog(self.entry.source, window).exec())
        menu.addAction(theme.icon("mdi6.tune"), "Расширенные свойства звука…",
                       lambda: AdvancedAudioDialog(self._audio, window).exec())
        menu.addSeparator()
        monitor = menu.addAction("Слушать через устройство мониторинга")
        monitor.setCheckable(True)
        monitor.setChecked(self.entry.source.monitoring_enabled)
        monitor.toggled.connect(lambda on: self._audio.set_monitoring(self.entry, on))
        menu.exec(self.menu_button.mapToGlobal(self.menu_button.rect().bottomLeft()))


class MixerPanel(QWidget):
    """Полосы микшера в сетке: число колонок подстраивается под ширину панели."""

    STRIP_MIN_WIDTH = 420

    def __init__(self, audio: AudioManagerBase, parent=None):
        super().__init__(parent)
        self._audio = audio
        self._strips: dict[str, MixerStrip] = {}
        self._order: list[str] = []
        self._decay = 20.0
        self._columns = 1
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._host = QWidget()
        outer = QVBoxLayout(self._host)
        outer.setContentsMargins(8, 8, 8, 8)
        self._grid = QGridLayout()
        self._grid.setSpacing(8)
        outer.addLayout(self._grid)
        self._empty = QLabel("Нет источников со звуком")
        self._empty.setObjectName("Hint")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self._empty)
        outer.addStretch(1)
        self._scroll.setWidget(self._host)
        layout.addWidget(self._scroll, 1)
        audio.entries_changed.connect(self.rebuild)
        self.rebuild()

    def rebuild(self) -> None:
        entries = self._audio.entries()
        wanted = [entry.uuid for entry in entries]
        for uuid in [key for key in self._strips if key not in wanted]:
            strip = self._strips.pop(uuid)
            self._grid.removeWidget(strip)
            strip.deleteLater()
        for entry in entries:
            if entry.uuid not in self._strips:
                strip = MixerStrip(self._audio, entry)
                strip.meter.set_decay(self._decay)
                self._strips[entry.uuid] = strip
        self._order = wanted
        self._empty.setVisible(not entries)
        self._relayout(force=True)

    def _relayout(self, force: bool = False) -> None:
        columns = max(1, self._scroll.viewport().width() // self.STRIP_MIN_WIDTH)
        if columns == self._columns and not force:
            return
        self._columns = columns
        for strip in self._strips.values():
            self._grid.removeWidget(strip)
        for position, uuid in enumerate(self._order):
            self._grid.addWidget(self._strips[uuid], position // columns, position % columns)
        for column in range(columns):
            self._grid.setColumnStretch(column, 1)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def set_decay(self, db_per_second: float) -> None:
        self._decay = db_per_second
        for strip in self._strips.values():
            strip.meter.set_decay(db_per_second)

    def retheme(self) -> None:
        for strip in self._strips.values():
            strip.retheme()

    def tick(self) -> None:
        for strip in self._strips.values():
            strip.tick()
