"""Đồng hồ vị trí video và bộ lịch đọc: tới đầu câu thì phát giọng đã tổng hợp sẵn, co giãn tốc độ cho vừa khe,
cắt khi chồng câu sau, xử lý tua / dừng / đổi tốc độ. Port từ DubPlanner.swift (DubClock) và DubScheduler.swift.

Mọi hàm chạy trên luồng giao diện; `tick()` được gọi mỗi ~10 ms.
"""
import math
import time

from .cues import SKIPPED

MAX_SPEED = 1.3   # quá ×1,3 giọng nghe vội


FIT_SPEED = 1.6   # câu người dùng tự kéo ngắn: chấp nhận đọc nhanh hơn để vừa khối


def plan_speed(voice_seconds: float, slot: float, base: float, top: float = MAX_SPEED) -> float:
    need = voice_seconds / max(0.3, slot + 0.3)
    return min(max(need, base), max(base, top))


def voice_slot(cue, stop_at: float) -> tuple[float, float]:
    """(số giây video dành cho giọng, tốc độ tối đa). Bình thường được đọc tràn tới câu sau; câu người dùng đã kéo
    dài / ngắn thì giữ đúng khối họ đặt."""
    if cue.fit:
        return max(0.3, min(cue.duration, stop_at - cue.start) - 0.3), FIT_SPEED
    if math.isfinite(stop_at):
        return max(cue.duration, stop_at - cue.start), MAX_SPEED
    return cue.duration + 1.5, MAX_SPEED


def hard_stop(cues, i: int) -> float:
    """Giây video mà giọng câu i phải dừng nếu đọc chưa xong: đầu câu kế tiếp (bỏ qua câu không đọc)."""
    j = i + 1
    while j < len(cues) and cues[j].state == SKIPPED:
        j += 1
    return cues[j].start if j < len(cues) else math.inf


class DubClock:
    """Nhận mốc (time, playing, rate) từ extension (~4 lần/giây) rồi tự cộng giữa hai lần báo."""

    def __init__(self):
        self.anchor_time = 0.0
        self.anchor_host = time.monotonic()
        self.playing = False
        self.rate = 1.0

    @staticmethod
    def now() -> float:
        return time.monotonic()

    def time(self, host: float | None = None) -> float:
        host = time.monotonic() if host is None else host
        return self.anchor_time + (host - self.anchor_host) * self.rate if self.playing else self.anchor_time

    def set(self, t: float, playing: bool, rate: float, host: float | None = None):
        self.anchor_time = t
        self.anchor_host = time.monotonic() if host is None else host
        self.playing = playing
        self.rate = rate

    def sync(self, t: float, playing: bool, rate: float, tolerance: float = 0.08) -> bool:
        """Lệch nhỏ do đường truyền thì bỏ qua cho đồng hồ chạy mượt; đổi trạng thái / lệch nhiều thì đặt lại."""
        host = time.monotonic()
        if playing != self.playing or abs(rate - self.rate) > 0.001 or abs(self.time(host) - t) > tolerance:
            self.set(t, playing, rate, host)
            return True
        return False

    def play(self):
        self.set(self.time(), True, self.rate)

    def pause(self):
        self.set(self.time(), False, self.rate)

    def seek(self, t: float):
        self.set(max(0.0, t), self.playing, self.rate)

    def set_rate(self, r: float):
        self.set(self.time(), self.playing, r)


class DubScheduler:
    MAX_WAIT = 1.0          # tới lúc đọc mà giọng chưa có: chờ tối đa chừng này giây video rồi bỏ câu
    SEEK_THRESHOLD = 1.5    # nhảy giờ quá chừng này → coi là tua
    DUCK_LEAD = 0.15        # hạ tiếng video gốc trước khi đọc
    FINISH_GRACE = 0.6      # câu trước còn ≤ chừng này giây là xong → cho đọc nốt
    REPEAT = 0.12           # đọc nốt câu bị dừng: lùi lại chừng này giây cho khỏi hụt âm
    CUT_FADE = 0.15         # cắt câu đang đọc thì nhỏ dần trong chừng này giây

    def __init__(self, clock: DubClock, player, log=print):
        self.clock = clock
        self.player = player
        self.log = log
        self.store = None
        self.clip_for = lambda i: None
        self.on_speaking = lambda i: None
        self.on_will_speak = lambda: None
        self.on_seek = lambda t: None
        self.on_started = lambda i, planned, actual: None
        self.on_missed = lambda i: None
        self.pause_video = lambda: None
        self.resume_video = lambda: None
        self.base_speed = 1.0
        self.volume = 1.0
        self.overflow = "trim"
        self.next_index = 0
        self.speaking = None
        self._paused_for_voice = False
        self._letting_finish = False
        self._current = None        # (câu, giọng, tốc độ) đang phát
        self._unfinished = None     # (câu, giọng, tốc độ, số giây chưa đọc, giờ video) khi bị dừng giữa câu
        self._turn = None
        self._last_t = 0.0
        self._last_host = time.monotonic()

    def set_volume(self, v: float):
        if v != self.volume:
            self.volume = v
            self.player.set_volume(v)

    def resync(self):
        t = self.clock.time()
        self._unfinished = None     # đã tua / đổi video: không đọc nốt câu cũ
        self.stop_voice()
        s = self.store
        self.next_index = s.index_at_or_after(t) if s else 0
        if s and self.next_index < len(s) and s[self.next_index].start < t - self.MAX_WAIT:
            self.next_index += 1   # đang ở giữa câu: đọc từ câu sau
        self._last_t, self._last_host = t, time.monotonic()

    def reindex(self, moved: dict[int, int]):
        """Người dùng vừa thêm / bớt / dời câu: đổi các số câu đang giữ, tính lại câu sắp đọc. Câu đang đọc thì đọc tiếp."""
        s, t = self.store, self.clock.time()
        if s is None:
            return
        waiting = moved.get(self.next_index)
        for name in ("_current", "_unfinished"):
            held = getattr(self, name)
            if held is not None:
                setattr(self, name, (moved[held[0]], *held[1:]) if held[0] in moved else None)
        if self.speaking is not None:
            if self.speaking in moved:
                self._set_speaking(moved[self.speaking])
            else:
                self.stop_voice()
        i = next((k for k, c in enumerate(s.cues) if c.start > t - 0.001), len(s))
        if waiting is not None and waiting < i and s[waiting].start > t - self.MAX_WAIT:
            i = waiting            # đang tới lượt mà chưa có giọng: vẫn chờ
        self.next_index = i + 1 if i == self.speaking else i

    def stop_voice(self):
        self._paused_for_voice = False
        if self.player.is_playing:
            self.player.stop()
        self._set_speaking(None)

    def _set_speaking(self, i):
        if self.speaking != i:
            self.speaking = i
            self.on_speaking(i)

    def tick(self):
        s = self.store
        if not s:
            return
        host = time.monotonic()
        t = self.clock.time(host)
        expected = self._last_t + ((host - self._last_host) * self.clock.rate if self.clock.playing else 0)
        jumped = abs(t - expected) > self.SEEK_THRESHOLD
        self._last_t, self._last_host = t, host
        if jumped:
            self.log(f"scheduler: tua {expected:.1f} → {t:.1f}")
            self.resync()
            self.on_seek(t)
            return
        if not self.clock.playing:
            if not self._paused_for_voice and self.speaking is not None:
                left = self.player.remaining if self.player.is_playing and not self.player.fading else 0.0
                if left > 0.2 and self._current is not None and self._current[0] == self.speaking:
                    self._unfinished = (*self._current, left, t)
                self.stop_voice()
            return
        if self._unfinished is not None:
            (i, clip, speed, left, at), self._unfinished = self._unfinished, None
            if abs(t - at) < 1.0 and i < len(s) and s[i].state != SKIPPED and not self.player.is_playing:
                self._speak(i, clip, speed, left + self.REPEAT)
                self.log(f"scheduler: đọc nốt câu {i} lúc {t:.3f} (còn {left:.2f} s)")
                return

        p = self.player
        if not p.is_playing:
            self._letting_finish = False
        # Câu đang đọc chồng sang câu sau → đọc nốt nếu sắp xong, không thì nhỏ dần rồi cắt (hoặc dừng video chờ).
        if self.speaking is not None and p.is_playing and not self._letting_finish and not p.fading:
            stop_at = hard_stop(s.cues, self.speaking)
            if t >= stop_at - (p.output_latency + self.CUT_FADE) * self.clock.rate:
                if self.overflow == "trim":
                    if p.remaining <= self.FINISH_GRACE + self.CUT_FADE:
                        self._letting_finish = True
                    else:
                        self.log(f"scheduler: cắt câu {self.speaking} (chồng câu sau)")
                        p.stop(fade=self.CUT_FADE)
                elif not self._paused_for_voice:
                    self._paused_for_voice = True
                    self.pause_video()
                    return

        lead = p.output_latency * self.clock.rate
        # Hạ tiếng video gốc trước khi đọc ~150 ms.
        if not p.is_playing:
            for j in range(self.next_index, min(self.next_index + 3, len(s))):
                if s[j].state != SKIPPED:
                    if (s[j].start - self.DUCK_LEAD * self.clock.rate <= t < s[j].start + self.MAX_WAIT
                            and self.clip_for(j) is not None):
                        self.on_will_speak()
                    break
        while self.next_index < len(s):
            cue = s[self.next_index]
            if cue.state == SKIPPED or (cue.is_translated and not cue.translation):
                self.next_index += 1
                continue
            if cue.start - lead > t:
                break
            if p.is_playing and (self._letting_finish or p.fading):
                break   # câu trước đang đọc nốt / nhỏ dần: chờ, không bỏ câu này vì trễ
            clip = self.clip_for(self.next_index)
            if clip is not None:
                self._play(self.next_index, cue, clip, t)
                self.next_index += 1
                break
            if t > cue.start + min(self.MAX_WAIT, cue.duration * 0.5):
                self.log(f"scheduler: bỏ câu {self.next_index} (chưa có giọng)")
                self.on_missed(self.next_index)
                self.next_index += 1
                continue
            break

    def planned_speed(self, i: int, clip) -> float:
        """Tốc độ dự kiến khi đọc đúng giờ (để làm sẵn bản co giãn ngay khi tổng hợp xong)."""
        s = self.store
        rate = max(0.25, self.clock.rate)
        stop_at = hard_stop(s.cues, i)
        cue = s[i]
        slot, top = voice_slot(cue, stop_at)
        return plan_speed(clip.duration, max(0.3, slot / rate), self.base_speed, top)

    def _play(self, i, cue, clip, t):
        rate = max(0.25, self.clock.rate)
        stop_at = hard_stop(self.store.cues, i)
        slot, top = voice_slot(cue, stop_at)
        late = max(0.0, t - cue.start) / rate   # vào trễ (câu trước đọc nốt) → đọc nhanh hơn chút cho kịp
        speed = plan_speed(clip.duration, max(0.3, slot / rate - late), self.base_speed, top)
        self.on_started(i, cue.start, t)
        self._speak(i, clip, speed)
        self.log(f"scheduler: đọc câu {i} lúc {t:.3f} (đặt {cue.start:.3f}), giọng {clip.duration:.2f} s, ×{speed:.2f}")

    def _speak(self, i, clip, speed, last_seconds=None):
        self._letting_finish = False
        if self.player.is_playing:
            self.player.stop()
        self._paused_for_voice = False
        self._current = (i, clip, speed)
        self._set_speaking(i)
        turn = self._turn = object()       # không so bằng số câu: số có thể đổi khi người dùng dời câu

        def done():
            if self._turn is turn:
                self._set_speaking(None)
            if self._paused_for_voice:
                self._paused_for_voice = False
                self.resume_video()
        self.player.play(clip, speed, self.volume, done, last_seconds)
