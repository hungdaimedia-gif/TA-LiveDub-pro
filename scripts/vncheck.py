"""Kiểm tra âm tiết tiếng Việt hợp lệ (cho cách đọc trong từ điển phát âm)."""
import re
import unicodedata

TONES = "\u0300\u0301\u0303\u0309\u0323"
_SYL = re.compile(
    r"^(ngh|ng|gh|gi|kh|nh|ph|qu|th|tr|ch|[bcdđghklmnprstvx])?"
    r"(uyê|uya|oai|oay|oeo|uây|uôi|ươi|ươu|yêu|iêu|iêu|uyu|ai|ao|au|ay|âu|ây|eo|êu|ia|iê|iu|oa|oă|oe|oi|ôi|ơi|ua|uâ|uê|ui|uô|uơ|uy|ưa|ưi|ươ|ưu|yê|"
    r"[aăâeêioôơuưy])"
    r"(ng|nh|ch|[cmnpt])?$")
# vần kết bằng bán nguyên âm (i/y/o/u) thì không có phụ âm cuối
_GLIDE_END = re.compile(r"(ai|ao|au|ay|âu|ây|eo|êu|iu|oi|ôi|ơi|ui|ưi|ưu|oai|oay|uôi|ươi|ươu|iêu|yêu|uây|oeo|uyu)$")


def strip_tone(s: str) -> str:
    d = unicodedata.normalize("NFD", s)
    d = "".join(ch for ch in d if ch not in TONES)
    return unicodedata.normalize("NFC", d)


def syllable_ok(syl: str) -> bool:
    s = strip_tone(syl.lower())
    m = _SYL.match(s)
    if not m:
        return False
    onset, rhyme, coda = m.group(1) or "", m.group(2), m.group(3) or ""
    if coda and _GLIDE_END.search(rhyme):
        return False
    if onset == "gi" and rhyme.startswith("i") and len(rhyme) > 1 and rhyme != "iê":
        return False
    # chính tả: k/gh/ngh trước i e ê y; c/g/ng trước nguyên âm khác
    first = rhyme[0]
    if onset in ("c", "g", "ng") and first in "ieêy" and not (onset == "g" and rhyme.startswith("i")):
        return onset == "g" and False
    if onset in ("k", "gh", "ngh") and first not in "ieêy":
        return False
    # dấu sắc / nặng là dấu hợp lệ duy nhất với vần kết p t c ch
    if coda in ("p", "t", "c", "ch"):
        tones = [ch for ch in unicodedata.normalize("NFD", syl) if ch in TONES]
        if tones and tones[0] not in ("\u0301", "\u0323"):
            return False
    return True


def reading_ok(text: str) -> list[str]:
    """Trả danh sách âm tiết sai (rỗng = hợp lệ)."""
    return [w for w in text.split() if not syllable_ok(w)]
