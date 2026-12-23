"""Opt-in integration test against the system libobs and compiled Pulse C Engine."""

from __future__ import annotations

import os
import time

import pytest


@pytest.mark.skipif(
    os.environ.get("PULSE_RUN_REAL_LIBOBS_TEST") != "1",
    reason="requires system libobs, OBS modules, Xvfb and compiled C Engine",
)
def test_native_runtime_receives_real_libobs_frame():
    from PySide6.QtGui import QImage

    from pulse.config import AppConfig
    from pulse.engine.native_runtime import NativeObsRuntime

    config = AppConfig()
    config.video.base_width = 640
    config.video.base_height = 360
    config.video.output_height = 360
    config.video.fps = 30
    config.general.preview_fps = 15
    config.sanitize()

    runtime = NativeObsRuntime(config)
    try:
        runtime.start()
        assert runtime.started
        assert runtime.native is not None
        assert runtime.module_summary["loaded"] > 0

        deadline = time.monotonic() + 8.0
        frame = None
        while time.monotonic() < deadline:
            frame = runtime.take_frame()
            if frame is not None:
                break
            time.sleep(0.02)

        assert frame is not None, "NativeObsRuntime did not receive a real libobs frame"
        assert (frame.width, frame.height) == (640, 360)
        assert frame.stride >= frame.width * 4
        assert len(frame.data) >= frame.stride * frame.height

        # Match the format and lifetime handoff used by PreviewWidget.set_frame.
        image = QImage(
            frame.data, frame.width, frame.height, frame.stride,
            QImage.Format.Format_RGB32,
        )
        assert not image.isNull()
        assert image.width() == 640
        assert image.height() == 360
        assert image.copy().size() == image.size()
    finally:
        runtime.shutdown()
    assert not runtime.started
    assert runtime.native is None

@pytest.mark.skipif(
    os.environ.get("PULSE_RUN_REAL_LIBOBS_TEST") != "1",
    reason="requires system libobs, OBS modules, Xvfb and compiled C Engine",
)
def test_native_studio_builds_scene_collection_on_real_libobs(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from pulse.config import AppConfig
    from pulse.engine.studio import Studio

    monkeypatch.setenv("PULSE_ENGINE_BACKEND", "native")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    app = QApplication.instance() or QApplication([])
    config = AppConfig()
    config.video.base_width = 640
    config.video.base_height = 360
    config.video.output_height = 360
    config.video.fps = 30
    config.general.preview_fps = 15
    config.sanitize()

    studio = Studio(config)
    try:
        studio.start()
        assert studio.runtime.started
        assert studio.scenes is not None
        assert studio.scenes.current_scene is not None
        assert studio.scenes.scene_names()
        duplicate_scene = studio.scenes.create_scene("Сцена")
        assert duplicate_scene == "Сцена 2"
        assert studio.scenes.rename_scene(duplicate_scene, "Сцена 3")
        nested_ref = studio.scenes.add_scene_as_source("Сцена 3")
        assert nested_ref is not None
        assert nested_ref.is_scene
        assert nested_ref.source.name == "Сцена 3"
        studio.scenes.remove_item(nested_ref)
        assert studio.scenes.remove_scene("Сцена 3")

        input_types = studio.runtime.native.input_types()
        source_type = next(
            (
                item["id"] for item in input_types
                if item["unversioned_id"] in {"color_source", "image_source"}
                or item["id"] in {"color_source", "image_source"}
            ),
            None,
        )
        assert source_type is not None, "OBS test modules expose no simple video input"
        source_settings = studio.runtime.native.source_defaults(source_type)
        source_ref = studio.scenes.add_source(
            source_type, "Pulse Integration Source", source_settings
        )
        assert source_ref is not None
        assert source_ref.source.name == "Pulse Integration Source"
        assert source_ref.source.id == source_type
        assert any(item.id == source_ref.id for item in studio.scenes.items())
        studio.scenes.remove_item(source_ref)

        assert studio.audio is not None
        assert studio.outputs is not None

        deadline = time.monotonic() + 8.0
        frame = None
        while time.monotonic() < deadline:
            app.processEvents()
            frame = studio.runtime.take_frame()
            if frame is not None:
                break
            time.sleep(0.02)
        assert frame is not None, "Studio started but Qt handoff received no libobs frame"
    finally:
        studio.shutdown()

    assert not studio.runtime.started
    assert studio.runtime.native is None

@pytest.mark.skipif(
    os.environ.get("PULSE_RUN_REAL_LIBOBS_TEST") != "1",
    reason="requires system libobs, OBS modules, Xvfb and compiled C Engine",
)
def test_native_encoder_and_output_handles_use_real_libobs(tmp_path):
    from pulse.config import AppConfig
    from pulse.engine.native_runtime import NativeObsRuntime

    config = AppConfig()
    config.video.base_width = 640
    config.video.base_height = 360
    config.video.output_height = 360
    config.video.fps = 30
    config.sanitize()

    runtime = NativeObsRuntime(config)
    output = video = audio = service = stream_output = None
    recording_path = tmp_path / "encoder-lifecycle.mkv"
    try:
        runtime.start()
        engine = runtime.native
        assert engine is not None

        encoder_types = {item["id"] for item in engine.catalog("encoder")}
        video_type = next(
            (item for item in ("obs_x264", "ffmpeg_openh264") if item in encoder_types),
            None,
        )
        audio_type = next(
            (item for item in ("ffmpeg_aac", "CoreAudio_AAC") if item in encoder_types),
            None,
        )
        assert video_type is not None, "No supported H.264 encoder was loaded"
        assert audio_type is not None, "No supported AAC encoder was loaded"

        video = engine.create_encoder(
            "video", video_type, "Pulse integration video", {},
        )
        audio = engine.create_encoder(
            "audio", audio_type, "Pulse integration audio", {"bitrate": 160}, mixer_index=0,
        )
        output = engine.create_output(
            "ffmpeg_muxer", "Pulse integration recording",
            {"path": str(recording_path)},
        )
        output.set_video_encoder(video)
        output.set_audio_encoder(audio, 0)

        # Exercise the real recording path, including encoder initialization,
        # audio/video delivery, muxing, stop and final file closure.
        assert output.start(), output.last_error
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not output.active:
            time.sleep(0.05)
        assert output.active, output.last_error or "Recording output did not become active"
        time.sleep(1.5)
        output.stop()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and output.active:
            time.sleep(0.05)
        assert not output.active, "Recording output did not stop"
        assert recording_path.is_file()
        assert recording_path.stat().st_size > 0

        # Verify the RTMP service/output wiring without contacting an external
        # streaming endpoint or transmitting any data.
        service = engine.create_service(
            "rtmp_custom", "Pulse integration RTMP service",
            {"server": "rtmp://127.0.0.1/live", "key": "integration-test", "use_auth": False},
        )
        stream_output = engine.create_output("rtmp_output", "Pulse integration stream")
        stream_output.set_video_encoder(video)
        stream_output.set_audio_encoder(audio, 0)
        stream_output.set_service(service)
        stream_output.set_reconnect(2, 1)
    finally:
        if stream_output is not None:
            stream_output.release()
        if service is not None:
            service.release()
        if output is not None:
            output.release()
        if audio is not None:
            audio.release()
        if video is not None:
            video.release()
        runtime.shutdown()
