"""Tải nhanh audio từ link Facebook / TikTok / YouTube ngắn và tách câu .srt bằng Whisper local ($0)."""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

WHISPER_PY = r"C:\Users\Admim\AppData\Local\hermes\hermes-agent\venv\Scripts\python.exe"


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


def extract_srt_from_url(url: str, on_status=None) -> tuple[str, str]:
    """Download audio-only from URL, transcribe with local Whisper, return (srt_text, title)."""
    url = url.strip()
    if not url:
        raise ValueError("Chưa nhập đường dẫn video.")

    yt_dlp = shutil.which("yt-dlp") or "yt-dlp"
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    py_exe = WHISPER_PY if os.path.exists(WHISPER_PY) else shutil.which("python") or "python"

    with tempfile.TemporaryDirectory(prefix="talivedub_url_") as tmp:
        tmp_dir = Path(tmp)
        if on_status:
            on_status("Đang lấy thông tin & tải audio nhẹ…")

        title = "Video từ link"
        try:
            p = subprocess.run(
                [yt_dlp, "--no-warnings", "--skip-download", "--print", "%(title)s", url],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25
            )
            if p.returncode == 0 and p.stdout.strip():
                title = p.stdout.strip().splitlines()[0][:100]
        except Exception:
            pass

        raw_audio = tmp_dir / "audio.%(ext)s"
        cmd_dl = [
            yt_dlp, "--no-warnings", "--no-playlist",
            "-f", "bestaudio[ext=m4a]/bestaudio/best",
            "-o", str(raw_audio), url,
        ]
        if "youtube.com" in url or "youtu.be" in url:
            cmd_dl[1:1] = ["--js-runtimes", "node", "--remote-components", "ejs:github"]
        dl = subprocess.run(cmd_dl, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if dl.returncode != 0:
            raise RuntimeError(f"Không tải được audio: {dl.stderr.strip()[:200]}")

        downloaded = next(tmp_dir.glob("audio.*"), None)
        if not downloaded:
            raise RuntimeError("Không tìm thấy file audio sau khi tải.")

        wav16 = tmp_dir / "audio_16k.wav"
        ff = subprocess.run(
            [ffmpeg, "-y", "-i", str(downloaded), "-vn", "-ac", "1", "-ar", "16000", str(wav16), "-loglevel", "error"],
            capture_output=True, text=True, timeout=60
        )
        if ff.returncode != 0 or not wav16.exists():
            raise RuntimeError("Lỗi chuyển audio sang 16 kHz.")

        if on_status:
            on_status("Đang nhận diện giọng nói bằng Whisper local…")

        whisper_code = (
            "import json, sys, whisper; "
            "m = whisper.load_model('base'); "
            "r = m.transcribe(sys.argv[1], fp16=False); "
            "print(json.dumps([{'start': s['start'], 'end': s['end'], 'text': s['text'].strip()} for s in r.get('segments', []) if s.get('text','').strip()], ensure_ascii=False))"
        )
        ws = subprocess.run(
            [py_exe, "-c", whisper_code, str(wav16)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180
        )
        if ws.returncode != 0:
            raise RuntimeError(f"Whisper lỗi: {ws.stderr.strip()[:200]}")

        segs = json.loads(ws.stdout.strip().splitlines()[-1])
        if not segs:
            raise RuntimeError("Không nhận diện được lời nói trong video.")

        srt_lines = []
        for idx, seg in enumerate(segs, 1):
            srt_lines.append(f"{idx}\n{_fmt_srt_ts(seg['start'])} --> {_fmt_srt_ts(seg['end'])}\n{seg['text']}\n")
        return "\n".join(srt_lines), title

