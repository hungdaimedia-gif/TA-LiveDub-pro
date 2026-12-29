"""Quay màn hình tích hợp trực tiếp trong HDS-Play (dùng FFmpeg gdigrab + h264_nvenc/libx264).

Không cần mở cửa sổ app rời: bấm `Quay MH` để bắt đầu quay thẳng ra
`G:\\hdsplay\\Hds-Player\\data\\recordings\\<Tên Video>_screen.mp4`, bấm lần nữa để dừng an toàn.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .batch_export import sanitize_filename


def _ffmpeg_run(args: list[str], timeout: int = 1800):
    subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-y", "-loglevel", "error", *args], check=True,
                   timeout=timeout, stdin=subprocess.DEVNULL, capture_output=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def media_seconds(path: Path) -> float:
    try:
        r = subprocess.run(
            [shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return max(0.0, float(r.stdout.strip()))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def assemble(parts: list[Path], final: Path, voice: Path | None = None) -> Path:
    """Nối các đoạn đã quay và ghép giọng đọc thành một file .mp4 hoàn chỉnh. Chạy lâu được: gọi ở luồng nền.

    Chỉ xoá file gốc khi đã có file mới. Lỗi thì trả về đoạn quay đầu tiên, không mất gì.
    Hình luôn giữ đủ độ dài: giọng ngắn hơn thì đệm im lặng (trước đây -shortest cắt mất phần hình ở cuối).
    """
    tmp = final.with_name(final.stem + ".dang-ghep.mp4")
    list_file = final.with_name(final.stem + ".concat.txt")
    voice = voice if voice is not None and voice.exists() and voice.stat().st_size > 1000 else None
    try:
        # Dấu ' trong tên phim phải viết thành '\'' trong file danh sách của ffmpeg.
        quoted = (p.resolve().as_posix().replace("'", "'\\''") for p in parts)
        list_file.write_text("".join(f"file '{q}'\n" for q in quoted), encoding="utf-8")
        args = ["-f", "concat", "-safe", "0", "-i", str(list_file)]
        if voice:
            args += ["-i", str(voice), "-map", "0:v", "-map", "1:a", "-c:v", "copy",
                     "-af", "apad", "-c:a", "aac", "-b:a", "96k", "-shortest"]
        else:
            args += ["-c", "copy"]
        _ffmpeg_run([*args, "-movflags", "+faststart", str(tmp)])
        os.replace(tmp, final)
    except (OSError, subprocess.SubprocessError):
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return parts[0]
    finally:
        try:
            list_file.unlink(missing_ok=True)
        except OSError:
            pass
    for p in (*parts, *([voice] if voice else [])):
        try:
            p.unlink()
        except OSError:
            pass
    return final


class ScreenRecorder:
    def __init__(self, out_dir: Path | None = None):
        if out_dir is None:
            app_root = Path(__file__).resolve().parents[2]
            out_dir = app_root / "data" / "recordings"
        self.out_dir = Path(out_dir)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self.output_path: Path | None = None
        self.started_at: float = 0.0
        self._parts: list[Path] = []
        self._region: tuple[int, int, int, int] | None = None
        self._title: str = ""
        self._fps: int = 30
        self.paused: bool = False
        self.captured_seconds: float = 0.0   # tổng độ dài hình của các đoạn đã đóng

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _has_nvenc(self, ffmpeg: str) -> bool:
        try:
            r = subprocess.run(
                [ffmpeg, "-hide_banner", "-encoders"],
                capture_output=True, text=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return "h264_nvenc" in (r.stdout or "")
        except Exception:  # noqa: BLE001
            return False

    def _has_qsv(self, ffmpeg: str) -> bool:
        try:
            r = subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=black:size=128x128:rate=30:duration=0.1",
                    "-c:v", "h264_qsv", "-global_quality", "23", "-pix_fmt", "nv12",
                    "-f", "null", "-",
                ],
                capture_output=True, text=True, timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return r.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    def _detect_loopback_audio(self, ffmpeg: str) -> str | None:
        try:
            r = subprocess.run(
                [ffmpeg, "-hide_banner", "-f", "dshow", "-list_devices", "true", "-i", "dummy"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            text = (r.stderr or "") + "\n" + (r.stdout or "")
            import re
            for m in re.finditer(r'"([^"]*(?:Stereo Mix|virtual-audio-capturer|CABLE Output)[^"]*)"\s*\(audio\)', text, re.I):
                return m.group(1)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _launch_part(self, out_path: Path, fps: int, region: tuple[int, int, int, int] | None, record_audio: bool = False):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("Không tìm thấy ffmpeg trong PATH.")
        audio_dev = self._detect_loopback_audio(ffmpeg) if record_audio else None
        audio_in = ["-f", "dshow", "-i", f"audio={audio_dev}"] if audio_dev else []
        audio_out = ["-c:a", "aac", "-b:a", "128k"] if audio_dev else []
        if self._has_qsv(ffmpeg):
            vcodec = [
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-c:v", "h264_qsv", "-global_quality", "23", "-preset", "veryfast", "-pix_fmt", "nv12",
            ]
        else:
            vcodec = [
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
            ]
        region_args: list[str] = []
        if region is not None:
            rx, ry, rw, rh = region
            rw = max(16, int(rw) // 2 * 2)
            rh = max(16, int(rh) // 2 * 2)
            region_args = ["-offset_x", str(int(rx)), "-offset_y", str(int(ry)), "-video_size", f"{rw}x{rh}"]
        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1",
            *region_args,
            "-i", "desktop",
            *audio_in,
            *vcodec,
            *audio_out,
            # MP4 phân mảnh: app tắt ngang / mất điện thì phần đã quay vẫn mở được (trước đây mất moov là mất cả file).
            "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            str(out_path),
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self._lock:
            self._proc = proc
            self.output_path = out_path
            self.started_at = time.monotonic()

    def _close_proc(self):
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(b"q\r\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass

    def start(self, title: str = "", fps: int = 30, region: tuple[int, int, int, int] | None = None) -> Path:
        self._close_proc()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._parts = []
        self._region = region
        self._title = title
        self._fps = fps
        self.paused = False
        self.captured_seconds = 0.0
        stamp = time.strftime("%Y%m%d_%H%M%S")
        base = sanitize_filename(title, fallback="screen")
        part = self.out_dir / f"{base}_{stamp}_part1.mp4"
        self._parts.append(part)
        self._launch_part(part, fps, region)
        return part

    def pause(self):
        if self.paused or not self._parts:
            return
        self._close_proc()
        self.paused = True
        self.captured_seconds += media_seconds(self._parts[-1])

    def resume(self) -> Path:
        if not self._parts:
            raise RuntimeError("Chưa có phiên quay nào.")
        stamp = time.strftime("%Y%m%d_%H%M%S")
        base = sanitize_filename(self._title, fallback="screen")
        part = self.out_dir / f"{base}_{stamp}_part{len(self._parts) + 1}.mp4"
        self._parts.append(part)
        self.paused = False
        self._launch_part(part, self._fps, self._region)
        return part

    def finish_capture(self) -> tuple[list[Path], Path] | None:
        """Dừng quay ngay. Trả về (các đoạn, tên file cuối) để ghép bằng assemble(), hoặc None nếu chưa quay được gì."""
        self._close_proc()
        self.paused = False
        parts = [p for p in self._parts if p.exists() and p.stat().st_size > 0]
        self._parts = []
        if not parts:
            return None
        stamp = time.strftime("%Y%m%d_%H%M%S")
        return parts, self.out_dir / f"{sanitize_filename(self._title, fallback='screen')}_{stamp}.mp4"

    def stop(self) -> Path | None:
        done = self.finish_capture()
        return assemble(*done) if done else None


def select_screen_region(parent=None) -> tuple[int, int, int, int] | None:
    """Hiện lớp phủ kéo chuột chọn khung quay trên toàn bộ màn hình (Esc để hủy)."""
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
    from PySide6.QtWidgets import QDialog

    screens = QGuiApplication.screens()
    if not screens:
        return None
    virt = QRect()
    for s in screens:
        virt = virt.united(s.geometry())

    class _Overlay(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setCursor(Qt.CrossCursor)
            self.setGeometry(virt)
            self._origin = QPoint()
            self._current = QPoint()
            self._dragging = False
            self.result_region = None

        def paintEvent(self, _e):
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(0, 0, 0, 110))
            if self._dragging:
                r = QRect(self._origin, self._current).normalized()
                p.setCompositionMode(QPainter.CompositionMode_Clear)
                p.fillRect(r, Qt.transparent)
                p.setCompositionMode(QPainter.CompositionMode_SourceOver)
                p.setPen(QPen(QColor("#38bdf8"), 2))
                p.drawRect(r)
                p.setPen(QColor("#ffffff"))
                p.drawText(r.left() + 6, max(16, r.top() - 6), f"{r.width()}×{r.height()}  (Esc: hủy)")
            else:
                p.setPen(QColor("#38bdf8"))
                p.drawText(24, 34, "Kéo chuột chọn vùng cần quay màn hình  ·  Nhấn Esc để hủy")

        @staticmethod
        def _physical_cursor():
            import ctypes
            class _PT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            pt = _PT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            return pt.x, pt.y

        def mousePressEvent(self, e):
            if e.button() == Qt.LeftButton:
                self._origin = e.position().toPoint()
                self._current = self._origin
                self._phys_start = self._physical_cursor()
                self._dragging = True
                self.update()

        def mouseMoveEvent(self, e):
            if self._dragging:
                self._current = e.position().toPoint()
                self.update()

        def mouseReleaseEvent(self, e):
            if e.button() == Qt.LeftButton and self._dragging:
                r = QRect(self._origin, e.position().toPoint()).normalized()
                px2, py2 = self._physical_cursor()
                self._dragging = False
                if r.width() >= 20 and r.height() >= 20:
                    px1, py1 = self._phys_start
                    gx, gy = min(px1, px2), min(py1, py2)
                    gw, gh = abs(px2 - px1), abs(py2 - py1)
                    self.result_region = (gx, gy, gw, gh)
                    self.accept()
                else:
                    self.reject()

        def keyPressEvent(self, e):
            if e.key() == Qt.Key_Escape:
                self.reject()

    dlg = _Overlay()
    dlg.exec()
    return dlg.result_region




def _subtitle_window():
    """Cửa sổ trong suốt, bấm xuyên qua, chỉ to vừa đủ dòng chữ."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QWidget

    from . import sub_style

    class Window(QWidget):
        shown = None

        def show_lines(self, lines, geom, style, scale, matte=""):
            if (lines, geom, style, scale, matte) != self.shown:
                self.shown = (lines, geom, style, scale, matte)
                box = sub_style.bounds(lines, geom[2], geom[3], scale, matte).toAlignedRect()
                self.setGeometry(box.translated(geom[0], geom[1]))
                self.update()
            if not self.isVisible():
                self.show()

        def paintEvent(self, _e):
            if self.shown is None:
                return
            lines, (fx, fy, fw, fh), style, scale, matte = self.shown
            p = QPainter(self)
            p.translate(fx - self.x(), fy - self.y())
            sub_style.paint(p, lines, fw, fh, style, scale, matte)

    sub_style.ensure_font()
    w = Window()
    w.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput)
    w.setAttribute(Qt.WA_TranslucentBackground, True)
    w.setAttribute(Qt.WA_ShowWithoutActivating, True)
    return w


class RecordingBorder:
    """Hiển thị viền khung màu xanh lá (#22c55e) quanh đúng vùng quay (click-through)
    kèm thanh nổi 3 nút (● Quay / ❚❚ Tạm dừng / ■ Stop) đồng bộ 100% với app chính.
    """

    def __init__(self):
        self._win = None
        self._bar = None
        self._sub_win = None
        self._matte_wins: list = []
        self.matte = ""
        self._sub_geom = None
        self._sub_enabled = True
        self.sub_style, self.sub_scale = "capcut", 1.0    # theo lựa chọn ở cửa sổ chính
        self._sub_zoom = 1.0                              # nút A- / A+ trên thanh quay
        self._sub_last_text, self._sub_progress = "", 0.0
        self._btn_cc = None
        self._handles = []
        self._btn_rec = None
        self._btn_pause = None
        self._btn_stop = None
        self._lbl_time = None
        self._timer = None
        self._elapsed = 0.0
        self._tick_start = None


    def show(self, region: tuple[int, int, int, int], color: str = "#22c55e", on_rec=None, on_pause=None, on_stop=None, on_close=None, on_move=None, on_full=None, on_snap=None, state: str = "idle"):
        self.hide()
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

        rx, ry, rw, rh = region
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen else 1.0
        pad = 4  # đặt viền ra ngoài vùng quay 4px để không bị lọt vào video
        lx = int(round(rx / dpr)) - pad
        ly = int(round(ry / dpr)) - pad
        lw = int(round(rw / dpr)) + pad * 2
        lh = int(round(rh / dpr)) + pad * 2
        self._sub_geom = (int(round(rx / dpr)), int(round(ry / dpr)), int(round(rw / dpr)), int(round(rh / dpr)))

        class _Border(QWidget):
            def __init__(self):
                super().__init__(None)
                self.setWindowFlags(
                    Qt.FramelessWindowHint
                    | Qt.WindowStaysOnTopHint
                    | Qt.Tool
                    | Qt.WindowTransparentForInput
                )
                self.setAttribute(Qt.WA_TranslucentBackground, True)
                self.setAttribute(Qt.WA_ShowWithoutActivating, True)
                self.setGeometry(lx, ly, lw, lh)

            def paintEvent(self, _e):
                p = QPainter(self)
                p.setPen(QPen(QColor(color), 3))
                p.drawRect(1, 1, self.width() - 3, self.height() - 3)

        self._win = _Border()
        self._win.show()

        # Thanh nổi đặt ngay trên viền khung (không lọt vào vùng quay)
        bar = QWidget(None)
        bar.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        bar.setAttribute(Qt.WA_ShowWithoutActivating, True)
        bar.setStyleSheet("QWidget{background:rgba(15,23,42,235);border:1px solid #334155;border-radius:8px;}"
                          "QPushButton{color:#fff;background:#1e293b;border:1px solid #475569;border-radius:5px;padding:4px 10px;font-weight:bold;}"
                          "QPushButton:disabled{color:#64748b;background:#0f172a;}")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(6)

        win_ref = self._win
        size = [rw, rh]   # cỡ hiện tại, đổi khi kéo góc

        def report_region():
            """Khung vừa dời / đổi cỡ: phụ đề nổi và overlay phải theo khung mới, rồi mới báo cửa sổ chính."""
            g = win_ref.geometry()
            self._sub_geom = (g.x() + pad, g.y() + pad, g.width() - pad * 2, g.height() - pad * 2)
            self.place_matte()
            if self._sub_last_text:
                self.set_subtitle(self._sub_last_text, self._sub_progress)
            if on_move:
                on_move((int(round((g.x() + pad) * dpr)), int(round((g.y() + pad) * dpr)), size[0], size[1]))

        class _DragHandle(QLabel):
            def __init__(self):
                super().__init__("✥")
                self.setCursor(Qt.SizeAllCursor)
                self.setToolTip("Giữ chuột kéo để di chuyển khung quay")
                self.setStyleSheet("color:#38bdf8;font-size:15px;padding:0 6px;border:none;background:transparent;")
                self._drag_off = None

            def mousePressEvent(self, e):
                if e.button() == Qt.LeftButton:
                    self._drag_off = e.globalPosition().toPoint() - bar.pos()

            def mouseMoveEvent(self, e):
                if self._drag_off is not None:
                    np = e.globalPosition().toPoint() - self._drag_off
                    dx = np.x() - bar.x()
                    dy = np.y() - bar.y()
                    bar.move(np)
                    win_ref.move(win_ref.x() + dx, win_ref.y() + dy)
                    for _, hw in handles:
                        hw.move(hw.x() + dx, hw.y() + dy)

            def mouseReleaseEvent(self, _e):
                if self._drag_off is not None:
                    self._drag_off = None
                    report_region()

        b_drag = _DragHandle()
        b_full = QPushButton("⛶ Full")
        b_full.setToolTip("Chuyển nhanh sang quay toàn màn hình chính / về khung cũ")
        b_snap = QPushButton("📷")
        b_snap.setToolTip("Chụp ảnh PNG đúng khung đang chọn")
        b_cc = QPushButton("CC")
        b_cc.setCheckable(True)
        b_cc.setChecked(self._sub_enabled)
        b_cc.setToolTip("Hiện / tắt phụ đề tiếng Việt phía dưới khung quay")
        self._btn_cc = b_cc

        def _toggle_cc():
            self._sub_enabled = b_cc.isChecked()
            b_cc.setStyleSheet(
                "background:#2563eb;color:#ffffff;border-color:#3b82f6;"
                if self._sub_enabled else ""
            )
            if not self._sub_enabled and self._sub_win is not None:
                self._sub_win.hide()
            elif self._sub_enabled and self._sub_last_text:
                self.set_subtitle(self._sub_last_text, self._sub_progress)

        b_cc.clicked.connect(_toggle_cc)
        if self._sub_enabled:
            b_cc.setStyleSheet("background:#2563eb;color:#ffffff;border-color:#3b82f6;")
        b_fdec = QPushButton("A-")
        b_fdec.setToolTip("Giảm cỡ chữ phụ đề")
        b_finc = QPushButton("A+")
        b_finc.setToolTip("Tăng cỡ chữ phụ đề")

        def _change_font(delta: float):
            self._sub_zoom = max(0.6, min(2.0, self._sub_zoom + delta))
            if self._sub_enabled and self._sub_last_text:
                self.set_subtitle(self._sub_last_text, self._sub_progress)

        b_fdec.clicked.connect(lambda: _change_font(-0.1))
        b_finc.clicked.connect(lambda: _change_font(0.1))
        b_rec = QPushButton("● Quay")
        b_pause = QPushButton("❚❚ Tạm dừng")
        b_stop = QPushButton("■ Stop")
        b_close = QPushButton("✕")
        b_close.setToolTip("Đóng khung quay")
        if on_full:
            b_full.clicked.connect(on_full)
        if on_snap:
            b_snap.clicked.connect(on_snap)
        if on_rec:
            b_rec.clicked.connect(on_rec)
        if on_pause:
            b_pause.clicked.connect(on_pause)
        if on_stop:
            b_stop.clicked.connect(on_stop)
        if on_close:
            b_close.clicked.connect(on_close)
        else:
            b_close.clicked.connect(self.hide)
        lay.addWidget(b_drag)
        lay.addWidget(b_full)
        lay.addWidget(b_snap)
        lay.addWidget(b_cc)
        lay.addWidget(b_fdec)
        lay.addWidget(b_finc)
        lbl_time = QLabel("00:00")
        lbl_time.setStyleSheet("color:#e2e8f0;font-family:Consolas,monospace;font-size:13px;font-weight:bold;padding:0 6px;border:none;background:transparent;")
        lay.addWidget(lbl_time)
        lay.addWidget(b_rec)
        lay.addWidget(b_pause)
        lay.addWidget(b_stop)
        lay.addWidget(b_close)
        bar.adjustSize()
        by = max(4, ly - bar.height() - 6)
        bar.move(max(4, lx), by)
        bar.show()

        # 4 tay nắm góc để kéo giãn kích thước khung quay
        handles = []
        corner_defs = [
            ("tl", Qt.SizeFDiagCursor),
            ("tr", Qt.SizeBDiagCursor),
            ("bl", Qt.SizeBDiagCursor),
            ("br", Qt.SizeFDiagCursor),
        ]
        hs = 12

        def _place_handles():
            x0, y0, w0, h0 = win_ref.x(), win_ref.y(), win_ref.width(), win_ref.height()
            pos_map = {
                "tl": (x0 - hs, y0 - hs),
                "tr": (x0 + w0, y0 - hs),
                "bl": (x0 - hs, y0 + h0),
                "br": (x0 + w0, y0 + h0),
            }
            for tag, hw in handles:
                px, py = pos_map[tag]
                hw.move(px, py)

        class _CornerHandle(QWidget):
            def __init__(self, tag, cursor_shape):
                super().__init__(None)
                self.tag = tag
                self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
                self.setAttribute(Qt.WA_ShowWithoutActivating, True)
                self.setCursor(cursor_shape)
                self.setFixedSize(hs, hs)
                self.setStyleSheet(f"background:{color};border:1px solid #0f172a;border-radius:2px;")
                self._start_geo = None
                self._start_pos = None

            def mousePressEvent(self, e):
                if e.button() == Qt.LeftButton:
                    self._start_pos = e.globalPosition().toPoint()
                    self._start_geo = win_ref.geometry()

            def mouseMoveEvent(self, e):
                if self._start_pos is None:
                    return
                d = e.globalPosition().toPoint() - self._start_pos
                g = self._start_geo
                x1, y1, x2, y2 = g.left(), g.top(), g.right(), g.bottom()
                if "l" in self.tag:
                    x1 = min(x2 - 40, g.left() + d.x())
                if "r" in self.tag:
                    x2 = max(x1 + 40, g.right() + d.x())
                if "t" in self.tag:
                    y1 = min(y2 - 40, g.top() + d.y())
                if "b" in self.tag:
                    y2 = max(y1 + 40, g.bottom() + d.y())
                win_ref.setGeometry(x1, y1, x2 - x1 + 1, y2 - y1 + 1)
                bar.move(max(4, x1), max(4, y1 - bar.height() - 6))
                _place_handles()

            def mouseReleaseEvent(self, _e):
                if self._start_pos is not None:
                    self._start_pos = None
                    size[:] = [int(round((win_ref.width() - pad * 2) * dpr)),
                               int(round((win_ref.height() - pad * 2) * dpr))]
                    report_region()

        for tag, cshape in corner_defs:
            hw = _CornerHandle(tag, cshape)
            handles.append((tag, hw))
            hw.show()
        _place_handles()

        self._bar = bar
        self._handles = [hw for _, hw in handles]
        self._lbl_time = lbl_time
        self._btn_rec = b_rec
        self._btn_pause = b_pause
        self._btn_stop = b_stop
        self._update_timer_label()
        from PySide6.QtCore import QTimer
        if self._timer is None:
            self._timer = QTimer()
            self._timer.setInterval(250)
            self._timer.timeout.connect(self._update_timer_label)
        self._timer.start()
        self.set_state(state)

    def _update_timer_label(self):
        if self._lbl_time is None:
            return
        total = self._elapsed
        if self._tick_start is not None:
            total += max(0.0, time.monotonic() - self._tick_start)
        s = int(total)
        self._lbl_time.setText(f"{s // 60:02d}:{s % 60:02d}")

    def set_state(self, state: str):
        if self._bar is None:
            return
        if state == "recording":
            if self._tick_start is None:
                self._tick_start = time.monotonic()
            self._btn_rec.setText("● Đang quay")
            self._btn_rec.setStyleSheet("background:#16a34a;color:#fff;border:1px solid #22c55e;border-radius:5px;padding:4px 10px;font-weight:bold;")
            self._btn_rec.setEnabled(False)
            self._btn_pause.setText("❚❚ Tạm dừng")
            self._btn_pause.setEnabled(True)
            self._btn_stop.setEnabled(True)
        elif state == "paused":
            if self._tick_start is not None:
                self._elapsed += max(0.0, time.monotonic() - self._tick_start)
                self._tick_start = None
            self._btn_rec.setText("▶ Tiếp tục")
            self._btn_rec.setStyleSheet("background:#d97706;color:#fff;border:1px solid #fbbf24;border-radius:5px;padding:4px 10px;font-weight:bold;")
            self._btn_rec.setEnabled(True)
            self._btn_pause.setText("Đã tạm dừng")
            self._btn_pause.setEnabled(False)
            self._btn_stop.setEnabled(True)
        else:  # idle
            self._elapsed = 0.0
            self._tick_start = None
            self._btn_rec.setText("● Quay")
            self._btn_rec.setStyleSheet("")
            self._btn_rec.setEnabled(True)
            self._btn_pause.setText("❚❚ Tạm dừng")
            self._btn_pause.setEnabled(False)
            self._btn_stop.setEnabled(False)
        self._update_timer_label()

    def set_subtitle(self, text: str, progress: float = 0.0):
        """Phụ đề nổi trong khung quay (bấm xuyên qua được), cùng chuẩn với video xuất ra. progress: câu đã đọc tới đâu."""
        from . import sub_style

        self._sub_last_text, self._sub_progress = text or "", progress
        lines, scale = (), self.sub_scale * self._sub_zoom
        if self._sub_enabled and self._sub_geom:
            lines = sub_style.chunk_at(self._sub_last_text, progress, *self._sub_geom[2:], scale)
        if not lines:
            if self._sub_win is not None:
                self._sub_win.hide()
            return
        if self._sub_win is None:
            self._sub_win = _subtitle_window()
        self._sub_win.show_lines(lines, self._sub_geom, self.sub_style, scale, self.matte)

    def place_matte(self):
        """Hai viền đen trong khung quay (bấm xuyên qua được). Phụ đề luôn nằm trên viền."""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget

        from . import sub_style

        bars = sub_style.matte_bars(*self._sub_geom[2:], self.matte) if self._sub_geom else (0, 0)
        if not any(bars):
            for w in self._matte_wins:
                w.hide()
            return
        while len(self._matte_wins) < 2:
            w = QWidget()
            w.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowTransparentForInput)
            w.setAttribute(Qt.WA_ShowWithoutActivating, True)
            w.setStyleSheet("background: #000000;")
            self._matte_wins.append(w)
        fx, fy, fw, fh = self._sub_geom
        for w, y, n in zip(self._matte_wins, (fy, fy + fh - bars[1]), bars):
            w.setGeometry(fx, y, fw, max(1, n))
            w.setVisible(n > 0)
        if self._sub_win is not None and self._sub_win.isVisible():
            self._sub_win.raise_()

    def hide(self):
        if self._timer is not None:
            self._timer.stop()
        for w in [self._bar, self._win, self._sub_win, *self._matte_wins, *getattr(self, "_handles", [])]:
            if w is not None:
                try:
                    w.close()
                    w.deleteLater()
                except Exception:  # noqa: BLE001
                    pass
        self._bar = None
        self._win = None
        self._sub_win = None
        self._matte_wins = []
        self._sub_geom = None
        # Giữ nguyên lựa chọn CC và cỡ chữ: show() gọi hide() trước, đặt lại ở đây thì bấm Quay là mất cài đặt.
        self._sub_last_text = ""
        self._btn_cc = None
        self._handles = []
        self._btn_rec = None
        self._btn_pause = None
        self._btn_stop = None
        self._lbl_time = None
        self._timer = None
        self._elapsed = 0.0
        self._tick_start = None



def capture_region_png(title: str = "", region: tuple[int, int, int, int] | None = None, out_dir: Path | None = None) -> Path:
    """Chụp 1 ảnh PNG đúng vùng `region` (Win32 pixel thật) bằng ffmpeg gdigrab."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("Không tìm thấy ffmpeg trong PATH.")
    if out_dir is None:
        out_dir = Path(__file__).resolve().parents[2] / "data" / "recordings"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = sanitize_filename(title, fallback="shot")
    out_path = out_dir / f"{base}_{stamp}.png"
    region_args: list[str] = []
    if region is not None:
        rx, ry, rw, rh = region
        region_args = ["-offset_x", str(int(rx)), "-offset_y", str(int(ry)), "-video_size", f"{max(2, int(rw))}x{max(2, int(rh))}"]
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "gdigrab", "-draw_mouse", "0", *region_args, "-i", "desktop", "-frames:v", "1", str(out_path)]
    subprocess.run(cmd, check=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out_path
