"""Tests for the lightweight preview-frame handoff and diagnostics."""

import pytest

pytest.importorskip("pylibobs")

import pulse.engine.runtime as runtime_module


class FakeLib:
    def obs_get_active_fps(self):
        return 60.0

    def obs_get_average_frame_time_ns(self):
        return 16_666_667

    def obs_get_lagged_frames(self):
        return 3

    def obs_get_total_frames(self):
        return 120


def make_runtime():
    runtime = runtime_module.ObsRuntime.__new__(runtime_module.ObsRuntime)
    import threading

    runtime._lock = threading.Lock()
    runtime._frame = None
    runtime._preview_frames_total = 0
    runtime._preview_stats_frames = 0
    runtime._preview_stats_at = 1.0
    runtime._preview_fps = 0.0
    runtime._preview_display_total = 0
    runtime._preview_stats_display = 0
    runtime._preview_bytes_total = 0
    runtime._preview_stats_bytes = 0
    runtime._preview_display_fps = 0.0
    runtime._preview_mb_s = 0.0
    runtime._last_frame_received_ns = 0
    return runtime


def test_preview_keeps_only_latest_frame_and_counts_received_frames(monkeypatch):
    runtime = make_runtime()
    monkeypatch.setattr(runtime_module, "get_lib", lambda: FakeLib())
    monkeypatch.setattr(runtime_module.time, "monotonic", lambda: 2.0)
    monkeypatch.setattr(runtime_module.time, "monotonic_ns", lambda: 2_000_000_000)

    runtime._on_frame([bytes(16)], [8], 2, 2, 7, 100)
    runtime._on_frame([bytes([1]) * 16], [8], 2, 2, 7, 200)

    frame = runtime.take_frame()
    assert frame is not None
    assert frame.data == bytes([1]) * 16
    assert runtime.take_frame() is None

    stats = runtime.stats()
    assert stats.preview_fps == 2.0
    assert stats.preview_display_fps == 1.0
    assert stats.preview_mb_s == pytest.approx(32 / (1024 * 1024))
    assert stats.preview_age_ms == 0.0
    assert stats.fps == 60.0
    assert stats.lagged_frames == 3


def test_invalid_preview_frame_is_ignored():
    runtime = make_runtime()

    runtime._on_frame([b""], [8], 2, 2, 7, 100)
    runtime._on_frame([bytes(8)], [8], 2, 2, 7, 100)

    assert runtime.take_frame() is None
    assert runtime._preview_frames_total == 0



@pytest.mark.parametrize(
    ("output_fps", "preview_fps", "expected"),
    [
        (60, 30, 2),
        (60, 20, 3),
        (30, 30, 1),
        (60, 120, 1),
        (120, 30, 4),
        (1, 30, 1),
    ],
)
def test_preview_frame_divisor_limits_native_callback_rate(output_fps, preview_fps, expected):
    assert runtime_module._preview_frame_divisor(output_fps, preview_fps) == expected
