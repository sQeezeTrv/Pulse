"""Regression tests for safe scene-collection file handling."""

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
