"""Dải "Lời đọc" trên timeline: mỗi câu dịch là một khối. Khối nằm ở đâu thì giọng đọc ở đó, phụ đề hiện ở đó.

  - Kéo khối: dời giờ đọc. Giữ Shift khi kéo: dời luôn mọi câu phía sau.
  - Kéo mép: đổi độ dài, giọng tự nhanh lên cho vừa khối.
  - S: tách câu tại kim phát. Delete: không đọc câu này. Bấm đúp: sửa lời. Chuột phải: thêm lựa chọn.
  - Vạch sáng dưới khối là đoạn giọng thật sự đọc; phần đỏ là chỗ bị câu sau cắt.
Trong lúc kéo chỉ vẽ bóng, thả chuột mới sửa dữ liệu (bộ đọc đang chạy song song trên cùng danh sách câu).
"""
from __future__ import annotations

import bisect
import re

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QMenu, QToolTip, QWidget

from .cues import SKIPPED
from .segment_bar import SELECTED, TRACK_BG, paint_guides


def clock_text(t: float) -> str:
    """12.34 → 0:12,3"""
    n = max(0, round(t * 10))
    h, m, s, d = n // 36000, n // 600 % 60, n // 10 % 60, n % 10
    return (f"{h}:{m:02d}" if h else str(m)) + f":{s:02d},{d}"


class CueStrip(QWidget):
    EDGE_PX = 6
    GRAB_W = 10          # khối hẹp hơn chừng này px thì chỉ chọn được, phải phóng to mới kéo (kéo sẽ nhảy cả chục giây)

    def __init__(self, tracks, controller, on_edit, on_pick, on_reading):
        super().__init__()
        self.tracks = tracks
        self.c = controller
        self.on_edit = on_edit           # sửa lời: on_edit(số câu)
        self.on_reading = on_reading     # sửa cách đọc: on_reading(số câu)
        self.on_pick = on_pick           # vừa chọn: on_pick(số câu)
        self.selected = None             # chính đối tượng Cue: số câu đổi khi dời
        self._press: tuple | None = None  # (câu, kiểu, độ lệch chuột tính bằng giây)
        self._ghost: tuple | None = None  # (bắt đầu, kết thúc, dời cả phía sau)
        self.setFixedHeight(34)
        self.setMouseTracking(True)

    # ------------------------------------------------------------------ dữ liệu
    @property
    def dragging(self) -> bool:
        return self._press is not None

    def _dur(self) -> float:
        return max(1.0, self.c.duration)

    def _x(self, t: float) -> float:
        return t / self._dur() * self.width()

    def current(self):
        """Câu đang chọn nếu vẫn còn trong video này."""
        q, cues = self.selected, self.c.cues
        return q if q is not None and q.id < len(cues) and cues[q.id] is q and q.state != SKIPPED else None

    def _next_start(self, i: int) -> float:
        return next((q.start for q in self.c.cues[i + 1:] if q.state != SKIPPED), float("inf"))

    def describe(self) -> str:
        q = self.current()
        if q is None:
            return ""
        text = f"Đang chọn câu #{q.id + 1}: {clock_text(q.start)} – {clock_text(q.end)}"
        end = self.c.voice_end(q.id)
        if end is None:
            return text + (" · chưa dịch" if not q.is_translated else " · chưa có giọng")
        over = end - self._next_start(q.id)
        if over > 0.6:
            return text + f" · <b style='color:#f87171'>giọng dài hơn {over:.1f} s, sẽ bị câu sau cắt</b>".replace(".", ",")
        return text + f" · đọc xong lúc {clock_text(end)}"

    # ------------------------------------------------------------------ chuột
    def _hit(self, x: float):
        """(câu, kiểu kéo). Hai khối đè nhau thì lấy khối vẽ sau (nằm trên)."""
        t = x / max(1, self.width()) * self._dur()
        tol = 3 / max(1, self.width()) * self._dur()
        cues = self.c.cues
        last = bisect.bisect_right(cues, t + tol, key=lambda q: q.start)
        for q in reversed(cues[max(0, last - 40):last]):
            if q.state == SKIPPED or q.end < t - tol:
                continue
            x1, x2 = self._x(q.start), self._x(q.end)
            if x2 - x1 < self.GRAB_W:
                return q, "small"
            edge = min(self.EDGE_PX, (x2 - x1) / 4)
            return q, "left" if x - x1 <= edge else "right" if x2 - x <= edge else "move"
        return None, None

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        x = e.position().x()
        q, kind = self._hit(x)
        self.pick(q)
        if kind == "small":
            QToolTip.showText(e.globalPosition().toPoint(), "Phóng to timeline (Ctrl + lăn chuột) để kéo được câu này", self)
        elif q is not None:
            self._press = (q, kind, x / self.width() * self._dur() - q.start)

    def pick(self, q):
        self.tracks.select_cue(q)
        if q is not None:
            self.on_pick(q.id)

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self._press is None:
            kind = self._hit(x)[1]
            self.setCursor({"left": Qt.SizeHorCursor, "right": Qt.SizeHorCursor, "move": Qt.OpenHandCursor,
                            "small": Qt.PointingHandCursor}.get(kind, Qt.ArrowCursor))
            return
        q, kind, grab = self._press
        main, dur = self.tracks.main, self._dur()
        t = x / max(1, self.width()) * dur
        if self._ghost is None and abs(t - q.start - grab) * self.width() / dur < 3:
            return                         # run tay khi bấm chọn: chưa tính là kéo
        free = bool(e.modifiers() & Qt.AltModifier)
        own = (q.start / dur, q.end / dur)

        def snap(sec):
            r, hit = main.snap(sec / dur, own, free)
            return r * dur, hit
        start, end, guide = q.start, q.end, None
        if kind == "move":
            span = end - start
            want = max(0.0, min(dur - span, t - grab))
            (a, hit_a), (b, hit_b) = snap(want), snap(want + span)
            if hit_b and (not hit_a or abs(b - want - span) < abs(a - want)):
                start, guide = b - span, b
            else:
                start, guide = a, a if hit_a else None
            start = max(0.0, min(dur - span, start))
            end = start + span
        elif kind == "left":
            v, hit = snap(t)
            start, guide = max(0.0, min(end - 0.2, v)), v if hit else None
        else:
            v, hit = snap(t)
            end, guide = min(dur, max(start + 0.2, v)), v if hit else None
        ripple = kind == "move" and bool(e.modifiers() & Qt.ShiftModifier)
        self._ghost = (start, end, ripple)
        main.show_snap(guide / dur if guide is not None else None)
        self.tracks._update()
        extra = " (dời cả các câu sau)" if ripple else ""
        QToolTip.showText(e.globalPosition().toPoint(), f"{clock_text(start)} – {clock_text(end)}{extra}", self)
        self.update()

    def mouseReleaseEvent(self, _e):
        press, ghost = self._press, self._ghost
        self._press = self._ghost = None
        if press is None:
            return
        self.tracks.main.show_snap(None)
        q, kind, _grab = press
        cues = self.c.cues
        if ghost is not None and q.id < len(cues) and cues[q.id] is q:      # trong lúc kéo video có thể đã đổi
            start, end, ripple = ghost
            if abs(start - q.start) > 0.005 or abs(end - q.end) > 0.005:
                self.tracks.main._push_history()
                changes = [(q, start, end)]
                if ripple:
                    d = start - q.start
                    changes += [(x, x.start + d, x.end + d) for x in cues[q.id + 1:]]
                self.c.retime_cues(changes, fit=kind != "move")
                self.tracks.main._changed()
        self.update()

    def mouseDoubleClickEvent(self, e):
        q = self._hit(e.position().x())[0]
        self._press = self._ghost = None
        if q is not None:
            self.on_edit(q.id)

    def contextMenuEvent(self, e):
        q = self._hit(e.pos().x())[0]
        if q is None:
            return
        self.pick(q)
        menu = QMenu(self)
        listen = menu.addAction("▶ Nghe từ câu này")
        edit = menu.addAction("✏ Sửa lời")
        reading = menu.addAction("🗣 Sửa cách đọc một từ…")
        split = menu.addAction("✂ Tách tại kim phát  (S)")
        drop = menu.addAction("🔇 Bỏ câu này  (Delete)")
        act = menu.exec(e.globalPos())
        menu.deleteLater()
        if self.current() is not q:
            return
        if act is listen:
            self.c.preview(q.id)
        elif act is edit:
            self.on_edit(q.id)
        elif act is reading:
            self.on_reading(q.id)
        elif act is split:
            self.tracks.split_cue()
        elif act is drop:
            self.tracks.delete_selected()

    # ------------------------------------------------------------------ vẽ
    VOICE_LINE = True        # vẽ vạch cho biết giọng đọc tới đâu

    def _text(self, q) -> str:
        return " ".join((q.translation or q.source or "").split())

    def _fill(self, q) -> QColor:
        if q.added or q.orig is not None:
            return QColor("#0f766e")          # đã chỉnh tay
        return QColor("#0e7490" if q.is_translated else "#334155")

    def _dragged(self):
        """(câu đang kéo, bóng của nó) hoặc (None, None)."""
        return (self._press[0], self._ghost) if self._ghost is not None else (None, None)

    def paintEvent(self, ev):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(ev.rect(), TRACK_BG)
        p.setPen(QPen(QColor("#262f42"), 1))
        p.drawLine(ev.rect().left(), 0, ev.rect().right(), 0)
        p.setRenderHint(QPainter.Antialiasing)
        dur, cues, chosen = self._dur(), self.c.cues, self.current()
        t_lo = (ev.rect().left() - 4) / max(1, w) * dur
        t_hi = (ev.rect().right() + 4) / max(1, w) * dur
        ghost_of, ghost = self._dragged()
        shift = ghost[0] - ghost_of.start if ghost_of is not None and ghost[2] else 0.0
        for i, q in enumerate(cues):
            if q.state == SKIPPED:
                continue
            start, end = q.start, q.end
            if q is ghost_of:
                start, end = ghost[:2]
            elif shift and i > ghost_of.id:
                start, end = start + shift, end + shift
            if start > t_hi:
                if ghost_of is None:
                    break
                continue
            if end < t_lo:
                continue
            x1, x2 = start / dur * w, end / dur * w
            box = QRectF(x1 + 0.5, 3, max(1.5, x2 - x1 - 1), h - 6)
            on = q is chosen
            fill = self._fill(q)
            if on:
                fill = fill.lighter(125)
            p.setPen(QPen(SELECTED if on else QColor("#0b1220"), 2 if on else 1))
            p.setBrush(fill)
            r = min(4.0, box.width() / 3)
            p.drawRoundedRect(box, r, r)
            if box.width() < 26:
                continue
            p.setPen(QColor("#ffffff"))
            text = self._text(q)
            area = box.adjusted(6, 0, -5, -4 if self.VOICE_LINE else 0)
            p.drawText(area, Qt.AlignVCenter | Qt.AlignLeft, p.fontMetrics().elidedText(text, Qt.ElideRight, int(area.width())))
            if self.VOICE_LINE and q is not ghost_of and not shift and (stop := self.c.voice_end(i)) is not None:
                nxt = self._next_start(i)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#a7f3d0"))
                p.drawRect(QRectF(x1 + 2, h - 7, max(1.0, min(stop, nxt) / dur * w - x1 - 3), 2.5))
                if stop > nxt + 0.6:
                    p.setBrush(QColor("#f87171"))
                    p.drawRect(QRectF(nxt / dur * w, h - 7, (stop - nxt) / dur * w, 2.5))
        p.setRenderHint(QPainter.Antialiasing, False)
        paint_guides(p, self.tracks.main, h)


class ReadStrip(CueStrip):
    """Dải "Cách đọc": đúng những gì giọng sẽ đọc cho từng câu. Chỉ để xem và sửa cách đọc, không hiện trong video.

    Khối xám: đọc y như phụ đề. Xanh lam: app đã đổi cách đọc (viết tắt, số, từ lạ). Vàng: bạn tự viết.
    Giờ và lựa chọn đi theo dải Lời đọc."""

    VOICE_LINE = False

    def __init__(self, tracks, controller, on_pick, on_say):
        super().__init__(tracks, controller, None, on_pick, None)
        self.on_say = on_say             # sửa cách đọc của câu: on_say(số câu)
        self.setFixedHeight(28)
        self.setToolTip("Lời giọng sẽ đọc. Bấm đúp để viết lại cho đọc đúng. Phụ đề trong video không đổi.")

    @property
    def dragging(self) -> bool:
        return False

    def current(self):
        return self.tracks.cue_strip.current()

    def _dragged(self):
        return self.tracks.cue_strip._dragged()

    def _text(self, q) -> str:
        return self.c.spoken_text(q) or "…"

    def _fill(self, q) -> QColor:
        if q.say:
            return QColor("#a16207")
        def bare(s):              # khác dấu câu thì vẫn coi là đọc y như phụ đề
            return re.findall(r"\w+", s.lower())
        same = bare(q.translation or "") == bare(self.c.spoken_text(q))
        return QColor("#334155" if same else "#3b5b92")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.pick(self._hit(e.position().x())[0])

    def mouseMoveEvent(self, e):
        self.setCursor(Qt.PointingHandCursor if self._hit(e.position().x())[0] is not None else Qt.ArrowCursor)

    def mouseReleaseEvent(self, _e):
        pass

    def mouseDoubleClickEvent(self, e):
        q = self._hit(e.position().x())[0]
        if q is not None and q.is_translated:
            self.on_say(q.id)

    def contextMenuEvent(self, e):
        q = self._hit(e.pos().x())[0]
        if q is None or not q.is_translated:
            return
        self.pick(q)
        menu = QMenu(self)
        edit = menu.addAction("🗣 Viết lại cách đọc câu này")
        listen = menu.addAction("▶ Nghe từ câu này")
        back = menu.addAction("↺ Đọc lại theo phụ đề")
        back.setEnabled(bool(q.say))
        act = menu.exec(e.globalPos())
        menu.deleteLater()
        if self.current() is not q:
            return
        if act is edit:
            self.on_say(q.id)
        elif act is listen:
            self.c.preview(q.id)
        elif act is back:
            self.tracks.main._push_history()
            self.c.set_say(q, "")
