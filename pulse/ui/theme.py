"""Темы оформления: палитры, единый QSS-шаблон и иконки Material Design (qtawesome)."""

from __future__ import annotations

import weakref
from dataclasses import dataclass
from pathlib import Path

import qtawesome as qta
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

from pulse import paths


@dataclass(frozen=True)
class Palette:
    name: str
    bg: str
    panel: str
    panel_alt: str
    input: str
    border: str
    text: str
    muted: str
    accent: str
    accent_hover: str
    accent_text: str
    selection: str
    danger: str
    ok: str
    warn: str
    hover: str
    meter_bg: str


DARK = Palette(
    name="dark", bg="#101216", panel="#171a20", panel_alt="#1d2129", input="#12151a", border="#2a2f3a",
    text="#e8ebf1", muted="#8d95a5", accent="#5b8def", accent_hover="#7aa3f5", accent_text="#ffffff",
    selection="#25406e", danger="#ef5b5b", ok="#3fcf9a", warn="#f2b640", hover="#252a34", meter_bg="#0c0e12",
)
LIGHT = Palette(
    name="light", bg="#e9ecf1", panel="#ffffff", panel_alt="#f3f5f9", input="#ffffff", border="#d3d9e3",
    text="#1d2330", muted="#657084", accent="#3a74e0", accent_hover="#5b8def", accent_text="#ffffff",
    selection="#cfe0fb", danger="#d94646", ok="#1f9d72", warn="#c98a0b", hover="#e6eaf1", meter_bg="#dfe4ec",
)

PALETTES = {"dark": DARK, "light": LIGHT}

_current: Palette = DARK
_icon_bindings: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def current() -> Palette:
    return _current


def icon(name: str, color: str | None = None) -> QIcon:
    return qta.icon(name, color=color or _current.text, color_disabled=_current.muted)


def bind_icon(widget, name: str, color_attr: str | None = None) -> None:
    """Назначить иконку виджету и обновлять её при смене темы."""
    _icon_bindings[widget] = (name, color_attr)
    _apply_icon(widget)


def _apply_icon(widget) -> None:
    name, color_attr = _icon_bindings[widget]
    color = getattr(_current, color_attr) if color_attr else None
    widget.setIcon(icon(name, color))


_QSS = """
* { font-size: 13px; outline: none; }
QWidget { color: @text@; }
QMainWindow, QDialog { background: @bg@; }
QToolTip { background: @panel_alt@; color: @text@; border: 1px solid @border@; padding: 4px 6px; }

QMenuBar { background: @panel@; border-bottom: 1px solid @border@; padding: 2px 4px; }
QMenuBar::item { padding: 5px 10px; border-radius: 5px; background: transparent; }
QMenuBar::item:selected { background: @hover@; }
QMenu { background: @panel@; border: 1px solid @border@; padding: 5px; border-radius: 8px; }
QMenu::item { padding: 6px 26px 6px 12px; border-radius: 5px; }
QMenu::item:selected { background: @selection@; }
QMenu::item:disabled { color: @muted@; }
QMenu::separator { height: 1px; background: @border@; margin: 5px 8px; }

QDockWidget { titlebar-close-icon: none; titlebar-normal-icon: none; font-weight: 600; }
QDockWidget::title { background: @panel_alt@; padding: 7px 10px; border-bottom: 1px solid @border@; }
QDockWidget > QWidget { background: @panel@; border: 1px solid @border@; border-top: none; }
QMainWindow::separator { background: @bg@; width: 5px; height: 5px; }
QMainWindow::separator:hover { background: @accent@; }

QFrame#Card { background: @panel@; border: 1px solid @border@; border-radius: 10px; }
QFrame#PreviewHost { background: @meter_bg@; border: 1px solid @border@; border-radius: 10px; }
QLabel#Muted, QLabel[muted="true"] { color: @muted@; }
QLabel#Heading { font-size: 15px; font-weight: 700; }
QLabel#Hint { color: @muted@; padding: 18px; }

QPushButton { background: @panel_alt@; border: 1px solid @border@; border-radius: 7px; padding: 6px 12px; }
QPushButton:hover { background: @hover@; border-color: @accent@; }
QPushButton:pressed { background: @selection@; }
QPushButton:disabled { color: @muted@; border-color: @border@; background: @panel@; }
QPushButton:checked { background: @selection@; border-color: @accent@; }
QPushButton#Primary { background: @accent@; border-color: @accent@; color: @accent_text@; font-weight: 600; }
QPushButton#Primary:hover { background: @accent_hover@; }
QPushButton#Danger { background: @danger@; border-color: @danger@; color: #ffffff; font-weight: 600; }
QPushButton#Danger:hover { background: #ff7777; }
QPushButton#Warn { background: @warn@; border-color: @warn@; color: #1b1b1b; font-weight: 600; }
QPushButton#Flat, QToolButton#Flat { background: transparent; border: 1px solid transparent; padding: 4px; }
QPushButton#Flat:hover, QToolButton#Flat:hover { background: @hover@; border-color: @border@; }
QPushButton#Flat:checked, QToolButton#Flat:checked { background: @selection@; }
QToolButton { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px; }
QToolButton:hover { background: @hover@; border-color: @border@; }
QToolButton:checked { background: @selection@; }
QToolButton::menu-indicator { image: none; }

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit {
    background: @input@; border: 1px solid @border@; border-radius: 6px; padding: 5px 8px;
    selection-background-color: @accent@; selection-color: @accent_text@; }
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border-color: @accent@; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url(@arrow_down@); width: 14px; height: 14px; }
QComboBox QAbstractItemView { background: @panel@; border: 1px solid @border@; selection-background-color: @selection@;
                              padding: 4px; outline: none; }
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 18px; border: none; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: url(@arrow_up@); width: 10px; height: 10px; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: url(@arrow_down@); width: 10px; height: 10px; }

QListWidget, QTreeWidget, QTableWidget, QListView { background: @panel@; border: none; alternate-background-color: @panel_alt@; }
QListWidget::item { padding: 6px 8px; border-radius: 6px; margin: 1px 4px; }
QListWidget::item:hover { background: @hover@; }
QListWidget::item:selected { background: @selection@; color: @text@; }
QTableWidget { gridline-color: @border@; }
QHeaderView::section { background: @panel_alt@; border: none; border-bottom: 1px solid @border@; padding: 6px; font-weight: 600; }

QGroupBox { border: 1px solid @border@; border-radius: 9px; margin-top: 14px; padding: 14px 10px 10px 10px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; color: @muted@; }

QTabWidget::pane { border: 1px solid @border@; border-radius: 8px; top: -1px; }
QTabBar::tab { padding: 7px 14px; border: 1px solid transparent; border-top-left-radius: 7px; border-top-right-radius: 7px; }
QTabBar::tab:selected { background: @panel@; border-color: @border@; border-bottom-color: @panel@; }

QCheckBox, QRadioButton { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid @border@; background: @input@; }
QCheckBox::indicator:checked { background: @accent@; border-color: @accent@; image: url(@check@); }
QCheckBox::indicator:hover { border-color: @accent@; }

QSlider::groove:horizontal { height: 5px; background: @border@; border-radius: 2px; }
QSlider::sub-page:horizontal { background: @accent@; border-radius: 2px; }
QSlider::handle:horizontal { background: @text@; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QSlider::handle:horizontal:hover { background: @accent_hover@; }
QSlider#Fader::groove:horizontal { height: 4px; }
QSlider#Fader::handle:horizontal { width: 10px; height: 16px; margin: -7px 0; border-radius: 3px; }

QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: @border@; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: @muted@; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: @border@; border-radius: 4px; min-width: 28px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QStatusBar { background: @panel@; border-top: 1px solid @border@; }
QStatusBar::item { border: none; }
QSplitter::handle { background: @border@; }
QProgressBar { background: @input@; border: 1px solid @border@; border-radius: 5px; text-align: center; }
QProgressBar::chunk { background: @accent@; border-radius: 4px; }
QFrame#Strip { background: @panel_alt@; border: 1px solid @border@; border-radius: 8px; }
QLabel#StatusPill { padding: 2px 10px; border-radius: 10px; background: @panel_alt@; }
"""


def _asset_dir() -> Path:
    path = paths.data_dir() / "theme"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _render_assets(palette: Palette) -> dict[str, str]:
    """QSS умеет только url(файл): отрисовываем нужные значки в PNG один раз на тему."""
    assets = {}
    for key, icon_name, color, size in (
        ("arrow_down", "mdi6.chevron-down", palette.muted, 16),
        ("arrow_up", "mdi6.chevron-up", palette.muted, 16),
        ("check", "mdi6.check-bold", "#ffffff", 16),
    ):
        target = _asset_dir() / f"{key}_{palette.name}.png"
        qta.icon(icon_name, color=color).pixmap(QSize(size, size)).save(str(target), "PNG")
        assets[key] = target.as_posix()
    return assets


def stylesheet(palette: Palette) -> str:
    result = _QSS
    values = dict(palette.__dict__)
    values.update(_render_assets(palette))
    for key, value in values.items():
        result = result.replace(f"@{key}@", str(value))
    return result


def apply(app: QApplication, name: str) -> None:
    global _current
    _current = PALETTES.get(name, DARK)
    app.setStyle("Fusion")
    qpal = QPalette()
    p = _current
    qpal.setColor(QPalette.ColorRole.Window, QColor(p.bg))
    qpal.setColor(QPalette.ColorRole.WindowText, QColor(p.text))
    qpal.setColor(QPalette.ColorRole.Base, QColor(p.input))
    qpal.setColor(QPalette.ColorRole.AlternateBase, QColor(p.panel_alt))
    qpal.setColor(QPalette.ColorRole.Text, QColor(p.text))
    qpal.setColor(QPalette.ColorRole.Button, QColor(p.panel_alt))
    qpal.setColor(QPalette.ColorRole.ButtonText, QColor(p.text))
    qpal.setColor(QPalette.ColorRole.Highlight, QColor(p.accent))
    qpal.setColor(QPalette.ColorRole.HighlightedText, QColor(p.accent_text))
    qpal.setColor(QPalette.ColorRole.ToolTipBase, QColor(p.panel_alt))
    qpal.setColor(QPalette.ColorRole.ToolTipText, QColor(p.text))
    qpal.setColor(QPalette.ColorRole.PlaceholderText, QColor(p.muted))
    app.setPalette(qpal)
    app.setStyleSheet(stylesheet(_current))
    for widget in list(_icon_bindings.keys()):
        try:
            _apply_icon(widget)
        except RuntimeError:  # виджет уже удалён
            pass
