"""Kiểm tra nhanh module talivedub_audio_rs sau khi build.

Chạy: python rust_audio/smoke_test.py <thư mục chứa talivedub_audio_rs.pyd>
Phát một tiếng bíp 2 giây ra loa mặc định.
"""
import sys
import time

import numpy as np

# Cửa sổ lệnh / file log trên Windows mặc định cp1252: không in được tiếng Việt có dấu.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "talivedub")
import talivedub_audio_rs as rs  # noqa: E402

print("talivedub_audio_rs", getattr(rs, "VERSION", "0.1 (bản cũ)"))
sr = 22050
x = (0.3 * np.sin(2 * np.pi * 220 * np.arange(sr * 2) / sr)).astype(np.float32)
t = time.perf_counter()
y = rs.resample(x, sr, 48000)
print(f"resample 2 giây 22 kHz -> 48 kHz: {(time.perf_counter() - t) * 1000:.2f} ms")
assert len(y) == 96000, len(y)
z = rs.time_stretch(y, 1.25, 48000)
assert abs(len(y) / len(z) - 1.25) < 0.05, len(z)

p = rs.RustClipPlayer()
p.warm_up()
print("loa:", getattr(p, "device_name", "?"))
assert p.play(y, 0.8), "không mở được loa"
t = time.time()
while not p.poll_done():
    time.sleep(0.01)
    if time.time() - t > 6:
        raise SystemExit("LỖI: poll_done không báo xong")
took = time.time() - t
print(f"phát xong sau {took:.2f} giây (clip dài 2,00 giây)")
assert p.poll_done() is False, "poll_done phải chỉ báo một lần"

p.play(y, 0.8)
time.sleep(0.3)
p.stop(0.25)
print("đang nhỏ dần:", p.fading)
time.sleep(0.5)
assert not p.is_playing, "nhỏ dần xong mà vẫn đang phát"
print("OK")
