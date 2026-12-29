"""Nghe lệnh tiếng Việt (Zipformer, sherpa-onnx, CPU): tiến trình con, mỗi dòng vào là đường dẫn WAV → một dòng JSON {"text"}.

Tách tiến trình như asr_worker.py: bản đóng gói .exe không kèm sherpa-onnx, và model lỗi thì không kéo theo cả app."""
import json
import os
import sys
import wave

import numpy as np
import sherpa_onnx


def main():
    d = sys.argv[1]
    f = lambda name: os.path.join(d, name)   # noqa: E731
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=f("encoder.onnx"), decoder=f("decoder.onnx"), joiner=f("joiner.onnx"), tokens=f("tokens.txt"),
        num_threads=max(2, min(4, (os.cpu_count() or 4) // 2)), decoding_method="modified_beam_search")
    print("READY", flush=True)
    for line in sys.stdin:
        path = line.strip()
        if path == "__QUIT__":
            break
        if not path:
            continue
        try:
            with wave.open(path, "rb") as w:
                rate = w.getframerate()
                x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
            s = rec.create_stream()
            s.accept_waveform(rate, x)
            rec.decode_stream(s)
            print(json.dumps({"text": s.result.text.lower().strip()}, ensure_ascii=False), flush=True)
        except Exception as e:   # noqa: BLE001
            print(json.dumps({"error": str(e)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
