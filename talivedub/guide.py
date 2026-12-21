"""Hướng dẫn thêm cho model dịch: bảng thuật ngữ / tên nhân vật của bạn, âm Hán-Việt cho câu tiếng Trung,
luật dịch tên người Trung Quốc.

- data\\thuat_ngu.txt — mỗi dòng `nguồn = bản dịch`. Ví dụ:
      秦琼 = Tần Quỳnh
      Qin Qiong = Tần Quỳnh
      workflow = quy trình
      checkpoint = checkpoint (giữ nguyên)
  Chỉ những dòng có xuất hiện trong lô câu đang dịch mới được đưa vào lời hướng dẫn (lời hướng dẫn luôn ngắn).
- han_viet.json — âm Hán-Việt từng chữ Hán (Unihan + bảng chuẩn cho họ / tên / từ cổ trang).
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

_CJK = re.compile(r"[\u3400-\u9fff]")


def _load_hv():
    try:
        d = json.loads(Path(__file__).with_name("han_viet.json").read_text("utf-8"))
        return d.get("chars", {}), d.get("words", {})
    except (OSError, ValueError):
        return {}, {}


_HV_CHARS, _HV_WORDS = _load_hv()


def han_viet(text: str) -> str:
    """Âm Hán-Việt của câu chữ Hán (ghép cụm 2–4 chữ trước, rồi từng chữ); chữ không phải Hán giữ nguyên."""
    out, i = [], 0
    while i < len(text):
        for n in (4, 3, 2):
            w = text[i:i + n]
            if len(w) == n and w in _HV_WORDS:
                out.append(_HV_WORDS[w])
                i += n
                break
        else:
            ch = text[i]
            if _CJK.match(ch):
                out.append(_HV_CHARS.get(ch, ch))
            elif ch.strip() and ch not in "，。！？、；：,.!?;:「」『』（）()…—\"'":
                out.append(ch)
            i += 1
    return " ".join(x for x in out if x).strip()


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


class Glossary:
    def __init__(self):
        self.path: Path | None = None
        self.items: list[tuple[str, str, re.Pattern | None]] = []
        self._mtime = 0.0
        self.lock = threading.Lock()

    def setup(self, data_dir: Path):
        self.path = Path(data_dir) / "thuat_ngu.txt"
        if not self.path.exists():
            try:
                self.path.write_text(
                    "# Bảng thuật ngữ / tên nhân vật cho model dịch HDS-Play. Mỗi dòng:  nguồn = bản dịch\n"
                    "# Chữ Hán, pinyin hay tiếng Anh đều được. Dòng nào có trong câu đang dịch thì model phải dùng đúng.\n"
                    "秦琼 = Tần Quỳnh\nQin Qiong = Tần Quỳnh\n李莫愁 = Lý Mạc Sầu\n杨过 = Dương Quá\n小龙女 = Tiểu Long Nữ\n"
                    "workflow = quy trình\nprompt = câu lệnh (prompt)\ncheckpoint = checkpoint\n", "utf-8")
            except OSError:
                pass
        self._load()

    def _load(self):
        p = self.path
        if not p:
            return
        try:
            mt = p.stat().st_mtime
        except OSError:
            return
        if mt == self._mtime:
            return
        self._mtime = mt
        items = []
        for ln in p.read_text("utf-8", errors="replace").splitlines():
            if "=" not in ln or ln.lstrip().startswith("#"):
                continue
            a, b = ln.split("=", 1)
            a, b = a.strip(), b.strip()
            if not a or not b:
                continue
            rx = None if has_cjk(a) else re.compile(r"(?<![A-Za-z0-9])" + re.escape(a) + r"(?![A-Za-z0-9])", re.I)
            items.append((a, b, rx))
        with self.lock:
            self.items = items

    def match(self, texts) -> list[tuple[str, str]]:
        """Các dòng thuật ngữ xuất hiện trong những câu này (tối đa 30)."""
        self._load()
        joined = "\n".join(t for t in texts if t)
        out = []
        with self.lock:
            for a, b, rx in self.items:
                if (rx.search(joined) if rx else a in joined):
                    out.append((a, b))
                    if len(out) >= 30:
                        break
        return out


GLOSSARY = Glossary()

CHINESE_NAME_RULES = (
    " Chinese names: write every Chinese person, place, sect, martial-art and title name in Sino-Vietnamese (Hán-Việt) "
    "with capitalised syllables, never in pinyin and never translated by meaning: 秦琼→Tần Quỳnh, 李莫愁→Lý Mạc Sầu, "
    "杨过→Dương Quá, 张伟→Trương Vĩ, 少林→Thiếu Lâm, 洛阳→Lạc Dương, 诸葛亮→Gia Cát Lượng. Names that arrive in pinyin "
    "(Qin Qiong, Li Mochou, Zhang Wei, Zhuge Liang) must also be converted to Hán-Việt. Each Chinese line comes with a "
    "〔HV: …〕 hint giving the Hán-Việt reading of every character: use it to spell names correctly (pick the syllables of "
    "the name), but translate the rest of the line by meaning. Western names written in Chinese characters (林登·约翰逊, "
    "肯尼迪) are foreign people: use their usual Western spelling (Lyndon Johnson, Kennedy), not Hán-Việt. "
    "For wuxia / historical / palace drama use classical address terms (ta, ngươi, huynh, đệ, tỷ, muội, cô nương, công tử, "
    "sư phụ, bệ hạ, thần); for modern talk use natural modern Vietnamese."
)

PINYIN_RULE = (
    " If a Chinese person's or place's name appears in pinyin or English spelling (e.g. Xi Jinping, Liu Bei, Chengdu), "
    "write it in Hán-Việt (Tập Cận Bình, Lưu Bị, Thành Đô)."
)
