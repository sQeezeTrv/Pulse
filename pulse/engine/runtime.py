"""Жизненный цикл libobs: запуск, видео/аудио, предпросмотр кадров, статистика."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import threading
import time
from dataclasses import dataclass

from pulse import paths
from pulse.config import AppConfig, AudioConfig, VideoConfig

from pylibobs import (  # noqa: E402  (bootstrap.configure() вызывается раньше)
    NixPlatform,
    OBSContext,
    ScaleType,
    Speakers,
    VideoFormat,
    enum_input_types,
    set_nix_platform,
)
from pylibobs._ffi import get_lib  # noqa: E402
from pylibobs._lib import find_libobs  # noqa: E402

try:
    from pulse._preview_bridge import PreviewBridge
except ImportError:  # Source-tree runs without the package build use the compatibility callback.
    PreviewBridge = None

log = logging.getLogger(__name__)

PREVIEW_MAX_WIDTH = 1280

_SCALE_TYPES = {
    "bicubic": ScaleType.BICUBIC,
    "bilinear": ScaleType.BILINEAR,
    "lanczos": ScaleType.LANCZOS,
    "area": ScaleType.AREA,
}

# ctypes declarations for libobs' raw-video callback ABI. pylibobs currently
# wraps obs_add_raw_video_callback(), but not callback2's native FPS divisor.
class _RawVideoData(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.POINTER(ctypes.c_uint8) * 8),
        ("linesize", ctypes.c_uint32 * 8),
        ("timestamp", ctypes.c_uint64),
    ]


class _VideoScaleInfo(ctypes.Structure):
    _fields_ = [
        ("format", ctypes.c_int),
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("range", ctypes.c_int),
        ("colorspace", ctypes.c_int),
    ]


_RawVideoCallback = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.POINTER(_RawVideoData)
)


def _preview_frame_divisor(output_fps: int, preview_fps: int) -> int:
    """Choose a native libobs callback divisor that does not exceed preview FPS."""
    output_fps = max(1, int(output_fps))
    preview_fps = max(1, int(preview_fps))
    return max(1, (output_fps + preview_fps - 1) // preview_fps)


@dataclass(frozen=True)
class Frame:
    """Один кадр программного выхода в формате BGRA (QImage.Format_RGB32)."""

    data: bytes
    stride: int
    width: int
    height: int
    timestamp_ns: int


@dataclass(frozen=True)
class RuntimeStats:
    fps: float
    frame_time_ms: float
    lagged_frames: int
    total_frames: int
    preview_fps: float
    preview_display_fps: float
    preview_mb_s: float
    preview_age_ms: float | None
    preview_dropped: int


class ObsRuntime:
    """Владелец контекста libobs. Все методы вызываются из потока GUI."""

    def __init__(self, config: AppConfig):
        self.config = config
        self.context: OBSContext | None = None
        self._lock = threading.Lock()
        self._frame: Frame | None = None
        self._callback = None
        self._bridge = None
        self._preview_frame_bytes = 0
        self._preview_frames_total = 0
        self._preview_stats_frames = 0
        self._preview_stats_at = time.monotonic()
        self._preview_fps = 0.0
        self._preview_display_total = 0
        self._preview_stats_display = 0
        self._preview_bytes_total = 0
        self._preview_stats_bytes = 0
        self._preview_display_fps = 0.0
        self._preview_mb_s = 0.0
        self._last_frame_received_ns = 0
        self._started = False
        self.failed_modules: list[tuple[str, str]] = []
        self.canvas_size = (config.video.base_width, config.video.base_height)
        self.output_size = config.video.output_size

    # ------------------------------------------------------------------
    # Запуск и остановка
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self.context = OBSContext(locale="ru-RU", module_config_path=str(paths.libobs_config_dir()))
        try:
            # startup() itself can fail after obs_startup() has succeeded.
            # Keep it inside the rollback scope so partially initialized libobs
            # is shut down just like failures in later initialization steps.
            self.context.startup()
            if platform.system() == "Linux" and (
                os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland"
            ):
                # Должно быть выполнено до первого obs_reset_video().
                set_nix_platform(NixPlatform.WAYLAND)
            self._reset_video(self.config.video)
            self._reset_audio(self.config.audio)
            self.context.load_modules()
            self.failed_modules = list(self.context.failed_modules)
            if not enum_input_types():
                raise RuntimeError("libobs не загрузил ни одного модуля источников (проверьте установку obs-studio).")
            self._install_preview_callback()
        except Exception:
            try:
                self.context.shutdown()
            except Exception:
                log.exception("Не удалось выполнить откат после ошибки запуска libobs")
            self.context = None
            raise
        self._started = True

    def shutdown(self) -> None:
        if not self._started:
            return
        self._started = False
        self._remove_preview_callback()
        if self.context is not None:
            self.context.shutdown()
            self.context = None

    @property
    def started(self) -> bool:
        return self._started

    @property
    def version(self) -> str:
        return self.context.version if self.context else ""

    # ------------------------------------------------------------------
    # Видео / аудио
    # ------------------------------------------------------------------

    def _reset_video(self, video: VideoConfig) -> None:
        out_w, out_h = video.output_size
        self.context.set_video(
            width=video.base_width,
            height=video.base_height,
            fps_num=video.fps,
            fps_den=1,
            output_width=out_w,
            output_height=out_h,
            output_format=VideoFormat.NV12,
            scale_type=_SCALE_TYPES.get(video.scale_type, ScaleType.BICUBIC),
        )
        self.canvas_size = (video.base_width, video.base_height)
        self.output_size = (out_w, out_h)

    def _reset_audio(self, audio: AudioConfig) -> None:
        self.context.set_audio(
            samples_per_sec=audio.sample_rate,
            speakers=Speakers.STEREO if audio.stereo else Speakers.MONO,
        )

    def apply_video(self, video: VideoConfig) -> None:
        """Применить новое разрешение/FPS. Вызывать только когда нет активных выводов."""
        if not self._remove_preview_callback():
            raise RuntimeError("Не удалось отключить предпросмотр перед перенастройкой видео.")
        try:
            self._reset_video(video)
        except Exception:
            self._install_preview_callback()
            raise
        else:
            self._install_preview_callback(output_fps=video.fps)

    # ------------------------------------------------------------------
    # Кадры предпросмотра
    # ------------------------------------------------------------------

    def _preview_size(self) -> tuple[int, int]:
        out_w, out_h = self.output_size
        width = min(out_w, PREVIEW_MAX_WIDTH)
        height = max(2, round(width * out_h / out_w))
        return width, height

    def apply_preview_fps(self, preview_fps: int, previous_fps: int | None = None) -> None:
        """Переподключить только предпросмотр с новой частотой, не трогая основной видеовыход."""
        if not self._started:
            return
        previous_fps = self.config.general.preview_fps if previous_fps is None else previous_fps
        if not self._remove_preview_callback():
            raise RuntimeError("Не удалось отключить старый callback предпросмотра.")
        try:
            self._install_preview_callback(preview_fps=preview_fps)
        except Exception:
            try:
                self._install_preview_callback(preview_fps=previous_fps)
            except Exception:
                log.exception("Не удалось восстановить предыдущий callback предпросмотра")
            raise

    def _install_preview_callback(
        self, preview_fps: int | None = None, output_fps: int | None = None
    ) -> None:
        width, height = self._preview_size()
        preview_fps = max(1, int(
            self.config.general.preview_fps if preview_fps is None else preview_fps
        ))
        output_fps = max(1, int(
            self.config.video.fps if output_fps is None else output_fps
        ))
        with self._lock:
            self._frame = None
            self._preview_frames_total = 0
            self._preview_stats_frames = 0
            self._preview_stats_at = time.monotonic()
            self._preview_fps = 0.0
            self._preview_display_total = 0
            self._preview_stats_display = 0
            self._preview_bytes_total = 0
            self._preview_stats_bytes = 0
            self._preview_display_fps = 0.0
            self._preview_mb_s = 0.0
            self._last_frame_received_ns = 0

        # The native bridge performs the frame copy without entering Python/GIL.
        # Keep the Python callback only as a compatibility fallback for unbuilt source trees.
        lib = ctypes.CDLL(find_libobs())
        add_callback = lib.obs_add_raw_video_callback2
        remove_callback = lib.obs_remove_raw_video_callback
        add_callback.argtypes = [
            ctypes.POINTER(_VideoScaleInfo), ctypes.c_uint32, _RawVideoCallback, ctypes.c_void_p
        ]
        add_callback.restype = None
        remove_callback.argtypes = [_RawVideoCallback, ctypes.c_void_p]
        remove_callback.restype = None

        conversion = _VideoScaleInfo(int(VideoFormat.BGRA), width, height, 0, 0)
        callback_param = None

        if PreviewBridge is not None:
            bridge = PreviewBridge(width, height)
            callback = ctypes.cast(bridge.callback_address(), _RawVideoCallback)
            callback_param = ctypes.c_void_p(bridge.param_address())
            self._bridge = bridge
        else:
            bridge = None

            def on_raw_frame(_param, frame_ptr) -> None:
                try:
                    raw_frame = frame_ptr.contents
                    stride = int(raw_frame.linesize[0])
                    data_ptr = raw_frame.data[0]
                    if not data_ptr or stride < width * 4:
                        return
                    raw = ctypes.string_at(data_ptr, stride * height)
                    self._on_frame(
                        [raw], [int(value) for value in raw_frame.linesize],
                        width, height, int(VideoFormat.BGRA), int(raw_frame.timestamp),
                    )
                except Exception:
                    log.exception("Ошибка получения кадра предпросмотра из libobs")

            callback = _RawVideoCallback(on_raw_frame)
            log.warning(
                "Нативный preview bridge не собран; используется Python callback, "
                "который может задерживать видеопоток."
            )

        self._callback = (lib, callback, conversion, bridge, callback_param)
        self._preview_frame_bytes = width * height * 4
        try:
            divisor = _preview_frame_divisor(output_fps, preview_fps)
            add_callback(ctypes.byref(conversion), divisor, callback, callback_param)
            log.info(
                "Предпросмотр libobs: %sx%s, целевая частота %s FPS, делитель %s, native=%s",
                width, height, preview_fps, divisor, bridge is not None,
            )
        except Exception:
            self._callback = None
            self._bridge = None
            raise

    def _remove_preview_callback(self) -> bool:
        if self._callback is None:
            return True
        lib, callback, _conversion, _bridge, callback_param = self._callback
        try:
            lib.obs_remove_raw_video_callback(callback, callback_param)
        except Exception:
            # Keep the ctypes callback alive: libobs may still hold its pointer.
            log.exception("Не удалось отключить raw video callback libobs")
            return False
        self._callback = None
        self._bridge = None
        return True

    def _on_frame(self, planes, linesizes, width, height, _fmt, timestamp_ns) -> None:
        # Вызывается из видеопотока libobs: только запоминаем последний кадр.
        raw = planes[0]
        stride = int(linesizes[0])
        if not raw or not width or not height or stride < width * 4 or len(raw) < stride * height:
            return
        frame = Frame(raw, stride, int(width), int(height), int(timestamp_ns))
        received_ns = time.monotonic_ns()
        with self._lock:
            self._frame = frame
            self._preview_frames_total += 1
            self._preview_bytes_total += len(raw)
            self._last_frame_received_ns = received_ns

    def take_frame(self) -> Frame | None:
        """Вернуть последний готовый кадр; устаревшие кадры не ставятся в очередь."""
        bridge = self._bridge
        if bridge is not None:
            payload = bridge.take_latest()
            if payload is None:
                return None
            data, stride, width, height, timestamp_ns = payload
            frame = Frame(data, stride, width, height, timestamp_ns)
            with self._lock:
                self._preview_display_total += 1
                self._last_frame_received_ns = time.monotonic_ns()
            return frame

        # Compatibility path for an unbuilt source tree.
        with self._lock:
            frame, self._frame = self._frame, None
            if frame is not None:
                self._preview_display_total += 1
        return frame

    # ------------------------------------------------------------------
    # Статистика
    # ------------------------------------------------------------------

    def preview_stats(self) -> dict[str, float | int | None]:
        """Return preview-only metrics without querying libobs runtime statistics."""
        now = time.monotonic()
        now_ns = time.monotonic_ns()
        bridge = self._bridge
        if bridge is not None:
            received_total, copied_total, dropped_total = bridge.stats()
            bytes_total = copied_total * self._preview_frame_bytes
        else:
            received_total = self._preview_frames_total
            bytes_total = self._preview_bytes_total
            dropped_total = 0

        with self._lock:
            elapsed = now - self._preview_stats_at
            if elapsed >= 0.5:
                received = received_total - self._preview_stats_frames
                self._preview_fps = received / elapsed
                displayed = self._preview_display_total - self._preview_stats_display
                self._preview_display_fps = displayed / elapsed
                byte_delta = bytes_total - self._preview_stats_bytes
                self._preview_mb_s = byte_delta / elapsed / (1024 * 1024)
                self._preview_stats_frames = received_total
                self._preview_stats_display = self._preview_display_total
                self._preview_stats_bytes = bytes_total
                self._preview_stats_at = now
            return {
                "preview_fps": self._preview_fps,
                "preview_display_fps": self._preview_display_fps,
                "preview_mb_s": self._preview_mb_s,
                "preview_age_ms": (
                    (now_ns - self._last_frame_received_ns) / 1e6
                    if self._last_frame_received_ns else None
                ),
                "preview_dropped": int(dropped_total),
            }

    def stats(self) -> RuntimeStats:
        lib = get_lib()
        return RuntimeStats(
            fps=float(lib.obs_get_active_fps()),
            frame_time_ms=float(lib.obs_get_average_frame_time_ns()) / 1e6,
            lagged_frames=int(lib.obs_get_lagged_frames()),
            total_frames=int(lib.obs_get_total_frames()),
            **self.preview_stats(),
        )


# ----------------------------------------------------------------------
# GLib: PipeWire/XDG-порталы доставляют ответы через главный контекст GLib,
# которым Qt в PySide6 не обязан управлять. Прокачиваем его из таймера Qt.
# ----------------------------------------------------------------------

_glib = None


def pump_glib_events(max_iterations: int = 32, time_budget_ms: float = 4.0) -> int:
    """Pump pending GLib work without allowing a large backlog to monopolize Qt."""
    global _glib
    if platform.system() != "Linux":
        return 0
    try:
        if _glib is None:
            _glib = ctypes.CDLL("libglib-2.0.so.0")
            _glib.g_main_context_iteration.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _glib.g_main_context_iteration.restype = ctypes.c_int
        dispatched = 0
        started_ns = time.monotonic_ns()
        budget_ns = max(0, int(time_budget_ms * 1_000_000))
        for _ in range(max_iterations):
            if time.monotonic_ns() - started_ns >= budget_ns:
                break
            if not _glib.g_main_context_iteration(None, 0):
                break
            dispatched += 1
        return dispatched
    except (OSError, AttributeError):
        return 0
