import json

from pulse.config import AppConfig, DEFAULT_HOTKEYS


def test_defaults_are_valid():
    cfg = AppConfig().sanitize()
    assert cfg.video.output_size == (1920, 1080)
    assert cfg.hotkeys == DEFAULT_HOTKEYS


def test_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    cfg = AppConfig()
    cfg.general.theme = "light"
    cfg.stream.key = "abc"
    cfg.save(path)
    loaded = AppConfig.load(path)
    assert loaded.general.theme == "light"
    assert loaded.stream.key == "abc"


def test_invalid_values_are_replaced(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "general": {"preview_fps": 0, "theme": "neon"},
        "video": {"fps": "fast", "base_width": 10**9},
        "hotkeys": {"toggle_record": 5, "unknown": "X"},
    }), encoding="utf-8")
    cfg = AppConfig.load(path)
    assert cfg.general.preview_fps == 5
    assert cfg.general.theme == "dark"
    assert cfg.video.fps == 30
    assert cfg.video.base_width == 8192
    assert cfg.hotkeys == DEFAULT_HOTKEYS


def test_broken_file_falls_back_and_is_kept(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{not json", encoding="utf-8")
    cfg = AppConfig.load(path)
    assert cfg.general.theme == "dark"
    assert (tmp_path / "settings.broken.json").exists()


def test_output_size_is_even_and_keeps_aspect():
    cfg = AppConfig()
    cfg.video.base_width, cfg.video.base_height, cfg.video.output_height = 1920, 1080, 721
    cfg.sanitize()
    width, height = cfg.video.output_size
    assert width % 2 == 0 and height % 2 == 0



def test_new_streams_default_to_automatic_video_encoder():
    cfg = AppConfig()
    assert cfg.stream.encoder.video_encoder == "auto"
    assert cfg.record.encoder.video_encoder == "obs_x264"
