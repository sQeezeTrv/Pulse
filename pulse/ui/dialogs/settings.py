"""Диалог настроек: общие, трансляция, запись, звук, видео, горячие клавиши, о программе."""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QKeySequenceEdit, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
    QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from pulse import APP_NAME, __version__
from pulse.config import AppConfig, DEFAULT_HOTKEYS, EncoderConfig, VideoConfig
from pulse.engine.audio_base import DESKTOP_TYPE, MIC_TYPE
from pulse.engine.outputs import STREAM_PRESETS, list_encoders, rate_controls
from pulse.engine.studio import Studio
from pulse.ui import theme

HOTKEY_TITLES = {
    "toggle_record": "Начать / остановить запись",
    "toggle_stream": "Начать / остановить трансляцию",
    "screenshot": "Снимок программного выхода",
    "fullscreen": "Полноэкранный режим окна",
    "studio_cut": "Переключить на следующую сцену",
}
X264_PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower"]
BASE_RESOLUTIONS = [(3840, 2160), (2560, 1440), (1920, 1080), (1600, 900), (1280, 720), (1024, 576)]
OUTPUT_HEIGHTS = [2160, 1440, 1080, 900, 720, 540, 480, 360]
FPS_VALUES = [24, 25, 30, 48, 50, 60, 120, 144]


def _form(group_title: str | None = None) -> tuple[QWidget, QFormLayout]:
    holder: QWidget = QGroupBox(group_title) if group_title else QWidget()
    form = QFormLayout(holder)
    form.setVerticalSpacing(10)
    form.setHorizontalSpacing(16)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return holder, form


# ----------------------------------------------------------------------
# Редактор кодировщика (общий для записи и трансляции)
# ----------------------------------------------------------------------

class EncoderEditor(QGroupBox):
    def __init__(
        self, title: str, cfg: EncoderConfig, parent=None, *,
        allow_auto: bool = False, engine=None,
    ):
        super().__init__(title, parent)
        self._cfg = cfg
        self._allow_auto = allow_auto
        self._engine = engine
        form = QFormLayout(self)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(16)

        self.video_encoder = QComboBox()
        if self._allow_auto:
            self.video_encoder.addItem("Авто (аппаратный H.264, если доступен; иначе x264)", "auto")
        if engine is None:
            video_encoders = list_encoders(video=True)
            audio_encoders = list_encoders(video=False)
        else:
            catalog = [
                item for item in engine.catalog("encoder")
                if (engine.encoder_caps(item["id"]) & engine.ENCODER_CAP_HIDDEN) == 0
            ]
            video_encoders = [
                (item["id"], item["name"]) for item in catalog
                if int(item["flags"]) == 1
            ]
            audio_encoders = [
                (item["id"], item["name"]) for item in catalog
                if int(item["flags"]) == 0
            ]
        for encoder_id, name in video_encoders:
            self.video_encoder.addItem(name, encoder_id)
        self._select(self.video_encoder, cfg.video_encoder)
        self.rate_control = QComboBox()
        self.bitrate = QSpinBox()
        self.bitrate.setRange(100, 200000)
        self.bitrate.setSuffix(" кбит/с")
        self.bitrate.setSingleStep(500)
        self.quality = QSpinBox()
        self.quality.setRange(0, 51)
        self.keyint = QSpinBox()
        self.keyint.setRange(0, 20)
        self.keyint.setSuffix(" с")
        self.keyint.setSpecialValueText("авто")
        self.preset = QComboBox()
        self.preset.addItems(X264_PRESETS)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("например: bframes=2 scenecut=0")
        self.audio_encoder = QComboBox()
        for encoder_id, name in audio_encoders:
            self.audio_encoder.addItem(name, encoder_id)
        self._select(self.audio_encoder, cfg.audio_encoder)
        self.audio_bitrate = QComboBox()
        for value in (64, 96, 128, 160, 192, 256, 320):
            self.audio_bitrate.addItem(f"{value} кбит/с", value)

        self._rows: dict[str, tuple[QLabel, QWidget]] = {}
        for key, label, widget in (
            ("video_encoder", "Видеокодировщик", self.video_encoder),
            ("rate_control", "Управление битрейтом", self.rate_control),
            ("bitrate", "Битрейт видео", self.bitrate),
            ("quality", "Качество (CRF / CQP)", self.quality),
            ("keyint", "Интервал ключевых кадров", self.keyint),
            ("preset", "Пресет x264", self.preset),
            ("extra", "Параметры x264", self.extra),
            ("audio_encoder", "Аудиокодировщик", self.audio_encoder),
            ("audio_bitrate", "Битрейт звука", self.audio_bitrate),
        ):
            caption = QLabel(label)
            form.addRow(caption, widget)
            self._rows[key] = (caption, widget)

        self.bitrate.setValue(cfg.video_bitrate)
        self.quality.setValue(cfg.quality)
        self.keyint.setValue(cfg.keyint_sec)
        self.preset.setCurrentText(cfg.preset if cfg.preset in X264_PRESETS else "veryfast")
        self.extra.setText(cfg.extra_options)
        index = self.audio_bitrate.findData(cfg.audio_bitrate)
        self.audio_bitrate.setCurrentIndex(index if index >= 0 else 3)
        self.video_encoder.currentIndexChanged.connect(self._reload_rates)
        self.rate_control.currentIndexChanged.connect(self._update_visibility)
        self._reload_rates()

    @staticmethod
    def _select(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _reload_rates(self) -> None:
        encoder_id = self.video_encoder.currentData() or ""
        self.rate_control.blockSignals(True)
        self.rate_control.clear()
        for name in rate_controls(encoder_id):
            self.rate_control.addItem(name, name)
        wanted = self._cfg.rate_control
        index = self.rate_control.findData(wanted)
        self.rate_control.setCurrentIndex(index if index >= 0 else 0)
        self.rate_control.blockSignals(False)
        self._update_visibility()

    def _update_visibility(self) -> None:
        encoder_id = self.video_encoder.currentData() or ""
        control = self.rate_control.currentData()
        x264 = encoder_id == "obs_x264"
        self._show("bitrate", control in ("CBR", "VBR"))
        self._show("quality", control in ("CRF", "CQP"))
        self._show("preset", x264)
        self._show("extra", x264)

    def _show(self, key: str, visible: bool) -> None:
        label, widget = self._rows[key]
        label.setVisible(visible)
        widget.setVisible(visible)

    def apply_to(self, cfg: EncoderConfig) -> None:
        cfg.video_encoder = self.video_encoder.currentData() or cfg.video_encoder
        cfg.rate_control = self.rate_control.currentData() or "CBR"
        cfg.video_bitrate = self.bitrate.value()
        cfg.quality = self.quality.value()
        cfg.keyint_sec = self.keyint.value()
        cfg.preset = self.preset.currentText()
        cfg.extra_options = self.extra.text()
        cfg.audio_encoder = self.audio_encoder.currentData() or cfg.audio_encoder
        cfg.audio_bitrate = int(self.audio_bitrate.currentData() or 160)


# ----------------------------------------------------------------------
# Страницы
# ----------------------------------------------------------------------

class GeneralPage(QWidget):
    def __init__(self, cfg: AppConfig):
        super().__init__()
        self._cfg = cfg
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        box, form = _form("Интерфейс")
        self.theme = QComboBox()
        self.theme.addItem("Тёмная", "dark")
        self.theme.addItem("Светлая", "light")
        self.theme.setCurrentIndex(max(0, self.theme.findData(cfg.general.theme)))
        form.addRow("Тема", self.theme)
        self.confirm = QCheckBox("Спрашивать подтверждение при удалении источников и сцен")
        self.confirm.setChecked(cfg.general.confirm_remove)
        form.addRow(self.confirm)
        outer.addWidget(box)

        preview, pform = _form("Предпросмотр")
        self.fps = QSpinBox()
        self.fps.setRange(5, 120)
        self.fps.setSuffix(" кадр/с")
        self.fps.setValue(cfg.general.preview_fps)
        pform.addRow("Частота обновления", self.fps)
        self.smooth = QCheckBox("Сглаживание при масштабировании")
        self.smooth.setChecked(cfg.general.smooth_preview)
        self.overlay = QCheckBox("Показывать рамки и маркеры выбранного источника")
        self.overlay.setChecked(cfg.general.show_overlay)
        self.snapping = QCheckBox("Привязка к краям и центру холста при перемещении")
        self.snapping.setChecked(cfg.general.snapping)
        self.safe = QCheckBox("Показывать безопасную зону (90% и 80%)")
        self.safe.setChecked(cfg.general.show_safe_area)
        self.stats = QCheckBox("Показывать статистику в строке состояния")
        self.stats.setChecked(cfg.general.show_stats)
        for box_widget in (self.smooth, self.overlay, self.snapping, self.safe, self.stats):
            pform.addRow(box_widget)
        outer.addWidget(preview)
        outer.addStretch(1)

    def apply_to(self, cfg: AppConfig) -> None:
        g = cfg.general
        g.theme = self.theme.currentData()
        g.confirm_remove = self.confirm.isChecked()
        g.preview_fps = self.fps.value()
        g.smooth_preview = self.smooth.isChecked()
        g.show_overlay = self.overlay.isChecked()
        g.snapping = self.snapping.isChecked()
        g.show_safe_area = self.safe.isChecked()
        g.show_stats = self.stats.isChecked()


class StreamPage(QWidget):
    def __init__(self, cfg: AppConfig, engine=None):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        box, form = _form("Сервис RTMP")
        self.preset = QComboBox()
        for key, (title, _url) in STREAM_PRESETS.items():
            self.preset.addItem(title, key)
        self.preset.setCurrentIndex(max(0, self.preset.findData(cfg.stream.preset)))
        self.server = QLineEdit(cfg.stream.server)
        self.key = QLineEdit(cfg.stream.key)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        show = QPushButton("Показать")
        show.setCheckable(True)
        show.toggled.connect(lambda on: self.key.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        key_row.addWidget(show)
        form.addRow("Сервис", self.preset)
        form.addRow("Сервер", self.server)
        form.addRow("Ключ трансляции", key_row)
        self.preset.currentIndexChanged.connect(self._preset_changed)
        outer.addWidget(box)

        reconnect_box, rform = _form("Переподключение")
        self.reconnect = QCheckBox("Автоматически переподключаться при обрыве")
        self.reconnect.setChecked(cfg.stream.reconnect)
        self.delay = QSpinBox()
        self.delay.setRange(1, 600)
        self.delay.setSuffix(" с")
        self.delay.setValue(cfg.stream.retry_delay)
        self.retries = QSpinBox()
        self.retries.setRange(0, 1000)
        self.retries.setValue(cfg.stream.max_retries)
        rform.addRow(self.reconnect)
        rform.addRow("Задержка между попытками", self.delay)
        rform.addRow("Максимум попыток", self.retries)
        outer.addWidget(reconnect_box)

        self.encoder = EncoderEditor(
            "Кодирование трансляции", cfg.stream.encoder,
            allow_auto=True, engine=engine,
        )
        outer.addWidget(self.encoder)
        outer.addStretch(1)

    def _preset_changed(self) -> None:
        url = STREAM_PRESETS.get(self.preset.currentData(), ("", ""))[1]
        if url:
            self.server.setText(url)

    def apply_to(self, cfg: AppConfig) -> None:
        s = cfg.stream
        s.preset = self.preset.currentData()
        s.server = self.server.text().strip()
        s.key = self.key.text().strip()
        s.reconnect = self.reconnect.isChecked()
        s.retry_delay = self.delay.value()
        s.max_retries = self.retries.value()
        self.encoder.apply_to(s.encoder)


class RecordPage(QWidget):
    def __init__(self, cfg: AppConfig, engine=None):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        box, form = _form("Файл записи")
        self.directory = QLineEdit(cfg.record.directory)
        browse = QPushButton("Обзор…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.directory, 1)
        row.addWidget(browse)
        self.filename = QLineEdit(cfg.record.filename)
        self.format = QComboBox()
        for fmt in cfg.record.FORMATS:
            self.format.addItem(fmt.upper(), fmt)
        self.format.setCurrentIndex(max(0, self.format.findData(cfg.record.format)))
        self.example = QLabel()
        self.example.setObjectName("Muted")
        self.filename.textChanged.connect(self._update_example)
        self.format.currentIndexChanged.connect(self._update_example)
        form.addRow("Каталог", row)
        form.addRow("Шаблон имени", self.filename)
        form.addRow("Формат", self.format)
        form.addRow("Пример", self.example)
        hint = QLabel("MKV безопасен при сбоях (файл можно проиграть даже при аварийном завершении). "
                      "MP4 и MOV при сбое могут быть потеряны.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        form.addRow(hint)
        outer.addWidget(box)
        self.encoder = EncoderEditor(
            "Кодирование записи", cfg.record.encoder, engine=engine,
        )
        outer.addWidget(self.encoder)
        outer.addStretch(1)
        self._update_example()

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Каталог записей", self.directory.text())
        if path:
            self.directory.setText(path)

    def _update_example(self) -> None:
        try:
            stem = datetime.now().strftime(self.filename.text() or "%Y-%m-%d %H-%M-%S")
        except ValueError:
            stem = "(неверный шаблон)"
        self.example.setText(f"{stem}.{self.format.currentData()}")

    def apply_to(self, cfg: AppConfig) -> None:
        r = cfg.record
        r.directory = self.directory.text().strip()
        r.filename = self.filename.text().strip()
        r.format = self.format.currentData()
        self.encoder.apply_to(r.encoder)


class AudioPage(QWidget):
    def __init__(self, cfg: AppConfig, engine=None):
        super().__init__()
        if engine is None:
            from pylibobs import audio_monitoring_available, enum_audio_monitoring_devices

            monitoring_available = audio_monitoring_available
            monitoring_devices = lambda: [
                (device.name, device.id) for device in enum_audio_monitoring_devices()
            ]
        else:
            monitoring_available = engine.audio_monitoring_available
            monitoring_devices = engine.audio_monitoring_devices
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        general, form = _form("Общие")
        self.rate = QComboBox()
        self.rate.addItem("44.1 кГц", 44100)
        self.rate.addItem("48 кГц", 48000)
        self.rate.setCurrentIndex(max(0, self.rate.findData(cfg.audio.sample_rate)))
        self.channels = QComboBox()
        self.channels.addItem("Стерео", True)
        self.channels.addItem("Моно", False)
        self.channels.setCurrentIndex(0 if cfg.audio.stereo else 1)
        note = QLabel("Частота и число каналов применяются после перезапуска Pulse.")
        note.setObjectName("Muted")
        form.addRow("Частота дискретизации", self.rate)
        form.addRow("Каналы", self.channels)
        form.addRow(note)
        outer.addWidget(general)

        devices, dform = _form("Глобальные аудиоустройства")
        self.desktop_on = QCheckBox("Звук рабочего стола")
        self.desktop_on.setChecked(cfg.audio.desktop_audio)
        self.desktop_dev = QComboBox()
        self._fill_devices(self.desktop_dev, DESKTOP_TYPE, cfg.audio.desktop_device, engine)
        self.mic_on = QCheckBox("Микрофон")
        self.mic_on.setChecked(cfg.audio.mic_audio)
        self.mic_dev = QComboBox()
        self._fill_devices(self.mic_dev, MIC_TYPE, cfg.audio.mic_device, engine)
        dform.addRow(self.desktop_on, self.desktop_dev)
        dform.addRow(self.mic_on, self.mic_dev)
        outer.addWidget(devices)

        monitor, mform = _form("Мониторинг и индикаторы")
        self.monitor_dev = QComboBox()
        self.monitor_dev.addItem("По умолчанию", ("", "default"))
        try:
            available = monitoring_available()
            monitor_options = monitoring_devices() if available else []
        except Exception:
            monitor_options = []
        for name, device_id in monitor_options:
            self.monitor_dev.addItem(name, (name, device_id))
        for i in range(self.monitor_dev.count()):
            if self.monitor_dev.itemData(i)[1] == cfg.audio.monitoring_device_id:
                self.monitor_dev.setCurrentIndex(i)
        self.peak = QComboBox()
        self.peak.addItem("Пик по выборкам", "sample")
        self.peak.addItem("Истинный пик (true peak)", "true")
        self.peak.setCurrentIndex(max(0, self.peak.findData(cfg.audio.peak_type)))
        self.decay = QSlider(Qt.Orientation.Horizontal)
        self.decay.setRange(5, 100)
        self.decay.setValue(round(cfg.audio.meter_decay))
        self.decay_label = QLabel()
        self.decay.valueChanged.connect(lambda v: self.decay_label.setText(f"{v} дБ/с"))
        self.decay_label.setText(f"{self.decay.value()} дБ/с")
        decay_row = QHBoxLayout()
        decay_row.addWidget(self.decay, 1)
        decay_row.addWidget(self.decay_label)
        mform.addRow("Устройство мониторинга", self.monitor_dev)
        mform.addRow("Тип пика", self.peak)
        mform.addRow("Скорость спада", decay_row)
        outer.addWidget(monitor)
        outer.addStretch(1)

    @staticmethod
    def _fill_devices(combo: QComboBox, type_id: str, current: str, engine=None) -> None:
        combo.addItem("По умолчанию", "default")
        if engine is None:
            from pulse.engine.audio import AudioManager

            devices = AudioManager.input_devices(type_id)
        else:
            try:
                devices = engine.input_devices(type_id)
            except Exception:
                devices = []
        for name, device_id in devices:
            if device_id != "default":
                combo.addItem(name, device_id)
        index = combo.findData(current)
        combo.setCurrentIndex(index if index >= 0 else 0)

    def apply_to(self, cfg: AppConfig) -> None:
        a = cfg.audio
        a.sample_rate = int(self.rate.currentData())
        a.stereo = bool(self.channels.currentData())
        a.desktop_audio = self.desktop_on.isChecked()
        a.desktop_device = self.desktop_dev.currentData() or "default"
        a.mic_audio = self.mic_on.isChecked()
        a.mic_device = self.mic_dev.currentData() or "default"
        name, dev_id = self.monitor_dev.currentData()
        a.monitoring_device_name, a.monitoring_device_id = name, dev_id
        a.peak_type = self.peak.currentData()
        a.meter_decay = float(self.decay.value())


class VideoPage(QWidget):
    def __init__(self, cfg: AppConfig, busy: bool):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        box, form = _form("Холст и вывод")
        self.base = QComboBox()
        self.base.setEditable(True)
        for w, h in BASE_RESOLUTIONS:
            self.base.addItem(f"{w}x{h}", (w, h))
        current = f"{cfg.video.base_width}x{cfg.video.base_height}"
        index = self.base.findText(current)
        if index < 0:
            self.base.addItem(current, (cfg.video.base_width, cfg.video.base_height))
            index = self.base.count() - 1
        self.base.setCurrentIndex(index)
        self.output = QComboBox()
        for h in OUTPUT_HEIGHTS:
            self.output.addItem(f"{h}p", h)
        if self.output.findData(cfg.video.output_height) < 0:
            self.output.addItem(f"{cfg.video.output_height}p", cfg.video.output_height)
        self.output.setCurrentIndex(self.output.findData(cfg.video.output_height))
        self.fps = QComboBox()
        for v in FPS_VALUES:
            self.fps.addItem(f"{v}", v)
        if self.fps.findData(cfg.video.fps) < 0:
            self.fps.addItem(str(cfg.video.fps), cfg.video.fps)
        self.fps.setCurrentIndex(self.fps.findData(cfg.video.fps))
        self.scale = QComboBox()
        for key, title in (("bicubic", "Бикубический (хорошее качество, 16 выборок)"),
                           ("bilinear", "Билинейный (быстро)"), ("lanczos", "Ланцош (лучшее качество, 32 выборки)"),
                           ("area", "Площадь (усреднение)")):
            self.scale.addItem(title, key)
        self.scale.setCurrentIndex(max(0, self.scale.findData(cfg.video.scale_type)))
        form.addRow("Базовое разрешение (холст)", self.base)
        form.addRow("Выходное разрешение", self.output)
        form.addRow("Частота кадров", self.fps)
        form.addRow("Фильтр масштабирования", self.scale)
        outer.addWidget(box)
        note = QLabel("Базовое разрешение — размер холста, в координатах которого расположены источники. "
                      "Выходное разрешение — размер кадра записи и трансляции (пропорции холста сохраняются).")
        note.setWordWrap(True)
        note.setObjectName("Muted")
        outer.addWidget(note)
        if busy:
            warn = QLabel("Идёт запись или трансляция: параметры видео сейчас изменить нельзя.")
            warn.setStyleSheet(f"color:{theme.current().warn}; font-weight:600;")
            outer.addWidget(warn)
            for widget in (self.base, self.output, self.fps, self.scale):
                widget.setEnabled(False)
        outer.addStretch(1)

    def _base_size(self) -> tuple[int, int] | None:
        text = self.base.currentText().lower().replace("×", "x").strip()
        try:
            w, h = (int(part) for part in text.split("x"))
        except ValueError:
            return None
        return (w, h) if w > 0 and h > 0 else None

    def validate(self) -> str | None:
        return None if self._base_size() else "Базовое разрешение должно быть вида 1920x1080."

    def apply_to(self, cfg: AppConfig) -> None:
        size = self._base_size()
        if size is None:
            return
        v: VideoConfig = cfg.video
        v.base_width, v.base_height = size
        v.output_height = min(int(self.output.currentData()), size[1])
        v.fps = int(self.fps.currentData())
        v.scale_type = self.scale.currentData()


class HotkeysPage(QWidget):
    def __init__(self, cfg: AppConfig):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        box, form = _form("Сочетания клавиш окна")
        self.edits: dict[str, QKeySequenceEdit] = {}
        for key, title in HOTKEY_TITLES.items():
            edit = QKeySequenceEdit(QKeySequence(cfg.hotkeys.get(key, DEFAULT_HOTKEYS[key])))
            edit.setMaximumSequenceLength(1)
            self.edits[key] = edit
            form.addRow(title, edit)
        outer.addWidget(box)
        reset = QPushButton("Сбросить по умолчанию")
        reset.clicked.connect(self._reset)
        outer.addWidget(reset, 0, Qt.AlignmentFlag.AlignLeft)
        note = QLabel("Сочетания работают, когда окно Pulse активно. Переключение сцен: Ctrl+1 … Ctrl+9. "
                      "Глобальные горячие клавиши в Wayland недоступны по соображениям безопасности.")
        note.setWordWrap(True)
        note.setObjectName("Muted")
        outer.addWidget(note)
        outer.addStretch(1)

    def _reset(self) -> None:
        for key, edit in self.edits.items():
            edit.setKeySequence(QKeySequence(DEFAULT_HOTKEYS[key]))

    def apply_to(self, cfg: AppConfig) -> None:
        cfg.hotkeys = {key: edit.keySequence().toString() for key, edit in self.edits.items()}


class AboutPage(QWidget):
    def __init__(self, studio: Studio):
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        title = QLabel(f"{APP_NAME} {__version__}")
        title.setObjectName("Heading")
        outer.addWidget(title)
        info = QPlainTextEdit()
        info.setReadOnly(True)
        lines = [
            f"libobs: {studio.runtime.version}",
            f"Выходное разрешение: {studio.runtime.output_size[0]}x{studio.runtime.output_size[1]}",
            f"Холст: {studio.runtime.canvas_size[0]}x{studio.runtime.canvas_size[1]}",
            f"Каталог настроек: {AppConfig.path().parent}",
        ]
        failed = studio.runtime.failed_modules
        if failed:
            lines.append("")
            lines.append("Модули, которые не удалось загрузить (обычно необязательные):")
            lines += [f"  • {name}: {reason}" for name, reason in failed]
        info.setPlainText("\n".join(lines))
        outer.addWidget(info, 1)


# ----------------------------------------------------------------------
# Диалог
# ----------------------------------------------------------------------

class SettingsDialog(QDialog):
    applied = Signal(object)    # AppConfig

    def __init__(self, studio: Studio, parent=None):
        super().__init__(parent)
        self._studio = studio
        self._working = copy.deepcopy(studio.config)
        self.setWindowTitle("Настройки")
        self.resize(820, 640)
        root = QVBoxLayout(self)
        body = QHBoxLayout()
        self.nav = QListWidget()
        self.nav.setFixedWidth(190)
        self.stack = QStackedWidget()
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)

        busy = studio.outputs.is_busy()
        native_engine = getattr(studio.runtime, "native", None)
        self._pages: list[tuple[str, str, QWidget]] = [
            ("Общие", "mdi6.tune-variant", GeneralPage(self._working)),
            ("Трансляция", "mdi6.broadcast", StreamPage(self._working, native_engine)),
            ("Запись", "mdi6.record-rec", RecordPage(self._working, native_engine)),
            ("Звук", "mdi6.volume-high", AudioPage(self._working, native_engine)),
            ("Видео", "mdi6.monitor-screenshot", VideoPage(self._working, busy)),
            ("Горячие клавиши", "mdi6.keyboard-outline", HotkeysPage(self._working)),
            ("О программе", "mdi6.information-outline", AboutPage(studio)),
        ]
        for title, icon_name, page in self._pages:
            item = QListWidgetItem(theme.icon(icon_name), title)
            self.nav.addItem(item)
            for combo in page.findChildren(QComboBox):
                combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                combo.setMinimumContentsLength(12)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Apply
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("ОК")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Apply).setText("Применить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(self._apply)
        root.addWidget(buttons)

    def _collect(self) -> AppConfig | None:
        for _title, _icon, page in self._pages:
            validate: Callable[[], str | None] | None = getattr(page, "validate", None)
            if validate is not None:
                message = validate()
                if message:
                    from PySide6.QtWidgets import QMessageBox
                    QMessageBox.warning(self, "Настройки", message)
                    return None
        for _title, _icon, page in self._pages:
            apply = getattr(page, "apply_to", None)
            if apply is not None:
                apply(self._working)
        return copy.deepcopy(self._working)

    def _apply(self) -> bool:
        config = self._collect()
        if config is None:
            return False
        self.applied.emit(config)
        return True

    def _ok(self) -> None:
        if self._apply():
            self.accept()
