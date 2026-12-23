"""ctypes host adapter for the Pulse native C Engine.

The adapter owns the C engine handle and exposes Python objects rather than
raw libobs pointers. It is intentionally independent from the legacy
pylibobs runtime until the full backend migration is ready.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
from pathlib import Path
from typing import Any

from pulse import bootstrap, paths
from pulse.module_discovery import discover_obs_modules


class _MediaConfig(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("graphics_module", ctypes.c_char_p),
        ("base_width", ctypes.c_uint32),
        ("base_height", ctypes.c_uint32),
        ("output_width", ctypes.c_uint32),
        ("output_height", ctypes.c_uint32),
        ("fps_num", ctypes.c_uint32),
        ("fps_den", ctypes.c_uint32),
        ("sample_rate", ctypes.c_uint32),
        ("scale_type", ctypes.c_int),
        ("speakers", ctypes.c_int),
        ("nix_platform", ctypes.c_int),
    ]


class _Transform(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("position_x", ctypes.c_double),
        ("position_y", ctypes.c_double),
        ("scale_x", ctypes.c_double),
        ("scale_y", ctypes.c_double),
        ("rotation", ctypes.c_double),
        ("alignment", ctypes.c_uint32),
        ("bounds_type", ctypes.c_int32),
        ("bounds_alignment", ctypes.c_uint32),
        ("bounds_crop", ctypes.c_int32),
        ("bounds_width", ctypes.c_double),
        ("bounds_height", ctypes.c_double),
        ("crop_left", ctypes.c_int32),
        ("crop_top", ctypes.c_int32),
        ("crop_right", ctypes.c_int32),
        ("crop_bottom", ctypes.c_int32),
    ]


class _Module(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("name", ctypes.c_char_p),
        ("binary_path", ctypes.c_char_p),
        ("data_path", ctypes.c_char_p),
    ]


class _ModuleSummary(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint32),
        ("discovered", ctypes.c_uint32),
        ("loaded", ctypes.c_uint32),
        ("already_loaded", ctypes.c_uint32),
        ("skipped", ctypes.c_uint32),
        ("failed", ctypes.c_uint32),
    ]


_ENGINE_ABI_VERSION = 7


_SCALE_TYPES = {
    "disable": 0,
    "point": 1,
    "bicubic": 2,
    "bilinear": 3,
    "lanczos": 4,
    "area": 5,
}


def _native_library_path() -> Path:
    override = os.environ.get("PULSE_CENGINE_PATH")
    if override:
        path = Path(override).expanduser()
        if path.is_file():
            return path
        raise FileNotFoundError(f"PULSE_CENGINE_PATH не указывает на файл: {path}")

    root = Path(__file__).resolve().parents[1]
    if platform.system() == "Windows":
        names = ("pulse_cengine.dll",)
    elif platform.system() == "Darwin":
        names = ("libpulse_cengine.dylib",)
    else:
        names = ("libpulse_cengine.so",)

    candidates = [
        root / "build" / "cengine" / name for name in names
    ] + [
        root / "pulse" / "cengine" / "build" / name for name in names
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Нативный Pulse C Engine не найден. Соберите pulse/cengine и/или "
        "задайте PULSE_CENGINE_PATH."
    )


class NativeEncoder:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_encoder_release(self._pointer)
            self._pointer = None
        try:
            self._engine.encoders.remove(self)
        except ValueError:
            pass


class NativeService:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_service_release(self._pointer)
            self._pointer = None
        try:
            self._engine.services.remove(self)
        except ValueError:
            pass


class NativeOutput:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    def _require(self) -> ctypes.c_void_p:
        if not self._pointer or not self._engine.started:
            raise RuntimeError("Выход больше не действителен.")
        return self._pointer

    def set_video_encoder(self, encoder: NativeEncoder) -> None:
        if encoder._engine is not self._engine or not encoder._pointer:
            raise ValueError("Видеокодировщик принадлежит другому движку или уже освобождён.")
        self._engine._check(self._engine._lib.pulse_engine_output_set_video_encoder(
            self._require(), encoder._pointer
        ))

    def set_audio_encoder(self, encoder: NativeEncoder, mixer_index: int = 0) -> None:
        if encoder._engine is not self._engine or not encoder._pointer:
            raise ValueError("Аудиокодировщик принадлежит другому движку или уже освобождён.")
        self._engine._check(self._engine._lib.pulse_engine_output_set_audio_encoder(
            self._require(), encoder._pointer, mixer_index
        ))

    def set_service(self, service: NativeService) -> None:
        if service._engine is not self._engine or not service._pointer:
            raise ValueError("Сервис принадлежит другому движку или уже освобождён.")
        self._engine._check(self._engine._lib.pulse_engine_output_set_service(
            self._require(), service._pointer
        ))

    def set_reconnect(self, retry_count: int, retry_seconds: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_output_set_reconnect(
            self._require(), retry_count, retry_seconds
        ))

    def start(self) -> bool:
        self._engine._check(self._engine._lib.pulse_engine_output_start(self._require()))
        return True

    def stop(self, wait: bool = False) -> None:
        del wait
        self._engine._check(self._engine._lib.pulse_engine_output_stop(self._require()))

    def force_stop(self) -> None:
        self._engine._check(self._engine._lib.pulse_engine_output_force_stop(self._require()))

    @property
    def active(self) -> bool:
        return bool(self.stats()["active"])

    @property
    def reconnecting(self) -> bool:
        return bool(self.stats()["reconnecting"])

    @property
    def total_bytes(self) -> int:
        return int(self.stats()["total_bytes"])

    @property
    def frames_dropped(self) -> int:
        return int(self.stats()["frames_dropped"])

    @property
    def total_frames(self) -> int:
        return int(self.stats()["total_frames"])

    @property
    def congestion(self) -> float:
        return float(self.stats()["congestion"])

    @property
    def last_error(self) -> str:
        return str(self.stats()["last_error"])

    def stats(self) -> dict[str, Any]:
        active = ctypes.c_int()
        reconnecting = ctypes.c_int()
        total_bytes = ctypes.c_uint64()
        dropped = ctypes.c_int()
        total_frames = ctypes.c_int()
        congestion = ctypes.c_float()
        error = ctypes.create_string_buffer(2048)
        self._engine._check(self._engine._lib.pulse_engine_output_get_stats(
            self._require(), ctypes.byref(active), ctypes.byref(reconnecting),
            ctypes.byref(total_bytes), ctypes.byref(dropped),
            ctypes.byref(total_frames), ctypes.byref(congestion), error, len(error),
        ))
        return {
            "active": bool(active.value),
            "reconnecting": bool(reconnecting.value),
            "total_bytes": total_bytes.value,
            "frames_dropped": dropped.value,
            "total_frames": total_frames.value,
            "congestion": congestion.value,
            "last_error": error.value.decode("utf-8", errors="replace"),
        }

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_output_release(self._pointer)
            self._pointer = None
        try:
            self._engine.outputs.remove(self)
        except ValueError:
            pass


class NativeAudioMeter:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    def levels(self) -> dict[str, list[float]]:
        if not self._pointer:
            raise RuntimeError("Аудиоизмеритель больше не действителен.")
        capacity = 8
        magnitude = (ctypes.c_float * capacity)()
        peak = (ctypes.c_float * capacity)()
        input_peak = (ctypes.c_float * capacity)()
        channels = ctypes.c_uint32()
        self._engine._check(self._engine._lib.pulse_engine_audio_meter_get_levels(
            self._pointer, magnitude, peak, input_peak, capacity, ctypes.byref(channels)
        ))
        count = channels.value
        return {
            "magnitude": list(magnitude[:count]),
            "peak": list(peak[:count]),
            "input_peak": list(input_peak[:count]),
        }

    def set_peak_type(self, peak_type: str) -> None:
        self._engine._check(self._engine._lib.pulse_engine_audio_meter_set_peak_type(
            self._pointer, 1 if peak_type == "true" else 0
        ))

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_audio_meter_release(self._pointer)
            self._pointer = None
        try:
            self._engine.meters.remove(self)
        except ValueError:
            pass


class NativeAudioFader:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    @property
    def db(self) -> float:
        return self.values[0]

    @db.setter
    def db(self, value: float) -> None:
        self.set_db(value)

    @property
    def deflection(self) -> float:
        return self.values[1]

    @deflection.setter
    def deflection(self, value: float) -> None:
        self.set_deflection(value)

    @property
    def values(self) -> tuple[float, float]:
        db = ctypes.c_float()
        deflection = ctypes.c_float()
        self._engine._check(self._engine._lib.pulse_engine_audio_fader_get(
            self._pointer, ctypes.byref(db), ctypes.byref(deflection)
        ))
        return db.value, deflection.value

    def set_db(self, value: float) -> None:
        self._engine._check(self._engine._lib.pulse_engine_audio_fader_set_db(
            self._pointer, value
        ))

    def set_deflection(self, value: float) -> None:
        self._engine._check(self._engine._lib.pulse_engine_audio_fader_set_deflection(
            self._pointer, value
        ))

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_audio_fader_release(self._pointer)
            self._pointer = None
        try:
            self._engine.faders.remove(self)
        except ValueError:
            pass


class NativeSource:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    @property
    def name(self) -> str:
        return self.info["name"]

    @name.setter
    def name(self, value: str) -> None:
        self.rename(value)

    @property
    def id(self) -> str:
        return self.info["type_id"]

    @property
    def output_flags(self) -> int:
        flags = ctypes.c_uint32()
        self._engine._check(self._engine._lib.pulse_engine_source_output_flags(
            self._require(), ctypes.byref(flags)
        ))
        return int(flags.value)

    @property
    def enabled(self) -> bool:
        enabled = ctypes.c_int()
        self._engine._check(self._engine._lib.pulse_engine_source_get_enabled(
            self._require(), ctypes.byref(enabled)
        ))
        return bool(enabled.value)

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_enabled(
            self._require(), int(bool(value))
        ))

    @property
    def uuid(self) -> str:
        return self.info["uuid"]

    @property
    def muted(self) -> bool:
        return self.audio_state["muted"]

    @muted.setter
    def muted(self, value: bool) -> None:
        self.set_muted(value)

    @property
    def monitoring_enabled(self) -> bool:
        return self.audio_state["monitoring"]

    @monitoring_enabled.setter
    def monitoring_enabled(self, value: bool) -> None:
        self.set_monitoring(value)

    @property
    def audio_mixers(self) -> int:
        return int(self.audio_state["mixers"])

    @audio_mixers.setter
    def audio_mixers(self, value: int) -> None:
        self.set_mixers(value)

    @property
    def volume(self) -> float:
        return float(self.audio_state["volume"])

    @volume.setter
    def volume(self, value: float) -> None:
        self.set_volume(value)

    @property
    def width(self) -> int:
        return self.dimensions[0]

    @property
    def height(self) -> int:
        return self.dimensions[1]

    @property
    def info(self) -> dict[str, str]:
        name = ctypes.create_string_buffer(1024)
        type_id = ctypes.create_string_buffer(256)
        uuid = ctypes.create_string_buffer(128)
        self._engine._check(self._engine._lib.pulse_engine_source_get_info(
            self._require(), name, len(name), type_id, len(type_id), uuid, len(uuid)
        ))
        return {
            "name": name.value.decode("utf-8", errors="replace"),
            "type_id": type_id.value.decode("utf-8", errors="replace"),
            "uuid": uuid.value.decode("utf-8", errors="replace"),
        }

    @property
    def balance(self) -> float:
        value = ctypes.c_float()
        self._engine._check(self._engine._lib.pulse_engine_source_get_balance(
            self._require(), ctypes.byref(value)
        ))
        return value.value

    @balance.setter
    def balance(self, value: float) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_balance(
            self._require(), value
        ))

    @property
    def sync_offset(self) -> int:
        value = ctypes.c_int64()
        self._engine._check(self._engine._lib.pulse_engine_source_get_sync_offset(
            self._require(), ctypes.byref(value)
        ))
        return value.value

    @sync_offset.setter
    def sync_offset(self, value: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_sync_offset(
            self._require(), value
        ))

    @property
    def audio_state(self) -> dict[str, Any]:
        muted = ctypes.c_int()
        monitoring = ctypes.c_int()
        mixers = ctypes.c_uint32()
        volume = ctypes.c_float()
        self._engine._check(self._engine._lib.pulse_engine_source_get_audio_state(
            self._require(), ctypes.byref(muted), ctypes.byref(monitoring),
            ctypes.byref(mixers), ctypes.byref(volume),
        ))
        return {
            "muted": bool(muted.value),
            "monitoring": bool(monitoring.value),
            "mixers": mixers.value,
            "volume": volume.value,
        }

    @property
    def dimensions(self) -> tuple[int, int]:
        width = ctypes.c_uint32()
        height = ctypes.c_uint32()
        self._engine._check(self._engine._lib.pulse_engine_source_get_dimensions(
            self._require(), ctypes.byref(width), ctypes.byref(height)
        ))
        return width.value, height.value

    def set_muted(self, muted: bool) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_muted(
            self._require(), int(muted)
        ))

    def set_monitoring(self, enabled: bool) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_monitoring(
            self._require(), int(enabled)
        ))

    def set_mixers(self, bitfield: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_mixers(
            self._require(), bitfield
        ))

    def set_volume(self, volume: float) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_volume(
            self._require(), volume
        ))

    def update(self, settings: dict[str, Any]) -> None:
        if hasattr(settings, "to_json"):
            payload = settings.to_json().encode("utf-8")
        else:
            payload = json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode()
        self._engine._check(self._engine._lib.pulse_engine_source_update_json(
            self._require(), payload
        ))

    def click_property_button(self, name: str) -> bool:
        """Invoke a native libobs property button without exposing C pointers."""
        clicked = ctypes.c_int()
        self._engine._check(self._engine._lib.pulse_engine_source_click_property_button(
            self._require(), name.encode("utf-8"), ctypes.byref(clicked)
        ))
        return bool(clicked.value)

    def property_schema(self) -> list[dict[str, Any]]:
        """Return the libobs property description through the C Engine JSON API.

        The schema is evaluated against this source's current settings, so
        dependent properties (visibility, enabled state and list contents)
        reflect the current configuration. The returned objects contain only
        plain Python values and do not expose pylibobs/CFFI objects.
        """
        return self._engine.source_properties(self.id, self.settings())

    def settings(self) -> dict[str, Any]:
        capacity = 4096
        while capacity <= 16 * 1024 * 1024:
            buffer = ctypes.create_string_buffer(capacity)
            result = self._engine._lib.pulse_engine_source_get_settings_json(
                self._require(), buffer, capacity
            )
            if result == 0:
                return json.loads(buffer.value.decode("utf-8"))
            if result != 6:
                self._engine._check(result)
            capacity *= 2
        raise RuntimeError("Настройки источника превышают допустимый размер 16 MiB.")

    def transition_set_source(self, scene: "NativeScene") -> None:
        self._engine._check(self._engine._lib.pulse_engine_transition_set_source(
            self._require(), scene._require()
        ))

    def transition_start(self, scene: "NativeScene", duration_ms: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_transition_start(
            self._require(), scene._require(), duration_ms
        ))

    def transition_set_size(self, width: int, height: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_transition_set_size(
            self._require(), width, height
        ))

    def transition_set_program(self) -> None:
        self._engine._check(self._engine._lib.pulse_engine_transition_set_program(
            self._require()
        ))

    def filters(self) -> list["NativeSource"]:
        count = ctypes.c_uint32()
        self._engine._check(self._engine._lib.pulse_engine_source_filter_count(
            self._require(), ctypes.byref(count)
        ))
        result = []
        try:
            for index in range(count.value):
                pointer = ctypes.c_void_p()
                self._engine._check(self._engine._lib.pulse_engine_source_filter_get(
                    self._require(), index, ctypes.byref(pointer)
                ))
                filter_source = NativeSource(self._engine, pointer)
                self._engine.sources.append(filter_source)
                result.append(filter_source)
        except Exception:
            # A filter list can change between count() and indexed lookup.
            # Release every handle acquired before the failing lookup.
            for filter_source in result:
                filter_source.release()
            raise
        return result

    def add_filter(self, filter_source: "NativeSource") -> None:
        if filter_source._engine is not self._engine:
            raise ValueError("Фильтр принадлежит другому движку.")
        self._engine._check(self._engine._lib.pulse_engine_source_add_filter(
            self._require(), filter_source._require()
        ))

    def remove_filter(self, filter_source: "NativeSource") -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_remove_filter(
            self._require(), filter_source._require()
        ))

    def set_filter_index(self, filter_source: "NativeSource", index: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_filter_index(
            self._require(), filter_source._require(), index
        ))

    def rename(self, name: str) -> None:
        self._engine._check(self._engine._lib.pulse_engine_source_set_name(
            self._require(), name.encode("utf-8")
        ))

    def duplicate(self, new_name: str) -> "NativeSource":
        pointer = ctypes.c_void_p()
        self._engine._check(self._engine._lib.pulse_engine_source_duplicate(
            self._require(), new_name.encode("utf-8"), ctypes.byref(pointer)
        ))
        source = NativeSource(self._engine, pointer)
        self._engine.sources.append(source)
        return source

    def save_json(self) -> str:
        capacity = 4096
        while capacity <= 16 * 1024 * 1024:
            buffer = ctypes.create_string_buffer(capacity)
            result = self._engine._lib.pulse_engine_source_save_json(
                self._require(), buffer, capacity
            )
            if result == 0:
                return buffer.value.decode("utf-8")
            if result != 6:
                self._engine._check(result)
            capacity *= 2
        raise RuntimeError("Настройки источника превышают допустимый размер 16 MiB.")

    def remove(self) -> None:
        if self._pointer:
            self._engine._check(self._engine._lib.pulse_engine_source_remove(self._pointer))
            self._pointer = None
        try:
            self._engine.sources.remove(self)
        except ValueError:
            pass

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_source_release(self._pointer)
            self._pointer = None
        # Do not retain dead wrappers after temporary references (e.g. filter
        # list refreshes) are released.
        try:
            self._engine.sources.remove(self)
        except ValueError:
            pass

    def _require(self) -> ctypes.c_void_p:
        if not self._pointer or not self._engine.started:
            raise RuntimeError("Источник больше не действителен.")
        return self._pointer


class NativeScene:
    def __init__(self, engine: "NativeEngine", pointer: ctypes.c_void_p):
        self._engine = engine
        self._pointer = pointer

    def _require(self) -> ctypes.c_void_p:
        if not self._pointer or not self._engine.started:
            raise RuntimeError("Сцена больше не действительна.")
        return self._pointer

    def rename(self, name: str) -> None:
        self._engine._check(self._engine._lib.pulse_engine_scene_set_name(
            self._require(), name.encode("utf-8")
        ))

    def duplicate(self, new_name: str, *, copy_sources: bool = True) -> "NativeScene":
        pointer = ctypes.c_void_p()
        self._engine._check(self._engine._lib.pulse_engine_scene_duplicate(
            self._require(), new_name.encode("utf-8"), int(copy_sources),
            ctypes.byref(pointer),
        ))
        scene = NativeScene(self._engine, pointer)
        self._engine.scenes.append(scene)
        return scene

    def add_scene(self, nested_scene: "NativeScene") -> int:
        if nested_scene._engine is not self._engine:
            raise ValueError("Нельзя вложить сцену из другого экземпляра движка.")
        item_id = ctypes.c_int64()
        self._engine._check(self._engine._lib.pulse_engine_scene_add_scene(
            self._require(), nested_scene._require(), ctypes.byref(item_id)
        ))
        return item_id.value

    @property
    def info(self) -> dict[str, str]:
        name = ctypes.create_string_buffer(1024)
        uuid = ctypes.create_string_buffer(128)
        self._engine._check(self._engine._lib.pulse_engine_scene_get_info(
            self._require(), name, len(name), uuid, len(uuid)
        ))
        return {
            "name": name.value.decode("utf-8", errors="replace"),
            "uuid": uuid.value.decode("utf-8", errors="replace"),
            "type_id": "scene",
        }

    @property
    def uuid(self) -> str:
        return self.info["uuid"]

    @property
    def name(self) -> str:
        buffer = ctypes.create_string_buffer(1024)
        self._engine._check(
            self._engine._lib.pulse_engine_scene_get_name(
                self._require(), buffer, len(buffer)
            )
        )
        return buffer.value.decode("utf-8", errors="replace")

    def add_source(self, source: NativeSource) -> int:
        if source._engine is not self._engine:
            raise ValueError("Нельзя добавлять источник из другого экземпляра движка.")
        item_id = ctypes.c_int64()
        self._engine._check(
            self._engine._lib.pulse_engine_scene_add_source(
                self._require(), source._require(), ctypes.byref(item_id)
            )
        )
        return item_id.value

    def remove_item(self, item_id: int) -> None:
        self._engine._check(
            self._engine._lib.pulse_engine_scene_remove_item(self._require(), item_id)
        )

    def set_visible(self, item_id: int, visible: bool) -> None:
        self._engine._check(
            self._engine._lib.pulse_engine_scene_set_item_visible(
                self._require(), item_id, int(visible)
            )
        )

    def set_locked(self, item_id: int, locked: bool) -> None:
        self._engine._check(
            self._engine._lib.pulse_engine_scene_set_item_locked(
                self._require(), item_id, int(locked)
            )
        )

    def items(self) -> list[dict[str, Any]]:
        count = ctypes.c_uint32()
        self._engine._check(
            self._engine._lib.pulse_engine_scene_get_item_count(
                self._require(), ctypes.byref(count)
            )
        )
        result = []
        for index in range(count.value):
            item_id = ctypes.c_int64()
            name = ctypes.create_string_buffer(1024)
            source_type = ctypes.create_string_buffer(256)
            source_uuid = ctypes.create_string_buffer(128)
            order_position = ctypes.c_int()
            visible = ctypes.c_int()
            locked = ctypes.c_int()
            self._engine._check(
                self._engine._lib.pulse_engine_scene_get_item(
                    self._require(), index, ctypes.byref(item_id),
                    name, len(name), source_type, len(source_type),
                    source_uuid, len(source_uuid),
                    ctypes.byref(order_position), ctypes.byref(visible), ctypes.byref(locked),
                )
            )
            result.append({
                "id": item_id.value,
                "name": name.value.decode("utf-8", errors="replace"),
                "type_id": source_type.value.decode("utf-8", errors="replace"),
                "uuid": source_uuid.value.decode("utf-8", errors="replace"),
                "order_position": order_position.value,
                "visible": bool(visible.value),
                "locked": bool(locked.value),
            })
        return result

    def item_source(self, item_id: int) -> NativeSource:
        pointer = ctypes.c_void_p()
        self._engine._check(self._engine._lib.pulse_engine_scene_get_item_source(
            self._require(), item_id, ctypes.byref(pointer)
        ))
        source = NativeSource(self._engine, pointer)
        self._engine.sources.append(source)
        return source

    def force_item_transform(self, item_id: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_scene_force_item_transform(
            self._require(), item_id
        ))

    def box(self, item_id: int) -> list[tuple[float, float]]:
        values = (ctypes.c_double * 8)()
        self._engine._check(self._engine._lib.pulse_engine_scene_get_item_box(
            self._require(), item_id, values
        ))
        return [(values[index], values[index + 1]) for index in range(0, 8, 2)]

    def get_transform(self, item_id: int) -> dict[str, float | int]:
        value = _Transform()
        value.struct_size = ctypes.sizeof(_Transform)
        self._engine._check(self._engine._lib.pulse_engine_scene_get_item_transform(
            self._require(), item_id, ctypes.byref(value)
        ))
        return {
            field: getattr(value, field)
            for field, *_ in _Transform._fields_
            if field != "struct_size"
        }

    def set_transform(self, item_id: int, transform: dict[str, float | int]) -> None:
        value = _Transform()
        value.struct_size = ctypes.sizeof(_Transform)
        for field, *_ in _Transform._fields_:
            if field != "struct_size" and field in transform:
                setattr(value, field, transform[field])
        self._engine._check(self._engine._lib.pulse_engine_scene_set_item_transform(
            self._require(), item_id, ctypes.byref(value)
        ))

    def set_order(self, item_id: int, position: int) -> None:
        self._engine._check(self._engine._lib.pulse_engine_scene_set_item_order(
            self._require(), item_id, position
        ))

    def set_program(self) -> None:
        self._engine._check(self._engine._lib.pulse_engine_scene_set_program(self._require()))

    def clear(self) -> None:
        self._engine._check(self._engine._lib.pulse_engine_scene_clear(self._require()))

    def remove(self) -> None:
        if self._pointer:
            self._engine._check(self._engine._lib.pulse_engine_scene_remove(self._require()))
            self._pointer = None
        try:
            self._engine.scenes.remove(self)
        except ValueError:
            pass

    def release(self) -> None:
        if self._pointer:
            self._engine._lib.pulse_engine_scene_release(self._pointer)
            self._pointer = None
        try:
            self._engine.scenes.remove(self)
        except ValueError:
            pass


_RawVideoCallback = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)


class NativeEngine:
    """Owner of one process-global libobs context through Pulse C ABI."""

    ENCODER_CAP_DEPRECATED = 1 << 0
    ENCODER_CAP_INTERNAL = 1 << 3
    ENCODER_CAP_HIDDEN = ENCODER_CAP_DEPRECATED | ENCODER_CAP_INTERNAL

    raw_video_callback_type = _RawVideoCallback

    def __init__(self, *, libobs_path: str | None = None, library_path: str | None = None):
        self.libobs_path = libobs_path or bootstrap.configure()
        if not self.libobs_path:
            raise RuntimeError("Путь к libobs не определён.")

        # Load libobs globally first so the C Engine resolves to the exact same
        # system library that module discovery uses.
        mode = getattr(ctypes, "RTLD_GLOBAL", 0)
        self._libobs = ctypes.CDLL(self.libobs_path, mode=mode)
        self._lib = ctypes.CDLL(str(Path(library_path) if library_path else _native_library_path()))
        self._configure_abi()
        self._verify_abi_version()
        self._handle = ctypes.c_void_p()
        self._started = False
        self._raw_video_callback: _RawVideoCallback | None = None
        self.scenes: list[NativeScene] = []
        self.sources: list[NativeSource] = []
        self.meters: list[NativeAudioMeter] = []
        self.faders: list[NativeAudioFader] = []
        self.outputs: list[NativeOutput] = []
        self.encoders: list[NativeEncoder] = []
        self.services: list[NativeService] = []
        self.module_summary: dict[str, int] = {}
        self._media_options: dict[str, Any] = {}

    def _configure_abi(self) -> None:
        lib = self._lib
        lib.pulse_engine_result_string.argtypes = [ctypes.c_int]
        lib.pulse_engine_result_string.restype = ctypes.c_char_p
        lib.pulse_engine_create.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_create.restype = ctypes.c_int
        lib.pulse_engine_start.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_start.restype = ctypes.c_int
        lib.pulse_engine_configure_media.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_MediaConfig)
        ]
        lib.pulse_engine_configure_media.restype = ctypes.c_int
        lib.pulse_engine_reset_video.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_MediaConfig)
        ]
        lib.pulse_engine_reset_video.restype = ctypes.c_int
        lib.pulse_engine_reset_audio.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
        ]
        lib.pulse_engine_reset_audio.restype = ctypes.c_int
        lib.pulse_engine_add_raw_video_callback.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_uint32, _RawVideoCallback, ctypes.c_void_p,
        ]
        lib.pulse_engine_add_raw_video_callback.restype = ctypes.c_int
        lib.pulse_engine_remove_raw_video_callback.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_remove_raw_video_callback.restype = ctypes.c_int
        lib.pulse_engine_get_runtime_stats.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.pulse_engine_get_runtime_stats.restype = ctypes.c_int
        lib.pulse_engine_get_obs_version.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        ]
        lib.pulse_engine_get_obs_version.restype = ctypes.c_int
        lib.pulse_engine_load_modules.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_Module), ctypes.c_uint32,
            ctypes.POINTER(_ModuleSummary),
        ]
        lib.pulse_engine_load_modules.restype = ctypes.c_int
        lib.pulse_engine_shutdown.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_shutdown.restype = ctypes.c_int
        lib.pulse_engine_destroy.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_destroy.restype = None
        lib.pulse_engine_get_state.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_get_state.restype = ctypes.c_int
        lib.pulse_engine_get_abi_version.argtypes = []
        lib.pulse_engine_get_abi_version.restype = ctypes.c_uint
        lib.pulse_engine_type_count.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_type_count.restype = ctypes.c_int
        lib.pulse_engine_type_get.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.pulse_engine_type_get.restype = ctypes.c_int
        lib.pulse_engine_encoder_get_caps.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_encoder_get_caps.restype = ctypes.c_int
        lib.pulse_engine_input_type_count.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_input_type_count.restype = ctypes.c_int
        lib.pulse_engine_input_type_get.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.pulse_engine_input_type_get.restype = ctypes.c_int
        lib.pulse_engine_clear_program.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_clear_program.restype = ctypes.c_int
        lib.pulse_engine_scene_set_program.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_scene_set_program.restype = ctypes.c_int
        lib.pulse_engine_scene_count.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_scene_count.restype = ctypes.c_int
        lib.pulse_engine_scene_get.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_scene_get.restype = ctypes.c_int
        lib.pulse_engine_source_count.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_source_count.restype = ctypes.c_int
        lib.pulse_engine_source_get.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_source_get.restype = ctypes.c_int
        lib.pulse_engine_source_name_exists.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)
        ]
        lib.pulse_engine_source_name_exists.restype = ctypes.c_int
        lib.pulse_engine_save_sources_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        ]
        lib.pulse_engine_save_sources_json.restype = ctypes.c_int
        lib.pulse_engine_load_sources_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.pulse_engine_load_sources_json.restype = ctypes.c_int
        lib.pulse_engine_clear_sources.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_clear_sources.restype = ctypes.c_int
        lib.pulse_engine_scene_create.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_scene_create.restype = ctypes.c_int
        lib.pulse_engine_scene_remove.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_scene_remove.restype = ctypes.c_int
        lib.pulse_engine_scene_clear.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_scene_clear.restype = ctypes.c_int
        lib.pulse_engine_scene_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_scene_release.restype = None
        lib.pulse_engine_scene_get_info.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.pulse_engine_scene_get_info.restype = ctypes.c_int
        lib.pulse_engine_scene_get_name.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        ]
        lib.pulse_engine_scene_get_name.restype = ctypes.c_int
        lib.pulse_engine_source_create.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pulse_engine_source_create.restype = ctypes.c_int
        lib.pulse_engine_source_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_source_release.restype = None
        lib.pulse_engine_source_remove.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_source_remove.restype = ctypes.c_int
        lib.pulse_engine_scene_set_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.pulse_engine_scene_set_name.restype = ctypes.c_int
        lib.pulse_engine_scene_duplicate.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pulse_engine_scene_duplicate.restype = ctypes.c_int
        lib.pulse_engine_scene_add_scene.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)
        ]
        lib.pulse_engine_scene_add_scene.restype = ctypes.c_int
        lib.pulse_engine_source_duplicate.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_source_duplicate.restype = ctypes.c_int
        lib.pulse_engine_source_load_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_source_load_json.restype = ctypes.c_int
        lib.pulse_engine_source_save_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        ]
        lib.pulse_engine_source_save_json.restype = ctypes.c_int
        lib.pulse_engine_output_create.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pulse_engine_output_create.restype = ctypes.c_int
        lib.pulse_engine_output_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_output_release.restype = None
        lib.pulse_engine_encoder_create.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pulse_engine_encoder_create.restype = ctypes.c_int
        lib.pulse_engine_encoder_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_encoder_release.restype = None
        lib.pulse_engine_service_create.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pulse_engine_service_create.restype = ctypes.c_int
        lib.pulse_engine_service_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_service_release.restype = None
        for function in (
            "pulse_engine_output_set_video_encoder",
            "pulse_engine_output_set_service",
        ):
            getattr(lib, function).argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            getattr(lib, function).restype = ctypes.c_int
        lib.pulse_engine_output_set_audio_encoder.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32
        ]
        lib.pulse_engine_output_set_audio_encoder.restype = ctypes.c_int
        lib.pulse_engine_output_set_reconnect.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int
        ]
        lib.pulse_engine_output_set_reconnect.restype = ctypes.c_int
        for function in (
            "pulse_engine_output_start", "pulse_engine_output_stop",
            "pulse_engine_output_force_stop",
        ):
            getattr(lib, function).argtypes = [ctypes.c_void_p]
            getattr(lib, function).restype = ctypes.c_int
        lib.pulse_engine_output_get_stats.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_float),
            ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.pulse_engine_output_get_stats.restype = ctypes.c_int
        lib.pulse_engine_set_audio_channel.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
        ]
        lib.pulse_engine_set_audio_channel.restype = ctypes.c_int
        lib.pulse_engine_source_get_balance.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
        ]
        lib.pulse_engine_source_get_balance.restype = ctypes.c_int
        lib.pulse_engine_source_set_balance.argtypes = [ctypes.c_void_p, ctypes.c_float]
        lib.pulse_engine_source_set_balance.restype = ctypes.c_int
        lib.pulse_engine_source_get_sync_offset.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)
        ]
        lib.pulse_engine_source_get_sync_offset.restype = ctypes.c_int
        lib.pulse_engine_source_set_sync_offset.argtypes = [ctypes.c_void_p, ctypes.c_int64]
        lib.pulse_engine_source_set_sync_offset.restype = ctypes.c_int
        lib.pulse_engine_source_get_audio_state.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_float),
        ]
        lib.pulse_engine_source_get_audio_state.restype = ctypes.c_int
        lib.pulse_engine_source_get_dimensions.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_source_get_dimensions.restype = ctypes.c_int
        for function in (
            "pulse_engine_source_set_muted", "pulse_engine_source_set_monitoring",
        ):
            getattr(lib, function).argtypes = [ctypes.c_void_p, ctypes.c_int]
            getattr(lib, function).restype = ctypes.c_int
        lib.pulse_engine_source_set_mixers.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.pulse_engine_source_set_mixers.restype = ctypes.c_int
        lib.pulse_engine_source_set_volume.argtypes = [ctypes.c_void_p, ctypes.c_float]
        lib.pulse_engine_source_set_volume.restype = ctypes.c_int
        lib.pulse_engine_audio_monitoring_available.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        ]
        lib.pulse_engine_audio_monitoring_available.restype = ctypes.c_int
        lib.pulse_engine_audio_monitoring_device_count.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_audio_monitoring_device_count.restype = ctypes.c_int
        lib.pulse_engine_audio_monitoring_device_get.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.pulse_engine_audio_monitoring_device_get.restype = ctypes.c_int
        lib.pulse_engine_audio_monitoring_set.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p
        ]
        lib.pulse_engine_audio_monitoring_set.restype = ctypes.c_int
        lib.pulse_engine_audio_meter_create.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.pulse_engine_audio_meter_create.restype = ctypes.c_int
        lib.pulse_engine_audio_meter_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_audio_meter_release.restype = None
        lib.pulse_engine_audio_meter_get_levels.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float),
            ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ]
        lib.pulse_engine_audio_meter_get_levels.restype = ctypes.c_int
        lib.pulse_engine_audio_meter_set_peak_type.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pulse_engine_audio_meter_set_peak_type.restype = ctypes.c_int
        lib.pulse_engine_audio_fader_create.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_audio_fader_create.restype = ctypes.c_int
        lib.pulse_engine_audio_fader_release.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_audio_fader_release.restype = None
        lib.pulse_engine_audio_fader_set_db.argtypes = [ctypes.c_void_p, ctypes.c_float]
        lib.pulse_engine_audio_fader_set_db.restype = ctypes.c_int
        lib.pulse_engine_audio_fader_set_deflection.argtypes = [ctypes.c_void_p, ctypes.c_float]
        lib.pulse_engine_audio_fader_set_deflection.restype = ctypes.c_int
        lib.pulse_engine_audio_fader_get.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.POINTER(ctypes.c_float)
        ]
        lib.pulse_engine_audio_fader_get.restype = ctypes.c_int
        lib.pulse_engine_source_properties_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.pulse_engine_source_properties_json.restype = ctypes.c_int
        lib.pulse_engine_source_get_settings_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t
        ]
        lib.pulse_engine_source_get_settings_json.restype = ctypes.c_int
        lib.pulse_engine_source_defaults_json.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t
        ]
        lib.pulse_engine_source_defaults_json.restype = ctypes.c_int
        lib.pulse_engine_transition_set_source.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p
        ]
        lib.pulse_engine_transition_set_source.restype = ctypes.c_int
        lib.pulse_engine_transition_start.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32
        ]
        lib.pulse_engine_transition_start.restype = ctypes.c_int
        lib.pulse_engine_transition_set_size.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32
        ]
        lib.pulse_engine_transition_set_size.restype = ctypes.c_int
        lib.pulse_engine_transition_set_program.argtypes = [ctypes.c_void_p]
        lib.pulse_engine_transition_set_program.restype = ctypes.c_int
        lib.pulse_engine_source_output_flags.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_source_output_flags.restype = ctypes.c_int
        lib.pulse_engine_source_get_enabled.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        ]
        lib.pulse_engine_source_get_enabled.restype = ctypes.c_int
        lib.pulse_engine_source_set_enabled.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.pulse_engine_source_set_enabled.restype = ctypes.c_int
        lib.pulse_engine_source_filter_count.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_source_filter_count.restype = ctypes.c_int
        lib.pulse_engine_source_filter_get.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_source_filter_get.restype = ctypes.c_int
        lib.pulse_engine_source_add_filter.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.pulse_engine_source_add_filter.restype = ctypes.c_int
        lib.pulse_engine_source_remove_filter.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.pulse_engine_source_remove_filter.restype = ctypes.c_int
        lib.pulse_engine_source_set_filter_index.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32
        ]
        lib.pulse_engine_source_set_filter_index.restype = ctypes.c_int
        lib.pulse_engine_source_set_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.pulse_engine_source_set_name.restype = ctypes.c_int
        lib.pulse_engine_source_update_json.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.pulse_engine_source_update_json.restype = ctypes.c_int
        lib.pulse_engine_source_click_property_button.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)
        ]
        lib.pulse_engine_source_click_property_button.restype = ctypes.c_int
        lib.pulse_engine_source_get_info.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.pulse_engine_source_get_info.restype = ctypes.c_int
        lib.pulse_engine_scene_set_item_order.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.c_int32
        ]
        lib.pulse_engine_scene_set_item_order.restype = ctypes.c_int
        lib.pulse_engine_scene_get_item_source.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.POINTER(ctypes.c_void_p)
        ]
        lib.pulse_engine_scene_get_item_source.restype = ctypes.c_int
        lib.pulse_engine_scene_force_item_transform.argtypes = [
            ctypes.c_void_p, ctypes.c_int64
        ]
        lib.pulse_engine_scene_force_item_transform.restype = ctypes.c_int
        lib.pulse_engine_scene_get_item_box.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.POINTER(ctypes.c_double)
        ]
        lib.pulse_engine_scene_get_item_box.restype = ctypes.c_int
        lib.pulse_engine_scene_get_item_transform.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.POINTER(_Transform)
        ]
        lib.pulse_engine_scene_get_item_transform.restype = ctypes.c_int
        lib.pulse_engine_scene_set_item_transform.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.POINTER(_Transform)
        ]
        lib.pulse_engine_scene_set_item_transform.restype = ctypes.c_int
        lib.pulse_engine_scene_add_source.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int64)
        ]
        lib.pulse_engine_scene_add_source.restype = ctypes.c_int
        lib.pulse_engine_scene_remove_item.argtypes = [ctypes.c_void_p, ctypes.c_int64]
        lib.pulse_engine_scene_remove_item.restype = ctypes.c_int
        lib.pulse_engine_scene_set_item_visible.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.c_int
        ]
        lib.pulse_engine_scene_set_item_visible.restype = ctypes.c_int
        lib.pulse_engine_scene_set_item_locked.argtypes = [
            ctypes.c_void_p, ctypes.c_int64, ctypes.c_int
        ]
        lib.pulse_engine_scene_set_item_locked.restype = ctypes.c_int
        lib.pulse_engine_scene_get_item_count.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
        ]
        lib.pulse_engine_scene_get_item_count.restype = ctypes.c_int
        lib.pulse_engine_scene_get_item.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_int64),
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.pulse_engine_scene_get_item.restype = ctypes.c_int

    def _verify_abi_version(self) -> None:
        actual = int(self._lib.pulse_engine_get_abi_version())
        if actual != _ENGINE_ABI_VERSION:
            raise RuntimeError(
                "Несовместимая версия Pulse C Engine ABI: "
                f"ожидалась {_ENGINE_ABI_VERSION}, получена {actual}. "
                "Пересоберите нативную библиотеку."
            )

    def _check(self, result: int) -> None:
        if result != 0:
            message = self._lib.pulse_engine_result_string(result)
            detail = message.decode("utf-8", errors="replace") if message else f"код {result}"
            raise RuntimeError(f"Pulse C Engine: {detail} (код {result})")

    @property
    def started(self) -> bool:
        return self._started

    def start(
        self,
        *,
        base_size: tuple[int, int],
        output_size: tuple[int, int],
        fps: int,
        sample_rate: int,
        stereo: bool,
        scale_type: str = "bicubic",
        graphics_module: str = "libobs-opengl",
        wayland: bool = False,
    ) -> dict[str, int]:
        if self._started:
            return self.module_summary

        self._media_options = {
            "base_size": base_size,
            "output_size": output_size,
            "fps": int(fps),
            "sample_rate": int(sample_rate),
            "stereo": bool(stereo),
            "scale_type": scale_type,
            "graphics_module": graphics_module,
            "wayland": bool(wayland),
        }
        config_path = str(paths.libobs_config_dir()).encode()
        self._check(self._lib.pulse_engine_create(
            b"ru-RU", config_path, ctypes.byref(self._handle)
        ))
        try:
            self._check(self._lib.pulse_engine_start(self._handle))
            media = _MediaConfig(
                ctypes.sizeof(_MediaConfig),
                graphics_module.encode(),
                base_size[0], base_size[1],
                output_size[0], output_size[1],
                int(fps), 1, int(sample_rate),
                _SCALE_TYPES.get(scale_type, 2),
                2 if stereo else 1,
                2 if wayland else -1,
            )
            self._check(self._lib.pulse_engine_configure_media(
                self._handle, ctypes.byref(media)
            ))

            discovered = discover_obs_modules(self.libobs_path)
            modules = (_Module * len(discovered))()
            encoded = []
            for index, (name, binary, data) in enumerate(discovered):
                values = (name.encode(), binary.encode(), data.encode() if data else None)
                encoded.append(values)
                modules[index] = _Module(
                    ctypes.sizeof(_Module), values[0], values[1], values[2]
                )
            summary = _ModuleSummary(ctypes.sizeof(_ModuleSummary))
            module_ptr = modules if discovered else None
            result = self._lib.pulse_engine_load_modules(
                self._handle, module_ptr, len(discovered), ctypes.byref(summary)
            )
            self.module_summary = {
                "discovered": summary.discovered,
                "loaded": summary.loaded,
                "already_loaded": summary.already_loaded,
                "skipped": summary.skipped,
                "failed": summary.failed,
            }
            # Optional OBS plugins can fail independently. Keep a usable
            # engine when at least one module loaded; the summary exposes
            # partial failures to the host for diagnostics.
            if result == 10 and summary.loaded == 0:
                self._check(result)
            elif result not in (0, 10):
                self._check(result)
            self._started = True
            if not self.input_types():
                raise RuntimeError(
                    "libobs не обнаружил ни одного доступного типа источника после загрузки модулей."
                )
            return self.module_summary
        except Exception:
            self._started = False
            # A failed startup may still have initialized libobs. Keep the
            # handle if shutdown fails so the runtime can retry cleanup.
            self._check(self._lib.pulse_engine_shutdown(self._handle))
            self._lib.pulse_engine_destroy(self._handle)
            self._handle = ctypes.c_void_p()
            raise

    def catalog(self, category: str) -> list[dict[str, Any]]:
        categories = {
            "input": 0, "filter": 1, "transition": 2,
            "output": 3, "encoder": 4, "service": 5,
        }
        if category not in categories:
            raise ValueError(f"Неизвестная категория OBS: {category}")
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        native_category = categories[category]
        count = ctypes.c_uint32()
        self._check(self._lib.pulse_engine_type_count(
            self._handle, native_category, ctypes.byref(count)
        ))
        result = []
        for index in range(count.value):
            type_id = ctypes.create_string_buffer(256)
            display = ctypes.create_string_buffer(512)
            flags = ctypes.c_uint32()
            self._check(self._lib.pulse_engine_type_get(
                self._handle, native_category, index,
                type_id, len(type_id), display, len(display), ctypes.byref(flags),
            ))
            result.append({
                "id": type_id.value.decode("utf-8", errors="replace"),
                "name": display.value.decode("utf-8", errors="replace"),
                "flags": flags.value,
            })
        return result

    def encoder_caps(self, type_id: str) -> int:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        caps = ctypes.c_uint32()
        self._check(self._lib.pulse_engine_encoder_get_caps(
            self._handle, type_id.encode(), ctypes.byref(caps)
        ))
        return int(caps.value)

    def source_name_exists(self, name: str) -> bool:
        """Check libobs global source names without entering the legacy pylibobs layer."""
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        exists = ctypes.c_int()
        self._check(self._lib.pulse_engine_source_name_exists(
            self._handle, name.encode("utf-8"), ctypes.byref(exists)
        ))
        return bool(exists.value)

    def input_types(self) -> list[dict[str, Any]]:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        count = ctypes.c_uint32()
        self._check(self._lib.pulse_engine_input_type_count(
            self._handle, ctypes.byref(count)
        ))
        result = []
        for index in range(count.value):
            type_id = ctypes.create_string_buffer(256)
            unversioned = ctypes.create_string_buffer(256)
            display = ctypes.create_string_buffer(512)
            flags = ctypes.c_uint32()
            self._check(self._lib.pulse_engine_input_type_get(
                self._handle, index,
                type_id, len(type_id), unversioned, len(unversioned),
                display, len(display), ctypes.byref(flags),
            ))
            result.append({
                "id": type_id.value.decode("utf-8", errors="replace"),
                "unversioned_id": unversioned.value.decode("utf-8", errors="replace"),
                "name": display.value.decode("utf-8", errors="replace"),
                "flags": flags.value,
            })
        return result

    def save_sources(self) -> list[dict[str, Any]]:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        capacity = 16384
        while capacity <= 64 * 1024 * 1024:
            buffer = ctypes.create_string_buffer(capacity)
            result = self._lib.pulse_engine_save_sources_json(
                self._handle, buffer, capacity
            )
            if result == 0:
                payload = json.loads(buffer.value.decode("utf-8"))
                return payload.get("sources", [])
            if result != 6:
                self._check(result)
            capacity *= 2
        raise RuntimeError("Коллекция источников превышает допустимый размер 64 MiB.")

    def load_sources(self, sources: list[dict[str, Any]]) -> tuple[list[NativeScene], list[NativeSource]]:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        payload = json.dumps({"sources": sources}, ensure_ascii=False, separators=(",", ":")).encode()
        scene_count = ctypes.c_uint32()
        source_count = ctypes.c_uint32()
        self._check(self._lib.pulse_engine_load_sources_json(
            self._handle, payload, ctypes.byref(scene_count), ctypes.byref(source_count)
        ))

        loaded_scenes: list[NativeScene] = []
        loaded_sources: list[NativeSource] = []
        try:
            for index in range(scene_count.value):
                pointer = ctypes.c_void_p()
                self._check(self._lib.pulse_engine_scene_get(
                    self._handle, index, ctypes.byref(pointer)
                ))
                loaded_scenes.append(NativeScene(self, pointer))
            for index in range(source_count.value):
                pointer = ctypes.c_void_p()
                self._check(self._lib.pulse_engine_source_get(
                    self._handle, index, ctypes.byref(pointer)
                ))
                loaded_sources.append(NativeSource(self, pointer))
        except Exception:
            # C has already registered every object. If Python cannot build a
            # complete wrapper set, roll the collection back before exposing
            # a partially usable engine to the caller.
            self.clear_sources()
            raise

        self.scenes.extend(loaded_scenes)
        self.sources.extend(loaded_sources)
        return loaded_scenes, loaded_sources

    def clear_sources(self) -> None:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        self._check(self._lib.pulse_engine_clear_sources(self._handle))
        # Clearing a collection must not invalidate output/encoder/service
        # handles; those are independent of the scene/source graph.
        for collection in (self.scenes, self.sources, self.meters, self.faders):
            for handle in collection:
                handle._pointer = None
            collection.clear()

    def _invalidate_handles(self) -> None:
        for collection in (
            self.scenes, self.sources, self.meters, self.faders,
            self.outputs, self.encoders, self.services,
        ):
            for handle in collection:
                handle._pointer = None
            collection.clear()

    def create_scene(self, name: str) -> NativeScene:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        pointer = ctypes.c_void_p()
        self._check(self._lib.pulse_engine_scene_create(
            self._handle, name.encode("utf-8"), ctypes.byref(pointer)
        ))
        scene = NativeScene(self, pointer)
        self.scenes.append(scene)
        return scene

    @property
    def version(self) -> str:
        if not self._started:
            return ""
        buffer = ctypes.create_string_buffer(128)
        self._check(self._lib.pulse_engine_get_obs_version(
            self._handle, buffer, len(buffer)
        ))
        return buffer.value.decode("utf-8", errors="replace")

    def add_raw_video_callback(
        self, width: int, height: int, frame_rate_divisor: int,
        callback: _RawVideoCallback, param: int,
    ) -> None:
        if not self.started:
            raise RuntimeError("C Engine не запущен.")
        self._check(self._lib.pulse_engine_add_raw_video_callback(
            self._handle, width, height, frame_rate_divisor,
            callback, ctypes.c_void_p(param),
        ))
        # ctypes does not keep callbacks alive after passing their address to C.
        self._raw_video_callback = callback

    def remove_raw_video_callback(self) -> None:
        if not self.started:
            self._raw_video_callback = None
            return
        self._check(self._lib.pulse_engine_remove_raw_video_callback(self._handle))
        self._raw_video_callback = None

    def runtime_stats(self) -> dict[str, float | int]:
        fps = ctypes.c_double()
        frame_time = ctypes.c_uint64()
        lagged = ctypes.c_uint32()
        total = ctypes.c_uint32()
        self._check(self._lib.pulse_engine_get_runtime_stats(
            self._handle, ctypes.byref(fps), ctypes.byref(frame_time),
            ctypes.byref(lagged), ctypes.byref(total),
        ))
        return {
            "fps": fps.value,
            "frame_time_ns": frame_time.value,
            "lagged_frames": lagged.value,
            "total_frames": total.value,
        }

    def reset_video(
        self, *, base_size: tuple[int, int], output_size: tuple[int, int],
        fps: int, scale_type: str = "bicubic", wayland: bool | None = None,
    ) -> None:
        if wayland is None:
            wayland = bool(self._media_options.get("wayland", False))
        graphics_module = self._media_options.get("graphics_module", "libobs-opengl")
        media = _MediaConfig(
            ctypes.sizeof(_MediaConfig), graphics_module.encode(),
            base_size[0], base_size[1], output_size[0], output_size[1],
            int(fps), 1, int(self._media_options.get("sample_rate", 48000)),
            _SCALE_TYPES.get(scale_type, 2),
            2 if self._media_options.get("stereo", True) else 1,
            2 if wayland else -1,
        )
        self._check(self._lib.pulse_engine_reset_video(
            self._handle, ctypes.byref(media)
        ))
        self._media_options.update({
            "base_size": base_size, "output_size": output_size,
            "fps": int(fps), "scale_type": scale_type, "wayland": wayland,
        })

    def reset_audio(self, sample_rate: int, stereo: bool) -> None:
        self._check(self._lib.pulse_engine_reset_audio(
            self._handle, sample_rate, 2 if stereo else 1
        ))
        self._media_options.update({"sample_rate": int(sample_rate), "stereo": bool(stereo)})

    def create_output(
        self, type_id: str, name: str, settings: dict[str, Any] | None = None
    ) -> NativeOutput:
        pointer = ctypes.c_void_p()
        payload = json.dumps(settings or {}, ensure_ascii=False, separators=(",", ":")).encode()
        self._check(self._lib.pulse_engine_output_create(
            self._handle, type_id.encode(), name.encode(), payload, ctypes.byref(pointer)
        ))
        output = NativeOutput(self, pointer)
        self.outputs.append(output)
        return output

    def create_encoder(
        self, kind: str, type_id: str, name: str,
        settings: dict[str, Any] | None = None, mixer_index: int = 0,
    ) -> NativeEncoder:
        pointer = ctypes.c_void_p()
        payload = json.dumps(settings or {}, ensure_ascii=False, separators=(",", ":")).encode()
        kind_id = 0 if kind == "video" else 1 if kind == "audio" else -1
        if kind_id < 0:
            raise ValueError("Тип кодировщика должен быть video или audio.")
        self._check(self._lib.pulse_engine_encoder_create(
            self._handle, kind_id, type_id.encode(), name.encode(), payload,
            mixer_index, ctypes.byref(pointer),
        ))
        encoder = NativeEncoder(self, pointer)
        self.encoders.append(encoder)
        return encoder

    def create_service(
        self, type_id: str, name: str, settings: dict[str, Any] | None = None
    ) -> NativeService:
        pointer = ctypes.c_void_p()
        payload = json.dumps(settings or {}, ensure_ascii=False, separators=(",", ":")).encode()
        self._check(self._lib.pulse_engine_service_create(
            self._handle, type_id.encode(), name.encode(), payload, ctypes.byref(pointer)
        ))
        service = NativeService(self, pointer)
        self.services.append(service)
        return service

    def audio_monitoring_available(self) -> bool:
        available = ctypes.c_int()
        self._check(self._lib.pulse_engine_audio_monitoring_available(
            self._handle, ctypes.byref(available)
        ))
        return bool(available.value)

    def audio_monitoring_devices(self) -> list[tuple[str, str]]:
        count = ctypes.c_uint32()
        self._check(self._lib.pulse_engine_audio_monitoring_device_count(
            self._handle, ctypes.byref(count)
        ))
        devices = []
        for index in range(count.value):
            name = ctypes.create_string_buffer(512)
            device_id = ctypes.create_string_buffer(512)
            self._check(self._lib.pulse_engine_audio_monitoring_device_get(
                self._handle, index, name, len(name), device_id, len(device_id)
            ))
            devices.append((
                name.value.decode("utf-8", errors="replace"),
                device_id.value.decode("utf-8", errors="replace"),
            ))
        return devices

    def set_audio_monitoring_device(self, name: str, device_id: str) -> None:
        self._check(self._lib.pulse_engine_audio_monitoring_set(
            self._handle, name.encode(), device_id.encode()
        ))

    def clear_program(self) -> None:
        self._check(self._lib.pulse_engine_clear_program(self._handle))

    def set_audio_channel(self, channel: int, source: NativeSource | None) -> None:
        pointer = source._require() if source is not None else None
        if source is not None and source._engine is not self:
            raise ValueError("Источник принадлежит другому движку.")
        self._check(self._lib.pulse_engine_set_audio_channel(
            self._handle, channel, pointer
        ))

    def create_audio_meter(
        self, source: NativeSource, *, mapping: str = "iec", peak_type: str = "sample"
    ) -> NativeAudioMeter:
        pointer = ctypes.c_void_p()
        mapping_id = {"cubic": 0, "iec": 1, "log": 2}.get(mapping, 1)
        peak_id = 1 if peak_type == "true" else 0
        self._check(self._lib.pulse_engine_audio_meter_create(
            source._require(), mapping_id, peak_id, ctypes.byref(pointer)
        ))
        meter = NativeAudioMeter(self, pointer)
        self.meters.append(meter)
        return meter

    def create_audio_fader(
        self, source: NativeSource, *, fader_type: str = "iec"
    ) -> NativeAudioFader:
        pointer = ctypes.c_void_p()
        type_id = {"cubic": 0, "iec": 1, "log": 2}.get(fader_type, 1)
        self._check(self._lib.pulse_engine_audio_fader_create(
            source._require(), type_id, ctypes.byref(pointer)
        ))
        fader = NativeAudioFader(self, pointer)
        self.faders.append(fader)
        return fader

    def source_properties(
        self, type_id: str, settings: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        payload = (
            json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode()
            if settings is not None else None
        )
        capacity = 8192
        while capacity <= 16 * 1024 * 1024:
            buffer = ctypes.create_string_buffer(capacity)
            result = self._lib.pulse_engine_source_properties_json(
                self._handle, type_id.encode(), payload, buffer, capacity
            )
            if result == 0:
                return json.loads(buffer.value.decode("utf-8")).get("properties", [])
            if result != 6:
                self._check(result)
            capacity *= 2
        raise RuntimeError("Схема свойств источника превышает допустимый размер 16 MiB.")

    def input_devices(self, type_id: str) -> list[tuple[str, str]]:
        """Return (display name, device id) choices from a source's device_id property."""
        settings = self.source_defaults(type_id)
        properties = self.source_properties(type_id, settings)
        device_property = next(
            (item for item in properties if item.get("name") == "device_id"),
            None,
        )
        if device_property is None:
            return []
        devices = []
        for item in device_property.get("items", []):
            if item.get("disabled", False):
                continue
            name = item.get("name")
            value = item.get("value")
            if name is not None and value is not None:
                devices.append((str(name), str(value)))
        return devices

    def source_defaults(self, type_id: str) -> dict[str, Any]:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        capacity = 4096
        while capacity <= 16 * 1024 * 1024:
            buffer = ctypes.create_string_buffer(capacity)
            result = self._lib.pulse_engine_source_defaults_json(
                self._handle, type_id.encode(), buffer, capacity
            )
            if result == 0:
                return json.loads(buffer.value.decode("utf-8"))
            if result != 6:
                self._check(result)
            capacity *= 2
        raise RuntimeError("Настройки типа источника превышают допустимый размер 16 MiB.")

    def load_source_json(self, source_json: str) -> NativeSource:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        pointer = ctypes.c_void_p()
        self._check(self._lib.pulse_engine_source_load_json(
            self._handle, source_json.encode("utf-8"), ctypes.byref(pointer)
        ))
        source = NativeSource(self, pointer)
        self.sources.append(source)
        return source

    def create_source(
        self, type_id: str, name: str, settings: dict[str, Any] | None = None
    ) -> NativeSource:
        if not self._started:
            raise RuntimeError("Движок не запущен.")
        payload = json.dumps(settings or {}, ensure_ascii=False, separators=(",", ":")).encode()
        pointer = ctypes.c_void_p()
        self._check(self._lib.pulse_engine_source_create(
            self._handle, type_id.encode(), name.encode(), payload, ctypes.byref(pointer)
        ))
        source = NativeSource(self, pointer)
        self.sources.append(source)
        return source

    def shutdown(self) -> None:
        handle = self._handle
        if not handle:
            self._started = False
            self._raw_video_callback = None
            self._invalidate_handles()
            return

        # Keep the handle and callback references intact if C teardown fails.
        # The caller may retry; freeing the callback parameter early is unsafe.
        self._check(self._lib.pulse_engine_shutdown(handle))
        self._lib.pulse_engine_destroy(handle)

        self._handle = ctypes.c_void_p()
        self._started = False
        self._raw_video_callback = None
        self._invalidate_handles()

    def __enter__(self) -> "NativeEngine":
        return self

    def __exit__(self, *_exc) -> None:
        self.shutdown()
