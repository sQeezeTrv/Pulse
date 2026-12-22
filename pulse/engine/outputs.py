"""Запись и трансляция: кодировщики, muxer'ы и RTMP-сервис libobs."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from pulse.config import AppConfig, EncoderConfig
from pulse.engine.states import (
    STATE_ACTIVE, STATE_IDLE, STATE_RECONNECTING, STATE_STARTING, STATE_STOPPING,
)

log = logging.getLogger(__name__)

START_TIMEOUT_SECONDS = 45.0
STOP_TIMEOUT_SECONDS = 15.0

# формат -> идентификатор muxer'а libobs
_RECORD_OUTPUTS = {
    "mkv": "ffmpeg_muxer",
    "mp4": "mp4_output",
    "mov": "mov_output",
    "ts": "ffmpeg_mpegts_muxer",
    "flv": "flv_output",
}

STREAM_PRESETS = {
    "custom": ("Пользовательский сервер", ""),
    "twitch": ("Twitch", "rtmp://live.twitch.tv/app"),
    "youtube": ("YouTube", "rtmp://a.rtmp.youtube.com/live2"),
    "kick": ("Kick", "rtmps://fa723fc1b171.global-contribute.live-video.net/app"),
}

_FILENAME_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# ----------------------------------------------------------------------
# Кодировщики
# ----------------------------------------------------------------------

def _encoder_type(encoder_id: str) -> int:
    """0 — аудио, 1 — видео."""
    from pylibobs._ffi import get_lib

    return int(get_lib().obs_get_encoder_type(encoder_id.encode()))


def list_encoders(video: bool) -> list[tuple[str, str]]:
    """Доступные неустаревшие кодировщики [(id, название)]."""
    from pylibobs import (
        EncoderCaps, enum_encoder_types, get_encoder_caps, get_encoder_display_name,
    )

    result = []
    for encoder_id in enum_encoder_types():
        if (_encoder_type(encoder_id) == 1) != video:
            continue
        caps = get_encoder_caps(encoder_id)
        if caps & (EncoderCaps.DEPRECATED | EncoderCaps.INTERNAL):
            continue
        result.append((encoder_id, get_encoder_display_name(encoder_id) or encoder_id))
    return result


def rate_controls(encoder_id: str) -> list[str]:
    if encoder_id == "obs_x264":
        return ["CBR", "VBR", "CRF"]
    if encoder_id == "auto":
        return ["CBR", "VBR"]
    return ["CBR", "VBR", "CQP"]


def video_encoder_candidates(encoder_id: str) -> list[str]:
    """Return ordered available H.264 choices for automatic mode."""
    if encoder_id != "auto":
        return [encoder_id]

    available = {name for name, _label in list_encoders(video=True)}
    # RTMP services commonly require H.264. Never select an arbitrary video
    # encoder here: the first registered encoder could be HEVC or AV1.
    priority = (
        "obs_nvenc_h264_tex",
        "ffmpeg_nvenc",
        "h264_texture_amf",
        "obs_qsv11_v2",
        "obs_qsv11",
        "ffmpeg_vaapi_tex",
        "obs_x264",
        "ffmpeg_openh264",
    )
    candidates = [candidate for candidate in priority if candidate in available]
    if not candidates:
        raise RuntimeError("libobs не обнаружил доступного H.264-кодировщика для RTMP.")
    return candidates


def resolve_video_encoder(encoder_id: str) -> str:
    """Resolve automatic selection to the preferred available H.264 encoder."""
    return video_encoder_candidates(encoder_id)[0]


def video_encoder_settings(encoder_id: str, cfg: EncoderConfig) -> dict:
    control = cfg.rate_control
    if control not in rate_controls(encoder_id):
        control = "CRF" if encoder_id == "obs_x264" and control == "CQP" else (
            "CQP" if control == "CRF" else "CBR"
        )
    settings: dict = {"rate_control": control, "bitrate": cfg.video_bitrate, "keyint_sec": cfg.keyint_sec}
    if encoder_id == "obs_x264":
        settings["preset"] = cfg.preset or "veryfast"
        settings["crf"] = cfg.quality
        if cfg.extra_options.strip():
            settings["x264opts"] = cfg.extra_options.strip()
    elif control == "CQP":
        settings["cqp"] = cfg.quality
    return settings


# ----------------------------------------------------------------------
# Задания
# ----------------------------------------------------------------------

@dataclass
class OutputStats:
    state: str = STATE_IDLE
    seconds: float = 0.0
    kbps: float = 0.0
    dropped: int = 0
    total_frames: int = 0
    congestion: float = 0.0

    @property
    def dropped_percent(self) -> float:
        if self.total_frames <= 0:
            return 0.0
        return self.dropped * 100.0 / self.total_frames


@dataclass(eq=False)
class _Job:
    kind: str                       # "record" | "stream"
    output: Output
    video_encoder: VideoEncoder
    audio_encoder: AudioEncoder
    service: Service | None = None
    path: str = ""
    state: str = STATE_STARTING
    started_signal: bool = False
    stopped_signal: bool = False
    reconnecting: bool = False
    begun_at: float = field(default_factory=time.monotonic)
    active_since: float = 0.0
    stop_requested_at: float = 0.0
    last_bytes: int = 0
    last_poll: float = 0.0
    kbps: float = 0.0
    error: str = ""


class OutputManager(QObject):
    """Запись и трансляция. Состояния опрашиваются методом tick() из таймера GUI."""

    state_changed = Signal(str, str)      # kind, state
    finished = Signal(str, str, str)      # kind, путь (для записи), сообщение об ошибке ("" — штатно)
    error = Signal(str)

    def __init__(self, config: AppConfig, parent=None):
        super().__init__(parent)
        self.config = config
        self._jobs: dict[str, _Job] = {}

    # ------------------------------------------------------------------

    def is_busy(self) -> bool:
        return bool(self._jobs)

    def state(self, kind: str) -> str:
        job = self._jobs.get(kind)
        return job.state if job else STATE_IDLE

    def stats(self, kind: str) -> OutputStats:
        job = self._jobs.get(kind)
        if job is None:
            return OutputStats()
        now = time.monotonic()
        seconds = now - job.active_since if job.active_since else 0.0
        try:
            return OutputStats(
                state=job.state,
                seconds=seconds,
                kbps=job.kbps,
                dropped=job.output.frames_dropped,
                total_frames=job.output.total_frames,
                congestion=job.output.congestion,
            )
        except Exception:
            return OutputStats(state=job.state, seconds=seconds, kbps=job.kbps)

    # ------------------------------------------------------------------
    # Запись
    # ------------------------------------------------------------------

    def start_recording(self) -> bool:
        from pylibobs import Output

        if "record" in self._jobs:
            return False
        rec = self.config.record
        path = self._record_path(rec.directory, rec.filename, rec.format)
        if path is None:
            self.error.emit("Не удалось создать каталог для записей. Проверьте путь в настройках.")
            return False
        output_id = _RECORD_OUTPUTS.get(rec.format, "ffmpeg_muxer")
        output = venc = aenc = None
        try:
            output = Output.create(output_id, "Pulse: запись", {"path": str(path)})
            venc, aenc = self._make_encoders(rec.encoder, "record")
            output.set_video_encoder(venc)
            output.set_audio_encoder(aenc, 0)
            return self._launch(_Job("record", output, venc, aenc, path=str(path)))
        except Exception as exc:
            self._release_objects(output, venc, aenc)
            self.error.emit(f"Не удалось подготовить запись: {exc}")
            return False

    @staticmethod
    def _record_path(directory: str, template: str, extension: str) -> Path | None:
        try:
            folder = Path(directory).expanduser()
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        stem = _FILENAME_BAD.sub("_", datetime.now().strftime(template)).strip() or "pulse"
        candidate = folder / f"{stem}.{extension}"
        index = 1
        while candidate.exists():
            index += 1
            candidate = folder / f"{stem} ({index}).{extension}"
        return candidate

    # ------------------------------------------------------------------
    # Трансляция
    # ------------------------------------------------------------------

    def start_streaming(self) -> bool:
        from pylibobs import Output, Service

        if "stream" in self._jobs:
            return False
        stream = self.config.stream
        server = stream.server.strip()
        if not server or server == "rtmp://":
            self.error.emit("Укажите сервер трансляции в Настройки → Трансляция.")
            return False
        if not stream.key.strip():
            self.error.emit("Укажите ключ трансляции в Настройки → Трансляция.")
            return False
        service = output = venc = aenc = None
        try:
            service = Service.create("rtmp_custom", "Pulse: сервис", {
                "server": server, "key": stream.key.strip(), "use_auth": False,
            })
            output = Output.create("rtmp_output", "Pulse: трансляция")
            venc, aenc = self._make_encoders(stream.encoder, "stream")
            output.set_video_encoder(venc)
            output.set_audio_encoder(aenc, 0)
            output.set_service(service)
            if stream.reconnect:
                output.set_reconnect_settings(stream.max_retries, stream.retry_delay)
            else:
                output.set_reconnect_settings(0, stream.retry_delay)
            return self._launch(_Job("stream", output, venc, aenc, service=service))
        except Exception as exc:
            self._release_objects(output, venc, aenc, service)
            self.error.emit(f"Не удалось подготовить трансляцию: {exc}")
            return False

    # ------------------------------------------------------------------

    @staticmethod
    def _make_encoders(cfg: EncoderConfig, label: str) -> tuple[VideoEncoder, AudioEncoder]:
        from pylibobs import AudioEncoder, VideoEncoder

        candidates = video_encoder_candidates(cfg.video_encoder)
        venc = None
        encoder_id = ""
        for index, candidate in enumerate(candidates):
            try:
                venc = VideoEncoder.create(
                    candidate, f"Pulse: видео ({label})",
                    video_encoder_settings(candidate, cfg),
                )
                encoder_id = candidate
                break
            except Exception:
                if index + 1 == len(candidates):
                    raise
                log.exception("Кодировщик %s не запустился; пробуем следующий H.264 вариант", candidate)
        if venc is None:
            raise RuntimeError("Не удалось создать видеокодировщик H.264.")
        log.info("Видеокодировщик для %s: %s", label, encoder_id)
        try:
            aenc = AudioEncoder.create(cfg.audio_encoder, f"Pulse: звук ({label})",
                                       {"bitrate": cfg.audio_bitrate}, 0)
        except Exception:
            venc.release()
            raise
        return venc, aenc

    def _launch(self, job: _Job) -> bool:
        output = job.output

        def on_start(_data, _job=job):
            _job.started_signal = True
            _job.reconnecting = False

        def on_stop(_data, _job=job):
            _job.stopped_signal = True

        def on_reconnect(_data, _job=job):
            _job.reconnecting = True

        # Register before start(): libobs may emit a signal immediately.
        self._jobs[job.kind] = job
        try:
            output.connect_signal("start", on_start)
            output.connect_signal("stop", on_stop)
            output.connect_signal("reconnect", on_reconnect)
            output.connect_signal("reconnect_success", on_start)
            self.state_changed.emit(job.kind, STATE_STARTING)
            if not output.start():
                message = output.last_error or "libobs отказался запускать вывод."
                self._jobs.pop(job.kind, None)
                self._dispose(job)
                self.error.emit(message)
                return False
        except Exception as exc:
            self._jobs.pop(job.kind, None)
            self._dispose(job)
            self.error.emit(f"Не удалось запустить вывод: {exc}")
            return False
        return True

    # ------------------------------------------------------------------
    # Остановка и опрос
    # ------------------------------------------------------------------

    def stop(self, kind: str) -> None:
        job = self._jobs.get(kind)
        if job is None or job.state == STATE_STOPPING:
            return
        job.state = STATE_STOPPING
        job.stop_requested_at = time.monotonic()
        try:
            job.output.stop(wait=False)
        except Exception as exc:
            job.error = f"Ошибка при остановке вывода: {exc}"
            log.exception("Output.stop failed for %s", kind)
            try:
                job.output.force_stop()
            except Exception:
                log.exception("Output.force_stop failed for %s", kind)
        self.state_changed.emit(kind, STATE_STOPPING)

    def stop_all_blocking(self, timeout: float = 10.0) -> None:
        """Остановить всё и дождаться завершения (при выходе из приложения)."""
        for kind in list(self._jobs):
            self.stop(kind)
        deadline = time.monotonic() + timeout
        while self._jobs and time.monotonic() < deadline:
            self.tick()
            time.sleep(0.05)
        for kind, job in list(self._jobs.items()):
            try:
                job.output.force_stop()
            except Exception:
                log.debug("force_stop failed", exc_info=True)
            self._finish(job, "Принудительная остановка")

    def tick(self) -> None:
        now = time.monotonic()
        for kind, job in list(self._jobs.items()):
            if job.stopped_signal:
                error = job.error or job.output.last_error or ""
                self._finish(job, error)
                continue
            new_state = job.state
            if job.state != STATE_STOPPING:
                if job.reconnecting:
                    new_state = STATE_RECONNECTING
                elif job.started_signal:
                    new_state = STATE_ACTIVE
            if new_state == STATE_ACTIVE and not job.active_since:
                job.active_since = now
            if new_state != job.state:
                job.state = new_state
                self.state_changed.emit(kind, new_state)
            if job.state == STATE_STOPPING and job.stop_requested_at:
                if now - job.stop_requested_at > STOP_TIMEOUT_SECONDS:
                    try:
                        job.output.force_stop()
                    except Exception:
                        log.exception("force_stop failed after stop timeout for %s", kind)
                    self._finish(job, job.error or "Превышено время ожидания остановки.")
                    continue
            if job.state == STATE_STARTING and now - job.begun_at > START_TIMEOUT_SECONDS:
                try:
                    job.output.force_stop()
                except Exception:
                    log.exception("force_stop failed after start timeout for %s", kind)
                self._finish(job, "Превышено время ожидания запуска.")
                continue
            self._update_bitrate(job, now)

    @staticmethod
    def _update_bitrate(job: _Job, now: float) -> None:
        if now - job.last_poll < 1.0:
            return
        try:
            total = job.output.total_bytes
        except Exception:
            return
        if job.last_poll:
            job.kbps = max(0.0, (total - job.last_bytes) * 8 / 1000 / (now - job.last_poll))
        job.last_bytes = total
        job.last_poll = now

    def _finish(self, job: _Job, error: str) -> None:
        self._jobs.pop(job.kind, None)
        path = job.path
        self._dispose(job)
        self.state_changed.emit(job.kind, STATE_IDLE)
        self.finished.emit(job.kind, path, error)

    @staticmethod
    def _release_objects(*objects) -> None:
        released = set()
        for obj in objects:
            if obj is None or id(obj) in released:
                continue
            released.add(id(obj))
            try:
                obj.release()
            except Exception:
                log.debug("release failed", exc_info=True)

    @classmethod
    def _dispose(cls, job: _Job) -> None:
        cls._release_objects(job.output, job.video_encoder, job.audio_encoder, job.service)
