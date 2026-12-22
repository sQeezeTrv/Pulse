"""Runtime-neutral scene collection types shared with the Qt interface."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QObject

# Both scene backends expose compatible item references to the UI. Their
# concrete wrappers differ, so the interface deliberately treats them as
# opaque objects rather than importing either backend.
ItemRef = Any


class SceneCollectionBase(QObject):
    """Common QObject base for the legacy and native scene collections."""

