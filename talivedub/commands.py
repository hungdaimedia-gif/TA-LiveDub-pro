"""Ô lệnh: gõ (hoặc Windows + H để nói) một câu tiếng Việt, model dịch đang dùng đổi nó thành một lệnh, app làm.

Model chỉ hiểu câu lệnh; tính toán và sửa timeline là code thường, nên làm gì cũng chính xác và hoàn tác được.
Trước khi sửa, app luôn hiện lại điều nó hiểu để người dùng duyệt (trừ việc vô hại: tua, phát, hoàn tác).
"""
from __future__ import annotations

import json
import re
import threading
import unicodedata
from dataclasses import dataclass
from typing import Callable

from . import sub_style
from .ad_detect import apply_red_ranges_to_strip
from .cue_track import clock_text
from .cues import SKIPPED
from .scheduler import FIT_SPEED, MAX_SPEED, voice_slot
from .translator import word_budget

SYSTEM = """You turn one Vietnamese video-editing command into ONE JSON object. Output the JSON only.
Commands:
{"do":"replace","find":TEXT,"to":TEXT}  change a word or name in all subtitles ("đổi/sửa/thay A thành B")
{"do":"read_as","word":TEXT,"as":TEXT}  only change how the voice pronounces it ("đọc A là B")
{"do":"shift","from":TIME|"selected"|"all","by":SECONDS}  move subtitles and voice: + later, - earlier. TIME = from that time to the end
{"do":"cut","start":TIME,"end":TIME}  remove a part of the video
{"do":"cut_silence","min":SECONDS}  remove silent parts (no sound), default min 2
{"do":"cut_no_speech","min":SECONDS}  remove parts where nobody speaks, default min 5
{"do":"shorten"}  rewrite lines that are too long to be read in time
{"do":"goto","to":TIME}  jump to a time
{"do":"find","text":TEXT}  jump to where something is said
{"do":"matte","size":"none"|"mong"|"vua"|"day","where":"both"|"top"|"bottom","percent":NUMBER}  black cinema bars ("viền đen"): none, "mỏng"/thin = mong, "vừa"/medium = vua, "dày"/thick = day. where = "top" for "phía trên", "bottom" for "phía dưới / đáy". percent only when a number is given; leave out size then
{"do":"sub","style":"capcut"|"vang"|"khung"|"tat","size":"nho"|"vua"|"lon"}  subtitle look: white, yellow, black box, off; size small, medium, large. Leave out what is not mentioned
{"do":"volume","what":"voice"|"original","percent":NUMBER}
{"do":"split"}  split the selected line in two ("tách / chia câu này")
{"do":"drop"}  remove the selected line ("bỏ / xoá câu này")
{"do":"undo"} {"do":"redo"} {"do":"play"} {"do":"pause"}
{"do":"export"}  export / render the dubbed video ("xuất lồng tiếng video này", "xuất video")
{"do":"button","name":NAME}  press an app button. NAME is one of: "retranslate" (dịch lại), "srt" (xuất file phụ đề), "audio" (xuất file tiếng .m4a), "download" (tải video gốc), "record" (quay màn hình), "stop_record" (dừng quay), "save" (lưu dự án), "open" (mở dự án), "junk" (lọc / bỏ câu phụ đề rác), "ads" (quét quảng cáo), "tidy" (dọn file phụ, dọn rác cho nhẹ máy)
{"do":"unknown"}  anything else, unclear, or missing information
TIME is written "M:SS" or "H:MM:SS" ("phút 2" = "2:00", "1 phút rưỡi" = "1:30", "giây 45" = "0:45"). SECONDS is a number ("nửa giây" = 0.5).
"trễ", "lùi lại", "chậm lại" = later (+). "sớm", "lên trước" = earlier (-).
Examples: "các câu từ phút hai trễ nửa giây" → {"do":"shift","from":"2:00","by":0.5}
"bỏ viền trên" → {"do":"matte","size":"none","where":"top"}
"câu này sớm lên một giây" → {"do":"shift","from":"selected","by":-1}
Copy TEXT exactly as written, with its capital letters and accents.
The command may come from speech recognition: all lowercase, numbers in words ("hai phút năm giây" = "2:05", "không phẩy ba" = 0.3), a word misheard ("thuyền đen" = "viền đen"). Guess the obvious meaning."""

EXAMPLES = (
    "xuất lồng tiếng video này",
    "đổi Thiên Phong thành Nhất Tuyến Thiên",
    "đọc James Bond là dêm bon",
    "rút gọn những câu đọc không kịp",
    "các câu từ phút 2 trễ nửa giây",
    "cho tất cả phụ đề sớm lên 0,3 giây",
    "bỏ đoạn từ 1:30 tới 2:05",
    "bỏ chỗ im lặng dài hơn 3 giây",
    "bỏ những đoạn không có ai nói",
    "tới chỗ nói về Blender",
    "viền đen cỡ vừa, kiểu phim",
    "chỉ che viền phía dưới 15 phần trăm",
    "chữ vàng cỡ lớn",
    "giảm tiếng gốc còn 10 phần trăm",
)


class Refuse(Exception):
    """Không làm được, kèm lý do cho người dùng."""


@dataclass
class Plan:
    text: str                              # điều app hiểu, viết bằng tiếng Việt
    run: Callable[[], None]
    now: bool = False                      # vô hại: làm luôn, khỏi hỏi
    rewrites: list | None = None           # [(câu, lời cũ, lời mới)] để duyệt từng dòng


@dataclass
class Work:
    """Phần nặng chạy ở luồng nền: job(translator, cancel) → kết quả, rồi then(kết quả) → Plan trên luồng giao diện."""
    text: str
    job: Callable
    then: Callable


# ======================================================================= đọc kết quả của model

def parse(raw: str) -> dict:
    m = re.search(r"\{.*?\}", raw or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    return d if isinstance(d, dict) and isinstance(d.get("do"), str) else {"do": "unknown"}


def seconds(v) -> float:
    """Giờ do model viết: số giây, "2:05", "1:02:03", "phút 2", "2 phút 30 giây"… → giây."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = str(v or "").strip().lower().replace(",", ".")
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        return float(s)
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}(\.\d+)?", s):
        out = 0.0
        for part in s.split(":"):
            out = out * 60 + float(part)
        return out
    total, found = 0.0, False
    unit_first = not s[:1].isdigit()           # "phút 1 giây 40" khác "1 phút 40 giây"
    for unit, k in (("giờ|h", 3600), ("phút|min|m", 60), ("giây|s", 1)):
        m = re.search(rf"(?:{unit})\s*(?:thứ\s*)?(\d+(?:\.\d+)?)" if unit_first else rf"(\d+(?:\.\d+)?)\s*(?:{unit})(?![a-zà-ỹ])", s)
        if m:
            total, found = total + float(m.group(1)) * k, True
    if not found:
        raise Refuse(f"Mình chưa hiểu mốc thời gian “{v}”.")
    return total


def number(v, default: float) -> float:
    try:
        return float(str(v).replace(",", ".").replace("%", "")) if v is not None else default
    except ValueError:
        return default


def plain(s: str) -> str:
    """Bỏ dấu, viết thường: tìm "nha may" ra "nhà máy"."""
    s = unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
    return " ".join("".join(ch for ch in s if not unicodedata.combining(ch)).split())


def subtract(ranges, busy, pad: float, least: float) -> list[tuple[float, float]]:
    """ranges trừ đi các khoảng bận, co vào mỗi đầu `pad`, bỏ mẩu ngắn hơn `least`."""
    out = []
    for a, b in ranges:
        cuts = [(a, b)]
        for s, e in busy:
            cuts = [p for x, y in cuts for p in ((x, min(y, s)), (max(x, e), y)) if p[1] > p[0]]
        out += [(x + pad, y - pad) for x, y in cuts if y - x - 2 * pad >= least]
    return out


# ======================================================================= lệnh → việc cần làm

class Commands:
    system, examples = SYSTEM, EXAMPLES
    need_video = "Mở một video rồi ra lệnh nhé."

    def __init__(self, window):
        self.w = window
        self.c = window.c

    # Bốn thứ dưới đây tab Cắt & Xuất thay bằng của riêng nó (edit_commands.py)
    def ready(self) -> bool:
        return bool(self.c.cues)

    def target(self):
        """Thứ đang được chỉnh: đổi giữa chừng thì lệnh đang chạy bị bỏ."""
        return self.c.store

    @property
    def playing(self) -> bool:
        return self.c.clock.playing

    def toggle_play(self):
        self.c.toggle_play()

    @property
    def duration(self) -> float:
        return self.c.duration

    def seek(self, t: float):
        self.c.seek(t)

    def plan(self, d: dict) -> Plan | Work:
        if d.get("do") in self._BUTTONS:                # model hay viết tắt {"do":"record"} thay cho {"do":"button","name":"record"}
            d = {"do": "button", "name": d["do"]}
        fn = getattr(self, "_do_" + re.sub(r"\W", "", str(d.get("do"))), None)
        if fn is None:
            raise Refuse("Mình chưa hiểu, hoặc app chưa làm được việc này. Bấm “?” để xem các lệnh có sẵn.")
        return fn(d)

    # ------------------------------------------------------------------ tiện ích
    def _live(self):
        return [q for q in self.c.cues if q.state != SKIPPED]

    def _strip(self):
        return self.w.seg_bar.strip

    def _busy(self) -> list[tuple[float, float]]:
        """Các khoảng đang có lời (kể cả giọng Việt đọc lố ra sau câu)."""
        return [(q.start, max(q.end, self.c.voice_end(q.id) or 0.0)) for q in self._live()]

    def _cut_plan(self, ranges, what: str) -> Plan:
        if not ranges:
            raise Refuse(f"Không tìm thấy {what} nào.")
        lost = sum(b - a for a, b in ranges)
        first = ", ".join(f"{clock_text(a)}–{clock_text(b)}" for a, b in ranges[:3]) + ("…" if len(ranges) > 3 else "")
        return Plan(f"Tô đỏ (bỏ) {len(ranges)} {what}, tổng {clock_text(lost)}: {first}",
                    lambda: apply_red_ranges_to_strip(self._strip(), ranges, self.duration))

    # ------------------------------------------------------------------ lời và cách đọc
    def _do_replace(self, d):
        find, to = str(d.get("find") or "").strip(), str(d.get("to") or "").strip()
        if not find or not to:
            raise Refuse("Cần cả từ cũ và từ mới, ví dụ: đổi Thiên Phong thành Nhất Tuyến Thiên.")
        if to == to.lower() and any(find.lower() in (q.translation or "").lower() and find.title() in (q.translation or "")
                                    for q in self._live()):
            to = to.title()                   # lệnh nói toàn chữ thường: thay một tên riêng thì viết hoa như tên cũ
        rx = re.compile(rf"(?<!\w){re.escape(find)}(?!\w)", re.I)
        changes = [(q, rx.sub(lambda _m: to, q.translation)) for q in self._live() if q.translation and rx.search(q.translation)]
        changes = [(q, t) for q, t in changes if t != q.translation]
        if not changes:
            raise Refuse(f"Không câu nào có “{find}”.")

        def run():
            self._strip()._push_history()
            self.c.rewrite_cues(changes)
        return Plan(f"Đổi “{find}” thành “{to}” trong {len(changes)} câu", run)

    def _do_read_as(self, d):
        word, say = str(d.get("word") or "").strip(), str(d.get("as") or "").strip()
        if not word or not say:
            raise Refuse("Cần cả từ và cách đọc, ví dụ: đọc James Bond là dêm bon.")
        n = sum(plain(word) in plain(q.translation or "") for q in self._live())
        return Plan(f"Giọng đọc “{word}” là “{say}” ở mọi video ({n} câu trong video này). Phụ đề không đổi",
                    lambda: self.c.set_reading(word, say))

    def _do_shorten(self, _d):
        """Câu mà giọng phải đọc nhanh hơn mức cho phép mới kịp → nhờ model viết gọn."""
        cues, jobs = self.c.cues, []
        for i, q in enumerate(cues):
            if q.state == SKIPPED or not q.is_translated or not q.translation:
                continue
            nxt = next((x.start for x in cues[i + 1:] if x.state != SKIPPED), float("inf"))
            slot, top = voice_slot(q, nxt)
            clip = self.c.valid_clip(i)
            words = len(q.translation.split())
            need = clip.duration if clip is not None else words / 3.6
            if need / (slot + 0.3) > (top if top == FIT_SPEED else MAX_SPEED) + 0.02:
                jobs.append((q, q.translation, max(2, min(words - 1, word_budget(slot)))))
        if not jobs:
            raise Refuse("Không có câu nào quá dài, giọng đều đọc kịp.")

        def job(translator, cancel):
            out = []
            for q, old, most in jobs:
                if cancel.is_set():
                    break
                raw = translator.complete(
                    "Shorten one Vietnamese subtitle line so it can be read aloud in time. Keep the meaning, names and numbers. "
                    "Natural spoken Vietnamese. Reply with the shortened line only.",
                    f"At most {most} words:\n{old}", 120, 20, cancel)
                new = next((x.strip().strip("\"“”*") for x in (raw or "").splitlines() if x.strip()), "")
                if new and len(new.split()) < len(old.split()) and len(new) < len(old):
                    out.append((q, old, new))
            return out

        def then(rows):
            if not rows:
                raise Refuse("Model không rút gọn được câu nào.")

            def run():
                self._strip()._push_history()
                self.c.rewrite_cues([(q, new) for q, old, new in rows if q.translation == old])
            return Plan(f"Rút gọn {len(rows)} câu đọc không kịp", run, rewrites=rows)
        return Work(f"đang viết gọn {len(jobs)} câu…", job, then)

    # ------------------------------------------------------------------ thời gian
    def _do_shift(self, d):
        by = number(d.get("by"), 0.0)
        if not by:
            raise Refuse("Dời bao nhiêu giây? Ví dụ: các câu từ phút 2 trễ nửa giây.")
        where = d.get("from")
        if where == "selected":
            q = self.w.track_panel.cue_strip.current()
            if q is None:
                raise Refuse("Chưa chọn câu nào. Bấm vào một câu trên timeline trước.")
            cues, label = [q], f"câu #{q.id + 1}"
        elif where is None:
            raise Refuse("Dời những câu nào? Ví dụ: tất cả, câu này, hoặc các câu từ phút 2.")
        elif where == "all":
            cues, label = list(self.c.cues), f"cả {len(self._live())} câu"
        else:
            t = seconds(where)
            cues = [q for q in self.c.cues if q.start >= t - 0.05]
            label = f"{sum(q.state != SKIPPED for q in cues)} câu từ {clock_text(t)}"
        if not cues:
            raise Refuse("Không có câu nào ở khoảng đó.")
        if by < 0:
            by = max(by, -cues[0].start)       # câu đầu không lùi quá đầu video, các câu giữ nguyên khoảng cách
            if not by:
                raise Refuse("Câu đầu đã ở ngay đầu video, không dời sớm hơn được.")

        def run():
            self._strip()._push_history()
            self.c.retime_cues([(q, q.start + by, q.end + by) for q in cues])
        return Plan(f"Dời {label} {'trễ' if by > 0 else 'sớm'} {abs(by):g} giây".replace(".", ","), run)

    def _do_cut(self, d):
        a, b = seconds(d.get("start")), seconds(d.get("end"))
        b = min(b, self.duration)
        if b - a < 0.5:
            raise Refuse("Đoạn cần bỏ phải dài hơn nửa giây và nằm trong video.")
        return self._cut_plan([(a, b)], "đoạn")

    def _do_cut_no_speech(self, d):
        least = max(1.0, number(d.get("min"), 5.0))
        gaps = subtract([(0.0, self.c.duration)], self._busy(), 0.3, max(0.5, least - 0.6))
        return self._cut_plan(gaps, f"đoạn không ai nói (dài hơn {least:g} giây)")

    def _do_cut_silence(self, d):
        from .video_editor_tab import _find_bin, detect_silence_ranges

        least = max(0.8, number(d.get("min"), 2.0))
        src = self.w.preview.cached_file(self.c.chrome_video_id or "")
        if src is None:
            raise Refuse("Chưa có bản xem trước để nghe chỗ im lặng. Chờ khung bên trái tải xong, hoặc dùng: bỏ những đoạn không có ai nói.")
        dur, busy = self.c.duration, self._busy()
        return Work("đang nghe tìm chỗ im lặng…",
                    lambda _t, _cancel: detect_silence_ranges(_find_bin("ffmpeg"), src, dur, min_sec=least),
                    lambda found: self._cut_plan(subtract(found, busy, 0.15, 0.5), f"đoạn im lặng (dài hơn {least:g} giây)"))

    def _do_goto(self, d):
        t = min(seconds(d.get("to")), self.duration)
        return Plan(f"Tới {clock_text(t)}", lambda: self.seek(t), now=True)

    def _do_find(self, d):
        want = plain(str(d.get("text") or ""))
        if not want:
            raise Refuse("Tìm gì nhỉ? Ví dụ: tới chỗ nói về Blender.")
        hits = [q for q in self._live() if want in plain(f"{q.translation or ''} {q.source or ''}")]
        if not hits:
            raise Refuse(f"Không câu nào có “{d.get('text')}”.")
        t = self.c.clock.time()
        q = next((x for x in hits if x.start > t + 0.3), hits[0])

        def run():
            self.w.track_panel.cue_strip.pick(q)
            self.c.seek(q.start)
        return Plan(f"Tới câu #{q.id + 1} lúc {clock_text(q.start)} ({hits.index(q) + 1}/{len(hits)}). Ra lệnh lại để tới chỗ kế tiếp", run, now=True)

    # ------------------------------------------------------------------ hình thức
    _SAME = {"medium": "vua", "thin": "mong", "thick": "day", "small": "nho", "large": "lon", "big": "lon", "white": "capcut",
             "yellow": "vang", "black box": "khung", "off": "tat"}      # model đôi khi trả từ tiếng Anh

    @classmethod
    def _key(cls, v):
        return cls._SAME.get(str(v).lower(), v) if v else v

    @staticmethod
    def _choose(box, key) -> Callable[[], None]:
        i = box.findData(key)
        if i < 0:
            raise Refuse("Mình chưa hiểu cỡ hoặc kiểu bạn muốn.")
        return lambda: box.setCurrentIndex(i)

    def _matte(self):
        return self.w.matte

    def _do_matte(self, d):
        size, where, p = self._key(d.get("size")), d.get("where") or "both", d.get("percent")
        if where not in ("both", "top", "bottom"):
            raise Refuse("Viền phía nào? Ví dụ: chỉ che viền phía dưới 15 phần trăm.")
        if p is None and where == "both":
            key = {"none": "", None: "vua"}.get(size, size)
            run = self._choose(self._matte().box, key)
            return Plan(f"Viền đen: {sub_style.MATTES[key][0]}" if key else "Bỏ viền đen", run)
        if p is not None:
            part = max(0.0, min(sub_style.MATTE_MAX, number(p, 0.0) / 100))
        elif size == "none":
            part = 0.0
        else:
            part = {"mong": 0.06, None: 0.12, "vua": 0.12, "day": 0.18}.get(size)
            if part is None:
                raise Refuse("Mình chưa hiểu cỡ viền bạn muốn.")
        top, bottom = self._matte().parts()
        if size == "none" and p is None:                       # "bỏ viền trên": bên kia giữ nguyên
            top, bottom = (0.0, bottom) if where == "top" else (top, 0.0)
        else:
            top, bottom = {"both": (part, part), "top": (part, 0.0), "bottom": (0.0, part)}[where]
        text = "Bỏ viền đen" if not top and not bottom else f"Viền đen: trên {top * 100:.0f}%, dưới {bottom * 100:.0f}%"
        matte = sub_style.custom_matte(top, bottom)
        return Plan(text, lambda: self._matte().set(matte))

    def _do_sub(self, d):
        d = {k: self._key(d.get(k)) for k in ("style", "size")}
        steps, text = [], []
        if d.get("style"):
            steps.append(self._choose(self.w.sub_style_box, d["style"]))
            text.append(sub_style.STYLES[d["style"]][0].lower() if d["style"] in sub_style.STYLES else "loại bật / tắt được")
        if d.get("size"):
            steps.append(self._choose(self.w.sub_size_box, d["size"]))
            text.append(f"cỡ {sub_style.SIZES[d['size']][0].lower()}")
        if not steps:
            raise Refuse("Đổi phụ đề thế nào? Ví dụ: chữ vàng cỡ lớn.")
        return Plan("Phụ đề: " + ", ".join(text), lambda: [s() for s in steps])

    def _do_volume(self, d):
        if d.get("percent") is None or d.get("what") not in ("voice", "original"):
            raise Refuse("Âm lượng của gì, bao nhiêu phần trăm? Ví dụ: giảm tiếng gốc còn 10 phần trăm.")
        voice = d["what"] == "voice"
        p = max(0.0, min(200.0 if voice else 100.0, number(d["percent"], 100.0)))

        def run():
            (self.w.vol if voice else self.w.duck).set_value(p / 100)
            self.w._set("volume" if voice else "duck_volume", p / 100)
        return Plan(f"{'Giọng đọc' if voice else 'Tiếng gốc khi đang đọc'}: {p:g}%", run)

    # ------------------------------------------------------------------ lệnh nhanh
    def _do_split(self, _d):
        return Plan("Tách tại kim phát", self.w.seg_bar.split_at_playhead)

    def _do_drop(self, _d):
        q = self.w.track_panel.cue_strip.current()
        if q is None:
            raise Refuse("Chưa chọn câu nào. Bấm vào một câu trên timeline trước.")
        return Plan(f"Bỏ câu #{q.id + 1}: {(q.translation or q.source)[:60]}", self.w.seg_bar.delete_selected)

    def _do_undo(self, _d):
        return Plan("Hoàn tác", self._strip().undo, now=True)

    def _do_redo(self, _d):
        return Plan("Làm lại", self._strip().redo, now=True)

    def _do_play(self, _d):
        return Plan("Phát", lambda: self.playing or self.toggle_play(), now=True)

    def _do_pause(self, _d):
        return Plan("Tạm dừng", lambda: self.playing and self.toggle_play(), now=True)

    _BUTTONS = {
        "retranslate": ("Dịch lại cả video từ đầu", "retranslate_btn"), "srt": ("Xuất phụ đề .srt", "export_srt_btn"),
        "audio": ("Xuất file tiếng .m4a", "export_m4a_btn"), "download": ("Tải video gốc", "download_btn"),
        "record": ("Quay màn hình (hoặc tạm dừng / quay tiếp)", "screen_rec_btn"), "stop_record": ("Dừng quay và lưu file", "screen_stop_btn"),
        "save": ("Lưu dự án", "save_proj_btn"), "open": ("Mở dự án", "open_proj_btn"),
        "junk": ("Bỏ qua các câu rác", "clean_junk_btn"), "ads": ("Quét và tô đỏ đoạn quảng cáo", "scan_ad_btn"),
        "tidy": ("Dọn file phụ", "tidy_btn")}

    def _do_button(self, d):
        """Bấm hộ một nút có sẵn trên app."""
        text, attr = self._BUTTONS.get(str(d.get("name")), (None, None))
        if attr is None:
            raise Refuse("Mình chưa rõ bạn muốn bấm nút nào. Bấm “?” để xem các lệnh có sẵn.")
        button = getattr(self.w, attr)
        if not button.isEnabled():
            raise Refuse(f"{text}: lúc này nút đang tắt nên chưa làm được.")
        return Plan(text, button.click)

    def _do_export(self, _d):
        busy = getattr(self.w, "_dub_exporter", None)
        if busy is not None and busy.is_running:
            raise Refuse("Đang xuất rồi.")
        return Plan("Xuất video lồng tiếng", self.w._toggle_dub_export)


class Runner:
    """Chạy một lệnh: hỏi model ở luồng nền, đưa Plan / lỗi về luồng giao diện."""

    def __init__(self, window, on_busy, on_plan, on_error, commands: Commands | None = None):
        self.w, self.c = window, window.c
        self.commands = commands or Commands(window)
        self.on_busy, self.on_plan, self.on_error = on_busy, on_plan, on_error
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def ask(self, text: str):
        self.cancel()
        cancel = self._cancel = threading.Event()
        target = self.commands.target()

        def back(fn, *args):
            def call():
                if cancel.is_set():
                    return
                if self.commands.target() is not target:
                    self.on_error("Video đã đổi, ra lệnh lại nhé.")
                    return
                try:
                    fn(*args)
                except Refuse as e:
                    self.on_error(str(e))
            self.c.post(call)

        def worker():
            try:
                translator = self.c._make_translator(cancel)
                d = parse(translator.complete(self.commands.system, text, 150, 40, cancel))
                back(planned, d, translator)
            except Exception as e:   # noqa: BLE001
                back(self.on_error, f"Bộ AI chưa trả lời được: {e}")

        def planned(d, translator):
            p = self.commands.plan(d)
            if isinstance(p, Plan):
                self.on_plan(p)
                return
            self.on_busy(p.text)

            def heavy():
                try:
                    back(lambda r: self.on_plan(p.then(r)), p.job(translator, cancel))
                except Exception as e:   # noqa: BLE001
                    back(self.on_error, f"Không làm được: {e}")
            threading.Thread(target=heavy, daemon=True).start()
        self.on_busy("đang hiểu lệnh…")
        threading.Thread(target=worker, daemon=True).start()
