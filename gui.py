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

        self._last_frame_at = time.monotonic()
        self._frame_count = 0
        self._fps = 0.0

        self.timer = QTimer(self)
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

        if frame is None:
            return

        width, height, pixels = frame
        image = QImage(
            pixels,
            width,
            height,
            width * 4,
            QImage.Format.Format_RGBA8888,
        ).copy()

        pixmap = QPixmap.fromImage(image)
        scaled = pixmap.scaled(
            self.preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview.setPixmap(scaled)

        self._frame_count += 1
        now = time.monotonic()
        elapsed = now - self._last_frame_at
        if elapsed >= 1.0:
            self._fps = self._frame_count / elapsed
            self._frame_count = 0
            self._last_frame_at = now

        self.status.setText(
            f"Primary display  •  {width} × {height}  •  {self._fps:.1f} FPS"
        )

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
