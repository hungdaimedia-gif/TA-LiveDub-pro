"""Timeline cắt video: một khối gồm hàng nút, thước giờ, dải Video (giữ / bỏ), các dải lớp và dòng tóm tắt.

  - Rê / click trên thước thời gian: tua video trực tiếp.
  - C: Cắt (click vào dải Video). V: Chọn đoạn, hoặc nắm kéo mốc cắt qua lại. S: tách tại kim phát.
  - Dải "Lời đọc" (cue_track.py): dời / kéo dài từng câu, giọng đọc theo.
  - Delete / Backspace: đổi đoạn đang chọn thành ĐỎ (bỏ) hoặc XANH (giữ); đang chọn ảnh / chữ thì xoá khối đó.
  - Nam châm: mốc cắt và mép khối tự hít vào kim phát, mép khác, đầu câu phụ đề. Giữ Alt để tạm tắt.
  - Ctrl+Z / Ctrl+Y: hoàn tác / làm lại, chung cho vết cắt và các lớp.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget

from .ui_widgets import FlowLayout

PLAYHEAD = QColor("#f8fafc")
SNAP = QColor("#2dd4bf")
SELECTED = QColor("#fde047")
TRACK_BG = QColor("#0f1420")


def paint_guides(p: QPainter, strip: "_Strip", h: int):
    """Vạch nam châm + kim phát. Mọi dải vẽ cùng một toạ độ nên nhìn thành một đường."""
    if strip.snap_ratio is not None:
        p.setPen(QPen(SNAP, 2))
        x = int(strip.snap_ratio * strip.width())
        p.drawLine(x, 0, x, h)
    p.setPen(QPen(PLAYHEAD, 2))
    x = int(strip.playhead * strip.width())
    p.drawLine(x, 0, x, h)


def _fmt_time(sec: float) -> str:
    s = max(0, int(round(sec)))
    if s >= 3600:
        return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"


class TimelineScroll(QScrollArea):
    """Vùng cuộn ngang có zoom chứa mọi dải của timeline.

    Bề rộng nội dung luôn = bề rộng khung nhìn × zoom (kể cả 1×): chỉ một cách tính nên đổi zoom hay kéo giãn
    cửa sổ không nhảy qua lại giữa hai chế độ. Đổi cỡ cửa sổ thì giữ nguyên mốc thời gian ở mép trái.
    """

    zoom_wheel = Signal(float, float)       # nhân zoom với, vị trí chuột trong khung nhìn (0–1)

    def __init__(self, content: QWidget, content_height: int, parent=None):
        super().__init__(parent)
        self.zoom = 1.0
        self._content_h = content_height
        self._left = 0.0          # mốc (0–1) đang nằm ở mép trái
        self._placing = False
        self.setWidgetResizable(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setMinimumWidth(80)
        self.setFixedHeight(content_height + 8)
        self.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:horizontal { background: #0f131c; height: 7px; border-radius: 3px; }"
            "QScrollBar::handle:horizontal { background: #334155; border-radius: 3px; min-width: 28px; }"
            "QScrollBar::handle:horizontal:hover { background: #475569; }"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }"
        )
        self.setWidget(content)
        self.horizontalScrollBar().valueChanged.connect(self._remember_left)

    def set_content_height(self, h: int):
        self._content_h = h
        self.setFixedHeight(h + 8)
        self._place()

    def follow(self, old: float, new: float):
        """Đang phóng to mà kim chạy khỏi khung nhìn thì lật trang theo. Người dùng đã cuộn đi chỗ khác thì để yên."""
        span = 1.0 / self.zoom
        if self.zoom > 1.0 and self._left <= old <= self._left + span and not self._left <= new <= self._left + span:
            self._left = max(0.0, min(1.0 - span, new - span * 0.1))
            self._place()

    def _remember_left(self, value: int):
        if not self._placing:
            self._left = value / max(1, self.widget().width())

    def _place(self):
        w = max(1, round(self.viewport().width() * self.zoom))
        self._placing = True
        self.widget().setFixedSize(w, self._content_h)
        self.horizontalScrollBar().setRange(0, max(0, w - self.viewport().width()))
        self.horizontalScrollBar().setValue(round(self._left * w))
        self._placing = False

    def set_zoom(self, zoom: float, center: float = 0.0, at: float | None = None):
        """Đổi zoom, đưa mốc `center` (0–1, thường là kim phát) vào giữa khung nhìn. Có `at` (0–1 theo khung nhìn) thì
        giữ nguyên mốc đang nằm ở đó."""
        keep = self._left + (at or 0.0) / self.zoom
        self.zoom = max(1.0, float(zoom))
        span = 1.0 / self.zoom
        self._left = max(0.0, min(1.0 - span, center - span / 2 if at is None else keep - at * span))
        self._place()

    def wheelEvent(self, e):
        """Ctrl + lăn: phóng to tại chuột. Shift + lăn: cuộn ngang. Lăn thường: để trang cuộn dọc như cũ."""
        step = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            at = max(0.0, min(1.0, e.position().x() / max(1, self.viewport().width())))
            self.zoom_wheel.emit(1.25 ** (step / 120), at)
            e.accept()
        elif e.modifiers() & Qt.ShiftModifier or e.angleDelta().x():
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - step)
            e.accept()
        else:
            e.ignore()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()


class _Strip(QWidget):
    RULER_H = 18
    HEIGHT = 54
    SNAP_PX = 9
    SCRUB_EVERY = 0.12   # giữ chuột rê trên thước: gửi lệnh tua thưa ra, nhả chuột mới gửi mốc cuối

    changed = Signal()                       # khúc / lựa chọn / độ dài đổi: cập nhật dòng tóm tắt
    playhead_moved = Signal(float, float)    # mốc cũ, mốc mới
    snap_moved = Signal()

    def __init__(self, get_duration=lambda: 0.0, on_seek=None, parent=None):
        super().__init__(parent)
        self.layers = None                   # LayerTracks (ảnh / chữ) nếu có: hoàn tác và nam châm tính cả các khối này
        self.get_cue_starts = lambda: ()     # đầu câu phụ đề (giây) cho nam châm
        self.snap_on = True
        self.snap_ratio: float | None = None  # mốc đang hít, vẽ vạch xanh ngọc qua mọi dải
        self._get_duration = get_duration
        self._on_seek = on_seek
        self.setFixedHeight(self.HEIGHT)
        self.setMouseTracking(True)
        self.segments: list[list] = [[0.0, 1.0, True]]
        self.selected_idx: int | None = None
        self._history: list[tuple] = []      # (khúc, khúc đang chọn, các khối ảnh / chữ, các câu đọc)
        self._redo: list[tuple] = []
        self.playhead: float = 0.0
        self.mode: str = "V"
        self._drag_node_idx: int | None = None
        self._drag_saved = False             # đã ghi lịch sử cho lần kéo này chưa (bấm mà không kéo thì không ghi)
        self._scrubbing_ruler: bool = False
        self._hover_ratio: float | None = None
        self._scrub_at = 0.0
        self._scrub_pending: float | None = None
        self._seen_duration = 0.0

    def _min_gap(self) -> float:
        """Khúc ngắn nhất được phép: 0,3 giây (trước đây là 0,4 % độ dài: video 2 tiếng không cắt nổi khúc < 29 s)."""
        return min(0.005, 0.3 / max(1.0, float(self._get_duration() or 1.0)))

    def set_segments(self, segments):
        """Đặt lại toàn bộ khúc (mở dự án / video mới), xoá luôn lịch sử hoàn tác của video trước."""
        segs = sorted([max(0.0, min(1.0, float(s))), max(0.0, min(1.0, float(e))), bool(k)] for s, e, k in segments)
        self.segments = [x for x in segs if x[1] > x[0]] or [[0.0, 1.0, True]]
        self.segments[0][0], self.segments[-1][1] = 0.0, 1.0
        for left, right in zip(self.segments, self.segments[1:]):
            left[1] = right[0]
        self.selected_idx = None
        self._history.clear()
        self._redo.clear()
        self._drag_node_idx = None
        self._changed()

    def rescale(self, k: float):
        """Video dài thêm (Facebook / RedNote / Bilibili tách lời dần): vết cắt giữ nguyên số giây, phần mới là Xanh."""
        def fit(segs):
            # k > 1: mở lại cùng video khi mới tách được một phần lời → khúc nằm ngoài phần đã có thì bỏ
            out = [[s * k, min(1.0, e * k), keep] for s, e, keep in segs if s * k < 1.0]
            if out[-1][2]:
                out[-1][1] = 1.0
            elif out[-1][1] < 1.0:
                out.append([out[-1][1], 1.0, True])
            return out
        self.segments = fit(self.segments)
        for stack in (self._history, self._redo):
            stack[:] = [(fit(segs), None, [[(c, a * k, b * k) for c, a, b in track] for track in tracks], cues)
                        for segs, _sel, tracks, cues in stack]       # câu đọc lưu bằng giây nên không phải đổi
        if self.selected_idx is not None and self.selected_idx >= len(self.segments):
            self.selected_idx = None
        if self.layers is not None:
            self.layers.rescale(k)
        self._changed()

    def set_mode(self, mode: str):
        self.mode = "C" if mode.upper() == "C" else "V"
        self.setCursor(Qt.SplitHCursor if self.mode == "C" else Qt.PointingHandCursor)

    def _changed(self):
        self.update()
        self.changed.emit()

    def _snapshot(self) -> tuple:
        return ([list(seg) for seg in self.segments], self.selected_idx,
                self.layers.snapshot() if self.layers is not None else [],
                self.layers.cue_snapshot() if self.layers is not None else None)

    def _restore(self, snap: tuple):
        segs, sel, tracks, cues = snap
        self.segments = [list(seg) for seg in segs]
        self.selected_idx = sel
        if self.layers is not None:
            self.layers.restore(tracks)
            self.layers.restore_cues(cues)
        self._changed()

    def _push_history(self, snap: tuple | None = None):
        self._history.append(snap or self._snapshot())
        self._redo.clear()
        if len(self._history) > 100:
            self._history.pop(0)

    def undo(self) -> bool:
        if not self._history or self.dragging:
            return False
        self._redo.append(self._snapshot())
        self._restore(self._history.pop())
        return True

    def redo(self) -> bool:
        if not self._redo or self.dragging:
            return False
        self._history.append(self._snapshot())
        self._restore(self._redo.pop())
        return True

    @property
    def dragging(self) -> bool:
        return self._drag_node_idx is not None or (self.layers is not None and self.layers.dragging)

    def select(self, idx: int | None):
        """Chọn đoạn; chỉ một thứ được chọn trên cả timeline nên bỏ chọn khối ảnh / chữ."""
        self.selected_idx = idx
        if idx is not None and self.layers is not None:
            self.layers.clear_selection()
        self._changed()

    # ------------------------------------------------------------------ nam châm
    def snap(self, ratio: float, ignore=(), free: bool = False) -> tuple[float, bool]:
        """(mốc sau khi hít, có hít không). Kim phát và các mép ưu tiên hơn đầu câu: đầu câu dày đặc khi chưa phóng to."""
        if not self.snap_on or free or self.width() <= 0:
            return ratio, False
        tol = self.SNAP_PX / self.width()
        edges = [self.playhead, 0.0, 1.0, *(s for s, _e, _k in self.segments)]
        if self.layers is not None:
            edges += self.layers.edges()
        dur = max(1.0, float(self._get_duration() or 1.0))
        for points in (edges, (t / dur for t in self.get_cue_starts())):
            near = [p for p in points if abs(p - ratio) <= tol and all(abs(p - x) > 1e-9 for x in ignore)]
            if near:
                return min(near, key=lambda p: abs(p - ratio)), True
        return ratio, False

    def show_snap(self, ratio: float | None):
        if ratio != self.snap_ratio:
            self.snap_ratio = ratio
            self.update()
            self.snap_moved.emit()

    def split_at(self, ratio: float):
        gap = self._min_gap()
        r = float(ratio)          # sát mép một khúc thì không tách (khỏi sinh mẩu vụn 0,3 giây)
        had_cuts = len(self.segments) > 1
        for i, (s, e, keep) in enumerate(self.segments):
            if s + gap * 0.8 < r < e - gap * 0.8:
                self._push_history()
                self.segments[i:i + 1] = [[s, r, keep], [r, e, keep]]
                # Lần cắt 1: tự chọn đoạn phía sau gạch trắng; lần cắt 2+: tự chọn đoạn ở giữa 2 gạch trắng
                self.select(i if had_cuts else i + 1)
                return

    def toggle_selected(self):
        if self.selected_idx is not None and 0 <= self.selected_idx < len(self.segments):
            self._push_history()
            self.segments[self.selected_idx][2] = not self.segments[self.selected_idx][2]
            self._changed()

    def is_keep_at(self, ratio: float) -> bool:
        for s, e, keep in self.segments:
            if s <= ratio <= e:
                return bool(keep)
        return True

    def next_keep_ratio(self, ratio: float) -> float | None:
        """Trả về mốc bắt đầu đoạn Xanh kế tiếp nếu `ratio` đang nằm trong đoạn Đỏ."""
        for i, (s, e, keep) in enumerate(self.segments):
            if s <= ratio <= e:
                if keep:
                    return None
                for j in range(i + 1, len(self.segments)):
                    if self.segments[j][2]:
                        return float(self.segments[j][0])
                return 1.0  # không còn đoạn xanh nào -> nhảy tới cuối
        return None

    def reset(self):
        if len(self.segments) > 1 or not self.segments[0][2]:
            self._push_history()
        self.segments = [[0.0, 1.0, True]]
        self.selected_idx = None
        self._changed()

    def set_playhead(self, ratio: float):
        if self._scrubbing_ruler:
            return   # đang rê chuột: kim theo chuột, không để đồng hồ kéo về chỗ cũ
        was = self.playhead
        old = int(was * self.width())
        self.playhead = max(0.0, min(1.0, float(ratio)))
        new = int(self.playhead * self.width())
        dur = float(self._get_duration() or 1.0)
        if dur != self._seen_duration:
            self._seen_duration = dur
            self._changed()
        elif new != old:   # chỉ vẽ lại hai vệt hẹp quanh kim, không vẽ cả dải (10× rộng hơn 10.000 px)
            self.update(old - 6, 0, 13, self.height())
            self.update(new - 6, 0, 13, self.height())
        if new != old:
            self.playhead_moved.emit(was, self.playhead)

    def _find_node(self, x_px: float, tol_px: float = 7.0) -> int | None:
        w = max(1, self.width())
        for i in range(1, len(self.segments)):
            if abs(x_px - self.segments[i][0] * w) <= tol_px:
                return i
        return None

    def _seek_ratio(self, ratio: float):
        r = max(0.0, min(1.0, ratio))
        was, self.playhead = self.playhead, r
        self.update()
        self.playhead_moved.emit(was, r)
        now = time.monotonic()
        if now - self._scrub_at < self.SCRUB_EVERY:
            self._scrub_pending = r
            return
        self._scrub_at, self._scrub_pending = now, None
        if self._on_seek:
            self._on_seek(r)

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton or self.width() <= 0:
            return
        x, y = e.position().x(), e.position().y()
        ratio = max(0.0, min(1.0, x / self.width()))
        # Bấm trên thước thời gian -> tua video ngay lập tức
        if y <= self.RULER_H:
            self._scrubbing_ruler = True
            self._scrub_at = 0.0
            self._seek_ratio(ratio)
            return
        if self.mode == "C":
            self.split_at(self.snap(ratio, free=bool(e.modifiers() & Qt.AltModifier))[0])
            return
        # Chế độ V: nắm vạch node để kéo, hoặc click giữa 2 gạch trắng để CHỌN khúc
        idx = self._find_node(x)
        if idx is not None:
            self._drag_node_idx, self._drag_saved = idx, False
            self.setCursor(Qt.SizeHorCursor)
            return
        for i, (s, en, _keep) in enumerate(self.segments):
            if s <= ratio <= en:
                self.select(i)
                return

    def mouseMoveEvent(self, e):
        if self.width() <= 0:
            return
        x, y = e.position().x(), e.position().y()
        ratio = max(0.0, min(1.0, x / self.width()))
        self._hover_ratio = ratio
        dur = max(1.0, float(self._get_duration() or 1.0))

        if self._scrubbing_ruler:
            self._seek_ratio(ratio)
            return

        if self._drag_node_idx is not None:
            i = self._drag_node_idx
            gap = self._min_gap()
            lo = self.segments[i - 1][0] + gap
            hi = self.segments[i][1] - gap
            if hi < lo:
                return
            if not self._drag_saved:
                self._push_history()
                self._drag_saved = True
            r, hit = self.snap(ratio, ignore=(self.segments[i][0],), free=bool(e.modifiers() & Qt.AltModifier))
            r = max(lo, min(hi, r))
            self.show_snap(r if hit else None)
            self.segments[i - 1][1] = r
            self.segments[i][0] = r
            self._hover_ratio = r
            self._changed()
            return

        if self.mode == "C" and y > self.RULER_H:      # vạch rê chỉ đúng chỗ sẽ cắt
            self._hover_ratio, hit = self.snap(ratio, free=bool(e.modifiers() & Qt.AltModifier))
            self.show_snap(self._hover_ratio if hit else None)
        else:
            self.show_snap(None)
        if y <= self.RULER_H:
            self.setCursor(Qt.SizeHorCursor)
        elif self.mode == "V":
            self.setCursor(Qt.SizeHorCursor if self._find_node(x) is not None else Qt.PointingHandCursor)
        else:
            self.setCursor(Qt.SplitHCursor)
        self.update()

    def leaveEvent(self, _e):
        self._hover_ratio = None
        self.show_snap(None)
        self.update()

    def mouseReleaseEvent(self, _e):
        self._scrubbing_ruler = False
        if self._scrub_pending is not None:
            r, self._scrub_pending = self._scrub_pending, None
            if self._on_seek:
                self._on_seek(r)
        self._drag_node_idx = None
        self.show_snap(None)
        self.setCursor(Qt.PointingHandCursor if self.mode == "V" else Qt.SplitHCursor)

    def paintEvent(self, ev):
        p = QPainter(self)
        w, h = self.width(), self.height()
        x_lo, x_hi = ev.rect().left() - 60, ev.rect().right() + 60   # chỉ vẽ phần đang lộ ra
        rh = self.RULER_H
        dur = max(1.0, float(self._get_duration() or 1.0))

        # 1) Thước thời gian
        p.fillRect(0, 0, w, rh, QColor("#0b1220"))
        ticks = max(4, w // 95)   # phóng to thì vạch giờ dày theo
        p.setPen(QColor("#94a3b8"))
        f = p.font()
        f.setPointSize(7)
        p.setFont(f)
        for k in range(max(0, int(x_lo / w * ticks)), min(ticks, int(x_hi / w * ticks) + 1) + 1):
            r = k / ticks
            tx = int(r * w)
            if not x_lo <= tx <= x_hi:
                continue
            p.drawLine(tx, rh - 5, tx, rh)
            lbl = _fmt_time(r * dur)
            lx = tx - 14 if 0 < k < ticks else (2 if k == 0 else w - 34)
            p.drawText(lx, rh - 5, lbl)

        # 2) Dải Video: Xanh = giữ, Đỏ gạch chéo = bỏ
        p.fillRect(0, rh, w, h - rh, TRACK_BG)
        f.setPointSize(8)
        f.setBold(True)
        p.setFont(f)
        p.setRenderHint(QPainter.Antialiasing)
        for i, (s, e, keep) in enumerate(self.segments):
            x1, x2 = s * w, e * w
            if x2 < x_lo or x1 > x_hi:
                continue
            box = QRectF(x1 + 1, rh + 3, max(1.0, x2 - x1 - 2), h - rh - 6)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#17694a" if keep else "#7f1d1d"))
            p.drawRoundedRect(box, 4, 4)
            seen = box.intersected(QRectF(x_lo, 0, x_hi - x_lo, h))
            if not keep:
                p.setBrush(QBrush(QColor(248, 113, 113, 150), Qt.BDiagPattern))
                p.drawRect(seen)
            chosen = i == self.selected_idx
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(SELECTED if chosen else QColor("#2f9e74" if keep else "#dc2626"), 2.5 if chosen else 1))
            p.drawRoundedRect(box.adjusted(1, 1, -1, -1) if chosen else box, 4, 4)
            # Nhãn: canh giữa phần đang nhìn thấy, để phóng to vẫn đọc được
            text = ("GIỮ  " if keep else "BỎ  ") + f"{_fmt_time(s * dur)} – {_fmt_time(e * dur)}"
            fm = p.fontMetrics()
            if fm.horizontalAdvance(text) + 16 > box.width():
                text = "GIỮ" if keep else "BỎ"
            if (tw := fm.horizontalAdvance(text)) + 8 <= box.width():
                shown = box.intersected(QRectF(self.visibleRegion().boundingRect()))
                if shown.width() < tw + 8:
                    shown = box
                label = QRectF(shown.center().x() - tw / 2 - 5, box.center().y() - 8, tw + 10, 16)
                if not keep:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#7f1d1d"))
                    p.drawRoundedRect(label, 3, 3)
                p.setPen(QColor("#ffffff"))
                p.drawText(label, Qt.AlignCenter, text)
        for s, _e, _k in self.segments[1:]:                # tay nắm ở mỗi mốc cắt
            if x_lo <= s * w <= x_hi:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#f8fafc"))
                p.drawRoundedRect(QRectF(s * w - 2, rh + 8, 4, h - rh - 16), 2, 2)
        p.setRenderHint(QPainter.Antialiasing, False)
        f.setPointSize(7)
        p.setFont(f)

        # 3) Đường rê chuột + badge thời gian thực ngay trên thước
        if self._hover_ratio is not None:
            hx = int(self._hover_ratio * w)
            p.setPen(QPen(QColor(255, 255, 255, 130), 1))
            p.drawLine(hx, 0, hx, h)
            hlbl = _fmt_time(self._hover_ratio * dur)
            bx = max(2, min(w - 42, hx - 19))
            p.fillRect(bx, 1, 38, 13, QColor("#0284c7"))
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(bx, 1, 38, 13), Qt.AlignCenter, hlbl)

        # 4) Vạch nam châm và kim phát (chạy liền qua cả các dải bên dưới)
        paint_guides(p, self, h)
        px = self.playhead * w
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(PLAYHEAD)
        p.drawPolygon(QPolygonF([QPointF(px - 5, 0), QPointF(px + 5, 0), QPointF(px + 5, 5), QPointF(px, 11), QPointF(px - 5, 5)]))


class SegmentBar(QFrame):
    """Khối timeline hoàn chỉnh. `layers` (LayerTracks) thêm các dải ảnh / chữ; không có thì chỉ có dải Video."""

    LABEL_W = 84
    MAX_PX_PER_SEC = 60       # phóng to tối đa: 1 giây rộng chừng này, đủ để canh từng câu trong video dài

    def __init__(self, get_ratio=lambda: 0.0, get_duration=lambda: 0.0, on_seek=None, layers=None,
                 get_cue_starts=None, parent=None):
        super().__init__(parent)
        self._get_ratio = get_ratio
        self._get_duration = get_duration
        self.layers = layers
        self.strip = _Strip(get_duration=get_duration, on_seek=on_seek)
        if get_cue_starts is not None:
            self.strip.get_cue_starts = get_cue_starts
        self.setObjectName("timeline")
        self.setStyleSheet(
            "QFrame#timeline { background: #141925; border: 1px solid #2b354c; border-radius: 10px; }"
            "QFrame#timeline QLabel { color: #94a3b8; font-size: 11px; border: none; background: transparent; }"
            "QFrame#timeline QPushButton { background: #1e2638; color: #e2e8f0; border: 1px solid #334155;"
            " border-radius: 6px; padding: 4px 8px; font-size: 11px; }"
            "QFrame#timeline QPushButton:hover { background: #29344c; }"
            "QFrame#timeline QPushButton:disabled { color: #56627a; background: #181f2e; }"
            "QFrame#timeline QPushButton:checked { background: #0369a1; color: #ffffff; border-color: #38bdf8; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 6)
        root.setSpacing(6)

        self.undo_btn = self._button("↶", "Hoàn tác (Ctrl+Z)", self.strip.undo)
        self.redo_btn = self._button("↷", "Làm lại (Ctrl+Y)", self.strip.redo)
        self.v_btn = self._button("Chọn  V", "Bấm vào đoạn để chọn, nắm mốc cắt để kéo", lambda: self.set_mode("V"), True)
        self.c_btn = self._button("Cắt  C", "Bấm vào dải Video để đặt mốc cắt", lambda: self.set_mode("C"), True)
        self.cut_btn = self._button("✂ Tách  S", "Tách đoạn tại kim phát", self.split_at_playhead)
        self.del_btn = self._button("Giữ / Bỏ  Del", "Đổi đoạn đang chọn: Đỏ (bỏ) ↔ Xanh (giữ)", self.strip.toggle_selected)
        self.reset_btn = self._button("↺ Reset", "Xoá hết mốc cắt, giữ lại toàn bộ video (Ctrl+Z để lấy lại)", self.strip.reset)
        self.snap_btn = self._button("🧲 Nam châm", "Mốc cắt tự hít vào kim phát, mép khác và đầu câu phụ đề.\n"
                                     "Giữ phím Alt khi kéo để tạm tắt.", None, True)
        self.snap_btn.setChecked(True)
        self.snap_btn.toggled.connect(lambda on: setattr(self.strip, "snap_on", on))
        self.zoom_slider = QSlider(Qt.Horizontal)
        self.zoom_slider.setRange(0, 100)         # theo thang nhân: mỗi nấc phóng thêm cùng một tỉ lệ
        self.zoom_slider.setFixedWidth(84)
        self.zoom_slider.setToolTip("Phóng to timeline (hoặc Ctrl + lăn chuột trên timeline)")
        self.zoom_slider.valueChanged.connect(lambda v: self.set_zoom(self.max_zoom() ** (v / 100)))
        self.zoom_btn = self._button("1×", "Bấm để thu về vừa khung (1×)", lambda: self.set_zoom(1.0))
        self.zoom_btn.setFixedWidth(46)

        bar = FlowLayout(spacing=8)
        bar.addWidget(self._group(self.undo_btn, self.redo_btn))
        bar.addWidget(self._group(self.v_btn, self.c_btn))
        bar.addWidget(self._group(self.cut_btn, self.del_btn, self.reset_btn))
        bar.addWidget(self.snap_btn)
        if layers is not None:
            if layers.cue_strip is not None:
                self.add_cue_btn = self._button("+ Lời đọc", "Viết một câu để giọng đọc tại kim phát", layers.add_cue)
                bar.addWidget(self.add_cue_btn)
            self.add_img_btn = self._button("+ Ảnh / GIF", "Chèn ảnh / GIF tại kim phát", layers.add_overlay)
            self.add_text_btn = self._button("+ Chữ", "Chèn chữ tại kim phát", layers.add_text)
            self.del_layer_btn = self._button("🗑 Xoá khối", "Xoá khối đang chọn: câu đọc, ảnh hoặc chữ (Delete)", layers.delete_selected)
            self.fold_btn = self._button("▾ Lớp", "Thu gọn / mở các dải lời đọc, ảnh và chữ", None, True)
            self.fold_btn.setChecked(True)
            self.fold_btn.toggled.connect(self._fold)
            bar.addWidget(self._group(self.add_img_btn, self.add_text_btn, self.del_layer_btn))
            bar.addWidget(self.fold_btn)
        bar.addWidget(self._group(self.zoom_slider, self.zoom_btn))
        root.addLayout(bar)

        # Cột tên dải bên trái + vùng cuộn chứa mọi dải (một vùng cuộn nên các dải luôn thẳng nhau)
        labels = QVBoxLayout()
        inner = QWidget()
        inner.setObjectName("tracks")         # có tên thì menu / chú thích mở từ các dải không bị trong suốt theo
        inner.setStyleSheet("QWidget#tracks { background: transparent; }")
        tracks = QVBoxLayout(inner)
        for lay in (labels, tracks):
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
        labels.addSpacing(_Strip.RULER_H)
        self._layer_rows = []
        for name, w in (("🎬 Video", self.strip), *(layers.rows() if layers is not None else ())):
            lb = QLabel(name)
            lb.setFixedSize(self.LABEL_W, _Strip.HEIGHT - _Strip.RULER_H if w is self.strip else w.height())
            labels.addWidget(lb)
            tracks.addWidget(w)
            if w is not self.strip:
                self._layer_rows.append((lb, w))
        labels.addStretch(1)
        self.scroll = TimelineScroll(inner, self._tracks_height(True))
        self.scroll.zoom_wheel.connect(lambda k, at: self.set_zoom(self.scroll.zoom * k, at))
        # Nhãn canh theo phần đang nhìn thấy nên cuộn thì phải vẽ lại, không chỉ dời hình cũ
        self.scroll.horizontalScrollBar().valueChanged.connect(lambda _v: [w.update() for w in (self.strip, *(w for _lb, w in self._layer_rows))])
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(4)
        body.addLayout(labels)
        body.addWidget(self.scroll, 1)
        root.addLayout(body)

        self.info = QLabel()
        self.info.setTextFormat(Qt.RichText)
        self.info.setWordWrap(True)
        root.addWidget(self.info)

        if layers is not None:
            layers.attach(self.strip)
        self.strip.changed.connect(self._refresh_info)
        self.strip.playhead_moved.connect(self._on_playhead)
        self.set_mode("V")
        self._refresh_info()

    @staticmethod
    def _button(text: str, tip: str, slot, checkable: bool = False) -> QPushButton:
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setFocusPolicy(Qt.NoFocus)          # phím Space / Delete luôn dành cho timeline
        if slot is not None:
            b.clicked.connect(lambda *_: slot())
        return b

    @staticmethod
    def _group(*widgets) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        for w in widgets:
            lay.addWidget(w)
        return box

    def _tracks_height(self, layers_open: bool) -> int:
        return _Strip.HEIGHT + (sum(w.height() for _lb, w in self._layer_rows) if layers_open else 0)

    def _fold(self, is_open: bool):
        for lb, w in self._layer_rows:
            lb.setVisible(is_open)
            w.setVisible(is_open)
        self.fold_btn.setText("▾ Lớp" if is_open else "▸ Lớp")
        self.scroll.set_content_height(self._tracks_height(is_open))

    def _on_playhead(self, old: float, new: float):
        if self.layers is not None:
            self.layers.refresh_playhead(old, new)
        if not self.strip.dragging and not self.strip._scrubbing_ruler:
            self.scroll.follow(old, new)

    def _refresh_info(self):
        st = self.strip
        dur = max(0.0, float(self._get_duration() or 0.0))
        kept = sum(e - s for s, e, k in st.segments if k) * dur
        parts = []
        picked = self.layers.describe_selected(dur) if self.layers is not None else ""
        if picked:
            parts.append(picked)
        elif st.selected_idx is not None and st.selected_idx < len(st.segments):
            s, e, keep = st.segments[st.selected_idx]
            word = "<b style='color:#4ade80'>GIỮ</b>" if keep else "<b style='color:#f87171'>BỎ</b>"
            parts.append(f"Đang chọn: {word} {_fmt_time(s * dur)} – {_fmt_time(e * dur)} ({_fmt_time((e - s) * dur)})")
        else:
            parts.append("Bấm vào một đoạn để chọn")
        parts.append(f"Giữ <b style='color:#4ade80'>{_fmt_time(kept)}</b> · Bỏ <b style='color:#f87171'>{_fmt_time(dur - kept)}</b>")
        parts.append(f"{len(st.segments)} đoạn")
        if self.layers is not None:
            parts.append(f"{len(self.layers.overlays)} ảnh · {len(self.layers.texts)} chữ")
            self.del_layer_btn.setEnabled(bool(picked))
        self.info.setText(" &nbsp;|&nbsp; ".join(parts))
        self.undo_btn.setEnabled(bool(st._history))
        self.redo_btn.setEnabled(bool(st._redo))
        self.del_btn.setEnabled(st.selected_idx is not None)

    def set_mode(self, mode: str):
        self.strip.set_mode(mode)
        self.v_btn.setChecked(self.strip.mode == "V")
        self.c_btn.setChecked(self.strip.mode == "C")

    def split_at_playhead(self):
        """Phím S: đang chọn một câu đọc thì tách câu, không thì tách đoạn video."""
        if self.layers is None or not self.layers.split_cue():
            self.strip.split_at(self._get_ratio())

    def delete_selected(self):
        """Phím Delete: khối ảnh / chữ đang chọn thì xoá, còn lại đổi Giữ / Bỏ đoạn video đang chọn."""
        if self.layers is None or not self.layers.delete_selected():
            self.strip.toggle_selected()

    @property
    def segments(self) -> list[list]:
        return self.strip.segments

    def set_segments(self, segments):
        self.strip.set_segments(segments)

    def max_zoom(self) -> float:
        return max(10.0, float(self._get_duration() or 0) * self.MAX_PX_PER_SEC / max(80, self.scroll.viewport().width()))

    def set_zoom(self, z: float, at: float | None = None):
        """at: vị trí chuột trong khung nhìn (0–1), giữ nguyên mốc giờ dưới chuột. Không có thì đưa kim phát vào giữa."""
        top = self.max_zoom()
        z = max(1.0, min(top, float(z)))
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(round(100 * math.log(z) / math.log(top)))
        self.zoom_slider.blockSignals(False)
        self.zoom_btn.setText((f"{z:.0f}×" if z >= 10 else f"{round(z, 1):g}×").replace(".", ","))
        self.scroll.set_zoom(z, self.strip.playhead, at)

    def set_playhead(self, ratio: float):
        self.strip.set_playhead(ratio)

    def is_keep_at(self, ratio: float) -> bool:
        return self.strip.is_keep_at(ratio)

    def next_keep_ratio(self, ratio: float) -> float | None:
        return self.strip.next_keep_ratio(ratio)
