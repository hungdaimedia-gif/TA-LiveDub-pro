"""Tách lời bằng SenseVoice-Small (sherpa-onnx, CPU) — chạy như tiến trình con, giao tiếp qua stdin/stdout.

Mỗi dòng vào là đường dẫn file WAV 16 kHz mono → trả về 1 dòng JSON [{start, end, text, lang}, …].
"__RESET__" → trả "[]" (video mới). "__QUIT__" → thoát. Dòng đầu tiên in ra: "READY".
SenseVoice nhanh hơn Whisper nhiều lần trên CPU và chuẩn hơn với tiếng Trung / Quảng Đông / Anh / Nhật / Hàn.
Silero VAD cắt lời thành từng câu nói (≤ 8 s) nên có mốc thời gian cho từng câu.
"""
import json
import os
import sys
import wave

import numpy as np
import sherpa_onnx

SR = 16000


def main():
    d = sys.argv[1]
    threads = max(2, min(8, (os.cpu_count() or 4) // 2))
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=os.path.join(d, "model.int8.onnx"), tokens=os.path.join(d, "tokens.txt"),
        num_threads=threads, use_itn=True, language="auto")
    vcfg = sherpa_onnx.VadModelConfig()
    vcfg.silero_vad.model = os.path.join(d, "silero_vad.onnx")
    vcfg.silero_vad.threshold = 0.45
    vcfg.silero_vad.min_silence_duration = 0.3
    vcfg.silero_vad.min_speech_duration = 0.2
    vcfg.silero_vad.max_speech_duration = 8.0
    vcfg.sample_rate = SR
    print("READY", flush=True)
    for line in sys.stdin:
        p = line.strip()
        if not p:
            continue
        if p == "__QUIT__":
            break
        if p == "__RESET__":
            print("[]", flush=True)
            continue
        try:
            with wave.open(p, "rb") as wf:
                audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            vad = sherpa_onnx.VoiceActivityDetector(vcfg, buffer_size_in_seconds=max(30, len(audio) / SR + 5))
            win = vcfg.silero_vad.window_size
            for i in range(0, len(audio), win):
                vad.accept_waveform(audio[i:i + win])
            vad.flush()
            segs, streams = [], []
            while not vad.empty():
                seg = vad.front
                s = rec.create_stream()
                s.accept_waveform(SR, seg.samples)
                streams.append(s)
                segs.append((seg.start / SR, (seg.start + len(seg.samples)) / SR))
                vad.pop()
            if streams:
                rec.decode_streams(streams)
            out = []
            for (a, b), s in zip(segs, streams):
                r = s.result
                text = (r.text or "").strip()
                if text and any(ch.isalnum() for ch in text):   # bỏ đoạn chỉ có dấu câu (nhạc nền, tiếng động)
                    out.append({"start": round(a, 3), "end": round(b, 3), "text": text,
                                "lang": (r.lang or "").strip("<|>")})
            print(json.dumps(out, ensure_ascii=False), flush=True)
        except Exception as e:   # noqa: BLE001
            print(json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)


if __name__ == "__main__":
    main()
