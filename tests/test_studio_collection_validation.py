"""Regression tests for safe scene-collection file handling."""

from types import SimpleNamespace

import pytest

from pulse.engine.studio import Studio


def test_missing_collection_is_still_treated_as_new(tmp_path):
    assert Studio._read_file(tmp_path / "not-created.json") is None


@pytest.mark.parametrize(
    "contents",
    [
        "{broken json",
        "[]",
        '{"format": 1}',
        '{"sources": null}',
    ],
)
def test_damaged_or_invalid_collection_is_not_treated_as_missing(tmp_path, contents):
    path = tmp_path / "damaged.json"
    path.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError, match="коллекц|Файл"):
        Studio._read_file(path)

@pytest.mark.parametrize(
    "contents",
    [
        '{"sources": [], "scene_order": null}',
        '{"sources": [], "scene_order": [1]}',
        '{"sources": [], "transition": []}',
        '{"sources": [], "current_scene": []}',
        '{"sources": [], "audio_channels": []}',
    ],
)
def test_invalid_collection_metadata_is_rejected(tmp_path, contents):
    path = tmp_path / "invalid-metadata.json"
    path.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError, match="Файл"):
        Studio._read_file(path)

def test_failed_collection_switch_restores_previous_scene_and_audio_state(monkeypatch, tmp_path):
    from pulse.config import AppConfig

    config = AppConfig()
    config.ui.last_collection = "old"
    studio = Studio(config, runtime=SimpleNamespace())
    target = tmp_path / "target.json"
    target.write_text('{"sources": [], "current_scene": "target"}', encoding="utf-8")
    monkeypatch.setattr(
        Studio, "collection_path", staticmethod(lambda name: tmp_path / f"{name}.json")
    )

    class FakeScenes:
        current_scene = "old"

        def __init__(self):
            self.restore_calls = []

        def serialize(self):
            return {
                "sources": [], "scene_order": [], "current_scene": "old",
                "transition": {"id": "fade", "duration": 300},
            }

        def restore(self, data):
            marker = data.get("current_scene")
            self.restore_calls.append(marker)
            if marker == "target":
                raise RuntimeError("target restore failed")
            self.current_scene = marker
            return []

        def clear(self):
            self.current_scene = None

        def create_scene(self, name):
            self.current_scene = name

    class FakeAudio:
        def __init__(self):
            self.calls = []

        def clear_globals(self):
            self.calls.append("clear")

        def claim(self, leftovers, channels):
            self.calls.append(("claim", dict(channels)))

        def ensure_defaults(self):
            self.calls.append("defaults")

        @staticmethod
        def channel_map():
            return {}

    studio.scenes = FakeScenes()
    studio.audio = FakeAudio()
    studio.collection_name = "old"

    with pytest.raises(RuntimeError, match="target restore failed"):
        studio._open_collection("target")

    assert studio.scenes.restore_calls == ["target", "old"]
    assert studio.scenes.current_scene == "old"
    assert studio.collection_name == "old"
    assert config.ui.last_collection == "old"
    assert studio.audio.calls == [
        "clear", "clear", ("claim", {}), "defaults",
    ]

