"""Regression tests for source cleanup when adding an item to a scene fails."""

import pytest

pytest.importorskip("pylibobs")

import pulse.engine.scenes as scenes_module


class FakeSource:
    def __init__(self, uuid="source-1", name="Test"):
        self.uuid = uuid
        self.name = name
        self.released = False

    def release(self):
        self.released = True


class FakeScene:
    def items(self):
        return []


def make_collection():
    collection = scenes_module.SceneCollection.__new__(scenes_module.SceneCollection)
    collection._scenes = {"Scene": FakeScene()}
    collection._sources = {}
    collection._current = "Scene"
    collection._selected = None
    collection._pending_fit = {}
    return collection


def test_add_source_releases_source_when_attach_fails(monkeypatch):
    collection = make_collection()
    source = FakeSource()
    monkeypatch.setattr(scenes_module, "unique_name", lambda name, extra: name)
    monkeypatch.setattr(
        scenes_module.Source,
        "create",
        lambda *args, **kwargs: source,
    )
    monkeypatch.setattr(collection, "_attach", lambda scene, source: None)

    assert collection.add_source("test_source", "Test") is None
    assert source.released
    assert collection._sources == {}


def test_duplicate_item_releases_clone_when_attach_fails(monkeypatch):
    collection = make_collection()
    clone = FakeSource("clone-1")
    original_source = FakeSource("original-1", "Original")

    class FakeItem:
        def get_transform(self):
            return object()

    class FakeRef:
        source = original_source
        is_scene = False
        item = FakeItem()

    monkeypatch.setattr(scenes_module, "unique_name", lambda name, extra: name)
    monkeypatch.setattr(scenes_module, "save_source", lambda source: {"name": "Original", "uuid": "old"})
    monkeypatch.setattr(scenes_module, "load_source", lambda data: clone)
    monkeypatch.setattr(collection, "_attach", lambda scene, source: None)

    assert collection.duplicate_item(FakeRef()) is None
    assert clone.released
    assert collection._sources == {}


def test_load_sources_releases_references_when_obs_load_fails(monkeypatch):
    source = FakeSource()
    array = type("Array", (), {
        "_ptr": object(),
        "released": False,
        "release": lambda self: setattr(self, "released", True),
    })()

    class FakeFFI:
        NULL = None

        @staticmethod
        def callback(_signature):
            return lambda callback: callback

        @staticmethod
        def string(value):
            return value

    class FakeLib:
        @staticmethod
        def obs_source_get_type(_source):
            return 0

        @staticmethod
        def obs_source_get_id(_source):
            return b"input"

        @staticmethod
        def obs_source_get_ref(_source):
            return object()

        @staticmethod
        def obs_load_sources(_array, callback, _param):
            callback(None, object())
            raise RuntimeError("simulated load failure")

    monkeypatch.setattr(scenes_module, "ffi", FakeFFI)
    monkeypatch.setattr(scenes_module, "get_lib", lambda: FakeLib())
    monkeypatch.setattr(
        scenes_module.OBSDataArray,
        "from_json",
        lambda _data: array,
    )
    monkeypatch.setattr(
        scenes_module,
        "Source",
        lambda _ptr, owned=False: source,
    )

    with pytest.raises(RuntimeError, match="simulated load failure"):
        scenes_module._load_sources([])

    assert source.released
    assert array.released


def test_switch_scene_falls_back_when_transition_creation_fails(monkeypatch):
    class FakeSignal:
        def emit(self, *_args):
            pass

    class FakeOutputSource:
        _ptr = object()

    class FakeSceneWithSource:
        def as_source(self):
            return FakeOutputSource()

    collection = scenes_module.SceneCollection.__new__(scenes_module.SceneCollection)
    collection._scenes = {"Next": FakeSceneWithSource()}
    collection._current = "Previous"
    collection._selected = 42
    collection._transition = None
    collection._transition_ms = 300
    collection._ensure_transition = lambda: None
    collection.scene_switched = FakeSignal()
    collection.items_changed = FakeSignal()
    collection.selection_changed = FakeSignal()
    collection.changed = FakeSignal()
    assigned = []
    monkeypatch.setattr(
        scenes_module,
        "get_lib",
        lambda: type("Lib", (), {
            "obs_set_output_source": staticmethod(lambda channel, ptr: assigned.append((channel, ptr)))
        })(),
    )

    assert collection.switch_scene("Next")
    assert collection.current_scene == "Next"
    assert collection.selected_id is None
    assert len(assigned) == 1
    assert assigned[0][0] == 0
