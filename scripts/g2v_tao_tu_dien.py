"""Chuyển phát âm tiếng Anh (CMUdict, ký hiệu ARPAbet) thành cách đọc bằng âm tiết tiếng Việt.

Chạy một lần để tạo từ điển en_vi_doc.json cho app (vài chục nghìn từ thông dụng).
"""
import json
import re
import sys
import unicodedata

VOWELS = {"AA", "AE", "AH", "AO", "AW", "AY", "EH", "ER", "EY", "IH", "IY", "OW", "OY", "UH", "UW"}
GLIDE_END = {"AY", "AW", "OY", "EY"}          # vần đã kết bằng i/o/u: không thêm phụ âm cuối được
ONSET = {"B": "b", "CH": "ch", "D": "đ", "DH": "đ", "F": "ph", "G": "g", "HH": "h", "JH": "gi", "K": "c", "L": "l",
         "M": "m", "N": "n", "NG": "ng", "P": "p", "R": "r", "S": "x", "SH": "s", "T": "t", "TH": "th", "V": "v",
         "W": "u", "Y": "d", "Z": "d", "ZH": "gi"}
SCHWA = {"B": "bờ", "CH": "chờ", "D": "đờ", "DH": "đờ", "F": "phờ", "G": "gờ", "HH": "hờ", "JH": "giờ", "K": "cờ",
         "L": "lờ", "M": "mờ", "N": "nờ", "NG": "ngờ", "P": "pờ", "R": "rờ", "S": "xờ", "SH": "sờ", "T": "tờ",
         "TH": "thờ", "V": "vờ", "W": "uờ", "Y": "dờ", "Z": "dờ", "ZH": "giờ"}
CODA = {"P": "p", "B": "p", "T": "t", "D": "t", "K": "c", "G": "c", "M": "m", "N": "n", "NG": "ng",
        "F": "p", "V": "p", "S": "t", "Z": "t", "SH": "t", "CH": "t", "JH": "t", "TH": "t", "DH": "t", "ZH": "t"}
CODA_OK = {"P", "B", "T", "D", "K", "G", "M", "N", "NG", "L"}
STOPS = ("p", "t", "c", "ch")


def nucleus(v: str, stressed: bool, has_coda: bool) -> str:
    return {"AA": "a", "AE": "a", "AH": ("ă" if has_coda else "a") if stressed else "ơ", "AO": "o", "AW": "ao",
            "AY": "ai", "EH": "e", "ER": "ơ", "EY": "ây", "IH": "i", "IY": "i", "OW": "ô", "OY": "oi",
            "UH": "u", "UW": "u"}[v]


def tone(syl_onset: str, rhyme: str, mark: str) -> str:
    if not mark:
        return syl_onset + rhyme
    m = re.match(r"([aăâeêioôơuưy]+)(.*)$", rhyme)
    if not m:
        return syl_onset + rhyme
    vs, coda = m.group(1), m.group(2)
    pos = None
    for i, ch in enumerate(vs):
        if ch in "ăâêôơư":
            pos = i
            if ch == "ơ":
                break
    if pos is None:
        if len(vs) == 1:
            pos = 0
        elif coda or vs in ("oa", "oe", "uy", "uê", "ue"):
            pos = len(vs) - 1
        else:
            pos = 0
    ch = unicodedata.normalize("NFC", unicodedata.normalize("NFD", vs[pos]) + mark)
    return syl_onset + vs[:pos] + ch + vs[pos + 1:] + coda


def front(r: str) -> bool:
    return r[:1] in ("i", "e", "ê", "y")


def convert(phones: list[str]) -> str | None:
    ph = [(re.sub(r"\d", "", p), (p[-1] if p[-1].isdigit() else "")) for p in phones]
    # giọng Anh-Anh: R sau nguyên âm mà không đứng trước nguyên âm thì không đọc (market → ma kớt)
    ph = [x for i, x in enumerate(ph) if not (x[0] == "R" and i > 0 and ph[i - 1][0] in VOWELS
                                              and (i + 1 >= len(ph) or ph[i + 1][0] not in VOWELS))]
    vidx = [i for i, (p, _) in enumerate(ph) if p in VOWELS]
    if not vidx:
        return None
    # chia âm tiết: phụ âm giữa hai nguyên âm → 1 cái làm phụ âm cuối (nếu hợp lệ), còn lại làm đầu âm tiết sau
    syls = []
    start = 0
    for n, vi in enumerate(vidx):
        nxt = vidx[n + 1] if n + 1 < len(vidx) else None
        onset = [p for p, _ in ph[start:vi]]
        if nxt is None:
            coda = [p for p, _ in ph[vi + 1:]]
            start = len(ph)
        else:
            mid = [p for p, _ in ph[vi + 1:nxt]]
            if len(mid) >= 2 and (mid[0] in CODA_OK or mid[0] in CODA):
                coda, rest = [mid[0]], mid[1:]
            elif len(mid) >= 2:
                coda, rest = [], mid
            elif mid == ["NG"]:
                coda, rest = ["NG"], []
            else:
                coda, rest = [], mid
            start = nxt - len(rest)
        syls.append((onset, ph[vi][0], ph[vi][1], coda, n == len(vidx) - 1))
    out = []
    prev_er = False
    for onset, v, stress, coda, last in syls:
        pre = []
        if prev_er and not onset:
            onset = ["R"]
        if len(onset) >= 2 and onset[-1] == "Y" and v in ("UW", "UH"):
            onset = onset[:-1]
            yu = True
        else:
            yu = False
        if len(onset) >= 2 and onset[-2:] == ["T", "R"]:
            pre, on = onset[:-2], "tr"
        elif len(onset) >= 2 and onset[-2:] == ["K", "W"]:
            pre, on = onset[:-2], "qu"
        elif onset:
            pre, on = onset[:-1], onset[-1]
        else:
            on = ""
        for c in pre:
            out.append(SCHWA[c])
        stressed = stress in ("1", "2")
        c0 = next((c for c in coda if c not in ("R",)), None)
        # vần
        if v == "ER" and on == "W":
            rhyme, on = "uơ", ""
        elif on == "W":
            rhyme = {"IH": "uy", "IY": "uy", "EH": "oe", "AE": "oa", "AA": "oa", "AH": "oa", "AY": "oai",
                     "EY": "uây", "OW": "uô", "AO": "uô", "UW": "u", "UH": "u", "OY": "uôi", "AW": "ao"}.get(v, "u" + nucleus(v, stressed, c0 is not None))
            on = ""
        elif on == "Y" and v in ("UW", "UH"):
            rhyme, on = "iu", ""
        elif yu:
            rhyme = "iu"
        else:
            rhyme = nucleus(v, stressed, c0 is not None)
        on_s = ONSET.get(on, on) if on not in ("tr", "qu") else on
        mark = ""
        if c0 == "L":
            if v in ("AH", "ER") and not stressed:
                rhyme, mark = "ô", "\u0300"
            elif v in ("IY", "IH"):
                rhyme = rhyme + "u" if not rhyme.endswith("u") else rhyme
            elif v in ("EH", "AE"):
                rhyme = "eo" if not rhyme.startswith(("u", "o")) else rhyme + "o"
            elif v in ("AA", "AO", "OW", "AH", "ER"):
                rhyme = "uôn" if rhyme.startswith("u") and len(rhyme) > 1 else ("ôn" if v in ("OW", "ER") else "on")
            elif v in ("UW", "UH"):
                rhyme = rhyme if rhyme.endswith("iu") else rhyme + "n"
        elif c0 and v not in GLIDE_END and rhyme not in ("ao", "iu", "eo", "uây", "oai"):
            cd = CODA.get(c0, "")
            if cd == "c" and rhyme in ("i", "ê", "e", "uy"):
                cd = "ch" if rhyme in ("i", "ê", "uy") else "c"
            if cd == "ng" and rhyme in ("i", "ê"):
                cd = "nh"
            rhyme += cd
        if last and not stressed and v in ("AH", "IH") and c0 in ("N", "M") and rhyme in ("ơn", "in", "ơm", "im", "ăn", "ăm"):
            rhyme, mark = ("ân" if c0 == "N" else "âm"), "\u0300"   # -tion / -son / -man → sần, mần (quen tai)
        if not mark:
            if rhyme.endswith(STOPS):
                mark = "\u0301"
            elif last and not stressed and rhyme in ("ơ", "a"):
                rhyme, mark = "ơ", "\u0300"
        # chính tả tiếng Việt: c/g/ng trước i e ê
        if front(rhyme):
            on_s = {"c": "k", "g": "gh", "ng": "ngh"}.get(on_s, on_s)
        if on_s == "gi" and rhyme.startswith("i"):
            if len(rhyme) > 1 and rhyme[1] not in "u":
                rhyme = rhyme[1:]
            else:
                on_s = "g"   # "g" + "i…" → gi, giu
        out.append(tone(on_s, rhyme, mark))
        prev_er = v == "ER" and not coda
    return " ".join(s for s in out if s)


def load_cmu(path):
    d = {}
    for ln in open(path, encoding="utf-8"):
        ln = ln.split("#")[0].strip()
        if not ln:
            continue
        w, *ph = ln.split()
        w = re.sub(r"\(\d+\)$", "", w)
        d.setdefault(w, ph)
    return d


def build(cmu_path="cmudict.dict", out_dir="../talivedub"):
    """Sinh lại en_vi_doc.json (toàn bộ CMUdict) + ten_rieng.json (ten_rieng_src.py), chỉ giữ âm tiết Việt hợp lệ.

    cmudict.dict: https://raw.githubusercontent.com/cmusphinx/cmudict/master/cmudict.dict
    """
    import os
    from vncheck import reading_ok
    from ten_rieng_src import NAMES
    vi = re.compile(r"^(ngh|ng|gh|gi|kh|nh|ph|qu|th|tr|ch|[bcdđghklmnprstvx])?[aeiouy]{1,3}(ng|nh|ch|[cmnpt])?$")
    cmu = load_cmu(cmu_path)
    out, drop = {}, 0
    for w, ph in cmu.items():
        if not re.fullmatch(r"[a-z][a-z']*", w) or len(w) < 2 or vi.match(w):
            continue
        r = convert(ph)
        if not r or reading_ok(r):
            drop += 1
            continue
        out[w] = r
    bad = {k: reading_ok(v) for k, v in NAMES.items() if reading_ok(v)}
    names = {k: v for k, v in NAMES.items() if k not in bad}
    with open(os.path.join(out_dir, "en_vi_doc.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(out_dir, "ten_rieng.json"), "w", encoding="utf-8") as f:
        json.dump(names, f, ensure_ascii=False, indent=0, sort_keys=True)
    print(f"{len(out)} từ CMU (bỏ {drop}), {len(names)} tên riêng; tên riêng sai âm tiết: {bad}")


if __name__ == "__main__":
    # python g2v_tao_tu_dien.py --build            → sinh lại 2 file JSON
    # python g2v_tao_tu_dien.py workflow beta …     → xem thử cách đọc
    if sys.argv[1:2] == ["--build"]:
        build()
    else:
        cmu = load_cmu("cmudict.dict")
        for w in sys.argv[1:]:
            print(w, "→", convert(cmu[w.lower()]) if w.lower() in cmu else "?")
