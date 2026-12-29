"""Khung xem trước của tab Cắt & Xuất: hình, viền đen, chữ và ảnh đúng như file sẽ xuất. Kéo thả ngay trên hình.

Rê chuột lên hình: kéo mép viền đen, kéo chữ / ảnh để dời, lăn chuột trên chữ / ảnh để phóng to nhỏ, bấm đúp vào chữ để sửa,
bấm phải để đổi màu / xoá. Khung dọc kiểu cắt: kéo chỗ trống sang hai bên để chọn phần hình muốn giữ.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImageReader, QMovie, QPainter, QPen
from PySide6.QtWidgets import QMenu, QSizePolicy, QWidget

from . import sub_style
from .edit_render import COLORS, SCALE, image_rect, paint_picture, paint_text, text_layout
from .yt_preview import VideoCanvas


class EditorCanvas(VideoCanvas):
    edited = Signal()              # chữ / ảnh / khung vừa bị kéo

    def __init__(self, parent=None):
        super().__init__(parent)
        self.layers = None         # LayerTracks
        self.frame, self.pan = "", 0.5
        self.ratio = 0.0
        self._images: dict[str, object] = {}      # đường dẫn → QImage | QMovie
        self._held: dict | None = None            # khối đang kéo
        self._hot: dict | None = None             # khối dưới chuột
        self._from = QPointF()
        self._pan_from: tuple[float, float] | None = None
        self.setMinimumHeight(200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def resizeEvent(self, e):
        QWidget.resizeEvent(self, e)              # chiếm hết chỗ trống, không ép cao theo 16:9

    # ------------------------------------------------------------------ hình học
    def _picture_size(self):
        if self._frame is None:
            return QSize()
        return QSize(self._frame.size() if not self.frame else QSize(1080, 1920)).scaled(self.size(), Qt.KeepAspectRatio)

    def _origin(self) -> QPointF:
        size = self._picture_size()
        return QPointF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2)

    def matte(self) -> str:
        return self._sub[4]

    def set_matte(self, matte: str):
        if matte != self._sub[4]:
            self._sub = (*self._sub[:4], matte)
            self.update()

    def set_ratio(self, ratio: float):
        self.ratio = ratio                        # khung hình mới sẽ tự vẽ lại; đang dừng thì cũng vẽ lại theo kim

    def forget_images(self):
        """Đổi video: bỏ ảnh đã nạp, dừng GIF đang chạy."""
        for x in self._images.values():
            if isinstance(x, QMovie):
                x.stop()
                x.deleteLater()
        self._images.clear()

    def _image_of(self, path: str):
        if path not in self._images:
            if path.lower().endswith(".gif"):
                m = QMovie(path, parent=self)
                m.frameChanged.connect(lambda _i: self.update())
                m.start()
                self._images[path] = m
            else:
                self._images[path] = QImageReader(path).read()
        x = self._images[path]
        return x.currentImage() if isinstance(x, QMovie) else x

    def _shown(self) -> list[tuple[str, dict, QRectF]]:
        """Các khối đang hiện ở kim phát, từ dưới lên: (loại, khối, ô trong khung hình)."""
        size = self._picture_size()
        if self.layers is None or not size.isValid():
            return []
        w, h, out = size.width(), size.height(), []
        for kind, clips in (("overlay", self.layers.overlays), ("text", self.layers.texts)):
            for c in clips:
                if not c["start"] <= self.ratio <= c["end"]:
                    continue
                if kind == "text":
                    out.append((kind, c, text_layout(c, w, h)[0]))
                else:
                    img = self._image_of(str(c.get("path") or ""))
                    if not img.isNull():
                        out.append((kind, c, image_rect(c, img.width(), img.height(), w, h)))
        return out

    def _layer_at(self, pos: QPointF):
        at = pos - self._origin()
        return next((x for x in reversed(self._shown()) if x[2].contains(at)), None)

    def _select(self, clip: dict | None):
        for st in self.layers.strips:
            if any(c is clip for c in st.clips):
                self.layers.select(st, next(i for i, c in enumerate(st.clips) if c is clip))

    # ------------------------------------------------------------------ chuột
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        hit = self._layer_at(e.position())
        if hit is not None:
            self._held, self._from = hit[1], e.position() - self._origin() - hit[2].topLeft()
            self._select(hit[1])
            self.update()
            return
        super().mousePressEvent(e)
        if self._grip is None and self.frame == "doc" and self._frame is not None:
            self._pan_from = (e.position().x(), self.pan)

    def mouseMoveEvent(self, e):
        if self._held is not None:
            size, clip = self._picture_size(), self._held
            box = next((r for _k, c, r in self._shown() if c is clip), None)
            if box is None:
                return
            at = e.position() - self._origin() - self._from
            for key, pos, room in (("rx", at.x(), size.width() - box.width()), ("ry", at.y(), size.height() - box.height())):
                if abs(room) > 1:
                    v = max(0.0, min(1.0, pos / room))
                    clip[key] = 0.5 if key == "rx" and abs(v - 0.5) < 0.02 else round(v, 4)      # gần giữa thì hít vào giữa
            self.update()
            return
        if self._pan_from is not None:
            x0, pan = self._pan_from
            src, size = self._frame.size(), self._picture_size()
            room = src.width() * max(size.width() / src.width(), size.height() / src.height()) - size.width()
            if room > 1:
                self.pan = max(0.0, min(1.0, pan - (e.position().x() - x0) / room))
                self.update()
            return
        if self._grip is None:
            hit = self._layer_at(e.position())
            hot = hit[1] if hit else None
            if hot is not self._hot:
                self._hot = hot
                self.update()
            if hot is not None:
                self.setCursor(Qt.SizeAllCursor)
                return
        super().mouseMoveEvent(e)
        if self._grip is None and self.frame == "doc" and self._grip_at(e.position().y()) is None:
            self.setCursor(Qt.SizeHorCursor)

    def mouseReleaseEvent(self, e):
        moved = self._held is not None or self._pan_from is not None
        self._held = self._pan_from = None
        super().mouseReleaseEvent(e)
        if moved:
            self.edited.emit()

    def leaveEvent(self, e):
        self._hot = None
        super().leaveEvent(e)

    def wheelEvent(self, e):
        hit = self._layer_at(e.position())
        if hit is None:
            return
        clip = hit[1]
        step = 1.08 if e.angleDelta().y() > 0 else 1 / 1.08
        clip["scale"] = round(max(SCALE[0], min(SCALE[1], float(clip.get("scale") or 1.0) * step)), 3)
        self.update()
        self.edited.emit()

    def mouseDoubleClickEvent(self, e):
        hit = self._layer_at(e.position())
        self._held = None
        if hit is not None and hit[0] == "text":
            self.layers.edit_text(next(i for i, c in enumerate(self.layers.texts) if c is hit[1]))

    def contextMenuEvent(self, e):
        hit = self._layer_at(QPointF(e.pos()))
        if hit is None:
            return
        kind, clip, _r = hit
        self._select(clip)
        menu = QMenu(self)
        if kind == "text":
            menu.addAction("Sửa chữ…").setData("edit")
            for name, color in COLORS.items():
                act = menu.addAction(f"Màu {name.lower()}")
                act.setData(color)
                act.setCheckable(True)
                act.setChecked((clip.get("color") or "#ffffff") == color)
            menu.addSeparator()
        menu.addAction("Xoá").setData("drop")
        act = menu.exec(e.globalPos())
        do = act.data() if act is not None else None
        menu.deleteLater()
        if do == "edit":
            self.layers.edit_text(next(i for i, c in enumerate(self.layers.texts) if c is clip))
        elif do == "drop":
            self.layers.delete_selected()
        elif do:
            clip["color"] = do
            self.edited.emit()
        self.update()

    # ------------------------------------------------------------------ vẽ
    def paintEvent(self, e):
        if self._frame is not None and self._image is None:
            self._image = self._frame.toImage()
        if self._frame is None or self._image.isNull():
            super().paintEvent(e)
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#05070b"))
        size = self._picture_size()
        w, h = size.width(), size.height()
        p.translate(self._origin())
        p.setClipRect(QRectF(0, 0, w, h))
        paint_picture(p, self._image, w, h, self.frame, self.pan)
        sub_style.paint_matte(p, w, h, self._sub[4])
        for kind, clip, box in self._shown():
            if kind == "text":
                _b, lines, px = text_layout(clip, w, h)
                paint_text(p, clip, box, lines, px)
            else:
                p.drawImage(box, self._image_of(str(clip["path"])))
            if clip is self._held or (clip is self._hot and self._over):
                p.setPen(QPen(QColor("#00e5ff"), 1.5))
                p.setBrush(Qt.NoBrush)
                p.drawRect(box)
        if self._grip or (self._over and self._held is None):
            self._paint_grips(p, w, h)
