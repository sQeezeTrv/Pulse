"""Универсальный диалог свойств: форма строится из obs_properties_t любого источника libobs."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFontDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPlainTextEdit,
    QPushButton, QScrollArea, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

def _load_legacy_bindings() -> None:
    """Load pylibobs only when the legacy backend is actually used."""
    global ComboFormat, OBSData, OBSDataArray, Properties
    global Property, PropertyType, Source, ffi, get_lib
    global restore_settings, settings_snapshot

    from pylibobs import (
        ComboFormat, OBSData, OBSDataArray, Properties, Property, PropertyType, Source,
    )
    from pylibobs._ffi import ffi, get_lib
    from pulse.engine.util import restore_settings, settings_snapshot

log = logging.getLogger(__name__)

INT_MIN, INT_MAX = -2**31 + 1, 2**31 - 1
FONT_FLAGS = {"bold": 1, "italic": 2, "underline": 4, "strikeout": 8}


# ----------------------------------------------------------------------
# Конвертация цвета libobs (0xAABBGGRR) <-> QColor
# ----------------------------------------------------------------------

def obs_to_qcolor(value: int) -> QColor:
    value &= 0xFFFFFFFF
    return QColor(value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF, (value >> 24) & 0xFF)


def qcolor_to_obs(color: QColor, alpha: bool) -> int:
    a = color.alpha() if alpha else 255
    return (a << 24) | (color.blue() << 16) | (color.green() << 8) | color.red()


class _Field:
    """Один редактируемый параметр: виджет + способ прочитать/записать значение."""

    def __init__(self, prop: Property, widget: QWidget, label: QLabel | None):
        self.prop = prop
        self.widget = widget
        self.label = label


class PropertiesDialog(QDialog):
    """Диалог свойств. Изменения применяются к источнику сразу, «Отмена» откатывает их."""

    applied = Signal()

    def __init__(self, source: Source, title: str | None = None, parent=None,
                 on_change: Callable[[], None] | None = None):
        super().__init__(parent)
        self._source = source
        self._native = callable(getattr(source, "property_schema", None))
        if not self._native:
            _load_legacy_bindings()
        self._on_change = on_change
        self._snapshot = (
            json.dumps(source.settings(), ensure_ascii=False, separators=(",", ":"))
            if self._native else settings_snapshot(source)
        )
        self._props: Any = None
        self._fields: dict[str, _Field] = {}
        self._signature: tuple = ()
        self._pending: dict[str, Any] = {}
        self._building = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._flush)

        self.setWindowTitle(title or f"Свойства «{source.name}»")
        self.setMinimumSize(520, 420)
        layout = QVBoxLayout(self)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        layout.addWidget(self._scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Готово")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._rebuild()

    # ------------------------------------------------------------------
    # Построение формы
    # ------------------------------------------------------------------

    def _load_props(self) -> tuple[Any, Any]:
        if self._native:
            return self._source.property_schema(), self._source.settings()
        return Properties.from_source(self._source), self._source.get_settings()

    @staticmethod
    def _make_signature(props: Any) -> tuple:
        if props and isinstance(props[0], dict):
            return tuple(
                (p.get("name"), p.get("visible", True), p.get("enabled", True),
                 len(p.get("items", ())))
                for p in props
            )
        return tuple((p.name, p.visible, p.enabled, len(p.items)) for p in props)

    def _rebuild(self) -> None:
        self._building = True
        try:
            self._props, data = self._load_props()
            self._signature = self._make_signature(self._props)
            self._fields.clear()
            host = QWidget()
            form = QFormLayout(host)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(10)
            for prop in self._props:
                if self._native:
                    if not prop.get("visible", True):
                        continue
                    row = self._make_native_row(prop, data)
                    if row is None:
                        continue
                    widget, label_text = row
                    enabled = prop.get("enabled", True)
                    long_description = prop.get("long_description", "")
                    field_name = prop.get("name", "")
                else:
                    if not prop.visible:
                        continue
                    row = self._make_row(prop, data)
                    if row is None:
                        continue
                    widget, label_text = row
                    enabled = prop.enabled
                    long_description = prop.long_description
                    field_name = prop.name
                widget.setEnabled(enabled)
                if long_description:
                    widget.setToolTip(long_description)
                if not label_text:
                    form.addRow(widget)
                    label = None
                else:
                    label = QLabel(label_text)
                    label.setEnabled(enabled)
                    form.addRow(label, widget)
                self._fields[field_name] = _Field(prop, widget, label)
            if not self._fields:
                hint = QLabel("У этого источника нет настраиваемых параметров.")
                hint.setObjectName("Hint")
                form.addRow(hint)
            keep = self._scroll.verticalScrollBar().value()
            self._scroll.setWidget(host)
            self._scroll.verticalScrollBar().setValue(keep)
        finally:
            self._building = False

    def _make_native_row(
        self, prop: dict[str, Any], data: dict[str, Any]
    ) -> tuple[QWidget, str | None] | None:
        """Build the first backend-neutral property types from the C Engine schema."""
        name = str(prop.get("name", ""))
        description = str(prop.get("description", name))
        kind = int(prop.get("type", 0))
        value = data.get(name)

        # Values follow enum obs_property_type from libobs.
        if kind == 1:  # OBS_PROPERTY_BOOL
            box = QCheckBox(description)
            box.setChecked(bool(value))
            box.toggled.connect(lambda checked, n=name: self._set(n, bool(checked)))
            return box, None

        if kind == 2:  # OBS_PROPERTY_INT
            lo = max(INT_MIN, int(prop.get("min", INT_MIN)))
            hi = min(INT_MAX, int(prop.get("max", INT_MAX)))
            current = max(lo, min(hi, int(value or 0)))
            spin = QSpinBox()
            spin.setRange(lo, hi)
            spin.setSingleStep(max(1, int(prop.get("step", 1))))
            spin.setValue(current)
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(lambda v, n=name: self._set(n, int(v)))
            return spin, description

        if kind == 3:  # OBS_PROPERTY_FLOAT
            spin = QDoubleSpinBox()
            spin.setDecimals(3)
            spin.setRange(float(prop.get("min", -1e9)), float(prop.get("max", 1e9)))
            step = float(prop.get("step", 0.1))
            spin.setSingleStep(step if step > 0 else 0.1)
            spin.setValue(float(value or 0.0))
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(lambda v, n=name: self._set(n, float(v)))
            return spin, description

        if kind == 4:  # OBS_PROPERTY_TEXT
            text_type = int(prop.get("text_type", 0))
            if text_type == 3:  # OBS_TEXT_INFO
                label = QLabel(description)
                label.setWordWrap(True)
                label.setObjectName("Muted")
                return label, None
            if text_type == 2:  # OBS_TEXT_MULTILINE
                edit = QPlainTextEdit()
                edit.setPlainText(str(value or ""))
                edit.setMinimumHeight(90)
                edit.textChanged.connect(
                    lambda n=name, e=edit: self._set(n, e.toPlainText())
                )
                return edit, description
            line = QLineEdit(str(value or ""))
            if text_type == 1:  # OBS_TEXT_PASSWORD
                line.setEchoMode(QLineEdit.EchoMode.Password)
            line.textChanged.connect(lambda v, n=name: self._set(n, v))
            return line, description

        if kind == 10:  # OBS_PROPERTY_EDITABLE_LIST
            box = QWidget()
            layout = QVBoxLayout(box)
            layout.setContentsMargins(0, 0, 0, 0)
            listing = QListWidget()
            listing.setMinimumHeight(110)
            entries = value if isinstance(value, list) else []
            for entry in entries:
                if isinstance(entry, dict):
                    listing.addItem(str(entry.get("value", "")))
            buttons = QHBoxLayout()

            def commit_list():
                self._set(name, [
                    {"value": listing.item(index).text(),
                     "selected": False, "hidden": False}
                    for index in range(listing.count())
                ])

            def add_files():
                files, _ = QFileDialog.getOpenFileNames(
                    self, "Добавить файлы", "", ""
                )
                for file_path in files:
                    listing.addItem(file_path)
                if files:
                    commit_list()

            def remove_files():
                for item in listing.selectedItems():
                    listing.takeItem(listing.row(item))
                commit_list()

            def move_file(delta):
                current_row = listing.currentRow()
                target_row = current_row + delta
                if current_row < 0 or not 0 <= target_row < listing.count():
                    return
                listing.insertItem(target_row, listing.takeItem(current_row))
                listing.setCurrentRow(target_row)
                commit_list()

            for button_text, handler in (
                ("Добавить…", add_files),
                ("Удалить", remove_files),
                ("↑", lambda: move_file(-1)),
                ("↓", lambda: move_file(1)),
            ):
                action_button = QPushButton(button_text)
                action_button.clicked.connect(
                    lambda _=False, callback=handler: callback()
                )
                buttons.addWidget(action_button)
            layout.addWidget(listing)
            layout.addLayout(buttons)
            return box, description

        if kind == 9:  # OBS_PROPERTY_FONT
            state = dict(value) if isinstance(value, dict) else {}
            button = QPushButton()

            def paint_font():
                face = state.get("face") or "Sans Serif"
                button.setText(f"{face}, {state.get('size', 36)} pt")

            def choose_font():
                flags = int(state.get("flags", 0))
                start_font = QFont(
                    state.get("face") or "Sans Serif",
                    int(state.get("size", 36)),
                )
                start_font.setBold(bool(flags & FONT_FLAGS["bold"]))
                start_font.setItalic(bool(flags & FONT_FLAGS["italic"]))
                start_font.setUnderline(bool(flags & FONT_FLAGS["underline"]))
                start_font.setStrikeOut(bool(flags & FONT_FLAGS["strikeout"]))
                accepted, selected_font = QFontDialog.getFont(
                    start_font, self, description
                )
                if not accepted:
                    return
                new_flags = (
                    (FONT_FLAGS["bold"] if selected_font.bold() else 0)
                    | (FONT_FLAGS["italic"] if selected_font.italic() else 0)
                    | (FONT_FLAGS["underline"] if selected_font.underline() else 0)
                    | (FONT_FLAGS["strikeout"] if selected_font.strikeOut() else 0)
                )
                style = " ".join(filter(None, [
                    "Bold" if selected_font.bold() else "",
                    "Italic" if selected_font.italic() else "",
                ])) or "Regular"
                state.update({
                    "face": selected_font.family(),
                    "size": selected_font.pointSize() if selected_font.pointSize() > 0 else 36,
                    "style": style,
                    "flags": new_flags,
                })
                paint_font()
                self._set(
                    name,
                    {key: state[key] for key in ("face", "size", "style", "flags")},
                )

            paint_font()
            button.clicked.connect(choose_font)
            return button, description

        if kind in (7, 13):  # OBS_PROPERTY_COLOR / OBS_PROPERTY_COLOR_ALPHA
            alpha = kind == 13
            button = QPushButton()
            state = {"value": int(value or 0)}

            def paint_color():
                color = obs_to_qcolor(state["value"])
                button.setText(
                    color.name(
                        QColor.NameFormat.HexArgb if alpha
                        else QColor.NameFormat.HexRgb
                    ).upper()
                )
                foreground = "#000000" if color.lightness() > 140 else "#ffffff"
                button.setStyleSheet(
                    f"background:{color.name()}; color:{foreground}; border:1px solid #666;"
                )

            def choose_color():
                options = (
                    QColorDialog.ColorDialogOption.ShowAlphaChannel
                    if alpha else QColorDialog.ColorDialogOption(0)
                )
                color = QColorDialog.getColor(
                    obs_to_qcolor(state["value"]), self, description, options
                )
                if color.isValid():
                    state["value"] = qcolor_to_obs(color, alpha)
                    paint_color()
                    self._set(name, state["value"])

            paint_color()
            button.clicked.connect(choose_color)
            return button, description

        if kind == 5:  # OBS_PROPERTY_PATH
            box = QWidget()
            layout = QHBoxLayout(box)
            layout.setContentsMargins(0, 0, 0, 0)
            line = QLineEdit(str(value or ""))
            line.textChanged.connect(lambda v, n=name: self._set(n, v))
            browse = QPushButton("Обзор…")
            path_type = int(prop.get("path_type", 0))
            file_filter = str(prop.get("filter", ""))
            default_path = str(prop.get("default_path", ""))

            def choose_path():
                start = line.text() or default_path
                if path_type == 2:  # OBS_PATH_DIRECTORY
                    selected = QFileDialog.getExistingDirectory(
                        self, description, start
                    )
                elif path_type == 1:  # OBS_PATH_FILE_SAVE
                    selected, _ = QFileDialog.getSaveFileName(
                        self, description, start, file_filter
                    )
                else:  # OBS_PATH_FILE
                    selected, _ = QFileDialog.getOpenFileName(
                        self, description, start, file_filter
                    )
                if selected:
                    line.setText(selected)

            browse.clicked.connect(choose_path)
            layout.addWidget(line, 1)
            layout.addWidget(browse)
            return box, description

        if kind == 6:  # OBS_PROPERTY_LIST
            combo = QComboBox()
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(14)
            fmt = int(prop.get("list_format", 0))
            current = value
            if fmt == 1:
                current = int(value or 0)
            elif fmt == 2:
                current = float(value or 0.0)
            elif fmt == 4:
                current = bool(value)
            else:
                current = str(value or "")
            selected = -1
            for item in prop.get("items", []):
                item_value = item.get("value")
                label = item.get("name") or str(item_value)
                combo.addItem(label, item_value)
                index = combo.count() - 1
                if item.get("disabled", False):
                    combo.model().item(index).setEnabled(False)
                if item_value == current:
                    selected = index
            if selected < 0 and current not in ("", None):
                combo.addItem(str(current), current)
                selected = combo.count() - 1
            combo.setCurrentIndex(selected)
            combo.currentIndexChanged.connect(
                lambda i, n=name, c=combo: self._set(n, c.itemData(i))
                if i >= 0 else None
            )
            return combo, description

        info = QLabel(
            f"{description}: этот тип свойства пока не поддерживается нативным редактором."
        )
        info.setWordWrap(True)
        info.setObjectName("Muted")
        return info, None

    def _make_row(self, prop: Property, data: OBSData) -> tuple[QWidget, str | None] | None:
        kind = prop.type
        name = prop.name
        if kind in (PropertyType.BOOL,):
            box = QCheckBox(prop.description)
            box.setChecked(data.get_bool(name))
            box.toggled.connect(lambda v, n=name: self._set(n, bool(v)))
            return box, None
        if kind == PropertyType.INT:
            return self._int_row(prop, data), prop.description
        if kind == PropertyType.FLOAT:
            return self._float_row(prop, data), prop.description
        if kind == PropertyType.TEXT:
            return self._text_row(prop, data)
        if kind == PropertyType.PATH:
            return self._path_row(prop, data), prop.description
        if kind == PropertyType.LIST:
            return self._list_row(prop, data), prop.description
        if kind in (PropertyType.COLOR, PropertyType.COLOR_ALPHA):
            return self._color_row(prop, data), prop.description
        if kind == PropertyType.FONT:
            return self._font_row(prop, data), prop.description
        if kind == PropertyType.BUTTON:
            button = QPushButton(prop.description)
            button.clicked.connect(lambda _=False, n=name: self._click_button(n))
            return button, ""
        if kind == PropertyType.EDITABLE_LIST:
            return self._editable_list_row(prop, data), prop.description
        info = QLabel(f"{prop.description}: параметр этого типа в Pulse пока не редактируется.")
        info.setWordWrap(True)
        info.setObjectName("Muted")
        return info, None

    # -- простые типы ---------------------------------------------------

    def _int_row(self, prop: Property, data: OBSData) -> QWidget:
        rng = prop.int_range
        lo = max(INT_MIN, rng.min) if rng else INT_MIN
        hi = min(INT_MAX, rng.max) if rng else INT_MAX
        value = max(lo, min(hi, data.get_int(prop.name)))
        spin = QSpinBox()
        spin.setRange(lo, hi)
        spin.setSingleStep(max(1, rng.step) if rng else 1)
        if rng and rng.suffix:
            spin.setSuffix(" " + rng.suffix)
        spin.setValue(value)
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(lambda v, n=prop.name: self._set(n, int(v)))
        if rng and rng.type == 1 and hi - lo < 100000:
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(lo, hi)
            slider.setValue(value)
            slider.valueChanged.connect(spin.setValue)
            spin.valueChanged.connect(slider.setValue)
            lay.addWidget(slider, 1)
            lay.addWidget(spin)
            return box
        return spin

    def _float_row(self, prop: Property, data: OBSData) -> QWidget:
        rng = prop.float_range
        spin = QDoubleSpinBox()
        spin.setDecimals(3)
        spin.setRange(rng.min if rng else -1e9, rng.max if rng else 1e9)
        spin.setSingleStep(rng.step if rng and rng.step else 0.1)
        if rng and rng.suffix:
            spin.setSuffix(" " + rng.suffix)
        spin.setValue(data.get_double(prop.name))
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(lambda v, n=prop.name: self._set(n, float(v)))
        return spin

    def _text_row(self, prop: Property, data: OBSData) -> tuple[QWidget, str | None]:
        info = prop.text_info
        text = data.get_string(prop.name)
        kind = info.type if info else 0
        if kind == 3:  # информационный текст
            label = QLabel(prop.description)
            label.setWordWrap(True)
            label.setObjectName("Muted")
            return label, None
        if kind == 2:
            edit = QPlainTextEdit()
            edit.setPlainText(text)
            edit.setMinimumHeight(90)
            edit.textChanged.connect(lambda n=prop.name, e=edit: self._set(n, e.toPlainText()))
            return edit, prop.description
        line = QLineEdit(text)
        if kind == 1:
            line.setEchoMode(QLineEdit.EchoMode.Password)
        line.textChanged.connect(lambda v, n=prop.name: self._set(n, v))
        return line, prop.description

    def _path_row(self, prop: Property, data: OBSData) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        line = QLineEdit(data.get_string(prop.name))
        line.textChanged.connect(lambda v, n=prop.name: self._set(n, v))
        browse = QPushButton("Обзор…")
        info = prop.path_info

        def choose():
            start = line.text() or (info.default_path if info else "")
            filt = info.filter if info and info.filter else ""
            if info and info.type == 1:
                path = QFileDialog.getExistingDirectory(self, prop.description, start)
            elif info and info.type == 2:
                path, _ = QFileDialog.getSaveFileName(self, prop.description, start, filt)
            else:
                path, _ = QFileDialog.getOpenFileName(self, prop.description, start, filt)
            if path:
                line.setText(path)

        browse.clicked.connect(choose)
        lay.addWidget(line, 1)
        lay.addWidget(browse)
        return box

    def _property_ptr(self, name: str):
        lib = get_lib()
        holder = ffi.new("obs_property_t **")
        holder[0] = lib.obs_properties_first(self._props._ptr)
        while holder[0] != ffi.NULL:
            raw = lib.obs_property_name(holder[0])
            if raw != ffi.NULL and ffi.string(raw).decode() == name:
                return holder[0]
            if not lib.obs_property_next(holder):
                break
        return None

    def _list_row(self, prop: Property, data: OBSData) -> QWidget:
        combo = QComboBox()
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(14)
        fmt = prop.format
        if fmt == ComboFormat.BOOL:
            ptr = self._property_ptr(prop.name)
            if ptr is not None:
                lib = get_lib()
                prop.items = [type(item)(item.name, bool(lib.obs_property_list_item_bool(ptr, i)), item.disabled)
                              for i, item in enumerate(prop.items)]
        if fmt == ComboFormat.INT:
            current = data.get_int(prop.name)
        elif fmt == ComboFormat.FLOAT:
            current = data.get_double(prop.name)
        elif fmt == ComboFormat.BOOL:
            current = data.get_bool(prop.name)
        else:
            current = data.get_string(prop.name)
        index = -1
        for item in prop.items:
            combo.addItem(item.name or str(item.value), item.value)
            if item.disabled:
                combo.model().item(combo.count() - 1).setEnabled(False)
            if item.value == current:
                index = combo.count() - 1
        if index < 0 and current not in ("", None):
            combo.addItem(f"{current}", current)
            index = combo.count() - 1
        combo.setCurrentIndex(index)
        combo.currentIndexChanged.connect(lambda i, n=prop.name, c=combo: self._set(n, c.itemData(i)))
        return combo

    def _color_row(self, prop: Property, data: OBSData) -> QWidget:
        alpha = prop.type == PropertyType.COLOR_ALPHA
        button = QPushButton()
        state = {"value": data.get_int(prop.name)}

        def paint():
            color = obs_to_qcolor(state["value"])
            button.setText(color.name(QColor.NameFormat.HexArgb if alpha else QColor.NameFormat.HexRgb).upper())
            fg = "#000000" if color.lightness() > 140 else "#ffffff"
            button.setStyleSheet(f"background:{color.name()}; color:{fg}; border:1px solid #666;")

        def choose():
            options = QColorDialog.ColorDialogOption.ShowAlphaChannel if alpha else QColorDialog.ColorDialogOption(0)
            color = QColorDialog.getColor(obs_to_qcolor(state["value"]), self, prop.description, options)
            if color.isValid():
                state["value"] = qcolor_to_obs(color, alpha)
                paint()
                self._set(prop.name, state["value"])

        paint()
        button.clicked.connect(choose)
        return button

    def _font_row(self, prop: Property, data: OBSData) -> QWidget:
        obj = data.get_obj(prop.name)
        current = json.loads(obj.to_json()) if obj is not None else {}
        state = dict(current)
        button = QPushButton()

        def paint():
            face = state.get("face") or "Sans Serif"
            button.setText(f"{face}, {state.get('size', 36)} pt")

        def choose():
            flags = int(state.get("flags", 0))
            start = QFont(state.get("face") or "Sans Serif", int(state.get("size", 36)))
            start.setBold(bool(flags & FONT_FLAGS["bold"]))
            start.setItalic(bool(flags & FONT_FLAGS["italic"]))
            ok, font = QFontDialog.getFont(start, self, prop.description)
            if not ok:
                return
            new_flags = (FONT_FLAGS["bold"] if font.bold() else 0) | (FONT_FLAGS["italic"] if font.italic() else 0)
            new_flags |= FONT_FLAGS["underline"] if font.underline() else 0
            new_flags |= FONT_FLAGS["strikeout"] if font.strikeOut() else 0
            style = " ".join(filter(None, ["Bold" if font.bold() else "", "Italic" if font.italic() else ""])) or "Regular"
            state.update({"face": font.family(), "size": font.pointSize() if font.pointSize() > 0 else 36,
                          "style": style, "flags": new_flags})
            paint()
            self._set(prop.name, {k: state[k] for k in ("face", "size", "style", "flags")})

        paint()
        button.clicked.connect(choose)
        return button

    # -- редактируемый список файлов -----------------------------------

    def _editable_list_row(self, prop: Property, data: OBSData) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        listing = QListWidget()
        listing.setMinimumHeight(110)
        array_ptr = get_lib().obs_data_get_array(data._ptr, prop.name.encode())
        if array_ptr != ffi.NULL:
            array = OBSDataArray(array_ptr)
            for index in range(len(array)):
                listing.addItem(array[index].get_string("value"))
        buttons = QHBoxLayout()
        info = prop.path_info

        def commit():
            payload = OBSData()
            arr = OBSDataArray.create()
            for row in range(listing.count()):
                arr.append(OBSData({"value": listing.item(row).text(), "selected": False, "hidden": False}))
            get_lib().obs_data_set_array(payload._ptr, prop.name.encode(), arr._ptr)
            arr.release()
            self._set(prop.name, payload)

        def add():
            filt = info.filter if info and info.filter else ""
            files, _ = QFileDialog.getOpenFileNames(self, "Добавить файлы", "", filt)
            for path in files:
                listing.addItem(path)
            if files:
                commit()

        def remove():
            for item in listing.selectedItems():
                listing.takeItem(listing.row(item))
            commit()

        def move(delta):
            row = listing.currentRow()
            target = row + delta
            if row < 0 or not 0 <= target < listing.count():
                return
            listing.insertItem(target, listing.takeItem(row))
            listing.setCurrentRow(target)
            commit()

        for text, handler in (("Добавить…", add), ("Удалить", remove), ("↑", lambda: move(-1)), ("↓", lambda: move(1))):
            btn = QPushButton(text)
            btn.clicked.connect(lambda _=False, h=handler: h())
            buttons.addWidget(btn)
        lay.addWidget(listing)
        lay.addLayout(buttons)
        return box

    # ------------------------------------------------------------------
    # Применение значений
    # ------------------------------------------------------------------

    def _set(self, name: str, value: Any) -> None:
        if self._building:
            return
        self._pending[name] = value
        self._timer.start()

    def _flush(self) -> None:
        if not self._pending:
            return
        pending, self._pending = self._pending, {}
        if self._native:
            self._source.update(pending)
        else:
            payload = OBSData()
            for key, value in pending.items():
                if isinstance(value, OBSData):
                    payload.apply(value)
                else:
                    payload[key] = value
            self._source.update(payload)
        self._notify()
        self._refresh_structure()

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()
        self.applied.emit()

    def _refresh_structure(self) -> None:
        """Если изменения включили/скрыли зависимые поля — перестроить форму."""
        try:
            props = (
                self._source.property_schema()
                if self._native else Properties.from_source(self._source)
            )
        except Exception:
            return
        if self._make_signature(props) != self._signature:
            self._rebuild()

    def _click_button(self, name: str) -> None:
        self._flush()
        if self._native:
            if self._source.click_property_button(name):
                self._rebuild()
        else:
            ptr = self._property_ptr(name)
            if ptr is None:
                return
            if get_lib().obs_property_button_clicked(ptr, self._source._ptr):
                self._rebuild()
        self._notify()

    # ------------------------------------------------------------------

    def _accept(self) -> None:
        self._timer.stop()
        self._flush()
        self.accept()

    def reject(self) -> None:
        self._timer.stop()
        self._pending.clear()
        try:
            if self._native:
                self._source.update(json.loads(self._snapshot))
            else:
                restore_settings(self._source, self._snapshot)
            self._notify()
        except Exception:
            log.debug("Не удалось откатить настройки", exc_info=True)
        super().reject()


def edit_source_properties(source: Source, parent=None, on_change: Callable[[], None] | None = None) -> bool:
    dialog = PropertiesDialog(source, parent=parent, on_change=on_change)
    return dialog.exec() == QDialog.DialogCode.Accepted
