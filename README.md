# Pulse

Pulse is a new, modular desktop capture and streaming application. The GUI is
written in Python/PySide6; the capture engine is a native Rust extension.

## Current prototype

- Captures the primary display through the Rust `xcap` backend.
- Receives a continuous stream of RGBA frames.
- Displays the live preview in a PySide6 window.
- Uses a one-frame queue so an overloaded GUI does not accumulate stale frames.

This is an initial capture/preview foundation, not yet a full OBS replacement.

## Linux (CachyOS / Arch)

Install the native build dependencies:

```bash
sudo pacman -S --needed base-devel clang pkgconf libxcb libxrandr dbus libpipewire
```

Create an environment and build the Rust extension:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
maturin develop --release
python gui.py
```

On KDE Wayland, screen capture is mediated by the desktop's supported capture
backend/portal. The system may show a permission or source-selection dialog.
Grant access to the primary monitor when prompted.

## Architecture

- `gui.py` — PySide6 presentation layer.
- `core/` — Rust capture engine exposed to Python through PyO3.
- `pulse_core.CaptureSession` — small boundary between the GUI and capture
  implementation.

The GUI does not perform screen capture itself. Future capture sources,
compositing, audio, encoding, and streaming can be added behind independent
Rust interfaces without coupling them to the Qt widgets.
