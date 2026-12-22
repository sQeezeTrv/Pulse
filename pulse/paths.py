"""Каталоги приложения (через platformdirs)."""

from __future__ import annotations

from pathlib import Path

import platformdirs

APP_DIR_NAME = "Pulse"


def config_dir() -> Path:
    path = Path(platformdirs.user_config_dir(APP_DIR_NAME))
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir() -> Path:
    path = Path(platformdirs.user_data_dir(APP_DIR_NAME))
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    path = Path(platformdirs.user_log_dir(APP_DIR_NAME))
    path.mkdir(parents=True, exist_ok=True)
    return path


def collections_dir() -> Path:
    path = config_dir() / "collections"
    path.mkdir(parents=True, exist_ok=True)
    return path


def libobs_config_dir() -> Path:
    path = config_dir() / "libobs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_videos_dir() -> Path:
    path = Path(platformdirs.user_videos_dir())
    return path


def default_pictures_dir() -> Path:
    return Path(platformdirs.user_pictures_dir())
