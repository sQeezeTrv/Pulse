"""Backend-neutral audio manager state shared by Python and native engines."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QObject, Signal

CHANNEL_DESKTOP = 1
CHANNEL_MIC = 2
DESKTOP_TYPE = "pulse_output_capture"
MIC_TYPE = "pulse_input_capture"
DESKTOP_NAME = "Звук рабочего стола"
MIC_NAME = "Микрофон"
TRACK_COUNT = 6
SILENCE_DB = -100.0


@dataclass(eq=False)
class AudioEntry:
    source: Any
    uuid: str
    is_global: bool
    owned_ref: bool
    meter: Any | None = None
    fader: Any | None = None
    levels: tuple = field(default_factory=lambda: ([SILENCE_DB] * 2, [SILENCE_DB] * 2))

    @property
    def name(self) -> str:
        return self.source.name


def _db(value: float) -> float:
    if value is None or math.isnan(value):
        return SILENCE_DB
    return max(SILENCE_DB, value) if value != float("-inf") else SILENCE_DB


class AudioManagerBase(QObject):
    """Common Qt-facing state; backend-specific operations stay in subclasses."""

    entries_changed = Signal()
    changed = Signal()
    error = Signal(str)

    def __init__(self, scenes, config, parent=None):
        super().__init__(parent)
        self._scenes = scenes
        self._config = config
        self._globals: dict[int, Any] = {}
        self._entries: dict[str, AudioEntry] = {}
        self._order: list[str] = []
        scenes.items_changed.connect(self.refresh)

    @staticmethod
    def deflection(entry: AudioEntry) -> float:
        return entry.fader.deflection if entry.fader is not None else 1.0

    @staticmethod
    def db(entry: AudioEntry) -> float:
        return entry.fader.db if entry.fader is not None else 0.0

    def set_deflection(self, entry: AudioEntry, value: float) -> None:
        if entry.fader is not None:
            entry.fader.deflection = max(0.0, min(1.0, value))
            self.changed.emit()

    def set_db(self, entry: AudioEntry, db: float) -> None:
        if entry.fader is not None:
            entry.fader.db = db
            self.changed.emit()

    def set_muted(self, entry: AudioEntry, muted: bool) -> None:
        entry.source.muted = muted
        self.changed.emit()

    def set_monitoring(self, entry: AudioEntry, enabled: bool) -> None:
        entry.source.monitoring_enabled = enabled
        self.changed.emit()

    def set_tracks(self, entry: AudioEntry, bitfield: int) -> None:
        entry.source.audio_mixers = bitfield & ((1 << TRACK_COUNT) - 1)
        self.changed.emit()
