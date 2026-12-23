"""Небольшие диалоги работы с источниками: создание, преобразование, фильтры."""

from __future__ import annotations

import logging
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton, QSpinBox,
    QVBoxLayout,
)

from pulse.engine.obs_types import Alignment, BoundsType

from pulse.engine import catalog
from pulse.engine.scene_base import ItemRef, SceneCollectionBase as SceneCollection
from pulse.engine.util import list_filters, release_refs, unique_name
from pulse.ui import theme
from pulse.ui.dialogs.properties import edit_source_properties

log = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Создание источника
# ----------------------------------------------------------------------

class NewSourceDialog(QDialog):
    def __init__(self, type_name: str, default_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Новый источник: {type_name}")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Название источника:"))
        self.name = QLineEdit(default_name)
        self.name.selectAll()
        layout.addWidget(self.name)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Создать")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> str:
        return self.name.text().strip()


# ----------------------------------------------------------------------
# Преобразование элемента
# ----------------------------------------------------------------------

_ALIGNMENTS = [
    ("Верх слева", Alignment.TOP | Alignment.LEFT), ("Верх по центру", Alignment.TOP),
    ("Верх справа", Alignment.TOP | Alignment.RIGHT), ("По центру слева", Alignment.LEFT),
    ("По центру", Alignment.CENTER), ("По центру справа", Alignment.RIGHT),
    ("Низ слева", Alignment.BOTTOM | Alignment.LEFT), ("Низ по центру", Alignment.BOTTOM),
    ("Низ справа", Alignment.BOTTOM | Alignment.RIGHT),
]
_BOUNDS = [
    ("Без границ", BoundsType.NONE), ("Растянуть до границ", BoundsType.STRETCH),
    ("Вписать во внутреннюю рамку", BoundsType.SCALE_INNER), ("Вписать во внешнюю рамку", BoundsType.SCALE_OUTER),
    ("Масштаб по ширине границ", BoundsType.SCALE_TO_WIDTH), ("Масштаб по высоте границ", BoundsType.SCALE_TO_HEIGHT),
    ("Только максимальный размер", BoundsType.MAX_ONLY),
]


def _dspin(low=-100000.0, high=100000.0, decimals=2, step=1.0) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(low, high)
    box.setDecimals(decimals)
    box.setSingleStep(step)
    box.setKeyboardTracking(False)
    return box


class TransformDialog(QDialog):
    """Точное редактирование положения, масштаба, границ и обрезки элемента."""

    def __init__(self, scenes: SceneCollection, ref: ItemRef, parent=None):
        super().__init__(parent)
        self._scenes = scenes
        self._ref = ref
        self._original = ref.item.get_transform()
        self._loading = True
        self.setWindowTitle(f"Преобразование «{ref.name}»")
        self.setMinimumWidth(460)
        root = QVBoxLayout(self)
        form = QFormLayout()
        form.setVerticalSpacing(9)
        self.pos_x, self.pos_y = _dspin(), _dspin()
        self.rotation = _dspin(-360, 360, 2, 1.0)
        self.scale_x, self.scale_y = _dspin(-1000, 1000, 4, 0.05), _dspin(-1000, 1000, 4, 0.05)
        self.align = QComboBox()
        for label, value in _ALIGNMENTS:
            self.align.addItem(label, int(value))
        self.bounds_type = QComboBox()
        for label, value in _BOUNDS:
            self.bounds_type.addItem(label, int(value))
        self.bounds_w, self.bounds_h = _dspin(0, 100000), _dspin(0, 100000)
        self.bounds_align = QComboBox()
        for label, value in _ALIGNMENTS:
            self.bounds_align.addItem(label, int(value))
        self.crop = [QSpinBox() for _ in range(4)]
        for box in self.crop:
            box.setRange(0, 100000)

        def pair(a, b):
            row = QHBoxLayout()
            row.addWidget(a)
            row.addWidget(b)
            return row

        form.addRow("Позиция X / Y", pair(self.pos_x, self.pos_y))
        form.addRow("Поворот (°)", self.rotation)
        form.addRow("Масштаб X / Y", pair(self.scale_x, self.scale_y))
        form.addRow("Выравнивание", self.align)
        form.addRow("Тип границ", self.bounds_type)
        form.addRow("Размер границ Ш / В", pair(self.bounds_w, self.bounds_h))
        form.addRow("Выравнивание в границах", self.bounds_align)
        crop_row = QHBoxLayout()
        for name, box in zip(("Л", "В", "П", "Н"), self.crop):
            crop_row.addWidget(QLabel(name))
            crop_row.addWidget(box)
        form.addRow("Обрезка", crop_row)
        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Готово")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        reset = buttons.addButton("Сбросить", QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(self._reset)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._fill(self._original)
        for widget in (self.pos_x, self.pos_y, self.rotation, self.scale_x, self.scale_y, self.bounds_w, self.bounds_h):
            widget.valueChanged.connect(self._apply)
        for widget in (self.align, self.bounds_type, self.bounds_align):
            widget.currentIndexChanged.connect(self._apply)
        for widget in self.crop:
            widget.valueChanged.connect(self._apply)

    def _fill(self, tr) -> None:
        self._loading = True
        self.pos_x.setValue(tr.pos[0])
        self.pos_y.setValue(tr.pos[1])
        self.rotation.setValue(tr.rotation)
        self.scale_x.setValue(tr.scale[0])
        self.scale_y.setValue(tr.scale[1])
        self.align.setCurrentIndex(max(0, self.align.findData(tr.alignment)))
        self.bounds_type.setCurrentIndex(max(0, self.bounds_type.findData(tr.bounds_type)))
        self.bounds_w.setValue(tr.bounds[0])
        self.bounds_h.setValue(tr.bounds[1])
        self.bounds_align.setCurrentIndex(max(0, self.bounds_align.findData(tr.bounds_alignment)))
        for box, value in zip(self.crop, tr.bounds_crop):
            box.setValue(value)
        self._loading = False

    def _current(self):
        return replace(
            self._original,
            pos=(self.pos_x.value(), self.pos_y.value()),
            rotation=self.rotation.value(),
            scale=(self.scale_x.value(), self.scale_y.value()),
            alignment=int(self.align.currentData()),
            bounds_type=int(self.bounds_type.currentData()),
            bounds=(self.bounds_w.value(), self.bounds_h.value()),
            bounds_alignment=int(self.bounds_align.currentData()),
            bounds_crop=tuple(box.value() for box in self.crop),
        )

    def _apply(self) -> None:
        if not self._loading:
            self._scenes.set_transform(self._ref, self._current())

    def _reset(self) -> None:
        fresh = type(self._original)()
        self._fill(fresh)
        self._scenes.set_transform(self._ref, fresh)

    def reject(self) -> None:
        self._scenes.set_transform(self._ref, self._original)
        super().reject()


# ----------------------------------------------------------------------
# Фильтры источника
# ----------------------------------------------------------------------

class FiltersDialog(QDialog):
    def __init__(self, source: Source, parent=None):
        super().__init__(parent)
        self._source = source
        self._filters: list[Source] = []
        self.setWindowTitle(f"Фильтры «{source.name}»")
        self.setMinimumSize(560, 420)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Фильтры применяются сверху вниз. Двойной щелчок — свойства фильтра."))
        self.listing = QListWidget()
        self.listing.itemDoubleClicked.connect(lambda _item: self._configure())
        self.listing.itemChanged.connect(self._toggle)
        layout.addWidget(self.listing, 1)

        row = QHBoxLayout()
        self.add_button = QPushButton("Добавить")
        theme.bind_icon(self.add_button, "mdi6.plus")
        self.add_button.setMenu(self._build_menu())
        self.remove_button = QPushButton("Удалить")
        theme.bind_icon(self.remove_button, "mdi6.delete-outline")
        self.remove_button.clicked.connect(self._remove)
        self.configure_button = QPushButton("Свойства…")
        theme.bind_icon(self.configure_button, "mdi6.cog-outline")
        self.configure_button.clicked.connect(self._configure)
        up = QPushButton()
        theme.bind_icon(up, "mdi6.arrow-up")
        up.setToolTip("Выше")
        up.clicked.connect(lambda: self._move(-1))
        down = QPushButton()
        theme.bind_icon(down, "mdi6.arrow-down")
        down.setToolTip("Ниже")
        down.clicked.connect(lambda: self._move(1))
        for widget in (self.add_button, self.remove_button, self.configure_button):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(up)
        row.addWidget(down)
        layout.addLayout(row)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        close.rejected.connect(self.accept)
        close.accepted.connect(self.accept)
        layout.addWidget(close)
        self._reload()

    def _release_filters(self) -> None:
        if getattr(self._source, "_engine", None) is not None:
            for flt in self._filters:
                flt.release()
        else:
            release_refs(self._filters)
        self._filters = []

    def done(self, result) -> None:  # noqa: N802
        self._release_filters()
        super().done(result)

    def _build_menu(self) -> QMenu:
        menu = QMenu(self)
        engine = getattr(self._source, "_engine", None)
        flags = (
            self._source.output_flags if engine is not None
            else catalog.output_flags(self._source.id)
        )
        has_audio = catalog.source_has_audio(flags)
        has_video = catalog.source_has_video(flags)
        groups = []
        if has_audio:
            groups.append(("Звук", catalog.list_filter_types(audio=True, engine=engine)))
        if has_video:
            groups.append(("Видео", catalog.list_filter_types(audio=False, engine=engine)))
        for title, entries in groups:
            sub = menu.addMenu(title)
            for type_id, name in entries:
                sub.addAction(name, lambda t=type_id, n=name: self._add(t, n))
        return menu

    def _reload(self) -> None:
        self._release_filters()
        self._filters = (
            self._source.filters() if getattr(self._source, "_engine", None) is not None
            else list_filters(self._source)
        )
        self.listing.blockSignals(True)
        self.listing.clear()
        for flt in self._filters:
            item = QListWidgetItem(flt.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if flt.enabled else Qt.CheckState.Unchecked)
            self.listing.addItem(item)
        self.listing.blockSignals(False)

    def _selected(self) -> Source | None:
        row = self.listing.currentRow()
        return self._filters[row] if 0 <= row < len(self._filters) else None

    def _add(self, type_id: str, display: str) -> None:
        taken = {flt.name for flt in self._filters}
        name = unique_name(
            display, taken, engine=getattr(self._source, "_engine", None)
        )
        try:
            if getattr(self._source, "_engine", None) is not None:
                flt = self._source._engine.create_source(type_id, name, {})
                try:
                    self._source.add_filter(flt)
                finally:
                    flt.release()
            else:
                from pylibobs import Filter
                from pulse.engine.util import drop_ref
                flt = Filter.create(type_id, name, {})
                self._source.add_filter(flt)
                drop_ref(flt)  # источник уже владеет фильтром
        except RuntimeError as exc:
            log.warning("Фильтр не создан: %s", exc)
            return
        self._reload()
        self.listing.setCurrentRow(self.listing.count() - 1)
        self._configure()

    def _remove(self) -> None:
        flt = self._selected()
        if flt is None:
            return
        self._source.remove_filter(flt)
        self._reload()

    def _configure(self) -> None:
        flt = self._selected()
        if flt is not None:
            edit_source_properties(flt, self, None)

    def _toggle(self, item: QListWidgetItem) -> None:
        row = self.listing.row(item)
        if 0 <= row < len(self._filters):
            self._filters[row].enabled = item.checkState() == Qt.CheckState.Checked

    def _move(self, delta: int) -> None:
        row = self.listing.currentRow()
        target = row + delta
        flt = self._selected()
        if flt is None or not 0 <= target < len(self._filters):
            return
        if getattr(self._source, "_engine", None) is not None:
            self._source.set_filter_index(flt, target)
        else:
            self._source.filter_set_index(flt, target)
        self._reload()
        self.listing.setCurrentRow(target)
