"""Ô lệnh của tab Cắt & Xuất: cùng cơ chế với commands.py, chỉ có các lệnh hợp với video đã làm xong."""
from __future__ import annotations

from .commands import Commands, Plan, Refuse, Work, number, seconds
from .cue_track import clock_text
from .edit_render import FRAMES, QUALITY

SYSTEM = """You turn one Vietnamese video-editing command into ONE JSON object. Output the JSON only.
Commands:
{"do":"cut","start":TIME,"end":TIME}  remove a part of the video ("bỏ / cắt đoạn từ A tới B", "cắt bỏ 10 giây đầu" = start "0:00", end "0:10"). For the last part use {"do":"cut","last":SECONDS}
{"do":"cut_silence","min":SECONDS}  remove silent parts, default min 2
{"do":"goto","to":TIME}  jump to a time
{"do":"matte","size":"none"|"mong"|"vua"|"day","where":"both"|"top"|"bottom","percent":NUMBER}  black bars ("viền đen", "che"): none ("bỏ viền", "xoá viền"), "mỏng"/thin = mong, "vừa"/medium = vua, "dày"/thick = day. where = "top" for "phía trên", "bottom" for "phía dưới / đáy". percent only when a number is given; leave out size then
{"do":"frame","kind":"goc"|"cat"|"mo"}  output shape: "goc" = original, "cat" = vertical 9:16 cropped ("video dọc", "khung TikTok"), "mo" = vertical 9:16 with blurred background ("nền mờ")
{"do":"text","text":TEXT,"start":TIME,"end":TIME}  put a caption on the picture ("thêm / chèn chữ X"). Leave out start and end when not mentioned
{"do":"volume","percent":NUMBER}  sound volume ("tắt tiếng" = 0)
{"do":"quality","kind":"nhe"|"vua"|"net"}  export quality: nhẹ / small file = nhe, vừa = vua, nét / đẹp nhất = net
{"do":"ads"}  scan for advertisements ("quét quảng cáo")
{"do":"split"}  split at the playhead ("tách / cắt tại đây")
{"do":"reset"}  remove all cuts, keep the whole video
{"do":"undo"} {"do":"redo"} {"do":"play"} {"do":"pause"} {"do":"open"}  open another video
{"do":"export","quality":"nhe"|"vua"|"net"}  export / render the video ("xuất video", "xuất file nhẹ"). Leave out quality when not mentioned
{"do":"unknown"}  anything else, unclear, or missing information
TIME is written "M:SS" or "H:MM:SS" ("phút 2" = "2:00", "1 phút rưỡi" = "1:30", "giây 45" = "0:45"). SECONDS is a number ("nửa giây" = 0.5).
Examples: "bỏ viền trên" → {"do":"matte","size":"none","where":"top"}
Copy TEXT exactly as written, with its capital letters and accents.
The command may come from speech recognition: all lowercase, numbers in words ("hai phút năm giây" = "2:05"), a word misheard ("thuyền đen" = "viền đen"). Guess the obvious meaning."""

EXAMPLES = (
    "xuất video này",
    "bỏ đoạn từ 1:30 tới 2:05",
    "cắt bỏ 10 giây đầu",
    "bỏ chỗ im lặng dài hơn 3 giây",
    "quét quảng cáo",
    "chuyển sang khung dọc, nền mờ",
    "chỉ che viền phía dưới 15 phần trăm",
    "thêm chữ Phần 1 từ 0:00 tới 0:05",
    "tăng tiếng lên 130 phần trăm",
    "chất lượng nét nhất",
    "tới phút thứ 2",
)


class EditCommands(Commands):
    system, examples = SYSTEM, EXAMPLES

    def __init__(self, window, editor):
        super().__init__(window)
        self.e = editor

    def plan(self, d: dict) -> Plan | Work:
        if d.get("do") not in ("cut", "cut_silence", "goto", "matte", "frame", "text", "volume", "quality", "ads", "split", "reset",
                               "undo", "redo", "play", "pause", "open", "export"):
            raise Refuse("Mình chưa hiểu, hoặc tab này chưa làm được việc đó. Bấm “?” để xem các lệnh có sẵn.")
        return getattr(self, "_do_" + d["do"])(d)

    def ready(self) -> bool:
        return self.e._video_path is not None and self.e._duration > 0

    def target(self):
        return self.e._video_path

    @property
    def playing(self) -> bool:
        return self.e._playing

    def toggle_play(self):
        self.e.toggle_play()

    @property
    def duration(self) -> float:
        return self.e._duration

    def seek(self, t: float):
        self.e.seek(t)

    def _strip(self):
        return self.e.seg_bar.strip

    def _matte(self):
        return self.e.matte

    # ------------------------------------------------------------------ lệnh
    def _do_cut(self, d):
        if d.get("last") is not None:
            d = {"start": max(0.0, self.duration - number(d["last"], 0.0)), "end": self.duration}
        return super()._do_cut(d)

    def _do_cut_silence(self, d):
        from .video_editor_tab import detect_silence_ranges

        least, e = max(0.8, number(d.get("min"), 2.0)), self.e
        src, dur = e._video_path, e._duration
        return Work("đang nghe tìm chỗ im lặng…",
                    lambda _t, _cancel: detect_silence_ranges(e._ffmpeg, src, dur, min_sec=least, jobs=e._jobs),
                    lambda found: self._cut_plan([(a + 0.15, b - 0.15) for a, b in found], f"đoạn im lặng (dài hơn {least:g} giây)"))

    def _do_frame(self, d):
        key = {"goc": "", "cat": "doc", "mo": "doc_mo"}.get(str(d.get("kind")))
        if key is None:
            raise Refuse("Khung nào? Ví dụ: khung dọc nền mờ, khung dọc cắt hai bên, khung gốc.")
        return Plan(FRAMES[key], self._choose(self.e.frame_box, key))

    def _do_text(self, d):
        text = str(d.get("text") or "").strip()
        if not text:
            raise Refuse("Chữ gì? Ví dụ: thêm chữ Phần 1 từ 0:00 tới 0:05.")
        a = seconds(d["start"]) if d.get("start") is not None else self.e._pos
        b = seconds(d["end"]) if d.get("end") is not None else a + 5
        a, b = max(0.0, a), min(self.duration, b)
        if b - a < 0.3:
            raise Refuse("Khoảng thời gian của chữ quá ngắn hoặc nằm ngoài video.")

        def run():
            self.e.tracks.put_text(text, a / max(1.0, self.duration), b / max(1.0, self.duration))
            self.seek(a)
        return Plan(f"Thêm chữ “{text}” từ {clock_text(a)} tới {clock_text(b)}", run)

    def _do_volume(self, d):
        if d.get("percent") is None:
            raise Refuse("Bao nhiêu phần trăm? Ví dụ: tăng tiếng lên 130 phần trăm.")
        p = round(max(0.0, min(200.0, number(d["percent"], 100.0))))
        return Plan(f"Âm lượng video xuất ra: {p}%", lambda: self.e.vol_slider.setValue(p))

    def _do_quality(self, d):
        key = str(d.get("kind"))
        run = self._choose(self.e.quality_box, key)
        return Plan(f"Chất lượng: {QUALITY[key][0]}", run)

    def _do_ads(self, _d):
        return Plan("Quét và tô đỏ đoạn quảng cáo", self.e._scan_ads)

    def _do_split(self, _d):
        return Plan("Tách tại kim phát", self.e.seg_bar.split_at_playhead)

    def _do_reset(self, _d):
        return Plan("Xoá hết mốc cắt, giữ cả video", self._strip().reset)

    def _do_open(self, _d):
        return Plan("Mở video khác", self.e._pick_video)

    def _do_export(self, d):
        if self.e._exporting:
            raise Refuse("Đang xuất rồi.")
        key = d.get("quality") if d.get("quality") in QUALITY else self.e.quality_box.currentData()
        pick = self._choose(self.e.quality_box, key)

        def run():
            pick()
            self.e._start_export()
        return Plan(f"Xuất video, chất lượng {QUALITY[key][0].lower()}", run)
