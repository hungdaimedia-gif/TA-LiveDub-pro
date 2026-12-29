"""Tự động phát hiện đoạn nghi dính quảng cáo / tài trợ từ phụ đề (0 đồng, local)."""
from __future__ import annotations

import re

AD_KEYWORDS = re.compile(
    r"(?:"
    r"sponsored by|today'?s sponsor|this video is brought to you by|brought to you by|"
    r"thank(?:s)? to our sponsor|shout ?out to|"
    r"link in (?:the )?(?:description|bio|pinned comment)|check out the link|"
    r"use (?:my |the )?(?:promo |discount |coupon )?code|promo code|coupon code|"
    r"exclusive discount|special offer|limited[- ]time offer|free trial|get \d+% off|"
    r"save over \$|no spam calls|monitors? insurance rates|licensed insurance agents|"
    r"why keep wondering if you'?re paying too much|"
    r"nordvpn|surfshark|expressvpn|squarespace|brilliant\.org|skillshare|audible|"
    r"betterhelp|magic spoon|athletic greens|ag1|raycon|honey|jerry|"
    r"được tài trợ bởi|nhà tài trợ|mã giảm giá|link (?:ở|trong) phần mô tả|"
    r"dùng thử miễn phí|ưu đãi độc quyền|quảng cáo"
    r")",
    re.IGNORECASE,
)


def detect_ad_ranges(
    cues: list,
    duration: float,
    merge_gap: float = 10.0,
    pad_sec: float = 0.8,
    min_dur: float = 3.0,
) -> list[tuple[float, float]]:
    """Quét danh sách Cue và trả về các đoạn (start_sec, end_sec) nghi quảng cáo."""
    if not cues or duration <= 0:
        return []
    hits: list[tuple[float, float]] = []
    for q in cues:
        txt = f"{getattr(q, 'source', '') or ''} {getattr(q, 'translation', '') or ''}"
        if AD_KEYWORDS.search(txt):
            s = max(0.0, float(q.start) - pad_sec)
            e = min(duration, float(q.end) + pad_sec)
            hits.append((s, e))
    if not hits:
        return []
    # Gộp các câu quảng cáo gần nhau thành 1 khối duy nhất
    hits.sort()
    merged: list[list[float]] = [[hits[0][0], hits[0][1]]]
    for s, e in hits[1:]:
        if s <= merged[-1][1] + merge_gap:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged if (e - s) >= min_dur]


def apply_red_ranges_to_strip(strip, ranges_sec: list[tuple[float, float]], duration: float) -> int:
    """Cắt và tô Đỏ (keep=False) các đoạn (start_sec, end_sec) trên SegmentBar strip (giữ undo)."""
    if not ranges_sec or duration <= 0:
        return 0
    strip._push_history()
    cuts = {0.0, 1.0}
    for s, e, _keep in strip.segments:
        cuts.add(round(s, 6))
        cuts.add(round(e, 6))
    norm_ranges: list[tuple[float, float]] = []
    for s, e in ranges_sec:
        rs = max(0.0, min(1.0, s / duration))
        re_ = max(0.0, min(1.0, e / duration))
        if (re_ - rs) * duration >= 0.5:
            norm_ranges.append((rs, re_))
            cuts.add(round(rs, 6))
            cuts.add(round(re_, 6))
    pts = sorted(cuts)
    new_segs: list[list] = []
    for a, b in zip(pts, pts[1:]):
        if b - a < 1e-6:
            continue
        mid = (a + b) / 2.0
        # Giữ nguyên trạng thái Đỏ cũ nếu đã có
        old_keep = True
        for os_, oe_, ok in strip.segments:
            if os_ <= mid <= oe_:
                old_keep = ok
                break
        is_ad = any(rs <= mid <= re_ for rs, re_ in norm_ranges)
        keep = False if is_ad else old_keep
        # Gộp các đoạn liền kề cùng màu cho sạch
        if new_segs and new_segs[-1][2] == keep:
            new_segs[-1][1] = b
        else:
            new_segs.append([a, b, keep])
    strip.segments = new_segs
    strip.selected_idx = None
    strip._changed()
    return len(norm_ranges)

