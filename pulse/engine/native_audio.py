"""Audio manager backed by the native C Engine audio ABI."""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QTimer

from pulse.engine.audio import (
    AudioEntry, AudioManager, CHANNEL_DESKTOP, CHANNEL_MIC,
    DESKTOP_NAME, DESKTOP_TYPE, MIC_NAME, MIC_TYPE, SILENCE_DB, TRACK_COUNT,
    _db,
)
from pulse.engine.catalog import output_flags, source_has_audio
from pulse.engine.config import AudioConfig
from pulse.engine.util import dispose_source, unique_name
from pulse.native_engine import NativeEngine, NativeSource

log = logging.getLogger(__name__)


class NativeAudioManager(AudioManager):
    def __init__(self, scenes, config: AudioConfig, engine: NativeEngine, parent=None):
        self.engine = engine
        super().__init__(scenes, config, parent)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(33)
        self._poll_timer.timeout.connect(self._poll_levels)
        self._poll_timer.start()

    @property
    def channel_map(self) -> dict[str, str]:
        return {str(channel): source.name for channel, source in self._globals.items()}

    def claim(self, leftovers: list[NativeSource], channel_map: dict[str, str]) -> None:
        by_name = {source.name: source for source in leftovers}
        for raw_channel, name in channel_map.items():
            try:
                channel = int(raw_channel)
            except (TypeError, ValueError):
                log.warning("Пропущен аудиоканал с некорректным номером: %r", raw_channel)
                continue
            source = by_name.pop(name, None) if isinstance(name, str) else None
            if source is None:
                continue
            previous = self._globals.get(channel)
            try:
                self.engine.set_audio_channel(channel, source)
                self._globals[channel] = source
                if previous is not None:
                    dispose_source(previous)
            except Exception as exc:
                dispose_source(source)
                self.error.emit(f"Не удалось восстановить аудиоканал {channel}: {exc}")
        for source in by_name.values():
            dispose_source(source)
        self.refresh()

    def clear_globals(self) -> None:
        for channel in list(self._globals):
            self._remove_global(channel)
        self.refresh()

    def ensure_defaults(self) -> None:
        self._ensure_global(
            CHANNEL_DESKTOP, self._config.desktop_audio,
            DESKTOP_TYPE, DESKTOP_NAME, self._config.desktop_device,
        )
        self._ensure_global(
            CHANNEL_MIC, self._config.mic_audio,
            MIC_TYPE, MIC_NAME, self._config.mic_device,
        )
        self.apply_monitoring(self._config)
        self.refresh()

    def _ensure_global(
        self, channel: int, enabled: bool, type_id: str, name: str, device: str
    ) -> None:
        existing = self._globals.get(channel)
        if not enabled:
            if existing is not None:
                self._remove_global(channel)
            return
        if existing is not None:
            return
        source = None
        try:
            settings = self.engine.source_defaults(type_id)
            settings["device_id"] = device or "default"
            source = self.engine.create_source(
                type_id, unique_name(name), settings
            )
            self.engine.set_audio_channel(channel, source)
            self._globals[channel] = source
        except Exception as exc:
            if source is not None:
                dispose_source(source)
            self.error.emit(f"Аудиовход «{name}» недоступен: {exc}")

    def _remove_global(self, channel: int) -> None:
        source = self._globals.pop(channel, None)
        if source is None:
            return
        self._drop_entry(source.uuid)
        try:
            self.engine.set_audio_channel(channel, None)
        finally:
            dispose_source(source)

    def apply_config(self, config: AudioConfig) -> None:
        previous = self._config
        self._config = config
        for channel, enabled, type_id, name, device, old_device in (
            (CHANNEL_DESKTOP, config.desktop_audio, DESKTOP_TYPE, DESKTOP_NAME,
             config.desktop_device, previous.desktop_device),
            (CHANNEL_MIC, config.mic_audio, MIC_TYPE, MIC_NAME,
             config.mic_device, previous.mic_device),
        ):
            self._ensure_global(channel, enabled, type_id, name, device)
            source = self._globals.get(channel)
            if source is not None and device and device != old_device:
                settings = source.settings()
                settings["device_id"] = device
                source.update(settings)

        if config.peak_type != previous.peak_type:
            peak = "true" if config.peak_type == "true" else "sample"
            for entry in self._entries.values():
                if entry.meter is not None:
                    entry.meter.set_peak_type(peak)

        if (
            config.monitoring_device_name, config.monitoring_device_id
        ) != (
            previous.monitoring_device_name, previous.monitoring_device_id
        ):
            self.apply_monitoring(config)
        self.refresh()

    def apply_monitoring(self, config: AudioConfig) -> None:
        if not self.engine.audio_monitoring_available():
            return
        name = config.monitoring_device_name
        device_id = config.monitoring_device_id or "default"
        if not name:
            name = next(
                (device_name for device_name, current_id in self.engine.audio_monitoring_devices()
                 if current_id == device_id),
                "Default",
            )
        try:
            self.engine.set_audio_monitoring_device(name, device_id)
        except Exception:
            log.debug("Не удалось выбрать устройство мониторинга", exc_info=True)

    def monitoring_available(self) -> bool:
        return self.engine.audio_monitoring_available()

    def monitoring_devices(self) -> list[tuple[str, str]]:
        return self.engine.audio_monitoring_devices()

    def set_monitoring_device(self, name: str, device_id: str) -> None:
        self.engine.set_audio_monitoring_device(name, device_id)

    def entries(self) -> list[AudioEntry]:
        return [self._entries[uuid] for uuid in self._order if uuid in self._entries]

    def level(self, entry: AudioEntry):
        return entry.levels

    def refresh(self) -> None:
        wanted: list[tuple[NativeSource, bool]] = []
        seen: set[str] = set()
        for channel in sorted(self._globals):
            source = self._globals[channel]
            wanted.append((source, True))
            seen.add(source.uuid)
        for ref in self._scenes.items():
            source = ref.source
            if ref.is_scene or source.uuid in seen:
                continue
            if source_has_audio(output_flags(source.id)):
                seen.add(source.uuid)
                wanted.append((source, False))

        wanted_ids = [source.uuid for source, _ in wanted]
        for uuid in [key for key in self._entries if key not in wanted_ids]:
            self._drop_entry(uuid)
        for source, is_global in wanted:
            if source.uuid not in self._entries:
                self._create_entry(source, is_global)
        self._order = wanted_ids
        self.entries_changed.emit()

    def _create_entry(self, source: NativeSource, is_global: bool) -> None:
        entry = AudioEntry(
            source=source, uuid=source.uuid, is_global=is_global, owned_ref=False
        )
        try:
            peak = "true" if self._config.peak_type == "true" else "sample"
            entry.meter = self.engine.create_audio_meter(
                source, mapping="iec", peak_type=peak
            )
            entry.fader = self.engine.create_audio_fader(source, fader_type="iec")
        except Exception:
            for tool in (entry.fader, entry.meter):
                if tool is not None:
                    try:
                        tool.release()
                    except Exception:
                        log.debug("Не удалось освободить native audio handle", exc_info=True)
            entry.fader = None
            entry.meter = None
            log.debug("Не удалось создать нативный аудиомикшер для %s", source.name, exc_info=True)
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
                    log.debug("Native audio release failed", exc_info=True)

    def _poll_levels(self) -> None:
        for entry in tuple(self._entries.values()):
            if entry.meter is None:
                continue
            try:
                values = entry.meter.levels()
                magnitude = [_db(value) for value in values["magnitude"][:2]]
                peak = [_db(value) for value in values["peak"][:2]]
                while len(magnitude) < 2:
                    magnitude.append(SILENCE_DB)
                while len(peak) < 2:
                    peak.append(SILENCE_DB)
                entry.levels = (magnitude, peak)
            except Exception:
                log.debug("Не удалось прочитать уровни %s", entry.name, exc_info=True)
        self.levels_changed.emit()

    def shutdown(self) -> None:
        self._poll_timer.stop()
        for uuid in list(self._entries):
            self._drop_entry(uuid)
        self._order.clear()
        for channel in list(self._globals):
            self._remove_global(channel)
        self._globals.clear()
