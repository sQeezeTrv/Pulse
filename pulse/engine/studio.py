"""Фасад движка: связывает libobs, сцены, звук, выводы и хранение коллекций сцен."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from pulse import paths
from pulse.config import AppConfig, atomic_write_text
DEFAULT_SCENE_NAME = "Сцена"

log = logging.getLogger(__name__)

COLLECTION_FORMAT = 1
DEFAULT_COLLECTION = "default"
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class Studio(QObject):
    video_reset = Signal()            # изменились разрешение/FPS холста
    collection_changed = Signal()     # открыта другая коллекция сцен
    notice = Signal(str)              # сообщение для строки состояния
    error = Signal(str)

    def __init__(self, config: AppConfig, parent=None, *, runtime=None):
        super().__init__(parent)
        self.config = config
        if runtime is not None:
            self.runtime = runtime
        else:
            backend = os.environ.get("PULSE_ENGINE_BACKEND", "python").strip().lower()
            if backend in {"c", "native"}:
                from pulse.engine.native_runtime import NativeObsRuntime
                self.runtime = NativeObsRuntime(config)
                log.info("Используется нативный C Engine")
            else:
                from pulse.engine.runtime import ObsRuntime
                self.runtime = ObsRuntime(config)
        self.scenes: SceneCollection | None = None
        self.audio: AudioManager | None = None
        self.outputs: OutputManager | None = None
        self.collection_name = config.ui.last_collection or DEFAULT_COLLECTION
        self.restart_required = False
        self._loading = False
        self._shutdown_started = False

    # ==================================================================
    # Запуск / остановка
    # ==================================================================

    def start(self) -> None:
        try:
            self.runtime.start()
            if getattr(self.runtime, "native", None) is not None:
                from pulse.engine.native_scenes import NativeSceneCollection
                self.scenes = NativeSceneCollection(
                    self.runtime.native, self.runtime.canvas_size, self
                )
            else:
                from pulse.engine.scenes import SceneCollection
                self.scenes = SceneCollection(self.runtime.canvas_size, self)
            if getattr(self.runtime, "native", None) is not None:
                from pulse.engine.native_audio import NativeAudioManager
                self.audio = NativeAudioManager(
                    self.scenes, self.config.audio, self.runtime.native, self
                )
            else:
                from pulse.engine.audio import AudioManager
                self.audio = AudioManager(self.scenes, self.config.audio, self)
            if getattr(self.runtime, "native", None) is not None:
                from pulse.engine.native_outputs import NativeOutputManager
                self.outputs = NativeOutputManager(
                    self.config, self.runtime.native, self
                )
            else:
                from pulse.engine.outputs import OutputManager
                self.outputs = OutputManager(self.config, self)
            for emitter in (self.scenes, self.audio, self.outputs):
                emitter.error.connect(self.error)
            self._open_collection(self.collection_name)
        except Exception:
            # Startup is transactional: never leave a half-built Studio alive.
            # In particular, do not call shutdown() here because it saves the
            # partially restored collection over the user's last good file.
            for label, cleanup in (
                ("audio manager", self.audio.shutdown if self.audio is not None else None),
                ("scene collection", self.scenes.shutdown if self.scenes is not None else None),
                ("libobs runtime", self.runtime.shutdown),
            ):
                if cleanup is None:
                    continue
                try:
                    cleanup()
                except Exception:
                    log.exception("Не удалось очистить %s после ошибки запуска", label)
            self.outputs = None
            self.audio = None
            self.scenes = None
            raise

    def shutdown(self) -> None:
        # Teardown touches native libobs objects and must run only once.
        if self._shutdown_started:
            return
        self._shutdown_started = True

        # A failure in one subsystem must not prevent the remaining native
        # resources (especially libobs itself) from being shut down.
        steps = []
        if self.outputs is not None:
            steps.append(("остановить выводы", self.outputs.stop_all_blocking))
        if self.scenes is not None:
            steps.append(("сохранить коллекцию сцен", self.save_collection))
        if self.audio is not None:
            steps.append(("остановить аудиоменеджер", self.audio.shutdown))
        if self.scenes is not None:
            steps.append(("освободить коллекцию сцен", self.scenes.shutdown))
        steps.append(("остановить libobs", self.runtime.shutdown))

        for label, cleanup in steps:
            try:
                cleanup()
            except Exception:
                log.exception("Не удалось %s при завершении Pulse", label)

    # ==================================================================
    # Коллекции сцен
    # ==================================================================

    @staticmethod
    def collection_path(name: str) -> Path:
        safe = _BAD_NAME.sub("_", name).strip() or DEFAULT_COLLECTION
        return paths.collections_dir() / f"{safe}.json"

    @staticmethod
    def list_collections() -> list[str]:
        names = sorted(p.stem for p in paths.collections_dir().glob("*.json"))
        return names or [DEFAULT_COLLECTION]

    def _snapshot(self) -> dict:
        data = {"format": COLLECTION_FORMAT}
        data.update(self.scenes.serialize())
        data["audio_channels"] = self.audio.channel_map()
        return data

    def save_collection(self) -> None:
        if self._loading or self.scenes is None or self.scenes.current_scene is None:
            return
        atomic_write_text(
            self.collection_path(self.collection_name),
            json.dumps(self._snapshot(), ensure_ascii=False, indent=1),
        )

    def _open_collection(self, name: str) -> None:
        # Validate the file before changing the active collection. A damaged
        # collection must never be mistaken for a new, empty one.
        data = self._read_file(self.collection_path(name))
        previous_name = self.collection_name
        previous_data = (
            self._snapshot()
            if self.scenes is not None and self.scenes.current_scene is not None
            else None
        )
        self._loading = True
        try:
            self.audio.clear_globals()
            if data is not None:
                leftovers = self.scenes.restore(data)
                self.audio.claim(leftovers, data.get("audio_channels", {}))
            else:
                self.scenes.clear()
                self.scenes.create_scene(DEFAULT_SCENE_NAME)
            self.audio.ensure_defaults()
            self.collection_name = name
        except Exception:
            # Collection switching is transactional: if restoring the target
            # fails, reconstruct the previous in-memory collection and audio
            # routing instead of leaving Studio with a half-loaded project.
            if previous_data is not None:
                try:
                    self.audio.clear_globals()
                    leftovers = self.scenes.restore(previous_data)
                    self.audio.claim(
                        leftovers, previous_data.get("audio_channels", {})
                    )
                    self.audio.ensure_defaults()
                except Exception:
                    log.exception(
                        "Не удалось восстановить коллекцию «%s» после ошибки открытия «%s»",
                        previous_name, name,
                    )
            self.collection_name = previous_name
            raise
        finally:
            self._loading = False
        self.config.ui.last_collection = name
        self.collection_changed.emit()

    @staticmethod
    def _read_file(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise ValueError(f"Не удалось прочитать коллекцию «{path.stem}»: {exc}") from exc
        valid = isinstance(data, dict) and isinstance(data.get("sources"), list)
        if valid:
            scene_order = data.get("scene_order", [])
            transition = data.get("transition", {})
            current_scene = data.get("current_scene")
            audio_channels = data.get("audio_channels", {})
            valid = (
                isinstance(scene_order, list)
                and all(isinstance(name, str) for name in scene_order)
                and isinstance(transition, dict)
                and (current_scene is None or isinstance(current_scene, str))
                and isinstance(audio_channels, dict)
            )
        if not valid:
            raise ValueError(f"Файл «{path.name}» не имеет корректного формата коллекции Pulse.")
        return data

    def switch_collection(self, name: str) -> None:
        if name == self.collection_name:
            return
        self.save_collection()
        self._open_collection(name)
        self.notice.emit(f"Коллекция сцен: {name}")

    def new_collection(self, name: str) -> bool:
        name = _BAD_NAME.sub("_", name).strip()
        if not name or self.collection_path(name).exists():
            self.error.emit("Коллекция с таким именем уже существует или имя пустое.")
            return False
        previous_name = self.collection_name
        try:
            self.save_collection()
            # A missing collection file means _open_collection creates a fresh
            # default scene, while retaining its normal rollback guarantees.
            self._open_collection(name)
            self.save_collection()
        except Exception as exc:
            if self.collection_name != previous_name:
                try:
                    self._open_collection(previous_name)
                except Exception:
                    log.exception(
                        "Не удалось вернуться к коллекции «%s» после ошибки создания «%s»",
                        previous_name, name,
                    )
            self.error.emit(f"Не удалось создать коллекцию «{name}»: {exc}")
            return False
        return True

    def delete_collection(self, name: str) -> bool:
        if name == self.collection_name or len(self.list_collections()) <= 1:
            self.error.emit("Нельзя удалить текущую или единственную коллекцию.")
            return False
        try:
            self.collection_path(name).unlink()
        except OSError as exc:
            self.error.emit(str(exc))
            return False
        return True

    def export_collection(self, target: Path) -> None:
        atomic_write_text(target, json.dumps(self._snapshot(), ensure_ascii=False, indent=1))

    def import_collection(self, source: Path) -> bool:
        try:
            data = self._read_file(source)
        except (OSError, ValueError) as exc:
            self.error.emit(str(exc))
            return False
        if data is None:
            self.error.emit("Файл не похож на коллекцию сцен Pulse.")
            return False
        name = self._free_collection_name(source.stem)
        target = self.collection_path(name)
        try:
            atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=1))
            self.switch_collection(name)
        except Exception as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                log.exception("Не удалось удалить неудачно импортированную коллекцию %s", target)
            self.error.emit(f"Не удалось импортировать коллекцию: {exc}")
            return False
        return True

    def _free_collection_name(self, base: str) -> str:
        base = _BAD_NAME.sub("_", base).strip() or DEFAULT_COLLECTION
        name, index = base, 2
        while self.collection_path(name).exists():
            name = f"{base} {index}"
            index += 1
        return name

    # ==================================================================
    # Применение настроек
    # ==================================================================

    def apply_settings(self, new: AppConfig) -> list[str]:
        """Применить новую конфигурацию. Возвращает список предупреждений."""
        notes: list[str] = []
        new.sanitize()
        old = self.config

        video_changed = copy.deepcopy(old.video) != new.video
        audio_changed = old.audio != new.audio
        previous_preview_fps = old.general.preview_fps
        preview_fps_changed = previous_preview_fps != new.general.preview_fps
        if preview_fps_changed:
            old.general.preview_fps = new.general.preview_fps
            try:
                self.runtime.apply_preview_fps(
                    new.general.preview_fps, previous_fps=previous_preview_fps
                )
            except Exception as exc:
                log.exception("Не удалось изменить частоту предпросмотра")
                notes.append(f"Не удалось изменить частоту предпросмотра: {exc}")
                old.general.preview_fps = previous_preview_fps
                new.general.preview_fps = previous_preview_fps
        if video_changed:
            if self.outputs.is_busy():
                notes.append("Разрешение и FPS нельзя менять во время записи или трансляции — "
                             "параметры видео не применены.")
                new.video = copy.deepcopy(old.video)
            else:
                try:
                    self.runtime.apply_video(new.video)
                    self.scenes.set_canvas_size(self.runtime.canvas_size)
                    self.video_reset.emit()
                except RuntimeError as exc:
                    notes.append(f"Не удалось применить параметры видео: {exc}")
                    new.video = copy.deepcopy(old.video)

        if (new.audio.sample_rate, new.audio.stereo) != (old.audio.sample_rate, old.audio.stereo):
            self.restart_required = True
            notes.append("Частота дискретизации и число каналов применятся после перезапуска Pulse.")

        old.general = new.general
        old.video = new.video
        old.audio = new.audio
        old.record = new.record
        old.stream = new.stream
        old.hotkeys = new.hotkeys
        if audio_changed:
            self.audio.apply_config(old.audio)
        old.save()
        return notes
