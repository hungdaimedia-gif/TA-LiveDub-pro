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

_FIRST_CHUNK_SEC = 30.0
_NEXT_CHUNK_SEC = 60.0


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
            "for line in sys.stdin:\n"
            "    p = line.strip()\n"
            "    if not p:\n"
            "        continue\n"
            "    if p == '__QUIT__':\n"
            "        break\n"
            "    with wave.open(p, 'rb') as wf:\n"
            "        audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0\n"
            "    it, _ = m.transcribe(audio, beam_size=1, vad_filter=True)\n"
            "    segs = [{'start': float(s.start), 'end': float(s.end), 'text': s.text.strip()} "
            "for s in it if s.text.strip()]\n"
            "    print(json.dumps(segs, ensure_ascii=False), flush=True)\n"
        )
        self.proc = subprocess.Popen(
            [self.py_exe, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return self

    def transcribe(self, wav_path: Path, offset_sec: float = 0.0) -> list[dict]:
        if not self.proc or not self.proc.stdin or not self.proc.stdout:
            raise RuntimeError("Whisper worker chưa khởi động.")
        self.proc.stdin.write(str(wav_path) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"Whisper lỗi: {err.strip()[:200]}")
        segs = json.loads(line)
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


def _download_http_stream(stream_url: str, dst: Path, referer: str = "") -> bool:
    """Tải stream DASH/HTTP theo từng chunk Range 2MB (Bilibili CDN chặn request không có Range đóng)."""
    base_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}
    if referer:
        base_headers["Referer"] = referer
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


def _slice_wav(ffmpeg: str, src: str, dst: Path, offset: float, duration: float, referer: str = "") -> bool:
    cmd = [ffmpeg, "-y"]
    if referer and src.startswith("http"):
        cmd += ["-headers", f"Referer: {referer}\r\nUser-Agent: Mozilla/5.0\r\n"]
    cmd += [
        "-ss", f"{offset:.3f}",
        "-t", f"{duration:.3f}",
        "-i", src,
        "-vn", "-ac", "1", "-ar", "16000",
        str(dst), "-loglevel", "error",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    # 16 kHz mono 16-bit PCM = 32,000 bytes/giây; < 0.4s (< 12,800 bytes) coi như hết file
    return r.returncode == 0 and dst.exists() and dst.stat().st_size > 12800


def _is_bilibili(url: str) -> bool:
    return any(h in url.lower() for h in ("bilibili.com", "bilibili.tv", "b23.tv"))


def _normalize_bilibili_url(url: str) -> str:
    """Chuyển link localized (vd bilibili.com/en/video/BV...) về bilibili.com/video/BV... để yt-dlp dùng extractor BiliBili chuẩn."""
    m = re.match(r"^https?://(?:www\.|m\.)?bilibili\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?video/(BV[0-9A-Za-z]+|av\d+)(.*)$", url, re.I)
    if m:
        vid, rest = m.group(1), m.group(2)
        p_m = re.search(r"[?&](p=\d+)", rest)
        return f"https://www.bilibili.com/video/{vid}/" + (f"?{p_m.group(1)}" if p_m else "")
    return url


def _yt_dlp_base(url: str, yt_dlp: str) -> list[str]:
    cmd = [yt_dlp, "--no-warnings", "--no-playlist"]
    if "youtube.com" in url or "youtu.be" in url:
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


def stream_srt_from_url(url: str, on_chunk, on_status=None, should_stop=None):
    """Tải audio & tách phụ đề từng đoạn cho clip dài.

    Gọi `on_chunk(srt_chunk, title, is_final, full_srt)` theo từng đoạn.
    Đoạn 30s đầu tiên có kết quả ngay sau ~4-6s, các đoạn 60s sau chạy nối tiếp.
    """
    url = url.strip()
    if not url:
        raise ValueError("Chưa nhập đường dẫn video.")
    if _is_bilibili(url):
        url = _normalize_bilibili_url(url)

    yt_dlp = shutil.which("yt-dlp") or "yt-dlp"
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    py_exe = sys.executable

    with tempfile.TemporaryDirectory(prefix="talivedub_url_") as tmp:
        tmp_dir = Path(tmp)
        if on_status:
            on_status("Đang lấy thông tin video…")

        title = "Video từ link"
        stream_url = ""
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
            print(f"[url_extract] -g failed for {url}: {exc}", flush=True)

        all_segs: list[dict] = []
        next_idx = 1
        offset = 0.0

        if _is_bilibili(url):
            cc_srt = _try_bilibili_subtitles(url, yt_dlp, tmp_dir)
            if cc_srt:
                on_chunk(cc_srt, title, True, cc_srt)
                return

        referer = "https://www.bilibili.com/" if _is_bilibili(url) else ""
        with _WhisperWorker(py_exe) as worker:
            # 1) Fast-start: lấy 30s đầu trực tiếp từ stream URL nếu có
            if stream_url:
                if on_status:
                    on_status("Đang tách 30 giây đầu tiên để phát ngay…")
                first_wav = tmp_dir / "chunk_0.wav"
                if _slice_wav(ffmpeg, stream_url, first_wav, 0.0, _FIRST_CHUNK_SEC, referer=referer):
                    segs0 = worker.transcribe(first_wav, 0.0)
                    if segs0:
                        all_segs.extend(segs0)
                        chunk_srt = _segs_to_srt(segs0, next_idx)
                        next_idx += len(segs0)
                        on_chunk(chunk_srt, title, False, "")
                    offset = _FIRST_CHUNK_SEC

            if should_stop and should_stop():
                return

            # 2) Tải file audio hoàn chỉnh 1 lần để tách các đoạn 60s còn lại (ổn định cho clip dài)
            if on_status:
                on_status("Đang tải audio nền để tách tiếp phần sau…")
            downloaded = None
            if _is_bilibili(url) and stream_url:
                bili_audio = tmp_dir / "audio.m4a"
                if _download_http_stream(stream_url, bili_audio, referer=referer):
                    downloaded = bili_audio
                else:
                    print(f"[url_extract] _download_http_stream failed for {url}", flush=True)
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

            chunk_idx = 1
            while True:
                if should_stop and should_stop():
                    return
                dur = _FIRST_CHUNK_SEC if offset == 0.0 else _NEXT_CHUNK_SEC
                wav_k = tmp_dir / f"chunk_{chunk_idx}.wav"
                if not _slice_wav(ffmpeg, str(downloaded), wav_k, offset, dur):
                    break
                if on_status:
                    mins = int(offset // 60)
                    secs = int(offset % 60)
                    on_status(f"Đang tách lời thoại đoạn {mins:02d}:{secs:02d}…")
                segs_k = worker.transcribe(wav_k, offset)
                try:
                    wav_k.unlink()
                except OSError:
                    pass
                if segs_k:
                    all_segs.extend(segs_k)
                    chunk_srt = _segs_to_srt(segs_k, next_idx)
                    next_idx += len(segs_k)
                    on_chunk(chunk_srt, title, False, "")
                offset += dur
                chunk_idx += 1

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
