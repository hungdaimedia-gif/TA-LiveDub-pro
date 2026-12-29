"""Dọn file phụ: thứ app tự tạo ra để làm việc và tạo lại được. Không bao giờ đụng tới video đã xuất / quay / tải,
dự án, bản dịch, model, giọng.

  - Bản xem trước (data\\cache\\preview): cần thì app tự tải lại.
  - Thư mục tạm của lần xuất bị ngắt giữa chừng (data\\cache\\export\\job-*).
  - File quay 0 byte (quay hỏng, không có gì bên trong).
  - Mảnh tải dở trong data\\downloads (*.part, *.ytdl).
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

OLD = 600          # giây: file mới hơn chừng này có thể đang được dùng


def _size(p: Path) -> int:
    try:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size
    except OSError:
        return 0


def _old(p: Path, now: float) -> bool:
    try:
        return now - p.stat().st_mtime > OLD
    except OSError:
        return False


def broken_leftovers(data: Path) -> list[Path]:
    """Rác chắc chắn không ai cần: tự dọn mỗi lần mở app."""
    now, out = time.time(), []
    out += [p for p in (data / "cache" / "export").glob("job-*") if _old(p, now)]
    out += [p for p in (data / "recordings").glob("*.mp4") if p.is_file() and _size(p) == 0 and _old(p, now)]
    for pattern in ("*.part", "*.part-Frag*", "*.ytdl"):
        out += [p for p in (data / "downloads").glob(pattern) if _old(p, now)]
    return out


def previews(data: Path, keep: Path | None = None) -> list[Path]:
    return [p for p in (data / "cache" / "preview").glob("*") if p.is_file() and p != keep]


def total(paths) -> int:
    return sum(_size(p) for p in paths)


def remove(paths) -> int:
    """Xoá, trả về số byte lấy lại được. File đang mở thì bỏ qua."""
    freed = 0
    for p in paths:
        n = _size(p)
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            freed += n
        except OSError:
            pass
    return freed
