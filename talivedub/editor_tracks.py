"""Các dải lớp của timeline: ảnh / GIF và chữ, cùng các cửa sổ nổi hiện chúng trên khung quay."""
from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFileDialog, QInputDialog, QLabel, QWidget

from .segment_bar import SELECTED, TRACK_BG, _fmt_time, paint_guides


class _TrackStrip(QWidget):
    """Một dải khối (kéo để dời, kéo hai mép để đổi độ dài, bấm để chọn)."""

    EDGE_PX = 7
    MIN_W = 24          # khối quá ngắn vẫn vẽ rộng chừng này để còn bấm được

    def __init__(self, tracks: "LayerTracks", clips: list[dict], color_hex: str, label_key: str, empty_hint: str):
        super().__init__()
        self.tracks = tracks
        self.clips = clips
        self.color = QColor(color_hex)
        self.label_key = label_key
        self.empty_hint = empty_hint
        self.selected: int | None = None
        self._drag_idx: int | None = None
        self._drag_mode: str | None = None  # "move" | "left" | "right"
        self._drag_offset = 0.0
        self._drag_saved = False
        self.setFixedHeight(30)
        self.setMouseTracking(True)

    def _span_px(self, c: dict) -> tuple[int, int]:
        x1 = int(c["start"] * self.width())
        return x1, max(x1 + self.MIN_W, int(c["end"] * self.width()))

    def _hit(self, x: int) -> tuple[int | None, str | None]:
        for i in range(len(self.clips) - 1, -1, -1):
            x1, x2 = self._span_px(self.clips[i])
            if x1 - 2 <= x <= x2 + 2:
                if abs(x - x1) <= self.EDGE_PX:
                    return i, "left"
                if abs(x - x2) <= self.EDGE_PX:
                    return i, "right"
                return i, "move"
        return None, None

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        idx, mode = self._hit(int(e.position().x()))
        self.tracks.select(self, idx)
        if idx is not None:
            self._drag_idx, self._drag_mode, self._drag_saved = idx, mode, False
            self._drag_offset = e.position().x() / max(1, self.width()) - self.clips[idx]["start"]

    def mouseMoveEvent(self, e):
        x = int(e.position().x())
        if self._drag_idx is None or self._drag_idx >= len(self.clips):
            mode = self._hit(x)[1]
            self.setCursor(Qt.SizeHorCursor if mode in ("left", "right") else Qt.OpenHandCursor if mode else Qt.ArrowCursor)
            return
        c, main = self.clips[self._drag_idx], self.tracks.main
        if not self._drag_saved:
            main._push_history()
            self._drag_saved = True
        r = max(0.0, min(1.0, x / max(1, self.width())))
        own, free, gap = (c["start"], c["end"]), bool(e.modifiers() & Qt.AltModifier), main._min_gap()
        if self._drag_mode == "move":
            span = c["end"] - c["start"]
            s = max(0.0, min(1.0 - span, r - self._drag_offset))
            (a, hit), (b, hit_end) = main.snap(s, own, free), main.snap(s + span, own, free)
            if hit_end and (not hit or abs(b - s - span) < abs(a - s)):
                a, hit = b - span, True
                guide = b
            else:
                guide = a
            c["start"] = max(0.0, min(1.0 - span, a))
            c["end"] = c["start"] + span
        else:
            r, hit = main.snap(r, own, free)
            guide = r
            if self._drag_mode == "left":
                c["start"] = max(0.0, min(c["end"] - gap, r))
            else:
                c["end"] = min(1.0, max(c["start"] + gap, r))
        main.show_snap(guide if hit else None)
        self.update()
        main.changed.emit()

    def mouseReleaseEvent(self, _e):
        self._drag_idx = self._drag_mode = None
        self.tracks.main.show_snap(None)

    def mouseDoubleClickEvent(self, e):
        idx, _mode = self._hit(int(e.position().x()))
        if idx is not None and self.label_key == "text":
            self._drag_idx = None
            self.tracks.edit_text(idx)

    def paintEvent(self, _e):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, TRACK_BG)
        p.setPen(QPen(QColor("#262f42"), 1))
        p.drawLine(0, 0, w, 0)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.clips:
            p.setPen(QColor("#475569"))
            p.drawText(self.visibleRegion().boundingRect().adjusted(8, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.empty_hint)
        for i, c in enumerate(self.clips):
            x1, x2 = self._span_px(c)
            chosen = i == self.selected
            fill = QColor(self.color)
            if not chosen:
                fill.setAlpha(190)
            p.setBrush(fill)
            p.setPen(QPen(SELECTED if chosen else self.color.lighter(130), 2 if chosen else 1))
            p.drawRoundedRect(x1 + 1, 3, x2 - x1 - 2, h - 6, 4, 4)
            p.setPen(QColor("#ffffff"))
            text = p.fontMetrics().elidedText(str(c.get(self.label_key) or "").replace("\n", " "), Qt.ElideRight, max(8, x2 - x1 - 14))
            p.drawText(x1 + 7, 3, max(8, x2 - x1 - 12), h - 6, Qt.AlignVCenter | Qt.AlignLeft, text)
        p.setRenderHint(QPainter.Antialiasing, False)
        paint_guides(p, self.tracks.main, h)


class LayerTracks:
    """Dữ liệu và thao tác của hai dải ảnh / chữ. SegmentBar đặt các dải này ngay dưới dải Video."""

    def __init__(self, parent=None, cue_strip=None, read_strip=None):
        self.parent = parent            # cửa sổ cha của các hộp thoại
        self.cue_strip = cue_strip and cue_strip(self)     # dải "Lời đọc" (CueStrip), nếu có
        self.read_strip = read_strip and read_strip(self)  # dải "Cách đọc" (ReadStrip), nếu có
        self.main = None                # dải Video: kim phát, nam châm, lịch sử hoàn tác
        self.overlays: list[dict] = []
        self.texts: list[dict] = []
        self.ov_strip = _TrackStrip(self, self.overlays, "#7c3aed", "name", "Chưa có ảnh: bấm “+ Ảnh / GIF”")
        self.tx_strip = _TrackStrip(self, self.texts, "#b45309", "text", "Chưa có chữ: bấm “+ Chữ”")
        self.strips = (self.ov_strip, self.tx_strip)

    def rows(self):
        cue_row = (("💬 Lời đọc", self.cue_strip),) if self.cue_strip is not None else ()
        if self.read_strip is not None:
            cue_row += (("🗣 Cách đọc", self.read_strip),)
        return *cue_row, ("🖼 Ảnh", self.ov_strip), ("T  Chữ", self.tx_strip)

    def attach(self, main):
        self.main, main.layers = main, self
        main.snap_moved.connect(self._update)

    def _update(self):
        for _name, st in self.rows():
            st.update()

    def refresh_playhead(self, old: float, new: float):
        for _name, st in self.rows():
            for r in (old, new):
                st.update(int(r * st.width()) - 2, 0, 5, st.height())

    # ------------------------------------------------------------------ chọn, hoàn tác, nam châm
    @property
    def dragging(self) -> bool:
        return any(st._drag_idx is not None for st in self.strips) or bool(self.cue_strip and self.cue_strip.dragging)

    def edges(self) -> list[float]:
        return [c[k] for c in (*self.overlays, *self.texts) for k in ("start", "end")]

    def select(self, strip: _TrackStrip, idx: int | None):
        for st in self.strips:
            st.selected = idx if st is strip else None
        if self.cue_strip is not None:
            self.cue_strip.selected = None
        if idx is not None:
            self.main.selected_idx = None
        self._update()
        self.main._changed()

    def select_cue(self, q):
        self.clear_selection()
        self.cue_strip.selected = q
        if q is not None:
            self.main.selected_idx = None
        self.main._changed()

    # ------------------------------------------------------------------ câu đọc
    def cue_snapshot(self):
        return self.cue_strip.c.cue_snapshot() if self.cue_strip is not None else None

    def restore_cues(self, snap):
        if self.cue_strip is not None:
            self.cue_strip.c.restore_cues(snap)

    def add_cue(self):
        txt, ok = QInputDialog.getMultiLineText(self.parent, "Thêm lời đọc", "Lời tiếng Việt, giọng sẽ đọc tại kim phát:")
        c = self.cue_strip.c
        if ok and txt.strip() and c.store is not None:
            start = self.main.playhead * max(1.0, c.duration)
            self.main._push_history()
            self.cue_strip.pick(c.add_cue(start, " ".join(txt.split())))

    def split_cue(self) -> bool:
        """Đang chọn một câu thì S tách câu đó. False: không chọn câu nào."""
        q = self.cue_strip.current() if self.cue_strip is not None else None
        if q is None:
            return False
        c = self.cue_strip.c
        before = self.main._snapshot()
        second = c.split_cue(q, self.main.playhead * max(1.0, c.duration))
        if second is None:
            c.status = "Đưa kim phát vào giữa câu đang chọn (câu đã dịch, từ 2 chữ trở lên) rồi bấm tách."
        else:
            self.main._push_history(before)
            self.cue_strip.pick(second)
        return True

    def clear_selection(self):
        if self.cue_strip is not None:
            self.cue_strip.selected = None
        for st in self.strips:
            st.selected = None
        self._update()

    def snapshot(self) -> list:
        """Giữ tham chiếu tới từng khối kèm mốc giờ: hoàn tác không làm mất vị trí / cỡ đã chỉnh trên khung quay."""
        return [[(c, c["start"], c["end"]) for c in st.clips] for st in self.strips]

    def restore(self, tracks: list):
        for st, saved in zip(self.strips, tracks):
            for c, start, end in saved:
                c["start"], c["end"] = start, end
            st.clips[:] = [c for c, _s, _e in saved]
            st.selected = None
        self._update()

    def rescale(self, k: float):
        """Video dài thêm: giữ nguyên số giây của các khối ảnh / chữ."""
        for c in (*self.overlays, *self.texts):
            c["start"], c["end"] = c["start"] * k, c["end"] * k
        self._update()

    def describe_selected(self, dur: float) -> str:
        if self.cue_strip is not None and (text := self.cue_strip.describe()):
            return text
        for st, name in zip(self.strips, ("ảnh", "chữ")):
            if st.selected is not None and st.selected < len(st.clips):
                c = st.clips[st.selected]
                return f"Đang chọn khối {name}: {_fmt_time(c['start'] * dur)} – {_fmt_time(c['end'] * dur)}"
        return ""

    # ------------------------------------------------------------------ thêm / sửa / xoá
    def _add(self, strip: _TrackStrip, clip: dict):
        start = min(0.85, self.main.playhead)
        self.main._push_history()
        strip.clips.append({**clip, "start": start, "end": min(1.0, start + 0.12)})
        self.select(strip, len(strip.clips) - 1)

    def add_overlay(self):
        path, _ = QFileDialog.getOpenFileName(self.parent, "Chọn ảnh / GIF", "", "Images (*.png *.jpg *.jpeg *.gif *.webp)")
        if path:
            self._add(self.ov_strip, {"path": path, "name": Path(path).name})

    def put_text(self, text: str, start: float, end: float):
        self.main._push_history()
        self.tx_strip.clips.append({"text": text, "start": start, "end": end})
        self.select(self.tx_strip, len(self.tx_strip.clips) - 1)

    def add_text(self):
        txt, ok = QInputDialog.getMultiLineText(self.parent, "Thêm chữ", "Nội dung chữ:")
        if ok and txt.strip():
            self._add(self.tx_strip, {"text": txt.strip()})

    def edit_text(self, idx: int):
        c = self.texts[idx]
        txt, ok = QInputDialog.getMultiLineText(self.parent, "Sửa chữ", "Nội dung chữ:", c["text"])
        if ok and txt.strip():
            c["text"] = txt.strip()
            if hasattr(self, "_stage_mgr"):
                self._stage_mgr.refresh(c)
            self._update()
            self.main._changed()

    def delete_selected(self) -> bool:
        if self.cue_strip is not None and (q := self.cue_strip.current()) is not None:
            self.main._push_history()
            self.cue_strip.selected = None
            self.cue_strip.c.drop_cue(q)
            self.main._changed()
            return True
        for st in self.strips:
            if st.selected is not None and st.selected < len(st.clips):
                self.main._push_history()
                st.clips.pop(st.selected)
                self.select(st, None)
                return True
        return False

    def close_stage(self):
        if hasattr(self, "_stage_mgr"):
            self._stage_mgr.close_all()

    def get_state(self) -> tuple[list[dict], list[dict]]:
        return [dict(c) for c in self.overlays], [dict(c) for c in self.texts]

    def load_state(self, overlays: list[dict] | None, texts: list[dict] | None):
        for st, items, key in ((self.ov_strip, overlays, "path"), (self.tx_strip, texts, "text")):
            st.clips[:] = [dict(c) for c in items or [] if isinstance(c, dict) and {key, "start", "end"} <= c.keys()]
        self.clear_selection()
        self.main._history.clear()
        self.main._redo.clear()
        self.main._changed()

    def sync_stage(self, frame_geom: tuple[int, int, int, int] | None, ratio: float):
        """Hiện / ẩn các khối ảnh và chữ đúng thời gian trên khung quay, cho kéo thả tự do."""
        if not hasattr(self, "_stage_mgr"):
            self._stage_mgr = _OverlayStageManager()
        if not frame_geom:
            self._stage_mgr.hide_all()
            return
        self._stage_mgr.sync(frame_geom, float(ratio or 0.0), self.overlays, self.texts)


class _DraggableOverlay(QLabel):
    """Cửa sổ ảnh/GIF/Text kiểu CapCut nền trong suốt nổi trên khung quay:
    - Text: chữ trắng đậm + viền đen sắc nét + bóng đổ nhẹ (không hộp nền dày).
    - Khung chọn màu xanh cyan kiểu CapCut chỉ hiện khi rê chuột / kéo thả (quay video sạch 100%).
    - Kéo thả tự do, lăn chuột phóng to/nhỏ, bấm đúp vào Text để sửa chữ ngay tại chỗ.
    """

    def __init__(self, clip: dict, kind: str, frame_geom: tuple[int, int, int, int]):
        super().__init__(None)
        self.clip = clip
        self.kind = kind
        self._frame_geom = frame_geom
        self._drag_start = None
        self._win_start = None
        self._hover = False
        self._movie = None
        self._orig_pixmap = None
        self._text_fs = 28
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setCursor(Qt.SizeAllCursor)
        self._load_content()

    def _load_content(self):
        from PySide6.QtGui import QMovie, QPixmap

        if self.kind == "overlay":
            path = str(self.clip.get("path") or "")
            if path.lower().endswith(".gif"):
                mv = QMovie(path)
                mv.start()
                self._movie = mv
                self.setMovie(mv)
                self.setScaledContents(True)
            else:
                pm = QPixmap(path)
                if not pm.isNull():
                    self._orig_pixmap = pm
                else:
                    self.setText(self.clip.get("name", "Overlay"))
        else:
            self.setText("")  # Text tự vẽ bằng QPainterPath kiểu CapCut (viền đen + chữ trắng)
        self.apply_scale()

    def apply_scale(self):
        scale = max(0.3, min(3.5, float(self.clip.get("scale", 1.0))))
        if self.kind == "overlay":
            if self._movie is not None:
                sz = max(48, int(220 * scale))
                self.setFixedSize(sz, sz)
            elif self._orig_pixmap is not None:
                tw = max(48, int(220 * scale))
                pm = self._orig_pixmap.scaledToWidth(tw, Qt.SmoothTransformation)
                self.setPixmap(pm)
                self.setFixedSize(pm.size())
        else:
            from PySide6.QtGui import QFont, QFontMetrics

            self._text_fs = max(14, min(96, int(28 * scale)))
            font = QFont("Segoe UI", -1)
            font.setPixelSize(self._text_fs)
            font.setBold(True)
            fm = QFontMetrics(font)
            text = str(self.clip.get("text") or " ")
            lines = text.splitlines() or [" "]
            max_lw = max(fm.horizontalAdvance(ln) for ln in lines)
            stroke = max(3, self._text_fs // 6)
            pad_x = 14 + stroke
            pad_y = 10 + stroke
            total_h = fm.lineSpacing() * len(lines)
            self.setFixedSize(max(60, max_lw + pad_x * 2), max(36, total_h + pad_y * 2))
            self.update()

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self.kind == "text" and e.button() == Qt.LeftButton:
            txt, ok = QInputDialog.getMultiLineText(
                None, "Sửa chữ trên khung (CapCut Text)", "Nội dung chữ:", str(self.clip.get("text") or "")
            )
            if ok and txt.strip():
                self.clip["text"] = txt.strip()
                self.apply_scale()
                self.place(self._frame_geom)

    def paintEvent(self, e):
        if self.kind == "overlay":
            super().paintEvent(e)
            if self._hover or self._drag_start is not None:
                self._draw_capcut_box(QPainter(self))
            return
        from PySide6.QtGui import QFont, QFontMetrics, QPainterPath

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        text = str(self.clip.get("text") or "")
        if text:
            font = QFont("Segoe UI", -1)
            font.setPixelSize(self._text_fs)
            font.setBold(True)
            fm = QFontMetrics(font)
            lines = text.splitlines()
            stroke = max(3, self._text_fs // 6)
            line_h = fm.lineSpacing()
            total_h = line_h * len(lines)
            y_start = (self.height() - total_h) / 2.0 + fm.ascent()

            path = QPainterPath()
            for idx, ln in enumerate(lines):
                lw = fm.horizontalAdvance(ln)
                x = (self.width() - lw) / 2.0
                y = y_start + idx * line_h
                path.addText(x, y, font, ln)

            # Bóng đổ mềm kiểu CapCut
            p.save()
            p.translate(2, 3)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 140))
            p.drawPath(path)
            p.restore()

            # Viền đen sắc nét (stroke)
            stroke_pen = QPen(QColor(0, 0, 0, 235), stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(stroke_pen)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

            # Chữ trắng sắc nét bên trong
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(self.clip.get("color") or "#ffffff"))
            p.drawPath(path)

        # Khung chọn cyan kiểu CapCut CHỈ hiện khi rê chuột hoặc đang kéo
        if self._hover or self._drag_start is not None:
            self._draw_capcut_box(p)

    def _draw_capcut_box(self, p: QPainter):
        w, h = self.width(), self.height()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#00e5ff"), 1.5))
        p.drawRect(3, 3, w - 7, h - 7)
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(QColor("#00e5ff"), 1))
        for cx, cy in ((3, 3), (w - 4, 3), (3, h - 4), (w - 4, h - 4)):
            p.drawEllipse(cx - 3, cy - 3, 6, 6)

    def wheelEvent(self, e):
        step = 0.1 if e.angleDelta().y() > 0 else -0.1
        self.clip["scale"] = max(0.3, min(3.5, float(self.clip.get("scale", 1.0)) + step))
        self.apply_scale()
        self.place(self._frame_geom)

    def place(self, frame_geom: tuple[int, int, int, int]):
        self._frame_geom = frame_geom
        fx, fy, fw, fh = frame_geom
        rx = float(self.clip.get("rx", 0.06 if self.kind == "overlay" else 0.5))
        ry = float(self.clip.get("ry", 0.08 if self.kind == "overlay" else 0.14))
        x = fx + int(rx * max(1, fw - self.width()))
        y = fy + int(ry * max(1, fh - self.height()))
        self.move(x, y)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_start = e.globalPosition().toPoint()
            self._win_start = self.pos()
            self.update()

    def mouseMoveEvent(self, e):
        if self._drag_start is not None and self._win_start is not None:
            delta = e.globalPosition().toPoint() - self._drag_start
            nx = self._win_start.x() + delta.x()
            ny = self._win_start.y() + delta.y()
            self.move(nx, ny)
            fx, fy, fw, fh = self._frame_geom
            self.clip["rx"] = max(0.0, min(1.0, (nx - fx) / max(1, fw - self.width())))
            self.clip["ry"] = max(0.0, min(1.0, (ny - fy) / max(1, fh - self.height())))

    def mouseReleaseEvent(self, _e):
        self._drag_start = None
        self._win_start = None
        self.update()


class _OverlayStageManager:
    def __init__(self):
        self._wins: dict[int, _DraggableOverlay] = {}

    def sync(self, frame_geom: tuple[int, int, int, int], ratio: float, overlays: list[dict], texts: list[dict]):
        alive: set[int] = set()
        for kind, items in (("overlay", overlays), ("text", texts)):
            for c in items:
                key = id(c)
                alive.add(key)
                active = float(c.get("start", 0.0)) <= ratio <= float(c.get("end", 1.0))
                win = self._wins.get(key)
                if active:
                    if win is None:
                        win = _DraggableOverlay(c, kind, frame_geom)
                        win.place(frame_geom)
                        self._wins[key] = win
                    elif win._drag_start is None:   # đang kéo bằng chuột thì đừng giành vị trí
                        win.place(frame_geom)
                    if not win.isVisible():
                        win.show()
                elif win is not None and win.isVisible():
                    win.hide()
        for key in list(self._wins):
            if key not in alive:
                w = self._wins.pop(key)
                w.close()
                w.deleteLater()

    def refresh(self, clip: dict):
        win = self._wins.get(id(clip))
        if win is not None:
            win.apply_scale()
            win.place(win._frame_geom)

    def close_all(self):
        for w in self._wins.values():
            w.close()
            w.deleteLater()
        self._wins.clear()

    def hide_all(self):
        for w in self._wins.values():
            w.hide()

