"""Поиск системного libobs.

Модуль не импортирует pylibobs: он должен выполниться ДО первого обращения к
pylibobs, потому что тот читает переменную окружения LIBOBS_PATH при загрузке.
Pulse намеренно использует libobs дистрибутива, а не встроенную в колесо сборку.
"""

from __future__ import annotations

import glob
import os
import sys

_SEARCH_DIRS = (
    "/usr/lib",
    "/usr/lib64",
    "/usr/lib/x86_64-linux-gnu",
    "/usr/lib/aarch64-linux-gnu",
    "/usr/local/lib",
    "/usr/local/lib64",
    "/var/lib/flatpak/runtime/org.freedesktop.Platform/x86_64",
)


class LibObsNotFound(RuntimeError):
    pass


def locate_libobs() -> str:
    override = os.environ.get("LIBOBS_PATH")
    if override and os.path.isfile(override):
        return override
    patterns = ("libobs.so.0", "libobs.so", "libobs.so.*")
    for directory in _SEARCH_DIRS:
        for pattern in patterns:
            matches = sorted(glob.glob(os.path.join(directory, pattern)))
            for match in matches:
                if os.path.isfile(match):
                    return match
    raise LibObsNotFound(
        "Системный libobs не найден.\n"
        "Установите OBS Studio (Arch: sudo pacman -S obs-studio; "
        "Debian/Ubuntu: sudo apt install obs-studio; Fedora: sudo dnf install obs-studio)\n"
        "или укажите путь к библиотеке в переменной LIBOBS_PATH."
    )


def configure() -> str:
    """Зафиксировать путь к libobs в окружении. Возвращает найденный путь."""
    if not sys.platform.startswith("linux"):
        return os.environ.get("LIBOBS_PATH", "")
    path = locate_libobs()
    os.environ["LIBOBS_PATH"] = path
    return path
