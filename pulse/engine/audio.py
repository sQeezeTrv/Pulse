"""Аудиомикшер: глобальные входы (рабочий стол, микрофон), звук источников сцены,
измерители уровня и фейдеры libobs."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from pylibobs import (
    Fader,
    FaderType,
    PeakMeterType,
    Properties,
    Source,
    VolumeMeter,
    audio_monitoring_available,
    enum_audio_monitoring_devices,
    set_audio_monitoring_device,
)
from pylibobs._ffi import ffi, get_lib

from pulse.config import AudioConfig
from pulse.engine.catalog import output_flags, source_has_audio
from pulse.engine.scenes import SceneCollection
from pulse.engine.util import adopt_borrowed, dispose_source, drop_ref, unique_name

log = logging.getLogger(__name__)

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
    source: Source
    uuid: str
    is_global: bool
    owned_ref: bool            # держим собственную ссылку (не скопированную из коллекции)
    meter: VolumeMeter | None = None
    fader: Fader | None = None
    levels: tuple = field(default_factory=lambda: ([SILENCE_DB] * 2, [SILENCE_DB] * 2))

    @property
    def name(self) -> str:
        return self.source.name


def _db(value: float) -> float:
    if value is None or math.isnan(value):
        return SILENCE_DB
    return max(SILENCE_DB, value) if value != float("-inf") else SILENCE_DB


class AudioManager(QObject):
    entries_changed = Signal()
    changed = Signal()
    error = Signal(str)

    def __init__(self, scenes: SceneCollection, config: AudioConfig, parent=None):
        super().__init__(parent)
        self._scenes = scenes
        self._config = config
        self._globals: dict[int, Source] = {}
        self._entries: dict[str, AudioEntry] = {}
        self._order: list[str] = []
        # switch_scene() always emits items_changed after scene_switched;
        # listening to both signals refreshes the mixer twice per switch.
        scenes.items_changed.connect(self.refresh)

    # ==================================================================
    # Глобальные входы
    # ==================================================================

    def channel_map(self) -> dict[str, str]:
        return {str(channel): source.name for channel, source in self._globals.items()}

    def claim(self, leftovers: list[Source], channel_map: dict[str, str]) -> None:
        """Забрать загруженные из проекта входы, назначенные глобальным каналам."""
        by_name = {source.name: source for source in leftovers}
        for raw_channel, name in channel_map.items():
            try:
                channel = int(raw_channel)
            except (TypeError, ValueError):
                log.warning("Пропущен аудиоканал с некорректным номером: %r", raw_channel)
                continue
            if not isinstance(name, str):
                log.warning("Пропущено имя источника для аудиоканала %s", channel)
                continue
            source = by_name.pop(name, None)
            if source is None:
                continue
            previous = self._globals.get(channel)
            self._globals[channel] = source
            get_lib().obs_set_output_source(channel, source._ptr)
            if previous is not None:
                dispose_source(previous)
        for source in by_name.values():
            dispose_source(source)

    def clear_globals(self) -> None:
        for channel in list(self._globals):
            self._remove_global(channel)
        self.refresh()

    def ensure_defaults(self) -> None:
        self._ensure_global(CHANNEL_DESKTOP, self._config.desktop_audio, DESKTOP_TYPE, DESKTOP_NAME,
                            self._config.desktop_device)
        self._ensure_global(CHANNEL_MIC, self._config.mic_audio, MIC_TYPE, MIC_NAME, self._config.mic_device)
        self.apply_monitoring(self._config)
        self.refresh()

    def _ensure_global(self, channel: int, enabled: bool, type_id: str, name: str, device: str) -> None:
        existing = self._globals.get(channel)
        if not enabled:
            if existing is not None:
                self._remove_global(channel)
            return
        if existing is not None:
            return
        try:
            source = Source.create(type_id, unique_name(name), {"device_id": device or "default"})
        except RuntimeError as exc:
            self.error.emit(f"Аудиовход «{name}» недоступен: {exc}")
            return
        try:
            get_lib().obs_set_output_source(channel, source._ptr)
        except Exception as exc:
            # Do not publish a source as active until libobs accepts it.
            # Otherwise the mixer keeps a stale entry and the native source
            # reference leaks after a failed channel assignment.
            dispose_source(source)
            self.error.emit(f"Не удалось подключить аудиовход «{name}»: {exc}")
            return
        self._globals[channel] = source

    def _remove_global(self, channel: int) -> None:
        source = self._globals.pop(channel, None)
        if source is None:
            return
        self._drop_entry(source.uuid)
        get_lib().obs_set_output_source(channel, ffi.NULL)
        dispose_source(source)

    def apply_config(self, config: AudioConfig) -> None:
        """Применить изменения из диалога настроек без лишнего перезапуска устройств."""
        previous = self._config
        self._config = config
        devices_changed = (
            config.desktop_audio != previous.desktop_audio
            or config.desktop_device != previous.desktop_device
            or config.mic_audio != previous.mic_audio
            or config.mic_device != previous.mic_device
        )
        for channel, enabled, type_id, name, device, old_device in (
            (CHANNEL_DESKTOP, config.desktop_audio, DESKTOP_TYPE, DESKTOP_NAME,
             config.desktop_device, previous.desktop_device),
            (CHANNEL_MIC, config.mic_audio, MIC_TYPE, MIC_NAME,
             config.mic_device, previous.mic_device),
        ):
            self._ensure_global(channel, enabled, type_id, name, device)
            source = self._globals.get(channel)
            # obs_source_update() may make a capture plugin reopen its device.
            # Do not do that on every unrelated Settings → Apply operation.
            if source is not None and device and device != old_device:
                source.update({"device_id": device})
        peak = PeakMeterType.TRUE_PEAK if config.peak_type == "true" else PeakMeterType.SAMPLE_PEAK
        old_peak = PeakMeterType.TRUE_PEAK if previous.peak_type == "true" else PeakMeterType.SAMPLE_PEAK
        if peak != old_peak:
            for entry in self._entries.values():
                if entry.meter is not None:
                    entry.meter.set_peak_meter_type(peak)
        if (config.monitoring_device_name, config.monitoring_device_id) != (
            previous.monitoring_device_name, previous.monitoring_device_id
        ):
            self.apply_monitoring(config)
        if devices_changed:
            self.refresh()
        self.changed.emit()

    @staticmethod
    def apply_monitoring(config: AudioConfig) -> None:
        if not audio_monitoring_available():
            return
        name, dev_id = config.monitoring_device_name, config.monitoring_device_id or "default"
        if not name:
            for device in enum_audio_monitoring_devices():
                if device.id == dev_id:
                    name = device.name
                    break
        try:
            set_audio_monitoring_device(name or "Default", dev_id)
        except Exception:
            log.debug("Не удалось выбрать устройство мониторинга", exc_info=True)

    @staticmethod
    def input_devices(type_id: str) -> list[tuple[str, str]]:
        """[(название, device_id)] для источника захвата звука."""
        try:
            props = Properties.from_source_id(type_id)
            return [(item.name, str(item.value)) for item in props["device_id"].items]
        except Exception:
            log.debug("Не удалось получить список устройств %s", type_id, exc_info=True)
            return []

    # ==================================================================
    # Записи микшера
    # ==================================================================

    def entries(self) -> list[AudioEntry]:
        return [self._entries[uuid] for uuid in self._order if uuid in self._entries]

    def level(self, entry: AudioEntry):
        return entry.levels

    def refresh(self) -> None:
        wanted: list[tuple[Source, bool, bool]] = []
        seen: set[str] = set()
        for channel in sorted(self._globals):
            source = self._globals[channel]
            wanted.append((source, True, False))
            seen.add(source.uuid)
        for ref in self._scenes.items():
            source = ref.source
            if ref.is_scene or source.uuid in seen:
                continue
            if source_has_audio(output_flags(source.id)):
                seen.add(source.uuid)
                wanted.append((source, False, True))

        wanted_ids = [source.uuid for source, _g, _c in wanted]
        for uuid in [key for key in self._entries if key not in wanted_ids]:
            self._drop_entry(uuid)
        for source, is_global, copy_ref in wanted:
            if source.uuid not in self._entries:
                self._create_entry(source, is_global, copy_ref)
        self._order = wanted_ids
        self.entries_changed.emit()

    def _create_entry(self, source: Source, is_global: bool, copy_ref: bool) -> None:
        held = adopt_borrowed(source) if copy_ref else source
        entry = AudioEntry(source=held, uuid=held.uuid, is_global=is_global, owned_ref=copy_ref)
        try:
            peak = PeakMeterType.TRUE_PEAK if self._config.peak_type == "true" else PeakMeterType.SAMPLE_PEAK
            meter = VolumeMeter.create(peak)
            entry.meter = meter
            meter.attach(held)

            def on_levels(magnitude, peak_levels, _input_peak, _entry=entry):
                _entry.levels = ([_db(v) for v in magnitude[:2]], [_db(v) for v in peak_levels[:2]])

            meter.add_callback(on_levels)
            fader = Fader.create(FaderType.IEC)
            entry.fader = fader
            fader.attach(held)
        except Exception:
            # A wrapper created just before a failed attach/callback must not
            # be lost: release() also detaches and unregisters its callbacks.
            for tool in (entry.fader, entry.meter):
                if tool is not None:
                    try:
                        tool.release()
                    except Exception:
                        log.debug("Не удалось освободить аудиоизмеритель", exc_info=True)
            entry.fader = None
            entry.meter = None
            log.debug("Не удалось создать измеритель для %s", held.name, exc_info=True)
        self._entries[entry.uuid] = entry

    def _drop_entry(self, uuid: str) -> None:
        entry = self._entries.pop(uuid, None)
        if entry is None:
            return
        for tool in (entry.meter, entry.fader):
            if tool is not None:
                try:
                    tool.release()
                except Exception:
                    log.debug("release failed", exc_info=True)
        if entry.owned_ref:
            drop_ref(entry.source)

    # ==================================================================
    # Управление
    # ==================================================================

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

    # ==================================================================

    def shutdown(self) -> None:
        for uuid in list(self._entries):
            self._drop_entry(uuid)
        self._order.clear()
        lib = get_lib()
        for channel, source in list(self._globals.items()):
            lib.obs_set_output_source(channel, ffi.NULL)
            dispose_source(source)
        self._globals.clear()
