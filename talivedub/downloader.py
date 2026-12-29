"""Tải video đang lồng tiếng về máy (yt-dlp chạy ngay trong app) + kèm phụ đề tiếng Việt.

yt-dlp (Unlicense), yt-dlp-ejs và QuickJS (giải mã chữ ký YouTube) nằm ở  <HDS-Play>\\tools\\YtDlp.
Ý tưởng lấy từ Ghost-Downloader-3: chạy yt-dlp bằng API trong tiến trình, QuickJS làm JS runtime,
ưu tiên H.264 + AAC (mở được trên mọi máy / TV), báo lỗi dễ hiểu (bot check, 403...).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from .settings import portable_home

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
MAX_HEIGHT = 1080

ERROR_HINTS = (
    ("rednote.com/login", "RedNote đòi đăng nhập. Phát video trong Chrome vài giây rồi bấm Lồng tiếng lại."),
    ("xiaohongshu.com/login", "RedNote đòi đăng nhập. Phát video trong Chrome vài giây rồi bấm Lồng tiếng lại."),
    ("confirm you're not a bot", "YouTube đòi xác minh không phải robot. Thử lại sau ít phút."),
    ("sign in to confirm your age", "Video giới hạn độ tuổi, cần đăng nhập YouTube nên không tải được."),
    ("private video", "Video riêng tư, không tải được."),
    ("http error 403", "YouTube từ chối tải (403). Thử lại, hoặc cập nhật yt-dlp."),
    ("requested format is not available", "Không có định dạng phù hợp để tải."),
    ("no supported javascript runtime", "Thiếu QuickJS (tools\\YtDlp\\qjs.exe) để giải mã YouTube."),
    ("n challenge solving failed", "Không giải mã được YouTube. Cần cập nhật yt-dlp."),
)


class DownloadError(Exception):
    pass


def _roots() -> list[Path]:
    out = []
    if (h := portable_home()) is not None:
        out.append(h / "tools")
    here = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    out += [here / "tools", here.parent / "tools"]
    return out


def ytdlp_dir() -> Path | None:
    for r in _roots():
        if (r / "YtDlp" / "yt_dlp" / "__init__.py").is_file():
            return r / "YtDlp"
    return None


def find_ffmpeg() -> str | None:
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    for r in _roots():
        for p in (r / exe, r / "ffmpeg" / exe, r / "ffmpeg" / "bin" / exe):
            if p.is_file():
                return str(p)
    return shutil.which("ffmpeg")


def _friendly(msg: str) -> str:
    low = msg.lower()
    for needle, hint in ERROR_HINTS:
        if needle in low:
            return hint
    return msg.replace("ERROR: ", "").strip()[:200]


class _Log:
    def __init__(self):
        self.errors: list[str] = []

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        self.errors.append(str(msg))


def download(url: str, out_dir: Path, progress: Callable[[str], None],
             cancel: threading.Event | None = None, headers: dict | None = None) -> Path:
    """headers: tải thẳng một link file video (RedNote) kèm header trang gửi, không phải link trang.

    Tải video về out_dir. Trả về đường dẫn file video. Ném DownloadError (thông báo tiếng Việt)."""
    yd = ytdlp_dir()
    if yd is None:
        raise DownloadError("Chưa có yt-dlp (thư mục tools\\YtDlp).")
    if str(yd) not in sys.path:
        sys.path.insert(0, str(yd))
    import yt_dlp  # noqa: PLC0415

    ffmpeg = find_ffmpeg()
    out_dir.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if cancel is not None and cancel.is_set():
            raise DownloadError("Đã huỷ tải.")
        if d.get("status") == "downloading":
            done = d.get("downloaded_bytes") or 0
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            part = "âm thanh" if (d.get("info_dict") or {}).get("vcodec") in (None, "none") else "hình"
            pct = f"{done * 100 / total:.0f}%" if total else f"{done / 1e6:.1f} MB"
            spd = d.get("speed") or 0
            eta = d.get("eta")
            extra = (f" · {spd / 1e6:.1f} MB/s" if spd else "") + (f" · còn {int(eta) // 60}:{int(eta) % 60:02d}" if eta else "")
            progress(f"Đang tải video ({part}): {pct}{extra}")
        elif d.get("status") == "finished":
            progress("Đã tải xong phần " + ("âm thanh" if (d.get("info_dict") or {}).get("vcodec") in (None, "none") else "hình") + "…")

    if ffmpeg:   # hình + tiếng riêng → ghép; ưu tiên H.264/AAC cho dễ mở
        fmt = (f"bv*[vcodec^=avc1][height<={MAX_HEIGHT}]+ba[ext=m4a]/"
               f"bv*[height<={MAX_HEIGHT}]+ba/b[height<={MAX_HEIGHT}]/b")
    else:        # không có ffmpeg: chỉ tải được file có sẵn cả hình lẫn tiếng (thường 360p)
        fmt = "b[vcodec!=none][acodec!=none]/b"
    if headers is not None:
        fmt = "b/w"
    log = _Log()
    opts = {
        "format": fmt,
        "outtmpl": str(out_dir / "%(title).80B [%(id)s].%(ext)s"),
        "windowsfilenames": True,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": log,
        "progress_hooks": [hook],
        "concurrent_fragment_downloads": 4,
        "retries": 5,
        "fragment_retries": 5,
        "remote_components": {"ejs:github"},
        "overwrites": False,
    }
    qjs = yd / ("qjs.exe" if sys.platform == "win32" else "qjs")
    if qjs.is_file():
        opts["js_runtimes"] = {"quickjs": {"path": str(qjs)}}
    if headers:
        opts["http_headers"] = headers
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg
        opts["merge_output_format"] = "mp4"

    progress("Đang lấy thông tin video…")
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            reqs = info.get("requested_downloads") or []
            path = Path(reqs[0]["filepath"]) if reqs and reqs[0].get("filepath") else Path(ydl.prepare_filename(info))
    except DownloadError:
        raise
    except Exception as e:   # noqa: BLE001
        raise DownloadError(_friendly(log.errors[-1] if log.errors else str(e))) from e
    if not path.exists():
        raise DownloadError("Tải xong nhưng không thấy file video.")

    return path


def attach_srt(path: Path, srt_text: str, progress: Callable[[str], None]) -> None:
    """Ghi <video>.vi.srt cạnh video (VLC / HDSplay tự nhận) và gắn luôn làm phụ đề trong file nếu có ffmpeg."""
    srt = path.with_suffix(".vi.srt")
    srt.write_text(srt_text, "utf-8")
    ffmpeg = find_ffmpeg()
    if not ffmpeg or path.suffix.lower() not in (".mp4", ".m4v", ".mov", ".mkv"):
        return
    progress("Đang gắn phụ đề tiếng Việt vào video…")
    tmp = path.with_name(path.stem + ".hds-tmp" + path.suffix)
    codec = "srt" if path.suffix.lower() == ".mkv" else "mov_text"
    cmd = [ffmpeg, "-y", "-v", "error", "-i", str(path), "-i", str(srt), "-map", "0:v?", "-map", "0:a?", "-map", "1",
           "-c", "copy", "-c:s", codec, "-metadata:s:s:0", "language=vie",
           "-metadata:s:s:0", "title=Tiếng Việt (HDS-Play)", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW, timeout=900)
        if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            os.replace(tmp, path)
        elif tmp.exists():
            tmp.unlink()
    except (OSError, subprocess.SubprocessError):
        pass


def reveal(path: Path) -> None:
    """Mở thư mục và chọn sẵn file vừa tải."""
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path.parent)])
    except OSError:
        pass
