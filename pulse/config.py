"""Настройки приложения: типизированные dataclass'ы, валидация и атомарная запись JSON."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import typing
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path

from pulse import paths

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

DEFAULT_HOTKEYS = {
    "toggle_record": "Ctrl+Shift+R",
    "toggle_stream": "Ctrl+Shift+S",
    "screenshot": "Ctrl+Shift+P",
    "fullscreen": "F11",
    "studio_cut": "Ctrl+T",
}


def _clamp(value, low, high):
    return max(low, min(high, value))


@dataclass
class GeneralConfig:
    theme: str = "dark"
    preview_fps: int = 30
    smooth_preview: bool = True
    show_overlay: bool = True
    show_stats: bool = True
    snapping: bool = True
    confirm_remove: bool = True
    show_safe_area: bool = False

    def sanitize(self) -> None:
        if self.theme not in ("dark", "light"):
            self.theme = "dark"
        self.preview_fps = _clamp(self.preview_fps, 5, 120)


@dataclass
class VideoConfig:
    base_width: int = 1920
    base_height: int = 1080
    output_height: int = 1080
    fps: int = 30
    scale_type: str = "bicubic"

    SCALE_TYPES = ("bicubic", "bilinear", "lanczos", "area")

    def sanitize(self) -> None:
        self.base_width = _clamp(self.base_width, 160, 8192)
        self.base_height = _clamp(self.base_height, 90, 8192)
        self.output_height = _clamp(self.output_height, 90, self.base_height)
        self.fps = _clamp(self.fps, 5, 240)
        if self.scale_type not in self.SCALE_TYPES:
            self.scale_type = "bicubic"

    @property
    def output_size(self) -> tuple[int, int]:
        width = round(self.base_width * self.output_height / self.base_height)
        return max(2, width // 2 * 2), max(2, self.output_height // 2 * 2)


@dataclass
class AudioConfig:
    sample_rate: int = 48000
    stereo: bool = True
    desktop_audio: bool = True
    desktop_device: str = "default"
    mic_audio: bool = True
    mic_device: str = "default"
    monitoring_device_name: str = ""
    monitoring_device_id: str = "default"
    peak_type: str = "sample"
    meter_decay: float = 20.0

    def sanitize(self) -> None:
        if self.sample_rate not in (44100, 48000):
            self.sample_rate = 48000
        if self.peak_type not in ("sample", "true"):
            self.peak_type = "sample"
        self.meter_decay = _clamp(float(self.meter_decay), 5.0, 100.0)


@dataclass
class EncoderConfig:
    video_encoder: str = "obs_x264"
    rate_control: str = "CBR"
    video_bitrate: int = 6000
    quality: int = 23
    keyint_sec: int = 2
    preset: str = "veryfast"
    extra_options: str = ""
    audio_encoder: str = "ffmpeg_aac"
    audio_bitrate: int = 160

    def sanitize(self) -> None:
        if self.rate_control not in ("CBR", "VBR", "CQP", "CRF"):
            self.rate_control = "CBR"
        self.video_bitrate = _clamp(self.video_bitrate, 100, 200000)
        self.quality = _clamp(self.quality, 0, 51)
        self.keyint_sec = _clamp(self.keyint_sec, 0, 20)
        self.audio_bitrate = _clamp(self.audio_bitrate, 32, 512)


@dataclass
class RecordConfig:
    directory: str = ""
    format: str = "mkv"
    filename: str = "%Y-%m-%d %H-%M-%S"
    encoder: EncoderConfig = field(default_factory=lambda: EncoderConfig(video_bitrate=15000, rate_control="CRF"))

    FORMATS = ("mkv", "mp4", "mov", "ts", "flv")

    def sanitize(self) -> None:
        if self.format not in self.FORMATS:
            self.format = "mkv"
        if not self.filename.strip():
            self.filename = "%Y-%m-%d %H-%M-%S"
        if not self.directory:
            self.directory = str(paths.default_videos_dir())
        self.encoder.sanitize()


@dataclass
class StreamConfig:
    preset: str = "custom"
    server: str = "rtmp://"
    key: str = ""
    reconnect: bool = True
    retry_delay: int = 10
    max_retries: int = 20
    # New installations prefer automatic encoder selection: use the GPU
    # encoder when available, otherwise fall back to x264.
    encoder: EncoderConfig = field(default_factory=lambda: EncoderConfig(video_encoder="auto"))

    def sanitize(self) -> None:
        self.retry_delay = _clamp(self.retry_delay, 1, 600)
        self.max_retries = _clamp(self.max_retries, 0, 1000)
        self.encoder.sanitize()


@dataclass
class UiState:
    geometry: str = ""
    window_state: str = ""
    last_collection: str = "default"


@dataclass
class AppConfig:
    version: int = SCHEMA_VERSION
    general: GeneralConfig = field(default_factory=GeneralConfig)
    video: VideoConfig = field(default_factory=VideoConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    record: RecordConfig = field(default_factory=RecordConfig)
    stream: StreamConfig = field(default_factory=StreamConfig)
    hotkeys: dict = field(default_factory=lambda: dict(DEFAULT_HOTKEYS))
    ui: UiState = field(default_factory=UiState)

    # ------------------------------------------------------------------

    def sanitize(self) -> "AppConfig":
        self.general.sanitize()
        self.video.sanitize()
        self.audio.sanitize()
        self.record.sanitize()
        self.stream.sanitize()
        merged = dict(DEFAULT_HOTKEYS)
        merged.update({k: v for k, v in self.hotkeys.items() if k in DEFAULT_HOTKEYS and isinstance(v, str)})
        self.hotkeys = merged
        return self

    # ------------------------------------------------------------------

    @staticmethod
    def path() -> Path:
        return paths.config_dir() / "settings.json"

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        path = path or cls.path()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls().sanitize()
        except (OSError, ValueError) as exc:
            log.warning("Не удалось прочитать %s: %s", path, exc)
            _backup_broken(path)
            return cls().sanitize()
        if not isinstance(data, dict):
            return cls().sanitize()
        return _build(cls, data).sanitize()

    def save(self, path: Path | None = None) -> None:
        path = path or self.path()
        _atomic_write(path, json.dumps(asdict(self), ensure_ascii=False, indent=2))


def _build(cls, data):
    """Рекурсивно собрать dataclass из словаря, игнорируя неизвестные и ошибочные поля."""
    hints = typing.get_type_hints(cls)
    kwargs = {}
    for f in fields(cls):
        if f.name not in data:
            continue
        value = data[f.name]
        expected = hints.get(f.name)
        if is_dataclass(expected):
            if isinstance(value, dict):
                kwargs[f.name] = _build(expected, value)
        elif expected is bool:
            if isinstance(value, bool):
                kwargs[f.name] = value
        elif expected is int:
            if isinstance(value, int) and not isinstance(value, bool):
                kwargs[f.name] = value
        elif expected is float:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                kwargs[f.name] = float(value)
        elif expected is str:
            if isinstance(value, str):
                kwargs[f.name] = value
        elif expected is dict:
            if isinstance(value, dict):
                kwargs[f.name] = value
    return cls(**kwargs)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    _atomic_write(path, text)


def _backup_broken(path: Path) -> None:
    try:
        if path.exists():
            path.replace(path.with_suffix(".broken.json"))
    except OSError:
        pass
