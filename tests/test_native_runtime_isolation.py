"""The C backend must not import the legacy pylibobs runtime adapter."""

import ctypes
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import pulse.engine.native_runtime as native_runtime


def test_native_runtime_import_does_not_load_pylibobs():
    script = (
        "import sys; "
        "import pulse.engine.native_runtime; "
        "import pulse.engine.native_audio; "
        "import pulse.engine.native_outputs; "
        "import pulse.engine.native_scenes; "
        "import pulse.ui.dialogs.settings; "
        "import pulse.ui.main_window; "
        "assert 'pylibobs' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert result.returncode == 0, result.stderr


def test_native_preview_callback_uses_c_engine_registration(monkeypatch):
    callback_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
    callback = callback_type(lambda _param, _frame: None)

    class FakeBridge:
        def __init__(self, width, height):
            self.width = width
            self.height = height

        def callback_address(self):
            return ctypes.cast(callback, ctypes.c_void_p).value

        def param_address(self):
            return 1234

    class FakeNative:
        started = True
        raw_video_callback_type = callback_type

        def __init__(self):
            self.registered = None
            self.removed = False

        def add_raw_video_callback(self, width, height, divisor, callback_ptr, param):
            self.registered = (width, height, divisor, callback_ptr, param)

        def remove_raw_video_callback(self):
            self.removed = True

    config = SimpleNamespace(
        video=SimpleNamespace(
            base_width=1920,
            base_height=1080,
            output_size=(1920, 1080),
            fps=60,
        ),
        general=SimpleNamespace(preview_fps=30),
    )
    runtime = native_runtime.NativeObsRuntime(config)
    runtime.native = FakeNative()
    monkeypatch.setattr(native_runtime, "PreviewBridge", FakeBridge)

    runtime._install_preview_callback()

    assert runtime.native.registered[:3] == (1280, 720, 2)
    assert runtime._bridge.width == 1280
    assert runtime._bridge.height == 720
    assert runtime._remove_preview_callback() is True
    assert runtime.native.removed is True
    assert runtime._bridge is None

def test_native_source_property_schema_uses_current_settings():
    from pulse.native_engine import NativeSource

    class FakeEngine:
        def __init__(self):
            self.request = None

        def source_properties(self, type_id, settings):
            self.request = (type_id, settings)
            return [{"name": "device", "type": 4, "visible": True}]

    class FakeSource(NativeSource):
        @property
        def id(self):
            return "test_input"

        def settings(self):
            return {"device": "camera-1", "use_custom": True}

    engine = FakeEngine()
    source = FakeSource(engine, ctypes.c_void_p(1))

    schema = source.property_schema()

    assert schema == [{"name": "device", "type": 4, "visible": True}]
    assert engine.request == (
        "test_input",
        {"device": "camera-1", "use_custom": True},
    )

def test_native_shutdown_runs_when_preview_callback_detach_fails():
    class FailingNative:
        started = True

        def __init__(self):
            self.shutdown_called = False

        def remove_raw_video_callback(self):
            raise RuntimeError("simulated callback detach failure")

        def shutdown(self):
            # The C Engine shutdown path is responsible for a final detach.
            self.shutdown_called = True
            self.started = False

    config = SimpleNamespace(
        video=SimpleNamespace(
            base_width=1920,
            base_height=1080,
            output_size=(1920, 1080),
            fps=60,
        ),
        general=SimpleNamespace(preview_fps=30),
    )
    runtime = native_runtime.NativeObsRuntime(config)
    native = FailingNative()
    runtime.native = native
    runtime._started = True
    runtime._callback = (object(), object())
    runtime._bridge = object()

    runtime.shutdown()

    assert native.shutdown_called is True
    assert runtime.native is None
    assert runtime._callback is None
    assert runtime._bridge is None

def test_filter_enumeration_releases_handles_acquired_before_failure():
    from pulse.native_engine import NativeSource

    released = []

    class FakeLib:
        @staticmethod
        def pulse_engine_source_filter_count(_source, out_count):
            out_count._obj.value = 2
            return 0

        @staticmethod
        def pulse_engine_source_filter_get(_source, index, out_filter):
            if index == 0:
                out_filter._obj.value = 2
                return 0
            return 2

        @staticmethod
        def pulse_engine_source_release(pointer):
            released.append(pointer.value)

    class FakeEngine:
        started = True

        def __init__(self):
            self._lib = FakeLib()
            self.sources = []

        @staticmethod
        def _check(result):
            if result:
                raise RuntimeError("simulated filter lookup failure")

    engine = FakeEngine()
    source = NativeSource(engine, ctypes.c_void_p(1))

    with pytest.raises(RuntimeError, match="simulated filter lookup failure"):
        source.filters()

    assert released == [2]
    assert engine.sources == []

def test_native_duplicate_item_removes_clone_when_attach_fails(monkeypatch):
    pytest.importorskip("PySide6")
    from pulse.engine import native_scenes

    class FakeScene:
        @staticmethod
        def items():
            return []

    class FakeSource:
        def __init__(self, engine, uuid):
            self.engine = engine
            self.uuid = uuid
            self.name = "Duplicate"
            self.removed = False

        def duplicate(self, _name):
            clone = FakeSource(self.engine, "clone-uuid")
            self.engine.sources.append(clone)
            return clone

        def remove(self):
            self.removed = True
            self.engine.sources.remove(self)

    class FakeEngine:
        def __init__(self):
            self.sources = []

    class FakeItem:
        pass

    engine = FakeEngine()
    original = FakeSource(engine, "original-uuid")
    ref = SimpleNamespace(is_scene=False, source=original, item=FakeItem())
    collection = native_scenes.NativeSceneCollection(engine, (1920, 1080))
    collection._scenes = {"Scene": FakeScene()}
    collection._current = "Scene"
    monkeypatch.setattr(native_scenes, "unique_name", lambda name, _extra: name)
    monkeypatch.setattr(collection, "_attach", lambda _scene, _source: None)

    assert collection.duplicate_item(ref) is None
    assert engine.sources == []
    assert collection._sources == {}

def test_native_engine_keeps_ctypes_video_callback_alive_until_removal():
    from pulse.native_engine import NativeEngine

    class FakeLib:
        @staticmethod
        def pulse_engine_add_raw_video_callback(*_args):
            return 0

        @staticmethod
        def pulse_engine_remove_raw_video_callback(*_args):
            return 0

    engine = NativeEngine.__new__(NativeEngine)
    engine._lib = FakeLib()
    engine._handle = ctypes.c_void_p(1)
    engine._started = True
    engine._raw_video_callback = None
    callback = NativeEngine.raw_video_callback_type(
        lambda _param, _frame: None
    )

    engine.add_raw_video_callback(2, 2, 1, callback, 1234)

    assert engine._raw_video_callback is callback

    engine.remove_raw_video_callback()

    assert engine._raw_video_callback is None

def test_native_source_load_rolls_back_partial_python_wrapping_without_dropping_outputs():
    from pulse.native_engine import NativeEngine

    class FakeLib:
        clear_calls = 0

        @staticmethod
        def pulse_engine_load_sources_json(_handle, _payload, scene_count, source_count):
            scene_count._obj.value = 1
            source_count._obj.value = 1
            return 0

        @staticmethod
        def pulse_engine_scene_get(_handle, _index, out_pointer):
            out_pointer._obj.value = 101
            return 0

        @staticmethod
        def pulse_engine_source_get(_handle, _index, _out_pointer):
            return 2

        def pulse_engine_clear_sources(self, _handle):
            self.clear_calls += 1
            return 0

    engine = NativeEngine.__new__(NativeEngine)
    engine._lib = FakeLib()
    engine._handle = ctypes.c_void_p(1)
    engine._started = True
    engine.scenes = [SimpleNamespace(_pointer=ctypes.c_void_p(11))]
    engine.sources = [SimpleNamespace(_pointer=ctypes.c_void_p(12))]
    engine.meters = []
    engine.faders = []
    engine.outputs = [SimpleNamespace(_pointer=ctypes.c_void_p(21))]
    engine.encoders = [SimpleNamespace(_pointer=ctypes.c_void_p(22))]
    engine.services = [SimpleNamespace(_pointer=ctypes.c_void_p(23))]
    engine._check = lambda result: (_ for _ in ()).throw(
        RuntimeError("simulated source wrapper failure")
    ) if result else None

    with pytest.raises(RuntimeError, match="simulated source wrapper failure"):
        engine.load_sources([{"name": "source"}])

    assert engine._lib.clear_calls == 1
    assert engine.scenes == []
    assert engine.sources == []
    assert engine.meters == []
    assert engine.faders == []
    assert engine.outputs[0]._pointer.value == 21
    assert engine.encoders[0]._pointer.value == 22
    assert engine.services[0]._pointer.value == 23

def test_native_scene_restore_clears_loaded_graph_when_model_rebuild_fails(monkeypatch):
    pytest.importorskip("PySide6")
    from pulse.engine.native_scenes import NativeSceneCollection

    class FakeScene:
        name = "Loaded scene"

        @staticmethod
        def items():
            return []

    class FakeSource:
        uuid = "unused-source"

    class FakeEngine:
        def __init__(self):
            self.clear_calls = 0

        @staticmethod
        def clear_program():
            pass

        @staticmethod
        def load_sources(_sources):
            return [FakeScene()], [FakeSource()]

        def clear_sources(self):
            self.clear_calls += 1

    engine = FakeEngine()
    collection = NativeSceneCollection(engine, (1920, 1080))
    monkeypatch.setattr(
        collection, "_sync_sources",
        lambda: (_ for _ in ()).throw(RuntimeError("simulated model failure")),
    )

    with pytest.raises(RuntimeError, match="simulated model failure"):
        collection.restore({"sources": [], "scene_order": []})

    assert engine.clear_calls == 1
    assert collection._scenes == {}
    assert collection._sources == {}
    assert collection._scene_sources == {}
    assert collection.current_scene is None

def test_native_engine_rejects_incompatible_abi_version():
    from pulse.native_engine import NativeEngine

    engine = NativeEngine.__new__(NativeEngine)
    engine._lib = SimpleNamespace(
        pulse_engine_get_abi_version=lambda: 999
    )

    with pytest.raises(RuntimeError, match="Несовместимая версия.*ABI"):
        engine._verify_abi_version()

def test_native_engine_keeps_handle_and_callback_when_shutdown_fails():
    from pulse.native_engine import NativeEngine

    class FakeLib:
        destroy_calls = 0

        @staticmethod
        def pulse_engine_shutdown(_handle):
            return 4

        def pulse_engine_destroy(self, _handle):
            self.destroy_calls += 1

    callback = NativeEngine.raw_video_callback_type(lambda _param, _frame: None)
    engine = NativeEngine.__new__(NativeEngine)
    engine._lib = FakeLib()
    engine._handle = ctypes.c_void_p(123)
    engine._started = True
    engine._raw_video_callback = callback
    engine.scenes = []
    engine.sources = []
    engine.meters = []
    engine.faders = []
    engine.outputs = []
    engine.encoders = []
    engine.services = []
    engine._check = lambda _result: (_ for _ in ()).throw(
        RuntimeError("simulated shutdown failure")
    )

    with pytest.raises(RuntimeError, match="simulated shutdown failure"):
        engine.shutdown()

    assert engine._handle.value == 123
    assert engine._started is True
    assert engine._raw_video_callback is callback
    assert engine._lib.destroy_calls == 0

def test_native_runtime_retains_preview_bridge_when_engine_shutdown_fails():
    class FailingNative:
        started = True

        @staticmethod
        def remove_raw_video_callback():
            raise RuntimeError("callback still registered")

        @staticmethod
        def shutdown():
            raise RuntimeError("native shutdown failed")

    config = SimpleNamespace(
        video=SimpleNamespace(
            base_width=1920,
            base_height=1080,
            output_size=(1920, 1080),
            fps=60,
        ),
        general=SimpleNamespace(preview_fps=30),
    )
    runtime = native_runtime.NativeObsRuntime(config)
    native = FailingNative()
    callback = object()
    bridge = object()
    runtime.native = native
    runtime._started = True
    runtime._callback = (callback, bridge)
    runtime._bridge = bridge

    with pytest.raises(RuntimeError, match="native shutdown failed"):
        runtime.shutdown()

    assert runtime.native is native
    assert runtime._callback == (callback, bridge)
    assert runtime._bridge is bridge
    assert runtime.started is False

def test_native_engine_passes_discovered_modules_through_c_abi(monkeypatch, tmp_path):
    from pulse import native_engine

    captured = {}

    class FakeLib:
        @staticmethod
        def pulse_engine_create(_locale, _config_path, out_handle):
            out_handle._obj.value = 123
            return 0

        @staticmethod
        def pulse_engine_start(_handle):
            return 0

        @staticmethod
        def pulse_engine_configure_media(_handle, media_ptr):
            media = media_ptr._obj
            assert media.base_width == 1920
            assert media.output_width == 1280
            assert media.nix_platform == 2
            return 0

        @staticmethod
        def pulse_engine_load_modules(_handle, modules, count, summary_ptr):
            captured["count"] = count
            captured["modules"] = [
                (
                    modules[i].name.decode(),
                    modules[i].binary_path.decode(),
                    modules[i].data_path.decode(),
                )
                for i in range(count)
            ]
            summary = summary_ptr._obj
            summary.discovered = count
            summary.loaded = count
            summary.already_loaded = 0
            summary.skipped = 0
            summary.failed = 0
            return 0

    monkeypatch.setattr(
        native_engine, "discover_obs_modules",
        lambda _path: [("image-source", "/usr/lib/obs/image-source.so",
                        "/usr/share/obs/image-source")],
    )
    monkeypatch.setattr(
        native_engine.paths, "libobs_config_dir", lambda: tmp_path
    )

    engine = native_engine.NativeEngine.__new__(native_engine.NativeEngine)
    engine.libobs_path = "/usr/lib/libobs.so"
    engine._lib = FakeLib()
    engine._handle = ctypes.c_void_p()
    engine._started = False
    engine._raw_video_callback = None
    engine.module_summary = {}
    engine._media_options = {}
    engine._check = lambda result: (_ for _ in ()).throw(
        RuntimeError(f"unexpected C ABI error: {result}")
    ) if result else None
    engine.input_types = lambda: [{"id": "image_source"}]

    result = engine.start(
        base_size=(1920, 1080),
        output_size=(1280, 720),
        fps=60,
        sample_rate=48000,
        stereo=True,
        wayland=True,
    )

    assert captured["count"] == 1
    assert captured["modules"] == [
        ("image-source", "/usr/lib/obs/image-source.so",
         "/usr/share/obs/image-source")
    ]
    assert result == {
        "discovered": 1, "loaded": 1, "already_loaded": 0,
        "skipped": 0, "failed": 0,
    }

def test_native_audio_refresh_reads_flags_from_native_source_handle(monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QObject, Signal

    app = QCoreApplication.instance() or QCoreApplication([])

    from pulse.engine import catalog
    from pulse.engine.native_audio import NativeAudioManager

    class FakeSource:
        uuid = "audio-source-uuid"
        id = "test_audio_input"
        name = "Test audio input"

        def __init__(self):
            self.flags_reads = 0

        @property
        def output_flags(self):
            self.flags_reads += 1
            return 2

    class FakeScenes(QObject):
        items_changed = Signal()

        def __init__(self, source):
            super().__init__()
            self.source = source

        def items(self):
            return [SimpleNamespace(is_scene=False, source=self.source)]

    class FakeEngine:
        @staticmethod
        def catalog(_category):
            raise AssertionError("Native audio refresh must not enumerate legacy catalogs")

    monkeypatch.setattr(
        catalog, "_legacy_bindings",
        lambda: (_ for _ in ()).throw(AssertionError("legacy pylibobs path used")),
    )
    source = FakeSource()
    manager = NativeAudioManager(
        FakeScenes(source), SimpleNamespace(), FakeEngine()
    )
    created = []
    manager._create_entry = lambda item, is_global: created.append(
        (item.id, is_global)
    )

    try:
        manager.refresh()
    finally:
        manager._poll_timer.stop()

    assert created == [("test_audio_input", False)]
    assert source.flags_reads == 1
    assert app is not None

def test_native_engine_reads_encoder_capabilities_from_c_abi():
    from pulse.native_engine import NativeEngine

    class FakeLib:
        @staticmethod
        def pulse_engine_encoder_get_caps(handle, type_id, out_caps):
            assert handle.value == 77
            assert type_id == b"obs_x264"
            out_caps._obj.value = 0x9
            return 0

    engine = NativeEngine.__new__(NativeEngine)
    engine._lib = FakeLib()
    engine._handle = ctypes.c_void_p(77)
    engine._started = True
    engine._check = lambda result: (_ for _ in ()).throw(
        RuntimeError(f"unexpected C ABI error: {result}")
    ) if result else None

    assert engine.encoder_caps("obs_x264") == 0x9

def test_native_auto_encoder_selection_skips_deprecated_and_internal_types():
    pytest.importorskip("PySide6")
    from pulse.engine.native_outputs import NativeOutputManager
    from pulse.native_engine import NativeEngine

    class FakeEngine:
        ENCODER_CAP_HIDDEN = NativeEngine.ENCODER_CAP_HIDDEN

        @staticmethod
        def catalog(category):
            assert category == "encoder"
            return [
                {"id": "obs_x264", "name": "x264", "flags": 1},
                {"id": "deprecated_h264", "name": "Deprecated", "flags": 1},
                {"id": "internal_h264", "name": "Internal", "flags": 1},
                {"id": "aac", "name": "AAC", "flags": 0},
            ]

        @staticmethod
        def encoder_caps(type_id):
            return {
                "obs_x264": 0,
                "deprecated_h264": NativeEngine.ENCODER_CAP_DEPRECATED,
                "internal_h264": NativeEngine.ENCODER_CAP_INTERNAL,
                "aac": 0,
            }[type_id]

    manager = NativeOutputManager(SimpleNamespace(), FakeEngine())

    assert manager._video_encoder_candidates("auto") == ["obs_x264"]

def test_native_runtime_delivers_preview_frame_and_can_restart(monkeypatch):
    """Exercise the real C preview bridge through the runtime lifecycle."""
    bridge_module = pytest.importorskip("pulse._preview_bridge")
    from pulse.engine.runtime_base import Frame

    class VideoData(ctypes.Structure):
        _fields_ = [
            ("data", ctypes.POINTER(ctypes.c_uint8) * 8),
            ("linesize", ctypes.c_uint32 * 8),
            ("timestamp", ctypes.c_uint64),
        ]

    from pulse.native_engine import NativeEngine as NativeEngineAdapter

    callback_type = NativeEngineAdapter.raw_video_callback_type

    class FakeNative:
        raw_video_callback_type = callback_type

        def __init__(self):
            self.started = False
            self.callback = None
            self.param = None
            self.shutdown_calls = 0

        def start(self, **_kwargs):
            self.started = True
            return {
                "discovered": 1, "loaded": 1, "already_loaded": 0,
                "skipped": 0, "failed": 0,
            }

        @staticmethod
        def input_types():
            return [{"id": "image_source"}]

        def add_raw_video_callback(
            self, _width, _height, _divisor, callback, param
        ):
            self.callback = callback
            self.param = param

        def remove_raw_video_callback(self):
            self.callback = None
            self.param = None

        def shutdown(self):
            self.remove_raw_video_callback()
            self.started = False
            self.shutdown_calls += 1

    config = SimpleNamespace(
        video=SimpleNamespace(
            base_width=1920,
            base_height=1080,
            output_size=(1920, 1080),
            fps=60,
            scale_type=0,
        ),
        audio=SimpleNamespace(sample_rate=48000, stereo=True),
        general=SimpleNamespace(preview_fps=30),
    )
    instances = []

    def create_native():
        native = FakeNative()
        instances.append(native)
        return native

    monkeypatch.setattr(native_runtime, "NativeEngine", create_native)
    monkeypatch.setattr(native_runtime, "PreviewBridge", bridge_module.PreviewBridge)

    runtime = native_runtime.NativeObsRuntime(config)

    for expected_timestamp in (123456, 654321):
        runtime.start()
        native = runtime.native
        assert native is instances[-1]
        assert native.started
        assert native.callback is not None

        width, height = runtime._preview_size()
        stride = width * 4
        row = bytes((17, 34, 51, 255)) * width
        payload = row * height
        raw = (ctypes.c_uint8 * len(payload)).from_buffer_copy(payload)
        planes = (ctypes.POINTER(ctypes.c_uint8) * 8)()
        planes[0] = ctypes.cast(raw, ctypes.POINTER(ctypes.c_uint8))
        linesizes = (ctypes.c_uint32 * 8)()
        linesizes[0] = stride
        video_frame = VideoData(planes, linesizes, expected_timestamp)

        # This calls the compiled C bridge callback registered with the fake
        # engine, following the same callback ABI used by libobs.
        native.callback(
            ctypes.c_void_p(native.param),
            ctypes.cast(ctypes.byref(video_frame), ctypes.c_void_p),
        )

        frame = runtime.take_frame()
        assert isinstance(frame, Frame)
        assert (frame.width, frame.height, frame.stride) == (
            width, height, stride
        )
        assert frame.timestamp_ns == expected_timestamp
        assert frame.data == payload

        runtime.shutdown()
        assert runtime.native is None
        assert runtime._bridge is None
        assert runtime._callback is None
        assert native.started is False
        assert native.shutdown_calls == 1

    assert len(instances) == 2

def test_native_engine_source_name_exists_uses_c_abi():
    from pulse.native_engine import NativeEngine

    class FakeLib:
        @staticmethod
        def pulse_engine_source_name_exists(handle, name, out_exists):
            assert handle.value == 77
            assert name == b"Pulse Scene"
            out_exists._obj.value = 1
            return 0

    engine = NativeEngine.__new__(NativeEngine)
    engine._lib = FakeLib()
    engine._handle = ctypes.c_void_p(77)
    engine._started = True
    engine._check = lambda result: (_ for _ in ()).throw(
        RuntimeError(f"unexpected C ABI error: {result}")
    ) if result else None

    assert engine.source_name_exists("Pulse Scene")


def test_unique_name_uses_native_engine_without_pylibobs():
    from pulse.engine.util import unique_name

    class FakeNativeEngine:
        @staticmethod
        def source_name_exists(name):
            return name in {"Desktop Audio", "Desktop Audio 2"}

    assert unique_name("Desktop Audio", engine=FakeNativeEngine()) == "Desktop Audio 3"
    assert unique_name(
        "Desktop Audio", {"Desktop Audio 3"}, engine=FakeNativeEngine()
    ) == "Desktop Audio 4"

