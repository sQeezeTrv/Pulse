"""Native libobs runtime backed by the Pulse C Engine.

Preview frame handoff is shared with the legacy backend without inheriting or
importing its pylibobs lifecycle implementation.
"""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import time

from pulse.engine.runtime_base import (
    PreviewRuntimeBase, RuntimeStats, PreviewBridge, _preview_frame_divisor,
)
from pulse.native_engine import NativeEngine

log = logging.getLogger(__name__)


class NativeObsRuntime(PreviewRuntimeBase):
    """Use C Engine for libobs lifecycle while retaining the existing preview bridge."""

    def __init__(self, config):
        super().__init__(config)
        self.native: NativeEngine | None = None

    @property
    def version(self) -> str:
        return self.native.version if self.native is not None and self.native.started else ""

    def start(self) -> None:
        if self._started:
            return
        if self.native is not None:
            raise RuntimeError(
                "Предыдущий экземпляр C Engine ещё не завершил shutdown; "
                "повторный запуск небезопасен."
            )

        native = NativeEngine()
        wayland = False
        if platform.system() == "Linux":
            wayland = bool(
                os.environ.get("WAYLAND_DISPLAY")
                or os.environ.get("XDG_SESSION_TYPE") == "wayland"
            )

        video = self.config.video
        audio = self.config.audio
        try:
            self.native = native
            self.module_summary = native.start(
                base_size=(video.base_width, video.base_height),
                output_size=video.output_size,
                fps=video.fps,
                sample_rate=audio.sample_rate,
                stereo=audio.stereo,
                scale_type=video.scale_type,
                graphics_module="libobs-opengl",
                wayland=wayland,
            )
            self.failed_modules = []
            if self.module_summary.get("failed", 0):
                log.warning(
                    "C Engine: %s OBS-модулей не загрузились; успешно: %s из %s",
                    self.module_summary["failed"],
                    self.module_summary.get("loaded", 0),
                    self.module_summary.get("discovered", 0),
                )
            self.canvas_size = (video.base_width, video.base_height)
            self.output_size = video.output_size
            self._started = True
            if not self.native.input_types():
                raise RuntimeError(
                    "C Engine запустил libobs, но список типов источников пуст."
                )
            self._install_preview_callback()
        except Exception:
            self._started = False
            self._remove_preview_callback()
            try:
                native.shutdown()
            except Exception:
                # Keep native and bridge references alive if libobs could not
                # detach its callback. A later shutdown attempt can retry.
                log.exception("Не удалось завершить C Engine после ошибки запуска")
                raise
            else:
                self._callback = None
                self._bridge = None
                self.native = None
            raise

    def _install_preview_callback(
        self, preview_fps: int | None = None, output_fps: int | None = None
    ) -> None:
        if self.native is None or not self.native.started:
            raise RuntimeError("Нативный C Engine не запущен.")
        if PreviewBridge is None:
            raise RuntimeError(
                "Для C Engine требуется собранное расширение pulse._preview_bridge."
            )

        width, height = self._preview_size()
        preview_fps = max(1, int(
            self.config.general.preview_fps if preview_fps is None else preview_fps
        ))
        output_fps = max(1, int(
            self.config.video.fps if output_fps is None else output_fps
        ))
        divisor = _preview_frame_divisor(output_fps, preview_fps)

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

        bridge = PreviewBridge(width, height)
        callback = ctypes.cast(bridge.callback_address(), self.native.raw_video_callback_type)
        param = bridge.param_address()
        try:
            self.native.add_raw_video_callback(
                width, height, divisor, callback, param
            )
        except Exception:
            del callback
            del bridge
            raise

        self._bridge = bridge
        self._callback = (callback, bridge)
        self._preview_frame_bytes = width * height * 4
        log.info(
            "Предпросмотр C Engine: %sx%s, целевая частота %s FPS, делитель %s",
            width, height, preview_fps, divisor,
        )

    def _remove_preview_callback(self) -> bool:
        if self._callback is None:
            return True
        if self.native is None or not self.native.started:
            self._callback = None
            self._bridge = None
            return True
        try:
            self.native.remove_raw_video_callback()
        except Exception:
            log.exception("Не удалось отключить callback предпросмотра через C Engine")
            return False
        self._callback = None
        self._bridge = None
        return True

    def _reset_video(self, video) -> None:
        if self.native is None or not self.native.started:
            raise RuntimeError("Нативный C Engine не запущен.")
        self.native.reset_video(
            base_size=(video.base_width, video.base_height),
            output_size=video.output_size,
            fps=video.fps,
            scale_type=video.scale_type,
        )
        self.canvas_size = (video.base_width, video.base_height)
        self.output_size = video.output_size

    def _reset_audio(self, audio) -> None:
        if self.native is None or not self.native.started:
            raise RuntimeError("Нативный C Engine не запущен.")
        self.native.reset_audio(audio.sample_rate, audio.stereo)

    def stats(self) -> RuntimeStats:
        preview = self.preview_stats()
        if self.native is None or not self.native.started:
            return RuntimeStats(
                fps=0.0,
                frame_time_ms=0.0,
                lagged_frames=0,
                total_frames=0,
                **preview,
            )
        native = self.native.runtime_stats()
        return RuntimeStats(
            fps=float(native["fps"]),
            frame_time_ms=float(native["frame_time_ns"]) / 1_000_000,
            lagged_frames=int(native["lagged_frames"]),
            total_frames=int(native["total_frames"]),
            **preview,
        )

    def shutdown(self) -> None:
        if not self._started and self.native is None:
            return
        self._started = False
        self._remove_preview_callback()
        if self.native is not None:
            native = self.native
            # Do not release the bridge or native owner unless C confirms that
            # libobs has stopped dispatching callbacks.
            native.shutdown()
            self._callback = None
            self._bridge = None
            self.native = None
