"""Shared preview/runtime primitives independent from pylibobs."""

from __future__ import annotations

import ctypes
import logging
import platform
import threading
import time
from dataclasses import dataclass

from pulse.config import AppConfig, VideoConfig

log = logging.getLogger(__name__)

try:
    from pulse._preview_bridge import PreviewBridge
except ImportError:  # Optional extension; source-tree fallback remains available.
    PreviewBridge = None

PREVIEW_MAX_WIDTH = 1280


def _preview_frame_divisor(output_fps: int, preview_fps: int) -> int:
    """Choose a callback divisor that does not exceed the requested preview FPS."""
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



class PreviewRuntimeBase:
    """Shared frame handoff and preview controls for Python and C backends."""

    def __init__(self, config: AppConfig):
        self.config = config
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

    @property
    def started(self) -> bool:
        return self._started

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

