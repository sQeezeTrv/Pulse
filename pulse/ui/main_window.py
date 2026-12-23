"""Главное окно Pulse Studio."""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import psutil
from PySide6.QtCore import QByteArray, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDockWidget, QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from pulse import APP_NAME, __version__, paths
from pulse.config import AppConfig
from pulse.engine.states import STATE_ACTIVE, STATE_IDLE, STATE_RECONNECTING, STATE_STARTING
from pulse.engine.studio import Studio
from pulse.engine.runtime_base import pump_glib_events
from pulse.ui import theme
from pulse.ui.dialogs.audio_dialogs import AdvancedAudioDialog
from pulse.ui.dialogs.settings import SettingsDialog
from pulse.ui.panels.controls import ControlsPanel, TransitionsPanel
from pulse.ui.panels.mixer import MixerPanel
from pulse.ui.panels.scene_panels import ScenesPanel, SourcesPanel
from pulse.ui.preview import PreviewWidget

log = logging.getLogger(__name__)


def format_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class StatusPill(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StatusPill")
        self.hide()

    def show_text(self, text: str, color: str | None = None) -> None:
        self.setText(text)
        style = "" if color is None else f"background:{color}; color:#ffffff; font-weight:600;"
        self.setStyleSheet(style)
        self.show()


class MainWindow(QMainWindow):
    def __init__(self, studio: Studio, app: QApplication):
        super().__init__()
        self.studio = studio
        self.app = app
        self.config: AppConfig = studio.config
        self.scenes = studio.scenes
        self.audio = studio.audio
        self.outputs = studio.outputs
        self._closing = False
        self._process = psutil.Process()
        self._process.cpu_percent(None)
        self._last_stats = 0.0
        self._ui_lag_samples: deque[float] = deque(maxlen=10)
        self._ui_lag_expected_at = time.monotonic() + 0.1

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1000, 640)
        self.resize(1480, 900)
        self.setDockNestingEnabled(True)

        self._build_central()
        self._build_docks()
        self._build_menus()
        self._build_status_bar()
        self._build_shortcuts()
        self._connect_signals()
        self._build_timers()
        self._apply_config_to_ui()
        self._restore_layout()

    # ==================================================================
    # Построение интерфейса
    # ==================================================================

    def _build_central(self) -> None:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(10, 10, 10, 6)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("Программа")
        title.setObjectName("Heading")
        self.canvas_label = QLabel("")
        self.canvas_label.setObjectName("Muted")
        header.addWidget(title)
        header.addSpacing(10)
        header.addWidget(self.canvas_label)
        header.addStretch(1)
        self.overlay_button = QPushButton("Рамки")
        self.overlay_button.setObjectName("Flat")
        self.overlay_button.setCheckable(True)
        self.overlay_button.setToolTip("Показывать рамки и маркеры выбранного источника")
        theme.bind_icon(self.overlay_button, "mdi6.vector-square")
        self.overlay_button.toggled.connect(self._toggle_overlay)
        header.addWidget(self.overlay_button)
        layout.addLayout(header)

        frame = QFrame()
        frame.setObjectName("PreviewHost")
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(0, 0, 0, 0)
        self.preview = PreviewWidget(self.scenes)
        frame_layout.addWidget(self.preview)
        layout.addWidget(frame, 1)
        self.setCentralWidget(host)

    def _dock(self, title: str, widget: QWidget, area: Qt.DockWidgetArea, name: str) -> QDockWidget:
        dock = QDockWidget(title, self)
        dock.setObjectName(name)
        dock.setWidget(widget)
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable | QDockWidget.DockWidgetFeature.DockWidgetFloatable
                         | QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(area, dock)
        return dock

    def _build_docks(self) -> None:
        self.scenes_panel = ScenesPanel(self.studio)
        self.sources_panel = SourcesPanel(self.studio)
        self.mixer_panel = MixerPanel(self.audio)
        self.transitions_panel = TransitionsPanel(self.scenes)
        self.controls_panel = ControlsPanel(self.outputs)
        left, right, bottom = (Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea,
                               Qt.DockWidgetArea.BottomDockWidgetArea)
        self.scenes_dock = self._dock("Сцены", self.scenes_panel, left, "dock_scenes")
        self.sources_dock = self._dock("Источники", self.sources_panel, left, "dock_sources")
        self.mixer_dock = self._dock("Аудиомикшер", self.mixer_panel, bottom, "dock_mixer")
        self.transitions_dock = self._dock("Переходы", self.transitions_panel, right, "dock_transitions")
        self.controls_dock = self._dock("Управление", self.controls_panel, right, "dock_controls")
        self.splitDockWidget(self.scenes_dock, self.sources_dock, Qt.Orientation.Vertical)
        self.splitDockWidget(self.controls_dock, self.transitions_dock, Qt.Orientation.Vertical)
        self._docks = [self.scenes_dock, self.sources_dock, self.mixer_dock, self.transitions_dock, self.controls_dock]
        self._reset_dock_sizes()

    def _reset_dock_sizes(self) -> None:
        for dock in self._docks:
            dock.show()
            dock.setFloating(False)
        self.resizeDocks([self.scenes_dock, self.sources_dock], [220, 380], Qt.Orientation.Vertical)
        self.resizeDocks([self.scenes_dock, self.controls_dock], [300, 280], Qt.Orientation.Horizontal)
        self.resizeDocks([self.controls_dock, self.transitions_dock], [220, 180], Qt.Orientation.Vertical)
        self.resizeDocks([self.mixer_dock], [250], Qt.Orientation.Vertical)

    def _action(self, text: str, handler, shortcut: str | None = None, icon: str | None = None,
                checkable: bool = False) -> QAction:
        action = QAction(text, self)
        if icon:
            action.setIcon(theme.icon(icon))
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.setCheckable(checkable)
        if checkable:
            action.toggled.connect(handler)
        else:
            action.triggered.connect(lambda _checked=False: handler())
        return action

    def _build_menus(self) -> None:
        bar = self.menuBar()
        file_menu = bar.addMenu("&Файл")
        file_menu.addAction(self._action("Настройки…", self.open_settings, "Ctrl+,", "mdi6.cog-outline"))
        self.collections_menu = file_menu.addMenu("Коллекции сцен")
        self.collections_menu.aboutToShow.connect(self._fill_collections_menu)
        file_menu.addSeparator()
        file_menu.addAction(self._action("Показать записи", self.open_recordings_folder, None, "mdi6.folder-open-outline"))
        file_menu.addAction(self._action("Показать файлы настроек", self.open_config_folder, None, "mdi6.folder-cog-outline"))
        file_menu.addSeparator()
        file_menu.addAction(self._action("Выход", self.close, "Ctrl+Q", "mdi6.exit-to-app"))

        edit = bar.addMenu("&Правка")
        edit.addAction(self._action("Свойства источника…", self.sources_panel.open_properties, "Alt+Return",
                                    "mdi6.cog-outline"))
        edit.addAction(self._action("Фильтры источника…", self.sources_panel.open_filters, None, "mdi6.filter-outline"))
        edit.addAction(self._action("Переименовать источник", self.sources_panel.rename_selected, "F2",
                                    "mdi6.pencil-outline"))
        edit.addAction(self._action("Удалить источник", self.sources_panel.remove_selected, None, "mdi6.delete-outline"))
        edit.addSeparator()
        edit.addAction(self._action("Точное преобразование…", self.sources_panel.open_transform, "Ctrl+E",
                                    "mdi6.arrow-expand-all"))

        view = bar.addMenu("&Вид")
        for dock in self._docks:
            view.addAction(dock.toggleViewAction())
        view.addSeparator()
        self.fullscreen_action = self._action("Полноэкранный режим", self.toggle_fullscreen,
                                              self.config.hotkeys["fullscreen"], "mdi6.fullscreen")
        view.addAction(self.fullscreen_action)
        self.safe_action = self._action("Безопасная зона", self._toggle_safe_area, None, None, checkable=True)
        view.addAction(self.safe_action)
        view.addAction(self._action("Сбросить раскладку панелей", self._reset_dock_sizes, None,
                                    "mdi6.view-dashboard-outline"))
        theme_menu = view.addMenu("Тема")
        group = QActionGroup(self)
        self._theme_actions = {}
        for key, title in (("dark", "Тёмная"), ("light", "Светлая")):
            action = QAction(title, self, checkable=True)
            action.triggered.connect(lambda _c=False, k=key: self.set_theme(k))
            group.addAction(action)
            theme_menu.addAction(action)
            self._theme_actions[key] = action

        tools = bar.addMenu("&Инструменты")
        tools.addAction(self._action("Расширенные свойства звука…", lambda: AdvancedAudioDialog(self.audio, self).exec(),
                                     None, "mdi6.tune"))
        help_menu = bar.addMenu("&Справка")
        help_menu.addAction(self._action("О программе", self.show_about, None, "mdi6.information-outline"))

    def _build_status_bar(self) -> None:
        status = self.statusBar()
        status.setSizeGripEnabled(False)
        self.live_pill = StatusPill()
        self.rec_pill = StatusPill()
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("Muted")
        status.addWidget(self.live_pill)
        status.addWidget(self.rec_pill)
        status.addPermanentWidget(self.stats_label)

    def _build_shortcuts(self) -> None:
        self._hotkeys: list[QShortcut] = []
        self._rebind_hotkeys()
        self._scene_shortcuts = []
        for index in range(9):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda i=index: self._select_scene_index(i))
            self._scene_shortcuts.append(shortcut)

    def _rebind_hotkeys(self) -> None:
        for shortcut in self._hotkeys:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._hotkeys.clear()
        actions = {
            "toggle_record": self.toggle_recording,
            "toggle_stream": self.toggle_streaming,
            "screenshot": self.save_screenshot,
            "studio_cut": self._next_scene,
        }
        for key, handler in actions.items():
            sequence = self.config.hotkeys.get(key, "")
            if sequence:
                shortcut = QShortcut(QKeySequence(sequence), self)
                shortcut.activated.connect(handler)
                self._hotkeys.append(shortcut)
        if hasattr(self, "fullscreen_action"):
            self.fullscreen_action.setShortcut(QKeySequence(self.config.hotkeys.get("fullscreen", "")))

    def _connect_signals(self) -> None:
        self.controls_panel.toggle_record.connect(self.toggle_recording)
        self.controls_panel.toggle_stream.connect(self.toggle_streaming)
        self.controls_panel.screenshot.connect(self.save_screenshot)
        self.controls_panel.open_settings.connect(self.open_settings)
        self.preview.delete_requested.connect(self.sources_panel.remove_selected)
        self.preview.properties_requested.connect(self.sources_panel.open_properties)
        self.preview.context_menu_requested.connect(self._preview_menu)
        self.outputs.finished.connect(self._output_finished)
        self.outputs.state_changed.connect(lambda *_a: self._update_pills())
        self.studio.error.connect(self._show_error)
        self.studio.notice.connect(lambda text: self.statusBar().showMessage(text, 6000))
        self.studio.video_reset.connect(self._video_reset)
        self.studio.collection_changed.connect(self._collection_changed)
        self.scenes.changed.connect(self._schedule_save)
        self.audio.changed.connect(self._schedule_save)

    def _build_timers(self) -> None:
        def timer(interval: int, handler, precise: bool = False) -> QTimer:
            t = QTimer(self)
            if precise:
                t.setTimerType(Qt.TimerType.PreciseTimer)
            t.setInterval(interval)
            t.timeout.connect(handler)
            t.start()
            return t

        self.preview_timer = timer(33, self._pull_frame, True)
        self.mixer_timer = timer(40, self.mixer_panel.tick)
        self.glib_timer = timer(16, pump_glib_events)
        self.outputs_timer = timer(400, self._tick_outputs)
        self.ui_lag_timer = timer(100, self._sample_ui_lag, True)
        self.pending_timer = timer(250, self.scenes.poll_pending)
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(1200)
        self.save_timer.timeout.connect(self.studio.save_collection)

    # ==================================================================
    # Применение настроек к интерфейсу
    # ==================================================================

    def _apply_config_to_ui(self) -> None:
        general = self.config.general
        self.preview.configure(general.smooth_preview, general.show_overlay, general.snapping, general.show_safe_area)
        self.preview_timer.setInterval(max(1, round(1000 / general.preview_fps)))
        self.mixer_panel.set_decay(self.config.audio.meter_decay)
        for key, action in self._theme_actions.items():
            action.setChecked(key == general.theme)
        self.overlay_button.blockSignals(True)
        self.overlay_button.setChecked(general.show_overlay)
        self.overlay_button.blockSignals(False)
        self.safe_action.blockSignals(True)
        self.safe_action.setChecked(general.show_safe_area)
        self.safe_action.blockSignals(False)
        self.stats_label.setVisible(general.show_stats)
        self._update_canvas_label()

    def _update_canvas_label(self) -> None:
        cw, ch = self.studio.runtime.canvas_size
        ow, oh = self.studio.runtime.output_size
        self.canvas_label.setText(f"холст {cw}×{ch} · вывод {ow}×{oh} · {self.config.video.fps} FPS")

    def _video_reset(self) -> None:
        self.preview.update()
        self._update_canvas_label()

    def _collection_changed(self) -> None:
        self.setWindowTitle(f"{APP_NAME} — {self.studio.collection_name}")
        self.scenes_panel.refresh()
        self.sources_panel.refresh()

    def set_theme(self, name: str) -> None:
        self.config.general.theme = name
        theme.apply(self.app, name)
        self.sources_panel.retheme()
        self.mixer_panel.retheme()
        self.scenes_panel.refresh()
        self.preview.update()
        self._theme_actions[name].setChecked(True)
        self.config.save()

    def _toggle_overlay(self, enabled: bool) -> None:
        self.config.general.show_overlay = enabled
        self.preview.set_overlay(enabled)

    def _toggle_safe_area(self, enabled: bool) -> None:
        general = self.config.general
        general.show_safe_area = enabled
        self.preview.configure(general.smooth_preview, general.show_overlay, general.snapping, enabled)

    # ==================================================================
    # Таймеры
    # ==================================================================

    def _pull_frame(self) -> None:
        frame = self.studio.runtime.take_frame()
        if frame is not None:
            self.preview.set_frame(frame)

    def _sample_ui_lag(self) -> None:
        """Measure Qt event-loop stalls using a 100 ms heartbeat."""
        now = time.monotonic()
        self._ui_lag_samples.append(max(0.0, (now - self._ui_lag_expected_at) * 1000.0))
        self._ui_lag_expected_at = now + 0.1

    def _tick_outputs(self) -> None:
        self.outputs.tick()
        self._update_pills()
        now = time.monotonic()
        if now - self._last_stats >= 1.0:
            self._last_stats = now
            self._update_stats()

    def _update_pills(self) -> None:
        pal = theme.current()
        stream = self.outputs.stats("stream")
        if stream.state == STATE_IDLE:
            self.live_pill.hide()
        else:
            if stream.state == STATE_ACTIVE:
                text = (f"● В ЭФИРЕ {format_duration(stream.seconds)} · {stream.kbps:.0f} кбит/с · "
                        f"потеряно {stream.dropped}")
                self.live_pill.show_text(text, pal.danger)
            elif stream.state == STATE_RECONNECTING:
                self.live_pill.show_text("Переподключение к серверу…", pal.warn)
            else:
                self.live_pill.show_text("Подключение…" if stream.state == STATE_STARTING else "Остановка…", pal.warn)
        record = self.outputs.stats("record")
        if record.state == STATE_IDLE:
            self.rec_pill.hide()
        elif record.state == STATE_ACTIVE:
            self.rec_pill.show_text(f"● ЗАПИСЬ {format_duration(record.seconds)} · {record.kbps:.0f} кбит/с", pal.danger)
        else:
            self.rec_pill.show_text("Запуск записи…" if record.state == STATE_STARTING else "Завершение записи…", pal.warn)

    def _update_stats(self) -> None:
        stats = self.studio.runtime.stats()
        try:
            # psutil reports process CPU against one logical core (so it can exceed 100%).
            # Normalize to total machine capacity to match system-monitor percentages.
            logical_cpus = max(1, psutil.cpu_count(logical=True) or 1)
            cpu = self._process.cpu_percent(None) / logical_cpus
            ram = self._process.memory_info().rss / (1024 * 1024)
        except psutil.Error:
            cpu, ram = 0.0, 0.0
        parts = [
            f"CPU {cpu:.0f}%",
            f"ОЗУ {ram:.0f} МБ",
            f"рендер {stats.fps:.1f} FPS / {stats.frame_time_ms:.1f} мс / лаг {stats.lagged_frames}",
            (f"GUI event loop {self._ui_lag_samples[-1]:.0f} мс / пик "
             f"{max(self._ui_lag_samples, default=0.0):.0f} мс"),
            (f"предпросмотр {stats.preview_fps:.1f} → {stats.preview_display_fps:.1f} FPS · "
             f"{stats.preview_mb_s:.0f} МБ/с буферов · drop {stats.preview_dropped}" +
             (f" · кадр {stats.preview_age_ms:.0f} мс назад"
              if stats.preview_age_ms is not None else " · нет кадров")),
        ]
        stream = self.outputs.stats("stream")
        if stream.state != STATE_IDLE:
            parts.append(
                f"эфир: потеряно {stream.dropped}/{stream.total_frames} "
                f"({stream.dropped_percent:.2f}%) · congestion {stream.congestion:.1f}% · "
                f"{stream.kbps:.0f} кбит/с"
            )
        record = self.outputs.stats("record")
        if record.state != STATE_IDLE:
            parts.append(f"запись: потеряно {record.dropped}/{record.total_frames}")
        self.stats_label.setText("   ·   ".join(parts))

    # ==================================================================
    # Запись и трансляция
    # ==================================================================

    def toggle_recording(self) -> None:
        state = self.outputs.state("record")
        if state == STATE_IDLE:
            self.outputs.start_recording()
        elif state in (STATE_ACTIVE, STATE_STARTING):
            self.outputs.stop("record")

    def toggle_streaming(self) -> None:
        state = self.outputs.state("stream")
        if state == STATE_IDLE:
            self.outputs.start_streaming()
        elif state in (STATE_ACTIVE, STATE_STARTING, STATE_RECONNECTING):
            answer = QMessageBox.question(self, "Трансляция", "Остановить трансляцию?")
            if answer == QMessageBox.StandardButton.Yes:
                self.outputs.stop("stream")

    def _output_finished(self, kind: str, path: str, error: str) -> None:
        if error:
            title = "Запись" if kind == "record" else "Трансляция"
            QMessageBox.warning(self, title, f"Завершено с ошибкой:\n{error}")
        elif kind == "record" and path:
            self.statusBar().showMessage(f"Запись сохранена: {path}", 10000)

    def open_recordings_folder(self) -> None:
        folder = Path(self.config.record.directory).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def open_config_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.config_dir())))

    def save_screenshot(self) -> None:
        image = self.preview.last_image()
        if image is None:
            self.statusBar().showMessage("Кадр ещё не получен.", 4000)
            return
        folder = paths.default_pictures_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"Pulse {datetime.now():%Y-%m-%d %H-%M-%S}.png"
        if image.save(str(path)):
            self.statusBar().showMessage(f"Снимок сохранён: {path}", 8000)
        else:
            self._show_error("Не удалось сохранить снимок.")

    # ==================================================================
    # Диалоги и меню
    # ==================================================================

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.studio, self)
        dialog.applied.connect(self._settings_applied)
        dialog.exec()

    def _settings_applied(self, new_config: AppConfig) -> None:
        theme_changed = new_config.general.theme != self.config.general.theme
        notes = self.studio.apply_settings(new_config)
        self._apply_config_to_ui()
        self._rebind_hotkeys()
        if theme_changed:
            self.set_theme(self.config.general.theme)
        if notes:
            QMessageBox.information(self, "Настройки", "\n\n".join(notes))
        else:
            self.statusBar().showMessage("Настройки применены", 4000)

    def _preview_menu(self, ref, global_pos) -> None:
        menu = self.sources_panel.build_item_menu(ref, self) if ref is not None else self.sources_panel.build_add_menu(self)
        menu.exec(global_pos)
        menu.deleteLater()  # замыкания меню держат ссылки на элементы сцены

    def _fill_collections_menu(self) -> None:
        menu = self.collections_menu
        menu.clear()
        menu.addAction(theme.icon("mdi6.plus"), "Новая…", self._new_collection)
        menu.addAction(theme.icon("mdi6.import"), "Импорт…", self._import_collection)
        menu.addAction(theme.icon("mdi6.export"), "Экспорт…", self._export_collection)
        menu.addSeparator()
        group = QActionGroup(menu)
        for name in self.studio.list_collections():
            action = QAction(name, menu, checkable=True)
            action.setChecked(name == self.studio.collection_name)
            action.triggered.connect(lambda _c=False, n=name: self.studio.switch_collection(n))
            group.addAction(action)
            menu.addAction(action)
        remove = menu.addMenu("Удалить")
        for name in self.studio.list_collections():
            if name != self.studio.collection_name:
                remove.addAction(name, lambda n=name: self._delete_collection(n))
        remove.setEnabled(not remove.isEmpty())

    def _new_collection(self) -> None:
        name, ok = QInputDialog.getText(self, "Новая коллекция сцен", "Название:")
        if ok and name.strip():
            self.studio.new_collection(name)

    def _delete_collection(self, name: str) -> None:
        answer = QMessageBox.question(self, "Удаление", f"Удалить коллекцию «{name}»?")
        if answer == QMessageBox.StandardButton.Yes:
            self.studio.delete_collection(name)

    def _import_collection(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт коллекции сцен", "", "Коллекции Pulse (*.json)")
        if path:
            self.studio.import_collection(Path(path))

    def _export_collection(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт коллекции сцен", f"{self.studio.collection_name}.json",
                                              "Коллекции Pulse (*.json)")
        if path:
            self.studio.export_collection(Path(path))

    def show_about(self) -> None:
        backend = (
            "Pulse VideoEngine (C)"
            if getattr(self.studio.runtime, "native", None) is not None
            else "Python backend (pylibobs)"
        )
        QMessageBox.about(
            self, f"О программе {APP_NAME}",
            f"<h3>{APP_NAME} {__version__}</h3>"
            f"<p>Студия захвата и трансляции на PySide6.<br>Ядро: libobs {self.studio.runtime.version}.</p>"
            f"<p>Backend: {backend}.</p>",
        )

    def _show_error(self, message: str) -> None:
        QMessageBox.warning(self, APP_NAME, message)

    # ==================================================================
    # Сцены и окно
    # ==================================================================

    def _select_scene_index(self, index: int) -> None:
        names = self.scenes.scene_names()
        if index < len(names):
            self.scenes.switch_scene(names[index])

    def _next_scene(self) -> None:
        names = self.scenes.scene_names()
        if len(names) < 2 or self.scenes.current_scene is None:
            return
        position = (names.index(self.scenes.current_scene) + 1) % len(names)
        self.scenes.switch_scene(names[position])

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def _schedule_save(self) -> None:
        self.save_timer.start()

    # ==================================================================
    # Раскладка и закрытие
    # ==================================================================

    def _restore_layout(self) -> None:
        ui = self.config.ui
        if ui.geometry:
            self.restoreGeometry(QByteArray.fromHex(ui.geometry.encode()))
        if ui.window_state:
            self.restoreState(QByteArray.fromHex(ui.window_state.encode()))
        self.setWindowTitle(f"{APP_NAME} — {self.studio.collection_name}")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.outputs.is_busy():
            answer = QMessageBox.question(self, "Выход", "Идёт запись или трансляция. Остановить и выйти?")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._closing = True
        for timer in (self.preview_timer, self.mixer_timer, self.glib_timer, self.outputs_timer,
                      self.ui_lag_timer, self.pending_timer, self.save_timer):
            timer.stop()
        ui = self.config.ui
        ui.geometry = bytes(self.saveGeometry().toHex()).decode()
        ui.window_state = bytes(self.saveState().toHex()).decode()
        self.config.save()
        event.accept()
