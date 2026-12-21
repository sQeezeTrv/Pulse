from __future__ import annotations
import struct
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSource
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSlider, QVBoxLayout

def device_key(device) -> str:
    try:
        return bytes(device.id()).hex()
    except (TypeError, ValueError):
        return str(device.id())

class AudioChannel(QFrame):
    remove_requested = Signal(object)

    def __init__(self, device, refresh_ms=50, parent=None):
        super().__init__(parent)
        self.device = device
        self.key = device_key(device)
        self.audio_format = device.preferredFormat()
        self.audio = None
        self.io = None
        self.muted = False
        self.gain = 1.0
        self.setObjectName("AudioChannel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        header = QHBoxLayout()
        self.name = QLabel(device.description())
        self.name.setWordWrap(True)
        self.mute = QPushButton("Звук")
        self.mute.setCheckable(True)
        self.mute.setFixedWidth(52)
        self.mute.toggled.connect(self.set_muted)
        remove = QPushButton("×")
        remove.setFixedWidth(28)
        remove.clicked.connect(lambda: self.remove_requested.emit(self))
        header.addWidget(self.name, 1)
        header.addWidget(self.mute)
        header.addWidget(remove)
        layout.addLayout(header)
        self.level = QProgressBar()
        self.level.setRange(0, 100)
        self.level.setTextVisible(False)
        self.level.setFixedHeight(8)
        layout.addWidget(self.level)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Громкость"))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(100)
        self.volume.valueChanged.connect(self.set_gain)
        self.volume_label = QLabel("100%")
        controls.addWidget(self.volume, 1)
        controls.addWidget(self.volume_label)
        layout.addLayout(controls)
        self.status = QLabel("Подключение…")
        self.status.setObjectName("MutedText")
        layout.addWidget(self.status)
        self.poller = QTimer(self)
        self.poller.setInterval(refresh_ms)
        self.poller.timeout.connect(self.read_audio)
        self._start()

    def _start(self):
        try:
            self.audio = QAudioSource(self.device, self.audio_format, self)
            self.io = self.audio.start()
            if self.io is None:
                self.status.setText("Не удалось открыть вход")
                return
            self.audio.setVolume(self.gain)
            self.poller.start()
            self.status.setText("Захват звука")
        except Exception as exc:
            self.status.setText(f"Недоступно: {exc}")

    def set_gain(self, value):
        self.gain = value / 100.0
        self.volume_label.setText(f"{value}%")
        if self.audio is not None:
            self.audio.setVolume(0.0 if self.muted else self.gain)

    def set_muted(self, muted):
        self.muted = muted
        self.mute.setText("Вкл" if muted else "Звук")
        self.status.setText("Звук отключён" if muted else "Захват звука")
        if self.audio is not None:
            self.audio.setVolume(0.0 if muted else self.gain)
        if muted:
            self.level.setValue(0)

    def _peak(self, data: bytes) -> float:
        kind = self.audio_format.sampleFormat()
        try:
            if kind == QAudioFormat.SampleFormat.Int16:
                n = len(data) // 2
                vals = struct.unpack("<" + "h" * n, data[:n * 2])
                return max((abs(v) / 32768 for v in vals), default=0.0)
            if kind == QAudioFormat.SampleFormat.Int32 or kind == QAudioFormat.SampleFormat.Float:
                n = len(data) // 4
                code = "i" if kind == QAudioFormat.SampleFormat.Int32 else "f"
                vals = struct.unpack("<" + code * n, data[:n * 4])
                scale = 2147483648 if code == "i" else 1
                return max((abs(v) / scale for v in vals), default=0.0)
            if kind == QAudioFormat.SampleFormat.UInt8:
                return max((abs(v - 128) / 128 for v in data), default=0.0)
        except (struct.error, ValueError):
            pass
        return 0.0

    def read_audio(self):
        if self.io is None:
            return
        try:
            data = bytes(self.io.readAll())
            if data and not self.muted:
                self.level.setValue(round(min(1.0, self._peak(data)) * 100))
        except RuntimeError:
            self.poller.stop()

    def set_refresh_interval(self, ms):
        self.poller.setInterval(ms)

    def close(self):
        self.poller.stop()
        if self.audio is not None:
            self.audio.stop()
            self.audio = None
        self.io = None
