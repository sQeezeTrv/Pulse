"""Панели «Управление» (запись, трансляция) и «Переходы между сценами»."""

from __future__ import annotations

from PySide6.QtCore import QSize, Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QHBoxLayout, QPushButton, QSpinBox, QVBoxLayout, QWidget

from pulse.engine import catalog
from pulse.engine.outputs import OutputManagerBase
from pulse.engine.states import STATE_ACTIVE, STATE_RECONNECTING, STATE_STARTING, STATE_STOPPING
from pulse.engine.scene_base import SceneCollectionBase as SceneCollection
from pulse.ui import theme
from pulse.ui.dialogs.properties import edit_source_properties

_START_TEXT = {"stream": "Начать трансляцию", "record": "Начать запись"}
_STOP_TEXT = {"stream": "Остановить трансляцию", "record": "Остановить запись"}
_BUSY_TEXT = {
    STATE_STARTING: "Запуск…", STATE_STOPPING: "Остановка…", STATE_RECONNECTING: "Переподключение…",
}
_ICONS = {"stream": "mdi6.broadcast", "record": "mdi6.record-circle-outline"}


def _restyle(widget: QWidget, name: str) -> None:
    widget.setObjectName(name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class ControlsPanel(QWidget):
    toggle_stream = Signal()
    toggle_record = Signal()
    screenshot = Signal()
    open_settings = Signal()

    def __init__(self, outputs: OutputManagerBase, parent=None):
        super().__init__(parent)
        self._buttons: dict[str, QPushButton] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        for kind, signal in (("stream", self.toggle_stream), ("record", self.toggle_record)):
            button = QPushButton(_START_TEXT[kind])
            button.setMinimumHeight(36)
            button.setIconSize(QSize(20, 20))
            theme.bind_icon(button, _ICONS[kind])
            button.clicked.connect(lambda _=False, s=signal: s.emit())
            layout.addWidget(button)
            self._buttons[kind] = button
        row = QHBoxLayout()
        row.setSpacing(8)
        shot = QPushButton("Снимок")
        theme.bind_icon(shot, "mdi6.camera-outline")
        shot.setToolTip("Сохранить кадр программного выхода в PNG")
        shot.clicked.connect(self.screenshot.emit)
        settings = QPushButton("Настройки")
        theme.bind_icon(settings, "mdi6.cog-outline")
        settings.clicked.connect(self.open_settings.emit)
        row.addWidget(shot)
        row.addWidget(settings)
        layout.addLayout(row)
        layout.addStretch(1)
        outputs.state_changed.connect(self.set_state)

    def set_state(self, kind: str, state: str) -> None:
        button = self._buttons[kind]
        if state in _BUSY_TEXT:
            button.setText(_BUSY_TEXT[state])
            button.setEnabled(state != STATE_STOPPING)
            _restyle(button, "Warn")
            return
        button.setEnabled(True)
        if state == STATE_ACTIVE:
            button.setText(_STOP_TEXT[kind])
            _restyle(button, "Danger")
        else:
            button.setText(_START_TEXT[kind])
            _restyle(button, "")
        theme.bind_icon(button, "mdi6.stop-circle-outline" if state == STATE_ACTIVE else _ICONS[kind])


class TransitionsPanel(QWidget):
    def __init__(self, scenes: SceneCollection, parent=None):
        super().__init__(parent)
        self._scenes = scenes
        form = QFormLayout(self)
        form.setContentsMargins(10, 10, 10, 10)
        form.setVerticalSpacing(8)
        self.kind = QComboBox()
        for type_id, name in catalog.list_transition_types():
            self.kind.addItem(name, type_id)
        self.duration = QSpinBox()
        self.duration.setRange(0, 20000)
        self.duration.setSingleStep(50)
        self.duration.setSuffix(" мс")
        self.configure = QPushButton("Настроить…")
        theme.bind_icon(self.configure, "mdi6.cog-outline")
        form.addRow("Переход", self.kind)
        form.addRow("Длительность", self.duration)
        form.addRow(self.configure)
        self.refresh()
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.duration.valueChanged.connect(lambda v: scenes.set_transition_duration(v))
        self.configure.clicked.connect(self._configure)
        scenes.transition_changed.connect(self.refresh)

    def refresh(self) -> None:
        for widget in (self.kind, self.duration):
            widget.blockSignals(True)
        index = self.kind.findData(self._scenes.transition_id)
        if index >= 0:
            self.kind.setCurrentIndex(index)
        self.duration.setValue(self._scenes.transition_ms)
        for widget in (self.kind, self.duration):
            widget.blockSignals(False)

    def _kind_changed(self) -> None:
        self._scenes.set_transition(self.kind.currentData(), self.duration.value())

    def _configure(self) -> None:
        source = self._scenes.transition_source
        if source is not None:
            edit_source_properties(source, self.window(), self._scenes.changed.emit)
