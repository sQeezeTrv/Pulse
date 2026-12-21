from __future__ import annotations
import sys, time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QFrame, QGroupBox,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMenu,
    QPushButton, QProgressBar, QScrollArea, QSlider, QStackedWidget,
    QVBoxLayout, QWidget,
)
from pulse_audio import AudioChannel, device_key
from pulse_settings import PulseSettings

try:
    from pulse_core import CaptureSession
except ImportError as exc:
    raise SystemExit("Pulse Rust core is not built. Run: maturin develop --release") from exc

DARK = """
QWidget{background:#171a20;color:#e7eaf0;font-size:13px}
QMainWindow{background:#12151a}
QFrame#Panel,QGroupBox,QFrame#AudioChannel{background:#20252d;border:1px solid #303844;border-radius:9px}
QLabel#MutedText{color:#929ba8}
QPushButton{background:#2b323d;border:1px solid #3a4553;border-radius:6px;padding:7px 10px}
QPushButton:hover{background:#384352}
QPushButton:checked{background:#365b83}
QComboBox,QListWidget,QProgressBar{background:#20252d;border:1px solid #343d49;border-radius:5px;padding:5px}
QListWidget::item{padding:9px;border-radius:5px}
QListWidget::item:selected{background:#31577d}
QProgressBar{padding:0}
QProgressBar::chunk{background:#48b88a;border-radius:4px}
QGroupBox{margin-top:10px;padding:12px;font-weight:600}
QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 5px}
"""
LIGHT = """
QWidget{background:#f2f4f7;color:#202630;font-size:13px}
QMainWindow{background:#e9edf2}
QFrame#Panel,QGroupBox,QFrame#AudioChannel{background:#fff;border:1px solid #d3dae3;border-radius:9px}
QLabel#MutedText{color:#687384}
QPushButton{background:#e5eaf0;border:1px solid #cbd3dd;border-radius:6px;padding:7px 10px}
QPushButton:hover{background:#d8e0e9}
QPushButton:checked{background:#c8def4}
QComboBox,QListWidget,QProgressBar{background:#fff;border:1px solid #cbd3dd;border-radius:5px;padding:5px}
QListWidget::item{padding:9px;border-radius:5px}
QListWidget::item:selected{background:#c8def4}
QProgressBar{padding:0}
QProgressBar::chunk{background:#29966b;border-radius:4px}
QGroupBox{margin-top:10px;padding:12px;font-weight:600}
QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 5px}
"""

class PreviewWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = PulseSettings.load()
        self.setWindowTitle("Pulse Studio")
        self.resize(1480, 900)
        self.setMinimumSize(1050, 650)
        self.capture = None
        self.camera = None
        self.camera_session = QMediaCaptureSession(self)
        self.audio_channels = []
        self.camera_keys = set()
        self.last_timestamp = None
        self.capture_fps = 0.0
        self.last_age_ms = 0.0
        self.last_received = time.monotonic()
        self.displayed = 0
        self.fps_window = time.monotonic()
        self.preview_fps = 0.0
        self.dimensions = None
        self._build_shell()
        self._build_studio()
        self._build_settings()
        self.apply_theme()
        self.capture_timer = QTimer(self)
        self.capture_timer.timeout.connect(self.update_preview)
        self.capture_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.capture_timer.setInterval(round(1000 / self.settings.preview_fps))
        self._add_screen()
        self._restore_audio()
        self._start_capture()
        self.capture_timer.start()

    def _build_shell(self):
        root = QWidget()
        box = QVBoxLayout(root)
        box.setContentsMargins(14, 12, 14, 12)
        top = QHBoxLayout()
        brand = QLabel("PULSE")
        brand.setStyleSheet("font-size:20px;font-weight:800;letter-spacing:2px")
        self.studio_btn = QPushButton("Studio")
        self.settings_btn = QPushButton("Settings")
        for b in (self.studio_btn, self.settings_btn):
            b.setCheckable(True)
        self.studio_btn.setChecked(True)
        self.studio_btn.clicked.connect(lambda: self.show_page(0))
        self.settings_btn.clicked.connect(lambda: self.show_page(1))
        top.addWidget(brand)
        top.addWidget(QLabel("STUDIO"))
        top.addSpacing(18)
        top.addWidget(self.studio_btn)
        top.addWidget(self.settings_btn)
        top.addStretch(1)
        state = QLabel("●  IDLE")
        state.setObjectName("MutedText")
        top.addWidget(state)
        box.addLayout(top)
        self.pages = QStackedWidget()
        box.addWidget(self.pages, 1)
        self.setCentralWidget(root)

    def _build_studio(self):
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        source_panel = QFrame()
        source_panel.setObjectName("Panel")
        source_panel.setFixedWidth(245)
        sl = QVBoxLayout(source_panel)
        sl.addWidget(QLabel("VIDEO SOURCES"))
        self.source_list = QListWidget()
        self.source_list.currentItemChanged.connect(self.select_source)
        sl.addWidget(self.source_list, 1)
        add_video = QPushButton("+ Add video source")
        add_video.clicked.connect(self.video_menu)
        sl.addWidget(add_video)
        remove_video = QPushButton("Remove selected")
        remove_video.clicked.connect(self.remove_video_source)
        sl.addWidget(remove_video)

        preview_panel = QFrame()
        preview_panel.setObjectName("Panel")
        pl = QVBoxLayout(preview_panel)
        ph = QHBoxLayout()
        ph.addWidget(QLabel("PREVIEW"))
        ph.addStretch(1)
        self.resolution = QLabel("Waiting for video")
        self.resolution.setObjectName("MutedText")
        ph.addWidget(self.resolution)
        pl.addLayout(ph)
        self.preview_stack = QStackedWidget()
        self.preview = QLabel("Starting desktop capture…")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(400, 260)
        self.preview.setStyleSheet("background:#090b0e;color:#aab2bd;border-radius:6px")
        self.camera_preview = QVideoWidget()
        self.camera_preview.setMinimumSize(400, 260)
        self.preview_stack.addWidget(self.preview)
        self.preview_stack.addWidget(self.camera_preview)
        pl.addWidget(self.preview_stack, 1)
        self.preview_status = QLabel("Desktop capture is initializing")
        self.preview_status.setObjectName("MutedText")
        pl.addWidget(self.preview_status)

        mixer = QFrame()
        mixer.setObjectName("Panel")
        mixer.setFixedWidth(315)
        ml = QVBoxLayout(mixer)
        mh = QHBoxLayout()
        mh.addWidget(QLabel("AUDIO MIXER"))
        mh.addStretch(1)
        add_audio = QPushButton("+")
        add_audio.setFixedWidth(34)
        add_audio.clicked.connect(self.audio_menu)
        mh.addWidget(add_audio)
        ml.addLayout(mh)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.mixer_body = QWidget()
        self.channels_layout = QVBoxLayout(self.mixer_body)
        self.channels_layout.addStretch(1)
        scroll.setWidget(self.mixer_body)
        ml.addWidget(scroll, 1)
        note = QLabel("Input monitoring only. Master bus and output routing are next stage.")
        note.setObjectName("MutedText")
        note.setWordWrap(True)
        ml.addWidget(note)
        row.addWidget(source_panel)
        row.addWidget(preview_panel, 1)
        row.addWidget(mixer)
        self.pages.addWidget(page)

    def _build_settings(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.addWidget(QLabel("SETTINGS"))
        video = QGroupBox("Video")
        vf = QFormLayout(video)
        self.fps = QComboBox()
        for n in (15, 24, 30, 45, 60):
            self.fps.addItem(f"{n} FPS", n)
        self.fps.setCurrentIndex(max(0, self.fps.findData(self.settings.preview_fps)))
        self.scaling = QComboBox()
        self.scaling.addItem("Fast", False)
        self.scaling.addItem("Smooth", True)
        self.scaling.setCurrentIndex(int(self.settings.smooth_scaling))
        vf.addRow("Preview limit", self.fps)
        vf.addRow("Scaling", self.scaling)

        audio = QGroupBox("Audio")
        af = QFormLayout(audio)
        self.meter = QComboBox()
        for n in (25, 50, 100, 200):
            self.meter.addItem(f"{n} ms", n)
        self.meter.setCurrentIndex(max(0, self.meter.findData(self.settings.meter_refresh_ms)))
        af.addRow("Meter refresh", self.meter)
        af.addRow(QLabel("Each input uses its preferred supported audio format."))

        output = QGroupBox("Output preferences")
        of = QFormLayout(output)
        self.directory = QLabel(self.settings.recording_directory)
        self.directory.setWordWrap(True)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.choose_directory)
        directory_row = QHBoxLayout()
        directory_row.addWidget(self.directory, 1)
        directory_row.addWidget(browse)
        wrap = QWidget()
        wrap.setLayout(directory_row)
        of.addRow("Recording folder", wrap)
        self.container = QComboBox()
        self.container.addItems(["mkv", "mp4", "mov"])
        self.container.setCurrentText(self.settings.container)
        self.encoder = QComboBox()
        self.encoder.addItem("Automatic", "auto")
        self.encoder.addItem("CPU", "cpu")
        self.encoder.addItem("GPU", "gpu")
        self.encoder.setCurrentIndex(max(0, self.encoder.findData(self.settings.encoder)))
        of.addRow("Container", self.container)
        of.addRow("Encoder preference", self.encoder)
        output_note = QLabel("These output preferences are saved, but recording/streaming is not implemented yet.")
        output_note.setObjectName("MutedText")
        output_note.setWordWrap(True)
        of.addRow(output_note)

        appearance = QGroupBox("Appearance")
        appf = QFormLayout(appearance)
        self.theme = QComboBox()
        self.theme.addItem("Dark", "dark")
        self.theme.addItem("Light", "light")
        self.theme.setCurrentIndex(0 if self.settings.theme == "dark" else 1)
        appf.addRow("Theme", self.theme)

        for group in (video, audio, output, appearance):
            outer.addWidget(group)
        outer.addStretch(1)
        save = QPushButton("Save settings")
        save.clicked.connect(self.save_settings)
        outer.addWidget(save, alignment=Qt.AlignmentFlag.AlignRight)
        self.pages.addWidget(page)

    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        self.studio_btn.setChecked(index == 0)
        self.settings_btn.setChecked(index == 1)

    def _add_screen(self):
        item = QListWidgetItem("▣  Display capture · Primary")
        item.setData(Qt.ItemDataRole.UserRole, ("screen", "primary"))
        self.source_list.addItem(item)
        self.source_list.setCurrentItem(item)

    def video_menu(self):
        menu = QMenu(self)
        screen = menu.addAction("Display capture · Primary")
        screen.setEnabled(not any(
            self.source_list.item(i).data(Qt.ItemDataRole.UserRole)[0] == "screen"
            for i in range(self.source_list.count())
        ))
        screen.triggered.connect(self._add_screen)
        cameras = menu.addMenu("Camera")
        devices = QMediaDevices.videoInputs()
        if not devices:
            empty = cameras.addAction("No cameras detected")
            empty.setEnabled(False)
        for device in devices:
            action = cameras.addAction(device.description())
            action.triggered.connect(lambda checked=False, d=device: self.add_camera(d))
        menu.exec(self.sender().mapToGlobal(self.sender().rect().bottomLeft()))

    def add_camera(self, device):
        key = device_key(device)
        if key in self.camera_keys:
            return
        self.camera_keys.add(key)
        item = QListWidgetItem("◉  " + device.description())
        item.setData(Qt.ItemDataRole.UserRole, ("camera", device))
        self.source_list.addItem(item)
        self.source_list.setCurrentItem(item)

    def select_source(self, current, previous):
        if current is None:
            return
        kind, source = current.data(Qt.ItemDataRole.UserRole)
        if kind == "screen":
            self.stop_camera()
            if self.capture is None:
                self._start_capture()
            self.preview_stack.setCurrentWidget(self.preview)
            self.preview_status.setText("Capturing primary display")
        else:
            self._stop_capture()
            self.start_camera(source)

    def start_camera(self, device):
        self.stop_camera()
        try:
            self.camera = QCamera(device, self)
            self.camera_session.setCamera(self.camera)
            self.camera_session.setVideoOutput(self.camera_preview)
            self.camera.errorOccurred.connect(
                lambda error, message: self.preview_status.setText("Camera error: " + message)
            )
            self.camera.start()
            self.preview_stack.setCurrentWidget(self.camera_preview)
            self.preview_status.setText("Camera: " + device.description())
            self.resolution.setText("Camera preview")
        except Exception as exc:
            self.preview_status.setText(f"Cannot start camera: {exc}")

    def stop_camera(self):
        if self.camera is not None:
            self.camera.stop()
            self.camera_session.setCamera(None)
            self.camera = None

    def audio_menu(self):
        menu = QMenu(self)
        existing = {channel.key for channel in self.audio_channels}
        devices = [d for d in QMediaDevices.audioInputs() if device_key(d) not in existing]
        if not devices:
            empty = menu.addAction("No additional audio inputs")
            empty.setEnabled(False)
        for device in devices:
            action = menu.addAction(device.description())
            action.triggered.connect(lambda checked=False, d=device: self.add_audio(d))
        menu.exec(self.sender().mapToGlobal(self.sender().rect().bottomLeft()))

    def add_audio(self, device):
        key = device_key(device)
        if any(c.key == key for c in self.audio_channels):
            return
        channel = AudioChannel(device, self.settings.meter_refresh_ms, self)
        channel.remove_requested.connect(self.remove_audio)
        self.audio_channels.append(channel)
        self.channels_layout.insertWidget(self.channels_layout.count() - 1, channel)
        self.settings.audio_sources = [c.key for c in self.audio_channels]
        self.settings.save()

    def remove_audio(self, channel):
        if channel in self.audio_channels:
            self.audio_channels.remove(channel)
            channel.close()
            channel.deleteLater()
            self.settings.audio_sources = [c.key for c in self.audio_channels]
            self.settings.save()

    def _restore_audio(self):
        wanted = set(self.settings.audio_sources)
        for device in QMediaDevices.audioInputs():
            if device_key(device) in wanted:
                self.add_audio(device)

    def _stop_capture(self):
        if self.capture is not None:
            try:
                self.capture.stop()
            except Exception:
                pass
            self.capture = None

    def _start_capture(self):
        if self.capture is not None:
            return
        try:
            self.capture = CaptureSession()
        except Exception as exc:
            self.preview.setText("Screen capture could not be started")
            self.preview_status.setText(str(exc))
            self.capture = None

    def remove_video_source(self):
        item = self.source_list.currentItem()
        if item is None:
            return
        kind, source = item.data(Qt.ItemDataRole.UserRole)
        selected = self.source_list.currentItem() is item
        if kind == "screen":
            self._stop_capture()
        else:
            self.camera_keys.discard(device_key(source))
            if selected:
                self.stop_camera()
        row = self.source_list.row(item)
        self.source_list.takeItem(row)
        if self.source_list.count():
            if selected:
                self.source_list.setCurrentRow(min(row, self.source_list.count() - 1))
        else:
            self._add_screen()

    def update_preview(self):
        if self.capture is None or self.preview_stack.currentWidget() is not self.preview:
            return
        try:
            frame = self.capture.next_frame()
        except Exception as exc:
            self.capture_timer.stop()
            self.preview_status.setText(f"Capture stopped: {exc}")
            return
        now = time.monotonic()
        if frame is not None:
            if len(frame) == 3:
                width, height, pixels = frame
                timestamp, age = now, 0.0
            else:
                width, height, pixels, timestamp, age = frame
            if self.last_timestamp is not None and timestamp > self.last_timestamp:
                instant = 1.0 / (timestamp - self.last_timestamp)
                self.capture_fps = instant if not self.capture_fps else self.capture_fps * .75 + instant * .25
            self.last_timestamp = timestamp
            self.last_age_ms = age * 1000
            self.last_received = now
            image = QImage(pixels, width, height, width * 4, QImage.Format.Format_RGBA8888)
            pixmap = QPixmap.fromImage(image)
            mode = Qt.TransformationMode.SmoothTransformation if self.settings.smooth_scaling else Qt.TransformationMode.FastTransformation
            self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio, mode))
            self.dimensions = (width, height)
            self.displayed += 1
        elapsed = now - self.fps_window
        if elapsed >= 1:
            self.preview_fps = self.displayed / elapsed
            self.displayed = 0
            self.fps_window = now
        dims = f"{self.dimensions[0]} × {self.dimensions[1]}" if self.dimensions else "Waiting for first frame"
        age_now = self.last_age_ms + (now - self.last_received) * 1000
        self.resolution.setText(dims)
        self.preview_status.setText(
            f"Capture {self.capture_fps:.1f} FPS · Preview {self.preview_fps:.1f} FPS · Frame age {age_now:.0f} ms"
        )

    def choose_directory(self):
        path = QFileDialog.getExistingDirectory(self, "Recording folder", self.settings.recording_directory)
        if path:
            self.directory.setText(path)

    def save_settings(self):
        self.settings.preview_fps = int(self.fps.currentData())
        self.settings.smooth_scaling = bool(self.scaling.currentData())
        self.settings.meter_refresh_ms = int(self.meter.currentData())
        self.settings.theme = str(self.theme.currentData())
        self.settings.recording_directory = self.directory.text()
        self.settings.container = self.container.currentText()
        self.settings.encoder = str(self.encoder.currentData())
        self.settings.audio_sources = [c.key for c in self.audio_channels]
        self.settings.save()
        self.capture_timer.setInterval(round(1000 / self.settings.preview_fps))
        for channel in self.audio_channels:
            channel.set_refresh_interval(self.settings.meter_refresh_ms)
        self.apply_theme()
        self.preview_status.setText("Settings saved")

    def apply_theme(self):
        QApplication.instance().setStyleSheet(DARK if self.settings.theme == "dark" else LIGHT)

    def closeEvent(self, event):
        self.capture_timer.stop()
        self.stop_camera()
        for channel in self.audio_channels:
            channel.close()
        self._stop_capture()
        event.accept()

def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Pulse")
    window = PreviewWindow()
    window.show()
    return app.exec()

if __name__ == "__main__":
    raise SystemExit(main())
