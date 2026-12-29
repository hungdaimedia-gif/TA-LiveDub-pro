"""Danh sách câu của một video: tìm câu theo thời gian, lưu / đọc cache bản dịch (port từ Cue.swift, CueStore.swift).

File cache cùng định dạng với bản Mac (JSON: videoId, model, items[start, source, translation, premium]).
"""
import bisect
import itertools
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .guide import reads_like_hv
from .textutil import normalize, time_srt

PENDING, TRANSLATED, PREMIUM, SKIPPED = "pending", "translated", "premium", "skipped"


@dataclass
class Cue:
    id: int
    start: float
    end: float
    source: str
    translation: str | None = None
    state: str = PENDING
    # Chỉnh tay trên timeline
    orig: float | None = None      # giờ bắt đầu gốc (khoá cache) của câu đã dời; None = chưa dời
    fit: bool = False              # đã kéo dài / ngắn: giọng phải đọc vừa đúng khối này
    fixed: bool = False            # lời do người dùng chia / viết: "Dịch lại" không đụng tới
    added: bool = False            # câu tự thêm, không có trong phụ đề gốc
    say: str = ""                  # cách đọc riêng của câu này (chỉ giọng đọc dùng, không hiện trong phụ đề)
    dropped: bool = False          # người dùng bỏ câu này (khác với câu tự bỏ vì là tiếng động)

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    @property
    def is_translated(self) -> bool:
        return self.state in (TRANSLATED, PREMIUM)


class CueStore:
    def __init__(self, video_id: str, title: str, cues: list[Cue]):
        self.video_id = video_id
        self.title = title
        self.title_vi = ""         # tên video tiếng Việt (dòng phụ dưới tên gốc, chỉ để hiện)
        self.title_fixed = False   # người dùng tự sửa: "Dịch lại" không đụng tới
        self.cues = list(cues)
        self.length = 0.0          # giây cuối xa nhất từng thấy: dời câu cuối về trước không làm timeline co lại
        self.resort()

    def resort(self) -> dict[int, int]:
        """Xếp lại theo giờ sau khi thêm / bớt / dời câu. Trả về {số cũ: số mới} để nơi khác đổi theo."""
        known = {id(c): c.id for c in self.cues}
        self.cues.sort(key=lambda c: c.start)
        moved = {}
        for i, c in enumerate(self.cues):
            moved[known[id(c)]] = i
            c.id = i
        # Câu có thể đè nhau nên lưu giờ kết thúc xa nhất tính tới từng câu: dãy tăng dần mới tìm nhị phân được
        self._ends = list(itertools.accumulate((c.end for c in self.cues), max))
        self.length = max(self.length, self._ends[-1] if self._ends else 0.0)
        return moved

    def append_cues(self, new_cues: list[Cue]) -> dict[int, int]:
        """Nối thêm câu mới (cho video dài tách phụ đề theo từng đoạn)."""
        for n, c in enumerate(new_cues):
            c.id = -1 - n
        self.cues.extend(new_cues)
        return {a: b for a, b in self.resort().items() if a >= 0}

    def __len__(self):
        return len(self.cues)

    def __getitem__(self, i) -> Cue:
        return self.cues[i]

    @property
    def translated_count(self) -> int:
        return sum(1 for c in self.cues if c.is_translated or c.state == SKIPPED)

    def index_at_or_after(self, t: float) -> int:
        """Chỉ số câu đầu tiên có end > t (câu đang nói hoặc sắp nói tại t)."""
        return bisect.bisect_right(self._ends, t)

    def cue_at(self, t: float) -> Cue | None:
        i = self.index_at_or_after(t)
        if i < len(self.cues) and self.cues[i].start <= t:
            return self.cues[i]
        return None

    def export_srt(self, only_translated: bool = False) -> str:
        out, n = [], 1
        for c in self.cues:
            if c.state == SKIPPED or (only_translated and not c.translation):
                continue
            out.append(f"{n}\n{time_srt(c.start)} --> {time_srt(c.end)}\n{c.translation or c.source}\n")
            n += 1
        return "\n".join(out)

    # ------------------------------------------------------------------ cache bản dịch
    @staticmethod
    def cache_path(cache_dir: Path, video_id: str, model: str) -> Path:
        safe = lambda s: re.sub(r"[^\w\-]", "_", s)   # noqa: E731
        return cache_dir / "translations" / f"{safe(video_id)}__{safe(model)}.json"

    @staticmethod
    def _key(start: float, source: str) -> str:
        return f"{int(round(start * 10))}|{normalize(source)}"

    def save_cache(self, cache_dir: Path, model: str):
        items = []
        for c in self.cues:
            if not (c.is_translated and c.translation is not None) and not c.dropped:
                continue
            it = {"start": c.start if c.orig is None else c.orig, "source": c.source, "translation": c.translation or "",
                  "premium": c.state == PREMIUM}
            if c.orig is not None or c.added:
                it["at"] = [c.start, c.end]
            if c.say:
                it["say"] = c.say
            it.update({k: True for k in ("fit", "fixed", "added", "dropped") if getattr(c, k)})
            items.append(it)
        if not items:
            return
        path = self.cache_path(cache_dir, self.video_id, model)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"videoId": self.video_id, "model": model, "titleVi": self.title_vi, "titleFixed": self.title_fixed,
                                   "items": items}, ensure_ascii=False), "utf-8")
        tmp.replace(path)
        self.write_srt(cache_dir)

    def write_srt(self, cache_dir: Path):
        """File phụ đề tiếng Việt .srt (cập nhật mỗi lần lưu): cache\\srt\\<tên video> [<mã>].vi.srt"""
        if not any(c.is_translated and c.translation for c in self.cues):
            return
        try:
            safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', self.title or '').strip()[:80]
            name = f"{safe} [{self.video_id}].vi.srt" if safe else f"{self.video_id}.vi.srt"
            srt = cache_dir / "srt" / name
            srt.parent.mkdir(parents=True, exist_ok=True)
            srt.write_text(self.export_srt(only_translated=True), "utf-8")
        except OSError:
            pass

    def load_cache(self, cache_dir: Path, model: str) -> int:
        try:
            data = json.loads(self.cache_path(cache_dir, self.video_id, model).read_text("utf-8"))
        except (OSError, ValueError):
            return 0
        self.title_vi, self.title_fixed = str(data.get("titleVi") or ""), bool(data.get("titleFixed"))
        saved = data.get("items", [])
        m = {self._key(it["start"], it["source"]): it for it in saved if not it.get("added")}
        n = 0
        for c in self.cues:
            it = m.get(self._key(c.start, c.source))
            if it and it.get("dropped"):
                c.translation, c.state, c.dropped = "", SKIPPED, True
                n += 1
            elif it and not reads_like_hv(c.source, it["translation"] or "", sure=True):   # bản cũ dịch hỏng thì dịch lại
                c.translation = it["translation"]
                c.state = PREMIUM if it.get("premium") else TRANSLATED
                c.fit, c.fixed, c.say = bool(it.get("fit")), bool(it.get("fixed")), it.get("say") or ""
                n += 1
            else:
                continue
            if it.get("at"):
                c.orig, (c.start, c.end) = c.start, it["at"]
        if n:       # chỉ thêm lại câu tự viết khi đúng là phụ đề này
            for k, it in enumerate(x for x in saved if x.get("added") and x.get("at")):
                self.cues.append(Cue(-1 - k, *it["at"], it["source"], it["translation"], TRANSLATED,
                                     fit=bool(it.get("fit")), fixed=True, added=True, say=it.get("say") or ""))
        self.resort()
        return n
