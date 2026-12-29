"""Ghi âm trực tiếp luồng TTS đang đọc qua FFmpeg stdin pipe (không tạo WAV tạm).

Hỗ trợ:
  - opus: .opus (24 kbps VBR mono, ~11 MB / giờ — nhẹ nhất cho giọng nói)
  - aac : .m4a  (48 kbps mono faststart, ~22 MB / giờ — tương thích mọi máy/app)

Hai chế độ:
  - thường (nút ● Ghi): các câu nối liền nhau, không có khoảng lặng.
  - timeline=True (kèm quay màn hình): câu nằm đúng thời điểm được đọc, khoảng lặng được chèn vào, để ghép với
    hình không bị lệch. Câu bị cắt giữa chừng cũng được cắt đúng chỗ.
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
        self.timeline = False
        self._base = 0.0            # giây hình đã quay xong trước lần (tiếp tục) quay này
        self._t0 = 0.0
        self._held = False
        self._pending: tuple[int, np.ndarray] | None = None   # câu đang phát, chưa ghi vì còn có thể bị cắt

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, fmt: str = "opus", timeline: bool = False) -> Path:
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
            self.timeline = timeline
            self._base, self._t0, self._held, self._pending = 0.0, time.monotonic(), False, None
        return out_path

    # ------------------------------------------------------------------ chế độ timeline
    def _now(self) -> int:
        return int((self._base + time.monotonic() - self._t0) * SR)

    def pause(self):
        """Tạm dừng quay: ghi nốt câu đang giữ (cắt ở đúng lúc dừng), bỏ qua mọi thứ tới khi resume()."""
        with self._lock:
            if self.timeline and not self._held:
                self._flush(self._now())
                self._held = True

    def resume(self, video_seconds: float):
        """Quay tiếp. video_seconds = độ dài hình thực có trong file, làm mốc mới để sai số không cộng dồn."""
        with self._lock:
            self._base, self._t0, self._held = max(0.0, video_seconds), time.monotonic(), False

    def cut(self, fade: float = 0.0):
        """Giọng đang phát vừa bị ngắt."""
        with self._lock:
            if self.timeline and self._pending is not None:
                self._flush(self._now() + int(fade * SR))

    def _flush(self, limit: int | None = None):
        """Ghi câu đang giữ, chèn khoảng lặng phía trước cho đúng vị trí. Gọi khi giữ self._lock."""
        item, self._pending = self._pending, None
        if item is None:
            return
        at, pcm = item
        if limit is not None and limit - at < len(pcm):
            pcm = pcm[:max(0, limit - at)].copy()
            k = min(len(pcm), SR // 20)
            if k:
                pcm[-k:] *= np.linspace(1.0, 0.0, k, dtype=np.float32)
        gap = at - self.total_samples
        if gap < 0:
            pcm = pcm[-gap:]
        while gap > 0:
            n = min(gap, SR * 10)
            self._write_raw(np.zeros(n, dtype=np.float32))
            gap -= n
        self._write_raw(pcm)

    def _write_raw(self, pcm: np.ndarray):
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None or len(pcm) == 0:
            return
        try:
            proc.stdin.write((pcm * 32767.0).astype("<i2", copy=False).tobytes())
            self.total_samples += len(pcm)
        except (BrokenPipeError, OSError):
            pass

    def write_f32(self, samples: np.ndarray, volume: float = 1.0):
        """Ghi mảng mono float32 48 kHz thẳng vào ffmpeg stdin dưới dạng s16le."""
        if samples is None or len(samples) == 0:
            return
        with self._lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                return
            pcm = np.clip(samples * float(volume), -1.0, 1.0)
            if not self.timeline:
                self._write_raw(pcm)
            elif not self._held:
                at = self._now()
                self._flush(at)
                self._pending = (at, pcm.astype(np.float32))

    def stop(self) -> Path | None:
        with self._lock:
            if self.timeline:
                self._flush(None if self._held else self._now())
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
            if proc.stderr is not None:
                proc.stderr.close()
        if out_path and out_path.exists():
            return out_path
        return None

