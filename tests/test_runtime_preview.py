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
    runtime._bridge = None
    runtime._preview_frame_bytes = 0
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
    assert stats.preview_dropped == 0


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



def test_apply_preview_fps_reinstalls_callback_without_resetting_video(monkeypatch):
    runtime = make_runtime()
    runtime._started = True
    runtime.config = type("Config", (), {
        "general": type("General", (), {"preview_fps": 30})()
    })()
    removed = []
    installed = []
    monkeypatch.setattr(runtime, "_remove_preview_callback", lambda: removed.append(True) or True)
    monkeypatch.setattr(
        runtime, "_install_preview_callback",
        lambda preview_fps=None: installed.append(preview_fps),
    )

    runtime.apply_preview_fps(15)

    assert removed == [True]
    assert installed == [15]


def test_apply_preview_fps_restores_previous_callback_if_new_rate_fails(monkeypatch):
    runtime = make_runtime()
    runtime._started = True
    runtime.config = type("Config", (), {
        "general": type("General", (), {"preview_fps": 30})()
    })()
    installed = []

    def install(preview_fps=None):
        installed.append(preview_fps)
        if preview_fps == 15:
            raise RuntimeError("registration failed")

    monkeypatch.setattr(runtime, "_remove_preview_callback", lambda: True)
    monkeypatch.setattr(runtime, "_install_preview_callback", install)

    with pytest.raises(RuntimeError, match="registration failed"):
        runtime.apply_preview_fps(15)

    assert installed == [15, 30]



def test_apply_video_uses_new_output_fps_for_preview_divisor(monkeypatch):
    from pulse.config import VideoConfig

    runtime = make_runtime()
    monkeypatch.setattr(runtime, "_remove_preview_callback", lambda: True)
    monkeypatch.setattr(runtime, "_reset_video", lambda video: None)
    installed = []
    monkeypatch.setattr(
        runtime, "_install_preview_callback",
        lambda preview_fps=None, output_fps=None: installed.append((preview_fps, output_fps)),
    )

    runtime.apply_video(VideoConfig(fps=60))

    assert installed == [(None, 60)]



def test_glib_pump_respects_time_budget(monkeypatch):
    class FakeGLib:
        def __init__(self):
            self.calls = 0

        def g_main_context_iteration(self, _context, _may_block):
            self.calls += 1
            return 1

    fake_glib = FakeGLib()
    monkeypatch.setattr(runtime_module, "_glib", fake_glib)
    monkeypatch.setattr(runtime_module.platform, "system", lambda: "Linux")
    ticks = iter((0, 0, 1_000_000, 2_000_000, 3_000_000, 4_000_000))
    monkeypatch.setattr(runtime_module.time, "monotonic_ns", lambda: next(ticks))

    assert runtime_module.pump_glib_events(time_budget_ms=4.0) == 4
    assert fake_glib.calls == 4
