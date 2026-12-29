"""Xuất video lồng tiếng hoàn chỉnh mà không cần phát / quay màn hình:

    tải video → chờ dịch xong → tạo giọng từng câu → trộn với tiếng gốc (tự nhỏ lại khi đọc) → ghép vào hình.

Phụ đề vẽ thẳng vào hình theo chuẩn ở sub_style.py (phải nén lại hình). Chọn phụ đề bật / tắt được mà không có đoạn Đỏ
thì hình được chép nguyên, xuất rất nhanh. Mọi việc nặng chạy ở một luồng nền; trạng thái
của Controller chỉ được đọc trên luồng giao diện (qua `_ask`). Dữ liệu tạm nằm trong data\\cache\\export, xong là xoá.
"""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from . import downloader, sub_style
from .batch_export import sanitize_filename
from .controller import debug_log
from .cues import PENDING, SKIPPED, Cue, CueStore
from .resources import path as resource_path
from .scheduler import plan_speed, voice_slot
from .video_editor_tab import Jobs, export_clean_video, has_filter, _find_bin

SR = 48_000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LEAD = 0.15              # hạ tiếng gốc trước khi đọc (giống lúc xem trực tiếp)
BRIDGE = 2.5             # hai câu cách nhau ít hơn chừng này giây → giữ tiếng gốc nhỏ
RAMP = 0.25              # thời gian hạ / trả tiếng gốc
FADE = 0.15              # câu quá dài bị cắt thì nhỏ dần
OVERRUN = 0.6            # được đọc lấn sang câu sau tối đa chừng này rồi mới cắt
VOICE_TIMEOUT = 120


class ExportError(Exception):
    pass


class Cancelled(Exception):
    pass


# ======================================================================= phần tính toán (không đụng Qt, dễ kiểm thử)

def green_ranges(segments, duration: float) -> list[tuple[float, float]]:
    """Các đoạn Xanh theo giây, đã gộp đoạn liền nhau."""
    out: list[list[float]] = []
    for s, e, keep in segments:
        if not keep:
            continue
        a, b = s * duration, e * duration
        if out and a - out[-1][1] < 0.01:
            out[-1][1] = b
        else:
            out.append([a, b])
    return [(a, b) for a, b in out if b - a >= 0.1]


def place_voice(pcm: np.ndarray, start: float, next_start: float | None, busy_until: float) -> tuple[float, np.ndarray]:
    """Đặt một câu lên trục thời gian. Câu trước đọc lấn thì câu này lùi lại; quá dài so với câu sau thì cắt, nhỏ dần."""
    at = max(start, busy_until)
    if next_start is not None:
        room = int((next_start + OVERRUN - at) * SR)
        if room < len(pcm):
            pcm = pcm[:max(0, room)].copy()
            k = min(len(pcm), int(FADE * SR))
            if k:
                pcm[-k:] *= np.linspace(1, 0, k, dtype=np.float32)
    return at, pcm


def duck_ranges(voices: list[tuple[float, float]], always: bool, total: float) -> list[tuple[float, float]]:
    """Các khoảng (giây) tiếng gốc phải nhỏ lại."""
    if always:
        return [(0.0, total)]
    out: list[list[float]] = []
    for a, b in voices:
        a -= LEAD
        if out and a - out[-1][1] < BRIDGE:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def gain_curve(ranges: list[tuple[float, float]], level: float, first: int, count: int) -> np.ndarray:
    """Hệ số âm lượng tiếng gốc cho `count` mẫu kể từ mẫu `first`."""
    t0, t1 = first / SR, (first + count) / SR
    xs, ys = [], []
    for a, b in ranges:
        if b + RAMP < t0 or a - RAMP > t1:
            continue
        xs += [a - RAMP, a, b, b + RAMP]
        ys += [1.0, level, level, 1.0]
    if not xs:
        return np.ones(count, dtype=np.float32)
    t = np.arange(count, dtype=np.float64) / SR + t0
    return np.interp(t, xs, ys, left=1.0, right=1.0).astype(np.float32)


def shift_cues(cues: list[Cue], keep: list[tuple[float, float]]) -> list[Cue]:
    """Dời giờ phụ đề cho khớp video đã bỏ các đoạn Đỏ."""
    out, offset = [], 0.0
    for a, b in keep:
        for c in cues:
            s, e = max(c.start, a), min(c.end, b)
            if e - s > 0.2:
                out.append(Cue(len(out), s - a + offset, e - a + offset, c.source, c.translation, c.state))
        offset += b - a
    return out


# ======================================================================= bộ xuất

class DubExporter:
    def __init__(self, controller, out_dir: Path):
        self.c = controller
        self.out_dir = Path(out_dir)
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._procs: set[subprocess.Popen] = set()
        self._jobs = Jobs()

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def cancel(self):
        self._cancel.set()
        self._jobs.kill_all()
        for p in list(self._procs):
            try:
                p.kill()
            except OSError:
                pass

    def shutdown(self):
        self.cancel()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def start(self, segments, preview: Path | None, on_progress, on_done):
        """Gọi trên luồng giao diện. on_progress(%, chữ) và on_done(đường dẫn | None, thông báo) cũng về luồng này."""
        c = self.c
        if self.is_running:
            return
        if c.store is None or not c.cues:
            raise ExportError("Chưa có video nào đang lồng tiếng.")
        if not c.page_url:
            raise ExportError("Cần video mở từ trình duyệt (phụ đề dán tay thì không có video để ghép).")
        self._cancel.clear()
        self._jobs = Jobs()
        self.on_progress, self.on_done = on_progress, on_done
        self.store, self.video_id, self.url = c.store, c.chrome_video_id or "", c.page_url
        self.media, self.title = c.media, c.title
        self.segments = [list(s) for s in segments]
        self.seg_duration = c.duration
        self.preview = preview
        self.voice_volume, self.duck = c.s.volume, c.s.duck_volume
        self.duck_always, self.speed = c.s.duck_always, c.s.speed
        self.sub_style, self.matte = c.s.sub_style, c.s.matte
        self.sub_scale = sub_style.SIZES.get(c.s.sub_size, sub_style.SIZES["vua"])[1]
        self.spoken: dict[int, tuple[float, float]] = {}      # câu → lúc giọng thật sự đọc, để chữ khớp giọng
        self._sub_note = ""
        self.tidy = c.s.export_tidy
        sub_style.ensure_font()
        c.translate_everything = True          # dịch hết cả video ngay, không chờ xem tới đâu dịch tới đó
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ tiện ích
    def _ask(self, fn, timeout: float = 30):
        """Chạy fn trên luồng giao diện và lấy kết quả (Controller không an toàn khi đọc từ luồng khác)."""
        box: queue.Queue = queue.Queue(1)

        def call():
            try:
                box.put((fn(), None))
            except Exception as e:   # noqa: BLE001
                box.put((None, e))
        self.c.post(call)
        end = time.monotonic() + timeout
        while True:
            self._check()
            try:
                value, error = box.get(timeout=0.2)
            except queue.Empty:
                if time.monotonic() > end:
                    raise ExportError("Giao diện không phản hồi.") from None
                continue
            if error:
                raise error
            return value

    def _check(self):
        if self._cancel.is_set():
            raise Cancelled

    def _say(self, pct: float, text: str):
        p = int(max(0, min(100, pct)))
        self.c.post(lambda: self.on_progress(p, text))

    # ------------------------------------------------------------------ các bước
    def _run(self):
        out, msg, t0 = None, "", time.monotonic()
        work = None
        try:
            root = Path(self.c.s.data) / "cache" / "export"
            root.mkdir(parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix="job-", dir=root))
            src, note = self._get_video(work)
            self._wait_translated()
            times = [f"video {time.monotonic() - t0:.0f}s"]
            t = time.monotonic()
            voices = self._make_voices(work / "voice.raw")
            times.append(f"giọng {time.monotonic() - t:.0f}s")
            t = time.monotonic()
            out = self._mux(src, work, voices)
            times.append(f"ghép {time.monotonic() - t:.0f}s")
            took = time.monotonic() - t0
            debug_log(f"xuất lồng tiếng: {out.name} · {' · '.join(times)}")
            msg = (f"✅ Đã xuất video lồng tiếng: {out.name} ({out.stat().st_size / 1048576:.0f} MB, "
                   f"mất {int(took) // 60}:{int(took) % 60:02d}){note}{self._sub_note}")
        except Cancelled:
            out, msg = None, "Đã huỷ xuất video lồng tiếng."
        except Exception as e:   # noqa: BLE001
            if self._cancel.is_set():
                out, msg = None, "Đã huỷ xuất video lồng tiếng."
            else:
                out, msg = None, f"Không xuất được video lồng tiếng: {e}"
                debug_log(f"xuất lồng tiếng lỗi: {type(e).__name__}: {e}")
        finally:
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)

        def finish():
            self.c.translate_everything = False
            self.on_done(out, msg)
        self.c.post(finish)

    def _get_video(self, work: Path) -> tuple[Path, str]:
        """(file video, ghi chú). RedNote: bản xem trước đã là file gốc. Trang khác: tải bản đẹp nhất tới 1080p."""
        have_preview = self.preview is not None and self.preview.is_file() and self.preview.stat().st_size > 50_000
        if self.video_id.startswith("xhs_"):
            if have_preview:
                return self.preview, ""
            if not self.media[0]:
                raise ExportError("RedNote chưa gửi link video. Phát video vài giây rồi bấm Lồng tiếng lại.")
            return downloader.download(self.media[0], work, lambda m: self._say(5, m), self._cancel,
                                       headers=self.media[1]), ""
        downloads = Path(self.c.s.data) / "downloads"
        # Dọn sau khi xuất: tải vào thư mục tạm, xong việc là mất cùng thư mục. Video người dùng đã tự bấm Tải thì dùng
        # lại và để nguyên.
        folder = downloads if not self.tidy or self._downloaded_before(downloads) else work
        try:
            return downloader.download(self.url, folder, lambda m: self._say(5, m),
                                       self._cancel), ""
        except downloader.DownloadError as e:
            self._check()
            if have_preview:
                debug_log(f"xuất lồng tiếng: không tải được bản đẹp ({e}), dùng bản xem trước")
                return self.preview, " · dùng bản 360p vì không tải được bản nét"
            raise ExportError(str(e)) from None

    def _downloaded_before(self, folder: Path) -> bool:
        vid = self.video_id.split("_", 1)[1] if self.video_id.startswith(("fb_", "bili_")) else self.video_id
        return bool(vid) and any(p.stem.endswith(f"[{vid}]") for p in folder.glob("*.mp4"))

    def _is_kept(self, cue: Cue) -> bool:
        r = cue.start / max(1.0, self.seg_duration)
        return next((bool(k) for s, e, k in self.segments if s <= r < e), True)

    def _wait_translated(self):
        def look():
            c = self.c
            listening = c._fb_loading_vid is not None and c._fb_loading_vid == self.video_id
            pending = sum(1 for q in self.store.cues if q.state == PENDING and self._is_kept(q))
            if pending and c.store is self.store and not c.is_translating:
                c.start_translation()
            return listening, pending, len(self.store), c.store is self.store
        best, moved = None, time.monotonic()
        while True:
            listening, pending, total, same = self._ask(look)
            if not listening and not pending:
                return
            if not same:
                raise ExportError("đã chuyển sang video khác khi chưa dịch xong. Để nguyên video tới khi dịch xong nhé.")
            if (total, pending) != best:
                best, moved = (total, pending), time.monotonic()
            elif time.monotonic() - moved > 240:
                raise ExportError("bộ dịch đứng yên quá lâu.")
            self._say(10 + 20 * (1 - pending / max(1, total)),
                      f"đang nghe lời ({total} câu)" if listening else f"chờ dịch còn {pending}/{total} câu")
            self._cancel.wait(0.5)

    def _make_voices(self, raw: Path) -> list[tuple[float, float]]:
        """Tạo giọng, ghi nối nhau vào `raw` (int16 mono 48 kHz, đúng vị trí). Trả về các khoảng có giọng (giây)."""
        cues = [q for q in self.store.cues if q.state != SKIPPED and self._is_kept(q)]
        jobs = self._ask(lambda: [(q, self.c.speech_text(q), self.c.valid_clip(q.id) if self.c.store is self.store else None)
                                  for q in cues])
        jobs = [j for j in jobs if j[1]]
        if not jobs:
            raise ExportError("không có câu nào để đọc.")
        synth = self._ask(lambda: self.c.current_synth)
        spans: list[tuple[float, float]] = []
        written, busy, failed = 0, 0.0, 0
        with open(raw, "wb") as f:
            for n, (cue, text, clip) in enumerate(jobs):
                self._say(30 + 55 * n / len(jobs), f"đang tạo giọng {n + 1}/{len(jobs)}")
                clip = clip or self._speak(synth, text)
                if clip is None:
                    failed += 1
                    if failed > max(3, len(jobs) // 5):
                        raise ExportError("bộ đọc lỗi quá nhiều câu.")
                    continue
                nxt = jobs[n + 1][0].start if n + 1 < len(jobs) else None
                slot, top = voice_slot(cue, nxt if nxt is not None else float("inf"))
                late = max(0.0, busy - cue.start)
                speed = plan_speed(clip.duration, max(0.3, slot - late), self.speed, top)
                at, pcm = place_voice(clip.at_rate(speed), cue.start, nxt, busy)
                if not len(pcm):
                    continue
                first = int(at * SR)
                f.seek(first * 2)      # chỗ nhảy qua tự là số 0 = im lặng
                f.write((np.clip(pcm * self.voice_volume, -1, 1) * 32767).astype("<i2").tobytes())
                written = first + len(pcm)
                busy = written / SR
                spans.append((at, busy))
                self.spoken[id(cue)] = (at, busy)
        if not spans:
            raise ExportError("bộ đọc không tạo được giọng nào.")
        if failed:
            debug_log(f"xuất lồng tiếng: {failed}/{len(jobs)} câu không tạo được giọng")
        return spans

    def _speak(self, synth, text: str):
        for _ in range(2):
            box: queue.Queue = queue.Queue(1)
            synth.synthesize(text, box.put)
            end = time.monotonic() + VOICE_TIMEOUT
            while time.monotonic() < end:
                self._check()
                try:
                    clip = box.get(timeout=0.2)
                except queue.Empty:
                    continue
                if clip is not None:
                    return clip
                break
        return None

    def _popen(self, cmd, **kw) -> subprocess.Popen:
        self._check()
        p = subprocess.Popen(cmd, creationflags=NO_WINDOW, stderr=subprocess.DEVNULL, **kw)
        self._procs.add(p)
        return p

    def _frame_size(self, src: Path) -> tuple[int, int]:
        """Cỡ khung hình lúc hiện ra (video điện thoại quay dọc hay lưu ngang kèm cờ xoay: lấy theo khung giải mã)."""
        r = subprocess.run([_find_bin("ffmpeg"), "-v", "error", "-i", str(src), "-map", "0:v:0", "-frames:v", "1", "-f", "image2pipe",
                            "-c:v", "ppm", "-"], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        try:
            w, h = r.stdout[:40].split()[1:3]
            return int(w), int(h)
        except ValueError:
            raise ExportError("không đọc được cỡ khung hình.") from None

    def _write_subs(self, work: Path, video: Path, cues: list[Cue], keep) -> str:
        """Viết phụ đề .ass + chép font vào thư mục tạm. Trả về bộ lọc ffmpeg (đường dẫn tương đối theo thư mục đó)."""
        w, h = self._frame_size(video)
        items = [(*self.spoken.get(id(q), (q.start, q.end)), q.translation) for q in cues]
        events = [Cue(i, s, e, "", "\n".join(lines)) for i, (s, e, lines) in
                  enumerate(sub_style.timed_chunks(items, w, h, self.sub_scale))]
        if keep is not None:
            events = shift_cues(events, keep)
        text = sub_style.build_ass([(q.start, q.end, q.translation.split("\n")) for q in events], w, h,
                                   self.sub_style, self.sub_scale, self.matte)
        (work / "sub.ass").write_text(text, "utf-8")
        (work / "fonts").mkdir(exist_ok=True)
        shutil.copyfile(resource_path("fonts", sub_style.FONT_FILE), work / "fonts" / sub_style.FONT_FILE)
        return "ass=sub.ass:fontsdir=fonts"

    def _probe(self, src: Path) -> tuple[float, bool]:
        r = subprocess.run([_find_bin("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                            "-of", "default=noprint_wrappers=1", str(src)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30, creationflags=NO_WINDOW)
        info = r.stdout
        dur = next((float(x.split("=")[1]) for x in info.splitlines() if x.startswith("duration=") and "N/A" not in x), 0.0)
        if dur <= 0 or "codec_type=video" not in info:
            raise ExportError("file video tải về không đọc được.")
        return dur, "codec_type=audio" in info

    def _mux(self, src: Path, work: Path, spans) -> Path:
        ffmpeg = _find_bin("ffmpeg")
        total, has_audio = self._probe(src)
        mixed = work / "mixed.mp4"
        self._say(86, "đang trộn tiếng")
        self._mix(ffmpeg, src, mixed, work / "voice.raw", duck_ranges(spans, self.duck_always, total), total, has_audio)
        cues = [q for q in self.store.cues if q.state != SKIPPED and q.translation]
        burn, keep = self.sub_style != sub_style.SOFT and bool(cues), None
        if burn and not has_filter(ffmpeg, "ass"):
            burn, self._sub_note = False, " · bản ffmpeg này không vẽ được chữ nên phụ đề để dạng bật / tắt"
        if any(not k for *_, k in self.segments):
            keep = green_ranges(self.segments, self.seg_duration)
            if keep and self.segments[-1][2]:
                keep[-1] = (keep[-1][0], total)      # thanh thời gian dừng ở câu cuối, video còn dài hơn
            keep = [(a, min(b, total)) for a, b in keep if a < total]
        filters = [sub_style.matte_filter(*self._frame_size(mixed), self.matte)] if self.matte else []
        if keep is not None or burn or any(filters):   # cắt đoạn Đỏ, viền đen và vẽ chữ trong cùng một lần nén: nhanh hơn, hình không xuống cấp hai lần
            if burn:
                filters.append(self._write_subs(work, mixed, cues, keep))      # sau viền: chữ nằm trên nền đen
            what = "vẽ phụ đề" if burn else "cắt bỏ đoạn Đỏ" if keep is not None else "vẽ viền"
            done = work / "done.mp4"
            export_clean_video(mixed.resolve(), keep, done.resolve(), ffmpeg, _find_bin("ffprobe"), jobs=self._jobs,
                               on_progress=lambda p: self._say(88 + p * 0.1, f"đang {what} {p}%"),
                               video_filter=",".join(f for f in filters if f), cwd=work)
            mixed = done
            if keep is not None:
                cues = shift_cues(cues, keep)
        self._check()
        self._say(98, "đang hoàn tất")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        title = " ".join(sanitize_filename(self.title, "video").replace("#", " ").split())[:80]
        name = f"{title}_{time.strftime('%Y%m%d_%H%M%S')}_longtieng"
        final = work / f"{name}.mp4"
        os.replace(mixed, final)
        if not burn:
            downloader.attach_srt(final, CueStore("x", "x", cues).export_srt(only_translated=True), lambda _m: None)
            self._check()
        out = self.out_dir / final.name
        shutil.move(str(final), out)
        if not burn:     # đã vẽ vào hình mà còn để file .srt cạnh bên thì trình phát tự nạp, chữ hiện hai lần
            shutil.move(str(final.with_suffix(".vi.srt")), out.with_suffix(".vi.srt"))
        return out

    def _mix(self, ffmpeg, src, dst, raw, ranges, total, has_audio):
        """Đọc tiếng gốc, nhân hệ số nhỏ dần, cộng giọng rồi đẩy thẳng vào ffmpeg ghép. Từng khối 1 giây nên video dài
        mấy cũng không tốn RAM."""
        voice = np.memmap(raw, dtype="<i2", mode="r")
        dec = self._popen([ffmpeg, "-v", "error", "-i", str(src), "-vn", "-map", "0:a:0", "-af",
                           "aresample=async=1:first_pts=0", "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) if has_audio else None
        enc = self._popen([ffmpeg, "-y", "-v", "error", "-i", str(src), "-f", "f32le", "-ac", "2", "-ar", str(SR),
                           "-i", "pipe:0", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                           "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart", str(dst)],
                          stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        try:
            end, pos = int(total * SR), 0
            while pos < end:
                self._check()
                n = min(SR, end - pos)
                out = np.zeros((n, 2), dtype=np.float32)
                if dec is not None:
                    got = np.frombuffer(dec.stdout.read(n * 8), dtype="<f4")
                    got = got[:len(got) // 2 * 2].reshape(-1, 2)
                    out[:len(got)] = got * gain_curve(ranges, self.duck, pos, len(got))[:, None]
                v = voice[pos:pos + n]
                out[:len(v)] += (v.astype(np.float32) / 32767)[:, None]
                enc.stdin.write(np.clip(out, -1, 1).astype("<f4").tobytes())
                pos += n
            enc.stdin.close()
            if enc.wait(timeout=600) != 0 or not dst.exists():
                raise ExportError("ffmpeg không ghép được tiếng vào hình.")
        except (BrokenPipeError, OSError) as e:
            self._check()
            raise ExportError(f"ffmpeg dừng giữa chừng ({e}).") from None
        finally:
            for p in (dec, enc):
                if p is not None and p.poll() is None:
                    p.kill()
            if dec is not None:
                dec.stdout.close()
            self._procs.clear()
            del voice      # Windows không cho xoá file còn được ánh xạ
