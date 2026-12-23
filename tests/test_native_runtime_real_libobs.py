"""Opt-in integration test against the system libobs and compiled Pulse C Engine."""

from __future__ import annotations

import os
import time

import pytest


@pytest.mark.skipif(
    os.environ.get("PULSE_RUN_REAL_LIBOBS_TEST") != "1",
    reason="requires system libobs, OBS modules, Xvfb and compiled C Engine",
)
def test_native_runtime_receives_real_libobs_frame():
    from PySide6.QtGui import QImage

    from pulse.config import AppConfig
    from pulse.engine.native_runtime import NativeObsRuntime

    config = AppConfig()
    config.video.base_width = 640
    config.video.base_height = 360
    config.video.output_height = 360
    config.video.fps = 30
    config.general.preview_fps = 15
    config.sanitize()

    runtime = NativeObsRuntime(config)
    try:
        runtime.start()
        assert runtime.started
        assert runtime.native is not None
        assert runtime.module_summary["loaded"] > 0

        deadline = time.monotonic() + 8.0
        frame = None
        while time.monotonic() < deadline:
            frame = runtime.take_frame()
            if frame is not None:
                break
            time.sleep(0.02)

        assert frame is not None, "NativeObsRuntime did not receive a real libobs frame"
        assert (frame.width, frame.height) == (640, 360)
        assert frame.stride >= frame.width * 4
        assert len(frame.data) >= frame.stride * frame.height

        # Match the format and lifetime handoff used by PreviewWidget.set_frame.
        image = QImage(
            frame.data, frame.width, frame.height, frame.stride,
            QImage.Format.Format_RGB32,
        )
        assert not image.isNull()
        assert image.width() == 640
        assert image.height() == 360
        assert image.copy().size() == image.size()
    finally:
        runtime.shutdown()
    assert not runtime.started
    assert runtime.native is None
