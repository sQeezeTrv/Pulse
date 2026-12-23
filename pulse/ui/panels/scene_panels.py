"""Панели «Сцены» и «Источники»."""

from __future__ import annotations

import logging

from PySide6.QtCore import QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QInputDialog, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget,
)

from pulse.engine import catalog
from pulse.engine.scene_base import ItemRef, SceneCollectionBase as SceneCollection
from pulse.engine.studio import Studio
from pulse.ui import theme
from pulse.ui.dialogs.properties import edit_source_properties
from pulse.ui.dialogs.source_dialogs import FiltersDialog, NewSourceDialog, TransformDialog

log = logging.getLogger(__name__)


def tool_button(icon_name: str, tooltip: str, callback=None) -> QToolButton:
    button = QToolButton()
    button.setObjectName("Flat")
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    button.setAutoRaise(True)
    button.setIconSize(QSize(18, 18))
    theme.bind_icon(button, icon_name)
    if callback is not None:
        button.clicked.connect(lambda _checked=False: callback())
    return button


# ======================================================================
# Сцены
# ======================================================================

class ScenesPanel(QWidget):
    def __init__(self, studio: Studio, parent=None):
        super().__init__(parent)
        self._studio = studio
        self._scenes: SceneCollection = studio.scenes
        self._refreshing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.listing = QListWidget()
        self.listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.listing.customContextMenuRequested.connect(self._menu)
        self.listing.currentRowChanged.connect(self._row_changed)
        self.listing.itemDoubleClicked.connect(lambda _i: self.rename_current())
        layout.addWidget(self.listing, 1)

        bar = QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 4)
        bar.setSpacing(2)
        for icon_name, tip, handler in (
            ("mdi6.plus", "Добавить сцену", self.add),
            ("mdi6.minus", "Удалить сцену", self.remove_current),
            ("mdi6.arrow-up", "Переместить выше", lambda: self._move(-1)),
            ("mdi6.arrow-down", "Переместить ниже", lambda: self._move(1)),
        ):
            bar.addWidget(tool_button(icon_name, tip, handler))
        bar.addStretch(1)
        layout.addLayout(bar)

        self._scenes.scenes_changed.connect(self.refresh)
        self._scenes.scene_switched.connect(self._sync_current)
        self.refresh()

    # ------------------------------------------------------------------

    def refresh(self) -> None:
        self._refreshing = True
        try:
            self.listing.clear()
            for index, name in enumerate(self._scenes.scene_names(), start=1):
                item = QListWidgetItem(theme.icon("mdi6.layers-outline"), name)
                item.setData(Qt.ItemDataRole.UserRole, name)
                if index <= 9:
                    item.setToolTip(f"Ctrl+{index}")
                self.listing.addItem(item)
            self._sync_current(self._scenes.current_scene or "")
        finally:
            self._refreshing = False

    def _sync_current(self, name: str) -> None:
        blocked = self.listing.blockSignals(True)
        for row in range(self.listing.count()):
            if self.listing.item(row).data(Qt.ItemDataRole.UserRole) == name:
                self.listing.setCurrentRow(row)
                break
        self.listing.blockSignals(blocked)

    def _row_changed(self, row: int) -> None:
        if self._refreshing or row < 0:
            return
        self._scenes.switch_scene(self.listing.item(row).data(Qt.ItemDataRole.UserRole))

    def _current_name(self) -> str | None:
        item = self.listing.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    # ------------------------------------------------------------------

    def add(self) -> None:
        name, ok = QInputDialog.getText(self, "Новая сцена", "Название сцены:", text="Сцена")
        if ok and name.strip():
            created = self._scenes.create_scene(name)
            self._scenes.switch_scene(created)

    def rename_current(self) -> None:
        old = self._current_name()
        if old is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать сцену", "Название:", text=old)
        if ok:
            self._scenes.rename_scene(old, name)

    def duplicate_current(self) -> None:
        name = self._current_name()
        if name is not None:
            copy_name = self._scenes.duplicate_scene(name)
            if copy_name:
                self._scenes.switch_scene(copy_name)

    def remove_current(self) -> None:
        name = self._current_name()
        if name is None:
            return
        if self._studio.config.general.confirm_remove:
            answer = QMessageBox.question(self, "Удаление сцены", f"Удалить сцену «{name}» со всеми её элементами?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._scenes.remove_scene(name)

    def _move(self, delta: int) -> None:
        name = self._current_name()
        if name is not None:
            self._scenes.move_scene(name, delta)

    def _menu(self, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction(theme.icon("mdi6.plus"), "Добавить сцену", self.add)
        if self._current_name() is not None:
            menu.addAction(theme.icon("mdi6.pencil-outline"), "Переименовать", self.rename_current)
            menu.addAction(theme.icon("mdi6.content-copy"), "Дублировать", self.duplicate_current)
            menu.addSeparator()
            menu.addAction(theme.icon("mdi6.delete-outline"), "Удалить", self.remove_current)
        menu.exec(self.listing.viewport().mapToGlobal(pos))


# ======================================================================
# Источники
# ======================================================================

ROLE_ID = Qt.ItemDataRole.UserRole
ROLE_VISIBLE = Qt.ItemDataRole.UserRole + 1
ROLE_LOCKED = Qt.ItemDataRole.UserRole + 2
ROLE_ICON = Qt.ItemDataRole.UserRole + 3
ROLE_AUDIO = Qt.ItemDataRole.UserRole + 4

ROW_HEIGHT = 36
GLYPH = 18


class SourceDelegate(QStyledItemDelegate):
    visibility_clicked = Signal(int)
    lock_clicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache: dict[tuple, object] = {}

    def _icon(self, name: str, color: str):
        key = (name, color)
        icon = self._cache.get(key)
        if icon is None:
            icon = theme.icon(name, color)
            self._cache[key] = icon
        return icon

    def clear_cache(self) -> None:
        self._cache.clear()

    @staticmethod
    def _rects(row: QRect) -> tuple[QRect, QRect, QRect]:
        size = GLYPH + 8
        lock = QRect(row.right() - size - 6, row.center().y() - size // 2, size, size)
        eye = QRect(lock.left() - size - 2, lock.top(), size, size)
        icon = QRect(row.left() + 10, row.center().y() - GLYPH // 2, GLYPH, GLYPH)
        return icon, eye, lock

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(option.rect.width(), ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        pal = theme.current()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = option.rect.adjusted(4, 1, -4, -1)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected:
            painter.setBrush(QColor(pal.selection))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        elif hovered:
            painter.setBrush(QColor(pal.hover))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 7, 7)

        visible = bool(index.data(ROLE_VISIBLE))
        locked = bool(index.data(ROLE_LOCKED))
        icon_rect, eye_rect, lock_rect = self._rects(rect)
        dim = pal.text if visible else pal.muted
        self._icon(index.data(ROLE_ICON) or catalog.DEFAULT_ICON, dim).paint(painter, icon_rect)

        text_rect = QRect(icon_rect.right() + 10, rect.top(), eye_rect.left() - icon_rect.right() - 16, rect.height())
        metrics = QFontMetrics(option.font)
        painter.setPen(QColor(dim))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                         metrics.elidedText(index.data(Qt.ItemDataRole.DisplayRole) or "", Qt.TextElideMode.ElideRight,
                                            text_rect.width()))
        eye_name = "mdi6.eye-outline" if visible else "mdi6.eye-off-outline"
        lock_name = "mdi6.lock-outline" if locked else "mdi6.lock-open-variant-outline"
        self._icon(eye_name, pal.text if visible else pal.muted).paint(painter, eye_rect.adjusted(4, 4, -4, -4))
        self._icon(lock_name, pal.warn if locked else pal.muted).paint(painter, lock_rect.adjusted(4, 4, -4, -4))
        painter.restore()

    def editorEvent(self, event, model, option, index) -> bool:  # noqa: N802
        if event.type() == event.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            rect = option.rect.adjusted(4, 1, -4, -1)
            _icon, eye, lock = self._rects(rect)
            pos = event.position().toPoint()
            item_id = index.data(ROLE_ID)
            if eye.contains(pos):
                self.visibility_clicked.emit(item_id)
                return True
            if lock.contains(pos):
                self.lock_clicked.emit(item_id)
                return True
        return super().editorEvent(event, model, option, index)


class SourcesPanel(QWidget):
    def __init__(self, studio: Studio, parent=None):
        super().__init__(parent)
        self._studio = studio
        self._scenes = studio.scenes
        self._refreshing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.listing = QListWidget()
        self.listing.setItemDelegate(SourceDelegate(self.listing))
        self.listing.setMouseTracking(True)
        self.listing.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.listing.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.listing.customContextMenuRequested.connect(self._context_menu)
        self.listing.currentRowChanged.connect(self._row_changed)
        self.listing.itemDoubleClicked.connect(lambda _i: self.open_properties())
        self.listing.model().rowsMoved.connect(lambda *_a: QTimer.singleShot(0, self._apply_drag_order))
        delegate: SourceDelegate = self.listing.itemDelegate()
        delegate.visibility_clicked.connect(self._toggle_visible)
        delegate.lock_clicked.connect(self._toggle_locked)
        layout.addWidget(self.listing, 1)

        bar = QHBoxLayout()
        bar.setContentsMargins(6, 4, 6, 4)
        bar.setSpacing(2)
        self.add_button = tool_button("mdi6.plus", "Добавить источник", None)
        self.add_button.clicked.connect(self._show_add_menu)
        bar.addWidget(self.add_button)
        bar.addWidget(tool_button("mdi6.minus", "Удалить источник", self.remove_selected))
        bar.addWidget(tool_button("mdi6.cog-outline", "Свойства источника", self.open_properties))
        bar.addWidget(tool_button("mdi6.arrow-up", "Выше", lambda: self._move(1)))
        bar.addWidget(tool_button("mdi6.arrow-down", "Ниже", lambda: self._move(-1)))
        bar.addStretch(1)
        layout.addLayout(bar)

        self._scenes.items_changed.connect(self.refresh)
        self._scenes.selection_changed.connect(self._sync_selection)
        self.refresh()

    # ------------------------------------------------------------------

    def refresh(self) -> None:
        self._refreshing = True
        try:
            self.listing.clear()
            for ref in self._scenes.items():
                item = QListWidgetItem(ref.name)
                item.setData(ROLE_ID, ref.id)
                item.setData(ROLE_VISIBLE, ref.visible)
                item.setData(ROLE_LOCKED, ref.locked)
                item.setData(ROLE_ICON, catalog.icon_for(ref.type_id))
                item.setSizeHint(QSize(0, ROW_HEIGHT))
                self.listing.addItem(item)
            self._sync_selection()
        finally:
            self._refreshing = False

    def retheme(self) -> None:
        self.listing.itemDelegate().clear_cache()
        self.listing.viewport().update()

    def _sync_selection(self) -> None:
        selected = self._scenes.selected_id
        blocked = self.listing.blockSignals(True)
        self.listing.setCurrentRow(-1)
        for row in range(self.listing.count()):
            if self.listing.item(row).data(ROLE_ID) == selected:
                self.listing.setCurrentRow(row)
                break
        self.listing.blockSignals(blocked)

    def _row_changed(self, row: int) -> None:
        if self._refreshing:
            return
        self._scenes.select(self.listing.item(row).data(ROLE_ID) if row >= 0 else None)

    def selected_ref(self) -> ItemRef | None:
        return self._scenes.selected()

    # -- действия над элементами ----------------------------------------

    def _toggle_visible(self, item_id: int) -> None:
        ref = self._scenes.find_item(item_id)
        if ref is not None:
            self._scenes.set_visible(ref, not ref.visible)

    def _toggle_locked(self, item_id: int) -> None:
        ref = self._scenes.find_item(item_id)
        if ref is not None:
            self._scenes.set_locked(ref, not ref.locked)

    def _apply_drag_order(self) -> None:
        ids = [self.listing.item(row).data(ROLE_ID) for row in range(self.listing.count())]
        self._scenes.reorder_items(ids)

    def _move(self, delta: int) -> None:
        ref = self.selected_ref()
        if ref is not None:
            self._scenes.move_item(ref, delta)

    def remove_selected(self) -> None:
        ref = self.selected_ref()
        if ref is None:
            return
        if self._studio.config.general.confirm_remove:
            answer = QMessageBox.question(self, "Удаление источника", f"Удалить «{ref.name}» из сцены?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._scenes.remove_item(ref)

    def rename_selected(self) -> None:
        ref = self.selected_ref()
        if ref is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать источник", "Название:", text=ref.name)
        if ok:
            self._scenes.rename_source(ref, name)

    def open_properties(self, ref: ItemRef | None = None) -> None:
        ref = ref or self.selected_ref()
        if ref is None or ref.is_scene:
            return
        edit_source_properties(ref.source, self.window(), self._scenes.changed.emit)

    def open_filters(self) -> None:
        ref = self.selected_ref()
        if ref is not None and not ref.is_scene:
            FiltersDialog(ref.source, self.window()).exec()
            self._scenes.changed.emit()

    def open_transform(self) -> None:
        ref = self.selected_ref()
        if ref is not None:
            TransformDialog(self._scenes, ref, self.window()).exec()

    # -- добавление --------------------------------------------------------

    def _show_add_menu(self) -> None:
        menu = self.build_add_menu()
        menu.exec(self.add_button.mapToGlobal(QPoint(0, self.add_button.height())))
        menu.deleteLater()

    def build_add_menu(self, parent: QWidget | None = None) -> QMenu:
        menu = QMenu(parent or self)
        current_category = None
        engine = getattr(self._scenes, "engine", None)
        for source_type in catalog.list_input_types(engine=engine):
            if source_type.category != current_category:
                if current_category is not None:
                    menu.addSeparator()
                current_category = source_type.category
                menu.addSection(catalog.CATEGORY_TITLES[current_category])
            menu.addAction(theme.icon(source_type.icon), source_type.name,
                           lambda st=source_type: self.add_new(st.id, st.name))
        others = [n for n in self._scenes.scene_names() if n != self._scenes.current_scene]
        menu.addSeparator()
        scene_menu = menu.addMenu(theme.icon("mdi6.layers-outline"), "Сцена")
        for name in others:
            scene_menu.addAction(name, lambda n=name: self._scenes.add_scene_as_source(n))
        scene_menu.setEnabled(bool(others))
        existing = self._scenes.existing_sources()
        existing_menu = menu.addMenu(theme.icon("mdi6.link-variant"), "Добавить существующий")
        for source in existing:
            existing_menu.addAction(source.name, lambda u=source.uuid: self._scenes.add_existing(u))
        existing_menu.setEnabled(bool(existing))
        return menu

    def add_new(self, type_id: str, type_name: str) -> None:
        from pulse.engine.util import unique_name
        default = unique_name(
            type_name, set(self._scenes.scene_names()),
            engine=getattr(self._scenes, "engine", None),
        )
        dialog = NewSourceDialog(type_name, default, self.window())
        if dialog.exec() != dialog.DialogCode.Accepted or not dialog.value():
            return
        ref = self._scenes.add_source(type_id, dialog.value())
        if ref is None:
            return
        accepted = edit_source_properties(ref.source, self.window(), self._scenes.changed.emit)
        if not accepted:
            self._scenes.remove_item(ref)

    # -- контекстное меню --------------------------------------------------

    def _context_menu(self, pos: QPoint) -> None:
        item = self.listing.itemAt(pos)
        if item is None:
            self.build_add_menu().exec(self.listing.viewport().mapToGlobal(pos))
            return
        self.listing.setCurrentItem(item)
        menu = self.build_item_menu(self.selected_ref())
        menu.exec(self.listing.viewport().mapToGlobal(pos))
        menu.deleteLater()  # замыкания меню держат ссылки на элементы сцены

    def build_item_menu(self, ref: ItemRef, parent: QWidget | None = None) -> QMenu:
        menu = QMenu(parent or self)
        scenes = self._scenes
        menu.addAction(theme.icon("mdi6.pencil-outline"), "Переименовать", self.rename_selected)
        if not ref.is_scene:
            menu.addAction(theme.icon("mdi6.cog-outline"), "Свойства…", self.open_properties)
            menu.addAction(theme.icon("mdi6.filter-outline"), "Фильтры…", self.open_filters)
        menu.addSeparator()

        transform = menu.addMenu(theme.icon("mdi6.arrow-expand-all"), "Преобразование")
        transform.addAction("Вписать в экран", lambda: scenes.fit_to_screen(ref))
        transform.addAction("Растянуть на весь экран", lambda: scenes.stretch_to_screen(ref))
        transform.addAction("Сбросить преобразование", lambda: scenes.reset_transform(ref))
        transform.addSeparator()
        transform.addAction("Центрировать", lambda: scenes.center(ref))
        transform.addAction("Центрировать по горизонтали", lambda: scenes.center(ref, vertical=False))
        transform.addAction("Центрировать по вертикали", lambda: scenes.center(ref, horizontal=False))
        transform.addSeparator()
        transform.addAction("Отразить по горизонтали", lambda: scenes.flip(ref, True))
        transform.addAction("Отразить по вертикали", lambda: scenes.flip(ref, False))
        transform.addAction("Повернуть на 90° по часовой", lambda: scenes.rotate(ref, 90))
        transform.addAction("Повернуть на 90° против часовой", lambda: scenes.rotate(ref, -90))
        transform.addSeparator()
        transform.addAction("Точные параметры…", self.open_transform)

        order = menu.addMenu(theme.icon("mdi6.layers-triple-outline"), "Порядок")
        order.addAction("На передний план", lambda: scenes.move_item_to_edge(ref, True))
        order.addAction("Выше", lambda: scenes.move_item(ref, 1))
        order.addAction("Ниже", lambda: scenes.move_item(ref, -1))
        order.addAction("На задний план", lambda: scenes.move_item_to_edge(ref, False))
        menu.addSeparator()

        if not ref.is_scene:
            menu.addAction(theme.icon("mdi6.content-copy"), "Копировать (ссылка)", lambda: scenes.copy_item(ref))
            paste = menu.addAction(theme.icon("mdi6.content-paste"), "Вставить ссылку", scenes.paste_reference)
            paste.setEnabled(scenes.has_clipboard())
            menu.addAction(theme.icon("mdi6.content-duplicate"), "Создать независимую копию",
                           lambda: scenes.duplicate_item(ref))
            menu.addSeparator()
        menu.addAction(theme.icon("mdi6.delete-outline"), "Удалить", self.remove_selected)
        return menu
