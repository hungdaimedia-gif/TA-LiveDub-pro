"""Tải nhanh audio từ link Facebook / TikTok / YouTube ngắn và tách câu .srt bằng Whisper local ($0).

Hỗ trợ tách theo từng đoạn (streaming chunks) cho clip dài: đoạn 30s đầu tiên được tách & phát ngay,
các đoạn 60s tiếp theo chạy nền nối tiếp mà không phải chờ hết cả video.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from collections import deque
import threading

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _log(msg: str):
    try:
        from .controller import debug_log
        debug_log("url_extract: " + msg)
    except Exception:   # noqa: BLE001
        pass


def _console_python() -> str:
    """python.exe cạnh pythonw.exe (pythonw không có console, chạy -m / -c vẫn được nhưng ưu tiên python.exe)."""
    exe = Path(sys.executable)
    alt = exe.with_name("python.exe" if exe.suffix.lower() == ".exe" else "python")
    return str(alt if alt.exists() else exe)


def _yt_dlp_cmd() -> list[str]:
    """yt-dlp mới đi kèm app (tools\\YtDlp) trước; không có thì dùng yt-dlp cài trên máy."""
    try:
        from .downloader import ytdlp_dir
        yd = ytdlp_dir()
    except Exception:   # noqa: BLE001
        yd = None
    if yd is not None and not getattr(sys, "frozen", False):
        pp = os.environ.get("PYTHONPATH", "")
        if str(yd) not in pp.split(os.pathsep):
            os.environ["PYTHONPATH"] = str(yd) + (os.pathsep + pp if pp else "")
        cmd = [_console_python(), "-m", "yt_dlp"]
        qjs = yd / ("qjs.exe" if sys.platform == "win32" else "qjs")
        if qjs.is_file():
            cmd += ["--js-runtimes", f"quickjs:{qjs}"]
        return cmd
    return [shutil.which("yt-dlp") or "yt-dlp"]


def _ffmpeg() -> str:
    try:
        from .downloader import find_ffmpeg
        return find_ffmpeg() or "ffmpeg"
    except Exception:   # noqa: BLE001
        return shutil.which("ffmpeg") or "ffmpeg"

_FIRST_CHUNK_SEC = 12.0   # đoạn đầu ngắn: Whisper xong trong ~1–2 s → nghe tiếng Việt sớm
_NEXT_CHUNK_SEC = 60.0


def _chunk_len(offset: float) -> float:
    """12 s đầu → 30 s → rồi 60 s mỗi đoạn: câu đầu ra nhanh, về sau đoạn dài cho đỡ tốn công."""
    if offset <= 0.0:
        return _FIRST_CHUNK_SEC
    return 30.0 if offset < 45.0 else _NEXT_CHUNK_SEC


def _fmt_srt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _segs_to_srt(segs: list[dict], start_idx: int = 1) -> str:
    lines = []
    for idx, seg in enumerate(segs, start_idx):
        lines.append(f"{idx}\n{_fmt_srt_ts(seg['start'])} --> {_fmt_srt_ts(seg['end'])}\n{seg['text']}\n")
    return "\n".join(lines)


class _WhisperWorker:
    """Giữ model faster-whisper small (int8) nạp sẵn 1 lần trên CPU để tách liên tiếp nhiều đoạn WAV."""

    def __init__(self, py_exe: str):
        self.py_exe = py_exe
        self.proc: subprocess.Popen | None = None

    def __enter__(self):
        code = (
            "import json, sys, wave, numpy as np\n"
            "from faster_whisper import WhisperModel\n"
            "m = WhisperModel('small', device='cpu', compute_type='int8', cpu_threads=8)\n"
            "lang, prompt = None, None\n"
            "for line in sys.stdin:\n"
            "    p = line.strip()\n"
            "    if not p:\n"
            "        continue\n"
            "    if p == '__QUIT__':\n"
            "        break\n"
            "    if p == '__RESET__':\n"
            "        lang, prompt = None, None\n"
            "        print('[]', flush=True)\n"
            "        continue\n"
            "    with wave.open(p, 'rb') as wf:\n"
            "        audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0\n"
            "    it, info = m.transcribe(audio, beam_size=1, vad_filter=True, language=lang, initial_prompt=prompt)\n"
            "    if lang is None and info.language_probability >= 0.6:\n"
            "        lang = info.language\n"
            "        if lang == 'zh':\n"
            "            prompt = '以下是普通话的句子，使用简体中文，有标点符号。'\n"
            "    segs = [{'start': float(s.start), 'end': float(s.end), 'text': s.text.strip()} "
            "for s in it if s.text.strip()]\n"
            "    print(json.dumps(segs, ensure_ascii=False), flush=True)\n"
        )
        env = dict(os.environ, HF_HUB_DISABLE_PROGRESS_BARS="1", PYTHONIOENCODING="utf-8")
        self.proc = subprocess.Popen(
            [self.py_exe, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=NO_WINDOW,
        )
        self.err_tail = deque(maxlen=30)
        self.io_lock = threading.Lock()

        def drain(f=self.proc.stderr, tail=self.err_tail):   # đọc stderr liên tục: ống đầy thì Whisper treo
            for ln in f:
                tail.append(ln.rstrip())
        threading.Thread(target=drain, daemon=True).start()
        return self

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def transcribe(self, wav_path: Path, offset_sec: float = 0.0) -> list[dict]:
        if not self.proc or not self.proc.stdin or not self.proc.stdout:
            raise RuntimeError("Whisper worker chưa khởi động.")
        with self.io_lock:   # dùng chung giữa các video: mỗi lần chỉ một yêu cầu
            self.proc.stdin.write(str(wav_path) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
        if not line:
            self.proc.wait(timeout=5)
            err = " | ".join(list(self.err_tail)[-6:])
            raise RuntimeError(f"Whisper lỗi: {err[-400:]}")
        segs = json.loads(line)
        if isinstance(segs, dict):   # SenseVoice báo lỗi cho riêng file này
            raise RuntimeError(f"Tách lời lỗi: {segs.get('error')}")
        if offset_sec > 0.0:
            for s in segs:
                s["start"] += offset_sec
                s["end"] += offset_sec
        return segs

    def __exit__(self, *_exc):
        if self.proc:
            try:
                if self.proc.stdin:
                    self.proc.stdin.write("__QUIT__\n")
                    self.proc.stdin.flush()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()


class _SenseVoiceWorker(_WhisperWorker):
    """SenseVoice-Small (sherpa-onnx): nhanh hơn Whisper nhiều lần trên CPU, chuẩn hơn với Trung / Anh / Nhật / Hàn."""

    def __init__(self, py_exe: str, model_dir: str):
        super().__init__(py_exe)
        self.model_dir = model_dir
        self.heard: dict[str, int] = {}     # số chữ đã nghe theo ngôn ngữ, trong video hiện tại

    def transcribe(self, wav_path: Path, offset_sec: float = 0.0) -> list[dict]:
        if str(wav_path) == "__RESET__":
            self.heard.clear()
        return self.drop_noise(super().transcribe(wav_path, offset_sec))

    def drop_noise(self, segs: list[dict]) -> list[dict]:
        """Nhạc / tiếng thở hay bị nghe thành một mẩu tiếng khác ("The.", "た？") giữa phim tiếng Trung → bỏ."""
        for s in segs:
            self.heard[s.get("lang") or ""] = self.heard.get(s.get("lang") or "", 0) + len(s["text"])
        main = max(self.heard, key=self.heard.get, default="")
        return [s for s in segs if (s.get("lang") or "") == main or len(s["text"]) > 5]

    def __enter__(self):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        script = str(Path(__file__).with_name("asr_worker.py"))
        self.proc = subprocess.Popen([self.py_exe, script, self.model_dir], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                     errors="replace", env=env, creationflags=NO_WINDOW)
        self.err_tail = deque(maxlen=30)
        self.io_lock = threading.Lock()

        def drain(f=self.proc.stderr, tail=self.err_tail):
            for ln in f:
                tail.append(ln.rstrip())
        threading.Thread(target=drain, daemon=True).start()
        ready = self.proc.stdout.readline()
        if not ready.startswith("READY"):
            self.proc.wait(timeout=5)
            raise RuntimeError("Không bật được SenseVoice: " + " | ".join(list(self.err_tail)[-4:])[-300:])
        return self


def sensevoice_dir(roots) -> str | None:
    """Thư mục model SenseVoice (data\\models\\sensevoice) nếu đủ file."""
    for r in roots:
        d = Path(r) / "models" / "sensevoice"
        if all((d / f).is_file() for f in ("model.int8.onnx", "tokens.txt", "silero_vad.onnx")):
            return str(d)
    return None


_SHARED: dict = {}
_SHARED_LOCK = threading.Lock()


class _shared_whisper:
    """Bộ tách lời nạp sẵn MỘT lần rồi giữ cho mọi video sau (trước đây mỗi video bật lại model mất 2–4 s).
    Có model SenseVoice thì dùng SenseVoice, lỗi thì lùi về Whisper."""

    def __init__(self, py_exe: str, model_dir: str | None = None):
        self.py_exe = py_exe
        self.model_dir = model_dir

    def __enter__(self):
        with _SHARED_LOCK:
            kind = "sv" if self.model_dir else "whisper"
            w = _SHARED.get(kind)
            if w is None or not w.alive():
                w = None
                if kind == "sv":
                    try:
                        w = _SenseVoiceWorker(self.py_exe, self.model_dir).__enter__()
                    except Exception as e:   # noqa: BLE001
                        _log(f"SenseVoice lỗi, dùng Whisper: {e}")
                        kind = "whisper"
                        w = _SHARED.get(kind)
                        if w is not None and not w.alive():
                            w = None
                if w is None:
                    w = _WhisperWorker(self.py_exe).__enter__()
                _SHARED[kind] = w
                _log(f"bộ tách lời: {'SenseVoice' if kind == 'sv' else 'Whisper small'}")
        try:
            w.transcribe(Path("__RESET__"))   # video mới: quên ngôn ngữ của video trước
        except Exception:   # noqa: BLE001
            pass
        return w

    def __exit__(self, *_exc):
        return False   # giữ Whisper chạy cho video sau


def preload_whisper(model_dir: str | None = None):
    """Bật sẵn bộ tách lời (SenseVoice nếu có, không thì Whisper) để video đầu tiên khỏi chờ nạp model."""
    try:
        with _shared_whisper(_console_python(), model_dir):
            pass
    except Exception:   # noqa: BLE001
        pass


def _build_http_headers(referer: str = "", extra_headers: dict | None = None) -> dict[str, str]:
    base = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    }
    if referer:
        base["Referer"] = referer
    if extra_headers:
        for k, v in extra_headers.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                base[k] = v.strip()
    return base


def _download_http_stream(
    stream_url: str,
    dst: Path,
    referer: str = "",
    extra_headers: dict | None = None,
) -> bool:
    """Tải stream DASH/HTTP theo từng chunk Range 2MB (tránh CDN chặn request không có Range)."""
    base_headers = _build_http_headers(referer, extra_headers)
    chunk = 2 << 20
    pos = 0
    total = None
    try:
        with open(dst, "wb") as out:
            while total is None or pos < total:
                headers = dict(base_headers)
                end = pos + chunk - 1 if total is None else min(pos + chunk - 1, total - 1)
                headers["Range"] = f"bytes={pos}-{end}"
                req = urllib.request.Request(stream_url, headers=headers)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = resp.read()
                    if not data:
                        break
                    out.write(data)
                    pos += len(data)
                    cr = resp.headers.get("Content-Range", "")
                    if "/" in cr:
                        try:
                            total = int(cr.split("/")[-1])
                        except ValueError:
                            pass
                    if resp.status == 200 or total is None and len(data) < chunk:
                        break
        return dst.exists() and dst.stat().st_size > 12800
    except Exception:
        return False


def _download_http_head(stream_url: str, dst: Path, nbytes: int, referer: str = "",
                        extra_headers: dict | None = None) -> bool:
    """Tải nbytes đầu của luồng (Range) — đủ cho vài chục giây âm thanh."""
    try:
        headers = _build_http_headers(referer, extra_headers)
        headers["Range"] = f"bytes=0-{nbytes - 1}"
        req = urllib.request.Request(stream_url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp, open(dst, "wb") as out:
            out.write(resp.read(nbytes))
        return dst.stat().st_size > 12800
    except Exception as e:   # noqa: BLE001
        _log(f"tải đầu luồng lỗi: {type(e).__name__}: {e}")
        return False


def _slice_wav(
    ffmpeg: str,
    src: str,
    dst: Path,
    offset: float,
    duration: float,
    referer: str = "",
    extra_headers: dict | None = None,
) -> bool:
    cmd = [ffmpeg, "-y"]
    if src.startswith("http") and (referer or extra_headers):
        hdrs = _build_http_headers(referer, extra_headers)
        hdr_str = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
        cmd += ["-headers", hdr_str]
    cmd += [
        "-ss", f"{offset:.3f}",
        "-t", f"{duration:.3f}",
        "-i", src,
        "-vn", "-ac", "1", "-ar", "16000",
        str(dst), "-loglevel", "error",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                       creationflags=NO_WINDOW)
    if r.returncode != 0:
        _log(f"ffmpeg tách tiếng lỗi ({ffmpeg}): {(r.stderr or '').strip()[-300:]}")
    # 16 kHz mono 16-bit PCM = 32,000 bytes/giây; < 0.4s (< 12,800 bytes) coi như hết file
    return r.returncode == 0 and dst.exists() and dst.stat().st_size > 12800


def _is_bilibili(url: str) -> bool:
    return any(h in url.lower() for h in ("bilibili.com", "bilibili.tv", "b23.tv"))


def _normalize_bilibili_url(url: str) -> str:
    """Chuyển link localized (vd bilibili.com/en/video/BV...) về bilibili.com/video/BV... để yt-dlp dùng extractor BiliBili chuẩn."""
    m = re.match(r"^https?://(?:www\.|m\.)?bilibili\.com/(?:[a-z]{2}(?:-[a-z]{2,4})?/)?video/(BV[0-9A-Za-z]+|av\d+)(.*)$", url, re.I)
    if m:
        vid, rest = m.group(1), m.group(2)
        p_m = re.search(r"[?&](p=\d+)", rest)
        return f"https://www.bilibili.com/video/{vid}/" + (f"?{p_m.group(1)}" if p_m else "")
    return url


def _yt_dlp_base(url: str, yt_dlp: str) -> list[str]:
    cmd = (list(yt_dlp) if isinstance(yt_dlp, (list, tuple)) else [yt_dlp]) + ["--no-warnings", "--no-playlist"]
    if ("youtube.com" in url or "youtu.be" in url) and not any("--js-runtimes" == a for a in cmd):
        cmd += ["--js-runtimes", "node", "--remote-components", "ejs:github"]
    elif _is_bilibili(url):
        cmd += ["--referer", "https://www.bilibili.com/"]
    return cmd


def _try_bilibili_subtitles(url: str, yt_dlp: str, tmp_dir: Path) -> str:
    """Lấy nhanh phụ đề mềm CC nếu video Bilibili có sẵn (chuẩn chữ 100%, không cần Whisper)."""
    try:
        sub_tmpl = str(tmp_dir / "bili_sub.%(ext)s")
        subprocess.run(
            _yt_dlp_base(url, yt_dlp) + [
                "--skip-download", "--write-subs", "--sub-langs", "zh-Hans,zh-CN,zh,en,ai-zh",
                "--sub-format", "srt", "-o", sub_tmpl, url,
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        for p in sorted(tmp_dir.glob("bili_sub*.srt")):
            txt = p.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                return txt
    except Exception:
        pass
    return ""


def _resolve_stream_info(url: str, yt_dlp: list[str], media_url: str) -> tuple[bool, str, str]:
    """Trả về (direct_mode, stream_url, title)."""
    if media_url and media_url.startswith("http"):
        return True, media_url, ""
    title, stream_url = "", ""
    try:
        p = subprocess.run(
            _yt_dlp_base(url, yt_dlp) + ["-f", "bestaudio[ext=m4a]/bestaudio/best", "--print", "%(title)s", "-g", url],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
        )
        if p.returncode == 0 and p.stdout.strip():
            lines = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
            if lines and lines[-1].startswith("http"):
                stream_url = lines[-1]
                if len(lines) >= 2:
                    title = lines[0][:100]
    except Exception as exc:
        _log(f"-g failed for {url}: {exc}")
    return False, stream_url, title


def _transcribe_loop(
    worker, ffmpeg, src: str, tmp_dir: Path, offset: float,
    all_segs: list[dict], next_idx: int, title: str,
    on_chunk, on_status, should_stop, progress,
    referer: str = "", hdrs: dict | None = None,
) -> tuple[float, int, bool]:
    """Tách & nhận diện từng đoạn audio. Trả về (offset, next_idx, stopped)."""
    chunk_idx = 1
    while True:
        if should_stop and should_stop():
            return offset, next_idx, True
        dur = _chunk_len(offset)
        wav_k = tmp_dir / f"chunk_{chunk_idx}.wav"
        if not _slice_wav(ffmpeg, src, wav_k, offset, dur, referer=referer, extra_headers=hdrs):
            return offset, next_idx, False
        if on_status:
            mins, secs = int(offset // 60), int(offset % 60)
            on_status(f"Đang tách lời thoại đoạn {mins:02d}:{secs:02d}…")
        segs_k = worker.transcribe(wav_k, offset)
        try:
            wav_k.unlink()
        except OSError:
            pass
        if segs_k:
            all_segs.extend(segs_k)
            on_chunk(_segs_to_srt(segs_k, next_idx), title, False, "")
            next_idx += len(segs_k)
        offset += dur
        progress(offset)
        chunk_idx += 1


def _try_download_direct_m4a(url: str, tmp_dir: Path, stream_url: str, referer: str, hdrs: dict | None) -> Path | None:
    if ".m3u8" in stream_url.lower():
        return None
    out = tmp_dir / "audio.m4a"
    if _download_http_stream(stream_url, out, referer=referer, extra_headers=hdrs):
        return out
    _log(f"_download_http_stream failed for {url}")
    return None


def stream_srt_from_url(
    url: str,
    on_chunk,
    on_status=None,
    should_stop=None,
    media_url: str = "",
    media_headers: dict | None = None,
    resume_segs: list | None = None,
    resume_offset: float = 0.0,
    on_progress=None,
    asr_model_dir: str | None = None,
):
    """Tải audio & tách phụ đề từng đoạn cho clip dài.

    resume_segs / resume_offset: lần trước đã tách tới đâu (cache dở dang) → tách tiếp từ đó.
    on_progress(all_segs, offset): gọi sau mỗi đoạn, để lưu cache dở dang.

    Nếu có `media_url` bắt trực tiếp từ trình duyệt (webRequest), dùng thẳng `ffmpeg`
    với `media_headers` để tách audio mà không cần qua `yt-dlp`.
    """
    url = url.strip()
    if not url:
        raise ValueError("Chưa nhập đường dẫn video.")
    if _is_bilibili(url):
        url = _normalize_bilibili_url(url)

    yt_dlp = _yt_dlp_cmd()
    ffmpeg = _ffmpeg()
    py_exe = _console_python()

    with tempfile.TemporaryDirectory(prefix="talivedub_url_") as tmp:
        tmp_dir = Path(tmp)
        if on_status:
            on_status("Đang lấy thông tin video…")

        direct_mode, stream_url, title = _resolve_stream_info(url, yt_dlp, media_url)
        all_segs: list[dict] = list(resume_segs or [])
        next_idx = len(all_segs) + 1
        offset = float(resume_offset) if all_segs else 0.0

        def progress(cur_offset: float):
            if on_progress:
                try:
                    on_progress(all_segs, cur_offset)
                except Exception:   # noqa: BLE001
                    pass

        if _is_bilibili(url) and offset == 0.0:
            cc_srt = _try_bilibili_subtitles(url, yt_dlp, tmp_dir)
            if cc_srt:
                on_chunk(cc_srt, title, True, cc_srt)
                return

        referer = "https://www.bilibili.com/" if _is_bilibili(url) else ""
        hdrs = media_headers if direct_mode else None
        with _shared_whisper(py_exe, asr_model_dir) as worker:
            # 1) Fast-start: lấy 30s đầu trực tiếp từ stream URL nếu có
            if stream_url and offset == 0.0:
                if on_status:
                    on_status("Đang tách mấy câu đầu để phát ngay…")
                first_wav = tmp_dir / "chunk_0.wav"
                ok = _slice_wav(ffmpeg, stream_url, first_wav, 0.0, _FIRST_CHUNK_SEC, referer=referer, extra_headers=hdrs)
                if not ok and stream_url.startswith("http"):
                    head = tmp_dir / "head.m4a"
                    if _download_http_head(stream_url, head, 1_500_000, referer=referer, extra_headers=hdrs):
                        ok = _slice_wav(ffmpeg, str(head), first_wav, 0.0, _FIRST_CHUNK_SEC)
                if ok:
                    segs0 = worker.transcribe(first_wav, 0.0)
                    if segs0:
                        all_segs.extend(segs0)
                        on_chunk(_segs_to_srt(segs0, next_idx), title, False, "")
                        next_idx += len(segs0)
                    offset = _FIRST_CHUNK_SEC
                    progress(offset)
                elif direct_mode:
                    direct_mode, stream_url, hdrs = False, "", None

            if should_stop and should_stop():
                return

            # 2) Tải file audio hoàn chỉnh 1 lần để tách các đoạn 60s còn lại
            if on_status:
                on_status("Đang tải audio nền để tách tiếp phần sau…")
            downloaded = None
            if stream_url and (direct_mode or _is_bilibili(url)):
                downloaded = _try_download_direct_m4a(url, tmp_dir, stream_url, referer, hdrs)
            if downloaded is None and direct_mode and stream_url:
                offset, next_idx, stopped = _transcribe_loop(
                    worker, ffmpeg, stream_url, tmp_dir, offset, all_segs, next_idx,
                    title, on_chunk, on_status, should_stop, progress, referer=referer, hdrs=hdrs,
                )
                if stopped:
                    return
                if all_segs:
                    on_chunk("", title, True, _segs_to_srt(all_segs, 1))
                    return
            if downloaded is None:
                raw_audio = tmp_dir / "audio.%(ext)s"
                dl = subprocess.run(
                    _yt_dlp_base(url, yt_dlp) + ["-f", "bestaudio[ext=m4a]/bestaudio/best", "-o", str(raw_audio), url],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                )
                if dl.returncode != 0:
                    if all_segs:
                        on_chunk("", title, True, _segs_to_srt(all_segs, 1))
                        return
                    raise RuntimeError(f"Không tải được audio: {dl.stderr.strip()[:200]}")
                downloaded = next(tmp_dir.glob("audio.*"), None)
            if not downloaded:
                if all_segs:
                    on_chunk("", title, True, _segs_to_srt(all_segs, 1))
                    return
                raise RuntimeError("Không tìm thấy file audio sau khi tải.")

            _offset, _next_idx, stopped = _transcribe_loop(
                worker, ffmpeg, str(downloaded), tmp_dir, offset, all_segs, next_idx,
                title, on_chunk, on_status, should_stop, progress,
            )
            if stopped:
                return

        if not all_segs:
            raise RuntimeError("Không nhận diện được lời nói trong video.")
        on_chunk("", title, True, _segs_to_srt(all_segs, 1))


def extract_srt_from_url(url: str, on_status=None) -> tuple[str, str]:
    """Download audio-only from URL, transcribe with local Whisper, return (srt_text, title)."""
    result = {"srt": "", "title": "Video từ link"}

    def _collect(chunk_srt: str, title: str, is_final: bool, full_srt: str):
        result["title"] = title
        if is_final and full_srt:
            result["srt"] = full_srt
        elif chunk_srt:
            result["srt"] = (result["srt"] + "\n" + chunk_srt).strip()

    stream_srt_from_url(url, _collect, on_status=on_status)
    return result["srt"], result["title"]
