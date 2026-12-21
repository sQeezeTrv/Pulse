from __future__ import annotations

import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QVBoxLayout, QWidget

try:
    from pulse_core import CaptureSession
except ImportError as exc:
    raise SystemExit(
        "Pulse Rust core is not built. From the repository root run:\n"
        "  maturin develop --release\n"
        "Then launch the application with: python gui.py"
    ) from exc


class PreviewWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Pulse")
        self.resize(1280, 800)
        self.setMinimumSize(640, 400)

        self.preview = QLabel("Starting desktop capture…")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setStyleSheet(
            "QLabel { background: #101216; color: #c7cbd1; "
            "border: 1px solid #292e36; }"
        )
        self.preview.setMinimumSize(320, 180)

        self.status = QLabel("Connecting to the primary display…")
        self.status.setStyleSheet("color: #aeb5c0; padding: 5px 2px;")

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 12, 12, 8)
        layout.setSpacing(8)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.status)
        self.setCentralWidget(central)

        try:
            self.capture = CaptureSession()
        except Exception as exc:
            self.preview.setText("Screen capture could not be started")
            self.status.setText(str(exc))
            self.capture = None
            return

        self._last_capture_timestamp: float | None = None
        self._capture_fps = 0.0
        self._last_frame_age_ms = 0.0
        self._displayed_frames = 0
        self._fps_window_started = time.monotonic()
        self._preview_fps = 0.0
        self._last_dimensions: tuple[int, int] | None = None

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.update_preview)
        self.timer.start()

    def update_preview(self) -> None:
        if self.capture is None:
            return

        try:
            frame = self.capture.next_frame()
        except Exception as exc:
            self.timer.stop()
            self.status.setText(f"Capture stopped: {exc}")
            return

        now = time.monotonic()

        if frame is not None:
            width, height, pixels, capture_timestamp, frame_age = frame

            if self._last_capture_timestamp is not None:
                delta = capture_timestamp - self._last_capture_timestamp
                if delta > 0:
                    instantaneous_fps = 1.0 / delta
                    self._capture_fps = (
                        instantaneous_fps
                        if self._capture_fps == 0
                        else self._capture_fps * 0.75 + instantaneous_fps * 0.25
                    )
            self._last_capture_timestamp = capture_timestamp
            self._last_frame_age_ms = frame_age * 1000.0

            image = QImage(
                pixels,
                width,
                height,
                width * 4,
                QImage.Format.Format_RGBA8888,
            )
            pixmap = QPixmap.fromImage(image)

            # FastTransformation avoids spending CPU time on smooth resampling
            # for every incoming desktop frame.
            scaled = pixmap.scaled(
                self.preview.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            self.preview.setPixmap(scaled)
            self._last_dimensions = (width, height)
            self._displayed_frames += 1

        elapsed = now - self._fps_window_started
        if elapsed >= 1.0:
            self._preview_fps = self._displayed_frames / elapsed
            self._displayed_frames = 0
            self._fps_window_started = now

        dimensions = (
            f"{self._last_dimensions[0]} × {self._last_dimensions[1]}"
            if self._last_dimensions
            else "waiting for first frame"
        )
        self.status.setText(
            f"Primary display  •  {dimensions}  •  "
            f"Capture: {self._capture_fps:.1f} FPS  •  "
            f"Preview: {self._preview_fps:.1f} FPS  •  "
            f"Frame age: {self._last_frame_age_ms:.0f} ms"
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # The next received frame will be scaled to the new preview size.

    def closeEvent(self, event) -> None:
        if self.capture is not None:
            try:
                self.capture.stop()
            except Exception:
                pass
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    window = PreviewWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
