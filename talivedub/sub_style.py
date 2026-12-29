"""Chuẩn hiện phụ đề kiểu CapCut, dùng chung cho video xuất ra (.ass qua libass), khung quay màn hình và khung xem trước.

Quy chuẩn:
  - Chữ Be Vietnam Pro đậm, cỡ tính theo khung hình nên video ngang, dọc, 360p hay 1080p trông như nhau.
  - Khung ngang là chuẩn, khung dọc theo đúng như vậy: một dòng, nằm sát đáy, che hình ít nhất có thể.
  - Câu dài tách thành nhiều cụm hiện nối tiếp theo giọng đọc, ưu tiên tách ở dấu câu. Bỏ dấu chấm / phẩy ở cuối cụm.
Vị trí từng dòng do file này tính rồi áp cho cả hai cách vẽ, nên xem trước thế nào thì xuất ra như thế.
"""
from __future__ import annotations

import re
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetricsF, QPainter, QPainterPath, QPen

from .resources import path as resource_path

FAMILY = "Be Vietnam Pro"
FONT_FILE = "BeVietnamPro-Bold.ttf"
SOFT = "tat"             # không vẽ vào hình: gắn dạng phụ đề bật / tắt được
STYLES = {               # khoá: (tên, màu chữ, viền đen?, khung nền?)
    "capcut": ("Trắng viền đen", "#ffffff", True, False),
    "vang": ("Vàng viền đen", "#ffe14d", True, False),
    "khung": ("Khung đen", "#ffffff", False, True),
}
SIZES = {"nho": ("Nhỏ", 0.85), "vua": ("Vừa", 1.0), "lon": ("Lớn", 1.2)}

# Viền đen trên dưới kiểu điện ảnh: (tên, tỉ lệ khung còn lại với video ngang, phần chiều cao mỗi bên với video dọc / vuông)
MATTES = {"mong": ("Mỏng 2:1", 2.0, 0.06), "vua": ("Vừa 2.39:1", 2.39, 0.10), "day": ("Dày 2.76:1", 2.76, 0.14)}

MAX_LINES = 1            # đổi thành 2 thì mỗi cụm được xuống dòng
BOTTOM = 0.965           # mép dưới của chữ, theo chiều cao khung
LINE_H = 1.26            # khoảng cách dòng, theo cỡ chữ
OUTLINE = 0.085          # độ dày viền mỗi phía
SHADOW = 0.045
BOX_PAD = (0.45, 0.16)   # lề khung nền: ngang, dọc
BOX_ALPHA = 0.72
# Chiều cao dòng của font theo bảng OS/2 (ascent 1261 + descent 265, em 1000): libass tính "Fontsize" theo số này
ASS_ASCENT, ASS_DESCENT = 1.261, 0.265


def ensure_font():
    """Nạp font đi kèm cho Qt (gọi trên luồng giao diện, gọi nhiều lần không sao)."""
    if FAMILY not in QFontDatabase.families():
        QFontDatabase.addApplicationFont(str(resource_path("fonts", FONT_FILE)))


def _font(px: float) -> QFont:
    f = QFont(FAMILY)
    f.setBold(True)
    f.setPixelSize(max(6, round(px)))
    f.setHintingPreference(QFont.PreferNoHinting)
    return f


@lru_cache(maxsize=20000)
def _em(text: str) -> float:
    """Bề rộng chữ tính theo cỡ chữ (em)."""
    return QFontMetricsF(_font(100)).horizontalAdvance(text) / 100


def font_px(w: float, h: float, scale: float = 1.0) -> float:
    return (0.054 * w if h > w * 1.1 else 0.052 * min(h, w * 9 / 16 * 1.15)) * scale


def _limit_em(w: float, h: float, scale: float) -> float:
    """Bề rộng tối đa một dòng (em)."""
    return (0.9 if h > w * 1.1 else 0.7) * w / font_px(w, h, scale)


# ======================================================================= tách cụm, ngắt dòng

def _clean(text: str) -> str:
    return re.sub(r"[\s.,;:…]+$", "", text) or text


def _best_lines(words: list[str], widths: list[float], limit: float) -> tuple[list[str], float] | None:
    """Ngắt thành tối đa MAX_LINES dòng cân nhau nhất. None nếu không vừa."""
    space = _em(" ")
    total = sum(widths) + space * (len(widths) - 1)
    if total <= limit or len(words) == 1:
        return [" ".join(words)], 0.0
    if MAX_LINES < 2:
        return None
    best, left = None, 0.0
    for k in range(1, len(words)):
        left += widths[k - 1] + (space if k > 1 else 0)
        right = total - left - space
        wide = max(left, right)
        if wide > limit:
            continue
        cost = abs(left - right) / limit - (0.25 if words[k - 1][-1] in ",;:.!?…" else 0)
        if best is None or cost < best[0]:
            best = (cost, k)
    if best is None:
        return None
    k = best[1]
    return [" ".join(words[:k]), " ".join(words[k:])], max(0.0, best[0])


@lru_cache(maxsize=4000)
def _split(text: str, limit: float) -> tuple[tuple[str, ...], ...]:
    words = text.split()
    if not words:
        return ()
    widths = [_em(w) for w in words]
    n = len(words)
    cost, back = [0.0] + [float("inf")] * n, [0] * (n + 1)
    for i in range(n):
        for j in range(i + 1, n + 1):
            fit = _best_lines(words[i:j], widths[i:j], limit)
            if fit is None:
                break
            c = cost[i] + 1.0 + fit[1] * 0.4
            if j < n:                              # tách giữa câu thì xấu, tách ở dấu câu thì đẹp
                c += 0.0 if words[j - 1][-1] in ".!?…" else 0.25 if words[j - 1][-1] in ",;:" else 0.9
            if j - i < 3 and n > 3:
                c += 1.2                           # cụm lèo tèo 1–2 chữ
            c += 1.3 * sum(w[-1] in ".!?…" for w in words[i:j - 1])      # hai câu dính vào một cụm
            if c < cost[j]:
                cost[j], back[j] = c, i
    out, j = [], n
    while j > 0:
        i = back[j]
        lines = _best_lines(words[i:j], widths[i:j], limit)[0]
        out.append((*lines[:-1], _clean(lines[-1])))
        j = i
    return tuple(reversed(out))


def split_text(text: str, w: float, h: float, scale: float = 1.0) -> tuple[tuple[str, ...], ...]:
    """Các cụm hiện nối tiếp, mỗi cụm một dòng."""
    return _split(" ".join((text or "").split()), round(_limit_em(w, h, scale), 2))


def _weights(chunks) -> list[int]:
    return [max(4, sum(len(x) for x in c)) for c in chunks]


def chunk_at(text: str, progress: float, w: float, h: float, scale: float = 1.0) -> tuple[str, ...]:
    """Cụm đang hiện khi câu đã đọc được `progress` (0–1)."""
    chunks = split_text(text, w, h, scale)
    if not chunks:
        return ()
    ws = _weights(chunks)
    at, total = 0, sum(ws)
    for c, k in zip(chunks, ws):
        at += k
        if progress * total < at:
            return c
    return chunks[-1]


def timed_chunks(items: list[tuple[float, float, str]], w: int, h: int, scale: float = 1.0) -> list[tuple[float, float, tuple[str, ...]]]:
    """[(bắt đầu, hết đọc, lời)] → [(bắt đầu, kết thúc, các dòng)]. Chữ ở lại thêm chút sau khi đọc xong, không đè câu sau."""
    out = []
    items = sorted(items)
    for n, (start, end, text) in enumerate(items):
        nxt = items[n + 1][0] if n + 1 < len(items) else end + 10
        end = min(nxt, end if nxt - end < 0 else nxt if nxt - end < 0.45 else end + 0.25)
        chunks = split_text(text, w, h, scale)
        if end - start < 0.05 or not chunks:
            continue
        ws = _weights(chunks)
        t, total = start, sum(ws)
        for c, k in zip(chunks, ws):
            t2 = t + (end - start) * k / total
            out.append((t, t2, c))
            t = t2
    return out


# ======================================================================= bố cục chung + hai cách vẽ

MATTE_MAX = 0.40         # mỗi viền tối đa 40 % chiều cao


def custom_matte(top: float, bottom: float) -> str:
    """Viền trên / dưới tự chỉnh (phần chiều cao, 0–0,4) → chuỗi lưu trong cài đặt. Cả hai bằng 0 = không viền."""
    t, b = (round(max(0.0, min(MATTE_MAX, v)) * 100, 1) for v in (top, bottom))
    return f"t:{t:g}:{b:g}" if t or b else ""


def matte_bars(w: float, h: float, matte: str) -> tuple[int, int]:
    """Chiều cao (viền trên, viền dưới), số chẵn cho khớp điểm màu của video."""
    if w <= 0 or h <= 0 or not matte:
        return 0, 0
    if matte.startswith("t:"):
        try:
            parts = [max(0.0, min(MATTE_MAX, float(x) / 100)) * h for x in matte.split(":")[1:3]]
        except ValueError:
            return 0, 0
    elif matte in MATTES:
        _name, ratio, part = MATTES[matte]
        parts = [(h - w / ratio) / 2 if w > h * 1.1 else h * part] * 2     # video vốn đã rất rộng thì có thể bằng 0
    else:
        return 0, 0
    top, bottom = (max(0, round(x / 2) * 2) for x in (parts + [0.0, 0.0])[:2])
    return top, bottom


def matte_filter(w: int, h: int, matte: str) -> str:
    """Bộ lọc ffmpeg vẽ viền đen; không cần thì rỗng."""
    top, bottom = matte_bars(w, h, matte)
    return ",".join(f"drawbox=x=0:y={y}:w=iw:h={n}:color=black:t=fill" for y, n in (("0", top), (f"ih-{bottom}", bottom)) if n)


def paint_matte(p: QPainter, w: float, h: float, matte: str):
    top, bottom = matte_bars(w, h, matte)
    if top:
        p.fillRect(QRectF(0, 0, w, top), Qt.black)
    if bottom:
        p.fillRect(QRectF(0, h - bottom, w, bottom), Qt.black)


def _layout(lines, w: float, h: float, scale: float, matte: str = ""):
    """(cỡ chữ, [(chữ, tâm x, tâm y)], khung nền). Có viền đen: chữ vừa thì nằm giữa viền, không thì nằm ngay trên viền."""
    px = font_px(w, h, scale)
    step = px * LINE_H
    bottom = h * BOTTOM
    if bar := matte_bars(w, h, matte)[1]:
        need = step * len(lines)
        bottom = h - (bar - need) / 2 if bar >= need * 1.1 else h - bar - px * 0.35
    rows = [(t, w / 2, bottom - step * (len(lines) - i - 0.5)) for i, t in enumerate(lines)]
    tw = max(_em(t) for t in lines) * px
    box = QRectF(w / 2 - tw / 2 - px * BOX_PAD[0], bottom - step * len(lines) - px * BOX_PAD[1],
                 tw + px * BOX_PAD[0] * 2, step * len(lines) + px * BOX_PAD[1] * 2)
    return px, rows, box


def bounds(lines, w: float, h: float, scale: float = 1.0, matte: str = "") -> QRectF:
    """Vùng chữ chiếm (kể cả viền, bóng) để đặt cửa sổ nổi vừa khít."""
    px, _rows, box = _layout(lines, w, h, scale, matte)
    return box.adjusted(-px * 0.2, -px * 0.2, px * 0.2, px * 0.2)


def paint(p: QPainter, lines, w: float, h: float, style: str = "capcut", scale: float = 1.0, matte: str = ""):
    """Vẽ phụ đề vào khung w × h, gốc toạ độ ở góc trên trái khung."""
    if not lines:
        return
    _name, color, outline, boxed = STYLES.get(style) or STYLES["capcut"]
    px, rows, box = _layout(lines, w, h, scale, matte)
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    if boxed:
        p.setBrush(QColor(0, 0, 0, round(255 * BOX_ALPHA)))
        p.drawRoundedRect(box, px * 0.24, px * 0.24)
    shape = QPainterPath()
    font = _font(100)
    for text, cx, cy in rows:       # vẽ ở cỡ 100 rồi thu lại: cỡ nhỏ không bị làm tròn
        one = QPainterPath()
        one.addText(QPointF(-_em(text) * 50, 0), font, text)
        t = p.transform().__class__()
        t.translate(cx, cy + px * (ASS_ASCENT - ASS_DESCENT) / 2)
        t.scale(px / 100, px / 100)
        shape.addPath(t.map(one))
    if outline:
        pen = QPen(QColor(0, 0, 0, 150), px * OUTLINE * 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setBrush(QColor(0, 0, 0, 150))
        p.setPen(pen)
        p.drawPath(shape.translated(px * SHADOW, px * SHADOW))
        p.setBrush(Qt.black)
        pen.setColor(QColor(Qt.black))
        p.setPen(pen)
        p.drawPath(shape)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    p.drawPath(shape)
    p.restore()


def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_color(rgb: str) -> str:
    return f"&H00{rgb[5:7]}{rgb[3:5]}{rgb[1:3]}".upper()


def _rounded(box: QRectF, r: float) -> str:
    """Hình chữ nhật bo góc bằng lệnh vẽ của ASS, gốc ở góc trên trái."""
    w, h, k = box.width(), box.height(), r * 0.45
    return (f"m {r:.1f} 0 l {w - r:.1f} 0 b {w - k:.1f} 0 {w:.1f} {k:.1f} {w:.1f} {r:.1f} l {w:.1f} {h - r:.1f} "
            f"b {w:.1f} {h - k:.1f} {w - k:.1f} {h:.1f} {w - r:.1f} {h:.1f} l {r:.1f} {h:.1f} "
            f"b {k:.1f} {h:.1f} 0 {h - k:.1f} 0 {h - r:.1f} l 0 {r:.1f} b 0 {k:.1f} {k:.1f} 0 {r:.1f} 0")


def build_ass(events, w: int, h: int, style: str = "capcut", scale: float = 1.0, matte: str = "") -> str:
    """events: [(bắt đầu, kết thúc, các dòng)] → nội dung file .ass cho khung w × h."""
    _name, color, outline, boxed = STYLES.get(style) or STYLES["capcut"]
    px = font_px(w, h, scale)
    size = px * (ASS_ASCENT + ASS_DESCENT)
    edge, shade = (px * OUTLINE, px * SHADOW) if outline else (0, 0)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: None

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Chu,{FAMILY},{size:.2f},{_ass_color(color)},&H00FFFFFF,&H00000000,&H69000000,-1,0,0,0,100,100,0,0,1,{edge:.2f},{shade:.2f},5,0,0,0,1
Style: Nen,{FAMILY},{size:.2f},&H{round(255 * (1 - BOX_ALPHA)):02X}000000,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    out = [head]
    for start, end, lines in events:
        span = f"{_ass_time(start)},{_ass_time(end)}"
        if span.split(",")[0] == span.split(",")[1]:
            continue
        _px, rows, box = _layout(lines, w, h, scale, matte)
        if boxed:
            out.append(f"Dialogue: 0,{span},Nen,,0,0,0,,{{\\pos({box.x():.1f},{box.y():.1f})\\p1}}{_rounded(box, px * 0.24)}\n")
        for text, cx, cy in rows:
            safe = text.replace("\\", "/").replace("{", "(").replace("}", ")")
            out.append(f"Dialogue: 1,{span},Chu,,0,0,0,,{{\\pos({cx:.1f},{cy:.1f})}}{safe}\n")
    return "".join(out)
