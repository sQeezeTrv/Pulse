"""Tests for the native GIL-free preview frame bridge."""

import ctypes

import pytest

bridge_module = pytest.importorskip("pulse._preview_bridge")
PreviewBridge = bridge_module.PreviewBridge


class VideoData(ctypes.Structure):
    _fields_ = [
        ("data", ctypes.POINTER(ctypes.c_uint8) * 8),
        ("linesize", ctypes.c_uint32 * 8),
        ("timestamp", ctypes.c_uint64),
    ]


Callback = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.POINTER(VideoData)
)


def send_frame(
    bridge, payload: bytes, timestamp: int, *, width: int = 2,
    height: int = 2, source_stride: int | None = None,
) -> None:
    source_stride = width * 4 if source_stride is None else source_stride
    raw = (ctypes.c_uint8 * len(payload)).from_buffer_copy(payload)
    planes = (ctypes.POINTER(ctypes.c_uint8) * 8)()
    planes[0] = ctypes.cast(raw, ctypes.POINTER(ctypes.c_uint8))
    linesizes = (ctypes.c_uint32 * 8)()
    linesizes[0] = source_stride
    frame = VideoData(planes, linesizes, timestamp)

    callback = ctypes.cast(bridge.callback_address(), Callback)
    callback(ctypes.c_void_p(bridge.param_address()), ctypes.byref(frame))


def test_native_bridge_returns_latest_frame_without_a_python_callback():
    bridge = PreviewBridge(2, 2)
    first = bytes([1]) * 16
    latest = bytes([2]) * 16

    send_frame(bridge, first, 100)
    send_frame(bridge, latest, 200)

    assert bridge.take_latest() == (latest, 8, 2, 2, 200)
    assert bridge.take_latest() is None
    assert bridge.stats() == (2, 2, 1)


def test_native_bridge_reports_empty_buffer():
    bridge = PreviewBridge(2, 2)

    assert bridge.take_latest() is None
    assert bridge.stats() == (0, 0, 0)


def test_native_bridge_copies_padded_rows_into_tightly_packed_frame():
    bridge = PreviewBridge(2, 2)
    # Each source row has 4 bytes of padding after the two BGRA pixels.
    source = bytes(range(12)) + bytes(range(12, 24))
    send_frame(bridge, source, 300, source_stride=12)

    frame, stride, width, height, timestamp = bridge.take_latest()
    assert frame == bytes(range(8)) + bytes(range(12, 20))
    assert (stride, width, height, timestamp) == (8, 2, 2, 300)


def test_native_bridge_drops_frames_with_too_small_source_stride():
    bridge = PreviewBridge(2, 2)
    send_frame(bridge, bytes(16), 400, source_stride=4)

    assert bridge.take_latest() is None
    assert bridge.stats() == (1, 0, 1)


def test_native_bridge_rejects_invalid_dimensions():
    with pytest.raises(ValueError):
        PreviewBridge(0, 720)
