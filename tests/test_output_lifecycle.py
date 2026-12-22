"""Unit tests for OutputManager's signal and resource lifecycle."""

import time

import pytest

pytest.importorskip("pylibobs")
pytest.importorskip("PySide6")

from pulse.engine.outputs import (
    OutputManager, _Job, STATE_IDLE, STATE_STOPPING, STOP_TIMEOUT_SECONDS,
)


class FakeResource:
    def __init__(self):
        self.release_count = 0

    def release(self):
        self.release_count += 1


class FakeOutput(FakeResource):
    def __init__(self, start_result=True, emit_stop_during_start=False):
        super().__init__()
        self.callbacks = {}
        self.start_result = start_result
        self.emit_stop_during_start = emit_stop_during_start
        self.last_error = ""
        self.force_stop_count = 0
        self.stop_error = None

    def connect_signal(self, name, callback):
        self.callbacks[name] = callback

    def force_stop(self):
        self.force_stop_count += 1

    def stop(self, wait=False):
        if self.stop_error is not None:
            raise self.stop_error

    def start(self):
        callback = self.callbacks.get("start")
        if callback:
            callback(None)
        if self.emit_stop_during_start:
            callback = self.callbacks.get("stop")
            if callback:
                callback(None)
        return self.start_result


def make_job(output):
    return _Job(
        kind="stream",
        output=output,
        video_encoder=FakeResource(),
        audio_encoder=FakeResource(),
    )


def test_launch_registers_job_before_synchronous_stop_signal():
    manager = OutputManager(None)
    output = FakeOutput(emit_stop_during_start=True)
    job = make_job(output)

    assert manager._launch(job) is True
    assert manager._jobs["stream"] is job
    assert job.started_signal is True
    assert job.stopped_signal is True

    manager.tick()

    assert manager.state("stream") == STATE_IDLE
    assert output.release_count == 1
    assert job.video_encoder.release_count == 1
    assert job.audio_encoder.release_count == 1


def test_failed_start_removes_job_and_releases_resources():
    manager = OutputManager(None)
    output = FakeOutput(start_result=False)
    job = make_job(output)

    assert manager._launch(job) is False
    assert "stream" not in manager._jobs
    assert output.release_count == 1
    assert job.video_encoder.release_count == 1
    assert job.audio_encoder.release_count == 1


def test_release_objects_does_not_release_same_object_twice():
    resource = FakeResource()

    OutputManager._release_objects(resource, resource, None)

    assert resource.release_count == 1


def test_stop_timeout_force_stops_and_finishes_job():
    manager = OutputManager(None)
    output = FakeOutput()
    job = make_job(output)
    job.state = STATE_STOPPING
    job.stop_requested_at = time.monotonic() - STOP_TIMEOUT_SECONDS - 1
    manager._jobs["stream"] = job

    manager.tick()

    assert manager.state("stream") == STATE_IDLE
    assert output.force_stop_count == 1
    assert output.release_count == 1
    assert job.video_encoder.release_count == 1
    assert job.audio_encoder.release_count == 1


def test_stop_exception_falls_back_to_force_stop():
    manager = OutputManager(None)
    output = FakeOutput()
    output.stop_error = RuntimeError("simulated stop failure")
    job = make_job(output)
    manager._jobs["stream"] = job

    manager.stop("stream")

    assert manager.state("stream") == STATE_STOPPING
    assert "simulated stop failure" in job.error
    assert output.force_stop_count == 1
    assert job.stop_requested_at > 0


def test_dropped_percent_is_calculated_from_output_frames():
    from pulse.engine.outputs import OutputStats

    assert OutputStats(dropped=5, total_frames=100).dropped_percent == 5.0
    assert OutputStats(dropped=0, total_frames=0).dropped_percent == 0.0



def test_auto_encoder_prefers_texture_nvenc(monkeypatch):
    import pulse.engine.outputs as outputs

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [
        ("obs_x264", "x264"),
        ("obs_nvenc_h264_tex", "NVIDIA NVENC"),
    ])

    assert outputs.resolve_video_encoder("auto") == "obs_nvenc_h264_tex"


def test_auto_encoder_falls_back_to_x264(monkeypatch):
    import pulse.engine.outputs as outputs

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [
        ("obs_x264", "x264"),
    ])

    assert outputs.resolve_video_encoder("auto") == "obs_x264"


def test_explicit_encoder_selection_is_preserved(monkeypatch):
    import pulse.engine.outputs as outputs

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [])

    assert outputs.resolve_video_encoder("obs_x264") == "obs_x264"


def test_auto_encoder_fails_clearly_when_no_video_encoder_exists(monkeypatch):
    import pulse.engine.outputs as outputs

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [])

    with pytest.raises(RuntimeError, match="не обнаружил доступного H.264-кодировщика"):
        outputs.resolve_video_encoder("auto")



def test_auto_encoder_falls_back_when_nvenc_initialization_fails(monkeypatch):
    import pulse.engine.outputs as outputs
    from pulse.config import EncoderConfig

    attempts = []

    class FakeVideoEncoder(FakeResource):
        @staticmethod
        def create(encoder_id, _name, _settings):
            attempts.append(encoder_id)
            if encoder_id == "obs_nvenc_h264_tex":
                raise RuntimeError("NVENC initialization failed")
            return FakeVideoEncoder()

    class FakeAudioEncoder(FakeResource):
        @staticmethod
        def create(_encoder_id, _name, _settings, _track):
            return FakeAudioEncoder()

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [
        ("obs_nvenc_h264_tex", "NVIDIA NVENC"),
        ("obs_x264", "x264"),
    ])
    monkeypatch.setattr(outputs, "VideoEncoder", FakeVideoEncoder)
    monkeypatch.setattr(outputs, "AudioEncoder", FakeAudioEncoder)

    video, audio = outputs.OutputManager._make_encoders(EncoderConfig(video_encoder="auto"), "test")

    assert attempts == ["obs_nvenc_h264_tex", "obs_x264"]
    assert isinstance(video, FakeVideoEncoder)
    assert isinstance(audio, FakeAudioEncoder)



def test_auto_encoder_does_not_choose_hevc_or_av1(monkeypatch):
    import pulse.engine.outputs as outputs

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [
        ("obs_nvenc_av1_tex", "NVIDIA AV1"),
        ("obs_nvenc_hevc_tex", "NVIDIA HEVC"),
    ])

    with pytest.raises(RuntimeError, match="H.264-кодировщика"):
        outputs.resolve_video_encoder("auto")



def test_auto_encoder_tries_second_hardware_encoder_before_x264(monkeypatch):
    import pulse.engine.outputs as outputs
    from pulse.config import EncoderConfig

    attempts = []

    class FakeVideoEncoder(FakeResource):
        @staticmethod
        def create(encoder_id, _name, _settings):
            attempts.append(encoder_id)
            if encoder_id == "obs_nvenc_h264_tex":
                raise RuntimeError("texture NVENC initialization failed")
            return FakeVideoEncoder()

    class FakeAudioEncoder(FakeResource):
        @staticmethod
        def create(_encoder_id, _name, _settings, _track):
            return FakeAudioEncoder()

    monkeypatch.setattr(outputs, "list_encoders", lambda video: [
        ("obs_nvenc_h264_tex", "NVIDIA texture NVENC"),
        ("ffmpeg_nvenc", "NVIDIA FFmpeg NVENC"),
        ("obs_x264", "x264"),
    ])
    monkeypatch.setattr(outputs, "VideoEncoder", FakeVideoEncoder)
    monkeypatch.setattr(outputs, "AudioEncoder", FakeAudioEncoder)

    video, _audio = outputs.OutputManager._make_encoders(EncoderConfig(video_encoder="auto"), "test")

    assert attempts == ["obs_nvenc_h264_tex", "ffmpeg_nvenc"]
    assert isinstance(video, FakeVideoEncoder)
