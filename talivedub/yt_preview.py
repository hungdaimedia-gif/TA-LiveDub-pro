"""Khung video bên trái: tải bản 360p về data\\cache\\preview rồi phát bám theo đồng hồ lồng tiếng.

Ba phần tách rời:
  - PreviewFetcher: chạy yt-dlp ở tiến trình riêng, báo % tải, huỷ được ngay khi đổi video / đóng app.
  - VideoCanvas: tự vẽ khung hình từ QVideoSink. Không dùng QVideoWidget ở đây vì nó tạo cửa sổ con riêng của
    Windows, đặt trong QScrollArea dễ bị đen / đè lên nút khi cuộn.
  - YtPreview: ghép hai phần trên, giữ hình khớp đồng hồ. Lệch ít thì chỉnh tốc độ ±8 %, lệch nhiều mới tua,
    và mỗi lần tua không ăn thua thì chờ lâu hơn (không tua liên tục gây giật).

Tắt tiếng (mặc định) = không mở thiết bị âm thanh nào, nên không đụng tiếng Chrome / giọng đọc.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import sub_style
from .downloader import NO_WINDOW, _friendly, ytdlp_dir
from .textutil import time_short

CACHE_LIMIT = 500_000_000      # tổng dung lượng bản xem trước giữ lại; quá thì xoá bản lâu không xem
MIN_BYTES = 50_000
STALL_SECONDS = 90               # yt-dlp im lặng quá chừng này → coi như treo
_YT_ID = re.compile(r"^[\w-]{11}$")
# 18 = MP4 360p có sẵn hình + tiếng. Hết thì lấy bản chỉ có hình H.264 (khung này mặc định tắt tiếng).
_FORMAT = ("18/b[ext=mp4][height<=480]/bv*[ext=mp4][vcodec^=avc1][height<=480]"
           "/b[ext=mp4][height<=?480]/w[ext=mp4]")   # trang khác YouTube hay không khai chiều cao
_PROGRESS = ("download:HDS|%(progress.downloaded_bytes)s|%(progress.total_bytes)s"
             "|%(progress.total_bytes_estimate)s|%(progress.speed)s")


def video_url(vid: str, page_url: str = "") -> str:
    """Link để tải: YouTube thì dựng từ mã video, trang khác (Facebook, Bilibili…) thì dùng link trang."""
    if _YT_ID.match(vid or "") and (not page_url or "youtu" in page_url):
        return f"https://www.youtube.com/watch?v={vid}"
    return page_url if page_url.startswith("http") else ""


def _ytdlp_commands() -> list[tuple[list[str], dict]]:
    """Các cách gọi yt-dlp, thử lần lượt: bản kèm app (tools\\YtDlp) trước, rồi bản cài trong máy."""
    out: list[tuple[list[str], dict]] = []
    yd = ytdlp_dir()
    if yd is not None and not getattr(sys, "frozen", False):
        cmd = [sys.executable, "-m", "yt_dlp"]
        qjs = yd / ("qjs.exe" if sys.platform == "win32" else "qjs")
        if qjs.is_file():
            cmd += ["--js-runtimes", f"quickjs:{qjs}", "--remote-components", "ejs:github"]
        out.append((cmd, {"PYTHONPATH": str(yd)}))
    exe = shutil.which("yt-dlp")
    if exe is None:
        cand = Path(sys.executable).parent / ("yt-dlp.exe" if sys.platform == "win32" else "yt-dlp")
        exe = str(cand) if cand.is_file() else None
    if exe:
        cmd = [exe]
        if shutil.which("node"):
            cmd += ["--js-runtimes", "node"]
        out.append((cmd, {}))
    return out


def kill_tree(proc: subprocess.Popen | None):
    """Tắt tiến trình và các tiến trình con (yt-dlp.exe mở thêm python / qjs). Không chặn giao diện."""
    if proc is None or proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.Popen(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def prune_cache(folder: Path, keep: Path | None = None, limit: int = CACHE_LIMIT):
    """Xoá bản xem trước lâu không dùng khi tổng dung lượng vượt giới hạn. File đang mở thì Windows không cho xoá: bỏ qua."""
    items = []
    for p in folder.glob("*.mp4*"):
        try:
            st = p.stat()
            items.append((st.st_mtime, st.st_size, p))
        except OSError:
            pass
    total = sum(size for _, size, _ in items)
    for _mtime, size, p in sorted(items):
        if total <= limit:
            return
        if keep is not None and p == keep:
            continue
        try:
            p.unlink()
            total -= size
        except OSError:
            pass


class PreviewFetcher(QObject):
    """Tải một bản xem trước tại một thời điểm. Tín hiệu phát từ luồng nền, Qt tự chuyển về luồng giao diện."""
    progress = Signal(int, float, str)    # (lượt tải, % hoặc -1, chữ)
    finished = Signal(int, str)
    failed = Signal(int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._ticket = 0
        self.last_output = 0.0

    def start(self, url: str, out: Path, media: tuple[str, dict] = ("", {})) -> int:
        """media: (link file video, header) lấy thẳng từ trang, thử trước yt-dlp."""
        self.cancel()
        with self._lock:
            self._ticket += 1
            ticket = self._ticket
        self.last_output = time.monotonic()
        threading.Thread(target=self._run, args=(ticket, url, out, media), daemon=True).start()
        return ticket

    def cancel(self):
        with self._lock:
            self._ticket += 1
            proc, self._proc = self._proc, None
        kill_tree(proc)

    def _alive(self, ticket: int) -> bool:
        return ticket == self._ticket

    def _run(self, ticket: int, url: str, out: Path, media: tuple[str, dict]):
        error = "Chưa có yt-dlp (thư mục tools\\YtDlp)."
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            tools = _ytdlp_commands()
            jobs = [(cmd, env, url, _FORMAT) for cmd, env in tools] if url else []
            if media[0]:
                # Chỉ chuyển Referer / User-Agent: cookie mà nằm trên dòng lệnh thì chương trình khác đọc được.
                extra = [a for k, v in media[1].items() if k.lower() in ("referer", "user-agent")
                         for a in ("--add-header", f"{k}:{v}")]
                jobs = [([*cmd, *extra], env, media[0], "b/w") for cmd, env in tools] + jobs
            for cmd, env, link, fmt in jobs:
                if not self._alive(ticket):
                    return
                error = self._try(ticket, cmd, env, link, out, fmt)
                if not self._alive(ticket):
                    return
                if out.is_file() and out.stat().st_size >= MIN_BYTES:
                    prune_cache(out.parent, keep=out)
                    self.finished.emit(ticket, str(out))
                    return
        except Exception as e:   # noqa: BLE001
            error = str(e)
        if self._alive(ticket):
            self.failed.emit(ticket, error)

    def _try(self, ticket, base, env, url, out, fmt) -> str:
        """Chạy một lần yt-dlp. Trả về câu báo lỗi (chỉ dùng khi không có file)."""
        cmd = [*base, "--ignore-config", "--no-playlist", "--no-warnings", "--newline", "--progress",
               "--progress-template", _PROGRESS, "--socket-timeout", "15", "--retries", "3",
               "--match-filters", "!is_live", "--max-filesize", "800M", "--no-mtime",
               "-f", fmt, "-o", str(out).replace("%", "%%"), "--", url]
        with self._lock:
            if ticket != self._ticket:
                return ""
            proc = self._proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", **env})
        error, last = "", 0.0
        with proc.stdout:
            for line in proc.stdout:
                self.last_output = time.monotonic()
                line = line.strip()
                if line.startswith("ERROR"):
                    error = line
                elif line.startswith("HDS|") and self.last_output - last > 0.15:
                    last = self.last_output
                    self._report(ticket, line)
        proc.wait()
        return _friendly(error) if error else "Không tải được bản xem trước (đang phát trực tiếp hoặc file quá lớn)."

    def _report(self, ticket: int, line: str):
        def num(s):
            try:
                return float(s)
            except ValueError:
                return 0.0
        done, total, estimate, speed = (num(s) for s in line.split("|")[1:5])
        total = total or estimate
        pct = min(100.0, done * 100 / total) if total else -1.0
        text = f"{done / 1e6:.1f}/{total / 1e6:.1f} MB" if total else f"{done / 1e6:.1f} MB"
        if speed:
            text += f" · {speed / 1e6:.1f} MB/s"
        self.progress.emit(ticket, pct, text)


class VideoCanvas(QWidget):
    """Vẽ khung hình mới nhất, tỉ lệ 16:9. Chưa có hình thì hiện chữ và thanh tiến độ."""

    matte_dragged = Signal(str)        # người dùng kéo mép viền đen trên hình

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sink = QVideoSink(self)
        self.sink.videoFrameChanged.connect(self._on_frame)
        self._frame: QVideoFrame | None = None
        self._image: QImage | None = None
        self._message = "Chờ video…"
        self._percent = -1.0
        self.frames = 0
        self._sub = ("", 0.0, "", 1.0, "")
        self._sub_lines: tuple = ()
        self._grip: str | None = None        # mép viền đang kéo: "top" | "bottom"
        self._over = False
        self.setMouseTracking(True)
        sub_style.ensure_font()
        self.setMinimumHeight(180)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        h = max(180, round(self.width() * 9 / 16))
        if h != self.height():
            self.setFixedHeight(h)

    def _on_frame(self, frame: QVideoFrame):
        if not frame.isValid():
            return
        self.frames += 1
        self._frame = frame
        self._image = None      # đổi sang ảnh lúc vẽ: khung không hiện (tab bị che) thì khỏi tốn công
        self._message = ""
        if self._sub[0] and not self._sub_lines:
            self._sub_lines = self._lines()
        self.update()

    # ------------------------------------------------------------------ kéo viền đen ngay trên hình
    GRAB = 9          # bấm cách mép viền chừng này px vẫn nắm được

    def _edges(self) -> dict[str, float] | None:
        """Toạ độ y (trong khung) của mép viền trên / dưới; None nếu chưa có hình."""
        size = self._picture_size()
        if not size.isValid() or size.height() < 40:
            return None
        y0 = (self.height() - size.height()) / 2
        top, bottom = sub_style.matte_bars(size.width(), size.height(), self._sub[4])
        return {"top": y0 + top, "bottom": y0 + size.height() - bottom}

    def _grip_at(self, y: float) -> str | None:
        near = {k: abs(v - y) for k, v in (self._edges() or {}).items()}
        best = min(near, key=near.get, default=None)
        return best if best is not None and near[best] <= self.GRAB else None

    def _paint_grips(self, p: QPainter, w: float, h: float):
        top, bottom = sub_style.matte_bars(w, h, self._sub[4])
        for name, y, n in (("top", top, top), ("bottom", h - bottom, bottom)):
            on = self._grip == name
            p.setPen(QPen(QColor("#f0a24a" if on else "#94a3b8"), 1, Qt.DashLine))
            p.drawLine(QPointF(0, y), QPointF(w, y))
            mid = max(5.0, min(h - 5.0, y))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#f0a24a" if on else "#e2e8f0"))
            p.drawRoundedRect(QRectF(w / 2 - 22, mid - 4, 44, 8), 4, 4)
            if on:
                p.setPen(QColor("#ffffff"))
                p.drawText(QRectF(w / 2 + 28, mid - 9, 60, 18), Qt.AlignVCenter | Qt.AlignLeft, f"{n * 100 / h:.0f}%")

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._grip = self._grip_at(e.position().y())
            self.update()

    def mouseMoveEvent(self, e):
        y = e.position().y()
        if self._grip is None:
            self.setCursor(Qt.SizeVerCursor if self._grip_at(y) else Qt.ArrowCursor)
            return
        size = self._picture_size()
        if not size.isValid():
            return
        h, y0 = size.height(), (self.height() - size.height()) / 2
        top, bottom = (n / h for n in sub_style.matte_bars(size.width(), h, self._sub[4]))
        part = (y - y0) / h if self._grip == "top" else (y0 + h - y) / h
        part = 0.0 if part < 0.012 else part                 # sát mép thì coi như bỏ viền
        matte = sub_style.custom_matte(part, bottom) if self._grip == "top" else sub_style.custom_matte(top, part)
        if matte != self._sub[4]:
            self._sub = (*self._sub[:4], matte)
            self.update()
            self.matte_dragged.emit(matte)

    def mouseReleaseEvent(self, _e):
        self._grip = None
        self.update()

    def enterEvent(self, e):
        self._over = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._over = False
        self.update()
        super().leaveEvent(e)

    def set_subtitle(self, text: str, progress: float, style: str, scale: float, matte: str = ""):
        """Phụ đề vẽ thử lên khung xem trước, đúng kiểu sẽ có trong video xuất ra."""
        sub = (text, progress, style, scale, self._sub[4] if self._grip else matte)
        if sub == self._sub:
            return
        restyled = sub[2:] != self._sub[2:]
        self._sub = sub
        lines = self._lines()
        if lines != self._sub_lines or restyled:
            self._sub_lines = lines
            self.update()

    def _lines(self) -> tuple:
        text, progress, _style, scale, _matte = self._sub
        size = self._picture_size()
        return sub_style.chunk_at(text, progress, size.width(), size.height(), scale) if text and size.isValid() else ()

    def _picture_size(self):
        """Cỡ hình đang hiện trong khung (chưa có hình thì không hợp lệ)."""
        return self._frame.size().scaled(self.size(), Qt.KeepAspectRatio) if self._frame is not None else QSize()

    def show_message(self, text: str, percent: float = -1.0):
        """Xoá hình đang hiện, thay bằng chữ (kèm thanh % nếu percent ≥ 0)."""
        if self._frame is None and text == self._message and abs(percent - self._percent) < 0.5:
            return
        self._frame = self._image = None
        self._message, self._percent = text, percent
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 6, 6)
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor("#000000"))
        if self._frame is not None:
            if self._image is None:
                self._image = self._frame.toImage()
            if not self._image.isNull():
                size = self._image.size().scaled(self.size(), Qt.KeepAspectRatio)
                at = QPointF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2)
                p.drawImage(QRectF(at.x(), at.y(), size.width(), size.height()), self._image)
                p.translate(at)
                sub_style.paint_matte(p, size.width(), size.height(), self._sub[4])
                if self._sub_lines:
                    sub_style.paint(p, self._sub_lines, size.width(), size.height(), *self._sub[2:])
                if self._over or self._grip:
                    self._paint_grips(p, size.width(), size.height())
                return
        r = self.rect().adjusted(16, 8, -16, -8)
        p.setPen(QColor("#94a3b8"))
        p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, self._message)
        if self._percent >= 0:
            bar = QRectF(24, self.height() - 26, self.width() - 48, 5)
            p.fillRect(bar, QColor("#1f2737"))
            p.fillRect(QRectF(bar.left(), bar.top(), bar.width() * self._percent / 100, 5), QColor("#38bdf8"))


class YtPreview(QFrame):
    """Khung video + dòng trạng thái + nút tiếng / tải lại / mở trang. Cửa sổ chính gọi `sync()` mỗi 200 ms."""
    open_requested = Signal()

    HARD = 0.8            # lệch quá chừng này giây → tua
    SOFT = 0.15           # lệch quá chừng này → chỉnh nhẹ tốc độ cho đuổi kịp
    SOFT_AUDIBLE = 0.30   # đang bật tiếng thì dễ tính hơn (đổi tốc độ nghe ra được)
    SETTLED = 0.05
    TRIM = 0.08
    SEEK_WAIT = 0.7       # tối thiểu giữa hai lần tua sửa lệch, nhân đôi mỗi lần không ăn thua
    SEEK_WAIT_MAX = 6.0
    FROZEN = 5.0          # đang phát mà vị trí đứng yên chừng này giây → mở lại file
    SWITCH_DELAY = 0.6    # đổi video liên tục: chờ yên rồi mới tải

    def __init__(self, folder: Path, parent=None):
        super().__init__(parent)
        self.folder = Path(folder)
        self._key: tuple[str, str] = ("", "")
        self._media: tuple[str, dict] = ("", {})
        self._path: Path | None = None
        self._start_at: float | None = None
        self._ticket = 0
        self._phase = "idle"      # idle | wait | download | ready | error
        self._error = ""
        self._redownloaded = False
        self._reloads = 0
        self._closed = False
        self._player: QMediaPlayer | None = None
        self._audio: QAudioOutput | None = None
        self._devices: QMediaDevices | None = None
        self._reset_follow()

        self.setObjectName("ytMiniCard")
        self.setStyleSheet("QFrame#ytMiniCard { background: #10141e; border: 1px solid #262f42; border-radius: 10px; }"
                           "QPushButton { padding: 3px 8px; font-size: 11px; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(5)
        self.canvas = VideoCanvas()
        lay.addWidget(self.canvas)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.state_lbl = QLabel("Chờ video…")
        self.mute_btn = QPushButton("🔇")
        self.mute_btn.setCheckable(True)
        self.mute_btn.setChecked(True)
        self.mute_btn.setFixedWidth(34)
        self.mute_btn.setToolTip("Bật / tắt tiếng gốc trong khung này. Chrome cũng đang phát tiếng video, "
                                 "bật ở đây sẽ nghe hai lần.")
        self.mute_btn.toggled.connect(self._on_mute)
        self.retry_btn = QPushButton("↻ Tải lại")
        self.retry_btn.clicked.connect(self.retry)
        self.retry_btn.hide()
        self.open_btn = QPushButton("↗ Mở trang")
        self.open_btn.clicked.connect(self.open_requested)
        row.addWidget(self.state_lbl, 1)
        for b in (self.retry_btn, self.mute_btn, self.open_btn):
            row.addWidget(b)
        lay.addLayout(row)

        self.fetcher = PreviewFetcher(self)
        self.fetcher.progress.connect(self._on_progress)
        self.fetcher.finished.connect(self._on_fetched)
        self.fetcher.failed.connect(self._on_fetch_failed)
        self._set_label("Chờ video…", "#64748b")

    # ------------------------------------------------------------------ nhịp từ cửa sổ chính
    def sync(self, vid: str, page_url: str, now: float, dur: float, playing: bool, rate: float, ad: bool,
             media: tuple[str, dict] = ("", {})):
        if self._closed:
            return
        # Chỉ mã video quyết định "đổi video": link trang có thể thêm &t=… mà vẫn là video đó.
        if vid != self._key[0]:
            self._switch(vid, page_url)
            # RedNote bắt đăng nhập khi tải bằng yt-dlp nhưng trang phát thẳng file mp4. Facebook / Bilibili tách
            # riêng hình và tiếng nên link gửi kèm có thể chỉ là tiếng → để yt-dlp lo.
            self._media = media if vid.startswith("xhs_") else ("", {})
        m = time.monotonic()
        if self._phase == "wait" and m >= self._start_at:
            self._begin()
        elif self._phase == "download" and m - self.fetcher.last_output > STALL_SECONDS:
            self.fetcher.cancel()
            self._fail("Tải bản xem trước bị treo quá lâu.")
        elif self._phase == "ready":
            if ad:                       # lúc quảng cáo, thời gian Chrome báo là của quảng cáo → đứng yên
                self._pause()
            else:
                self._follow(max(0.0, now), playing, rate, m)
        if ad and vid:
            self._set_label("⚠ Đang gặp quảng cáo", "#f59e0b")
        elif self._phase == "ready":
            self._set_label(f"{'● Đang phát' if playing else '⏸ Tạm dừng'} · {time_short(now)} / {time_short(dur)}",
                            "#94a3b8")

    # ------------------------------------------------------------------ đổi video / tải
    def _switch(self, vid: str, page_url: str):
        self.fetcher.cancel()
        self._release()
        self._key = (vid, page_url)
        self._redownloaded = False
        self._reloads = 0
        self.retry_btn.hide()
        if not vid:
            self._phase = "idle"
            self.canvas.show_message("Chờ video…")
            self._set_label("Chờ video…", "#64748b")
            return
        name = re.sub(r"[^\w-]+", "_", vid)[:80]
        self._path = self.folder / f"{name}.mp4"
        if self._cached():
            self._load()
        else:
            self._phase = "wait"
            self._start_at = time.monotonic() + self.SWITCH_DELAY
            self.canvas.show_message("Chuẩn bị tải bản xem trước…")
            self._set_label("⏳ Chuẩn bị…", "#38bdf8")

    def current_file(self) -> Path | None:
        """File đang mở trong khung (đừng xoá)."""
        return self._path

    def cached_file(self, vid: str) -> Path | None:
        """Bản xem trước đã tải xong của video này (nếu có)."""
        return self._path if vid and vid == self._key[0] and self._cached() else None

    def _cached(self) -> bool:
        try:
            return self._path is not None and self._path.stat().st_size >= MIN_BYTES
        except OSError:
            return False

    def _begin(self):
        url = video_url(*self._key)
        if not url and not self._media[0]:
            self._fail("Trang này không có bản xem trước.")
            return
        self._phase = "download"
        self.canvas.show_message("Đang lấy thông tin video…", 0.0)
        self._set_label("⏳ Đang lấy thông tin video…", "#38bdf8")
        self._ticket = self.fetcher.start(url, self._path, self._media)

    def retry(self):
        self.retry_btn.hide()
        self._release()
        self._redownloaded = False
        self._reloads = 0
        if self._path is not None:
            self._start_at = 0.0
            if self._cached():
                self._load()
            else:
                self._phase = "wait"

    def _on_progress(self, ticket: int, pct: float, text: str):
        if ticket != self._ticket or self._phase != "download":
            return
        head = f"Đang tải bản xem trước {pct:.0f}%" if pct >= 0 else "Đang tải bản xem trước"
        self.canvas.show_message(f"{head}\n{text}", max(0.0, pct))
        self._set_label(f"⏳ {head}", "#38bdf8")

    def _on_fetched(self, ticket: int, _path: str):
        if ticket == self._ticket and self._phase == "download" and not self._closed:
            self._load()

    def _on_fetch_failed(self, ticket: int, msg: str):
        if ticket == self._ticket and self._phase == "download" and not self._closed:
            self._fail(msg)

    def _fail(self, msg: str):
        self._release()
        self._phase = "error"
        self._error = msg
        self.canvas.show_message(f"Không xem trước được.\n{msg}\nLồng tiếng vẫn chạy bình thường.")
        self._set_label("✕ Không xem trước được", "#f87171")
        self.retry_btn.show()

    # ------------------------------------------------------------------ trình phát
    def _ensure_player(self) -> QMediaPlayer:
        if self._player is None:
            p = QMediaPlayer(self)
            p.setVideoSink(self.canvas.sink)
            p.errorOccurred.connect(self._on_player_error)
            self._player = p
            if not self.mute_btn.isChecked():
                self._on_mute(False)
        return self._player

    def _load(self):
        p = self._ensure_player()
        self._phase = "ready"
        self._reset_follow()
        self.canvas.show_message("Đang mở video…")
        try:
            os.utime(self._path)     # đánh dấu vừa xem, để dọn cache xoá bản cũ trước
        except OSError:
            pass
        p.setSource(QUrl.fromLocalFile(str(self._path)))
        p.pause()                    # hiện khung hình đầu ngay cả khi video đang dừng

    def _release(self):
        """Dừng và nhả file (Windows không cho xoá / ghi đè file còn mở)."""
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        self._reset_follow()

    def _reset_follow(self):
        self._last: tuple[float, float, float] | None = None   # (mốc, lúc, tốc độ thực) của nhịp trước
        self._seek_wait = self.SEEK_WAIT
        self._seek_at = -1e9
        self._paused_target: float | None = None
        self._trimming = 0
        self._moved_at = time.monotonic()
        self._moved_pos = -1

    def _on_player_error(self, _err, text: str):
        if self._phase == "ready":
            # Không tháo trình phát ngay trong tín hiệu của chính nó.
            QTimer.singleShot(0, lambda path=self._path: self._recover(path, text))

    def _recover(self, path, text: str):
        """File tải về bị hỏng: xoá, tải lại đúng một lần rồi mới báo lỗi."""
        if self._closed or self._phase != "ready" or path != self._path:
            return
        self._release()
        if self._redownloaded:
            self._fail(text or "File xem trước bị hỏng.")
            return
        self._redownloaded = True
        try:
            self._path.unlink(missing_ok=True)
        except OSError as e:
            self._fail(str(e))
            return
        self._begin()

    def _pause(self):
        if self._player.playbackState() == QMediaPlayer.PlayingState:
            self._player.pause()
        self._last = None
        self._moved_at = time.monotonic()

    def _seek(self, target: float, m: float):
        self._player.setPosition(round(target * 1000))
        self._seek_at = m
        self._moved_at = m

    def _set_rate(self, rate: float):
        if abs(self._player.playbackRate() - rate) > 0.001:
            self._player.setPlaybackRate(rate)

    def _follow(self, target: float, playing: bool, rate: float, m: float):
        p = self._player
        if p.mediaStatus() in (QMediaPlayer.LoadingMedia, QMediaPlayer.NoMedia):
            return
        # Người dùng vừa tua (đồng hồ nhảy khỏi chỗ dự kiến) → sửa ngay, không chờ
        if self._last is not None:
            t0, m0, r0 = self._last
            if abs(target - (t0 + (m - m0) * r0)) > self.HARD:
                self._seek_wait, self._seek_at = self.SEEK_WAIT, -1e9
        self._last = (target, m, rate if playing else 0.0)

        length = p.duration() / 1000
        if length > 0 and target >= length - 0.15:      # hết video: play() ở cuối sẽ quay về đầu
            if p.playbackState() == QMediaPlayer.PlayingState:
                p.pause()
            return

        drift = p.position() / 1000 - target
        if not playing:
            if p.playbackState() != QMediaPlayer.PausedState:
                p.pause()
            self._trimming = 0
            self._moved_at = m
            if abs(drift) > self.SETTLED and (self._paused_target is None or abs(self._paused_target - target) > 0.02):
                self._paused_target = target            # mỗi vị trí dừng chỉ tua đúng một lần
                self._seek(target, m)
            return

        self._paused_target = None
        if p.playbackState() != QMediaPlayer.PlayingState:
            self._set_rate(rate)
            p.play()
        if abs(drift) > self.HARD:
            self._trimming = 0
            self._set_rate(rate)
            if m - self._seek_at >= self._seek_wait:
                if self._seek_at > 0:
                    self._seek_wait = min(self._seek_wait * 2, self.SEEK_WAIT_MAX)
                self._seek(target, m)
        elif m - self._seek_at > 0.4:                   # vừa tua xong: để hình ổn định rồi mới đo
            self._seek_wait = self.SEEK_WAIT
            soft = self.SOFT if p.audioOutput() is None else self.SOFT_AUDIBLE
            if self._trimming and (abs(drift) < self.SETTLED or drift * self._trimming > 0):
                self._trimming = 0
            elif not self._trimming and abs(drift) > soft:
                self._trimming = -1 if drift > 0 else 1
            self._set_rate(rate * (1 + self.TRIM * self._trimming))
        self._watch_frozen(p, m)

    def _watch_frozen(self, p: QMediaPlayer, m: float):
        if p.position() != self._moved_pos:
            self._moved_pos, self._moved_at = p.position(), m
        elif m - self._moved_at > self.FROZEN:
            self._reloads += 1
            if self._reloads > 2:
                self._fail("Trình phát bị đứng hình.")
                return
            self._release()
            self._load()

    # ------------------------------------------------------------------ tiếng
    def _on_mute(self, muted: bool):
        self.mute_btn.setText("🔇" if muted else "🔊")
        if self._player is None:
            return
        if muted:
            self._player.setAudioOutput(None)
            if self._audio is not None:
                self._audio.deleteLater()
                self._audio = None
            return
        if self._devices is None:
            self._devices = QMediaDevices(self)
            self._devices.audioOutputsChanged.connect(self._follow_default_device)
        self._audio = QAudioOutput(QMediaDevices.defaultAudioOutput(), self)
        self._audio.setVolume(0.7)
        self._player.setAudioOutput(self._audio)

    def _follow_default_device(self):
        if self._audio is not None:
            self._audio.setDevice(QMediaDevices.defaultAudioOutput())

    def _set_label(self, text: str, color: str):
        if self.state_lbl.text() != text:
            self.state_lbl.setText(text)
        css = f"color: {color}; font-size: 11px; border: none; background: transparent;"
        if self.state_lbl.styleSheet() != css:
            self.state_lbl.setStyleSheet(css)

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.fetcher.cancel()
        self._release()
        if self._player is not None:
            self._player.setAudioOutput(None)
            self._player.setVideoSink(None)
