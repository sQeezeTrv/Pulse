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
    add_raw_video_callback,
    enum_input_types,
    remove_raw_video_callback,
    set_nix_platform,
)
from pylibobs._ffi import get_lib  # noqa: E402

log = logging.getLogger(__name__)

PREVIEW_MAX_WIDTH = 1280

_SCALE_TYPES = {
    "bicubic": ScaleType.BICUBIC,
    "bilinear": ScaleType.BILINEAR,
    "lanczos": ScaleType.LANCZOS,
    "area": ScaleType.AREA,
}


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


class ObsRuntime:
    """Владелец контекста libobs. Все методы вызываются из потока GUI."""

    def __init__(self, config: AppConfig):
        self.config = config
        self.context: OBSContext | None = None
        self._lock = threading.Lock()
        self._frame: Frame | None = None
        self._callback = None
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
        self._remove_preview_callback()
        try:
            self._reset_video(video)
        finally:
            self._install_preview_callback()

    # ------------------------------------------------------------------
    # Кадры предпросмотра
    # ------------------------------------------------------------------

    def _preview_size(self) -> tuple[int, int]:
        out_w, out_h = self.output_size
        width = min(out_w, PREVIEW_MAX_WIDTH)
        height = max(2, round(width * out_h / out_w))
        return width, height

    def _install_preview_callback(self) -> None:
        width, height = self._preview_size()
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
        self._callback = add_raw_video_callback(
            self._on_frame, format=VideoFormat.BGRA, width=width, height=height
        )

    def _remove_preview_callback(self) -> None:
        if self._callback is not None:
            try:
                remove_raw_video_callback(self._callback)
            except Exception:
                log.debug("remove_raw_video_callback failed", exc_info=True)
            self._callback = None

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
        """Вернуть кадр, появившийся после предыдущего вызова (или None)."""
        with self._lock:
            frame, self._frame = self._frame, None
            if frame is not None:
                self._preview_display_total += 1
        return frame

    # ------------------------------------------------------------------
    # Статистика
    # ------------------------------------------------------------------

    def stats(self) -> RuntimeStats:
        lib = get_lib()
        now = time.monotonic()
        now_ns = time.monotonic_ns()
        with self._lock:
            elapsed = now - self._preview_stats_at
            if elapsed >= 0.5:
                received = self._preview_frames_total - self._preview_stats_frames
                self._preview_fps = received / elapsed
                displayed = self._preview_display_total - self._preview_stats_display
                self._preview_display_fps = displayed / elapsed
                byte_delta = self._preview_bytes_total - self._preview_stats_bytes
                self._preview_mb_s = byte_delta / elapsed / (1024 * 1024)
                self._preview_stats_frames = self._preview_frames_total
                self._preview_stats_display = self._preview_display_total
                self._preview_stats_bytes = self._preview_bytes_total
                self._preview_stats_at = now
            preview_fps = self._preview_fps
            preview_display_fps = self._preview_display_fps
            preview_mb_s = self._preview_mb_s
            preview_age_ms = ((now_ns - self._last_frame_received_ns) / 1e6
                              if self._last_frame_received_ns else None)
        return RuntimeStats(
            fps=float(lib.obs_get_active_fps()),
            frame_time_ms=float(lib.obs_get_average_frame_time_ns()) / 1e6,
            lagged_frames=int(lib.obs_get_lagged_frames()),
            total_frames=int(lib.obs_get_total_frames()),
            preview_fps=preview_fps,
            preview_display_fps=preview_display_fps,
            preview_mb_s=preview_mb_s,
            preview_age_ms=preview_age_ms,
        )


# ----------------------------------------------------------------------
# GLib: PipeWire/XDG-порталы доставляют ответы через главный контекст GLib,
# которым Qt в PySide6 не обязан управлять. Прокачиваем его из таймера Qt.
# ----------------------------------------------------------------------

_glib = None


def pump_glib_events(max_iterations: int = 32) -> int:
    global _glib
    if platform.system() != "Linux":
        return 0
    try:
        if _glib is None:
            _glib = ctypes.CDLL("libglib-2.0.so.0")
            _glib.g_main_context_iteration.argtypes = [ctypes.c_void_p, ctypes.c_int]
            _glib.g_main_context_iteration.restype = ctypes.c_int
        dispatched = 0
        for _ in range(max_iterations):
            if not _glib.g_main_context_iteration(None, 0):
                break
            dispatched += 1
        return dispatched
    except (OSError, AttributeError):
        return 0
