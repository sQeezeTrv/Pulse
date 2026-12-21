from __future__ import annotations
import sys, time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap, QKeySequence, QShortcut
from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QMediaDevices, QWindowCapture
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
    QGroupBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QMessageBox, QPushButton, QProgressBar, QScrollArea, QSlider,
    QSplitter, QVBoxLayout, QWidget, QInputDialog, QFileDialog,
)
from pulse_audio import AudioChannel, device_key
from pulse_settings import PulseSettings

try:
    from pulse_core import CaptureSession
except ImportError as exc:
    raise SystemExit("Ядро Rust не собрано. Выполните: maturin develop --release") from exc

DARK = """
QWidget{background:#171a20;color:#e7eaf0;font-size:13px}
QMainWindow,QDialog{background:#12151a}
QLabel{background:transparent;color:#e7eaf0}
QLabel#MutedText{background:transparent;color:#929ba8}
QFrame#Panel,QGroupBox,QFrame#AudioChannel{background:#20252d;border:1px solid #303844;border-radius:9px}
QPushButton{background:#2b323d;border:1px solid #3a4553;border-radius:6px;padding:7px 10px}
QPushButton#ToolButton{padding:3px 5px;min-width:25px;max-width:32px;min-height:25px;max-height:30px;font-weight:600}
QPushButton:hover{background:#384352}
QPushButton:checked{background:#365b83}
QComboBox,QListWidget,QProgressBar{background:#20252d;border:1px solid #343d49;border-radius:5px;padding:5px}
QListWidget::item{padding:9px;border-radius:5px}
QListWidget::item:selected{background:#31577d}
QProgressBar{padding:0}
QProgressBar::chunk{background:#48b88a;border-radius:4px}
QGroupBox{margin-top:10px;padding:12px;font-weight:600}
QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 5px}
QSlider::groove:horizontal{height:5px;background:#3a4553;border-radius:2px}
QSlider::handle:horizontal{background:#70a9dc;width:13px;margin:-5px 0;border-radius:6px}
"""
LIGHT = """
QWidget{background:#f2f4f7;color:#202630;font-size:13px}
QMainWindow,QDialog{background:#e9edf2}
QLabel{background:transparent;color:#202630}
QLabel#MutedText{background:transparent;color:#687384}
QFrame#Panel,QGroupBox,QFrame#AudioChannel{background:#fff;border:1px solid #d3dae3;border-radius:9px}
QPushButton{background:#e5eaf0;border:1px solid #cbd3dd;border-radius:6px;padding:7px 10px}
QPushButton#ToolButton{padding:3px 5px;min-width:25px;max-width:32px;min-height:25px;max-height:30px;font-weight:600}
QPushButton:hover{background:#d8e0e9}
QPushButton:checked{background:#c8def4}
QComboBox,QListWidget,QProgressBar{background:#fff;border:1px solid #cbd3dd;border-radius:5px;padding:5px}
QListWidget::item{padding:9px;border-radius:5px}
QListWidget::item:selected{background:#c8def4}
QProgressBar{padding:0}
QProgressBar::chunk{background:#29966b;border-radius:4px}
QGroupBox{margin-top:10px;padding:12px;font-weight:600}
QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 5px}
QSlider::groove:horizontal{height:5px;background:#cbd3dd;border-radius:2px}
QSlider::handle:horizontal{background:#477eae;width:13px;margin:-5px 0;border-radius:6px}
"""

class SettingsDialog(QDialog):
    def __init__(self, settings, refresh_rate, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Настройки Pulse")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)

        video = QGroupBox("Предпросмотр")
        vf = QFormLayout(video)
        self.fps = QComboBox()
        values = sorted({15,24,30,45,50,60,75,90,120,144,165,180,200,240})
        values = [v for v in values if v <= max(15, refresh_rate)]
        if refresh_rate not in values:
            values.append(refresh_rate)
        for value in sorted(set(values)):
            self.fps.addItem(f"{value} FPS", value)
        idx = self.fps.findData(settings.preview_fps)
        self.fps.setCurrentIndex(idx if idx >= 0 else self.fps.count()-1)
        vf.addRow("Частота предпросмотра", self.fps)

        self.scaling = QComboBox()
        self.scaling.addItem("Быстрое", False)
        self.scaling.addItem("Плавное", True)
        self.scaling.setCurrentIndex(1 if settings.smooth_scaling else 0)
        vf.addRow("Масштабирование", self.scaling)
        self.show_stats = QComboBox()
        self.show_stats.addItem("Показывать", True)
        self.show_stats.addItem("Скрыть", False)
        self.show_stats.setCurrentIndex(0 if settings.show_stats else 1)
        vf.addRow("Статистика захвата", self.show_stats)
        layout.addWidget(video)

        audio = QGroupBox("Аудио")
        af = QFormLayout(audio)
        self.meter = QComboBox()
        for ms in (25,50,100,200):
            self.meter.addItem(f"{ms} мс", ms)
        idx = self.meter.findData(settings.meter_refresh_ms)
        self.meter.setCurrentIndex(idx if idx >= 0 else 1)
        af.addRow("Обновление индикаторов", self.meter)
        layout.addWidget(audio)

        appearance = QGroupBox("Оформление")
        appf = QFormLayout(appearance)
        self.theme = QComboBox()
        self.theme.addItem("Тёмная", "dark")
        self.theme.addItem("Светлая", "light")
        self.theme.setCurrentIndex(0 if settings.theme == "dark" else 1)
        appf.addRow("Тема", self.theme)
        layout.addWidget(appearance)

        note = QLabel("Предпросмотр опрашивает новые кадры с выбранной частотой. Реальный FPS захвата зависит от композитора и изменения изображения.")
        note.setWordWrap(True)
        note.setObjectName("MutedText")
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def apply_to(self, settings):
        settings.preview_fps = int(self.fps.currentData())
        settings.smooth_scaling = bool(self.scaling.currentData())
        settings.show_stats = bool(self.show_stats.currentData())
        settings.meter_refresh_ms = int(self.meter.currentData())
        settings.theme = str(self.theme.currentData())


class PreviewWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = PulseSettings.load()
        self.setWindowTitle("Pulse Studio")
        self.resize(1500, 900)
        self.setMinimumSize(900, 600)
        self.capture = None
        self.camera = None
        self.camera_session = QMediaCaptureSession(self)
        self.window_capture = None
        self.window_session = None
        self.audio_channels = []
        self.camera_keys = set()
        self.window_keys = set()
        self.last_timestamp = None
        self.capture_fps = self.preview_fps = 0.0
        self.last_age_ms = 0.0
        self.last_received = time.monotonic()
        self.displayed = 0
        self.fps_window = time.monotonic()
        self.dimensions = None
        self.active_kind = None

        self._build_ui()
        self.apply_theme()
        self.capture_timer = QTimer(self)
        self.capture_timer.timeout.connect(self.update_preview)
        self.capture_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.capture_timer.setInterval(max(1, round(1000 / self.settings.preview_fps)))
        self._add_screen()
        self._restore_audio()
        self.capture_timer.start()

    def _build_ui(self):
        root = QWidget()
        main = QVBoxLayout(root)
        main.setContentsMargins(12, 10, 12, 10)
        main.setSpacing(8)

        header = QHBoxLayout()
        brand = QLabel("PULSE")
        brand.setStyleSheet("font-size:22px;font-weight:800;letter-spacing:2px")
        subtitle = QLabel("СТУДИЯ ЗАХВАТА")
        subtitle.setObjectName("MutedText")
        header.addWidget(brand)
        header.addWidget(subtitle)
        header.addStretch(1)
        self.status = QLabel("● ГОТОВО")
        self.status.setObjectName("MutedText")
        header.addWidget(self.status)
        main.addLayout(header)

        # Основная область: слева сцены и источники, справа предпросмотр и микшер.
        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.setChildrenCollapsible(False)

        left_dock = QSplitter(Qt.Orientation.Vertical)
        left_dock.setChildrenCollapsible(False)
        left_dock.setMinimumWidth(235)

        scenes_panel = QFrame()
        scenes_panel.setObjectName("Panel")
        scene_layout = QVBoxLayout(scenes_panel)
        scene_header = QHBoxLayout()
        scene_header.addWidget(QLabel("СЦЕНЫ"))
        scene_header.addStretch(1)
        scene_layout.addLayout(scene_header)
        self.scene_list = QListWidget()
        self.scene_list.currentItemChanged.connect(self.select_scene)
        scene_layout.addWidget(self.scene_list, 1)
        scene_actions = (
            ("＋", "Создать сцену", self.add_scene),
            ("✎", "Переименовать сцену", self.rename_scene),
            ("▣", "Дублировать сцену", self.duplicate_scene),
            ("↑", "Переместить сцену выше", lambda: self.move_scene(-1)),
            ("↓", "Переместить сцену ниже", lambda: self.move_scene(1)),
            ("×", "Удалить сцену", self.remove_scene),
        )
        scene_tools = QHBoxLayout()
        scene_tools.setSpacing(4)
        for label, tooltip, callback in scene_actions:
            button = QPushButton(label)
            button.setObjectName("ToolButton")
            button.setToolTip(tooltip)
            button.setAccessibleName(tooltip)
            button.clicked.connect(callback)
            scene_tools.addWidget(button)
        scene_layout.addLayout(scene_tools)

        sources_panel = QFrame()
        sources_panel.setObjectName("Panel")
        sl = QVBoxLayout(sources_panel)
        source_header = QHBoxLayout()
        source_header.addWidget(QLabel("ИСТОЧНИКИ"))
        source_header.addStretch(1)
        sl.addLayout(source_header)
        self.source_list = QListWidget()
        self.source_list.currentItemChanged.connect(self.select_source)
        sl.addWidget(self.source_list, 1)
        source_buttons = QHBoxLayout()
        add_video = QPushButton("＋")
        add_video.setObjectName("ToolButton")
        add_video.setToolTip("Добавить источник: экран, окно или веб-камера")
        add_video.setAccessibleName("Добавить источник")
        add_video.clicked.connect(self.video_menu)
        remove_video = QPushButton("×")
        remove_video.setObjectName("ToolButton")
        remove_video.setToolTip("Удалить выбранный источник")
        remove_video.setAccessibleName("Удалить источник")
        remove_video.clicked.connect(self.remove_video_source)
        up_video = QPushButton("↑")
        up_video.setObjectName("ToolButton")
        up_video.setToolTip("Переместить источник выше")
        up_video.setAccessibleName("Переместить источник выше")
        up_video.clicked.connect(lambda: self.move_source(-1))
        down_video = QPushButton("↓")
        down_video.setObjectName("ToolButton")
        down_video.setToolTip("Переместить источник ниже")
        down_video.setAccessibleName("Переместить источник ниже")
        down_video.clicked.connect(lambda: self.move_source(1))
        for button in (add_video, remove_video, up_video, down_video):
            source_buttons.addWidget(button)
        sl.addLayout(source_buttons)

        left_dock.addWidget(scenes_panel)
        left_dock.addWidget(sources_panel)
        left_dock.setSizes([220, 340])

        right_side = QSplitter(Qt.Orientation.Vertical)
        right_side.setChildrenCollapsible(False)

        preview_panel = QFrame()
        preview_panel.setObjectName("Panel")
        pl = QVBoxLayout(preview_panel)
        ph = QHBoxLayout()
        ph.addWidget(QLabel("ПРЕДПРОСМОТР"))
        ph.addStretch(1)
        self.resolution = QLabel("Ожидание видео")
        self.resolution.setObjectName("MutedText")
        ph.addWidget(self.resolution)
        pl.addLayout(ph)
        self.preview_layout = QVBoxLayout()
        self.preview_layout.setContentsMargins(0, 0, 0, 0)
        self.preview = QLabel("Запуск захвата экрана…")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(240, 160)
        self.preview.setAutoFillBackground(False)
        self.preview.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.preview.setStyleSheet("background-color: rgba(0,0,0,0); border: none; color: #929ba8;")
        self.camera_preview = QVideoWidget()
        self.window_preview = QVideoWidget()
        self.preview_layout.addWidget(self.preview)
        pl.addLayout(self.preview_layout, 1)
        self.preview_status = QLabel("Захват основного экрана")
        self.preview_status.setObjectName("MutedText")
        pl.addWidget(self.preview_status)

        mixer = QFrame()
        mixer.setObjectName("Panel")
        mixer.setMinimumHeight(150)
        ml = QVBoxLayout(mixer)
        mh = QHBoxLayout()
        mh.addWidget(QLabel("АУДИОМИКШЕР"))
        mh.addStretch(1)
        add_audio = QPushButton("＋ Добавить аудиовход")
        add_audio.setToolTip("Подключить микрофон или другой системный аудиовход")
        add_audio.clicked.connect(self.audio_menu)
        mh.addWidget(add_audio)
        ml.addLayout(mh)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.mixer_body = QWidget()
        self.channels_layout = QVBoxLayout(self.mixer_body)
        self.channels_layout.addStretch(1)
        scroll.setWidget(self.mixer_body)
        ml.addWidget(scroll, 1)
        note = QLabel("Аудиовходы системы. Сведение в общий выход и захват отдельных приложений пока не реализованы.")
        note.setObjectName("MutedText")
        note.setWordWrap(True)
        ml.addWidget(note)

        right_side.addWidget(preview_panel)
        right_side.addWidget(mixer)
        right_side.setSizes([650, 250])
        workspace.addWidget(left_dock)
        workspace.addWidget(right_side)
        workspace.setSizes([320, 1180])
        main.addWidget(workspace, 1)

        footer = QHBoxLayout()
        hint = QLabel("Размер панелей можно менять, перетаскивая разделители.")
        hint.setObjectName("MutedText")
        footer.addWidget(hint)
        footer.addStretch(1)
        screenshot = QPushButton("Снимок")
        screenshot.setToolTip("Сохранить текущий кадр предпросмотра")
        screenshot.clicked.connect(self.save_screenshot)
        footer.addWidget(screenshot)
        fullscreen = QPushButton("⛶ Полный экран")
        fullscreen.setToolTip("Развернуть или свернуть окно")
        fullscreen.clicked.connect(self.toggle_fullscreen)
        footer.addWidget(fullscreen)
        settings_btn = QPushButton("⚙ Настройки")
        settings_btn.setToolTip("Открыть настройки Pulse")
        settings_btn.clicked.connect(self.open_settings)
        footer.addWidget(settings_btn)
        main.addLayout(footer)
        self.setCentralWidget(root)

        self.scenes = list(self.settings.scenes or ["Основная"])
        self.scene_active_source = dict(self.settings.scene_sources)
        for scene in self.scenes:
            self.scene_list.addItem(scene)
        self.scene_list.setCurrentRow(0)
        self._scene_shortcuts = []
        for index in range(9):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda i=index: self.scene_list.setCurrentRow(i)
                                       if i < self.scene_list.count() else None)
            self._scene_shortcuts.append(shortcut)

    def add_scene(self):
        name, ok = QInputDialog.getText(self, "Новая сцена", "Название сцены:")
        name = name.strip()
        if ok and name and name not in self.scenes:
            self.scenes.append(name)
            self.scene_active_source[name] = self._current_source_key()
            self.scene_list.addItem(name)
            self.scene_list.setCurrentRow(len(self.scenes) - 1)
            self._save_scenes()

    def rename_scene(self):
        item = self.scene_list.currentItem()
        if item is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать сцену", "Название:", text=item.text())
        name = name.strip()
        if ok and name and name not in self.scenes:
            old = item.text()
            self.scenes[self.scenes.index(old)] = name
            self.scene_active_source[name] = self.scene_active_source.pop(old, "")
            item.setText(name)
            self._save_scenes()

    def duplicate_scene(self):
        item = self.scene_list.currentItem()
        if item is None:
            return
        base = item.text() + " — копия"
        name, ok = QInputDialog.getText(self, "Копировать сцену", "Название:", text=base)
        name = name.strip()
        if ok and name and name not in self.scenes:
            self.scenes.append(name)
            self.scene_active_source[name] = self.scene_active_source.get(item.text(), self._current_source_key())
            self.scene_list.addItem(name)
            self.scene_list.setCurrentRow(len(self.scenes) - 1)
            self._save_scenes()

    def remove_scene(self):
        if self.scene_list.count() <= 1:
            QMessageBox.information(self, "Сцены", "Нельзя удалить последнюю сцену.")
            return
        row = self.scene_list.currentRow()
        if row >= 0:
            removed = self.scenes.pop(row)
            self.scene_active_source.pop(removed, None)
            self.scene_list.takeItem(row)
            self.scene_list.setCurrentRow(max(0, row - 1))
            self._save_scenes()

    def move_scene(self, offset):
        row = self.scene_list.currentRow()
        target = row + offset
        if row < 0 or target < 0 or target >= self.scene_list.count():
            return
        item = self.scene_list.takeItem(row)
        self.scene_list.insertItem(target, item)
        self.scenes.insert(target, self.scenes.pop(row))
        self.scene_list.setCurrentRow(target)
        self._save_scenes()

    def _current_source_key(self):
        item = self.source_list.currentItem() if hasattr(self, "source_list") else None
        if item is None:
            return ""
        kind, source = item.data(Qt.ItemDataRole.UserRole)
        label = source.description() if source is not None and hasattr(source, "description") else ""
        return f"{kind}:{label}"

    def _save_scenes(self):
        self.settings.scenes = list(self.scenes)
        self.settings.scene_sources = dict(self.scene_active_source)
        self.settings.save()

    def select_scene(self, current, previous):
        if current is None:
            return
        name = current.text()
        self.status.setText("● СЦЕНА: " + name)
        wanted = self.scene_active_source.get(name, "")
        if wanted:
            for row in range(self.source_list.count()):
                candidate = self.source_list.item(row)
                kind, source = candidate.data(Qt.ItemDataRole.UserRole)
                label = source.description() if source is not None and hasattr(source, "description") else ""
                if f"{kind}:{label}" == wanted:
                    self.source_list.setCurrentItem(candidate)
                    break

    def move_source(self, offset):
        row = self.source_list.currentRow()
        target = row + offset
        if row < 0 or target < 0 or target >= self.source_list.count():
            return
        item = self.source_list.takeItem(row)
        self.source_list.insertItem(target, item)
        self.source_list.setCurrentRow(target)

    def save_screenshot(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить снимок", "pulse-preview.png",
                                               "PNG (*.png);;JPEG (*.jpg *.jpeg)")
        if path:
            widget = self.preview_layout.itemAt(0).widget() if self.preview_layout.count() else self.preview
            if not widget.grab().save(path):
                QMessageBox.warning(self, "Снимок", "Не удалось сохранить изображение.")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def refresh_rate(self):
        screen = self.screen() or QApplication.primaryScreen()
        try:
            return max(15, round(screen.refreshRate()))
        except Exception:
            return 60

    def open_settings(self):
        dialog = SettingsDialog(self.settings, self.refresh_rate(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            dialog.apply_to(self.settings)
            self.settings.save()
            self.capture_timer.setInterval(max(1, round(1000 / self.settings.preview_fps)))
            for channel in self.audio_channels:
                channel.set_refresh_interval(self.settings.meter_refresh_ms)
            self.apply_theme()
            self.preview_status.setText("Настройки сохранены")

    def _add_screen(self):
        if any(self.source_list.item(i).data(Qt.ItemDataRole.UserRole)[0] == "screen" for i in range(self.source_list.count())):
            return
        item = QListWidgetItem("▣  Экран · основной")
        item.setData(Qt.ItemDataRole.UserRole, ("screen", None))
        self.source_list.addItem(item)
        self.source_list.setCurrentItem(item)

    def video_menu(self):
        menu = QMenu(self)
        screen = menu.addAction("Экран · основной")
        screen.setEnabled(not any(self.source_list.item(i).data(Qt.ItemDataRole.UserRole)[0] == "screen" for i in range(self.source_list.count())))
        screen.triggered.connect(self._add_screen)
        cameras = menu.addMenu("Веб-камера")
        devices = QMediaDevices.videoInputs()
        if not devices:
            empty = cameras.addAction("Камеры не найдены")
            empty.setEnabled(False)
        for device in devices:
            action = cameras.addAction(device.description())
            action.triggered.connect(lambda checked=False,d=device: self.add_camera(d))
        windows_menu = menu.addMenu("Окно приложения")
        try:
            windows = QWindowCapture.capturableWindows()
        except Exception as exc:
            windows = []
            windows_menu.setToolTip(str(exc))
        if windows:
            for window in windows:
                title = window.description() or "Окно без названия"
                action = windows_menu.addAction("▢  " + title)
                action.triggered.connect(lambda checked=False, w=window: self.add_window(w))
        else:
            empty = windows_menu.addAction("Окна не обнаружены")
            empty.setEnabled(False)
            empty.setToolTip("Qt или графическая платформа не предоставили список доступных окон.")
        sender = self.sender()
        menu.exec(sender.mapToGlobal(sender.rect().bottomLeft()))

    def add_camera(self, device):
        key = device_key(device)
        if key in self.camera_keys:
            return
        self.camera_keys.add(key)
        item = QListWidgetItem("◉  " + device.description())
        item.setData(Qt.ItemDataRole.UserRole, ("camera",device))
        self.source_list.addItem(item)
        self.source_list.setCurrentItem(item)

    def add_window(self, window):
        title = window.description() or "Окно без названия"
        if title in self.window_keys:
            return
        self.window_keys.add(title)
        item = QListWidgetItem("▢  " + title)
        item.setData(Qt.ItemDataRole.UserRole, ("window", window))
        self.source_list.addItem(item)
        self.source_list.setCurrentItem(item)

    def _show_video_widget(self, widget):
        while self.preview_layout.count():
            item = self.preview_layout.takeAt(0)
            old = item.widget()
            if old is not None:
                old.setParent(None)
        self.preview_layout.addWidget(widget)

    def select_source(self, current, previous):
        if current is None:
            return
        kind, source = current.data(Qt.ItemDataRole.UserRole)
        self.active_kind = kind
        scene_item = self.scene_list.currentItem()
        if scene_item is not None:
            self.scene_active_source[scene_item.text()] = self._current_source_key()
            self._save_scenes()
        if kind == "screen":
            self.stop_camera()
            self.stop_window()
            self._start_capture()
            self._show_video_widget(self.preview)
            self.preview_status.setText("Захват основного экрана")
        elif kind == "camera":
            self._stop_capture()
            self.stop_window()
            self.start_camera(source)
        elif kind == "window":
            self._stop_capture()
            self.stop_camera()
            self.start_window(source)

    def start_camera(self, device):
        self.stop_camera()
        try:
            self.camera = QCamera(device,self)
            self.camera_session.setCamera(self.camera)
            self.camera_session.setVideoOutput(self.camera_preview)
            self.camera.errorOccurred.connect(lambda error,message: self.preview_status.setText("Ошибка камеры: "+message))
            self.camera.start()
            self._show_video_widget(self.camera_preview)
            self.preview_status.setText("Камера: "+device.description())
            self.resolution.setText("Предпросмотр камеры")
        except Exception as exc:
            self.preview_status.setText(f"Не удалось запустить камеру: {exc}")

    def stop_camera(self):
        if self.camera is not None:
            self.camera.stop()
            self.camera_session.setCamera(None)
            self.camera = None

    def start_window(self, window):
        self.stop_window()
        try:
            self.window_session = QMediaCaptureSession(self)
            self.window_capture = QWindowCapture(self)
            self.window_capture.setWindow(window)
            self.window_session.setWindowCapture(self.window_capture)
            self.window_session.setVideoOutput(self.window_preview)
            self.window_capture.errorOccurred.connect(lambda error,message: self.preview_status.setText("Ошибка захвата окна: "+message))
            self.window_capture.start()
            self._show_video_widget(self.window_preview)
            self.preview_status.setText("Окно: "+(window.description() or "без названия"))
            self.resolution.setText("Захват окна")
        except Exception as exc:
            self.stop_window()
            self.preview_status.setText("Захват окон недоступен: "+str(exc)+". На Wayland поддержка зависит от Qt/FFmpeg и композитора.")

    def stop_window(self):
        if self.window_capture is not None:
            try:
                self.window_capture.stop()
            except Exception:
                pass
        self.window_capture = None
        self.window_session = None

    def audio_menu(self):
        menu = QMenu(self)
        existing = {channel.key for channel in self.audio_channels}
        devices = [d for d in QMediaDevices.audioInputs() if device_key(d) not in existing]
        if not devices:
            empty = menu.addAction("Нет дополнительных аудиовходов")
            empty.setEnabled(False)
        for device in devices:
            action = menu.addAction(device.description())
            action.triggered.connect(lambda checked=False,d=device: self.add_audio(d))
        sender = self.sender()
        menu.exec(sender.mapToGlobal(sender.rect().bottomLeft()))

    def add_audio(self, device):
        key = device_key(device)
        if any(channel.key == key for channel in self.audio_channels):
            return
        channel = AudioChannel(device,self.settings.meter_refresh_ms,self)
        channel.remove_requested.connect(self.remove_audio)
        self.audio_channels.append(channel)
        self.channels_layout.insertWidget(self.channels_layout.count()-1,channel)
        self.settings.audio_sources = [item.key for item in self.audio_channels]
        self.settings.save()

    def remove_audio(self, channel):
        if channel in self.audio_channels:
            self.audio_channels.remove(channel)
            channel.close()
            channel.deleteLater()
            self.settings.audio_sources = [item.key for item in self.audio_channels]
            self.settings.save()

    def _restore_audio(self):
        wanted = set(self.settings.audio_sources)
        for device in QMediaDevices.audioInputs():
            if device_key(device) in wanted:
                self.add_audio(device)

    def _stop_capture(self):
        if self.capture is not None:
            try:
                self.capture.stop()
            except Exception:
                pass
            self.capture = None

    def _start_capture(self):
        if self.capture is not None:
            return
        try:
            self.capture = CaptureSession()
            self._show_video_widget(self.preview)
        except Exception as exc:
            self.preview.setText("Не удалось запустить захват экрана")
            self.preview_status.setText(str(exc))
            self.capture = None

    def remove_video_source(self):
        item = self.source_list.currentItem()
        if item is None:
            return
        kind, source = item.data(Qt.ItemDataRole.UserRole)
        if kind == "screen":
            self._stop_capture()
        elif kind == "camera":
            self.camera_keys.discard(device_key(source))
            self.stop_camera()
        elif kind == "window":
            self.window_keys.discard(source.description() or "Окно без названия")
            self.stop_window()
        row = self.source_list.row(item)
        self.source_list.takeItem(row)
        if self.source_list.count():
            self.source_list.setCurrentRow(min(row,self.source_list.count()-1))
        else:
            self._add_screen()

    def update_preview(self):
        if self.capture is None or self.active_kind not in (None,"screen"):
            return
        try:
            frame = self.capture.next_frame()
        except Exception as exc:
            self.capture_timer.stop()
            self.preview_status.setText(f"Захват остановлен: {exc}")
            return
        now = time.monotonic()
        if frame is not None:
            if len(frame) == 3:
                width,height,pixels = frame
                timestamp,age = now,0.0
            else:
                width,height,pixels,timestamp,age = frame
            if self.last_timestamp is not None and timestamp > self.last_timestamp:
                instant = 1.0/(timestamp-self.last_timestamp)
                self.capture_fps = instant if not self.capture_fps else self.capture_fps*.75+instant*.25
            self.last_timestamp = timestamp
            self.last_age_ms = age*1000
            self.last_received = now
            image = QImage(pixels,width,height,width*4,QImage.Format.Format_RGBA8888)
            pixmap = QPixmap.fromImage(image)
            mode = Qt.TransformationMode.SmoothTransformation if self.settings.smooth_scaling else Qt.TransformationMode.FastTransformation
            self.preview.setPixmap(pixmap.scaled(self.preview.size(),Qt.AspectRatioMode.KeepAspectRatio,mode))
            self.dimensions = (width,height)
            self.displayed += 1
        elapsed = now-self.fps_window
        if elapsed >= 1:
            self.preview_fps = self.displayed/elapsed
            self.displayed = 0
            self.fps_window = now
        self.resolution.setText(f"{self.dimensions[0]} × {self.dimensions[1]}" if self.dimensions else "Ожидание первого кадра")
        if self.settings.show_stats:
            age_now = self.last_age_ms+(now-self.last_received)*1000
            self.preview_status.setText(f"Захват: {self.capture_fps:.1f} FPS · Интерфейс: {self.preview_fps:.1f} FPS · Возраст кадра: {age_now:.0f} мс")
        else:
            self.preview_status.setText("Захват основного экрана")

    def apply_theme(self):
        QApplication.instance().setStyleSheet(DARK if self.settings.theme == "dark" else LIGHT)

    def closeEvent(self,event):
        self.capture_timer.stop()
        self.stop_camera()
        self.stop_window()
        for channel in self.audio_channels:
            channel.close()
        self._stop_capture()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Pulse")
    app.setOrganizationName("Pulse")
    window = PreviewWindow()
    window.show()
    return app.exec()

if __name__ == "__main__":
    raise SystemExit(main())
