"""Khung hình, chữ và ảnh của tab Cắt & Xuất: một cách tính vị trí dùng cho cả xem trước (QPainter) lẫn xuất file (ffmpeg)."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QImageReader, QPainter, QPainterPath, QPen

from . import sub_style

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FRAMES = {"": "Khung: Gốc", "doc": "Khung: Dọc 9:16 (cắt hai bên)", "doc_mo": "Khung: Dọc 9:16 (nền mờ)"}
# khoá: (tên, mức nén QuickSync, mức nén x264, cạnh ngắn tối đa)
QUALITY = {"nhe": ("Nhẹ (720p)", 27, 26, 720), "vua": ("Vừa", 23, 22, 0), "net": ("Nét", 18, 18, 0)}
SCALE = (0.3, 3.5)           # phóng to / nhỏ một khối
DIM = 0.35                   # nền mờ được tô tối chừng này
COLORS = {"Trắng": "#ffffff", "Vàng": "#ffe14d", "Đỏ": "#ff4d4d", "Xanh": "#4dd0ff"}


# ======================================================================= khung hình

def even(x: float) -> int:
    return max(2, round(x / 2) * 2)


def out_size(w: int, h: int, frame: str, quality: str = "vua") -> tuple[int, int]:
    """Cỡ video xuất ra (số chẵn: h264 không nhận số lẻ)."""
    short = QUALITY[quality][3]
    if frame:
        s = short or 1080
        return s, even(s * 16 / 9)
    k = min(1.0, short / min(w, h)) if short else 1.0
    return (even(w * k), even(h * k)) if k < 1 else (w // 2 * 2, h // 2 * 2)


def frame_filter(w: int, h: int, frame: str, pan: float, out: tuple[int, int]) -> str:
    """Bộ lọc ffmpeg đưa hình (w, h) về khung `out`; không cần thì rỗng."""
    ow, oh = out
    if not frame:
        if (w, h) == out:
            return ""
        return f"crop={ow}:{oh}:0:0" if (w - ow, h - oh) in ((0, 1), (1, 0), (1, 1)) else f"scale={ow}:{oh},setsar=1"
    fill = f"scale={ow}:{oh}:force_original_aspect_ratio=increase"
    if frame == "doc":
        return f"{fill},crop={ow}:{oh}:(iw-ow)*{pan:.4f}:(ih-oh)/2,setsar=1"
    return (f"split[nen][hinh];[nen]{fill},crop={ow}:{oh},scale={BLUR_W}:-2,scale={ow}:{oh}:flags=bicubic,"
            f"format=yuv420p,lutyuv=y=16+(val-16)*{1 - DIM}:u=128+(val-128)*{1 - DIM}:v=128+(val-128)*{1 - DIM}[mo];[hinh]scale={ow}:{oh}:force_original_aspect_ratio=decrease[vua];"
            "[mo][vua]overlay=(W-w)/2:(H-h)/2,setsar=1")


BLUR_W = 36


def paint_picture(p: QPainter, img: QImage, w: float, h: float, frame: str, pan: float):
    """Vẽ hình video vào khung (0, 0, w, h), giống hệt frame_filter."""
    iw, ih = img.width(), img.height()
    if not iw or not ih:
        return
    if not frame:
        p.drawImage(QRectF(0, 0, w, h), img)
        return
    k = max(w / iw, h / ih)                       # phủ kín khung
    sw, sh = w / k, h / k
    if frame == "doc":
        p.drawImage(QRectF(0, 0, w, h), img, QRectF((iw - sw) * pan, (ih - sh) / 2, sw, sh))
        return
    small = img.copy(int((iw - sw) / 2), int((ih - sh) / 2), int(sw), int(sh)).scaled(
        BLUR_W, even(BLUR_W * h / w), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    p.drawImage(QRectF(0, 0, w, h), small)
    p.fillRect(QRectF(0, 0, w, h), QColor(0, 0, 0, round(255 * DIM)))
    k = min(w / iw, h / ih)
    p.drawImage(QRectF((w - iw * k) / 2, (h - ih * k) / 2, iw * k, ih * k), img)


# ======================================================================= khối chữ / ảnh

def _scale(clip: dict) -> float:
    return max(SCALE[0], min(SCALE[1], float(clip.get("scale") or 1.0)))


def _place(clip: dict, bw: float, bh: float, w: float, h: float, rx: float, ry: float) -> QRectF:
    return QRectF(float(clip.get("rx", rx)) * (w - bw), float(clip.get("ry", ry)) * (h - bh), bw, bh)


def _text_lines(text: str, px: float, limit: float) -> list[str]:
    out = []
    for para in text.splitlines() or [" "]:
        line = ""
        for word in para.split() or [" "]:
            wider = f"{line} {word}".strip()
            if line and sub_style._em(wider) * px > limit:
                out.append(line)
                line = word
            else:
                line = wider
        out.append(line)
    return out


def text_layout(clip: dict, w: float, h: float) -> tuple[QRectF, list[str], float]:
    """(ô chữ, các dòng, cỡ chữ). Chữ dài quá khung thì tự xuống dòng."""
    px = 0.07 * min(w, h) * _scale(clip)
    lines = _text_lines(str(clip.get("text") or ""), px, 0.92 * w)
    widest = max(sub_style._em(x) for x in lines) * px
    if widest > 0.98 * w:                        # một từ dài hơn cả khung: thu nhỏ
        px *= 0.98 * w / widest
        widest = 0.98 * w
    pad = 0.18 * px
    return _place(clip, widest + 2 * pad, len(lines) * px * sub_style.LINE_H + 2 * pad, w, h, 0.5, 0.14), lines, px


def image_rect(clip: dict, iw: int, ih: int, w: float, h: float) -> QRectF:
    bw = 0.35 * min(w, h) * _scale(clip)
    return _place(clip, bw, bw * ih / max(1, iw), w, h, 0.06, 0.08)


def paint_text(p: QPainter, clip: dict, box: QRectF, lines: list[str], px: float):
    font = sub_style._font(px)
    asc = QFontMetricsF(font).ascent()
    step, pad = px * sub_style.LINE_H, 0.18 * px
    path = QPainterPath()
    for i, line in enumerate(lines):
        path.addText(QPointF(box.center().x() - sub_style._em(line) * px / 2, box.top() + pad + i * step + asc * 0.97), font, line)
    shadow = path.translated(0.03 * px, 0.05 * px)
    p.fillPath(shadow, QColor(0, 0, 0, 130))
    p.strokePath(path, QPen(QColor("#000000"), 0.17 * px, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.fillPath(path, QColor(clip.get("color") or "#ffffff"))


@dataclass
class Layer:
    """Một ảnh để ffmpeg đặt lên video, giờ tính theo video đã cắt."""
    path: str
    x: int
    y: int
    w: int
    h: int
    start: float
    end: float
    animated: bool


def cut_time(t: float, keep: list[tuple[float, float]]) -> float:
    """Giờ trong video gốc → giờ trong video đã bỏ các đoạn Đỏ."""
    return sum(max(0.0, min(t, b) - a) for a, b in keep)


def render_layers(overlays: list[dict], texts: list[dict], size: tuple[int, int], duration: float,
                  keep: list[tuple[float, float]], folder: Path) -> tuple[list[Layer], int]:
    """Vẽ chữ ra PNG, đo ảnh / GIF. Trả về (các lớp từ dưới lên, số ảnh không mở được)."""
    w, h = size
    out, missing = [], 0
    for kind, clip in [("ảnh", c) for c in overlays] + [("chữ", c) for c in texts]:
        a, b = (cut_time(float(clip[k]) * duration, keep) for k in ("start", "end"))
        if b - a < 0.04:
            continue                              # nằm trọn trong đoạn đã bỏ
        if kind == "chữ":
            box, lines, px = text_layout(clip, w, h)
            img = QImage(int(box.width()) + 2, int(box.height()) + 2, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            paint_text(p, clip, QRectF(0, 0, box.width(), box.height()), lines, px)
            p.end()
            path = folder / f"chu{len(out)}.png"
            img.save(str(path))
            out.append(Layer(str(path), round(box.x()), round(box.y()), img.width(), img.height(), a, b, False))
            continue
        path = str(clip.get("path") or "")
        reader = QImageReader(path)
        first = reader.read()
        if first.isNull():
            missing += 1
            continue
        box = image_rect(clip, first.width(), first.height(), w, h)
        gif = path.lower().endswith(".gif")
        if not gif:                               # đưa mọi ảnh về PNG: khỏi lo định dạng lạ, ảnh webp động lấy hình đầu
            path = str(folder / f"anh{len(out)}.png")
            first.scaled(even(box.width()), even(box.height()), Qt.IgnoreAspectRatio, Qt.SmoothTransformation).save(path)
        out.append(Layer(path, round(box.x()), round(box.y()), even(box.width()), even(box.height()), a, b, gif))
    return out, missing


def video_size(ffmpeg: str, src: Path) -> tuple[int, int]:
    """Cỡ khung hình lúc hiện ra (đã tính cờ xoay của video điện thoại): lấy theo khung giải mã."""
    r = subprocess.run([ffmpeg, "-v", "error", "-i", str(src), "-map", "0:v:0", "-frames:v", "1", "-f", "image2pipe", "-c:v", "ppm", "-"],
                       capture_output=True, timeout=60, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        w, h = r.stdout[:40].split()[1:3]
        return int(w), int(h)
    except ValueError:
        raise RuntimeError("Không đọc được cỡ khung hình của video.") from None
