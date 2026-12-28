"""Ghi âm trực tiếp luồng TTS đang đọc qua FFmpeg stdin pipe (không tạo WAV tạm).

Hỗ trợ:
  - opus: .opus (24 kbps VBR mono, ~11 MB / giờ — nhẹ nhất cho giọng nói)
  - aac : .m4a  (48 kbps mono faststart, ~22 MB / giờ — tương thích mọi máy/app)
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

SR = 48_000


class AudioRecorder:
    def __init__(self, out_dir: Path | None = None):
        if out_dir is None:
            # Mặc định lưu vào G:\hdsplay\Hds-Player\data\recordings (hoặc cạnh app)
            app_root = Path(__file__).resolve().parents[2]
            out_dir = app_root / "data" / "recordings"
        self.out_dir = Path(out_dir)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self.output_path: Path | None = None
        self.fmt: str = "opus"
        self.started_at: float = 0.0
        self.total_samples: int = 0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, fmt: str = "opus") -> Path:
        fmt = fmt.lower().strip()
        if fmt not in ("opus", "aac", "m4a"):
            fmt = "opus"
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("Không tìm thấy ffmpeg trong PATH.")

        self.stop()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        ext = "opus" if fmt == "opus" else "m4a"
        out_path = self.out_dir / f"hdsplay_{stamp}.{ext}"

        if fmt == "opus":
            codec_args = ["-c:a", "libopus", "-b:a", "24k", "-vbr", "on", "-application", "voip"]
        else:
            codec_args = ["-c:a", "aac", "-b:a", "48k", "-ac", "1", "-movflags", "+faststart"]

        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-f", "s16le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0",
            *codec_args,
            str(out_path),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        with self._lock:
            self._proc = proc
            self.output_path = out_path
            self.fmt = "opus" if fmt == "opus" else "m4a"
            self.started_at = time.monotonic()
            self.total_samples = 0
        return out_path

    def write_f32(self, samples: np.ndarray, volume: float = 1.0):
        """Ghi mảng mono float32 48 kHz thẳng vào ffmpeg stdin dưới dạng s16le."""
        if samples is None or len(samples) == 0:
            return
        with self._lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                return
            pcm = np.clip(samples * float(volume), -1.0, 1.0)
            raw = (pcm * 32767.0).astype("<i2", copy=False).tobytes()
            try:
                proc.stdin.write(raw)
                self.total_samples += len(samples)
            except (BrokenPipeError, OSError):
                pass

    def stop(self) -> Path | None:
        with self._lock:
            proc = self._proc
            out_path = self.output_path
            self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=8)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if out_path and out_path.exists():
            return out_path
        return None

