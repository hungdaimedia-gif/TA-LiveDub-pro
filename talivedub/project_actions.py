"""Lưu / mở / tự lưu dự án .hdsplay của cửa sổ chính (đọc ghi file nằm ở project_io.py).

Mixin của MainWindow: dùng self.c (Controller), self.seg_bar, self.track_panel, self.recent_proj_btn.
"""
from __future__ import annotations

import os
import zlib
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMenu

from .controller import debug_log
from .cues import PENDING, PREMIUM, SKIPPED, TRANSLATED, Cue
from .project_io import load_project, load_recent, record_recent, sanitize_filename, save_project

_CUE_FLAGS = ("fit", "fixed", "added", "dropped")
_FILTER = "HDS-Play Project (*.hdsplay)"


def cues_from_project(raw: list) -> list[Cue]:
    """Câu trong file dự án → Cue. Câu hỏng (thiếu giờ) thì bỏ, không làm hỏng cả dự án."""
    out = []
    for q in raw:
        try:
            start, end = float(q["start"]), float(q["end"])
        except (KeyError, TypeError, ValueError):
            continue
        state = q.get("state")
        out.append(Cue(len(out), start, end, q.get("source") or "", q.get("translation"),
                       state if state in (PENDING, TRANSLATED, PREMIUM, SKIPPED) else PENDING,
                       q.get("orig"), **{k: bool(q.get(k)) for k in _CUE_FLAGS}, say=str(q.get("say") or "")))
    return out


def _has_edits(data: dict) -> bool:
    """Dự án có công cắt / chèn lớp, không chỉ là bản dịch (bản dịch đã có cache riêng)."""
    return (len(data.get("segments") or []) > 1 or bool(data.get("overlays")) or bool(data.get("texts"))
            or any(q.get("orig") is not None or q.get("added") or q.get("say") for q in data.get("cues") or [] if isinstance(q, dict)))


class ProjectActions:
    def _build_project_payload(self) -> dict:
        c = self.c
        overlays, texts = self.track_panel.get_state()
        return {
            "title": c.title,
            "title_vi": c.title_vi,
            "title_fixed": bool(c.store and c.store.title_fixed),
            "source": c.source,
            "store_id": c.store.video_id if c.store else "",
            "video_id": c.chrome_video_id,
            "page_url": c.page_url,
            "video_language": c.video_language,
            "duration": float(c.duration or 0.0),
            "position": float(c.clock.time() or 0.0),
            "segments": [list(seg) for seg in self.seg_bar.segments],
            "overlays": overlays,
            "texts": texts,
            "cues": [{"index": q.id, "start": q.start, "end": q.end, "source": q.source,
                      "translation": q.translation, "state": q.state,
                      **({"say": q.say} if q.say else {}),
                      **({"orig": q.orig} if q.orig is not None else {}),
                      **{k: True for k in _CUE_FLAGS if getattr(q, k)}} for q in c.cues],
        }

    def _autosave_project(self):
        c = self.c
        if not c.cues:
            return
        try:
            payload = self._build_project_payload()
            if payload == getattr(self, "_autosaved", None):
                return      # không có gì đổi: khỏi ghi đĩa
            key = sanitize_filename(c.chrome_video_id or c.title or "current")
            target = Path(c.s.data) / "projects" / "_autosave" / f"{key}.hdsplay"
            self._keep_previous_autosave(target, payload)
            save_project(target, payload)
            self._autosaved = payload
        except Exception as e:   # noqa: BLE001 - lỗi tự lưu không được làm phiền người dùng, nhưng phải để lại dấu vết
            debug_log(f"tự lưu dự án lỗi: {type(e).__name__}: {e}")

    def _keep_previous_autosave(self, target: Path, payload: dict):
        """Mở lại video từng cắt dở: bản tự lưu cũ có vết cắt, bản mới thì trắng → giữ bản cũ thành “… (trước)”."""
        store_id = payload["store_id"]
        if getattr(self, "_autosave_store", None) == store_id:
            return
        if target.exists() and not _has_edits(payload):
            try:
                if _has_edits(load_project(target)):
                    os.replace(target, target.with_name(f"{target.stem} (trước).hdsplay"))
            except (OSError, ValueError):
                pass
        self._autosave_store = store_id

    def _show_recent_projects(self):
        menu = QMenu(self)
        recents = load_recent(self.c.s.data)
        if not recents:
            menu.addAction("(Chưa có dự án gần đây)").setEnabled(False)
        for p in recents:
            menu.addAction(Path(p).name).setData(p)
        autosave_dir = Path(self.c.s.data) / "projects" / "_autosave"
        autos = sorted(autosave_dir.glob("*.hdsplay"), key=lambda x: x.stat().st_mtime, reverse=True)[:5]
        if autos:
            menu.addSeparator()
            menu.addAction("— Tự lưu gần nhất —").setEnabled(False)
        for p in autos:
            menu.addAction(f"⏱ {p.name}").setData(str(p))
        act = menu.exec(self.recent_proj_btn.mapToGlobal(self.recent_proj_btn.rect().bottomLeft()))
        path = act.data() if act is not None else None
        menu.deleteLater()
        if path:
            self._open_project(path)

    def _save_project(self):
        c = self.c
        if not c.cues:
            c.status = "Chưa có phụ đề nào để lưu dự án."
            return
        proj_dir = Path(c.s.data) / "projects"
        proj_dir.mkdir(parents=True, exist_ok=True)
        name = sanitize_filename(c.title or c.chrome_video_id or "du_an") + ".hdsplay"
        path, _ = QFileDialog.getSaveFileName(self, "Lưu dự án HDS-Play", str(proj_dir / name), _FILTER)
        if not path:
            return
        if not path.lower().endswith(".hdsplay"):
            path += ".hdsplay"
        try:
            saved = save_project(path, self._build_project_payload())
            record_recent(c.s.data, saved)
            c.status = f"Đã lưu dự án: {saved.name}"
        except Exception as e:   # noqa: BLE001
            c.status = f"Lỗi lưu dự án: {e}"

    def _open_project(self, path: str | None = None):
        c = self.c
        if not path:
            proj_dir = Path(c.s.data) / "projects"
            proj_dir.mkdir(parents=True, exist_ok=True)
            path, _ = QFileDialog.getOpenFileName(self, "Mở dự án HDS-Play", str(proj_dir), _FILTER)
            if not path:
                return
        try:
            data = load_project(path)
            cues = cues_from_project(data.get("cues") or [])
            if not cues:
                raise ValueError("dự án không có câu phụ đề nào")
            store_id = data.get("store_id") or f"proj-{zlib.crc32(str(path).encode()):08x}"
            c.load_project(cues, store_id, data.get("title") or Path(path).stem, data.get("video_id") or None,
                           data.get("page_url") or "", data.get("video_language"))
            if c.store is not None:        # dự án có thể dài hơn câu cuối (đã dời câu cuối về trước)
                c.store.length = max(c.store.length, float(data.get("duration") or 0.0))
                c.store.title_vi, c.store.title_fixed = str(data.get("title_vi") or ""), bool(data.get("title_fixed"))
                c.cues_changed.emit()
                c.changed.emit()
            self._pasting = False
            self.seg_bar.set_segments(data.get("segments") or [])   # sau load_project: video mới thì timeline đã bị xoá
            self.track_panel.load_state(data.get("overlays"), data.get("texts"))
            self._autosave_store = store_id
            if (pos := float(data.get("position") or 0.0)) > 0:
                c.seek(pos)
            if "_autosave" not in Path(path).parts:
                record_recent(c.s.data, path)
            c.status = f"Đã mở dự án: {Path(path).name} ({len(cues)} câu)"
        except Exception as e:   # noqa: BLE001
            c.status = f"Lỗi mở dự án: {e}"
