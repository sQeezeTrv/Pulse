"""Output manager backed by native C Engine output/encoder/service handles."""

from __future__ import annotations

import logging
import time

from pulse.engine.outputs import (
    OutputManagerBase, _Job, _RECORD_OUTPUTS,
    START_TIMEOUT_SECONDS, STOP_TIMEOUT_SECONDS, video_encoder_settings,
)
from pulse.engine.states import STATE_ACTIVE, STATE_RECONNECTING, STATE_STARTING, STATE_STOPPING
from pulse.native_engine import NativeEngine

log = logging.getLogger(__name__)


class NativeOutputManager(OutputManagerBase):
    def __init__(self, config, engine: NativeEngine, parent=None):
        super().__init__(config, parent)
        self.engine = engine

    def _video_encoder_candidates(self, encoder_id: str) -> list[str]:
        if encoder_id != "auto":
            return [encoder_id]

        available = {
            item["id"] for item in self.engine.catalog("encoder")
            if int(item["flags"]) == 1
            and (self.engine.encoder_caps(item["id"]) & self.engine.ENCODER_CAP_HIDDEN) == 0
        }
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
            raise RuntimeError(
                "libobs не обнаружил доступного H.264-кодировщика для RTMP."
            )
        return candidates

    def _make_encoders(self, cfg, label: str):
        candidates = self._video_encoder_candidates(cfg.video_encoder)
        venc = None
        encoder_id = ""
        for index, candidate in enumerate(candidates):
            try:
                venc = self.engine.create_encoder(
                    "video", candidate, f"Pulse: видео ({label})",
                    video_encoder_settings(candidate, cfg),
                )
                encoder_id = candidate
                break
            except Exception:
                if index + 1 == len(candidates):
                    raise
                log.exception("Нативный кодировщик %s не создался; пробуем следующий", candidate)
        if venc is None:
            raise RuntimeError("Не удалось создать видеокодировщик H.264.")
        log.info("Нативный видеокодировщик для %s: %s", label, encoder_id)
        try:
            aenc = self.engine.create_encoder(
                "audio", cfg.audio_encoder, f"Pulse: звук ({label})",
                {"bitrate": cfg.audio_bitrate}, mixer_index=0,
            )
        except Exception:
            venc.release()
            raise
        return venc, aenc

    def start_recording(self) -> bool:
        if "record" in self._jobs:
            return False
        rec = self.config.record
        path = self._record_path(rec.directory, rec.filename, rec.format)
        if path is None:
            self.error.emit("Не удалось создать каталог для записей. Проверьте путь в настройках.")
            return False
        output = video = audio = None
        try:
            output_id = _RECORD_OUTPUTS.get(rec.format, "ffmpeg_muxer")
            output = self.engine.create_output(
                output_id, "Pulse: запись", {"path": str(path)}
            )
            video, audio = self._make_encoders(rec.encoder, "record")
            output.set_video_encoder(video)
            output.set_audio_encoder(audio, 0)
            return self._launch(_Job("record", output, video, audio, path=str(path)))
        except Exception as exc:
            self._release_objects(output, video, audio)
            self.error.emit(f"Не удалось подготовить запись: {exc}")
            return False

    def start_streaming(self) -> bool:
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
        service = output = video = audio = None
        try:
            service = self.engine.create_service(
                "rtmp_custom", "Pulse: сервис",
                {"server": server, "key": stream.key.strip(), "use_auth": False},
            )
            output = self.engine.create_output("rtmp_output", "Pulse: трансляция")
            video, audio = self._make_encoders(stream.encoder, "stream")
            output.set_video_encoder(video)
            output.set_audio_encoder(audio, 0)
            output.set_service(service)
            output.set_reconnect(
                stream.max_retries if stream.reconnect else 0,
                stream.retry_delay,
            )
            return self._launch(_Job("stream", output, video, audio, service=service))
        except Exception as exc:
            self._release_objects(output, video, audio, service)
            self.error.emit(f"Не удалось подготовить трансляцию: {exc}")
            return False

    def _launch(self, job: _Job) -> bool:
        self._jobs[job.kind] = job
        self.state_changed.emit(job.kind, STATE_STARTING)
        try:
            job.output.start()
        except Exception as exc:
            self._jobs.pop(job.kind, None)
            self._dispose(job)
            self.error.emit(f"Не удалось запустить вывод: {exc}")
            return False
        return True

    def tick(self) -> None:
        now = time.monotonic()
        for kind, job in list(self._jobs.items()):
            try:
                stats = job.output.stats()
            except Exception as exc:
                self._finish(job, f"Не удалось получить состояние вывода: {exc}")
                continue

            active = bool(stats["active"])
            reconnecting = bool(stats["reconnecting"])
            last_error = str(stats["last_error"])

            if job.state == STATE_STOPPING:
                if not active:
                    self._finish(job, job.error or last_error)
                    continue
                if job.stop_requested_at and now - job.stop_requested_at > STOP_TIMEOUT_SECONDS:
                    try:
                        job.output.force_stop()
                    except Exception:
                        log.exception("Native output force_stop failed for %s", kind)
                    self._finish(job, job.error or "Превышено время ожидания остановки.")
                    continue
            elif active or reconnecting:
                if not job.active_since:
                    job.active_since = now
                new_state = STATE_RECONNECTING if reconnecting else STATE_ACTIVE
                if new_state != job.state:
                    job.state = new_state
                    self.state_changed.emit(kind, new_state)
            elif job.state in {STATE_ACTIVE, STATE_RECONNECTING}:
                self._finish(job, job.error or last_error)
                continue
            elif last_error:
                self._finish(job, last_error)
                continue
            elif now - job.begun_at > START_TIMEOUT_SECONDS:
                try:
                    job.output.force_stop()
                except Exception:
                    log.exception("Native output force_stop after start timeout failed")
                self._finish(job, last_error or "Превышено время ожидания запуска.")
                continue

            self._update_bitrate(job, now)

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
            log.exception("Native output stop failed for %s", kind)
            try:
                job.output.force_stop()
            except Exception:
                log.exception("Native output force_stop failed for %s", kind)
        self.state_changed.emit(kind, STATE_STOPPING)
