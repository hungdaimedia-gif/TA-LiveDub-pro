"""Thanh điều khiển phát: hoàn tác, câu trước / sau, phát, thời gian, thanh tua, tốc độ.

Cửa sổ chính đặt hai thanh (dưới khung video bên trái và trên timeline bên phải). Thanh không giữ trạng thái riêng:
bấm / kéo thì phát tín hiệu, còn hiển thị lấy từ `show_state()` mỗi 200 ms nên hai thanh luôn giống nhau.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .textutil import time_short
from .ui_widgets import SeekSlider

RATES = (("0,75×", 0.75), ("1×", 1.0), ("1,25×", 1.25), ("1,5×", 1.5))


class TransportBar(QWidget):
    undo = Signal()
    jump = Signal(int)          # -1 câu trước, 1 câu sau
    play = Signal()
    seek = Signal(float)        # 0–1
    rate_changed = Signal(float)

    def __init__(self, stacked: bool = False, parent=None):
        """stacked: thanh tua chiếm trọn một hàng, nút ở hàng dưới (chỗ hẹp vẫn dễ kéo)."""
        super().__init__(parent)
        self.undo_btn = self._button("↶", 36, "Hoàn tác bước cắt (Ctrl+Z)", 16)
        self.prev_btn = self._button("⏮", 36, "Nhảy về câu trước")
        self.play_btn = QPushButton("▶")
        self.play_btn.setObjectName("metal")
        self.play_btn.setFixedSize(44, 44)
        self.next_btn = self._button("⏭", 36, "Nhảy sang câu tiếp theo")
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setObjectName("time")
        self.slider = SeekSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.rate = QComboBox()
        for label, r in RATES:
            self.rate.addItem(label, r)
        self.rate.setCurrentIndex(1)

        self.undo_btn.clicked.connect(lambda: self.undo.emit())
        self.prev_btn.clicked.connect(lambda: self.jump.emit(-1))
        self.next_btn.clicked.connect(lambda: self.jump.emit(1))
        self.play_btn.clicked.connect(lambda: self.play.emit())
        self.slider.sliderReleased.connect(lambda: self.seek.emit(self.slider.value() / 1000))
        self.rate.activated.connect(lambda _i: self.rate_changed.emit(self.rate.currentData()))

        self._stacked = stacked
        if stacked:
            # Hai cột bên rộng bằng nhau nên nút Phát luôn nằm đúng giữa, bên dưới khung video.
            box = QVBoxLayout(self)
            box.setContentsMargins(2, 6, 2, 0)
            box.setSpacing(6)
            box.addWidget(self.slider)
            grid = QGridLayout()
            grid.setHorizontalSpacing(4)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(2, 1)
            self.time_label.setStyleSheet("font-size: 11px;")
            self.rate.setFixedWidth(70)
            grid.addWidget(self.time_label, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
            grid.addLayout(self._row(4, self.prev_btn, self.play_btn, self.next_btn), 0, 1)
            grid.addLayout(self._row(4, self.undo_btn, self.rate), 0, 2, Qt.AlignRight | Qt.AlignVCenter)
            box.addLayout(grid)
        else:
            row = self._row(6, self.undo_btn, self.prev_btn, self.play_btn, self.next_btn, self.time_label, self.slider,
                            self.rate)
            row.setStretchFactor(self.slider, 1)
            row.setContentsMargins(0, 0, 0, 0)
            self.setLayout(row)

    @staticmethod
    def _row(spacing: int, *widgets) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(spacing)
        for w in widgets:
            row.addWidget(w)
        return row

    @staticmethod
    def _button(text: str, size: int, tip: str, font: int = 14) -> QPushButton:
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setFixedSize(size, size)
        b.setStyleSheet(f"QPushButton {{ padding: 0; font-size: {font}px; font-weight: bold; }}")
        return b

    def show_state(self, now: float, duration: float, playing: bool, rate: float):
        dragging = self.slider.isSliderDown()
        if not dragging:
            self.slider.setValue(int(min(1.0, now / max(1e-6, duration)) * 1000))
        shown = self.slider.value() / 1000 * duration if dragging else now      # đang kéo: hiện mốc sẽ tới
        parts = [time_short(shown), time_short(duration)]
        if self._stacked:       # chỗ hẹp: bỏ phần mười giây
            parts = [x.split(".")[0] for x in parts]
        # Video trên 1 tiếng: bỏ dấu cách để không đẩy nút Phát lệch khỏi giữa
        self.time_label.setText(("/" if self._stacked and len(parts[1]) > 5 else " / ").join(parts))
        self.play_btn.setText("❚❚" if playing else "▶")
        i = self.rate.findData(round(rate, 2))
        if i >= 0 and i != self.rate.currentIndex() and not self.rate.view().isVisible():
            self.rate.setCurrentIndex(i)
