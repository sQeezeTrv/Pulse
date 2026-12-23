"""Regression tests for transactional Studio startup cleanup."""

import pytest
from PySide6.QtCore import QObject, Signal

import pulse.engine.studio as studio_module


class FakeEmitter(QObject):
    error = Signal(str)

    def __init__(self, parent=None, events=None):
        super().__init__(parent)
        self.events = events if events is not None else []


class FakeRuntime:
    def __init__(self, _config):
        self.canvas_size = (1920, 1080)
        self.native = object()
        self.events = []

    def start(self):
        self.events.append("runtime.start")

    def shutdown(self):
        self.events.append("runtime.shutdown")


class FakeScenes(FakeEmitter):
    def shutdown(self):
        self.events.append("scenes.shutdown")


class FakeAudio(FakeEmitter):
    def shutdown(self):
        self.events.append("audio.shutdown")


class FakeOutputs(FakeEmitter):
    pass


def test_start_failure_cleans_up_initialized_components_without_saving(monkeypatch):
    config = type("Config", (), {
        "ui": type("UI", (), {"last_collection": "default"})(),
        "audio": object(),
    })()
    runtime = FakeRuntime(config)
    events = runtime.events

    class Scenes(FakeScenes):
        def __init__(self, native, canvas_size, parent):
            super().__init__(parent, events)

    class Audio(FakeAudio):
        def __init__(self, scenes, audio_config, engine, parent):
            super().__init__(parent, events)

    class Outputs(FakeOutputs):
        def __init__(self, config, engine, parent):
            super().__init__(parent, events)

    from pulse.engine import native_audio, native_outputs, native_scenes

    monkeypatch.setattr(native_scenes, "NativeSceneCollection", Scenes)
    monkeypatch.setattr(native_audio, "NativeAudioManager", Audio)
    monkeypatch.setattr(native_outputs, "NativeOutputManager", Outputs)

    studio = studio_module.Studio(config, runtime=runtime)

    def fail_open(_name):
        raise RuntimeError("collection restore failed")

    monkeypatch.setattr(studio, "_open_collection", fail_open)

    with pytest.raises(RuntimeError, match="collection restore failed"):
        studio.start()

    assert events == [
        "runtime.start",
        "audio.shutdown",
        "scenes.shutdown",
        "runtime.shutdown",
    ]
    assert studio.outputs is None
    assert studio.audio is None
    assert studio.scenes is None


def test_shutdown_attempts_all_cleanup_steps_after_failures(monkeypatch, caplog):
    config = type("Config", (), {
        "ui": type("UI", (), {"last_collection": "default"})(),
        "audio": object(),
    })()
    studio = studio_module.Studio(config, runtime=FakeRuntime(config))
    events = []

    class Component:
        def __init__(self, name, fails=False):
            self.name = name
            self.fails = fails

        def cleanup(self):
            events.append(self.name)
            if self.fails:
                raise RuntimeError(self.name)

        shutdown = cleanup

    studio.outputs = type("Outputs", (), {
        "stop_all_blocking": Component("outputs", fails=True).cleanup,
    })()
    studio.scenes = Component("scenes", fails=True)
    studio.audio = Component("audio", fails=True)
    studio.runtime = type("Runtime", (), {
        "shutdown": Component("runtime").cleanup,
    })()
    studio.save_collection = lambda: events.append("save")

    studio.shutdown()

    assert events == ["outputs", "save", "audio", "scenes", "runtime"]


def test_shutdown_is_idempotent(monkeypatch):
    config = type("Config", (), {
        "ui": type("UI", (), {"last_collection": "default"})(),
        "audio": object(),
    })()
    studio = studio_module.Studio(config, runtime=FakeRuntime(config))
    events = []

    class Component:
        def __init__(self, name):
            self.name = name

        def cleanup(self):
            events.append(self.name)

        shutdown = cleanup

    studio.outputs = type("Outputs", (), {
        "stop_all_blocking": Component("outputs").cleanup,
    })()
    studio.scenes = Component("scenes")
    studio.audio = Component("audio")
    studio.runtime = type("Runtime", (), {
        "shutdown": Component("runtime").cleanup,
    })()
    studio.save_collection = lambda: events.append("save")

    studio.shutdown()
    studio.shutdown()

    assert events == ["outputs", "save", "audio", "scenes", "runtime"]
