"""Cửa sổ chính, bố cục như bản Mac (ContentView.swift): cột cài đặt bên trái, khu lồng tiếng bên phải.

Quy tắc luồng: chỉ nối tín hiệu của controller / bridge vào method của QWidget (không dùng lambda) để Qt tự
chuyển về luồng giao diện. Việc chạy lâu (quét mạng, thử dịch) chạy luồng nền rồi gọi lại qua `self.c.post(fn)`.
"""
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QIcon, QStandardItemModel
from PySide6.QtWidgets import (QStyledItemDelegate, QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSlider,
                               QVBoxLayout, QWidget)

from . import cleanup, remote, remote_lm, resources, sub_style
from .controller import Controller, debug_log
from .cue_actions import CueActions
from .cues import PENDING, SKIPPED
from .matte_controls import MatteControls
from .models import API_PROVIDERS, APP_NAME, COMPUTE, LANGUAGES, LOCAL_MODELS, OVERFLOW, SPEECH_ENGINES, TIERS, VERSION
from .project_actions import ProjectActions
from .servers import is_installed as llm_installed
from .settings import Settings, cache_dir
from .setup_manager import ITEMS, fmt_bytes
from .setup_manager import is_installed as item_installed
from .textutil import time_short
from .transport import TransportBar
from .ui_setup import SetupDialog
from .ui_widgets import Card, FlowLayout, SegmentedControl, ToggleSwitch, footnote, section
from .url_extract import extract_srt_from_url
from .voices import WindowsSynth
from .yt_preview import YtPreview, video_url

MARK_ROLE = Qt.UserRole + 1   # "speak" = câu đang đọc, "tr" = câu đang dịch


class CueDelegate(QStyledItemDelegate):
    """Tô câu đang đọc / đang dịch. Bảng màu (QSS ::item) che mất setBackground nên phải tự vẽ."""

    def paint(self, painter, option, index):
        mark = index.data(MARK_ROLE)
        if mark:
            r = option.rect
            painter.save()
            if mark == "speak":
                painter.fillRect(r, QColor(0, 0, 0, 235))   # nền đen, không chói
                painter.fillRect(QRect(r.left(), r.top(), 5, r.height()), QColor(240, 162, 74))   # vạch cam bên trái
            else:
                painter.fillRect(r, QColor(66, 165, 245, 28))
                painter.fillRect(QRect(r.left(), r.top(), 3, r.height()), QColor(66, 165, 245, 160))
            painter.restore()
        super().paint(painter, option, index)

IS_WINDOWS = sys.platform == "win32"


def open_path(p: Path):
    if IS_WINDOWS:
        os.startfile(p)   # noqa: S606
    else:
        subprocess.Popen(["open", str(p)])


def extension_dir() -> Path:
    """Thư mục extension Chrome đi kèm app (dùng chung với bản Mac, không sửa)."""
    p = resources.path("HDS-Play")
    if p.exists():
        return p
    return Path(__file__).resolve().parent.parent / "HDS-Play"   # chạy từ mã nguồn


def dir_bytes(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total


def ask(parent, title: str, text: str, yes: str, no: str = "Không") -> bool:
    """Hỏi có / không với nút chữ tiếng Việt (QMessageBox mặc định hiện "Yes / No" tiếng Anh)."""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    yes_btn = box.addButton(yes, QMessageBox.AcceptRole)
    no_btn = box.addButton(no, QMessageBox.RejectRole)
    box.setDefaultButton(no_btn)
    box.exec()
    return box.clickedButton() is yes_btn


def _relook(w):
    w.style().unpolish(w)
    w.style().polish(w)


class LabeledSlider(QWidget):
    """Thanh trượt có nhãn giá trị bên phải. Giá trị thật = vị trí / scale."""

    def __init__(self, lo: float, hi: float, step: float, fmt, on_change):
        super().__init__()
        self.scale = round(1 / step)
        self.fmt = fmt
        self.on_change = on_change
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(round(lo * self.scale), round(hi * self.scale))
        self.value_label = QLabel()
        self.value_label.setObjectName("value")
        self.value_label.setMinimumWidth(52)
        self.value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.value_label)
        self.slider.valueChanged.connect(self._changed)

    def set_value(self, v: float):
        self.slider.blockSignals(True)
        self.slider.setValue(round(v * self.scale))
        self.slider.blockSignals(False)
        self.value_label.setText(self.fmt(v))

    def _changed(self, raw: int):
        v = raw / self.scale
        self.value_label.setText(self.fmt(v))
        self.on_change(v)


class MainWindow(CueActions, ProjectActions, QMainWindow):

    def __init__(self, auto_install: list[str] | None = None):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {VERSION}")
        icon = resources.path("icon.png")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.resize(1240, 820)
        self.setMinimumSize(980, 640)

        self.s = Settings.load()
        self.c = Controller(self.s)
        self.transports: list[TransportBar] = []
        self._cue_count = -1
        self._cues_dirty = True
        self._last_speaking = None
        self._lan_models: list[str] = []
        self._building = True    # đang dựng giao diện: chưa ghi cài đặt
        self._remote_scanning = False
        self._remote_voice_sig = None
        self._say_edit = None   # ô sửa cách đọc đang mở trong danh sách
        self._pasting = False   # đang mở khung dán phụ đề khác
        self._filter_active = False
        self._bar_duration = 0.0      # độ dài lúc các vết cắt được đặt
        self._bar_store = None        # video_id mà các vết cắt trên timeline đang thuộc về
        self._pause_why: str | None = None   # ai tạm dừng quay: user | ad | seg | hold
        self._save_thread: threading.Thread | None = None   # đang ghép file vừa quay xong

        root = QWidget()
        root.setObjectName("page")
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        from PySide6.QtWidgets import QSplitter, QTabWidget
        from .video_editor_tab import VideoEditorTab

        self.main_tabs = QTabWidget()
        self.main_tabs.setDocumentMode(True)
        self.main_tabs.tabBar().setDrawBase(False)
        self.main_tabs.setStyleSheet(
            "QTabWidget::pane { border: none; background: transparent; }"
            "QTabBar::tab { background: #141925; color: #94a3b8; padding: 8px 18px;"
            " border: 1px solid #262f42; border-bottom: none; border-top-left-radius: 8px;"
            " border-top-right-radius: 8px; margin-right: 4px; font-weight: 600; font-size: 13px; }"
            "QTabBar::tab:selected { background: #1e293b; color: #f8fafc; border-color: #38bdf8; }"
            "QTabBar::tab:hover { color: #e2e8f0; }"
        )
        self.main_tabs.addTab(self._build_main(), "🎙 Lồng tiếng")
        self.video_editor_tab = VideoEditorTab(
            Path(self.c.s.data) / "recordings",
            get_cues=lambda: (self.c.store.cues if self.c.store is not None else None),
        )
        from .command_bar import CommandBar
        from .edit_commands import EditCommands
        self.edit_command_bar = CommandBar(self, EditCommands(self, self.video_editor_tab), "bỏ đoạn từ 1:30 tới 2:05, khung dọc nền mờ…")
        self.video_editor_tab.command_slot.addWidget(self.edit_command_bar)
        self.main_tabs.addTab(self.video_editor_tab, "🎬 Cắt && Xuất video")
        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        self.main_splitter.setHandleWidth(5)
        self.main_splitter.setStyleSheet(
            "QSplitter::handle { background: #1f2737; }"
            "QSplitter::handle:hover { background: #38bdf8; }"
        )
        self.sidebar_widget = self._build_sidebar()
        self.main_splitter.addWidget(self.sidebar_widget)
        self.main_splitter.addWidget(self.main_tabs)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setSizes([420, 1200])
        self.main_tabs.currentChanged.connect(self._on_tab)
        h.addWidget(self.main_splitter, 1)
        self.setCentralWidget(root)

        c = self.c
        c.status_changed.connect(self._on_status)
        c.cues_changed.connect(self._on_cues_changed)
        c.changed.connect(self._on_changed)
        c.link_changed.connect(self._on_link_changed)
        c.bridge.pair_request.connect(self._on_pair_request)
        c.bridge.sockets_changed.connect(self._on_sockets)
        c.bridge.error.connect(self._on_bridge_error)
        if c.bridge.last_error:
            self._on_bridge_error(c.bridge.last_error)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_live)
        self._timer.start(200)

        self._load_settings_into_ui()
        self._refresh_ext()   # hiện trạng thái ghép đôi ngay lúc mở app (trước đây để trống tới khi có sự kiện)
        self._on_status(c.status)
        self._on_cues_changed()
        roots = self.s.data_roots()
        if auto_install:
            # Lúc cài app người dùng đã tích "Tải model dịch và giọng đọc": tự mở trang cài và tải luôn
            # (mục nào đã có, kể cả dùng chung của TA-LiveSub, thì bỏ qua).
            self.s.setup_prompted = True
            self.s.save()
            if any(not item_installed(k, roots) for k in auto_install if k in ITEMS):
                QTimer.singleShot(600, lambda: self.open_setup(auto_install))
        elif not self.s.setup_prompted and not any(item_installed(k, roots) for k in ITEMS):
            self.s.setup_prompted = True
            self.s.save()
            QTimer.singleShot(400, self.open_setup)

    # ================================================================== cột trái: cài đặt
    def _make_preview(self):
        self.preview = YtPreview(Path(self.s.data) / "cache" / "preview")

    def _build_sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setMinimumWidth(400)
        outer = QVBoxLayout(side)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(16, 20, 16, 24)
        lay.setSpacing(0)
        scroll.setWidget(inner)

        eyebrow = QLabel("HDS-PLAY")
        eyebrow.setObjectName("eyebrow")
        title = QLabel("Cài đặt")
        title.setObjectName("largeTitle")
        lay.addWidget(eyebrow)

        threading.Thread(target=lambda d=Path(self.s.data): cleanup.remove(cleanup.broken_leftovers(d)), daemon=True).start()
        self.preview.open_requested.connect(self._open_current_yt_url)
        lay.addSpacing(10)
        lay.addWidget(self.preview)
        self.left_transport = self._transport_bar(stacked=True)     # cùng chức năng với thanh trên timeline
        lay.addWidget(self.left_transport)
        lay.addSpacing(4)

        # Trạng thái lồng tiếng & thống kê dịch (chuyển sang ngay dưới màn chiếu YouTube bên trái)
        self.status_label = QLabel()
        self.status_label.setObjectName("status")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.stats_label = QLabel()
        self.stats_label.setObjectName("caption")
        self.stats_label.setWordWrap(True)
        lay.addWidget(self.status_label)
        lay.addWidget(self.stats_label)
        title.setStyleSheet("margin-top: 10px;")
        lay.addWidget(title)

        # ---------------------------------------------------- Dịch và đọc trên (bản 3.0)
        lay.addWidget(section("Dịch và đọc trên"))
        card = Card()
        self.compute = SegmentedControl([(v, k) for k, v in COMPUTE.items()])
        self.compute.changed.connect(self._compute_changed)
        card.add_row(None, self.compute)
        self.remote_status = QLabel()
        self.remote_status.setWordWrap(True)
        self.remote_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.row_remote_status = card.add_row(None, self.remote_status)
        self.remote_host = QLineEdit()
        self.remote_host.setPlaceholderText("IP máy chạy TA-LiveSub Server, ví dụ 192.168.1.20")
        self.remote_host.editingFinished.connect(self._remote_host_done)
        self.remote_scan_btn = QPushButton("Tìm máy")
        self.remote_scan_btn.setToolTip("Tìm máy chạy TA-LiveSub Server trong mạng nhà (cổng 8765)")
        self.remote_scan_btn.clicked.connect(self._remote_scan)
        w = QWidget()
        wl = QHBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.remote_host, 1)
        wl.addWidget(self.remote_scan_btn)
        self.row_remote_host = card.add_row("Địa chỉ", w, stacked=True)
        self.remote_found = QComboBox()
        self.remote_found.activated.connect(self._remote_pick_found)
        self.row_remote_found = card.add_row("Máy tìm thấy", self.remote_found)
        self.compute_card = card
        lay.addWidget(card)
        lay.addWidget(footnote(
            "Máy ngoài: máy khác trong mạng nhà chạy TA-LiveSub Server (bản 1.2 trở lên) làm phần nặng: model dịch "
            "và giọng đọc. Máy này chỉ nhận phụ đề, phát giọng và hạ tiếng video → nhẹ hơn khi vừa xem vừa làm việc "
            "khác. Mất kết nối giữa chừng: giọng tạm đọc trên máy này và app tự nối lại."))

        # ---------------------------------------------------- Âm lượng & tốc độ
        lay.addWidget(section("Âm lượng & tốc độ"))
        card = Card()
        self.vol = LabeledSlider(0, 2, 0.01, lambda v: f"{round(v * 100)}%", lambda v: self._set("volume", v))
        self.duck = LabeledSlider(0, 1, 0.01, lambda v: f"{round(v * 100)}%", lambda v: self._set("duck_volume", v))
        self.speed = LabeledSlider(0.8, 1.4, 0.05, lambda v: f"×{v:.2f}", lambda v: self._set("speed", v))
        card.add_row("Giọng đọc", self.vol, stacked=True)
        card.add_row("Video gốc khi đang đọc", self.duck, stacked=True)
        self.duck_always = ToggleSwitch()
        self.duck_always.setToolTip("Tắt: tiếng gốc chỉ nhỏ lúc đang đọc, giữa hai câu trả lại to như cũ.")
        self.duck_always.toggled.connect(lambda on: self._set("duck_always", bool(on)))
        card.add_row("Giữ tiếng gốc nhỏ cả giữa các câu", self.duck_always)
        card.add_row("Tốc độ đọc", self.speed, stacked=True)
        lay.addWidget(card)

        # ---------------------------------------------------- Nguồn: Chrome
        lay.addWidget(section("Nguồn: Chrome (extension)"))
        card = Card()
        self.ext_status = QLabel()
        self.ext_status.setWordWrap(True)
        card.add_row(None, self.ext_status)
        btns = QWidget()
        bl = QHBoxLayout(btns)
        bl.setContentsMargins(0, 0, 0, 0)
        guide = QPushButton("Cách cài extension…")
        guide.setObjectName("plain")
        guide.clicked.connect(self.show_extension_guide)
        self.unpair_btn = QPushButton("Huỷ ghép đôi")
        self.unpair_btn.setObjectName("plain")
        self.unpair_btn.clicked.connect(self._unpair)
        bl.addWidget(guide)
        bl.addStretch(1)
        bl.addWidget(self.unpair_btn)
        card.add_row(None, btns)
        lay.addWidget(card)

        # ---------------------------------------------------- Dịch
        lay.addWidget(section("Dịch"))
        card = Card()
        self.tier = SegmentedControl([(v, k) for k, v in TIERS.items()])
        self.tier.changed.connect(self._tier_changed)
        self.row_tier = card.add_row(None, self.tier)
        self.remote_trans = QLabel()
        self.remote_trans.setObjectName("caption")
        self.remote_trans.setWordWrap(True)
        self.row_remote_trans = card.add_row(None, self.remote_trans)

        # Trên máy
        self.local_model = QComboBox()
        self.local_model.currentIndexChanged.connect(self._local_model_changed)
        self.row_local = card.add_row("Model dịch", self.local_model)
        self.local_note = QLabel()
        self.local_note.setObjectName("caption")
        self.local_note.setWordWrap(True)
        self.install_model_btn = QPushButton("Cài model…")
        self.install_model_btn.setObjectName("plain")
        self.install_model_btn.clicked.connect(self.open_setup)
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.local_note)
        wl.addWidget(self.install_model_btn, 0, Qt.AlignLeft)
        self.row_local_note = card.add_row(None, w)

        # Máy khác (LM Studio trong mạng nhà)
        self.lan_url = QLineEdit()
        self.lan_url.setPlaceholderText("192.168.1.x hoặc http://máy:1234")
        self.lan_url.editingFinished.connect(self._lan_url_done)
        scan = QPushButton("Tìm")
        scan.setToolTip("Tìm LM Studio trong mạng nhà (cổng 1234)")
        scan.clicked.connect(self._lan_scan)
        self.scan_btn = scan
        w = QWidget()
        wl = QHBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.lan_url, 1)
        wl.addWidget(scan)
        self.row_lan_url = card.add_row("Địa chỉ", w, stacked=True)
        self.lan_found = QComboBox()
        self.lan_found.activated.connect(self._lan_pick_found)
        self.row_lan_found = card.add_row("Máy tìm thấy", self.lan_found)
        self.lan_model = QComboBox()
        self.lan_model.setEditable(True)
        self.lan_model.activated.connect(self._lan_model_done)
        self.lan_model.lineEdit().editingFinished.connect(self._lan_model_done)
        reload_models = QPushButton("Tải danh sách")
        reload_models.clicked.connect(self._lan_fetch_models)
        w = QWidget()
        wl = QHBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.lan_model, 1)
        wl.addWidget(reload_models)
        self.row_lan_model = card.add_row("Model", w, stacked=True)
        self.lan_key = QLineEdit()
        self.lan_key.setEchoMode(QLineEdit.Password)
        self.lan_key.setPlaceholderText("Để trống nếu LM Studio không bật mật khẩu")
        self.lan_key.editingFinished.connect(lambda: Settings.set_secret("lan-lmstudio", self.lan_key.text().strip()))
        self.row_lan_key = card.add_row("API token", self.lan_key, stacked=True)
        self.lan_test_btn = QPushButton("Dịch thử một câu")
        self.lan_test_btn.clicked.connect(self._lan_test)
        self.lan_result = QLabel()
        self.lan_result.setObjectName("caption")
        self.lan_result.setWordWrap(True)
        self.lan_result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.lan_test_btn, 0, Qt.AlignLeft)
        wl.addWidget(self.lan_result)
        self.row_lan_test = card.add_row(None, w)

        # API
        self.provider = QComboBox()
        for k, (name, _u, _m) in API_PROVIDERS.items():
            self.provider.addItem(name, k)
        self.provider.currentIndexChanged.connect(self._provider_changed)
        self.row_provider = card.add_row("Nhà cung cấp", self.provider)
        self.api_url = QLineEdit()
        self.api_url.setPlaceholderText("Base URL")
        self.api_url.editingFinished.connect(lambda: self._set("api_base_url", self.api_url.text().strip()))
        self.row_api_url = card.add_row("Base URL", self.api_url, stacked=True)
        self.api_model = QLineEdit()
        self.api_model.editingFinished.connect(lambda: self._set("api_model", self.api_model.text().strip()))
        self.row_api_model = card.add_row("Model", self.api_model, stacked=True)
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.editingFinished.connect(self._api_key_done)
        self.row_api_key = card.add_row("API key", self.api_key, stacked=True)

        self.language = QComboBox()
        for k, (name, _p) in LANGUAGES.items():
            self.language.addItem(name, k)
        self.language.currentIndexChanged.connect(
            lambda _i: self._set("language", self.language.currentData()))
        card.add_row("Ngôn ngữ gốc", self.language)
        self.names = QLineEdit()
        self.names.setPlaceholderText("Tên riêng giữ nguyên (cách nhau dấu phẩy)")
        self.names.editingFinished.connect(lambda: self._set("names", self.names.text().strip()))
        card.add_row(None, self.names)
        self.live_filter = ToggleSwitch()
        self.live_filter.toggled.connect(lambda on: self._set("live_filter", bool(on)))
        card.add_row("Lọc từ khi livestream", self.live_filter)
        self.translate_full = ToggleSwitch()
        self.translate_full.toggled.connect(lambda on: self._set("translate_full", bool(on)))
        card.add_row("Dịch hết video khi rảnh", self.translate_full)
        self.restart_on_reopen = ToggleSwitch()
        self.restart_on_reopen.toggled.connect(lambda on: self._set("restart_on_reopen", bool(on)))
        card.add_row("Mở lại video: đọc từ đầu", self.restart_on_reopen)
        self.translate_card = card
        lay.addWidget(card)

        # ---------------------------------------------------- Giọng đọc
        lay.addWidget(section("Giọng đọc"))
        card = Card()
        self.engine = QComboBox()
        self.engine.currentIndexChanged.connect(self._engine_changed)
        card.add_row("Bộ đọc", self.engine)
        self.voice = QComboBox()
        self.voice.currentIndexChanged.connect(self._voice_changed)
        self.row_voice = card.add_row("Giọng", self.voice)
        self.voice_missing = QLabel()
        self.voice_missing.setObjectName("warn")
        self.voice_missing.setWordWrap(True)
        install_voice = QPushButton("Cài giọng…")
        install_voice.setObjectName("plain")
        install_voice.clicked.connect(self.open_setup)
        self.install_voice_btn = install_voice
        w = QWidget()
        wl = QVBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.voice_missing)
        wl.addWidget(install_voice, 0, Qt.AlignLeft)
        self.row_voice_missing = card.add_row(None, w)
        self.overflow = QComboBox()
        for k, name in OVERFLOW.items():
            self.overflow.addItem(name, k)
        self.overflow.currentIndexChanged.connect(lambda _i: self._set("overflow", self.overflow.currentData()))
        card.add_row("Câu dài hơn khe", self.overflow, stacked=True)
        self.en_native = ToggleSwitch()
        self.en_native.setToolTip("Bật: VieNeu đọc tên và từ tiếng Anh bằng âm tiếng Anh thật (James Bond, New York).\n"
                                  "Tắt: đổi sang âm Việt trước khi đọc. Giọng Piper và giọng Windows luôn dùng âm Việt.")
        self.en_native.toggled.connect(lambda on: self._set("en_native", bool(on)))
        card.add_row("Đọc từ tiếng Anh tự nhiên", self.en_native)
        fix_word = QPushButton("🗣 Sửa cách đọc một từ…")
        fix_word.setToolTip("Tự viết cách đọc cho tên hay từ bị đọc sai, có nghe thử")
        fix_word.clicked.connect(lambda: self._edit_reading())
        card.add_row(None, fix_word)
        self.voice_card = card
        lay.addWidget(card)
        lay.addWidget(footnote("Giọng tự đọc nhanh hơn (tối đa ×1,3) cho vừa thời gian câu; vẫn dài thì đọc tràn sang "
                               "khoảng lặng, rồi cắt khi tới câu sau."))

        # ---------------------------------------------------- Model & dữ liệu
        lay.addWidget(section("Model & dữ liệu"))
        card = Card()
        self.data_label = QLabel()
        self.data_label.setObjectName("caption")
        self.data_label.setWordWrap(True)
        self.data_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        card.add_row(None, self.data_label)
        setup_btn = QPushButton("Cài đặt model & giọng…")
        setup_btn.clicked.connect(self.open_setup)
        card.add_row(None, setup_btn)
        self.cache_label = QLabel()
        self.cache_label.setObjectName("caption")
        clear = QPushButton("Xoá cache bản dịch")
        clear.setObjectName("plain")
        clear.clicked.connect(self._clear_cache)
        w = QWidget()
        wl = QHBoxLayout(w)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.addWidget(self.cache_label)
        wl.addStretch(1)
        wl.addWidget(clear)
        card.add_row(None, w)
        self.export_tidy = ToggleSwitch()
        self.export_tidy.setToolTip("Bật: ghép xong thì xoá video gốc đã tải về, chỉ giữ file thành phẩm.\n"
                                    "Tắt: giữ lại trong data\\downloads để xuất lần sau khỏi tải lại.")
        self.export_tidy.toggled.connect(lambda on: self._set("export_tidy", bool(on)))
        card.add_row("Xuất xong tự xoá video gốc", self.export_tidy)
        tidy = self.tidy_btn = QPushButton("🧹 Dọn file phụ…")
        tidy.setToolTip("Xoá bản xem trước và file tạm. Không đụng tới video đã xuất, đã quay, đã tải, dự án hay bản dịch.")
        tidy.clicked.connect(self._tidy_files)
        card.add_row(None, tidy)
        lay.addWidget(card)
        lay.addStretch(1)
        return side

    def _transport_bar(self, stacked: bool) -> TransportBar:
        bar = TransportBar(stacked)
        bar.undo.connect(self.seg_bar_undo)
        bar.jump.connect(self._jump_cue)
        bar.play.connect(self.c.toggle_play)
        bar.seek.connect(lambda r: self.c.seek(r * self.c.duration))
        bar.rate_changed.connect(self.c.set_rate)
        self.transports.append(bar)
        return bar

    # ================================================================== bên phải: lồng tiếng
    def _build_main(self) -> QWidget:
        main = QWidget()
        lay = QVBoxLayout(main)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(10)

        eyebrow = QLabel("HDS Play")
        eyebrow.setObjectName("eyebrow")
        title = QLabel("Lồng tiếng Việt")
        title.setObjectName("largeTitle")
        self.video_title = QLabel()
        self.video_title.setStyleSheet("font-size: 12pt; font-weight: 600;")
        self.video_title.setWordWrap(True)
        lay.addWidget(eyebrow)
        lay.addWidget(title)
        self.video_title.setTextInteractionFlags(Qt.TextSelectableByMouse)      # bôi chọn để chép tên gốc
        self.video_title_vi = QLabel()           # dòng dịch, chỉ hiện khi đã có
        self.video_title_vi.setStyleSheet("font-size: 11pt; color: #fbbf24;")
        self.video_title_vi.setWordWrap(True)
        self.video_title_vi.setToolTip("Tên dịch sang tiếng Việt. Bấm đúp để sửa.")
        self.video_title_vi.mouseDoubleClickEvent = lambda _e: self._edit_title()
        self.video_title_vi.hide()
        lay.addWidget(self.video_title)
        lay.addWidget(self.video_title_vi)

        # Phụ đề dán tay + Dịch nhanh từ link FB / TikTok / YouTube ngắn
        self.srt_box = QWidget()
        sl = QVBoxLayout(self.srt_box)
        sl.setContentsMargins(0, 0, 0, 0)
        self.paste_back_btn = QPushButton("← Quay lại  (Esc)")
        self.paste_back_btn.setToolTip("Đóng khung này, không thay đổi gì")
        self.paste_back_btn.clicked.connect(self._close_paste)
        self.paste_back_btn.hide()
        sl.addWidget(self.paste_back_btn, 0, Qt.AlignLeft)
        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("Dán link Facebook Reel / TikTok / YouTube ngắn để tải audio & dịch nhanh…")
        self.url_btn = QPushButton("Tải & Dịch link")
        self.url_btn.setObjectName("primary")
        self.url_btn.setEnabled(False)
        self.url_edit.textChanged.connect(lambda t: self.url_btn.setEnabled(bool(t.strip())))
        self.url_btn.clicked.connect(self._load_from_url)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.url_btn)
        sl.addLayout(url_row)
        self.srt_text = QPlainTextEdit()
        self.srt_text.setPlaceholderText('Dán nội dung file .srt / .vtt vào đây… (hoặc mở YouTube trong Chrome và bấm '
                                         '"Lồng tiếng video này")')
        self.srt_text.textChanged.connect(lambda: self.load_btn.setEnabled(bool(self.srt_text.toPlainText().strip())))
        open_btn = QPushButton("Mở file…")
        open_btn.clicked.connect(self._open_file)
        self.load_btn = QPushButton("Nạp phụ đề")
        self.load_btn.setObjectName("primary")
        self.load_btn.setEnabled(False)
        self.load_btn.clicked.connect(self._load_srt)
        row = QHBoxLayout()
        row.addWidget(open_btn)
        row.addStretch(1)
        row.addWidget(self.load_btn)
        sl.addWidget(self.srt_text, 1)
        sl.addLayout(row)
        lay.addWidget(self.srt_box, 1)

        # Khu đã nạp phụ đề
        self.loaded_box = QWidget()
        ll = QVBoxLayout(self.loaded_box)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(10)
        actions = FlowLayout(spacing=8)
        self.retranslate_btn = QPushButton("Dịch lại")
        self.retranslate_btn.clicked.connect(self.c.retranslate)
        export = self.export_srt_btn = QPushButton("Xuất .srt tiếng Việt")
        export.clicked.connect(self._export)
        self.download_btn = QPushButton("Tải video")
        self.download_btn.setToolTip("Tải video đang xem về máy kèm phụ đề tiếng Việt.\n"
                                     "Chỉ tải video của bạn, video được phép tải, hoặc để xem riêng.")
        self.download_btn.clicked.connect(self.c.download_video)
        self.screen_region_btn = QPushButton("Khung")
        self.screen_region_btn.setToolTip("Kéo chuột chọn khung quay (chưa quay ngay — sau đó bấm ● Quay).")
        self.screen_region_btn.clicked.connect(self._pick_screen_region)
        self.screen_rec_btn = QPushButton("● Quay")
        self.screen_rec_btn.setToolTip("Bắt đầu quay khung đã chọn (bấm lần nữa để Tạm dừng / Tiếp tục).")
        self.screen_rec_btn.clicked.connect(self._open_obslite)
        self.screen_stop_btn = QPushButton("■ Dừng")
        self.screen_stop_btn.setToolTip("Dừng quay hoàn toàn, nối các đoạn và lưu file .mp4.")
        self.screen_stop_btn.setEnabled(False)
        self.screen_stop_btn.clicked.connect(self._stop_screen_record)
        self.screen_folder_btn = QPushButton("📁")
        self.screen_folder_btn.setToolTip("Mở thư mục lưu video quay màn hình & ghi âm.")
        self.screen_folder_btn.clicked.connect(self._open_recordings_folder)
        self.rec_fmt = QComboBox()
        self.rec_fmt.addItem("OPUS", "opus")
        self.rec_fmt.addItem("AAC", "m4a")
        self.rec_fmt.setToolTip("Định dạng ghi âm (OPUS nhẹ nhất ~11 MB/giờ, AAC .m4a ~22 MB/giờ)")
        self.rec_btn = QPushButton("● Ghi")
        self.rec_btn.setToolTip("Ghi âm trực tiếp giọng TTS đang đọc ra file siêu nhẹ")
        self.rec_btn.clicked.connect(self._toggle_record)
        self.export_m4a_btn = QPushButton("⬇ .m4a")
        self.export_m4a_btn.setToolTip("Xuất nhanh toàn bộ phụ đề đã dịch ra file .m4a (đặt tên theo tên video)")
        self.export_m4a_btn.clicked.connect(self._toggle_export_m4a)
        self.dub_export_btn = QPushButton("🎬 Xuất lồng tiếng")
        self.dub_export_btn.setToolTip(
            "Tải video, tạo giọng cho mọi câu rồi ghép thành một file .mp4 — không cần phát hay quay màn hình.\n"
            "Tiếng gốc nhỏ lại theo thanh \"Video gốc khi đang đọc\", đoạn Đỏ bị bỏ, phụ đề tiếng Việt theo kiểu chọn ở ô bên cạnh.\n"
            "Bấm lần nữa để huỷ. Chỉ dùng với video của bạn hoặc video được phép dùng lại.")
        self.dub_export_btn.clicked.connect(self._toggle_dub_export)
        self.sub_style_box = QComboBox()
        for key, (name, *_r) in sub_style.STYLES.items():
            self.sub_style_box.addItem(f"Sub: {name}", key)
        self.sub_style_box.addItem("Sub: Bật / tắt được", sub_style.SOFT)
        self.sub_style_box.setToolTip(
            "Kiểu phụ đề trong video xuất ra và lúc quay màn hình. Xem thử ngay ở khung video bên trái.\n"
            "\"Bật / tắt được\": không vẽ vào hình, xuất nhanh hơn nhưng kiểu chữ do trình phát quyết định.")
        self.sub_size_box = QComboBox()
        for key, (name, _k) in sub_style.SIZES.items():
            self.sub_size_box.addItem(name, key)
        self.sub_size_box.setToolTip("Cỡ chữ phụ đề")
        for box, field in ((self.sub_style_box, "sub_style"), (self.sub_size_box, "sub_size")):
            box.setCurrentIndex(max(0, box.findData(getattr(self.s, field))))
            box.currentIndexChanged.connect(lambda _i, b=box, f=field: self._set(f, b.currentData()))
        self._make_preview()                  # viền đen kéo được ngay trên khung xem trước
        self.matte = MatteControls(self.preview.canvas, lambda: self.s.matte, lambda m: self._set("matte", m), self)
        self.matte.box.setToolTip("Viền đen trên dưới kiểu phim điện ảnh, có trong video xuất ra và lúc quay màn hình.\n"
                                  "Phụ đề tự nằm trong viền nếu viền đủ cao. Xem thử ngay ở khung video bên trái.")
        self.matte.show()
        paste = self.paste_btn = QPushButton("+ Link / phụ đề khác")
        paste.setToolTip("Làm video khác: dán link Facebook / TikTok / YouTube ngắn, mở file .srt / .vtt, hoặc dán phụ đề.\n"
                         "Lồng tiếng từ Chrome thì không cần nút này.")
        paste.clicked.connect(self._show_paste)
        from PySide6.QtWidgets import QFrame

        def _make_group(*widgets):
            box = QFrame()
            box.setObjectName("toolGroup")
            box.setStyleSheet(
                "QFrame#toolGroup { background: #171c26; border: 1px solid #334155;"
                " border-radius: 10px; }"
            )
            gl = QHBoxLayout(box)
            gl.setContentsMargins(6, 4, 6, 4)
            gl.setSpacing(6)
            for w in widgets:
                gl.addWidget(w)
            return box

        self.save_proj_btn = QPushButton("💾 Lưu")
        self.save_proj_btn.setToolTip("Lưu dự án (.hdsplay): bản dịch, đoạn cắt xanh/đỏ, vị trí xem dở. (Ctrl+S)")
        self.save_proj_btn.clicked.connect(self._save_project)
        self.open_proj_btn = QPushButton("📂 Mở")
        self.open_proj_btn.setToolTip("Mở lại dự án .hdsplay đã lưu. (Ctrl+O)")
        self.open_proj_btn.clicked.connect(lambda: self._open_project())
        self.recent_proj_btn = QPushButton("▾")
        self.recent_proj_btn.setFixedSize(28, 28)
        self.recent_proj_btn.setStyleSheet("QPushButton { padding: 0; font-size: 13px; }")
        self.recent_proj_btn.setToolTip("Dự án .hdsplay gần đây")
        self.recent_proj_btn.clicked.connect(self._show_recent_projects)
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(30000)  # tự lưu ngầm mỗi 30 giây khi đang có video
        self._autosave_timer.timeout.connect(self._autosave_project)
        self._autosave_timer.start()
        actions.addWidget(_make_group(self.retranslate_btn, export, self.download_btn))
        actions.addWidget(_make_group(self.screen_region_btn, self.screen_rec_btn, self.screen_stop_btn, self.screen_folder_btn))
        actions.addWidget(_make_group(self.rec_fmt, self.rec_btn, self.export_m4a_btn))
        actions.addWidget(_make_group(self.save_proj_btn, self.open_proj_btn, self.recent_proj_btn))
        actions.addWidget(_make_group(self.dub_export_btn))
        actions.addWidget(_make_group(self.sub_style_box, self.sub_size_box, self.matte.box))
        self.matte.group = _make_group(self.matte.tune)
        self.matte.group.setVisible(bool(self.s.matte))
        actions.addWidget(self.matte.group)
        actions.addWidget(paste)
        ll.addLayout(actions)

        ll.addWidget(self._transport_bar(stacked=False))
        from .command_bar import CommandBar
        self.command_bar = CommandBar(self)
        ll.addWidget(self.command_bar)

        from .editor_tracks import LayerTracks
        from .segment_bar import SegmentBar
        from .cue_track import CueStrip, ReadStrip
        self.track_panel = LayerTracks(self, lambda tracks: CueStrip(tracks, self.c, self._edit_cue, self._show_cue_row, self._edit_reading),
                                       lambda tracks: ReadStrip(tracks, self.c, self._show_cue_row, self._edit_say))
        self.seg_bar = SegmentBar(
            get_ratio=lambda: (self.c.clock.time() / max(1.0, self.c.duration)),
            get_duration=lambda: self.c.duration,
            on_seek=lambda r: self.c.seek(r * max(1.0, self.c.duration)),
            layers=self.track_panel,
            get_cue_starts=lambda: [t for q in self.c.cues if q.state != SKIPPED for t in (q.start, q.end)],
        )
        self.c.keep_filter = lambda sec: self.seg_bar.is_keep_at(sec / max(1.0, self.c.duration))
        ll.addWidget(self.seg_bar)
        # Phím tắt của timeline, áp cho tab đang mở. Đang gõ chữ trong ô nhập thì Qt để phím cho ô nhập.
        from PySide6.QtGui import QKeySequence, QShortcut
        self._sc_cut = QShortcut(QKeySequence("C"), self)
        self._sc_cut.activated.connect(lambda: self._active_bar().set_mode("C"))
        self._sc_move = QShortcut(QKeySequence("V"), self)
        self._sc_move.activated.connect(lambda: self._active_bar().set_mode("V"))
        self._sc_del = QShortcut(QKeySequence(Qt.Key_Delete), self)
        self._sc_del.activated.connect(lambda: self._active_bar().delete_selected())
        self._sc_bs = QShortcut(QKeySequence(Qt.Key_Backspace), self)
        self._sc_bs.activated.connect(lambda: self._active_bar().delete_selected())
        self._sc_space = QShortcut(QKeySequence(Qt.Key_Space), self)
        self._sc_space.activated.connect(self._active_toggle_play)
        self._sc_undo = QShortcut(QKeySequence.Undo, self)
        self._sc_undo.activated.connect(lambda: self._active_bar().strip.undo())
        self._sc_redo = []
        for keys in ("Ctrl+Y", "Ctrl+Shift+Z"):
            sc = QShortcut(QKeySequence(keys), self)
            sc.activated.connect(lambda: self._active_bar().strip.redo())
            self._sc_redo.append(sc)
        self._sc_split = QShortcut(QKeySequence("S"), self)
        self._sc_split.activated.connect(lambda: self._active_bar().split_at_playhead())
        # Lưu / mở dự án là của tab Lồng tiếng: đứng ở tab Cắt video mà bấm thì bỏ qua
        self._sc_save = QShortcut(QKeySequence("Ctrl+S"), self)
        self._sc_save.activated.connect(lambda: self._in_editor_tab() or self._save_project())
        self._sc_open = QShortcut(QKeySequence("Ctrl+O"), self)
        self._sc_open.activated.connect(lambda: self._in_editor_tab() or self._open_project())

        self.count_label = QLabel()
        self.count_label.setObjectName("caption")
        # Thanh tìm kiếm + lọc nhanh + dọn câu rác 1 bấm
        find_row = QHBoxLayout()
        find_row.setSpacing(6)
        find_row.addWidget(self.count_label, 1)
        self.cue_search = QLineEdit()
        self.cue_search.setPlaceholderText("🔍 Tìm câu (Ctrl+F)…")
        self.cue_search.setClearButtonEnabled(True)
        self.cue_search.setMinimumWidth(110)
        self.cue_search.setMaximumWidth(210)
        self.count_label.setMinimumWidth(0)
        self.count_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.cue_search.textChanged.connect(self._apply_cue_filter)
        self.cue_filter = QComboBox()
        self.cue_filter.addItem("Tất cả", "all")
        self.cue_filter.addItem("Chưa dịch", "pending")
        self.cue_filter.addItem("Bỏ qua", "skipped")
        self.cue_filter.addItem("Nhạc / tiếng động", "sfx")
        self.cue_filter.currentIndexChanged.connect(self._apply_cue_filter)
        self.clean_junk_btn = QPushButton("🧹 Lọc rác")
        self.clean_junk_btn.setToolTip("Tự bỏ qua các câu chỉ có [music], [laughter], [applause] hoặc từ ậm ừ (uh, um, erm…).")
        self.clean_junk_btn.clicked.connect(self._clean_junk_cues)
        self.scan_ad_btn = QPushButton("🕵 Quét QC")
        self.scan_ad_btn.setToolTip("Tự động phát hiện đoạn nghi quảng cáo / tài trợ từ phụ đề và tô Đỏ lên timeline (Ctrl+Z để hoàn tác).")
        self.scan_ad_btn.clicked.connect(self._scan_ads_to_timeline)
        find_row.addWidget(self.cue_search, 1)
        find_row.addWidget(self.cue_filter)
        find_row.addWidget(self.clean_junk_btn)
        find_row.addWidget(self.scan_ad_btn)
        ll.addLayout(find_row)
        self._sc_esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        self._sc_esc.activated.connect(self._close_paste)
        self._sc_command = QShortcut(QKeySequence("Ctrl+K"), self)
        self._sc_command.activated.connect(self._focus_command)
        self._sc_mic = QShortcut(QKeySequence("Ctrl+M"), self)
        self._sc_mic.activated.connect(lambda: self._active_command_bar().commands.ready() and self._active_command_bar().toggle_mic())
        self._sc_find = QShortcut(QKeySequence("Ctrl+F"), self)
        self._sc_find.activated.connect(self._focus_search)
        self.cue_list = QListWidget()
        self.cue_list.setWordWrap(True)
        self.cue_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.cue_list.setUniformItemSizes(False)
        self.cue_list.setItemDelegate(CueDelegate(self.cue_list))
        self.cue_list.itemClicked.connect(lambda it: self._cue_clicked(self.cue_list.row(it)))
        self.cue_list.itemDoubleClicked.connect(lambda it: self._cue_double_clicked(self.cue_list.row(it)))
        self.cue_list.setToolTip("Bấm đúp vào dòng 🗣 để sửa cách đọc ngay tại chỗ, vào chỗ khác để sửa phụ đề.")
        self.cue_list.verticalScrollBar().valueChanged.connect(lambda _v: self._place_say_edit())
        self.cue_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.cue_list.customContextMenuRequested.connect(self._cue_context_menu)
        self.cue_list.setMinimumHeight(110)
        self.empty_hint = QLabel("Chưa có video.\n\nMở video trong Chrome rồi bấm nút Lồng tiếng trên video,\n"
                                 "hoặc bấm “+ Link / phụ đề khác” ở trên để dán link, mở file phụ đề.")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setStyleSheet("color: #94a3b8;")
        hint_box = QVBoxLayout(self.cue_list.viewport())
        hint_box.addWidget(self.empty_hint)
        ll.addWidget(self.cue_list, 1)
        lay.addWidget(self.loaded_box, 1)
        self.srt_box.hide()              # giao diện dựng hiện sẵn; khung dán link / phụ đề chỉ mở khi bấm nút
        # Cửa sổ thấp mà nút đã xuống nhiều dòng: cuộn dọc thay vì các hàng đè lên nhau
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(main)
        return scroll

    def _in_editor_tab(self) -> bool:
        return self.main_tabs.currentWidget() is self.video_editor_tab

    def _on_tab(self, _i):
        """Tab Cắt & Xuất có khung xem trước riêng: cất cột trái để khỏi có hai khung video, hai nút phát."""
        editing = self._in_editor_tab()
        if editing and self.c.clock.playing and not self._recording_screen():
            self.c.toggle_play()              # nút phát của bên lồng tiếng không còn trên màn hình
        self.sidebar_widget.setVisible(not editing)

    def _recording_screen(self) -> bool:
        rec = getattr(self, "_screen_recorder", None)
        return rec is not None and rec.is_recording

    def _active_command_bar(self):
        return self.edit_command_bar if self._in_editor_tab() else self.command_bar

    def _active_bar(self):
        """Timeline của tab đang mở. Phím tắt chỉ khai báo một lần ở cửa sổ chính: khai báo ở cả hai tab thì Qt coi là
        trùng phím và không chạy cái nào."""
        return self.video_editor_tab.seg_bar if self._in_editor_tab() else self.seg_bar

    def seg_bar_undo(self):
        self.seg_bar.strip.undo()

    def _active_toggle_play(self):
        (self.video_editor_tab if self._in_editor_tab() else self.c).toggle_play()

    def _focus_command(self):
        bar = self._active_command_bar()
        bar.edit.setFocus()
        bar.edit.selectAll()

    def _focus_search(self):
        self.main_tabs.setCurrentIndex(0)
        self.cue_search.setFocus()
        self.cue_search.selectAll()

    # ================================================================== nạp cài đặt vào giao diện
    def _load_settings_into_ui(self):
        s = self.s
        self._building = True
        self.vol.set_value(s.volume)
        self.duck.set_value(s.duck_volume)
        self.duck_always.setChecked(s.duck_always)
        self.en_native.setChecked(s.en_native)
        self.export_tidy.setChecked(s.export_tidy)
        self.speed.set_value(s.speed)
        self.compute.set_value(s.compute)
        self.remote_host.setText(s.remote_host)
        self.tier.set_value(s.tier)
        self._fill_local_models()
        self.lan_url.setText(s.lan_url)
        self.lan_model.setEditText(s.lan_model)
        if s.lan_model and self.lan_model.findText(s.lan_model) < 0:
            self.lan_model.addItem(s.lan_model)
            self.lan_model.setCurrentText(s.lan_model)
        self.lan_key.setText(s.lan_key)
        self.provider.setCurrentIndex(max(0, self.provider.findData(s.api_provider)))
        self.api_url.setText(s.api_base_url)
        self.api_model.setText(s.api_model)
        self.api_key.setText(s.api_key)
        self.language.setCurrentIndex(max(0, self.language.findData(s.language)))
        self.names.setText(s.names)
        self.live_filter.setChecked(s.live_filter)
        self.translate_full.setChecked(s.translate_full)
        self.restart_on_reopen.setChecked(s.restart_on_reopen)
        self.overflow.setCurrentIndex(max(0, self.overflow.findData(s.overflow)))
        self._fill_engines()
        self._building = False
        self._update_compute_rows()
        self._update_tier_rows()
        self._update_voice_rows()
        self._refresh_data_labels()

    def _fill_local_models(self):
        roots = self.s.data_roots()
        self.local_model.blockSignals(True)
        self.local_model.clear()
        for k, m in LOCAL_MODELS.items():
            self.local_model.addItem(m["title"] + ("" if llm_installed(roots, k) else " (chưa cài)"), k)
        self.local_model.setCurrentIndex(max(0, self.local_model.findData(self.s.local_model)))
        self.local_model.blockSignals(False)
        self._update_local_note()

    def _update_local_note(self):
        k = self.s.local_model
        ok = llm_installed(self.s.data_roots(), k)
        self.local_note.setText(LOCAL_MODELS[k]["note"] + ("" if ok else f"\nChưa cài {LOCAL_MODELS[k]['title']}."))
        self.install_model_btn.setVisible(not ok)

    def _fill_engines(self):
        c = self.c
        self.engine.blockSignals(True)
        self.engine.clear()
        if c.remote_mode:
            engines = c.link.engines()
            for k in ("piper", "vieneu"):
                e = engines.get(k)
                note = "" if (e and e.get("available")) else " (máy ngoài chưa cài)" if c.link.connected else ""
                self.engine.addItem(SPEECH_ENGINES[k] + note, k)
            self.engine.addItem("Giọng Windows (máy này)", "windows")
            self.engine.setCurrentIndex(max(0, self.engine.findData(self.s.remote_engine)))
            self._remote_voice_sig = self._voice_sig()
        else:
            avail = {"piper": c.piper.available, "vieneu": c.vieneu.available, "windows": WindowsSynth.available}
            for k, name in SPEECH_ENGINES.items():
                self.engine.addItem(name + ("" if avail[k] else " (chưa cài)"), k)
            self.engine.setCurrentIndex(max(0, self.engine.findData(self.s.voice_engine)))
        self.engine.blockSignals(False)
        self._fill_voices()

    def _voice_sig(self):
        """Đổi khi danh sách giọng của máy ngoài đổi (vừa kết nối, server vừa cài thêm giọng…)."""
        return (self.c.link.connected,
                tuple((k, bool(e.get("available")), tuple(v.get("id") for v in e.get("voices") or []))
                      for k, e in sorted(self.c.link.engines().items())))

    def _fill_voices(self):
        c, s = self.c, self.s
        far = c.remote_mode
        e = s.remote_engine if far else s.voice_engine
        self.voice.blockSignals(True)
        self.voice.clear()
        if e in ("piper", "vieneu"):
            synth = c.remote_synth if far else c.piper if e == "piper" else c.vieneu
            model = self.voice.model()
            for male, head in ((True, "Nam"), (False, "Nữ")):
                group = [v for v in synth.voices if v.male == male]
                if not group:
                    continue
                self.voice.addItem(f"— {head} —", None)
                if isinstance(model, QStandardItemModel):
                    model.item(self.voice.count() - 1).setEnabled(False)
                for v in group:
                    self.voice.addItem(f"{v.name} — {v.detail}" if v.detail else v.name, v.id)
            cur = s.remote_voice if far else s.piper_voice if e == "piper" else s.vieneu_voice
        else:
            self.voice.addItem("Mặc định", "")
            for name in WindowsSynth.voices():
                self.voice.addItem(name, name)
            cur = s.windows_voice
        i = self.voice.findData(cur)
        if i < 0:
            i = next((j for j in range(self.voice.count()) if self.voice.itemData(j) is not None), 0)
        self.voice.setCurrentIndex(i)
        self.voice.blockSignals(False)

    # ================================================================== cài đặt thay đổi
    def _set(self, name: str, value):
        if self._building or getattr(self.s, name) == value:
            return
        setattr(self.s, name, value)
        self.c.apply_settings()

    def _tier_changed(self, tier):
        self._set("tier", tier)
        self._update_tier_rows()

    def _update_tier_rows(self):
        far = self.s.compute == "remote"
        t = None if far else self.s.tier   # máy ngoài: bộ dịch do server chọn → ẩn các lựa chọn dịch trên máy này
        self.row_tier.setVisible(not far)
        self.row_remote_trans.setVisible(far)
        for r in (self.row_local, self.row_local_note):
            r.setVisible(t == "fast")
        for r in (self.row_lan_url, self.row_lan_model, self.row_lan_key, self.row_lan_test):
            r.setVisible(t == "lan")
        self.row_lan_found.setVisible(t == "lan" and self.lan_found.count() > 0)
        for r in (self.row_provider, self.row_api_url, self.row_api_model, self.row_api_key):
            r.setVisible(t == "api")
        self.translate_card.refresh_last()

    # ------------------------------------------------------------------ Máy ngoài (TA-LiveSub Server)
    def _compute_changed(self, value):
        if self._building or value == self.s.compute:
            return
        self.s.compute = value
        self.c.apply_settings()
        self._building = True
        self._fill_engines()
        self._building = False
        self._update_compute_rows()
        self._update_tier_rows()
        self._update_voice_rows()
        if value == "remote" and not self.s.remote_host and not self._remote_scanning:
            self._remote_scan()   # chưa có địa chỉ: tự dò luôn

    def _update_compute_rows(self):
        far = self.s.compute == "remote"
        for r in (self.row_remote_status, self.row_remote_host):
            r.setVisible(far)
        self.row_remote_found.setVisible(far and self.remote_found.count() > 0)
        self.compute_card.refresh_last()
        self._paint_remote()

    def _remote_host_done(self):
        raw = self.remote_host.text().strip()
        host = raw.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0] if raw else ""
        if host != raw:
            self.remote_host.setText(host)
        if host != self.s.remote_host:
            self._set("remote_host", host)
            self._paint_remote()

    def _remote_scan(self):
        if self._remote_scanning:
            return
        self._remote_scanning = True
        self.remote_scan_btn.setEnabled(False)
        self.remote_scan_btn.setText("Đang tìm…")
        if not self.c.link.connected:
            self.remote_status.setText("Đang dò máy chạy TA-LiveSub Server trong mạng nhà (vài giây)…")

        def run():
            try:
                found = remote.scan()
            except Exception:   # noqa: BLE001
                found = []
            self.c.post(lambda: self._remote_scan_done(found))
        threading.Thread(target=run, daemon=True).start()

    def _remote_scan_done(self, found):
        self._remote_scanning = False
        self.remote_scan_btn.setEnabled(True)
        self.remote_scan_btn.setText("Tìm máy")
        self.remote_found.clear()
        for ip, w in found:
            name = "Máy này" if ip == "127.0.0.1" else (w.get("host") or ip)
            self.remote_found.addItem(f"{name} ({ip}) · server {w.get('version', '?')}", ip)
        if found and self.s.remote_host not in [ip for ip, _ in found]:
            i = next((k for k, (ip, _) in enumerate(found) if ip != "127.0.0.1"), 0)   # ưu tiên máy khác
            self.remote_found.setCurrentIndex(i)
            self._remote_pick_found(i)
        elif found:
            self.remote_found.setCurrentIndex(self.remote_found.findData(self.s.remote_host))
        self._update_compute_rows()
        if not found and not self.c.link.connected:
            self.remote_status.setObjectName("bad")
            self.remote_status.setText("Không thấy máy nào chạy TA-LiveSub Server. Kiểm tra máy đó đã mở server "
                                       "và cùng mạng nhà, hoặc gõ thẳng IP máy đó vào ô Địa chỉ.")
            _relook(self.remote_status)

    def _remote_pick_found(self, _i):
        ip = self.remote_found.currentData()
        if ip:
            self.remote_host.setText(ip)
            self._remote_host_done()

    def _on_link_changed(self):
        if self.c.remote_mode and self._voice_sig() != self._remote_voice_sig:
            self._building = True
            self._fill_engines()   # vừa kết nối / server đổi giọng → hiện danh sách giọng của server
            self._building = False
            self._update_voice_rows()
        self._paint_remote()

    def _paint_remote(self):
        s, c = self.s, self.c
        link = c.link
        w = link.welcome or {}
        t = w.get("translator") or {}
        name, state = t.get("name") or "?", t.get("state") or ""
        if s.compute != "remote":
            return
        if not s.remote_host:
            text, obj = "Nhập IP máy chạy TA-LiveSub Server, hoặc bấm Tìm máy.", "caption"
        elif link.connected:
            ping = ("" if link.ping_ms is None else f" · phản hồi {link.ping_ms:.0f} ms" if link.ping_ms >= 1
                    else " · phản hồi <1 ms")
            voices = ", ".join(f"{e.get('name', k)} {'✓' if e.get('available') else '✗ chưa cài'}"
                               for k, e in link.engines().items())
            text = (f"● Đã kết nối {w.get('host') or s.remote_host} ({s.remote_host}){ping}\n"
                    f"Dịch: {name}{' · ' + state if state else ''}\nGiọng: {voices or '—'}")
            obj = "ok"
            if not link.supports_chat:
                text += (f"\n⚠ Server bản {link.server_version or 'cũ'}: cài TA-LiveSub Server 1.2 trở lên "
                         "trên máy đó để HDS-Play dịch được.")
                obj = "warn"
        elif link.error:
            text, obj = f"● {link.error}. Đang thử nối lại…", "bad"
        else:
            text, obj = f"Đang kết nối {s.remote_host}…", "caption"
        if self.remote_status.text() != text:
            self.remote_status.setText(text)
        if self.remote_status.objectName() != obj:
            self.remote_status.setObjectName(obj)
            _relook(self.remote_status)
        if link.connected:
            warn = not t.get("installed", True) or state.startswith("Lỗi") or not link.supports_chat
            trans = (f"Dịch trên máy ngoài: {name}" + (f" · {state}" if state else "")
                     + ("" if warn else "\nĐổi bộ dịch trong cửa sổ TA-LiveSub Server trên máy đó."))
            obj = "warn" if warn else "caption"
        else:
            trans, obj = "Dịch trên máy ngoài (chưa kết nối).", "warn"
        if self.remote_trans.text() != trans:
            self.remote_trans.setText(trans)
        if self.remote_trans.objectName() != obj:
            self.remote_trans.setObjectName(obj)
            _relook(self.remote_trans)

    def _local_model_changed(self, _i):
        self._set("local_model", self.local_model.currentData())
        self._update_local_note()

    def _provider_changed(self, _i):
        if self._building:
            return
        self.s.switch_provider(self.provider.currentData())
        self._building = True
        self.api_url.setText(self.s.api_base_url)
        self.api_model.setText(self.s.api_model)
        self.api_key.setText(self.s.api_key)
        self._building = False
        self.c.apply_settings()

    def _api_key_done(self):
        Settings.set_secret(f"apiKey.{self.s.api_provider}", self.api_key.text().strip())
        self.c.warm_up_translator()

    def _engine_changed(self, _i):
        if self._building:
            return
        if self.c.remote_mode:
            self.s.remote_engine = self.engine.currentData()
        else:
            self.s.voice_engine = self.engine.currentData()
        self._fill_voices()
        self._update_voice_rows()
        self.c.apply_settings()

    def _voice_changed(self, _i):
        vid = self.voice.currentData()
        if vid is None or self._building:
            return
        if self.c.remote_mode:
            field = "windows_voice" if self.s.remote_engine == "windows" else "remote_voice"
        else:
            field = {"piper": "piper_voice", "vieneu": "vieneu_voice"}.get(self.s.voice_engine, "windows_voice")
        self._set(field, vid)

    def _update_voice_rows(self):
        e = self.s.voice_engine
        c = self.c
        missing = ""
        far = c.remote_mode
        self.install_voice_btn.setVisible(not far)
        if far:
            re_ = self.s.remote_engine
            if re_ == "windows":
                pass
            elif not c.link.connected:
                missing = "Chưa kết nối máy ngoài → tạm đọc bằng giọng trên máy này."
            elif not c.remote_synth.available:
                missing = ("Máy ngoài chưa cài giọng này → tạm đọc bằng giọng trên máy này. Cài giọng trong cửa sổ "
                           "TA-LiveSub Server trên máy đó (Cài đặt model…).")
        elif e == "piper" and not c.piper.available:
            missing = "Chưa cài giọng Piper → đang dùng giọng Windows."
        elif e == "vieneu" and not c.vieneu.available:
            missing = "Chưa cài giọng VieNeu → đang dùng giọng Windows."
        self.voice_missing.setText(missing)
        self.row_voice_missing.setVisible(bool(missing))
        self.row_voice.setVisible(not missing)
        self.voice_card.refresh_last()

    # ------------------------------------------------------------------ Máy khác (LM Studio)
    def _lan_url_done(self):
        raw = self.lan_url.text().strip()
        if not raw:
            self._set("lan_url", "")
            return
        url = remote_lm.normalize(raw)
        if not url:
            self.lan_result.setText("✗ Địa chỉ không hợp lệ. Ví dụ: 192.168.1.20 hoặc http://192.168.1.20:1234")
            return
        self.lan_url.setText(url)
        if url != self.s.lan_url:
            self._set("lan_url", url)
            self._lan_fetch_models()

    def _lan_scan(self):
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("Đang tìm…")
        self.lan_result.setText("Đang tìm LM Studio trong mạng nhà (vài giây)…")

        def run():
            found = remote_lm.scan()
            self.c.post(lambda: self._lan_scan_done(found))
        threading.Thread(target=run, daemon=True).start()

    def _lan_scan_done(self, found):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("Tìm")
        self.lan_found.clear()
        for f in found:
            self.lan_found.addItem(f"{f.host}{' (máy này)' if f.is_this_pc else ''} · {f.models} model", f.base)
        if not found:
            self.lan_result.setText("Không thấy máy nào. Trên máy kia: mở LM Studio → Developer → bật "
                                    "\"Serve on Local Network\" và Start Server (cổng 1234).")
        else:
            self.lan_result.setText(f"Tìm thấy {len(found)} máy. Chọn một máy ở mục \"Máy tìm thấy\".")
            if not self.s.lan_url:
                self.lan_found.setCurrentIndex(0)
                self._lan_pick_found(0)
        self._update_tier_rows()

    def _lan_pick_found(self, _i):
        base = self.lan_found.currentData()
        if base:
            self.lan_url.setText(base)
            self._lan_url_done()

    def _lan_fetch_models(self):
        url = self.s.lan_url
        if not url:
            return
        key = self.lan_key.text().strip()
        self.lan_result.setText("Đang hỏi danh sách model…")

        def run():
            try:
                models = remote_lm.fetch_models(url, key)
                self.c.post(lambda: self._lan_models_done(models, ""))
            except Exception as e:   # noqa: BLE001
                msg = remote_lm.explain(e, url)
                self.c.post(lambda: self._lan_models_done([], msg))
        threading.Thread(target=run, daemon=True).start()

    def _lan_models_done(self, models, error):
        if error:
            self.lan_result.setText(f"✗ {error}")
            return
        cur = self.s.lan_model
        self.lan_model.blockSignals(True)
        self.lan_model.clear()
        for m in models:
            self.lan_model.addItem(m.id + (" (đang nạp)" if m.loaded else ""), m.id)
        i = self.lan_model.findData(cur)
        if i < 0 and models:
            loaded = [j for j, m in enumerate(models) if m.loaded]
            i = loaded[0] if loaded else 0
        self.lan_model.setCurrentIndex(max(0, i))
        self.lan_model.blockSignals(False)
        self.lan_result.setText(f"Máy này có {len(models)} model." if models else "Máy này chưa có model nào.")
        self._lan_model_done()

    def _lan_model_done(self, *_):
        i = self.lan_model.currentIndex()
        data = self.lan_model.itemData(i) if i >= 0 else None
        text = self.lan_model.currentText().strip()
        model = data if data and self.lan_model.itemText(i) == text else text.replace(" (đang nạp)", "")
        if model:
            self._set("lan_model", model)

    def _lan_test(self):
        url, model, key = self.s.lan_url, self.s.lan_model, self.lan_key.text().strip()
        if not url or not model:
            self.lan_result.setText("Nhập địa chỉ và chọn model trước.")
            return
        self.lan_test_btn.setEnabled(False)
        self.lan_result.setText("Đang dịch thử (lần đầu máy kia có thể phải nạp model, chờ chút)…")

        def run():
            out = remote_lm.test(url, model, key)
            self.c.post(lambda: (self.lan_result.setText(out), self.lan_test_btn.setEnabled(True)))
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------ extension
    def show_extension_guide(self):
        ext = extension_dir()
        box = QMessageBox(self)
        box.setWindowTitle("Cài extension Chrome")
        box.setTextFormat(Qt.RichText)
        box.setText(
            "<b>Cài extension HDS-Play vào Chrome (một lần):</b><ol>"
            "<li>Mở trang <b>chrome://extensions</b> (dán vào thanh địa chỉ).</li>"
            "<li>Bật <b>Developer mode</b> ở góc trên bên phải.</li>"
            "<li>Bấm <b>Load unpacked</b> → chọn thư mục extension (nút \"Sao chép đường dẫn\" bên dưới, "
            "dán vào ô địa chỉ của hộp chọn thư mục).</li>"
            "<li>Ghim biểu tượng HDS-Play trên thanh Chrome (hình mảnh ghép), bấm vào nó → "
            "<b>Ghép đôi với app</b> → app hỏi thì bấm <b>Cho phép</b>.</li></ol>"
            f"Thư mục extension:<br><code>{ext}</code><br><br>"
            "Phụ đề dán tay (SRT) ở khung bên phải vẫn dùng được để thử.")
        copy = box.addButton("Sao chép đường dẫn", QMessageBox.ActionRole)
        open_ = box.addButton("Mở thư mục", QMessageBox.ActionRole)
        box.addButton("Đóng", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is copy:
            QGuiApplication.clipboard().setText(str(ext))
        elif box.clickedButton() is open_:
            open_path(ext)

    def _on_pair_request(self, ext_id: str, answer_box):
        self.raise_()
        self.activateWindow()
        ok = ask(self, "Ghép đôi extension Chrome",
                 f"Extension Chrome muốn kết nối với {APP_NAME}:\n{ext_id}\n\n"
                 "Chỉ bấm \"Cho phép\" nếu bạn vừa bấm \"Ghép đôi với app\" trong extension HDS-Play.",
                 "Cho phép", "Từ chối")
        answer_box.answer(ok)
        QTimer.singleShot(300, self._refresh_ext)

    def _unpair(self):
        self.c.bridge.unpair()
        self._refresh_ext()

    def _on_sockets(self, _n: int):
        self._refresh_ext()

    def _on_bridge_error(self, msg: str):
        self.ext_status.setText(f"⚠ {msg}")
        self.ext_status.setObjectName("bad")
        _relook(self.ext_status)

    def _refresh_ext(self):
        b = self.c.bridge
        if not b.running:
            return
        if b.socket_count:
            text, name = "● Đang kết nối với Chrome", "ok"
        elif b.paired_ext_id:
            text, name = "● Đã ghép đôi · chờ mở video YouTube trong Chrome", "caption"
        else:
            text, name = "○ Chưa ghép đôi. Cài extension rồi bấm \"Ghép đôi với app\" trong extension.", "warn"
        if self.ext_status.text() != text:
            self.ext_status.setText(text)
            self.ext_status.setObjectName(name)
            _relook(self.ext_status)
        self.unpair_btn.setVisible(bool(b.paired_ext_id))

    # ------------------------------------------------------------------ dữ liệu
    def open_setup(self, auto_keys: list[str] | None = None):
        dlg = SetupDialog(self.s.data_dir, self, auto_keys=auto_keys if isinstance(auto_keys, list) else None)
        dlg.dataChanged.connect(self._data_dir_changed)
        dlg.finished_install.connect(self._after_install)
        dlg.exec()
        self._after_install()

    def _data_dir_changed(self, path: str):
        if path != self.s.data_dir:
            self.s.data_dir = path
            self.s.save()
            self._refresh_data_labels()

    def _after_install(self):
        self.c.reload_voices()
        self._building = True
        self._fill_local_models()
        self._fill_engines()
        self._building = False
        self._update_voice_rows()
        self.c.apply_settings()
        self.c.warm_up_translator()
        self._refresh_data_labels()

    def _refresh_data_labels(self):
        roots = self.s.data_roots()
        text = f"Thư mục dữ liệu: {roots[0]}"
        if len(roots) > 1:
            text += f"\nDùng chung model / giọng của TA-LiveSub: {roots[1]}"
        self.data_label.setText(text)
        self.cache_label.setText(f"Cache: {fmt_bytes(dir_bytes(cache_dir() / 'translations'))}")

    def _tidy_files(self):
        busy = getattr(self, "_dub_exporter", None)
        if busy is not None and busy.is_running:
            self.c.status = "Đang xuất video, chờ xong rồi dọn nhé."
            return
        data = Path(self.s.data)
        junk = cleanup.broken_leftovers(data)
        shown = cleanup.previews(data, keep=self.preview.current_file())
        size = cleanup.total(junk) + cleanup.total(shown)
        if not junk and not shown:
            self.c.status = "Không có file phụ nào cần dọn."
            return
        if ask(self, "Dọn file phụ",
               f"Xoá {fmt_bytes(size)}: {len(shown)} bản xem trước và {len(junk)} file tạm / file quay hỏng.\n\n"
               "Video đã xuất, đã quay, đã tải, dự án và bản dịch được giữ nguyên. Bản xem trước sẽ tự tải lại khi cần.",
               "Dọn", "Huỷ"):
            self.c.status = f"Đã dọn, lấy lại {fmt_bytes(cleanup.remove(junk + shown))}."

    def _clear_cache(self):
        d = cache_dir() / "translations"
        if not ask(self, "Xoá cache bản dịch",
                   "Xoá toàn bộ bản dịch đã lưu? Video xem lại sẽ phải dịch lại từ đầu.", "Xoá", "Huỷ"):
            return
        shutil.rmtree(d, ignore_errors=True)
        self.c.status = "Đã xoá cache bản dịch."
        self._refresh_data_labels()

    # ------------------------------------------------------------------ phụ đề dán tay
    def _open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Mở phụ đề", str(Path.home()),
                                              "Phụ đề (*.srt *.vtt *.json *.json3 *.txt);;Mọi file (*)")
        if not path:
            return
        try:
            raw = Path(path).read_bytes()
            text = raw.decode("utf-8-sig", errors="replace")
        except OSError as e:
            QMessageBox.warning(self, "Không mở được file", str(e))
            return
        if self.c.load_text(text, Path(path).stem):
            self.srt_text.clear()
            self._pasting = False
            self._cues_dirty = True

    def _load_srt(self):
        if self.c.load_text(self.srt_text.toPlainText(), "Phụ đề dán tay"):
            self.srt_text.clear()
            self._pasting = False
            self._cues_dirty = True

    def _load_from_url(self):
        url = self.url_edit.text().strip()
        if not url:
            return
        self.url_btn.setEnabled(False)
        self.url_edit.setEnabled(False)
        self.c.set_status("Đang xử lý link video…")

        def worker():
            try:
                srt_text, title = extract_srt_from_url(
                    url, on_status=lambda msg: self.c.post(lambda m=msg: self.c.set_status(m))
                )
                def apply_ok():
                    self.url_edit.setEnabled(True)
                    self.url_btn.setEnabled(True)
                    if self.c.load_text(srt_text, title):
                        self.url_edit.clear()
                        self._pasting = False
                        self._cues_dirty = True
                self.c.post(apply_ok)
            except Exception as exc:
                err_msg = str(exc)
                def apply_err():
                    self.url_edit.setEnabled(True)
                    self.url_btn.setEnabled(True)
                    self.c.set_status(f"Lỗi tải/dịch link: {err_msg}")
                self.c.post(apply_err)

        threading.Thread(target=worker, daemon=True).start()

    def _show_paste(self):
        self._pasting = True
        self.loaded_box.hide()
        self.srt_box.show()
        self.paste_back_btn.show()
        self.srt_text.setFocus()

    def _close_paste(self):
        """Về danh sách câu. Chữ đang dán dở vẫn còn trong ô để lần sau mở lại."""
        if self._say_edit is not None:      # Esc khi đang sửa cách đọc: bỏ, không lưu
            self._finish_say_edit(save=False)
            return
        if self.command_bar.open and not self._pasting:
            self.command_bar.dismiss()
            return
        if self._pasting:
            self._pasting = False
            self.srt_box.hide()
            self.loaded_box.show()
            self._cues_dirty = True

    def _export(self):
        srt = self.c.export_srt()
        if not srt:
            return
        name = (self.c.title or "phu-de").strip()
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|')[:80] or "phu-de"
        path, _ = QFileDialog.getSaveFileName(self, "Xuất phụ đề tiếng Việt", str(Path.home() / f"{name}.vi.srt"),
                                              "Phụ đề SRT (*.srt)")
        if path:
            Path(path).write_text(srt, "utf-8")
            self.c.status = f"Đã lưu {Path(path).name}"

    def _open_recordings_folder(self):
        import subprocess
        from pathlib import Path
        folder = Path(__file__).resolve().parents[2] / "data" / "recordings"
        folder.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(["explorer", str(folder)])
        except Exception as e:
            QMessageBox.warning(self, "Không mở được thư mục", str(e))

    def _snap_screen(self):
        from .screen_recorder import capture_region_png
        region = getattr(self, "_pending_region", None)
        try:
            out = capture_region_png(title=getattr(self.c, "title", ""), region=region)
            kb = out.stat().st_size / 1024
            self.c.status = f"Đã chụp màn hình: {out.name} ({kb:.0f} KB)"
            import os
            os.startfile(str(out.parent))
        except Exception as e:
            QMessageBox.warning(self, "Không chụp được màn hình", str(e))

    def _on_region_moved(self, new_region):
        self._pending_region = new_region
        self.screen_region_btn.setToolTip(f"Khung đã chọn: {new_region[2]}×{new_region[3]} (bấm để chọn lại).")
        self.c.status = f"Đã di chuyển khung → ({new_region[0]}, {new_region[1]}) {new_region[2]}×{new_region[3]}"

    def _toggle_fullscreen_region(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QGuiApplication
        cur = getattr(self, "_pending_region", None)
        screen = None
        if cur is not None:
            cx, cy = cur[0] + cur[2] // 2, cur[1] + cur[3] // 2
            screen = QGuiApplication.screenAt(QPoint(cx, cy))
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if not screen:
            return
        dpr = screen.devicePixelRatio()
        g = screen.geometry()
        full_r = (
            int(round(g.x() * dpr)),
            int(round(g.y() * dpr)),
            int(round(g.width() * dpr)),
            int(round(g.height() * dpr)),
        )
        if cur != full_r:
            self._prev_region = cur
            self._pending_region = full_r
            self.c.status = f"Đã chuyển sang quay FULL màn hình ({full_r[2]}×{full_r[3]})."
        elif getattr(self, "_prev_region", None):
            self._pending_region = self._prev_region
            self.c.status = f"Đã quay lại khung cũ ({self._pending_region[2]}×{self._pending_region[3]})."
        self._show_rec_border("#38bdf8", "idle")

    def _show_rec_border(self, color: str, state: str):
        """Vẽ khung quay ở vùng đang chọn. Mọi nơi đều đi qua đây để không sót nút nào (trước đây sau khi Dừng,
        khung mất on_move: kéo khung đi chỗ khác mà lần quay sau vẫn quay chỗ cũ)."""
        from .screen_recorder import RecordingBorder
        if not hasattr(self, "_rec_border"):
            self._rec_border = RecordingBorder()
        self._last_rec_sub = None
        self._rec_border.show(
            self._pending_region, color,
            on_rec=self._open_obslite, on_pause=self._open_obslite, on_stop=self._stop_screen_record,
            on_close=self._rec_border.hide, on_move=self._on_region_moved, on_full=self._toggle_fullscreen_region,
            on_snap=self._snap_screen, state=state)

    REC_ON = "background:#16a34a;color:#fff;font-weight:bold;"
    REC_HELD = "background:#d97706;color:#fff;font-weight:bold;"

    def _pause_capture(self, why: str):
        """Tạm dừng quay hình và giọng cùng lúc. why: user | ad | seg | hold (ai dừng thì người đó cho chạy lại)."""
        self._screen_recorder.pause()
        if getattr(self, "_auto_tts_rec", False):
            self.c.player.recorder.pause()
        self._pause_why = why
        self._rec_border.set_state("paused")
        self.screen_rec_btn.setText("▶ Tiếp tục")
        self.screen_rec_btn.setStyleSheet(self.REC_HELD)
        self.screen_stop_btn.setEnabled(True)

    def _resume_capture(self) -> bool:
        rec = self._screen_recorder
        try:
            rec.resume()
        except Exception as e:   # noqa: BLE001
            self._pause_why = "user"    # đừng thử lại 5 lần mỗi giây
            self.c.status = f"Không tiếp tục quay được: {e}"
            return False
        if getattr(self, "_auto_tts_rec", False):
            self.c.player.recorder.resume(rec.captured_seconds)
        self._pause_why = None
        self._rec_border.set_state("recording")
        self.screen_rec_btn.setText("❚❚ Tạm dừng")
        self.screen_rec_btn.setStyleSheet(self.REC_ON)
        self.screen_stop_btn.setEnabled(True)
        return True

    def _pick_screen_region(self):
        from .screen_recorder import select_screen_region
        region = select_screen_region(self)
        if region is None:
            self.c.status = "Đã hủy chọn khung quay màn hình."
            return
        self._pending_region = region
        self.screen_region_btn.setText("Khung")
        self.screen_region_btn.setToolTip(f"Khung đã chọn: {region[2]}×{region[3]} (bấm để chọn lại).")
        self._show_rec_border("#38bdf8", "idle")
        self.c.status = f"Đã chọn khung {region[2]}×{region[3]} — bấm ● Quay trên khung nổi hoặc trong app!"

    def _open_obslite(self):
        from .screen_recorder import ScreenRecorder
        if self._save_thread is not None:
            self.c.status = "Đang ghép video vừa quay, chờ chút rồi quay tiếp."
            return
        if not hasattr(self, "_screen_recorder"):
            self._screen_recorder = ScreenRecorder()
        rec = self._screen_recorder
        # Đang quay -> Tạm dừng (giữ viền khung, đổi nút cam) và dừng luôn video đang chạy
        if rec.is_recording:
            if self.c.clock.playing:
                # Ngừng giọng ngay, không đợi Chrome báo về: đoạn trễ đó không vào file mà cũng không được đọc lại.
                self.c.toggle_play()
                self.c.clock.pause()
                self.c.scheduler.tick()
            self._pause_capture("user")
            self.c.status = "Đã tạm dừng quay màn hình (bấm Tiếp tục hoặc ■ Dừng để lưu)."
            return
        # Đang tạm dừng -> Tiếp tục (giữ nguyên khung cũ và cộng dồn bộ đếm giờ)
        if rec.paused:
            if self._resume_capture():
                # ffmpeg vừa mở bị khựng ~0,5 s sau khung đầu: cho video chạy sau đó để không mất hình.
                QTimer.singleShot(600, self._play_after_resume)
                self.c.status = "Đang tiếp tục quay màn hình..."
            return
        # Bắt đầu phiên mới: nếu chưa chọn khung thì cho chọn trước (CHƯA tự quay)
        if getattr(self, "_pending_region", None) is None:
            self._pick_screen_region()
            return
        # Nếu video chưa chạy (đang dịch / chờ giọng đầu) -> chờ tới khi video thật sự chạy mới ghi & đếm giờ
        if not self.c.clock.playing:
            if getattr(self, "_waiting_for_play", False):
                return      # đã đang chờ: bấm lần nữa không gửi thêm lệnh phát
            self._waiting_for_play = True
            self.screen_rec_btn.setText("⏳ Chờ phát")
            self.screen_rec_btn.setStyleSheet(self.REC_HELD)
            self.screen_stop_btn.setEnabled(True)
            self._show_rec_border("#fbbf24", "idle")
            self.c.toggle_play()
            self.c.status = "Đang chờ video chạy xong dịch — sẽ tự quay & đếm giờ ngay khi phát!"
            return
        self._begin_screen_record()

    def _play_after_resume(self):
        if self._screen_recorder.is_recording and not self.c.clock.playing:
            self.c.toggle_play()

    def _begin_screen_record(self):
        region = self._pending_region
        self._waiting_for_play = False
        self._pause_why = None
        self._auto_tts_rec = False
        try:
            out = self._screen_recorder.start(title=self.c.title, region=region)
        except Exception as e:   # noqa: BLE001
            self._reset_rec_buttons()
            if hasattr(self, "_rec_border"):
                self._rec_border.hide()
            QMessageBox.warning(self, "Không quay được màn hình", str(e))
            return
        if not self.c.player.recorder.is_recording:
            try:
                self.c.player.recorder.start("m4a", timeline=True)
                self._auto_tts_rec = True
            except Exception as e:   # noqa: BLE001
                self.c.status = f"Quay không kèm được giọng đọc: {e}"
        self._show_rec_border("#22c55e", "recording")
        self.screen_region_btn.setStyleSheet("border:2px solid #22c55e;color:#4ade80;font-weight:bold;")
        self.screen_rec_btn.setText("❚❚ Tạm dừng")
        self.screen_rec_btn.setStyleSheet(self.REC_ON)
        self.screen_stop_btn.setEnabled(True)
        self.c.status = f"Đang quay vùng {region[2]}×{region[3]} → {out.name}"

    def _reset_rec_buttons(self):
        self.screen_region_btn.setStyleSheet("")
        self.screen_rec_btn.setText("● Quay")
        self.screen_rec_btn.setStyleSheet("")
        self.screen_rec_btn.setEnabled(True)
        self.screen_stop_btn.setEnabled(False)

    def _end_capture(self):
        """Dừng quay hình + giọng. Trả về tham số cho assemble() hoặc None nếu không quay được gì."""
        rec = getattr(self, "_screen_recorder", None)
        self._pause_why = None
        voice = None
        if getattr(self, "_auto_tts_rec", False):
            self._auto_tts_rec = False
            voice = self.c.player.recorder.stop()
        done = rec.finish_capture() if rec is not None else None
        if done is None:
            return None
        parts, final = done
        if voice is not None:
            final = final.with_name(final.stem + "_dub.mp4")
        return parts, final, voice

    def _stop_screen_record(self):
        from .screen_recorder import assemble
        self._waiting_for_play = False
        self._reset_rec_buttons()
        # Giữ nguyên khung sau khi dừng (về màu xanh dương #38bdf8 chờ lần quay tiếp); bấm ✕ để tắt khung
        if hasattr(self, "_rec_border") and getattr(self, "_pending_region", None) is not None:
            self._show_rec_border("#38bdf8", "idle")
        job = self._end_capture()
        if job is None:
            self.c.status = "Đã dừng quay màn hình."
            return
        self.c.status = "Đang ghép video và giọng đọc…"
        self.screen_rec_btn.setEnabled(False)
        self.screen_rec_btn.setText("⏳ Đang lưu")

        def run():      # ghép file có thể mất vài giây tới vài chục giây: không chặn giao diện và giọng đọc
            out = assemble(*job)
            self.c.post(lambda: self._recording_saved(out))
        self._save_thread = threading.Thread(target=run, daemon=True)
        self._save_thread.start()

    def _recording_saved(self, out: Path):
        self._save_thread = None
        self._reset_rec_buttons()
        mb = out.stat().st_size / (1024 * 1024)
        self.c.status = f"Đã lưu video quay màn hình: {out.name} ({mb:.1f} MB)"
        self.video_editor_tab.load_video(out)
        try:
            open_path(out.parent)
        except OSError:
            pass

    def _toggle_dub_export(self):
        from .dub_export import DubExporter, ExportError
        if not hasattr(self, "_dub_exporter"):
            self._dub_exporter = DubExporter(self.c, Path(self.c.s.data) / "recordings")
        if self._dub_exporter.is_running:
            self._dub_exporter.cancel()
            self.dub_export_btn.setText("Đang huỷ…")
            return
        try:
            self._dub_exporter.start(self.seg_bar.segments, self.preview.cached_file(self.c.chrome_video_id or ""),
                                     self._dub_progress, self._dub_done)
        except ExportError as e:
            self.c.status = str(e)
            return
        self.dub_export_btn.setStyleSheet("background:#0f766e;color:#fff;font-weight:bold;")
        self._dub_progress(0, "bắt đầu")

    def _dub_progress(self, pct: int, text: str):
        if self.dub_export_btn.text() != "Đang huỷ…":
            self.dub_export_btn.setText(f"■ {pct}% · {text}")

    def _dub_done(self, out: Path | None, message: str):
        self.dub_export_btn.setText("🎬 Xuất lồng tiếng")
        self.dub_export_btn.setStyleSheet("")
        self.c.status = message
        if out is None:
            return
        self.video_editor_tab.load_video(out)
        from .downloader import reveal
        reveal(out)

    def _toggle_export_m4a(self):
        from .batch_export import BatchM4aExporter
        if not hasattr(self, "_m4a_exporter"):
            self._m4a_exporter = BatchM4aExporter()
        exp = self._m4a_exporter
        if exp.is_running:
            exp.cancel()
            self.export_m4a_btn.setText("⬇ .m4a")
            self.export_m4a_btn.setStyleSheet("")
            return
        try:
            out = exp.start(
                self.c,
                on_progress=lambda pct, _i, _tot: self.export_m4a_btn.setText(f"■ {pct}%"),
                on_done=lambda _p: (
                    self.export_m4a_btn.setText("⬇ .m4a"),
                    self.export_m4a_btn.setStyleSheet(""),
                ),
            )
            self.export_m4a_btn.setText("■ 0%")
            self.export_m4a_btn.setStyleSheet("background:#0f766e;color:#fff;font-weight:bold;")
            self.c.status = f"Bắt đầu xuất nhanh → {out.name}"
        except Exception as e:
            QMessageBox.warning(self, "Không xuất được .m4a", str(e))

    def _toggle_record(self):
        rec = self.c.player.recorder
        if rec.is_recording:
            out = rec.stop()
            self.rec_btn.setText("● Ghi")
            self.rec_btn.setStyleSheet("")
            self.rec_fmt.setEnabled(True)
            if out is not None:
                kb = out.stat().st_size / 1024.0
                self.c.status = f"Đã lưu ghi âm: {out.name} ({kb:.1f} KB) trong {out.parent}"
            else:
                self.c.status = "Đã dừng ghi âm (chưa có câu nào được đọc)."
            self.c.post(lambda: None)
            return
        fmt = self.rec_fmt.currentData() or "opus"
        try:
            out = rec.start(fmt)
            self.rec_btn.setText("■ Dừng")
            self.rec_btn.setStyleSheet("background:#b91c1c;color:#fff;font-weight:bold;")
            self.rec_fmt.setEnabled(False)
            self.c.status = f"Đang ghi âm → {out.name} (lưu tự động khi bấm Dừng)"
        except Exception as e:
            QMessageBox.warning(self, "Không ghi âm được", str(e))

    # ================================================================== cập nhật từ controller
    def _on_status(self, text: str):
        self.status_label.setText(text)

    def _show_title(self):
        c = self.c
        if self.video_title.text() != c.title:      # đặt lại chữ giống hệt sẽ làm mất phần đang bôi chọn
            self.video_title.setText(c.title)
        self.video_title_vi.setText(c.title_vi)
        self.video_title_vi.setVisible(bool(c.title_vi))

    def _edit_title(self):
        c = self.c
        store = c.store
        if store is None:
            return
        text, ok = QInputDialog.getText(self, "Tên video tiếng Việt", f"Tên gốc: {c.title}\n\nTên tiếng Việt (để trống = bỏ dòng này):",
                                        QLineEdit.Normal, c.title_vi)
        if ok and c.store is store:
            c.set_title_vi(text)

    def _on_changed(self):
        if self.c.source == "chrome" and self._pasting:   # Chrome bắt đầu lồng tiếng → về danh sách câu
            self._pasting = False
            self._cues_dirty = True
        self._refresh_ext()
        self._show_title()
        self.download_btn.setText("Huỷ tải" if self.c.downloading else "Tải video")
        self.download_btn.setEnabled(self.c.downloading or self.c.can_download)
        if self.c.piper and (self.engine.count() == 0):
            self._fill_engines()

    def _on_cues_changed(self):
        self._cues_dirty = True
        self.seg_bar.strip._changed()
        self.track_panel._update()
        st = self.c.store
        if st is not None and st.video_id != self._bar_store:
            # Sang video khác: vết cắt Đỏ của video trước không được áp lên video này (app sẽ bỏ dịch / bỏ đọc nhầm đoạn).
            if self._bar_store is not None:
                self.seg_bar.set_segments([])
            self._bar_store = st.video_id
        elif st is not None and self._bar_duration > 1 and abs(self.c.duration - self._bar_duration) > 0.5:
            k = self._bar_duration / self.c.duration
            self.seg_bar.strip.rescale(k)      # cả vết cắt lẫn khối ảnh / chữ
        self._bar_duration = self.c.duration if st is not None else 0.0

    def _cue_text(self, i: int, cue, translating: bool = False) -> str:
        if cue.state == SKIPPED:
            vi = "(không đọc)"
        elif cue.state == PENDING or cue.translation is None:
            vi = "… (đang dịch)" if translating else "…"
        else:
            vi = self.c.display_text(cue) or ""
        moved = " ⏱" if cue.orig is not None else ""        # đã dời giờ trên timeline
        return f"{time_short(cue.start)}{moved}   {cue.source or '(câu thêm tay)'}\n→ {vi}" + self._say_line(cue)

    def _sync_cue_list(self, tr: set[int] | None = None):
        cues = self.c.cues
        if tr is None:
            tr = self.c.translating_indices
        lst = self.cue_list
        if len(cues) != self._cue_count:
            self._cue_count = len(cues)
            self._last_speaking = None
            self._last_translating = set()
            lst.clear()
            for i, cue in enumerate(cues):
                lst.addItem(QListWidgetItem(self._cue_text(i, cue, i in tr)))
        else:
            for i, cue in enumerate(cues):
                it = lst.item(i)
                t = self._cue_text(i, cue, i in tr)
                if it.text() != t:
                    it.setText(t)
        if self._filter_active:
            self._apply_cue_filter()
        show_list = not self._pasting
        for w in (self.seg_bar, self.command_bar, self.retranslate_btn, self.export_srt_btn, self.dub_export_btn, self.export_m4a_btn,
                  self.save_proj_btn, self.clean_junk_btn, self.scan_ad_btn, *self.transports):
            w.setEnabled(bool(cues))
        self.empty_hint.setVisible(not cues)
        self.srt_box.setVisible(not show_list)
        self.paste_back_btn.setVisible(self._pasting)
        self.loaded_box.setVisible(show_list)
        self.left_transport.setVisible(show_list)

    def _watch_voices(self):
        """Có thêm giọng thì vẽ lại vạch giọng trên dải Lời đọc."""
        ready = (len(self.c.clips), self.c.generation, max(self.c.clips, default=-1))
        if ready != getattr(self, "_voices_drawn", None):
            self._voices_drawn = ready
            self.track_panel.cue_strip.update()
            self.seg_bar._refresh_info()

    def _sub_look(self) -> tuple[str, float]:
        return self.s.sub_style, sub_style.SIZES.get(self.s.sub_size, sub_style.SIZES["vua"])[1]

    def _current_subtitle(self, now: float) -> tuple[str, float]:
        """(lời dịch đang đọc, đã đọc tới đâu 0–1). Đang dừng thì lấy câu ở chỗ kim phát."""
        c = self.c
        cues = c.store.cues if c.store is not None else []
        idx = c.speaking_index
        if idx is None and not c.clock.playing:
            idx = next((k for k, q in enumerate(cues) if q.start <= now <= q.end), None)
        if idx is None or not 0 <= idx < len(cues) or not cues[idx].is_translated:
            return "", 0.0
        q = cues[idx]
        return (q.translation or "").strip(), max(0.0, min(1.0, (now - q.start) / max(0.1, q.end - q.start)))

    def _refresh_live(self):
        c = self.c
        if getattr(self, "_waiting_for_play", False) and c.clock.playing:
            self._begin_screen_record()
        tr = c.translating_indices
        last_tr = getattr(self, "_last_translating", set())
        if self._cues_dirty or tr != last_tr:
            self._cues_dirty = False
            self._sync_cue_list(tr)
        # Câu đang đọc: tô vàng nhạt; nếu tạm dừng thì giữ highlight ở dòng tại thời điểm hiện tại.
        now, dur = c.clock.time(), c.duration
        sp = c.speaking_index
        if sp is None and c.cues:
            for i, cue in enumerate(c.cues):
                if cue.start <= now:
                    sp = i
                else:
                    break
        if sp != self._last_speaking or tr != last_tr:
            affected = set(last_tr) | tr
            if self._last_speaking is not None:
                affected.add(self._last_speaking)
            if sp is not None:
                affected.add(sp)
            for idx in affected:
                if 0 <= idx < self.cue_list.count():
                    it = self.cue_list.item(idx)
                    it.setData(MARK_ROLE, "speak" if idx == sp else "tr" if idx in tr else None)
            if sp != self._last_speaking and sp is not None and sp < self.cue_list.count() and self._say_edit is None:
                self.cue_list.scrollToItem(self.cue_list.item(sp), QListWidget.PositionAtCenter)
            self._last_speaking = sp
            self._last_translating = set(tr)
        self._watch_voices()
        for bar in self.transports:
            bar.show_state(now, dur, c.clock.playing, c.clock.rate)
        if hasattr(self, "seg_bar"):
            ratio = min(1.0, max(0.0, now / max(1.0, dur)))
            self.seg_bar.set_playhead(ratio)
            # Nếu đang phát vào đoạn Đỏ -> nhảy thẳng qua đoạn Xanh kế tiếp (không đọc/phát đoạn Đỏ)
            rec = getattr(self, "_screen_recorder", None)
            # Tự tạm dừng quay khi YouTube hiện quảng cáo (.ad-showing) và tự quay tiếp khi hết quảng cáo
            if rec is not None:
                if c.ad_showing and rec.is_recording:
                    self._pause_capture("ad")
                    c.status = "⏸ Phát hiện quảng cáo YouTube — tự tạm dừng quay."
                elif not c.ad_showing and rec.paused and self._pause_why == "ad" and c.clock.playing:
                    if self._resume_capture():
                        c.status = "● Hết quảng cáo — tự tiếp tục quay."
            if c.clock.playing:
                want_keep = self.seg_bar.is_keep_at(ratio)
                if not want_keep:
                    nxt = self.seg_bar.next_keep_ratio(ratio)
                    if nxt is not None:
                        import time as _t
                        now_m = _t.monotonic()
                        if now_m - getattr(self, "_last_seg_skip", 0.0) > 0.6:
                            self._last_seg_skip = now_m
                            if nxt >= 0.999:
                                c.toggle_play()
                            else:
                                c.seek(nxt * max(1.0, dur) + 0.05)
                if rec is not None and rec.is_recording and not want_keep:
                    self._pause_capture("seg")
                elif rec is not None and rec.paused and self._pause_why == "seg" and want_keep:
                    self._resume_capture()
                # Đồng bộ: chỉ tạm dừng ở đoạn Xanh khi câu hiện tại thực sự CHƯA DỊCH xong (để không xung đột bộ chờ giọng của scheduler)
                cur_cue = c.store.cue_at(now) if c.store else None
                if want_keep and c.is_translating and cur_cue is not None and cur_cue.state == PENDING:
                    c.toggle_play()
                    if rec is not None and rec.is_recording:
                        self._pause_capture("hold")
                    self._hold_not_ready, self._hold_store = True, c.store
                    c.status = "Đang chờ dịch xong câu hiện tại cho đoạn Xanh…"
                elif want_keep:   # chạy bình thường: quên lần chờ cũ, để lát nữa người dùng bấm dừng thì không tự phát lại
                    self._hold_not_ready = False
                    if rec is not None and rec.paused and self._pause_why == "hold":
                        self._resume_capture()
            elif getattr(self, "_hold_not_ready", False) and c.store is not self._hold_store:
                self._hold_not_ready = False        # đã mở video khác trong lúc chờ: đừng tự phát video mới
            elif getattr(self, "_hold_not_ready", False) and c.cues:
                cur_cue = c.store.cue_at(now)
                if not c.is_translating or cur_cue is None or cur_cue.state != PENDING:
                    self._hold_not_ready = False
                    c.toggle_play()
                    if rec is not None and rec.paused and self._pause_why == "hold":
                        self._resume_capture()
        rb = getattr(self, "_rec_border", None)
        sub = self._current_subtitle(now)
        style, scale = self._sub_look()
        if rb is not None and rb._sub_geom is not None:
            look = (*sub, style, scale, self.s.matte)
            if look != getattr(self, "_last_rec_sub", None):
                self._last_rec_sub = look
                # Chọn "bật / tắt được" thì chỉ video xuất ra không vẽ chữ; lúc quay vẫn cần chữ (tắt bằng nút CC)
                rb.sub_style, rb.sub_scale = "capcut" if style == sub_style.SOFT else style, scale
                rb.matte = self.s.matte
                rb.set_subtitle(*sub)
                rb.place_matte()
        self.preview.canvas.set_subtitle("" if style == sub_style.SOFT else sub[0], sub[1], style, scale, self.s.matte)
        tp = getattr(self, "track_panel", None)
        if tp is not None:
            geom = rb._sub_geom if (rb is not None and rb._sub_geom is not None) else None
            tp.sync_stage(geom, c.clock.time() / max(1.0, c.duration))
        self.preview.sync(c.chrome_video_id or "", c.page_url, now, dur, c.clock.playing, c.clock.rate, c.ad_showing,
                          media=c.media)
        total = len(c.cues)
        self.count_label.setText(f"{total} câu · bấm một câu để nghe" if c.source == "manual"
                                 else f"{total} câu · bấm một câu để tua video tới đó")
        parts = []
        if total:
            parts.append(f"Đã dịch {c.translated_count}/{total}")
            parts.append(f"có sẵn giọng {c.voiced_ahead} câu tới")
        if c.lag_text:
            parts.append(c.lag_text)
        self.stats_label.setText(" · ".join(parts))
        self.retranslate_btn.setEnabled(bool(total))

    def _open_current_yt_url(self):
        import webbrowser
        url = self.c.page_url or video_url(self.c.chrome_video_id or "")
        if url:
            webbrowser.open(url)

    def closeEvent(self, e):
        """Tắt mọi thứ app đã mở. Từng bước tách riêng: một bước lỗi không được bỏ sót các bước sau
        (sót ffmpeg quay màn hình là nó quay tiếp ngầm tới khi đầy ổ đĩa)."""
        self._timer.stop()
        self._autosave_timer.stop()
        for step in (self._autosave_project, self.preview.shutdown, self.video_editor_tab.shutdown,
                     self._finish_recordings, self.command_bar.close_all, self.edit_command_bar.close_all, self.track_panel.close_stage, self.c.shutdown):
            try:
                step()
            except Exception as ex:   # noqa: BLE001
                debug_log(f"đóng app: {getattr(step, '__name__', step)}: {type(ex).__name__}: {ex}")
        super().closeEvent(e)

    def _finish_recordings(self):
        from .screen_recorder import assemble
        if self._save_thread is not None:
            self._save_thread.join(timeout=120)
        job = self._end_capture()
        if job is not None:
            assemble(*job)
        if hasattr(self, "_dub_exporter"):
            self._dub_exporter.shutdown()
        self.c.player.recorder.stop()
        if hasattr(self, "_m4a_exporter"):
            self._m4a_exporter.cancel()
        if hasattr(self, "_rec_border"):
            self._rec_border.hide()
