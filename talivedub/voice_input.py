"""Nút mic của ô lệnh: thu âm, tự dừng khi nói xong, đổi thành chữ ngay trên máy. File thu chỉ là file tạm, nghe xong xoá."""
from __future__ import annotations

import json
import os
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np

from .servers import NO_WINDOW

FILES = ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt")
_NAME = "sherpa-onnx-zipformer-vi-int8-2025-04-20"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{_NAME}.tar.bz2"
SIZE = "75 MB"

QUIET_END = 1.1        # im chừng này giây sau khi đã nói → coi như nói xong
NO_SPEECH = 6.0        # bấm mic mà không nói gì
LONGEST = 15.0


def model_dir(roots) -> Path | None:
    for r in roots:
        d = Path(r) / "models" / "viet_asr"
        if all((d / f).is_file() for f in FILES):
            return d
    return None


def download_model(data: Path, on_percent, cancel: threading.Event) -> Path:
    """Tải bộ nghe về data\\models\\viet_asr. Ghi ra thư mục tạm, đủ file mới đổi tên."""
    final = Path(data) / "models" / "viet_asr"
    final.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=final.parent, prefix="viet_asr_") as tmp:
        pack = Path(tmp) / "goi.tar.bz2"
        with urllib.request.urlopen(URL, timeout=30) as r, open(pack, "wb") as f:
            total, done = int(r.headers.get("Content-Length") or 0), 0
            while block := r.read(1 << 18):
                if cancel.is_set():
                    raise RuntimeError("đã huỷ")
                f.write(block)
                done += len(block)
                on_percent(int(done * 100 / total) if total else 0)
        out = Path(tmp) / "model"
        out.mkdir()
        with tarfile.open(pack, "r:bz2") as tar:
            for m in tar:
                name = Path(m.name).name
                want = next((f for f in FILES if name == f or (name.startswith(f.split(".")[0] + "-") and name.endswith(".onnx"))), None)
                if want and m.isfile():
                    (out / want).write_bytes(tar.extractfile(m).read())
        if not all((out / f).is_file() for f in FILES):
            raise RuntimeError("gói tải về thiếu file")
        final.mkdir(exist_ok=True)
        for f in FILES:
            os.replace(out / f, final / f)
    return final


class SpeechEnd:
    """Nghe mức âm từng mẩu để biết lúc nào nói xong. Ngưỡng tính theo tiếng ồn nền của chính phòng đó."""

    def __init__(self):
        self.floor = None
        self.spoke = 0.0
        self.quiet = 0.0
        self.time = 0.0

    def feed(self, block: np.ndarray, sec: float) -> bool:
        """True = nên dừng thu."""
        level = float(np.sqrt(np.mean(np.square(block)))) if len(block) else 0.0
        self.time += sec
        self.floor = level if self.floor is None else min(level, self.floor * 1.02 + 1e-5)
        if level > max(0.006, self.floor * 3):
            self.spoke += sec
            self.quiet = 0.0
        else:
            self.quiet += sec
        if self.time >= LONGEST:
            return True
        if self.spoke < 0.15:
            return self.time >= NO_SPEECH
        return self.quiet >= QUIET_END

    @property
    def heard(self) -> bool:
        return self.spoke >= 0.15


class Listener:
    """Thu một câu rồi đổi thành chữ. on_text / on_error được gọi từ luồng nền."""

    def __init__(self):
        self._worker: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._drop = threading.Event()
        self.recording = False

    def start(self, folder: Path, on_recorded, on_text, on_error):
        self._stop, self._drop = threading.Event(), threading.Event()
        self.recording = True
        threading.Thread(target=self._run, args=(folder, self._stop, self._drop, on_recorded, on_text, on_error), daemon=True).start()

    def finish(self):
        """Bấm mic lần nữa: thôi thu, đổi thành chữ luôn."""
        self._stop.set()

    def cancel(self):
        self._drop.set()
        self._stop.set()

    def close(self):
        self.cancel()
        if self._worker is not None and self._worker.poll() is None:
            self._worker.kill()

    def _run(self, folder, stop, drop, on_recorded, on_text, on_error):
        try:
            try:
                audio, rate, heard = self._record(stop)
            finally:
                self.recording = False
                on_recorded()
            if drop.is_set():
                return
            if not heard:
                on_error("Mình chưa nghe thấy gì. Kiểm tra mic trong Cài đặt âm thanh của Windows rồi thử lại.")
                return
            text = self._transcribe(folder, audio, rate)
            if drop.is_set():
                return
            if text:
                on_text(text)
            else:
                on_error("Mình nghe chưa rõ, nói lại giúp mình nhé.")
        except Exception as e:   # noqa: BLE001
            if not drop.is_set():
                on_error(f"Không dùng được mic: {e}")

    @staticmethod
    def _record(stop) -> tuple[np.ndarray, int, bool]:
        import sounddevice as sd

        rate = int(sd.query_devices(kind="input")["default_samplerate"])     # xin đúng tần số của mic: ép 16 kHz thì nhiều mic từ chối
        n = rate // 20
        end, blocks = SpeechEnd(), []
        with sd.InputStream(samplerate=rate, channels=1, dtype="float32", blocksize=n) as mic:
            while not stop.is_set():
                block, _over = mic.read(n)
                blocks.append(block[:, 0].copy())
                if end.feed(blocks[-1], n / rate):
                    break
        return np.concatenate(blocks) if blocks else np.zeros(0, np.float32), rate, end.heard

    def _transcribe(self, folder: Path, audio: np.ndarray, rate: int) -> str:
        from .url_extract import _console_python

        fd, name = tempfile.mkstemp(suffix=".wav", prefix="hds_lenh_")
        os.close(fd)
        try:
            with wave.open(name, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
            with self._lock:
                p = self._worker
                if p is None or p.poll() is not None:
                    p = self._worker = subprocess.Popen(
                        [_console_python(), str(Path(__file__).with_name("voice_worker.py")), str(folder)], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                        env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=NO_WINDOW)
                    if not p.stdout.readline().startswith("READY"):
                        self._worker = None
                        raise RuntimeError("bộ nghe tiếng Việt không khởi động được")
                p.stdin.write(name + "\n")
                p.stdin.flush()
                d = json.loads(p.stdout.readline() or "{}")
            if d.get("error"):
                raise RuntimeError(d["error"])
            return str(d.get("text") or "")
        finally:
            for _ in range(5):
                try:
                    os.unlink(name)
                    break
                except OSError:
                    time.sleep(0.05)
