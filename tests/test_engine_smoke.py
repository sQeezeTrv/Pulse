"""Дымовой тест движка на реальном libobs (пропускается, если libobs не установлен).

libobs нельзя надёжно запускать дважды в одном процессе, поэтому студия общая на весь модуль.
"""

import os

import pytest

from pulse import bootstrap

try:
    bootstrap.configure()
except bootstrap.LibObsNotFound:
    pytest.skip("libobs не установлен", allow_module_level=True)

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def studio(tmp_path_factory):
    base = tmp_path_factory.mktemp("pulse")
    os.environ["XDG_CONFIG_HOME"] = str(base / "config")
    os.environ["XDG_DATA_HOME"] = str(base / "data")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance() or QCoreApplication([])
    from pulse.config import AppConfig
    from pulse.engine.studio import Studio

    instance = Studio(AppConfig().sanitize())
    instance.start()
    yield instance
    instance.shutdown()
    del app


def test_cannot_remove_last_scene(studio):
    errors = []
    studio.scenes.error.connect(errors.append)
    assert studio.scenes.remove_scene("Сцена") is False
    assert errors


def test_scene_roundtrip(studio):
    scenes = studio.scenes
    scenes.add_source("color_source_v3", "Фон", {"color": 0xFF112233, "width": 100, "height": 100})
    scenes.create_scene("Вторая")
    data = studio._snapshot()
    names = {item["name"] for item in data["sources"] if item["id"] == "scene"}
    assert names == {"Сцена", "Вторая"}
    assert all("transition" not in item["id"] for item in data["sources"])
    scenes.remove_scene("Вторая")
    assert scenes.scene_names() == ["Сцена"]
