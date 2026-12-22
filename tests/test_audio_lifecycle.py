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
    return audio.AudioManager(DummyScenes(), SimpleNamespace(peak_type="sample"))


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
