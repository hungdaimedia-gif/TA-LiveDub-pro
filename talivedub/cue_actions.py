"""Thao tác trên danh sách câu của cửa sổ chính: tìm / lọc, sửa, bỏ qua, lọc rác, quét quảng cáo, nhảy câu.

Mixin của MainWindow: dùng self.c (Controller), self.cue_list, self.cue_search, self.cue_filter, self.seg_bar.
Mọi thay đổi nội dung câu đi qua Controller (giữ khoá, xoá giọng cũ, lưu cache); danh sách tự vẽ lại khi có cues_changed.
"""
from __future__ import annotations

import re

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton,
                               QCheckBox, QVBoxLayout)
from PySide6.QtCore import QRect
from PySide6.QtGui import QCursor

from .cues import PENDING, SKIPPED
from .pronounce import PRON

_SFX_RE = re.compile(r"\[[^\]]+\]|\([^)]*(?:music|laugh|applause|cheer|cough|sigh)[^)]*\)", re.I)
# Lớp ký tự cuối cố ý không có dấu +: lồng hai phép lặp thì một dòng toàn dấu chấm làm treo giao diện.
_JUNK_RE = re.compile(
    r"^\s*(?:[\[(][^\]\)]{1,30}[\])]|u+m+|u+h+|e+r+m+|h+m+|yeah|ừm+|ờm+|[.,!?;:\-…\s])+$", re.I)


def is_junk(text: str) -> bool:
    """Câu chỉ có [music], (laughter)… hoặc ậm ừ."""
    return bool(text and _JUNK_RE.match(text.strip()))


class CueActions:
    def _cue_clicked(self, row: int):
        """Bấm một câu trong danh sách: chọn khối của câu đó trên timeline, tua tới và nghe."""
        if 0 <= row < len(self.c.cues):
            self.track_panel.select_cue(self.c.cues[row])
        self.c.preview(row)

    def _show_cue_row(self, i: int):
        """Vừa chọn một câu trên timeline: danh sách cuộn tới đúng câu."""
        if self._cues_dirty:
            self._cues_dirty = False
            self._sync_cue_list()
        if i < self.cue_list.count():
            self.cue_list.setCurrentRow(i)
            self.cue_list.scrollToItem(self.cue_list.item(i))

    def _cue_matches(self, cue, query: str, mode: str) -> bool:
        if mode == "pending" and cue.state != PENDING:
            return False
        if mode == "skipped" and cue.state != SKIPPED:
            return False
        if mode == "sfx" and not _SFX_RE.search(cue.source or ""):
            return False
        return not query or query in f"{cue.source or ''} {cue.translation or ''}".lower()

    def _apply_cue_filter(self, *_):
        query = self.cue_search.text().strip().lower()
        mode = self.cue_filter.currentData() or "all"
        self._filter_active = bool(query) or mode != "all"
        for row, cue in enumerate(self.c.cues[:self.cue_list.count()]):
            self.cue_list.setRowHidden(row, self._filter_active and not self._cue_matches(cue, query, mode))

    def _scan_ads_to_timeline(self):
        from .ad_detect import apply_red_ranges_to_strip, detect_ad_ranges
        from .segment_bar import _fmt_time

        c = self.c
        dur = float(c.duration or 0.0)
        if not c.cues or dur <= 0:
            c.status = "Chưa có phụ đề để quét quảng cáo."
            return
        ranges = detect_ad_ranges(c.cues, dur)
        if not ranges:
            c.status = "🕵 Không phát hiện đoạn quảng cáo/tài trợ nào."
            return
        n = apply_red_ranges_to_strip(self.seg_bar.strip, ranges, dur)
        editor = self.video_editor_tab
        if editor._duration > 0:
            apply_red_ranges_to_strip(editor.seg_bar.strip, ranges, editor._duration)
        desc = ", ".join(f"{_fmt_time(s)}–{_fmt_time(e)}" for s, e in ranges[:5])
        if len(ranges) > 5:
            desc += f" (+{len(ranges) - 5} đoạn)"
        c.status = (f"🕵 Phát hiện {n} đoạn nghi quảng cáo ({desc}) — đã tô Đỏ! "
                    "Kiểm tra & kéo vạch chỉnh nếu cần (Ctrl+Z để hoàn tác).")

    def _clean_junk_cues(self):
        rows = [i for i, q in enumerate(self.c.cues) if q.state != SKIPPED and is_junk(q.source)]
        if rows:
            self.seg_bar.strip._push_history()
            self.c.skip_cues(rows)
            self._last_rec_sub = None
        self.c.status = (f"Đã lọc bỏ {len(rows)} câu rác (nhạc / cười / ậm ừ)." if rows
                         else "Không có câu rác nào cần lọc.")

    def _cue_context_menu(self, pos):
        it = self.cue_list.itemAt(pos)
        if it is None:
            return
        row = self.cue_list.row(it)
        menu = QMenu(self)
        act_edit = menu.addAction("✏ Edit bản dịch")
        act_say = menu.addAction("🗣 Sửa cách đọc một từ…")
        act_skip = menu.addAction("🔇 Bỏ qua (không đọc)")
        act = menu.exec(self.cue_list.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if act is act_edit:
            self._edit_cue(row)
        elif act is act_say:
            self._edit_reading(row)
        elif act is act_skip:
            self._skip_cue(row)

    def _listen_button(self, dlg, note, get_text) -> QPushButton:
        """Nút Nghe thử của các hộp thoại cách đọc."""
        c, usual = self.c, note.text()
        listen = QPushButton("▶ Nghe thử")

        def hear():
            text = get_text()
            if not text:
                return
            listen.setEnabled(False)

            def play(clip):
                if self._reading_dialog is not dlg:
                    return               # đã đóng hộp thoại
                listen.setEnabled(True)
                note.setText("Chưa tạo được giọng, thử lại sau vài giây." if clip is None else usual)
                if clip is not None:
                    c.player.play(clip, c.s.speed, c.s.volume)
            c.current_synth.synthesize(text, lambda clip: c.post(lambda: play(clip)))
        listen.clicked.connect(hear)
        self._reading_dialog = dlg
        return listen

    def _edit_say(self, row: int):
        """Viết lại cách đọc của một câu. Phụ đề không đổi. Từ nước ngoài vừa sửa có thể nhớ luôn cho mọi video."""
        c = self.c
        if not 0 <= row < len(c.cues) or not c.cues[row].is_translated:
            return
        store, cue = c.store, c.cues[row]
        native = getattr(c.current_synth, "kind", "") == "vieneu" and PRON.native_on
        usual = c.spoken_text(cue, default=True)
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Cách đọc câu #{row + 1}")
        dlg.resize(560, 300)
        lay = QVBoxLayout(dlg)
        sub = QLabel(f"Phụ đề (giữ nguyên trong video):\n{cue.translation}")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        lay.addWidget(QLabel("Giọng sẽ đọc:"))
        box = QPlainTextEdit(c.spoken_text(cue))
        lay.addWidget(box)
        remember = QCheckBox()
        remember.setChecked(True)
        remember.hide()
        lay.addWidget(remember)
        note = QLabel("Viết theo âm tiếng Việt, ví dụ: James Bond → dêm bon")
        note.setObjectName("caption")
        lay.addWidget(note)

        def written() -> str:
            return " ".join(box.toPlainText().split())

        def words() -> list[tuple[str, str]]:
            return PRON.changed_words(cue.translation, written(), native)

        def typed():
            found = words()
            remember.setVisible(bool(found))
            remember.setText("Nhớ cho mọi video: " + ", ".join(f"{a} → {b}" for a, b in found))
        box.textChanged.connect(typed)
        btns = QDialogButtonBox()
        btns.addButton(self._listen_button(dlg, note, written), QDialogButtonBox.ActionRole)
        back = btns.addButton("↺ Theo phụ đề", QDialogButtonBox.ResetRole)
        back.clicked.connect(lambda: box.setPlainText(usual))
        btns.addButton("Lưu", QDialogButtonBox.AcceptRole)
        btns.addButton("Huỷ", QDialogButtonBox.RejectRole)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        ok = dlg.exec() == QDialog.Accepted
        self._reading_dialog = None
        text, learn = written(), words() if not remember.isHidden() and remember.isChecked() else []
        dlg.deleteLater()
        if not ok:
            return
        if c.store is not store or not (cue.id < len(c.cues) and c.cues[cue.id] is cue):
            c.status = "Video đã đổi trong lúc sửa, cách đọc chưa được lưu."
            return
        self._save_say(cue, text, learn)

    def _save_say(self, cue, text: str, learn: list[tuple[str, str]]):
        c = self.c
        for word, reading in learn:
            PRON.set_reading(word, reading)
        self.seg_bar.strip._push_history()
        same = text.lower().rstrip(".") == c.spoken_text(cue, default=True).lower().rstrip(".")
        c.set_say(cue, "" if same or not text else text)
        if learn:
            c.clips.clear()              # câu khác có từ này cũng phải tạo lại giọng
            c.prefetch()
        c.status = f"Đã lưu cách đọc câu #{cue.id + 1}." + (
            " Nhớ cho mọi video: " + ", ".join(f"{a} → {b}" for a, b in learn) if learn else "")

    # ------------------------------------------------------------------ dòng cách đọc trong danh sách câu
    def _say_line(self, cue) -> str:
        text = self.c.spoken_text(cue) if cue.is_translated else ""
        return f"\n🗣 {text}" if text else ""

    def _say_rect(self, row: int) -> QRect:
        """Chỗ của dòng 🗣 trong một mục: dòng cuối cùng."""
        r = self.cue_list.visualItemRect(self.cue_list.item(row))
        h = self.cue_list.fontMetrics().lineSpacing() + 9
        return QRect(r.left() + 6, r.bottom() - h + 1, r.width() - 12, h)

    def _cue_double_clicked(self, row: int):
        y = self.cue_list.viewport().mapFromGlobal(QCursor.pos()).y()
        if self.c.cues[row].is_translated and y >= self._say_rect(row).top():
            self._start_say_edit(row)
        else:
            self._edit_cue(row)

    def _start_say_edit(self, row: int):
        """Sửa cách đọc ngay trên dòng 🗣. Enter: lưu rồi đọc thử. Esc: bỏ."""
        self._finish_say_edit(save=True)
        cue = self.c.cues[row]
        ed = QLineEdit(self.c.spoken_text(cue), self.cue_list.viewport())
        ed.setStyleSheet("QLineEdit { background: #1b2333; color: #fde68a; border: 1px solid #f59e0b; border-radius: 6px; padding: 0 8px; }")
        ed.setToolTip("Enter: lưu và nghe thử · Esc: bỏ. Phụ đề trong video không đổi.")
        self._say_edit = (ed, cue, self.c.store)
        ed.returnPressed.connect(lambda: self._finish_say_edit(save=True, listen=True))
        ed.editingFinished.connect(lambda: self._finish_say_edit(save=True))
        self._place_say_edit()
        ed.show()
        ed.setFocus()

    def _place_say_edit(self):
        if self._say_edit is None:
            return
        ed, cue, store = self._say_edit
        if self.c.store is store and cue.id < self.cue_list.count():
            ed.setGeometry(self._say_rect(cue.id))

    def _finish_say_edit(self, save: bool, listen: bool = False):
        if self._say_edit is None:
            return
        (ed, cue, store), self._say_edit = self._say_edit, None      # đặt None trước: ẩn ô nhập lại phát editingFinished
        text = " ".join(ed.text().split())
        ed.hide()
        ed.deleteLater()
        c = self.c
        if not save or c.store is not store or not (cue.id < len(c.cues) and c.cues[cue.id] is cue):
            return
        if text != c.spoken_text(cue):
            native = getattr(c.current_synth, "kind", "") == "vieneu" and PRON.native_on
            self._save_say(cue, text, PRON.changed_words(cue.translation, text, native))
        if listen and not c.clock.playing:
            c.current_synth.synthesize(c.speech_text(cue) or "", lambda clip: c.post(
                lambda: clip is not None and not c.clock.playing and c.player.play(clip, c.s.speed, c.s.volume)))

    def _edit_reading(self, row: int | None = None):
        """Sửa cách đọc một từ. Mở từ một câu thì gợi ý sẵn các tên / từ nước ngoài trong câu đó."""
        c = self.c
        cue = c.cues[row] if row is not None and row < len(c.cues) else None
        dlg = QDialog(self)
        dlg.setWindowTitle("Sửa cách đọc")
        dlg.resize(440, 240)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Từ hoặc tên bị đọc sai:"))
        word = QComboBox()
        word.setEditable(True)
        word.setInsertPolicy(QComboBox.NoInsert)
        word.addItems(PRON.foreign_words(cue.translation) if cue is not None and cue.translation else [])
        word.lineEdit().setPlaceholderText("Ví dụ: James Bond")
        lay.addWidget(word)
        lay.addWidget(QLabel("Đọc là (viết theo tiếng Việt, để trống = để giọng tự đọc):"))
        reading = QLineEdit()
        reading.setPlaceholderText("Ví dụ: giêm bon")
        lay.addWidget(reading)
        note = QLabel("Áp dụng cho mọi video. Chữ trên màn hình vẫn giữ nguyên.")
        note.setObjectName("caption")
        lay.addWidget(note)
        word.currentTextChanged.connect(lambda t: reading.setText(PRON.reading_of(t)))
        reading.setText(PRON.reading_of(word.currentText()))
        btns = QDialogButtonBox()
        btns.addButton(self._listen_button(dlg, note, lambda: (reading.text().strip() or word.currentText().strip()) + "."),
                       QDialogButtonBox.ActionRole)
        btns.addButton("Lưu", QDialogButtonBox.AcceptRole)
        btns.addButton("Huỷ", QDialogButtonBox.RejectRole)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        ok = dlg.exec() == QDialog.Accepted
        self._reading_dialog = None
        target, spoken = word.currentText().strip(), reading.text().strip()
        dlg.deleteLater()
        if ok and target:
            c.set_reading(target, spoken)
            c.status = f"“{target}” sẽ đọc là “{spoken}”." if spoken else f"“{target}”: để giọng tự đọc."

    def _skip_cue(self, row: int):
        if not 0 <= row < len(self.c.cues):
            return
        self.seg_bar.strip._push_history()
        self.c.skip_cues([row])
        self._last_rec_sub = None       # ép cập nhật phụ đề nổi trên khung quay
        self.c.status = f"Đã bỏ qua câu #{row + 1} (không đọc)."

    def _edit_cue(self, row: int):
        c = self.c
        if not 0 <= row < len(c.cues):
            return
        store, cue = c.store, c.cues[row]
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Sửa câu #{row + 1}")
        dlg.resize(560, 320)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Câu gốc (Tiếng Anh / Source):"))
        ed_src = QPlainTextEdit(cue.source or "")
        lay.addWidget(ed_src)
        lay.addWidget(QLabel("Bản dịch (Tiếng Việt), để trống = không đọc:"))
        ed_tr = QPlainTextEdit(cue.translation or "")
        lay.addWidget(ed_tr)
        btns = QDialogButtonBox()
        btns.addButton("Lưu", QDialogButtonBox.AcceptRole)
        btns.addButton("Huỷ", QDialogButtonBox.RejectRole)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        ok = dlg.exec() == QDialog.Accepted
        source, translation = ed_src.toPlainText().strip(), ed_tr.toPlainText().strip()
        dlg.deleteLater()
        if not ok:
            return
        if c.store is not store:        # trong lúc hộp thoại mở, Chrome đã chuyển sang video khác
            c.status = "Video đã đổi trong lúc sửa, câu vừa sửa không được lưu."
            return
        if not (row < len(c.cues) and c.cues[row] is cue):      # trong lúc hộp thoại mở có câu mới chen vào
            row = cue.id
        self.seg_bar.strip._push_history()
        c.edit_cue(row, source, translation)
        self._last_rec_sub = None
        c.status = f"Đã sửa câu #{row + 1}."

    def _jump_cue(self, delta: int):
        cues = self.c.cues
        if not cues:
            return
        t = self.c.clock.time()
        if delta < 0:
            target = next((q for q in reversed(cues) if q.start < t - 0.25), cues[0])
        else:
            target = next((q for q in cues if q.start > t + 0.15), cues[-1])
        self.c.seek(target.start)
