"""Regression tests for transactional Studio startup cleanup."""

from types import SimpleNamespace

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
    config = SimpleNamespace(
        ui=SimpleNamespace(last_collection="default"),
        audio=object(),
    )
    runtime = FakeRuntime(config)
    events = runtime.events

    class Scenes(FakeScenes):
        def __init__(self, canvas_size, parent):
            super().__init__(parent, events)

    class Audio(FakeAudio):
        def __init__(self, scenes, audio_config, parent):
            super().__init__(parent, events)

    class Outputs(FakeOutputs):
        def __init__(self, config, parent):
            super().__init__(parent, events)

    monkeypatch.setattr(studio_module, "ObsRuntime", lambda _config: runtime)
    monkeypatch.setattr(studio_module, "SceneCollection", Scenes)
    monkeypatch.setattr(studio_module, "AudioManager", Audio)
    monkeypatch.setattr(studio_module, "OutputManager", Outputs)

    studio = studio_module.Studio(config)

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
