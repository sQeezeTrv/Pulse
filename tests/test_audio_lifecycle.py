"""Regression tests for partially initialized audio mixer resources."""

from types import SimpleNamespace

import pytest

pytest.importorskip("pylibobs")
pytest.importorskip("PySide6")

from PySide6.QtCore import QObject, Signal

import pulse.engine.audio as audio


class DummyScenes(QObject):
    scene_switched = Signal(str)
    items_changed = Signal()


class DummySource:
    uuid = "source-uuid"
    name = "Test source"


class FakeTool:
    def __init__(self, fail_attach=False):
        self.fail_attach = fail_attach
        self.release_count = 0

    def attach(self, _source):
        if self.fail_attach:
            raise RuntimeError("simulated attach failure")

    def add_callback(self, _callback):
        pass

    def release(self):
        self.release_count += 1


def make_manager():
    return audio.AudioManager(
        DummyScenes(),
        SimpleNamespace(
            peak_type="sample", desktop_audio=True, desktop_device="default",
            mic_audio=True, mic_device="default", monitoring_device_name="",
            monitoring_device_id="default",
        ),
    )


def test_meter_is_released_when_attach_fails(monkeypatch):
    manager = make_manager()
    meter = FakeTool(fail_attach=True)
    monkeypatch.setattr(
        audio.VolumeMeter, "create", classmethod(lambda cls, _peak: meter)
    )

    manager._create_entry(DummySource(), is_global=False, copy_ref=False)

    assert meter.release_count == 1
    entry = manager._entries["source-uuid"]
    assert entry.meter is None
    assert entry.fader is None


def test_meter_and_fader_are_released_when_fader_attach_fails(monkeypatch):
    manager = make_manager()
    meter = FakeTool()
    fader = FakeTool(fail_attach=True)
    monkeypatch.setattr(
        audio.VolumeMeter, "create", classmethod(lambda cls, _peak: meter)
    )
    monkeypatch.setattr(
        audio.Fader, "create", classmethod(lambda cls, _type: fader)
    )

    manager._create_entry(DummySource(), is_global=False, copy_ref=False)

    assert meter.release_count == 1
    assert fader.release_count == 1
    entry = manager._entries["source-uuid"]
    assert entry.meter is None
    assert entry.fader is None


class FakeConfig:
    def __init__(self, desktop_device="default", mic_device="default"):
        self.desktop_audio = True
        self.desktop_device = desktop_device
        self.mic_audio = True
        self.mic_device = mic_device
        self.peak_type = "sample"
        self.monitoring_device_name = ""
        self.monitoring_device_id = "default"


class UpdatableSource(DummySource):
    def __init__(self):
        self.update_calls = []

    def update(self, settings):
        self.update_calls.append(settings)


def test_apply_config_does_not_reopen_unchanged_capture_devices(monkeypatch):
    manager = make_manager()
    desktop, mic = UpdatableSource(), UpdatableSource()
    manager._globals = {audio.CHANNEL_DESKTOP: desktop, audio.CHANNEL_MIC: mic}
    manager.refresh = lambda: None
    monkeypatch.setattr(audio, "audio_monitoring_available", lambda: False)

    manager.apply_config(FakeConfig())

    assert desktop.update_calls == []
    assert mic.update_calls == []


def test_apply_config_updates_only_the_capture_device_that_changed(monkeypatch):
    manager = make_manager()
    desktop, mic = UpdatableSource(), UpdatableSource()
    manager._globals = {audio.CHANNEL_DESKTOP: desktop, audio.CHANNEL_MIC: mic}
    manager.refresh = lambda: None
    monkeypatch.setattr(audio, "audio_monitoring_available", lambda: False)

    manager.apply_config(FakeConfig(desktop_device="new-device"))

    assert desktop.update_calls == [{"device_id": "new-device"}]
    assert mic.update_calls == []


class ClaimSource:
    def __init__(self, name):
        self.name = name
        self._ptr = object()
        self.disposed = False


def test_claim_disposes_sources_with_invalid_channel_keys(monkeypatch):
    manager = make_manager()
    source = ClaimSource("Desktop")
    monkeypatch.setattr(audio, "dispose_source", lambda item: setattr(item, "disposed", True))
    monkeypatch.setattr(audio, "get_lib", lambda: SimpleNamespace(obs_set_output_source=lambda *_: None))

    manager.claim([source], {"not-a-channel": "Desktop"})

    assert manager._globals == {}
    assert source.disposed


def test_claim_releases_previous_source_when_channel_key_aliases(monkeypatch):
    manager = make_manager()
    first, second = ClaimSource("First"), ClaimSource("Second")
    assigned = []
    monkeypatch.setattr(audio, "dispose_source", lambda item: setattr(item, "disposed", True))
    monkeypatch.setattr(audio, "get_lib", lambda: SimpleNamespace(
        obs_set_output_source=lambda channel, ptr: assigned.append((channel, ptr))
    ))

    manager.claim([first, second], {"1": "First", "01": "Second"})

    assert manager._globals == {1: second}
    assert first.disposed
    assert not second.disposed
    assert len(assigned) == 2


def test_ensure_global_releases_source_when_channel_assignment_fails(monkeypatch):
    manager = make_manager()
    source = ClaimSource("Desktop")
    errors = []
    manager.error.connect(errors.append)
    monkeypatch.setattr(audio, "unique_name", lambda name: name)
    monkeypatch.setattr(
        audio.Source,
        "create",
        classmethod(lambda cls, *_args, **_kwargs: source),
    )
    monkeypatch.setattr(
        audio,
        "get_lib",
        lambda: SimpleNamespace(
            obs_set_output_source=lambda *_args: (_ for _ in ()).throw(
                RuntimeError("simulated libobs assignment failure")
            )
        ),
    )
    monkeypatch.setattr(
        audio,
        "dispose_source",
        lambda item: setattr(item, "disposed", True),
    )

    manager._ensure_global(
        audio.CHANNEL_DESKTOP, True, audio.DESKTOP_TYPE, audio.DESKTOP_NAME, "default"
    )

    assert manager._globals == {}
    assert source.disposed
    assert errors and "Не удалось подключить аудиовход" in errors[0]
