# Pulse

Pulse is an experimental desktop capture studio with a Python / PySide6 interface and a Rust capture core.

## Current prototype

- Primary-display capture and preview through the Rust `xcap` backend.
- Camera selection and preview through Qt Multimedia.
- Audio input selection, per-input capture, mute, input volume and peak meters.
- Saved preferences for preview frame rate, scaling, meter refresh, theme and output preferences.
- Configuration is stored in the platform application config directory.

## Linux (CachyOS / Arch)

Install native build dependencies:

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

On KDE Wayland, desktop capture uses the supported XDG Desktop Portal / PipeWire path. Qt Multimedia audio features on Linux require PipeWire or PulseAudio.

## Architecture

- `gui.py` — studio window, source selection, camera preview and screen preview.
- `pulse_audio.py` — independent Qt audio-input channels and peak meters.
- `pulse_settings.py` — persistent user preferences.
- `core/` — Rust capture engine exposed to Python through PyO3.

## Current limitations

This is an early studio prototype, not a full OBS replacement yet. Audio inputs are captured independently and metered, but they are not yet combined into a master mix or routed to a recording/streaming encoder. Output settings are saved as preferences for the next pipeline stage. Display capture currently targets the primary monitor; camera preview is selectable as a separate video source.
