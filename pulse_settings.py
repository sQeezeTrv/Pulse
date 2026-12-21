from __future__ import annotations
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from PySide6.QtCore import QStandardPaths

@dataclass
class PulseSettings:
    preview_fps: int = 60
    smooth_scaling: bool = False
    theme: str = "dark"
    meter_refresh_ms: int = 50
    recording_directory: str = str(Path.home() / "Videos" / "Pulse")
    container: str = "mkv"
    encoder: str = "auto"
    audio_sources: list[str] = field(default_factory=list)

    @staticmethod
    def config_path() -> Path:
        return Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppConfigLocation
        )) / "settings.json"

    @classmethod
    def load(cls) -> "PulseSettings":
        try:
            data = json.loads(cls.config_path().read_text(encoding="utf-8"))
            allowed = cls.__dataclass_fields__.keys()
            return cls(**{k: v for k, v in data.items() if k in allowed})
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self) -> None:
        path = self.config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
