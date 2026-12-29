"""Nối mọi thứ: danh sách câu → dịch theo lô → tổng hợp giọng trước → phát theo đồng hồ video (port từ DubController.swift).

Bản 3.0 "Máy này | Máy ngoài": chọn Máy ngoài thì dịch (RemoteTranslator) và tạo giọng (RemoteSynth) chạy trên
TA-LiveSub Server ở máy khác trong mạng nhà (remote_dub.py). Máy này chỉ nhận phụ đề, phát giọng, hạ tiếng video.
Chế độ Máy này phải chạy y như 1.4.7.

Luồng: mọi trạng thái sửa trên luồng giao diện. Dịch chạy trên luồng nền (2 luồng song song), tổng hợp giọng trên
luồng của bộ giọng; kết quả được đưa về luồng giao diện qua `self.post(fn)`.
"""
import json
import queue
import re
import threading
import time
import zlib

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from . import remote, remote_lm
from .audio import ClipPlayer
from .bridge import BridgeServer
from .cues import PENDING, SKIPPED, TRANSLATED, Cue, CueStore
from .models import LANGUAGES, LOCAL_MODELS, VERSION, is_cjk, language_from_code
from .scheduler import DubClock, DubScheduler
from .servers import LLAMA, is_installed
from .settings import Settings, cache_dir
from .textutil import (Fragment, WordFilter, is_line_level, is_sound_tag, merge_manual, merge_sentences,
                       parse_captions, split_lines, split_long_cues)
from .translator import (needs_vi_title, translate_title, AnthropicTranslator, BATCH_SIZE, CONTEXT_SIZE, BatchTranslator, Cancelled,
                         OpenAICompatibleTranslator, TranslatorError)
from .remote_dub import RemoteLink, RemoteSynth, RemoteTranslator
from .url_extract import (_segs_to_srt as _segs_srt, extract_srt_from_url, preload_whisper, sensevoice_dir,
                          stream_srt_from_url)
from .voices import NeuralSynth, WindowsSynth, spoken_text
from . import downloader
from .pronounce import PRON
from .guide import GLOSSARY

_LOG_FILE: queue.SimpleQueue = queue.SimpleQueue()
_LOG_SCREEN: queue.Queue = queue.Queue(maxsize=500)


def _write_log_file():
    while True:
        line = _LOG_FILE.get()
        try:
            with open(cache_dir() / "livedub.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def _write_log_screen():
    while True:
        line = _LOG_SCREEN.get()
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass


for _fn in (_write_log_file, _write_log_screen):
    threading.Thread(target=_fn, daemon=True).start()


def debug_log(msg: str):
    """Không bao giờ chặn nơi gọi: cửa sổ lệnh đang bôi chọn chữ thì Windows giữ print() lại, trước đây kéo theo
    cả giao diện đứng hình. File và màn hình có luồng riêng nên màn hình kẹt thì file log vẫn được ghi."""
    line = f"{time.time():.3f} {msg}"
    _LOG_FILE.put(line)
    try:
        _LOG_SCREEN.put_nowait(line)
    except queue.Full:
        pass


class _Same:
    """Tập câu so bằng chính đối tượng (Cue so sánh theo nội dung nên không dùng `in list` được)."""

    def __init__(self, items):
        self.ids = {id(x) for x in items}

    def __contains__(self, x):
        return id(x) in self.ids


class Controller(QObject):
    cues_changed = Signal()
    status_changed = Signal(str)
    changed = Signal()          # trạng thái khác đổi (nguồn, giọng, cài đặt…)
    link_changed = Signal()     # kết nối máy ngoài đổi trạng thái / thông tin server mới
    _call = Signal(object)

    TRANSLATE_WORKERS = 2       # llama-server có nhiều khe: 2 lô cùng lúc nhanh gần gấp đôi
    HOLD_LOOKAHEAD = 15.0       # chờ giọng: câu nói đầu tiên xa hơn chừng này giây thì cứ cho video chạy
    TRANSLATE_AHEAD = 90.0      # model trên máy: chỉ dịch trước chừng này giây video (đỡ nóng máy, nhường giọng đọc)
    PREFETCH_COUNT = 5          # số câu kế tiếp luôn có sẵn giọng
    START_BUFFER = 4            # số câu đầu cần sẵn giọng trước khi cho video phát

    def __init__(self, settings: Settings):
        super().__init__()
        # Nối vào method (không dùng lambda): Qt mới biết chuyển lời gọi từ luồng nền về luồng giao diện.
        self._call.connect(self._run_posted, Qt.QueuedConnection)
        self.s = settings
        try:
            PRON.setup(settings.data, cache_dir())   # cách đọc từ tiếng Anh: data\\phat_am.txt + từ tự học
            GLOSSARY.setup(settings.data)            # thuật ngữ / tên nhân vật cho model dịch: data\\thuat_ngu.txt
        except Exception:   # noqa: BLE001
            pass
        self.clock = DubClock()
        self.player = ClipPlayer(post=self.post)
        self.scheduler = DubScheduler(self.clock, self.player, log=debug_log)
        self.bridge = BridgeServer(settings)
        self.lock = threading.RLock()

        self.source = "manual"          # manual (SRT dán tay) | chrome (extension)
        self.chrome_video_id: str | None = None
        self.video_language: str | None = None
        self.title = ""
        self.store: CueStore | None = None
        self.clips: dict[int, tuple[str, object]] = {}
        self.synth_busy: dict[int, float] = {}   # câu đang chờ giọng → lúc gửi (máy ngoài: nhiều câu cùng lúc)
        self.synth_failures: dict[int, int] = {}
        self.generation = 0
        self._spoken: dict[tuple, str] = {}
        self.text_epoch = 0          # tăng khi "Dịch lại": hoàn tác không lôi bản dịch cũ về
        self.translate_gen = 0
        self.in_flight: dict[int, int] = {}
        self.is_translating = False
        self._cancel: threading.Event | None = None
        self.speaking_index: int | None = None
        self.voiced_ahead = 0
        self.lags: list[float] = []
        self.missed = 0
        self.lag_text = ""
        self.filter: WordFilter | None = None
        self.keep_filter = None   # optional callable(sec: float) -> bool (True = đoạn xanh cần dịch/đọc)
        self.ad_showing = False
        self.translate_everything = False   # đang xuất video: dịch hết ngay, không chờ xem tới đâu
        self._status = 'Mở YouTube trong Chrome và bấm "Lồng tiếng" (nút trên thanh điều khiển video hoặc trong extension).'

        # Chờ giọng
        self.start_hold = False
        self.hold_paused_at: float | None = None
        self.hold_need = 1
        self.opening_rewound = True
        self.media: tuple[str, dict] = ("", {})   # luồng video trang gửi kèm (RedNote), cho khung xem trước
        self.page_url = ""          # link trang video đang lồng tiếng (để tải video về)
        self.downloading = False
        self._dl_cancel = None
        self.reopened = False
        self.idle_batch = False
        self.hold_mark = -1
        self.hold_moved = time.monotonic()
        self.last_repause = 0.0
        self.expect_playing: bool | None = None
        self.expect_until = 0.0
        # Hạ tiếng video gốc
        self.ducked = False
        self.duck_count = 0
        self.sent_duck_volume = settings.duck_volume
        self._duck_always = settings.duck_always
        self._want_time: tuple[float, float, float] | None = None   # (mốc cần tua tới, hạn chờ, lúc gửi lệnh)
        self._unduck_token = 0
        self._last_progress = ""

        self.piper = self.vieneu = None
        self.windows_voice = WindowsSynth()
        # Máy ngoài (TA-LiveSub Server): tạo trước reload_voices / apply_settings vì current_synth cần tới.
        self.link = RemoteLink(on_state=self._link_state_bg)
        self.remote_synth = RemoteSynth(self.link)
        self.link_state = "off"
        self._link_sig = ""
        self._translating_remote = False
        self.reload_voices()

        sch = self.scheduler
        sch.clip_for = self.valid_clip
        sch.on_speaking = self._speaking_changed
        sch.on_will_speak = self._duck
        sch.on_seek = lambda _t: self.prefetch()
        sch.on_started = self._cue_started
        sch.on_missed = self._cue_missed
        sch.pause_video = self._scheduler_pause
        sch.resume_video = self._scheduler_resume

        b = self.bridge
        self._fb_loading_vid = None
        b.video.connect(self._handle_video)
        b.video_url.connect(self._handle_video_url)
        b.state.connect(self._handle_state)
        b.gone.connect(self._handle_gone)
        b.settings_changed.connect(self._bridge_settings)
        b.start()

        self.apply_settings()
        self.player.warm_up()
        self.warm_up_translator()

        self._tick_timer = QTimer(self)
        self._tick_timer.setTimerType(Qt.PreciseTimer)
        self._tick_timer.timeout.connect(self.scheduler.tick)
        self._tick_timer.start(10)
        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._ui_tick)
        self._ui_timer.start(100)
        self._progress_timer = QTimer(self)
        self._progress_timer.timeout.connect(self._slow_tick)
        self._progress_timer.start(500)
        self._device_timer = QTimer(self)
        self._device_timer.timeout.connect(self.player.check_device)
        self._device_timer.start(2000)

        # Đã từng lồng tiếng Facebook / Bilibili / RedNote: bật sẵn Whisper (nền) để video đầu tiên khỏi chờ nạp model
        try:
            if any((cache_dir() / "url_srt").glob("*.json")):
                threading.Thread(target=preload_whisper, args=(self._asr_model_dir(),), daemon=True).start()
        except OSError:
            pass

    # ================================================================ tiện ích
    def post(self, fn):
        """Gọi fn trên luồng giao diện (an toàn từ mọi luồng)."""
        self._call.emit(fn)

    def _run_posted(self, fn):
        fn()

    @property
    def status(self) -> str:
        return self._status

    @status.setter
    def status(self, text: str):
        if text == self._status:
            return
        self._status = text
        self.status_changed.emit(text)
        if self.source == "chrome":
            self.bridge.send("status", {"text": text})

    def set_status(self, text: str):
        """Từ luồng nền."""
        self.post(lambda: setattr(self, "status", text))

    @property
    def source_language(self) -> str:
        return self.video_language or self.s.language

    @property
    def title_vi(self) -> str:
        return self.store.title_vi if self.store else ""

    def set_title_vi(self, text: str):
        """Người dùng tự sửa dòng tên tiếng Việt; rỗng = bỏ dòng đó."""
        if self.store is None:
            return
        self.store.title_vi, self.store.title_fixed = " ".join(text.split()), True
        self._save_cues()
        self.changed.emit()

    def _translate_title(self, store: CueStore, gen: int, cancel: threading.Event, translator):
        """Chạy ở luồng nền. Nhường các câu đầu dịch trước để giọng đọc không phải chờ."""
        for _ in range(60):
            if cancel.is_set() or store.translated_count:
                break
            cancel.wait(0.5)
        if cancel.is_set() or gen != self.translate_gen:
            return
        try:
            text = translate_title(translator, store.title, cancel, GLOSSARY)
        except Exception as e:   # noqa: BLE001 - không dịch được tên thì vẫn lồng tiếng bình thường
            debug_log(f"dịch tên video lỗi: {type(e).__name__}: {e}")
            return

        def apply():
            if text and not store.title_vi and not store.title_fixed:
                store.title_vi = text
                if store is self.store:
                    self._save_cues()
                    self.changed.emit()
        self.post(apply)

    @property
    def cues(self) -> list[Cue]:
        return self.store.cues if self.store else []

    @property
    def translated_count(self) -> int:
        return self.store.translated_count if self.store else 0

    @property
    def translating_indices(self) -> set[int]:
        with self.lock:
            g = self.translate_gen
            return {k for k, v in self.in_flight.items() if v == g}

    @property
    def duration(self) -> float:
        return max(self.store.length if self.store else 0, 1)

    # ================================================================ cài đặt / giọng
    def reload_voices(self):
        for v in (self.piper, self.vieneu):
            if v:
                v.close()
        roots = self.s.data_roots()
        self.piper = NeuralSynth("piper", roots)
        self.vieneu = NeuralSynth("vieneu", roots)
        self._last_voice_key = ""
        self.changed.emit()

    @property
    def synth_in_flight(self) -> int | None:
        return min(self.synth_busy) if self.synth_busy else None

    @property
    def remote_mode(self) -> bool:
        return self.s.compute == "remote"

    @property
    def current_synth(self):
        s = self.s
        if s.compute == "remote":
            if s.remote_engine == "windows" and self.windows_voice.available:
                return self.windows_voice   # giọng Windows chỉ có trên máy này
            if self.remote_synth.available:
                return self.remote_synth
            # chưa / mất kết nối máy ngoài: tạm đọc bằng giọng trên máy này (như dưới)
        e = self.s.voice_engine
        if e == "piper" and self.piper.available:
            return self.piper
        if e == "vieneu" and self.vieneu.available:
            return self.vieneu
        if self.windows_voice.available:
            return self.windows_voice
        return self.piper if self.piper.available else self.vieneu

    _last_voice_key = ""
    _last_translate_key = ""

    def apply_settings(self):
        s = self.s
        self.piper.set_voice(s.piper_voice)
        self.vieneu.set_voice(s.vieneu_voice)
        self.windows_voice.voice_name = s.windows_voice
        self.remote_synth.configure(s.remote_engine, s.remote_voice)
        self.link.use(s.remote_host if s.compute == "remote" else "")
        self.scheduler.base_speed = s.speed
        self.scheduler.set_volume(s.volume)
        if self.sent_duck_volume != s.duck_volume:   # vừa kéo thanh → nghe được ngay
            if self.ducked:
                self.sent_duck_volume = s.duck_volume
                self.bridge.send("duck", {"volume": s.duck_volume})
            elif self.source == "chrome" and self.clock.playing:
                self._duck()             # giữa hai câu: hạ thử cho nghe mức mới rồi trả lại
                self._unduck(1.5)
        if s.duck_always != self._duck_always:
            self._duck_always = s.duck_always
            if s.duck_always and self.clock.playing:
                self._duck()
            elif not s.duck_always and self.speaking_index is None:
                self._unduck(0)
        self.scheduler.overflow = s.overflow
        self.filter = WordFilter() if s.live_filter else None
        PRON.native_on = s.en_native
        vk = f"{self.current_synth.voice_key}|{s.live_filter}|{s.en_native}"
        if vk != self._last_voice_key:
            self._last_voice_key = vk
            self.clips.clear()
            self.current_synth.warm_up()
            self.prefetch()
        tk = f"{s.compute}|{s.cache_model_key}|{s.language}|{s.names}|{s.live_filter}"
        if tk != self._last_translate_key:
            first = not self._last_translate_key
            self._last_translate_key = tk
            if not first:
                if s.tier != "fast" or s.compute == "remote":
                    threading.Thread(target=LLAMA.stop, daemon=True).start()   # dịch ở máy khác → tắt model trên máy
                self.warm_up_translator()
                if self.store:
                    self.status = 'Đổi cách dịch: bấm "Dịch lại" để dịch lại bằng cài đặt mới.'
        s.save()
        self.changed.emit()

    # ================================================================ nạp phụ đề
    def load_text(self, text: str, title: str) -> bool:
        parsed = parse_captions(text)
        if not parsed:
            self.status = "Không đọc được phụ đề. Hãy dán nội dung file .srt (có dòng 00:00:01,000 --> 00:00:03,000)."
            return False
        if self.source == "chrome":
            self._leave_chrome()
        self.video_language = None
        self.chrome_video_id = None      # có thể còn mã video của dự án vừa mở
        cues = [Cue(i, a, b, t) for i, (a, b, t) in enumerate(parsed)]
        self.page_url = ""
        self._load(cues, f"srt-{zlib.crc32(text.encode()):08x}", title)
        return True

    def _load(self, cues: list[Cue], video_id: str, title: str, use_cache: bool = True):
        self.generation += 1
        self._cancel_translation()
        self.scheduler.stop_voice()
        self.clips.clear()
        self.synth_failures.clear()
        self.synth_busy.clear()
        self.lags, self.missed, self.lag_text = [], 0, ""
        self._unduck(0)
        st = CueStore(video_id, title, cues)
        cached = st.load_cache(cache_dir(), self.s.cache_model_key) if use_cache else 0
        self.reopened = cached > 0
        if cached:   # video đã dịch từ trước: ghi luôn file .srt (bản cũ chưa có tính năng này thì giờ mới có)
            st.write_srt(cache_dir())
        for c in st.cues:   # câu chỉ có dấu câu / tiếng động → bỏ ngay
            if c.state == PENDING and is_sound_tag(c.source):
                c.state = SKIPPED
        with self.lock:
            self.store = st
        self.scheduler.store = st
        self.title = title
        self.clock.set(0, False, self.clock.rate)
        self.scheduler.resync()
        self.cues_changed.emit()
        self.status = f"Đã nạp {len(st)} câu" + (f", có sẵn {cached} câu dịch trong cache." if cached else ".")
        self.start_translation()

    def load_project(self, cues: list[Cue], store_id: str, title: str, video_id: str | None, page_url: str,
                     language: str | None):
        """Mở lại dự án: dùng đúng bản dịch trong dự án (không lấy cache đè lên câu đã sửa tay)."""
        st = self.bridge.last_state
        live = bool(video_id and st and st["videoId"] == video_id and time.monotonic() - self.bridge.last_state_at < 3)
        if self.source == "chrome":
            self._leave_chrome()
        self.video_language = language
        self._load(cues, store_id, title, use_cache=False)
        self.page_url = page_url
        # Video đang mở sẵn trong Chrome thì bám theo luôn. Chưa mở: chạy bằng đồng hồ của app, nhớ mã video để khi
        # extension gửi đúng video này thì giữ nguyên các câu của dự án.
        self.chrome_video_id = video_id
        self.source = "chrome" if live else "manual"
        self.changed.emit()

    # ================================================================ sửa tay từng câu
    def _cue_edited(self, i: int):
        self.clips.pop(i, None)
        self.synth_failures.pop(i, None)
        try:
            self.store.save_cache(cache_dir(), self.s.cache_model_key)
        except OSError:
            pass
        self.cues_changed.emit()
        self.prefetch()

    def edit_cue(self, i: int, source: str, translation: str):
        with self.lock:
            c = self.store[i]
            c.source = source or c.source
            if translation != c.translation:
                c.say = ""       # lời đã khác: cách đọc cũ không còn khớp
            c.translation = translation
            c.state = TRANSLATED if translation else SKIPPED
            c.dropped = not translation
        self._cue_edited(i)

    def skip_cues(self, indices: list[int]):
        with self.lock:
            for i in indices:
                self._drop(self.store[i])
        self._save_cues()
        self.cues_changed.emit()
        self.prefetch()

    # ------------------------------------------------------------------ chỉnh trên timeline
    def _drop(self, c: Cue):
        c.translation, c.state, c.dropped = "", SKIPPED, True

    def _save_cues(self):
        try:
            self.store.save_cache(cache_dir(), self.s.cache_model_key)
        except OSError:
            pass

    def _change_cues(self, change):
        """Chạy change() rồi xếp lại câu theo giờ và đổi mọi chỗ đang nhớ số câu cho khớp."""
        with self.lock:
            change()
            moved = self.store.resort()
            self._renumber(moved)
        self._save_cues()
        self.cues_changed.emit()
        self.prefetch()

    def _renumber(self, moved: dict[int, int]):
        for d in (self.clips, self.synth_failures, self.synth_busy, self.in_flight):
            kept = {moved[k]: v for k, v in d.items() if k in moved}
            d.clear()
            d.update(kept)
        self.scheduler.reindex(moved)

    def retime_cues(self, changes: list[tuple[Cue, float, float]], fit: bool = False):
        """Dời / kéo dài các câu: [(câu, bắt đầu, kết thúc)]. fit: giọng phải đọc vừa khối."""
        def change():
            for c, start, end in changes:
                if c.orig is None and not c.added:
                    c.orig = c.start
                c.start, c.end = max(0.0, start), max(0.0, start) + max(0.2, end - start)
                c.fit = c.fit or fit
        self._change_cues(change)

    def rewrite_cues(self, changes: list[tuple[Cue, str]]):
        """Đổi lời dịch nhiều câu một lượt. Cách đọc tự viết của các câu đó không còn khớp nên bỏ."""
        def change():
            for c, text in changes:
                c.translation, c.say = text, ""
        self._change_cues(change)

    def add_cue(self, start: float, text: str) -> Cue:
        """Thêm một câu để đọc tại `start`. Độ dài khối ước theo độ dài lời (khoảng 14 chữ cái mỗi giây)."""
        cue = Cue(-1, start, start + max(1.2, len(text) / 14), "", text, TRANSLATED, fixed=True, added=True)
        self._change_cues(lambda: self.store.cues.append(cue))
        return cue

    def split_cue(self, c: Cue, t: float) -> Cue | None:
        """Tách câu tại giây t, lời chia theo tỉ lệ ở khoảng trắng gần nhất. Trả về nửa sau."""
        text = (c.translation or "").strip()
        words = text.split()
        if not c.is_translated or len(words) < 2 or not c.start + 0.2 <= t <= c.end - 0.2:
            return None
        want, run, k, best = (t - c.start) / c.duration * len(text), 0, 1, None
        for n, w in enumerate(words[:-1], 1):
            run += len(w) + 1
            if best is None or abs(run - want) < best:
                best, k = abs(run - want), n
        second = Cue(-1, t, c.end, c.source, " ".join(words[k:]), c.state, fit=c.fit, fixed=True, added=True)

        def change():
            if c.orig is None and not c.added:
                c.orig = c.start
            c.end, c.translation, c.fixed, c.say = t, " ".join(words[:k]), True, ""
            self.store.cues.append(second)
        self._change_cues(change)
        return second

    def _remove(self, c: Cue):
        self.store.cues[:] = [x for x in self.store.cues if x is not c]

    def drop_cue(self, c: Cue):
        """Bỏ một câu khỏi timeline: câu tự thêm thì xoá hẳn, câu của phụ đề thì thành "không đọc"."""
        self._change_cues(lambda: self._remove(c) if c.added else self._drop(c))

    _CUE_FIELDS = ("start", "end", "orig", "fit", "fixed", "added", "dropped", "source", "translation", "state", "say")

    def cue_snapshot(self):
        """Trạng thái các câu cho hoàn tác."""
        st = self.store
        if st is None:
            return None
        return st, self.text_epoch, tuple((c, *(getattr(c, f) for f in self._CUE_FIELDS)) for c in st.cues)

    def restore_cues(self, snap):
        """Quay về `snap`. Câu mới tách lời / mới dịch xong sau lúc đó thì giữ, chỉ lùi những gì người dùng đã chỉnh."""
        if snap is None or snap[0] is not self.store:
            return
        _st, epoch, rows = snap
        now = self.cue_snapshot()[2]
        if epoch == self.text_epoch and now == rows:
            return

        def change():
            listed = {id(r[0]) for r in rows}
            self.store.cues[:] = [r[0] for r in rows] + [c for c in self.store.cues if id(c) not in listed and not c.added]
            for n, c in enumerate(c for c in self.store.cues if c not in present):
                c.id = -1 - n
            for c, *values in rows:
                old = dict(zip(self._CUE_FIELDS, values))
                if old["state"] == PENDING and c.is_translated or epoch != self.text_epoch:
                    for f in ("source", "translation", "state", "dropped", "say"):
                        old.pop(f)
                for f, v in old.items():
                    setattr(c, f, v)
        present = _Same(self.store.cues)
        self._change_cues(change)

    def voice_end(self, i: int) -> float | None:
        """Giây video mà giọng câu i đọc xong (chưa có giọng thì None)."""
        clip = self.valid_clip(i)
        if clip is None:
            return None
        speed = self.scheduler.planned_speed(i, clip)
        return self.store[i].start + clip.duration / speed * max(0.25, self.clock.rate)

    def retranslate(self):
        if not self.store:
            return
        self._cancel_translation()
        with self.lock:
            self.text_epoch += 1
            if not self.store.title_fixed:
                self.store.title_vi = ""
            for c in self.store.cues:
                if not c.fixed:       # lời người dùng tự viết / tự chia thì giữ
                    c.translation, c.state, c.dropped, c.say = None, PENDING, False, ""
        self.clips.clear()
        self.cues_changed.emit()
        self.start_translation()

    # ================================================================ dịch
    def _cancel_translation(self):
        self.translate_gen += 1
        if self._cancel:
            self._cancel.set()
        self.is_translating = False

    def start_translation(self):
        self._cancel_translation()
        gen = self.translate_gen
        cancel = self._cancel = threading.Event()
        self.is_translating = True
        threading.Thread(target=self._translate_loop, args=(gen, cancel), daemon=True).start()

    def _make_translator(self, cancel):
        s = self.s
        self._translating_remote = False
        if s.compute == "remote":
            link = self.link
            if not link.connected:
                try:
                    link.connect_now(4)
                except remote.RemoteError as e:
                    if not is_installed(s.data_roots(), s.local_model):
                        raise TranslatorError(f"{e}. Mở TA-LiveSub Server trên máy ngoài.") from None
                    debug_log(f"máy ngoài: {e} → tạm dịch trên máy này")
                    self.set_status(f"{e} → tạm dịch trên máy này "
                                    f"({LOCAL_MODELS[s.local_model]['title']}).")
                    LLAMA.ensure_running(s.data_roots(), s.local_model, cache_dir(), log=debug_log)
                    return OpenAICompatibleTranslator(LLAMA.base_url, None, "local", disable_reasoning=True)
            if not link.supports_chat:
                raise TranslatorError(f"TA-LiveSub Server trên máy ngoài là bản {link.server_version or 'cũ'}: "
                                      "cài bản 1.2 trở lên để HDS-Play dịch được.")
            self._translating_remote = True
            return RemoteTranslator(link)
        if s.tier == "fast":
            LLAMA.ensure_running(s.data_roots(), s.local_model, cache_dir(), log=debug_log)
            return OpenAICompatibleTranslator(LLAMA.base_url, None, "local", disable_reasoning=True)
        if s.tier == "lan":
            return remote_lm.make_translator(s.lan_url, s.lan_model, s.lan_key, log=debug_log)
        key = s.api_key
        if not key:
            raise TranslatorError("Chưa nhập API key")
        if not s.api_model:
            raise TranslatorError("Chưa nhập tên model")
        if s.api_provider == "anthropic":
            return AnthropicTranslator(key, s.api_model, s.api_base_url)
        return OpenAICompatibleTranslator(s.api_base_url, key, s.api_model)

    @staticmethod
    def _title_pending(store: CueStore) -> bool:
        return not store.title_vi and not store.title_fixed and needs_vi_title(store.title)

    def _translate_loop(self, gen: int, cancel: threading.Event):
        store = self.store
        if not store:
            return
        if not any(c.state == PENDING and not is_sound_tag(c.source) for c in store.cues):
            def all_cached():
                for c in store.cues:
                    if c.state == PENDING:
                        c.state = SKIPPED
                self.is_translating = False
                self.cues_changed.emit()
                self.prefetch()
                self.status = f"Đã có đủ bản dịch trong cache ({store.translated_count}/{len(store)} câu)."
            self.post(all_cached)
            if self._title_pending(store):       # video dịch từ trước, chỉ thiếu tên tiếng Việt
                try:
                    self._translate_title(store, gen, cancel, self._make_translator(cancel))
                except Exception as e:   # noqa: BLE001
                    debug_log(f"dịch tên video: không bật được bộ dịch: {e}")
            return
        s = self.s
        if s.compute == "remote":
            self.set_status("Đang kết nối máy ngoài (TA-LiveSub Server)…" if not self.link.connected
                            else "Đang dịch trên máy ngoài…")
        elif s.tier == "fast" and not LLAMA.is_ready(s.local_model):
            self.set_status(f"Đang bật model dịch {LOCAL_MODELS[s.local_model]['title']} (lần đầu mất 5–60 giây)…")
        elif s.tier == "lan":
            self.set_status("Đang kết nối LM Studio ở máy khác (lần đầu máy kia nạp model mất vài chục giây)…")
        try:
            translator = self._make_translator(cancel)
        except Exception as e:   # noqa: BLE001
            if gen == self.translate_gen:
                self.set_status(f"Không bật được bộ dịch: {e}")
                self.post(lambda: setattr(self, "is_translating", False))
            return
        if gen != self.translate_gen or cancel.is_set():
            return
        bt = BatchTranslator(translator, self.source_language, s.name_list, s.live_filter,
                             title=store.title if store else "", glossary=GLOSSARY)
        if self._title_pending(store):
            threading.Thread(target=self._translate_title, args=(store, gen, cancel, translator), daemon=True).start()
        started = time.monotonic()
        n_workers = 1 if s.tier == "lan" else self.TRANSLATE_WORKERS
        workers = [threading.Thread(target=self._translate_worker, args=(gen, cancel, bt, w), daemon=True)
                   for w in range(n_workers)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        if gen == self.translate_gen and not cancel.is_set():
            def finished():
                self.is_translating = False
                if any(c.state == PENDING and not is_sound_tag(c.source) for c in store.cues):
                    self.start_translation()
                    return
                self.status = f"Đã dịch xong {store.translated_count}/{len(store)} câu trong {time.monotonic() - started:.1f} s."
            self.post(finished)

    def _next_batch(self, store: CueStore, gen: int, worker: int = 0):
        """Lô kế tiếp chưa ai dịch: ưu tiên từ vị trí đang xem trở đi, xong thì quay lại câu phía trước.
        Trả về list chỉ số, "wait" hoặc "done". Gọi khi giữ self.lock."""
        kf = self.keep_filter
        def open_(k):
            return (
                store[k].state == PENDING
                and self.in_flight.get(k) != gen
                and (kf is None or kf(store[k].start))
            )
        t = self.clock.time()
        n = len(store)
        frm = store.index_at_or_after(t)
        i = next((k for k in range(frm, n) if open_(k)), None)
        if i is None:
            i = next((k for k in range(0, frm) if open_(k)), None)
        if i is None:
            return "wait" if any(c.state == PENDING for c in store.cues) else "done"
        # Lồng tiếng Chrome với model trên máy này: đã dịch đủ xa (hoặc chỉ còn câu phía sau) → nghỉ, đỡ nóng máy.
        # Model ở máy khác (LM Studio qua mạng, TA-LiveSub Server) không tốn sức máy này → dịch luôn cả video.
        far = self.s.tier == "lan" or self._translating_remote or self.translate_everything
        self.idle_batch = False
        if self.source == "chrome" and not far and (i < frm or store[i].start > t + self.TRANSLATE_AHEAD):
            # Đoạn sắp xem đã dịch đủ. "Dịch hết video khi rảnh": 1 luồng dịch nốt phần còn lại để lưu đủ bản dịch.
            if not (self.s.translate_full and worker == 0):
                return "wait"
            self.idle_batch = True
        fresh = i == frm and not self.idle_batch   # chỉ lô đầu ngay tại vị trí phát dùng lô nhỏ để nghe sớm; các lô sau gộp đủ BATCH_SIZE
        size = 4 if fresh else BATCH_SIZE
        batch, j = [], i
        while j < n and open_(j) and len(batch) < size:
            batch.append(j)
            j += 1
        return batch

    def _build_translation_batch(self, store, batch):
        i = batch[0]
        ctx = [(store[k].source, store[k].translation or "") for k in range(i) if store[k].is_translated]
        ctx = ctx[-CONTEXT_SIZE:]
        items = []
        for k in batch:   # thời gian để đọc = tới đầu câu kế (được tràn sang khoảng lặng), tối đa +1,5 s
            nxt = store[k + 1].start if k + 1 < len(store) else store[k].end + 1.5
            avail = min(max(store[k].duration, nxt - store[k].start), store[k].duration + 1.5)
            items.append((store[k].source, avail))
        return ctx, items

    def _release_in_flight(self, gen, batch):
        with self.lock:
            for k in batch:
                if self.in_flight.get(k) == gen:
                    del self.in_flight[k]

    def _apply_translation_batch(self, store, gen, batch, out, model_key):
        self._release_in_flight(gen, batch)
        if gen != self.translate_gen:
            return
        with self.lock:
            for k, idx in enumerate(batch):
                c = store[idx]
                if c.state != PENDING:   # người dùng vừa sửa / bỏ qua câu này trong lúc chờ dịch: giữ bản của họ
                    continue
                c.translation = out[k]
                c.state = TRANSLATED if out[k] else SKIPPED
        try:
            store.save_cache(cache_dir(), model_key)
        except OSError:
            pass
        self._learn_pronunciation([store[k].translation for k in batch])
        self.cues_changed.emit()
        self.prefetch()

    def _skip_failed_batch(self, store, batch):
        with self.lock:
            for idx in batch:
                if store[idx].state == PENDING:
                    store[idx].state = SKIPPED
        self.cues_changed.emit()

    def _translate_worker(self, gen, cancel, bt: BatchTranslator, worker: int):
        model_key = self.s.cache_model_key
        failures = 0
        while not cancel.is_set() and gen == self.translate_gen:
            store = self.store
            if not store:
                return
            with self.lock:
                nb = self._next_batch(store, gen, worker)
                idle = self.idle_batch
                if nb == "done":
                    return
                batch = None if nb == "wait" else nb
                if batch is not None:
                    for k in batch:
                        self.in_flight[k] = gen
                    # Người dùng có thể dời câu trong lúc chờ dịch: giữ chính các câu, lúc cần mới hỏi số hiện tại
                    held = [store[k] for k in batch]
                    ctx, items = self._build_translation_batch(store, batch)
            if batch is None:
                cancel.wait(1.0)
                continue
            handed_off = False
            try:
                i = batch[0]
                what = "Dịch trước (lúc rảnh)" if idle else "Đang dịch"
                self.set_status(f"{what} câu {i + 1}–{batch[-1] + 1} / {len(store)}…")
                t0 = time.monotonic()
                out = bt.translate(items, ctx, cancel=cancel)
                if gen != self.translate_gen or cancel.is_set():
                    # Đã chuyển video / dịch lại trong lúc chờ: kết quả vẫn đúng cho video cũ → lưu vào cache của nó.
                    self._save_orphan(store, [c.id for c in held], out, model_key)
                    return
                n_ok = sum(1 for x in out if x)
                debug_log(f"dịch[{worker}]: lô {len(batch)} câu (từ câu {i}) trong {int((time.monotonic() - t0) * 1000)} ms"
                          f" · {n_ok}/{len(batch)} câu có bản dịch · đầu lô: {items[0][0][:60]!r}")
                if not n_ok:   # cả lô chỉ là tiếng động / nhạc: đừng để dòng "Đang dịch…" treo trên màn hình
                    self.set_status(f"Câu {i + 1}–{batch[-1] + 1}: chỉ có tiếng động, không cần đọc.")
                # Giữ chỗ các câu tới khi apply chạy trên luồng giao diện để tránh luồng dịch kia dịch lại cùng lô.
                handed_off = True
                self.post(lambda b=held, o=out: self._apply_translation_batch(store, gen, [c.id for c in b], o, model_key))
                failures = 0
                if idle:   # nhường máy cho giọng đọc giữa các lô dịch trước
                    cancel.wait(0.5)
            except Cancelled:
                return
            except Exception as e:   # noqa: BLE001
                if gen != self.translate_gen or cancel.is_set():
                    return
                failures += 1
                debug_log(f"dịch[{worker}]: lỗi lô từ câu {batch[0]} ({type(e).__name__}): {e}")
                self.set_status(f"Lỗi dịch: {e}")
                if failures >= 3:   # bỏ lô lỗi để không kẹt cả video
                    self.post(lambda b=held: self._skip_failed_batch(store, [c.id for c in b]))
                    failures = 0
                cancel.wait(1.0)
            finally:
                if not handed_off:
                    self._release_in_flight(gen, [c.id for c in held])

    def _save_orphan(self, store, batch, out, model_key):
        try:
            with self.lock:
                for k, idx in enumerate(batch):
                    c = store[idx]
                    if c.state == PENDING and out[k]:
                        c.translation, c.state = out[k], TRANSLATED
            store.save_cache(cache_dir(), model_key)
            debug_log(f"dịch: giữ {sum(1 for x in out if x)} câu của video cũ ({store.video_id}) vào cache")
        except Exception as e:   # noqa: BLE001
            debug_log(f"dịch: không lưu được lô của video cũ: {e}")

    def warm_up_translator(self):
        """Bật sẵn model dịch trên máy khi mở app, để lúc bấm lồng tiếng không phải chờ nạp model."""
        s = self.s
        if s.compute == "remote" or s.tier != "fast" or not is_installed(s.data_roots(), s.local_model):
            return   # máy ngoài: server tự nạp sẵn model khi bật

        def run():
            try:
                LLAMA.ensure_running(s.data_roots(), s.local_model, cache_dir(), log=debug_log)
                OpenAICompatibleTranslator(LLAMA.base_url, None, "local", True).complete("Reply with OK.", "OK", 4, 30)
                debug_log(f"llama: đã bật sẵn {LOCAL_MODELS[s.local_model]['title']}")
            except Exception as e:   # noqa: BLE001
                debug_log(f"llama: không bật sẵn được: {e}")
        threading.Thread(target=run, daemon=True).start()

    # ================================================================ tổng hợp giọng trước
    _FILLER_RE = re.compile(
        r"(?<!\w)(?:u+m+|u+h+|e+r+m+|h+m+|ừm+|ờm+)(?!\w)",
        re.IGNORECASE,
    )
    _STUTTER_RE = re.compile(
        r"(?<!\w)(hoặc|và|nhưng|thì|là|mà|nếu|của|cho|trong|trên|dưới|it|or|and|the|to|a)(?:\s+\1)+(?!\w)",
        re.IGNORECASE,
    )

    def speech_text(self, cue: Cue) -> str | None:
        if not cue.is_translated or not cue.translation:
            return None
        if cue.say:
            return cue.say       # người dùng tự viết cách đọc cho câu này
        return self._speech_of(cue.translation)

    def spoken_text(self, cue: Cue, default: bool = False) -> str:
        """Lời giọng thật sự đọc, để hiện ở dải Cách đọc. default: bỏ qua phần người dùng tự viết."""
        if not cue.is_translated or not cue.translation:
            return ""
        text = cue.say if cue.say and not default else self._speech_of(cue.translation)
        kind = getattr(self.current_synth, "kind", "")
        key = (text, kind, PRON.native_on, PRON._user_mtime, len(PRON.learned))
        hit = self._spoken.get(key)
        if hit is None:
            if len(self._spoken) > 6000:
                self._spoken.clear()
            hit = self._spoken[key] = spoken_text(text or "", kind)
        return hit

    def set_say(self, cue: Cue, text: str):
        """Cách đọc riêng cho một câu; rỗng = đọc theo phụ đề. Phụ đề không đổi."""
        cue.say = " ".join(text.split())
        self._cue_edited(cue.id)

    def _speech_of(self, translation: str) -> str:
        s = self.filter.for_speech(translation) if self.filter else translation
        s = re.sub(r"[<>«»]+", " ", s)   # ký hiệu đổi người nói còn sót: không đọc thành tiếng
        s = self._FILLER_RE.sub(", ", s)  # thay từ đệm / ậm ừ (um, uh, erm, hmm, ừm, ờm) bằng nhịp nghỉ ngắn
        s = self._STUTTER_RE.sub(r"\1", s)  # bỏ lặp từ kiểu nói đớt: "hoặc hoặc" -> "hoặc"
        s = re.sub(r"(?:\s*,\s*){2,}", ", ", s)
        s = re.sub(r"\s*,\s*(?=[,.!?]|$)", "", s)
        s = re.sub(r"^[,\s]+", "", s)
        s = re.sub(r"\s+([,.!?])", r"\1", s)
        s = self._FILLER_RE.sub(", ", s)  # thay từ đệm / ậm ừ (um, uh, erm, hmm, ừm, ờm) bằng nhịp nghỉ ngắn
        s = self._STUTTER_RE.sub(r"\1", s)  # bỏ lặp từ kiểu nói đớt: "hoặc hoặc" -> "hoặc"
        s = re.sub(r"(?:\s*,\s*){2,}", ", ", s)
        s = re.sub(r"\s*,\s*(?=[,.!?]|$)", "", s)
        s = re.sub(r"^[,\s]+", "", s)
        s = re.sub(r"\s+([,.!?])", r"\1", s)
        s = re.sub(r"\s{2,}", " ", s).strip()
        return s or None

    def _clip_key(self, cue: Cue) -> str | None:
        t = self.speech_text(cue)
        return f"{self.current_synth.voice_key}|{t}" if t else None

    def valid_clip(self, i: int):
        st = self.store
        if not st or i >= len(st):
            return None
        key = self._clip_key(st[i])
        c = self.clips.get(i)
        return c[1] if key and c and c[0] == key else None

    def _no_voice_needed(self, k: int, st: CueStore, t: float) -> bool:
        """Câu không cần / không thể có giọng: bị bỏ, dịch rỗng, tổng hợp hỏng mãi, hoặc đã trôi qua mà chưa dịch."""
        c = st[k]
        if c.state == SKIPPED:
            return True
        kf = self.keep_filter
        if kf is not None and not kf(c.start):
            return True
        if c.is_translated:
            return self.speech_text(c) is None or self.synth_failures.get(k, 0) >= 2
        return c.start < t - 0.3 or c.end <= t

    def prefetch(self):
        st = self.store
        if not st:
            return
        synth = self.current_synth
        # Giọng trên máy: một câu một lúc (như 1.4.7). Máy ngoài: bằng số luồng giọng của server (câu sau làm song song).
        limit = max(1, getattr(synth, "parallel", 1))
        busy = self.synth_busy
        if busy:
            oldest = min(busy, key=busy.get)
            if time.monotonic() - busy[oldest] > 60:   # bộ giọng treo → khởi động lại
                debug_log(f"voice: câu {oldest} chờ giọng quá 60 s → khởi động lại bộ giọng")
                for k in busy:
                    busy[k] = time.monotonic()
                synth.restart()
            if len(busy) >= limit:
                return
        t = self.clock.time()
        frm = self.scheduler.next_index
        # Giữ cache giọng tới 150 câu gần vị trí đang phát để tua lùi/tới không phải tổng hợp lại (không trễ).
        if len(self.clips) > 150:
            for k in sorted(self.clips, key=lambda idx: abs(idx - frm), reverse=True)[:len(self.clips) - 150]:
                del self.clips[k]
        ready, i, looked = 0, frm, 0
        while i < len(st) and looked < self.PREFETCH_COUNT:
            cue = st[i]
            if self._no_voice_needed(i, st, t):
                i += 1
                continue
            looked += 1
            key, text = self._clip_key(cue), self.speech_text(cue)
            if not key or not text:
                break   # chưa dịch: chờ
            if self.clips.get(i, (None,))[0] == key:
                ready += 1
                i += 1
                continue
            if i in busy:   # đang chờ giọng câu này: xét câu sau
                i += 1
                continue
            busy[i] = time.monotonic()
            gen = self.generation

            def done(clip, gen=gen, cue=cue, key=key):
                if clip is not None:   # làm sẵn bản co giãn theo tốc độ dự kiến (trên luồng giọng, không chặn giao diện)
                    try:
                        clip.at_rate(self.scheduler.planned_speed(cue.id, clip))
                    except Exception:   # noqa: BLE001
                        pass

                def apply():
                    if gen != self.generation:
                        return   # đã nạp phụ đề khác: synth_busy đã được xoá lúc nạp
                    idx = cue.id     # số hiện tại: câu có thể vừa được dời
                    if idx >= len(st) or st[idx] is not cue:
                        self.prefetch()
                        return       # câu đã bị xoá trong lúc chờ giọng
                    self.synth_busy.pop(idx, None)
                    if clip is not None:
                        self.clips[idx] = (key, clip)
                        self.synth_failures.pop(idx, None)
                    else:
                        self.synth_failures[idx] = self.synth_failures.get(idx, 0) + 1
                        debug_log(f"voice: câu {idx} tổng hợp hỏng (lần {self.synth_failures[idx]})")
                    self.prefetch()
                self.post(apply)
            synth.synthesize(text, done)
            if len(busy) >= limit:
                break
            i += 1
        self.voiced_ahead = ready

    # ================================================================ điều khiển (phụ đề dán tay)
    def toggle_play(self):
        if self.source == "chrome":
            self._command_video(not self.clock.playing)
            return
        if self.store is None:
            return          # chưa có video: không có gì để phát
        if self.clock.playing:
            self.clock.pause()
        else:
            if self.clock.time() >= self.duration:
                self.clock.seek(0)
                self.scheduler.resync()
            self.clock.play()

    def seek(self, t: float):
        if self.source == "chrome":
            self.bridge.send("seek", {"time": max(0.0, t)})
            return
        self.clock.seek(min(max(0.0, t), self.duration))
        self.scheduler.resync()
        self.prefetch()
        if self.is_translating:
            self.start_translation()   # dịch ưu tiên vị trí mới

    def set_rate(self, r: float):
        if self.source == "chrome":
            self.bridge.send("rate", {"rate": r})
            return
        self.clock.set_rate(r)

    def preview(self, i: int):
        """Bấm vào câu: Chrome thì tua video tới trước câu đó rồi phát; SRT thì đọc thử ngay."""
        st = self.store
        if not st or i >= len(st):
            return
        if self.source == "chrome":
            self.bridge.send("seek", {"time": max(0.0, st[i].start - 0.5)})
            self._command_video(True)
            return
        if self.clock.playing:
            self.clock.pause()
        self.clock.seek(st[i].start)
        self.scheduler.resync()
        text = self.speech_text(st[i])
        if not text:
            self.status = "Câu này chưa dịch xong."
            return

        def play(clip):
            self.speaking_index = i
            self.player.play(clip, self.s.speed, self.s.volume, lambda: setattr(self, "speaking_index", None))
        if c := self.valid_clip(i):
            play(c)
        else:
            self.current_synth.synthesize(text, lambda clip: clip and self.post(lambda: play(clip)))

    def export_srt(self) -> str | None:
        return self.store.export_srt() if self.store else None

    def display_text(self, cue: Cue) -> str | None:
        if cue.translation is None:
            return None
        return self.filter.mask(cue.translation) if self.filter else cue.translation

    # ================================================================ nhịp
    def _ui_tick(self):
        if self.source == "manual" and self.clock.playing and self.clock.time() >= self.duration + 1:
            self.clock.pause()
            self.clock.seek(self.duration)
        # Extension im quá 2 giây (tab treo / đóng ngang) → coi như video dừng.
        if self.source == "chrome" and self.clock.playing and time.monotonic() - self.bridge.last_state_at > 2:
            self.clock.pause()
        self._check_hold()
        self.prefetch()

    def _slow_tick(self):
        self._send_progress()
        self.bridge.hello_info = {
            "version": VERSION, "duckVolume": self.s.duck_volume, "videoId": self.chrome_video_id or "",
            "title": self.title, "translated": self.translated_count, "total": len(self.cues),
            "status": self.status, "progress": self._progress_info()}
        t = self.clock.time()
        st = self.store
        near = []
        if st:
            k0 = st.index_at_or_after(t)
            near = [{"i": k, "start": st[k].start, "state": st[k].state, "text": st[k].translation or ""}
                    for k in range(max(0, k0 - 5), min(len(st), k0 + 10))]
        self.bridge.debug_info = {
            "lags": self.lags[-200:], "missed": self.missed, "speaking": self.scheduler.speaking if self.scheduler.speaking is not None else -1,
            "now": t, "playing": self.clock.playing, "rate": self.clock.rate, "translated": self.translated_count,
            "total": len(self.cues), "videoId": self.chrome_video_id or "", "ducked": self.ducked,
            "duckCount": self.duck_count, "nextIndex": self.scheduler.next_index,
            "synthInFlight": self.synth_in_flight if self.synth_in_flight is not None else -1,
            "clips": sorted(self.clips), "status": self.status, "near": near}

    # ================================================================ chờ giọng (video Chrome)
    @property
    def model_loading(self) -> bool:
        return (self.status.startswith("Đang bật model") or self.status.startswith("Đang kết nối LM Studio")
                or self.status.startswith("Đang kết nối máy ngoài"))

    def voiced_ahead_from(self, t: float, n: int):
        """(số câu liên tiếp đã có giọng, số câu cần xét, câu đầu tiên cần giọng)."""
        st = self.store
        if not st:
            return 0, 0, None
        k = st.index_at_or_after(t)
        while k < len(st) and st[k].start < t - 0.3:   # câu đang chạy dở: bộ phát bỏ qua
            k += 1
        # Câu bộ phát đã đọc / đang đọc thì không cần giọng nữa (giọng của nó có thể đã bị xoá khỏi bộ nhớ:
        # không bỏ qua thì chờ mãi một giọng không bao giờ được làm lại).
        k = max(k, self.scheduler.next_index)
        ready = total = 0
        nxt = None
        while k < len(st) and total < n:
            # Đoạn mở đầu dài chỉ có tiếng động ([Fire flares up], [Music]…): câu nói ĐẦU TIÊN còn xa thì không giữ
            # video (trước đây app chờ câu đó, có khi ngoài vùng dịch trước 90 s, tới 2 phút mới cho phát).
            # Đã gặp câu nói gần thì vẫn đếm đủ n câu như cũ, để đệm giọng đầu video không bị mỏng đi.
            if nxt is None and st[k].start > t + self.HOLD_LOOKAHEAD:
                break
            if not self._no_voice_needed(k, st, t):
                if nxt is None:
                    nxt = k
                total += 1
                if self.valid_clip(k) is not None and ready == total - 1:
                    ready += 1
            k += 1
        return ready, total, nxt

    def _learn_pronunciation(self, texts):
        """Từ tiếng Anh mới trong bản dịch → nhờ model dịch trên máy phiên âm một lần (chạy nền), nhớ mãi."""
        if self.s.tier != "fast" or self.s.compute == "remote":
            return
        if self.s.en_native and getattr(self.current_synth, "kind", "") == "vieneu":
            return       # VieNeu tự đọc được từ lạ, chuẩn hơn phiên âm do model dịch đoán
        words = PRON.unknown_words(texts)
        if words:
            PRON.learn_async(words, LLAMA.base_url.rsplit("/v1", 1)[0])

    def set_reading(self, word: str, reading: str):
        """Người dùng sửa cách đọc một từ: ghi vào từ điển, tạo lại giọng các câu có từ đó."""
        PRON.set_reading(word, reading)
        self.clips.clear()
        self.prefetch()
        self.cues_changed.emit()

    def _asr_model_dir(self) -> str | None:
        """SenseVoice cho Trung / Anh / Nhật / Hàn (ngôn ngữ gốc đã chọn); "Ngôn ngữ khác" thì dùng Whisper."""
        if self.s.language == "auto" and not (self.chrome_video_id or "").startswith(("xhs_", "bili_")):
            return None     # RedNote / Bilibili gần như luôn là tiếng Trung: SenseVoice nghe đúng hơn Whisper small
        return sensevoice_dir(self.s.data_roots())

    def _start_buffer(self) -> int:
        """Số câu đầu cần sẵn giọng trước khi phát. Facebook / Bilibili / RedNote: lời tách dần từng đoạn,
        chờ 2 câu là đủ (đọc câu 1 thì câu 3, 4 đã kịp có giọng) → bắt đầu sớm hơn."""
        st = self.store
        fast = st is not None and (st.video_id.startswith("fb-") or "youtube.com" not in (self.page_url or "youtube.com"))
        return 2 if fast else self.START_BUFFER

    def _check_hold(self):
        st = self.store
        if self.source != "chrome" or not st:
            return
        t = self.clock.time()
        now = time.monotonic()
        if self._want_time is not None and now <= self._want_time[1]:
            return      # chờ trang tua xong rồi mới tính đủ giọng hay chưa
        if self.hold_paused_at is not None:
            ready, total, nxt = self.voiced_ahead_from(t, self.hold_need)
            # Còn nhích (nạp model, dịch thêm, có thêm giọng) thì cứ chờ; đứng yên hẳn 2 phút mới cho phát.
            # Bộ dịch làm câu ở xa không tính là nhích: chỉ tính khi câu đang chờ còn chưa dịch.
            waiting_translation = nxt is not None and not st[nxt].is_translated
            mark = ready * 1_000_000 + (self.translated_count if waiting_translation else 0)
            if mark != self.hold_mark or self.model_loading:
                self.hold_mark, self.hold_moved = mark, now
            stuck = now - self.hold_moved > 120
            if ready >= total or stuck:
                debug_log(f"chờ giọng: phát tiếp sau {int((now - self.hold_paused_at) * 1000)} ms ({ready}/{total} câu"
                          f"{', đứng yên quá lâu' if stuck else ''})")
                self.hold_paused_at = None
                self.start_hold = False
                self.status = "Giọng đọc không tiến triển, cho video phát tiếp." if stuck else "Bắt đầu lồng tiếng."
                self._send_progress()   # báo extension hết chờ trước khi ra lệnh phát
                self._command_video(True)
                return
            # Chưa đủ giọng mà người dùng bấm phát → dừng lại.
            if self.clock.playing and now - self.hold_paused_at > 1.5 and now - self.last_repause > 1.0:
                debug_log(f"chờ giọng: người dùng bấm phát khi chưa đủ giọng ({ready}/{total}) → dừng lại")
                self.last_repause = now
                self._command_video(False)
            msg = f"Đang chuẩn bị giọng đọc {ready}/{total} câu… (video tạm dừng, sẽ tự phát tiếp)"
            if self.status != msg and not self.model_loading:
                self.status = msg
            return
        if not self.clock.playing:
            # Facebook / Bilibili / RedNote: extension tạm dừng video ngay khi bấm Lồng tiếng. Trang không tự phát lại
            # (RedNote) thì trước đây app chờ người dùng bấm phát mới xử lý → dịch xong vẫn đứng im. Giờ coi như
            # đang chờ giọng: đủ giọng là tự tua về đầu và phát.
            if self.start_hold and (st.video_id.startswith("fb-") or "youtube.com" not in (self.page_url or "youtube.com")):
                self.hold_need = self._start_buffer()
                self._rewind_opening(t)
                self._pause_for_voice()
            return
        if self.start_hold:
            self.hold_need = self._start_buffer()
            if self._rewind_opening(t):
                t = self.clock.time()
            ready, total, _ = self.voiced_ahead_from(t, self.hold_need)
            if ready >= total:
                self.start_hold = False
                return
            self._pause_for_voice()
            return
        # Câu sắp tới (trong 0,8 s) chưa có giọng → chờ câu đó và câu kế.
        ready, _total, nxt = self.voiced_ahead_from(t, 1)
        if nxt is not None and ready == 0 and -0.3 < st[nxt].start - t < 0.8 * self.clock.rate:
            self.hold_need = 3
            self._pause_for_voice()

    OPENING_WINDOW = 20.0       # video mới mở chạy chưa quá chừng này giây mà đã lỡ câu nói đầu → tua về đầu câu đó

    def _rewind_opening(self, t: float) -> bool:
        """Extension gửi phụ đề khi video đã chạy được vài giây (tải phụ đề, nạp model): câu nói đầu bị lỡ."""
        if self.opening_rewound:
            return False
        self.opening_rewound = True
        st = self.store
        restart = self.reopened and self.s.restart_on_reopen
        if not st or (t > self.OPENING_WINDOW and not restart):
            return False
        first = next((c for c in st.cues if c.state != SKIPPED and not is_sound_tag(c.source)), None)
        if first is None or first.start >= t - 0.5:
            return False
        target = max(0.0, first.start - 0.15)
        why = "mở lại video đã dịch" if restart else "mở video"
        debug_log(f"{why}: đang ở {t:.1f} s, tua về {target:.1f} s để đọc từ câu nói đầu")
        self.bridge.send("seek", {"time": target})
        now = time.monotonic()
        self._want_time = (target, now + 2.5, now)
        self.clock.seek(target)
        self.scheduler.resync()
        return True

    def _pause_for_voice(self):
        debug_log(f"chờ giọng: tạm dừng video tại {self.clock.time():.1f}")
        self._command_video(False)
        self.hold_paused_at = time.monotonic()
        self.hold_mark, self.hold_moved = -1, time.monotonic()
        self.status = "Đang chuẩn bị giọng đọc… (video tạm dừng, sẽ tự phát tiếp)"

    def _command_video(self, play: bool):
        """Trong ~1 s sau lệnh, trạng thái cũ còn trên đường truyền nói ngược lại → bỏ qua (tránh đọc "khậc khậc")."""
        self.bridge.send("play" if play else "pause")
        self.expect_playing = play
        self.expect_until = time.monotonic() + 1.0

    def _scheduler_pause(self):
        if self.source == "chrome":
            self._command_video(False)
        self.clock.pause()

    def _scheduler_resume(self):
        if self.source == "chrome":
            self._command_video(True)
        self.clock.play()

    # ================================================================ tiến trình cho extension
    def _progress_info(self) -> dict:
        if self.source != "chrome" or not self.chrome_video_id:
            return {"phase": "idle"}
        info = {"videoId": self.chrome_video_id, "translated": self.translated_count, "total": len(self.cues),
                "voiced": self.voiced_ahead, "status": self.status, "hold": self.hold_paused_at is not None}
        if self.model_loading:
            info["phase"] = "model"
        elif self.hold_paused_at is not None:
            ready, total, _ = self.voiced_ahead_from(self.clock.time(), self.hold_need)
            info.update(phase="voice", voiceReady=ready, voiceNeed=max(total, 1))
        elif self.is_translating:
            info["phase"] = "translate"
        else:
            info["phase"] = "ready"
        return info

    def _send_progress(self):
        info = self._progress_info()
        key = json.dumps(info, sort_keys=True, ensure_ascii=False)
        if key != self._last_progress:
            self._last_progress = key
            self.bridge.send("progress", info)

    # ================================================================ nguồn Chrome
    def _bridge_settings(self, j: dict):
        v = j.get("duckVolume")
        if isinstance(v, (int, float)):
            self.s.duck_volume = min(max(float(v), 0.0), 1.0)
            self.apply_settings()

    def _fb_status(self, vid: str, msg: str):
        if self.source == "chrome" and self.chrome_video_id == vid:
            self.status = msg
            self.changed.emit()

    def _handle_video_url(self, v: dict):
        vid = v["videoId"]
        if self.source == "chrome" and self.chrome_video_id == vid and (self.store or self._fb_loading_vid == vid):
            return
        self._leave_chrome()
        with self.lock:   # bỏ ngay câu của video cũ: đang tải video mới hoặc tải lỗi thì danh sách trống, không lẫn
            self.store = None
        self.clips.clear()
        self.cues_changed.emit()
        self.source = "chrome"
        self.chrome_video_id = vid
        self.page_url = v.get("url") or ""
        self._fb_loading_vid = vid
        self._url_token = getattr(self, "_url_token", 0) + 1
        token = self._url_token   # yêu cầu mới (kể cả cùng video) → luồng tách lời cũ tự dừng, không chạy 2 Whisper song song
        self.title = v["title"]
        site = "Bilibili" if vid.startswith("bili_") else "RedNote" if vid.startswith("xhs_") else "Facebook"
        self.status = f"Đang kiểm tra bộ nhớ đệm / tải audio {site}…"
        self.changed.emit()
        url = v["url"]
        media_url = v.get("mediaUrl") or ""
        media_headers = v.get("mediaHeaders") or {}
        self.media = (media_url, media_headers)
        fallback_title = v["title"]
        safe_vid = re.sub(r"[^A-Za-z0-9_.-]+", "_", vid)[:80]
        srt_cache = cache_dir() / "url_srt" / f"{safe_vid}.json"
        debug_log(f"bridge: video_url {vid} -> {url}" + (f" (direct media)" if media_url else ""))

        asr_dir = self._asr_model_dir()
        engine = "sensevoice" if asr_dir else "whisper"

        def save_srt_cache(segs, offset, complete):
            """Lưu lời đã tách sau mỗi đoạn: đóng clip giữa chừng, mở lại thì không phải tách lại từ đầu."""
            try:
                srt_cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = srt_cache.with_suffix(".tmp")
                tmp.write_text(json.dumps({"videoId": vid, "title": fallback_title, "complete": complete, "asr": engine,
                                           "offset": offset, "segs": list(segs),
                                           "srt": _segs_srt(list(segs), 1) if segs else ""}, ensure_ascii=False), "utf-8")
                tmp.replace(srt_cache)
            except OSError:
                pass

        def worker():
            resume_segs, resume_offset = None, 0.0
            try:
                if srt_cache.exists():
                    try:
                        cached = json.loads(srt_cache.read_text("utf-8"))
                        srt_text = cached.get("srt") or ""
                        if asr_dir and vid.startswith(("xhs_", "bili_")) and cached.get("asr") != engine:
                            srt_text = ""       # lời cũ do Whisper nghe, sai nhiều chữ Hán → nghe lại bằng SenseVoice
                            debug_log(f"video_url {vid}: bỏ lời cũ của Whisper, nghe lại bằng SenseVoice")
                        ext_title = cached.get("title") or ""
                        if srt_text:
                            def apply_cached():
                                if self.source != "chrome" or self.chrome_video_id != vid or self._url_token != token:
                                    return
                                self._fb_loading_vid = None
                                parsed = split_long_cues(parse_captions(srt_text))
                                if not parsed:
                                    self.status = f"Không tách được lời thoại từ video {site} này."
                                    self.changed.emit()
                                    return
                                self.video_language = None
                                cues = [Cue(i, a, b, t) for i, (a, b, t) in enumerate(parsed)]
                                self._load(cues, f"fb-{vid}", ext_title or fallback_title)
                                self.start_hold = True
                                # Facebook / Bilibili / RedNote: dịch xong lô đầu → tua về câu nói đầu, đọc từ đầu clip (như YouTube)
                                self.opening_rewound = False
                                self.reopened = True
                                self.hold_paused_at = None
                                st = self.bridge.last_state
                                if st and st["videoId"] == vid:
                                    self._handle_state(st)
                                self.changed.emit()

                            self.post(apply_cached)
                            if cached.get("complete", True):
                                return
                            # Lần trước tách lời chưa xong (đóng clip giữa chừng): nạp phần đã có, tách tiếp phần còn lại
                            resume_segs = cached.get("segs") or None
                            resume_offset = float(cached.get("offset") or 0.0)
                            debug_log(f"video_url {vid}: có sẵn {len(resume_segs or [])} đoạn lời, tách tiếp từ {resume_offset:.0f} s")
                    except (OSError, ValueError):
                        pass

                def on_chunk(chunk_srt: str, ext_title: str, is_final: bool, full_srt: str):
                    if is_final and full_srt:
                        try:
                            srt_cache.parent.mkdir(parents=True, exist_ok=True)
                            srt_cache.write_text(
                                json.dumps({"videoId": vid, "title": ext_title or fallback_title, "complete": True, "asr": engine,
                                            "srt": full_srt}, ensure_ascii=False),
                                "utf-8",
                            )
                        except OSError:
                            pass

                    def apply_chunk():
                        if self.source != "chrome" or self.chrome_video_id != vid or self._url_token != token:
                            return
                        if is_final:
                            self._fb_loading_vid = None
                            if not self.store:
                                self.status = f"Không tách được lời thoại từ video {site} này."
                            self.changed.emit()
                            return
                        parsed = split_long_cues(parse_captions(chunk_srt))
                        if not parsed:
                            return
                        new_cues = [Cue(0, a, b, t) for a, b, t in parsed]
                        # Đoạn đầu của video này → nạp mới. (Trước đây chỉ xét store is None: chuyển từ video
                        # Facebook sang Bilibili ở tab khác thì câu mới bị nối vào video cũ, video dừng chờ mãi.)
                        if self.store is None or self.store.video_id != f"fb-{vid}":
                            self.video_language = None
                            self._load(new_cues, f"fb-{vid}", ext_title or fallback_title)
                            self.start_hold = True
                            # Facebook / Bilibili / RedNote: dịch xong lô đầu → tua về câu nói đầu, đọc từ đầu clip (như YouTube)
                            self.opening_rewound = False
                            self.reopened = True
                            self.hold_paused_at = None
                            st = self.bridge.last_state
                            if st and st["videoId"] == vid:
                                self._handle_state(st)
                            self.changed.emit()
                        else:
                            for c in new_cues:
                                if c.state == PENDING and is_sound_tag(c.source):
                                    c.state = SKIPPED
                            with self.lock:
                                self._renumber(self.store.append_cues(new_cues))
                            self.cues_changed.emit()
                            if not self.is_translating:
                                self.start_translation()
                            self.changed.emit()

                    self.post(apply_chunk)

                stream_srt_from_url(
                    url,
                    on_chunk=on_chunk,
                    on_status=lambda msg: (debug_log(f"video_url {vid}: {msg}"), self.post(lambda m=msg: self._fb_status(vid, m))),
                    should_stop=lambda: self.source != "chrome" or self.chrome_video_id != vid or self._url_token != token,
                    media_url=media_url,
                    media_headers=media_headers,
                    resume_segs=resume_segs,
                    resume_offset=resume_offset,
                    on_progress=lambda segs, off: save_srt_cache(segs, off, False),
                    asr_model_dir=asr_dir,
                )
            except Exception as exc:
                err_msg = str(exc)
                debug_log(f"video_url {vid}: LỖI {type(exc).__name__}: {err_msg[:500]}")

                def apply_err():
                    if self.source == "chrome" and self.chrome_video_id == vid:
                        self._fb_loading_vid = None
                        if not self.store:
                            if "/login" in err_msg:
                                self.status = (f"{site} đòi đăng nhập khi tải audio. Hãy cho video phát vài giây "
                                               "rồi bấm Lồng tiếng lại (extension sẽ lấy thẳng luồng đang phát).")
                            else:
                                self.status = f"Lỗi tải/dịch {site}: {err_msg}"
                            self.changed.emit()

                self.post(apply_err)

        threading.Thread(target=worker, daemon=True).start()

    def _handle_video(self, v: dict):
        if self.source != "chrome":
            self.source = "chrome"
            self.changed.emit()
        if not v["cues"]:
            self._leave_chrome()
            self.source = "chrome"
            self.title = v["title"]
            self.status = "Video này không có phụ đề nên chưa lồng tiếng được."
            self.changed.emit()
            return
        lang = language_from_code(v["lang"]) or "auto"
        frags = [Fragment(a, b, t) for a, b, t in v["cues"]]
        cjk = is_cjk(lang)
        if v["kind"] == "asr" and is_line_level(frags, cjk):
            # Phụ đề tự sinh theo dòng (không có mốc từng từ): ghép lại câu bị YouTube cắt ngang khi xuống dòng.
            merged = merge_sentences(split_lines(frags, cjk), cjk, max_seconds=14, max_words=32)
        elif v["kind"] == "asr":
            merged = merge_sentences(frags, cjk)
        else:
            merged = merge_manual(frags, cjk)
        cues = [Cue(i, a, b, t) for i, (a, b, t) in enumerate(merged)]
        # Cùng video, cùng phụ đề (extension gửi lại khi nối lại): giữ nguyên, không dịch lại.
        if v["videoId"] == self.chrome_video_id and self.store and sum(not q.added for q in self.store.cues) == len(cues) and self.video_language == lang:
            return
        self.video_language = lang
        self.chrome_video_id = v["videoId"]
        debug_log(f"bridge: video {v['videoId']} {v['kind']} {v['lang']}: {len(v['cues'])} mẩu → {len(cues)} câu")
        self.page_url = v.get("url") or f"https://www.youtube.com/watch?v={v['videoId']}"
        self._load(cues, f"yt-{v['videoId']}-{v['lang']}-{v['kind']}", v["title"])
        self.start_hold = True
        self.opening_rewound = False
        self.hold_paused_at = None
        st = self.bridge.last_state   # vị trí video tới trước khi nạp xong → dùng luôn để dịch đúng chỗ đang xem
        if st and st["videoId"] == v["videoId"]:
            self._handle_state(st)
        kind = "Phụ đề tự sinh" if v["kind"] == "asr" else "Phụ đề"
        self.status = f"{kind}, {LANGUAGES[lang][0]}: {len(cues)} câu. " + self.status
        self.changed.emit()

    def _handle_state(self, st: dict):
        if self.source != "chrome" or st["videoId"] != self.chrome_video_id:
            return
        self.ad_showing = bool(st.get("adShowing"))
        if self.ad_showing:   # thời gian gửi kèm là của quảng cáo (0, 1, 2… giây), không phải của video
            self.clock.pause()
            return
        if self._want_time is not None and not self._reached_wanted(st):
            return
        if self.expect_playing is not None:
            if st["playing"] == self.expect_playing or time.monotonic() > self.expect_until:
                self.expect_playing = None
            else:
                return
        self.clock.sync(st["time"], st["playing"], st["rate"])

    def _reached_wanted(self, st: dict) -> bool:
        """Vừa bảo trang tua về đầu mà trang còn báo chỗ cũ: tin gửi trước khi kịp tua, hoặc RedNote bỏ qua lệnh.
        Bỏ qua tin đó và gửi lại lệnh tua; quá hạn thì đành theo vị trí thật của trang."""
        target, until, sent = self._want_time
        now = time.monotonic()
        if abs(st["time"] - target) <= 1.5 or now > until:
            if now > until:
                debug_log(f"trang không chịu tua về {target:.1f} s, đọc từ {st['time']:.1f} s")
            self._want_time = None
            return True
        if now - sent > 0.5:
            self._want_time = (target, until, now)
            self.bridge.send("seek", {"time": target})
        return False

    def _handle_gone(self, vid: str):
        if self.source != "chrome" or (vid and vid != self.chrome_video_id):
            return
        self._leave_chrome()
        self.status = "Đã dừng lồng tiếng (đóng tab hoặc chuyển video)."

    def _leave_chrome(self):
        self.generation += 1
        self._cancel_translation()
        self.scheduler.stop_voice()
        self._want_time = None
        self.scheduler.store = None
        self.clock.set(self.clock.time(), False, self.clock.rate)
        self.chrome_video_id = None
        self.ad_showing = False
        self._fb_loading_vid = None
        self.start_hold = False
        self.hold_paused_at = None
        self._unduck(0)
        self.source = "manual"
        self.changed.emit()

    # ================================================================ hạ tiếng video gốc
    def _duck(self):
        self._unduck_token += 1   # huỷ lần trả tiếng đang hẹn
        if self.source != "chrome" or self.ducked:
            return
        self.ducked = True
        self.duck_count += 1
        self.sent_duck_volume = self.s.duck_volume
        self.bridge.send("duck", {"volume": self.s.duck_volume})

    def _unduck(self, delay: float):
        self._unduck_token += 1
        if not self.ducked:
            return
        tok = self._unduck_token

        def run():
            if tok != self._unduck_token or not self.ducked or self.speaking_index is not None:
                return
            if self.s.duck_always and self.source == "chrome" and self.chrome_video_id:
                return      # giữ nhỏ suốt; rời video (_leave_chrome) mới trả tiếng
            self.ducked = False
            self.bridge.send("unduck")
        if delay <= 0:
            run()
        else:
            QTimer.singleShot(int(delay * 1000), run)

    # ================================================================ tải video
    @property
    def can_download(self) -> bool:
        return bool(self.page_url) and self.store is not None

    def download_video(self):
        """Tải video đang lồng tiếng về data\\downloads, kèm phụ đề tiếng Việt (.vi.srt + gắn vào file)."""
        if self.downloading:
            self._dl_cancel.set()
            self.status = "Đang huỷ tải video…"
            return
        if not self.can_download:
            self.status = "Chỉ tải được video đang lồng tiếng từ trình duyệt."
            return
        url, store = self.page_url, self.store
        out_dir = self.s.data / "downloads"
        self.downloading, self._dl_cancel = True, threading.Event()
        cancel = self._dl_cancel
        self.changed.emit()
        missing = len(store) - store.translated_count

        def run():
            msg, path = "", None
            try:
                path = downloader.download(url, out_dir, self.set_status, cancel)
                srt = store.export_srt(only_translated=True)   # lấy bản dịch mới nhất (vẫn dịch tiếp trong lúc tải)
                if any(c.translation for c in store.cues):
                    downloader.attach_srt(path, srt, self.set_status)
                left = len(store) - store.translated_count
                msg = f"Đã tải xong: {path.name}" + (f" (phụ đề còn thiếu {left} câu chưa dịch)" if left else "")
                debug_log(f"tải video: {url} → {path}")
            except downloader.DownloadError as e:
                msg = f"Không tải được video: {e}"
                debug_log(f"tải video lỗi: {url}: {e}")
            except Exception as e:   # noqa: BLE001
                msg = f"Không tải được video: {e}"
                debug_log(f"tải video lỗi: {url}: {type(e).__name__}: {e}")

            def done():
                self.downloading = False
                self.status = msg
                self.changed.emit()
                if path is not None:
                    downloader.reveal(path)
            self.post(done)

        if missing and self.s.translate_full:
            self.status = f"Bắt đầu tải video (đang dịch nốt {missing} câu để phụ đề đủ)…"
        threading.Thread(target=run, daemon=True).start()

    def _speaking_changed(self, i):
        self.speaking_index = i
        self._send_line(i)
        if i is not None:
            self._duck()
        else:
            self._unduck(self._unduck_delay())

    UNDUCK_BRIDGE = 2.5   # câu kế bắt đầu trong chừng này giây → giữ tiếng gốc nhỏ, không bật lên rồi lại hạ

    def _unduck_delay(self) -> float:
        """Đọc xong một câu: câu kế sắp tới thì đừng trả tiếng video gốc (trước đây tiếng gốc bật to ~0,3 s rồi
        lại hạ xuống giữa mọi câu → nghe giật cục). Khoảng lặng dài mới trả tiếng."""
        st = self.store
        if not st:
            return 0.3
        t = self.clock.time()
        k = st.index_at_or_after(t)
        while k < len(st) and self._no_voice_needed(k, st, t):
            k += 1
        if k >= len(st):
            return 0.3
        gap = (st[k].start - t) / max(self.clock.rate, 0.1)
        return gap + 0.4 if gap < self.UNDUCK_BRIDGE else 0.3

    def _send_line(self, i):
        """Báo extension câu đang đọc (hiện thành phụ đề tiếng Việt trên video); i=None: đang im lặng."""
        if self.source != "chrome":
            return
        st = self.store
        if i is None or not st or i >= len(st):
            self.bridge.send("line", {"index": None, "text": "", "videoId": self.chrome_video_id})
            return
        c = st[i]
        self.bridge.send("line", {"index": i, "text": self.display_text(c) or "", "source": c.source,
                                  "start": c.start, "end": c.end, "videoId": self.chrome_video_id})

    def _cue_started(self, i, planned, actual):
        lag = (actual - planned) / max(0.25, self.clock.rate) + self.player.output_latency
        self.lags.append(lag)
        self._update_lag()
        self.prefetch()

    def _cue_missed(self, _i):
        self.missed += 1
        self._update_lag()

    def _update_lag(self):
        if not self.lags and not self.missed:
            self.lag_text = ""
            return
        a = [abs(x) for x in self.lags]
        mean = sum(a) / len(a) if a else 0
        self.lag_text = (f"Lệch giờ đọc: TB {mean * 1000:.0f} ms · tối đa {max(a, default=0) * 1000:.0f} ms · {len(a)} câu"
                         + (f" · bỏ {self.missed} câu" if self.missed else ""))

    def shutdown(self):
        self._cancel_translation()
        self._unduck(0)
        self.bridge.stop()
        for v in (self.piper, self.vieneu, self.remote_synth):
            v.close()
        self.link.close()
        LLAMA.stop()

    # ================================================================ máy ngoài (TA-LiveSub Server)
    def _link_state_bg(self, state: str, info: dict):
        """Gọi từ luồng kết nối → chuyển về luồng giao diện."""
        self.post(lambda: self._link_state(state))

    def _link_state(self, state: str):
        self.link_state = state
        link, s = self.link, self.s
        if state == "connected" and link.welcome and s.remote_cache_key != link.cache_key():
            s.remote_cache_key = link.cache_key()   # nhớ model server dùng → lần sau mở app khoá cache đúng ngay
        sig = link.signature()
        if sig != self._link_sig and s.compute == "remote":
            self._link_sig = sig
            self.apply_settings()   # giọng / bộ dịch máy ngoài vừa có hoặc vừa mất → chọn lại, làm lại giọng
        self.link_changed.emit()
