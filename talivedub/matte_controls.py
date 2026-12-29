"""Ô chọn viền đen và hai thanh trượt Trên / Dưới. Tab Lồng tiếng và tab Cắt & Xuất mỗi tab một bộ riêng."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QWidget

from . import sub_style
from .ui_widgets import SeekSlider


class MatteControls(QObject):
    def __init__(self, canvas, get, save, parent=None):
        """canvas: khung xem trước có mép viền kéo được. get() / save(chuỗi): đọc và ghi cỡ viền đang dùng."""
        super().__init__(parent)
        self.canvas, self._get, self._save = canvas, get, save
        self.group: QWidget | None = None       # khung bọc hai thanh trượt, chỉ hiện khi có viền
        self.box = QComboBox()
        self.box.addItem("Viền: Không", "")
        for key, (name, *_r) in sub_style.MATTES.items():
            self.box.addItem(f"Viền: {name}", key)
        self.box.addItem("Viền: Tuỳ chỉnh", "t:")
        self.sliders: list[SeekSlider] = []
        self._values: list[QLabel] = []
        self.tune = QWidget()
        row = QHBoxLayout(self.tune)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(6)
        for i, name in enumerate(("Trên", "Dưới")):
            s = SeekSlider(Qt.Horizontal)
            s.setRange(0, round(sub_style.MATTE_MAX * 100))
            s.setFixedWidth(90)
            s.setToolTip(f"Viền {name.lower()}: phần trăm chiều cao video. Cũng có thể rê chuột lên khung xem trước rồi kéo mép viền.")
            value = QLabel("0%")
            value.setFixedWidth(32)
            s.valueChanged.connect(lambda v, k=i: self._slid(k, v))
            for w in (QLabel(name), s, value):
                row.addWidget(w)
            self.sliders.append(s)
            self._values.append(value)
        self.box.currentIndexChanged.connect(self._picked)
        canvas.matte_dragged.connect(self.set)

    def parts(self) -> tuple[float, float]:
        """(trên, dưới) theo phần chiều cao, tính cho khung hình đang xem."""
        size = self.canvas._picture_size()
        w, h = (size.width(), size.height()) if size.isValid() else (1920, 1080)
        top, bottom = sub_style.matte_bars(w * 10, h * 10, self._get())       # ×10: khung xem trước nhỏ, đỡ sai số làm tròn
        return top / (h * 10), bottom / (h * 10)

    def set(self, matte: str):
        self._save(matte)
        self.show()

    def _picked(self, _i):
        key = self.box.currentData()
        if key == "t:":                      # bắt đầu chỉnh từ viền đang có; chưa có thì lấy viền dưới 12 %
            key = sub_style.custom_matte(*self.parts()) or sub_style.custom_matte(0.0, 0.12)
        self.set(key)

    def _slid(self, side: int, value: int):
        parts = list(self.parts())           # bên kia giữ nguyên
        parts[side] = value / 100
        self.set(sub_style.custom_matte(*parts))

    def show(self):
        """Ô chọn và hai thanh trượt khớp với cỡ viền đang dùng."""
        matte = self._get()
        widgets = (self.box, *self.sliders)
        for x in widgets:
            x.blockSignals(True)
        self.box.setCurrentIndex(max(0, self.box.findData("t:" if matte.startswith("t:") else matte)))
        for s, value, part in zip(self.sliders, self._values, self.parts()):
            if not s.isSliderDown():
                s.setValue(round(part * 100))
            value.setText(f"{s.value()}%")
        for x in widgets:
            x.blockSignals(False)
        if self.group is not None and not any(s.isSliderDown() for s in self.sliders):
            self.group.setVisible(bool(matte))
