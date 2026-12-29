"""Hàng ô lệnh phía trên timeline: ô gõ, điều app hiểu, nút Làm / Bỏ."""
from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QVBoxLayout, QWidget)

from . import voice_input
from .commands import Plan, Runner, plain

_YES = {"lam", "lam di", "lam nhe", "u", "uh", "uhm", "co", "ok", "oke", "okay", "o ke", "dong y", "dung roi", "duoc", "duoc roi"}
_NO = {"bo", "bo di", "thoi", "khong", "huy", "khong lam"}
_MIC = "QPushButton { padding: 0; font-size: 16px; }"
_MIC_ON = "QPushButton { padding: 0; font-size: 16px; background: #dc2626; border: 1px solid #f87171; }"


class CommandBar(QWidget):
    def __init__(self, window, commands=None, hint: str = "đổi A thành B, các câu từ phút 2 trễ nửa giây, rút gọn câu dài…"):
        super().__init__(window)
        self.w = window
        self.runner = Runner(window, self._busy, self._planned, self._failed, commands)
        self.commands = self.runner.commands
        self.plan: Plan | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(f"✨ Ra lệnh (Ctrl+K) hoặc bấm mic để nói: {hint}")
        self.edit.setToolTip("Gõ lệnh tiếng Việt rồi Enter. Muốn nói thay vì gõ: bấm nút mic (Ctrl+M).")
        self.edit.setMinimumWidth(120)
        self.edit.returnPressed.connect(self._enter)
        self.edit.textEdited.connect(lambda _t: self._clear())
        self.listener = voice_input.Listener()
        self._resume = False
        self._download: threading.Event | None = None
        self.mic_btn = QPushButton("🎤")
        self.mic_btn.setFixedSize(44, 34)
        self.mic_btn.setStyleSheet(_MIC)
        self.mic_btn.setToolTip("Nói lệnh bằng tiếng Việt (Ctrl+M). Nói xong tự dừng, bấm lần nữa để dừng sớm.\n"
                                "Nghe và đổi thành chữ ngay trên máy, không gửi đi đâu.")
        self.mic_btn.clicked.connect(self.toggle_mic)
        self.help_btn = QPushButton("?")
        self.help_btn.setFixedWidth(34)
        self.help_btn.setStyleSheet("QPushButton { padding: 0; }")
        self.help_btn.setToolTip("Các lệnh có sẵn: bấm một dòng để thử")
        self.help_btn.clicked.connect(self._show_examples)
        row.addWidget(self.mic_btn)
        row.addWidget(self.edit, 1)
        row.addWidget(self.help_btn)
        root.addLayout(row)

        self.result = QWidget()
        rl = QHBoxLayout(self.result)
        rl.setContentsMargins(4, 0, 0, 0)
        rl.setSpacing(6)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.ok_btn = QPushButton("Làm")
        self.ok_btn.setObjectName("primary")
        self.ok_btn.clicked.connect(self._apply)
        self.no_btn = QPushButton("Bỏ")
        self.no_btn.clicked.connect(self.dismiss)
        rl.addWidget(self.label, 1)
        rl.addWidget(self.ok_btn)
        rl.addWidget(self.no_btn)
        root.addWidget(self.result)
        self.result.hide()

    # ------------------------------------------------------------------ gõ
    def _enter(self):
        """Enter lần đầu: hiểu lệnh. Enter lần nữa khi đang chờ duyệt: làm."""
        if self.plan is not None:
            self._apply()
        elif text := self.edit.text().strip():
            self._send(text)

    def _send(self, text: str):
        if not self.commands.ready():
            self._failed(self.commands.need_video)
            return
        self.runner.ask(text)

    # ------------------------------------------------------------------ nói
    def toggle_mic(self):
        if self.listener.recording:
            self.listener.finish()
            return
        if self._download is not None:
            return
        folder = voice_input.model_dir(self.w.s.data_roots())
        if folder is None:
            self._offer_model()
            return
        c = self.w.c
        self._resume = self.commands.playing
        if self._resume:
            self.commands.toggle_play()              # tiếng video lọt vào mic thì nghe sai hết
        self.runner.cancel()
        self.mic_btn.setStyleSheet(_MIC_ON)
        self._show("🎤 Đang nghe, bạn nói đi…" if self.plan is None else f"🎤 {self.plan.text}. Nói “làm” hoặc “bỏ”…", "#f87171", False)
        self.listener.start(folder, lambda: c.post(self._recorded), lambda t: c.post(lambda: self._said(t)),
                            lambda e: c.post(lambda: self._failed(e)))

    def _recorded(self):
        self.mic_btn.setStyleSheet(_MIC)
        if self._resume and not self.commands.playing:
            self.commands.toggle_play()
        self._resume = False

    def _said(self, text: str):
        said = plain(text)
        if self.plan is not None and said in _YES:
            self._apply()
        elif self.plan is not None and said in _NO:
            self.dismiss()
        else:
            self.plan = None
            self.edit.setText(text)
            self._send(text)

    def _offer_model(self):
        from .ui_main import ask

        if not ask(self, "Bộ nghe tiếng Việt", f"Nút mic cần tải bộ nghe tiếng Việt ({voice_input.SIZE}), chỉ một lần. Tải bây giờ?", "Tải", "Để sau"):
            return
        c, stop = self.w.c, threading.Event()
        self._download = stop
        last = [-5]

        def percent(p):
            if p >= last[0] + 5:
                last[0] = p
                c.post(lambda: self._show(f"⏳ Đang tải bộ nghe tiếng Việt: {p}%", "#94a3b8", False))

        def work():
            try:
                voice_input.download_model(Path(self.w.s.data), percent, stop)
                done, text = self._done, "Đã tải xong bộ nghe. Bấm mic rồi nói thử nhé"
            except Exception as e:   # noqa: BLE001
                done, text = self._failed, f"Không tải được bộ nghe tiếng Việt: {e}"

            def finish():
                self._download = None
                if not stop.is_set():
                    done(text)
            c.post(finish)
        threading.Thread(target=work, daemon=True).start()

    def close_all(self):
        """Đóng app."""
        self.runner.cancel()
        self.listener.close()
        if self._download is not None:
            self._download.set()

    def _show_examples(self):
        menu = QMenu(self)
        for x in self.commands.examples:
            menu.addAction(x)
        act = menu.exec(self.help_btn.mapToGlobal(self.help_btn.rect().bottomLeft()))
        menu.deleteLater()
        if act is not None:
            self._clear()
            self.edit.setText(act.text())
            self.edit.setFocus()

    def _clear(self):
        self.runner.cancel()
        self.listener.cancel()
        self.plan = None
        self.result.hide()

    def dismiss(self):
        self._clear()
        self.edit.setFocus()

    @property
    def open(self) -> bool:
        return self.result.isVisible()

    # ------------------------------------------------------------------ kết quả
    def _show(self, text: str, color: str, buttons: bool):
        self.label.setText(text)
        self.label.setStyleSheet(f"color: {color};")
        self.ok_btn.setVisible(buttons)
        self.no_btn.setVisible(buttons)
        self.result.show()

    def _busy(self, text: str):
        self.plan = None
        self._show("⏳ " + text[:1].upper() + text[1:], "#94a3b8", False)

    def _failed(self, text: str):
        self.plan = None
        self._show("⚠ " + text, "#fbbf24", False)

    def _planned(self, plan: Plan):
        if plan.now:
            plan.run()
            self._done(plan.text)
            return
        self.plan = plan
        self._show(f"Hiểu là: {plan.text}. Làm nhé?", "#e2e8f0", True)

    def _apply(self):
        plan, self.plan = self.plan, None
        if plan is None:
            return
        if plan.rewrites is not None and not self._review(plan.rewrites):
            self.dismiss()
            return
        plan.run()
        self._done(plan.text)

    def _done(self, text: str):
        self._show("✓ " + text, "#4ade80", False)
        self.edit.selectAll()

    def _review(self, rows: list) -> bool:
        """Duyệt từng câu được viết gọn; bỏ dấu tích dòng nào thì câu đó giữ nguyên."""
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Rút gọn {len(rows)} câu")
        dlg.resize(720, 460)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Bỏ dấu tích ở câu bạn muốn giữ nguyên."))
        lst = QListWidget()
        lst.setWordWrap(True)
        for q, old, new in rows:
            it = QListWidgetItem(f"#{q.id + 1}  {old}\n→ {new}")
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            lst.addItem(it)
        lay.addWidget(lst, 1)
        btns = QDialogButtonBox()
        btns.addButton("Áp dụng", QDialogButtonBox.AcceptRole)
        btns.addButton("Huỷ", QDialogButtonBox.RejectRole)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        ok = dlg.exec() == QDialog.Accepted
        rows[:] = [r for i, r in enumerate(rows) if lst.item(i).checkState() == Qt.Checked]
        dlg.deleteLater()
        return ok and bool(rows)
