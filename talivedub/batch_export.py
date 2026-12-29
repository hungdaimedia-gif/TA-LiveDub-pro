"""Xuất nhanh toàn bộ phụ đề (SRT đã dịch) sang file .m4a (AAC 48 kbps) không cần phát loa.

Giữ nguyên toàn bộ luồng phát hiện tại; module này chạy ở luồng nền, dùng chính
giọng đọc (c.current_synth) và bản dịch sẵn có (c.display_text(cue)) rồi pipe thẳng
qua FFmpeg ra `G:\\hdsplay\\Hds-Player\\data\\recordings\\<Tên_Video>.m4a`.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from .audio_recorder import AudioRecorder

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(title: str, fallback: str = "hdsplay_export") -> str:
    s = (title or "").strip()
    s = _INVALID_CHARS.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > 120:
        s = s[:120].strip(" .")
    return s or fallback


class BatchM4aExporter:
    def __init__(self, out_dir: Path | None = None):
        if out_dir is None:
            app_root = Path(__file__).resolve().parents[2]
            out_dir = app_root / "data" / "recordings"
        self.out_dir = Path(out_dir)
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def cancel(self):
        self._cancel.set()

    def start(self, controller, on_progress=None, on_done=None):
        """Bắt đầu xuất nền .m4a theo đúng tên video (controller.title)."""
        if self.is_running:
            return
        cues = list(controller.cues)
        if not cues:
            raise RuntimeError("Chưa có phụ đề (SRT) nào để xuất.")
        synth = controller.current_synth
        if synth is None:
            raise RuntimeError("Chưa sẵn sàng bộ đọc TTS.")

        # Chụp snapshot văn bản cần đọc ngay tại thời điểm bấm
        items: list[tuple[int, str]] = []
        for i, cue in enumerate(cues):
            txt = (controller.speech_text(cue) or controller.display_text(cue) or cue.source or "").strip()
            if txt:
                items.append((i, txt))
        if not items:
            raise RuntimeError("Không có câu thoại hợp lệ để đọc.")

        safe_name = sanitize_filename(getattr(controller, "title", ""))
        self.out_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.out_dir / f"{safe_name}.m4a"
        if out_path.exists():
            stamp = time.strftime("%H%M%S")
            out_path = self.out_dir / f"{safe_name}_{stamp}.m4a"

        rate = float(getattr(controller.s, "speed", 1.0) or 1.0)
        volume = float(getattr(controller.s, "volume", 1.0) or 1.0)
        self._cancel.clear()

        def worker():
            t0 = time.monotonic()
            rec = AudioRecorder(out_dir=self.out_dir)
            saved: Path | None = None
            try:
                rec.start("m4a")
                total = len(items)
                for idx, (_cue_i, text) in enumerate(items, 1):
                    if self._cancel.is_set():
                        break
                    done_evt = threading.Event()
                    holder: list = [None]

                    def _cb(clip):
                        holder[0] = clip
                        done_evt.set()

                    synth.synthesize(text, _cb)
                    # Đợi tối đa 45s cho 1 câu dài
                    done_evt.wait(timeout=45.0)
                    clip = holder[0]
                    if clip is not None:
                        samples = clip.at_rate(rate)
                        rec.write_f32(samples, volume)

                    pct = int(round(idx * 100 / total))
                    controller.status = f"Đang xuất .m4a: {pct}% ({idx}/{total} câu) → {out_path.name}"
                    if on_progress:
                        controller.post(lambda p=pct, i=idx, tot=total: on_progress(p, i, tot))
                    else:
                        controller.post(lambda: None)

                temp_saved = rec.stop()
                if temp_saved and temp_saved.exists():
                    # Đổi tên file tạm thành đúng tên video
                    if out_path.exists():
                        out_path.unlink()
                    temp_saved.replace(out_path)
                    saved = out_path

                elapsed = time.monotonic() - t0
                if self._cancel.is_set():
                    controller.status = f"Đã hủy xuất .m4a ({elapsed:.1f}s)."
                elif saved is not None:
                    mb = saved.stat().st_size / (1024 * 1024)
                    controller.status = f"Xong .m4a: {saved.name} ({mb:.2f} MB) trong {elapsed:.1f}s"
                else:
                    controller.status = "Xuất .m4a không tạo được file."
            except Exception as e:  # noqa: BLE001
                rec.stop()
                controller.status = f"Lỗi xuất .m4a: {e}"
            finally:
                controller.post(lambda: None)
                if on_done:
                    controller.post(lambda: on_done(saved))

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()
        return out_path

