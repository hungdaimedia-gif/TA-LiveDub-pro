# HDS-Play

**Lồng tiếng Việt trực tiếp cho video đang xem trên trình duyệt** — YouTube, Facebook, Bilibili, RedNote.
Bấm một nút trên video: HDS-Play lấy phụ đề (hoặc tự nghe lời), dịch sang tiếng Việt bằng model chạy ngay trên máy,
đọc bằng giọng Việt tự nhiên, hạ nhỏ tiếng gốc và hiện phụ đề tiếng Việt trên video. Không cần mạng cho phần dịch và đọc.

> Phiên bản **3.1.0** (Windows, Mac, extension Chrome **HDS-Play 1.9**). Tên cũ: TA-LiveDub — lần đầu mở, cài đặt,
> cache bản dịch và API key của bản cũ được chép sang tên mới.

---

## Mục lục
1. [Tính năng](#tính-năng)
2. [Tải và cài](#tải-và-cài)
3. [Cách dùng](#cách-dùng)
4. [Tuỳ chỉnh: đọc đúng từ tiếng Anh, dịch đúng thuật ngữ](#tuỳ-chỉnh-đọc-đúng-từ-tiếng-anh-dịch-đúng-thuật-ngữ)
5. [Dịch và đọc trên máy ngoài](#dịch-và-đọc-trên-máy-ngoài)
6. [Tự build từ mã nguồn](#tự-build-từ-mã-nguồn)
7. [Cấu trúc mã nguồn](#cấu-trúc-mã-nguồn)
8. [Giấy phép và ghi công](#giấy-phép-và-ghi-công)

---

## Tính năng

### Xem và nghe
- **YouTube**: dùng phụ đề có sẵn (phụ đề tay hoặc tự sinh); câu bị cắt ngang khi xuống dòng được ghép lại trước khi dịch.
  Phụ đề tay chỉ toàn tiếng động (`[Music]`…) thì tự chuyển sang phụ đề tự sinh.
- **Facebook, Bilibili, RedNote**: video không có phụ đề → app **tự nghe lời** (SenseVoice / Whisper) rồi dịch.
  Từ lúc bấm tới khi nghe tiếng Việt thường chỉ **1–3 giây**.
- **Phụ đề tiếng Việt trên video**: câu đang đọc (chữ lớn) + câu gốc (chữ nhỏ), sát đáy video, nền đen.
  Nút **VI** cạnh nút lồng tiếng để ẩn / hiện (nhớ cho mọi trang).
- **Cửa sổ app**: danh sách câu song ngữ; câu đang đọc tô nền đen + vạch cam và tự cuộn theo; bấm một câu để tua tới đó.
- **Video chờ giọng**: chưa đủ giọng cho mấy câu đầu thì video tạm dừng, đủ là tự phát. Mở lại video đã dịch →
  tự tua về câu nói đầu và **đọc lại từ đầu** (tắt được).
- **Tiếng gốc êm**: tiếng video gốc hạ nhỏ khi đọc, giữ nhỏ giữa các câu liền nhau, trả lại từ từ khi có khoảng lặng.
- **Facebook**: nút **Tự động: Bật / Tắt** riêng (mặc định tắt). Bảng tin không bao giờ tự lồng tiếng; video trôi khỏi
  màn hình thì tự dừng. Reel / trang video riêng: bật Tự động là lướt tới đâu lồng tiếng tới đó.

### Dựng video ngay trong app
- **Xuất lồng tiếng**: một nút ra file `.mp4` hoàn chỉnh (tải video → dịch → tạo giọng → trộn tiếng → vẽ phụ đề),
  không cần phát hay quay màn hình.
- **Timeline nhiều dải** kiểu CapCut: Video (giữ / bỏ), Lời đọc, Cách đọc, Ảnh / GIF, Chữ. Nam châm, hoàn tác / làm lại,
  phóng to tới từng câu. Kéo khối Lời đọc là đổi giờ đọc; kéo mép để giọng đọc vừa khối; `S` tách câu; tự thêm câu mới.
- **Phụ đề kiểu CapCut** (font Be Vietnam Pro): một dòng sát đáy, 3 kiểu, 3 cỡ, cùng kiểu ở khung xem trước, lúc quay và file xuất.
  Ảnh / chữ trên timeline hiện chỉ có khi quay màn hình, chưa gắn vào file Xuất lồng tiếng.
- **Khung xem trước** chạy khớp với lời đọc; **quay màn hình** tự ghép giọng; tab **Cắt & Xuất video** (cắt đoạn, khung dọc 9:16, viền đen, chèn chữ / ảnh / GIF, âm lượng, chất lượng, tự lưu phần đang chỉnh); **quét quảng cáo**.
- **Ô ra lệnh** (Ctrl+K) và **mic** (Ctrl+M): gõ hoặc nói tiếng Việt để cắt đoạn, dời câu, đổi tên riêng, xuất video… App hiện lại điều nó hiểu rồi mới làm.
- **Viền đen** trên / dưới chỉnh riêng bằng cách kéo trên hình; **tên video dịch tiếng Việt** hiện dưới tên gốc; **dọn file phụ** sau khi xuất.
- **Dự án `.hdsplay`**: lưu / mở lại toàn bộ câu, vết cắt, giờ đã dời, cách đọc; tự lưu mỗi 30 giây.

### Dịch
- **Offline trên máy**: Gemma 3 4B, Gemma 4 E4B hoặc Qwen3.5 4B (llama.cpp, card đồ hoạ qua Vulkan).
  Hoặc **LM Studio / máy chủ tương thích OpenAI** trong mạng nhà, hoặc **API** (Claude, OpenAI, Gemini).
- **Dịch trước ~90 giây** theo chỗ đang xem; bật **Dịch hết video khi rảnh** để dịch trọn video ở nền.
- **Bảng thuật ngữ & tên nhân vật** (`data\thuat_ngu.txt`): dòng nào có trong câu đang dịch thì model bắt buộc dùng đúng.
- **Tên người Trung Quốc theo Hán-Việt**: câu tiếng Trung kèm âm Hán-Việt từng chữ cho model; 秦琼 / Qin Qiong → Tần Quỳnh,
  tên phương Tây viết bằng chữ Hán giữ tên gốc (肯尼迪 → Kennedy). Phim cổ trang dùng xưng hô cổ (ta, ngươi, huynh, đệ…).
- **Tên video làm ngữ cảnh**: model biết đang dịch chủ đề gì để chọn từ cho đúng.
- **Ghi nhớ**: bản dịch lưu cache theo video; quay lại video cũ không dịch lại. Tự xuất **`.srt` tiếng Việt** vào `cache\srt\`.
- **Lọc từ vi phạm** khi livestream.

### Giọng đọc
- **Piper** (rất nhanh, 6 giọng), **VieNeu** (tự nhiên nhất, 25 giọng), hoặc giọng có sẵn của Windows / macOS.
- **Dòng "Cách đọc" 🗣** dưới mỗi câu: thấy đúng những gì giọng sẽ đọc và sửa tại chỗ. Từ nước ngoài đã sửa được nhớ cho mọi video.
- **VieNeu đọc từ tiếng Anh bằng âm tiếng Anh thật** (James Bond, New York); tắt được trong mục Giọng đọc.
- **Piper / giọng Windows**: chữ trên màn hình giữ nguyên, riêng câu đưa vào giọng đọc được đổi sang cách đọc kiểu Việt —
  từ điển **123.000+ từ** (sinh từ CMUdict), **600+ tên AI / công nghệ / game / anime** viết tay, viết tắt và chữ ghép
  (GPT → gi pi ti, cuDNN → cu đi en en), cộng từ điển riêng của bạn.
- Câu dài đọc nhanh hơn một chút cho vừa khung (tối đa ×1,3); lời tách từ video được chia thành câu ngắn 1–5 giây cho khớp hình.
- **Audio engine bằng Rust** (`cpal`/WASAPI, resample Catmull-Rom, WSOLA, chuẩn hoá âm lượng, limiter mềm): không rè khi máy bận.

### Tách lời (Facebook / Bilibili / RedNote)
- **SenseVoice-Small** (sherpa-onnx, CPU) cho Trung / Anh / Nhật / Hàn / Quảng Đông: nhanh hơn Whisper nhiều lần,
  có dấu câu. Ngôn ngữ khác dùng **faster-whisper small**.
- Bộ tách lời nạp sẵn một lần, dùng lại cho mọi video; đoạn đầu 12 giây để có tiếng sớm; lưu dần từng đoạn,
  mở lại video thì tách tiếp từ chỗ dừng.
- Bilibili: thử phụ đề CC / phụ đề AI có sẵn trước (cần đăng nhập Bilibili trong Chrome).

### Tải video
- Nút **Tải video** trong app: tải video đang lồng tiếng (yt-dlp + QuickJS đi kèm), tối đa 1080p H.264 / AAC,
  **gắn sẵn phụ đề tiếng Việt** trong file mp4 và kèm file `.vi.srt`. Cần ffmpeg để lấy 720p/1080p.
- Chỉ tải video của bạn, video được phép tải, hoặc để xem riêng — điều khoản YouTube không cho tải khi không có quyền.

---

## Tải và cài

Vào mục **[Releases](../../releases)**, phần **Assets** của bản mới nhất.

### Windows
1. Tải **`HDS-Play-Setup-3.1.0.exe`** và chạy (cài cho tài khoản đang dùng, không cần Admin).
   SmartScreen cảnh báo thì bấm **More info → Run anyway** (app chưa có chứng chỉ ký số; mã nguồn nằm ngay trong kho này).
2. Lần đầu mở, trang **Cài đặt model & giọng** hiện ra → **Tải và cài đặt** (giọng Piper + model dịch, khoảng 3–5 GB).

Yêu cầu: Windows 10 (1809) trở lên, 64-bit. Card 4–6 GB: Gemma 3 4B hoặc Qwen3.5 4B; từ 8 GB: Gemma 4 E4B.

**Bản gói gọn (portable)**: đặt `app\`, `data\`, `config\`, `cache\` chung một thư mục và mở bằng `Chay HDS-Play.cmd`
(biến `HDSPLAY_HOME`) — mọi dữ liệu nằm trong thư mục đó, chép sang máy khác là chạy.

### Mac
1. Tải **`HDS-Play-3.1.0.dmg`**, kéo **HDS-Play** vào **Applications**.
2. Lần đầu macOS chặn: **System Settings → Privacy & Security → Open Anyway**.
3. App hỏi quyền (Mạng cục bộ…) thì **Cho phép**, rồi tải model như bản Windows.

Yêu cầu: Mac chip Apple (M1 trở lên), macOS 14 trở lên.

### Extension Chrome
1. Trong app bấm **Cách cài extension…** (hoặc **Chép đường dẫn thư mục extension**).
2. Chrome → `chrome://extensions` → bật **Developer mode** → **Load unpacked** → chọn thư mục `HDS-Play`.
3. Bấm biểu tượng HDS-Play → **Ghép đôi với app** → trong app bấm **Cho phép**.

Cập nhật extension: bấm ↻ trong `chrome://extensions` — từ bản 1.7 extension **tự chèn lại vào các tab đang mở**, không cần F5.

---

## Cách dùng

| Trang | Làm gì |
|---|---|
| **YouTube** | Mở video có phụ đề → nút **Lồng tiếng** trên thanh điều khiển (hoặc để tự động). Nút **VI** ẩn / hiện phụ đề. |
| **Facebook** | Mở Reel / video → nút **Lồng tiếng FB** góc phải dưới. **Tự động: Bật** để lướt Reel tự lồng tiếng. |
| **Bilibili / RedNote** | Mở video → **Lồng tiếng Bilibili / RedNote** góc phải dưới. |

Trong app, mục **Dịch**: **Dịch hết video khi rảnh**, **Mở lại video: đọc từ đầu**, chọn model / ngôn ngữ gốc.
Mục **Giọng đọc**: chọn giọng, tốc độ, âm lượng giọng và mức hạ tiếng video gốc.

---

## Tuỳ chỉnh: đọc đúng từ tiếng Anh, dịch đúng thuật ngữ

Hai file văn bản trong thư mục `data\` — sửa xong là có hiệu lực ngay, không cần mở lại app.
Bộ mẫu đầy đủ nằm trong **[`du_lieu_mau/`](du_lieu_mau)** (chép vào `data\` của bạn).

**`data\phat_am.txt`** — cách giọng đọc đọc một từ tiếng Anh (`từ = cách đọc`):
```
Seedance = si đen
DeepSeek = đíp sích
MoE = mô
```
Cách đọc phải là âm tiết tiếng Việt hợp lệ (phụ âm cuối chỉ `c ch m n ng nh p t`, cụm phụ âm đầu tách bằng "ờ").
Kiểm tra: `python scripts\vncheck.py` hoặc `from vncheck import reading_ok`.

Với VieNeu, từ tiếng Anh thông thường trong file này được bỏ qua vì giọng tự đọc chuẩn hơn; muốn ép cách đọc riêng thì dùng
**Sửa cách đọc một từ…** trong app (ghi vào phần cuối file, luôn thắng).

Chạy test: `python tests\test_hdsplay.py`.

Thứ tự tra (trước thắng): `phat_am.txt` → `talivedub/ten_rieng.json` → luật số / đuôi file → viết tắt & chữ ghép →
`talivedub/en_vi_doc.json` (CMUdict) → từ model dịch tự phiên âm (`cache\phat_am_tu_dong.json`).

**`data\thuat_ngu.txt`** — bản dịch bắt buộc cho thuật ngữ / tên nhân vật (`nguồn = bản dịch`):
```
秦琼 = Tần Quỳnh
Qin Qiong = Tần Quỳnh
machine learning = học máy
overfitting = quá khớp (overfitting)
```

Sinh lại từ điển phát âm từ CMUdict: tải `cmudict.dict` vào `scripts\` rồi chạy `python scripts\g2v_tao_tu_dien.py --build`.
Hướng dẫn soạn từ điển cho trợ lý AI (Antigravity…): `docs\NHIEM_VU_ANTIGRAVITY_*.md`.

---

## Dịch và đọc trên máy ngoài

Có máy thứ hai trong nhà (Windows) thì cài **TA-LiveSub Server** 1.2+ (file `TA-LiveSub-Server-Setup-1.3.exe` ở mục
Releases), cài model và giọng trong cửa sổ server. Trong HDS-Play, mục **Dịch và đọc trên** chọn **Máy ngoài** →
**Tìm máy** (hoặc gõ IP). Hai máy cùng mạng nhà; tường lửa hỏi thì cho phép mạng **Private**. Mất kết nối thì app tạm
dịch và đọc trên máy này rồi tự nối lại.

Dùng model lớn ở máy khác qua **LM Studio** / máy chủ tương thích OpenAI: chọn **Máy khác** → điền địa chỉ
(ví dụ `http://192.168.1.10:1234/v1`) và tên model.

---

## Tự build từ mã nguồn

- **Windows**: bấm đúp **`build.bat`** (lần đầu 5–15 phút; tự tải Python riêng, thư viện, PyInstaller, Inno Setup vào
  `tools\`, không cài vào hệ thống) → `Output\HDS-Play-Setup-3.1.0.exe`.
  Chạy thử: `pip install -r requirements.txt` rồi `python run.py`.
  Tuỳ chọn: `pip install sherpa-onnx faster-whisper` (tách lời Facebook / Bilibili / RedNote); model SenseVoice
  (`sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`, `model.int8.onnx` + `tokens.txt`) và `silero_vad.onnx`
  đặt vào `data\models\sensevoice\`.
- **Rust audio engine** (`rust_audio/`):
  ```powershell
  cd rust_audio
  $env:PYO3_PYTHON = "..\.venv\Scripts\python.exe"
  cargo build --release
  Copy-Item "target\release\talivedub_audio_rs.dll" "..\talivedub\talivedub_audio_rs.pyd" -Force
  ```
- **Mac** (`mac/`, cần Xcode Command Line Tools): `./build_app.sh` → `build/HDS-Play.app`.

---

## Cấu trúc mã nguồn

| Đường dẫn | Việc |
|---|---|
| `talivedub/controller.py` | Điều phối: nạp phụ đề, dịch theo lô, chờ giọng, hạ tiếng, cầu nối extension |
| `talivedub/translator.py`, `guide.py` | Gọi model dịch; bảng thuật ngữ, gợi ý Hán-Việt, luật tên Trung Quốc |
| `talivedub/voices.py`, `pronounce.py` | Giọng đọc Piper / VieNeu / Windows; đổi từ tiếng Anh sang cách đọc Việt |
| `talivedub/url_extract.py`, `asr_worker.py` | Tách lời video không có phụ đề (SenseVoice / Whisper, ffmpeg, yt-dlp) |
| `talivedub/downloader.py` | Tải video + gắn phụ đề tiếng Việt |
| `talivedub/scheduler.py`, `audio.py` | Lịch đọc theo thời gian video, phát âm thanh (gọi Rust engine) |
| `talivedub/remote*.py` | Máy ngoài (TA-LiveSub Server) và LM Studio |
| `talivedub/*.json` | `en_vi_doc.json` (CMUdict → cách đọc), `ten_rieng.json`, `han_viet.json` |
| `HDS-Play/` | Extension Chrome: YouTube (`yt-*.js`), Facebook / Bilibili / RedNote (`fb-content.js`), popup |
| `rust_audio/` | Audio engine Rust (PyO3) → `talivedub_audio_rs.pyd` |
| `scripts/` | `g2v_tao_tu_dien.py` (sinh từ điển), `vncheck.py` (kiểm tra âm tiết), gom giấy phép |
| `du_lieu_mau/` | Bộ `phat_am.txt`, `thuat_ngu.txt` mẫu |
| `mac/` | Bản Mac (Swift / SwiftUI) |
| `installer.iss` | File cài Windows (Inno Setup) |

---

## Giấy phép và ghi công

- Mã nguồn HDS-Play (Windows, Mac, extension): **[MIT](LICENSE)**.
- Thư viện, model và giọng đọc bên thứ ba giữ giấy phép riêng, ghi công trong **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**.
- Model **không** nằm trong kho này hay file cài: app tải từ trang gốc khi bạn bấm cài. Khi dùng, tuân theo giấy phép
  từng model (ví dụ Gemma: [Terms of Use](https://gemma.ai/resources/terms/),
  [Prohibited Use Policy](https://gemma.ai/resources/prohibited-use/)).
- Dữ liệu dùng để dựng từ điển: [CMU Pronouncing Dictionary](https://github.com/cmusphinx/cmudict) (BSD),
  Unicode Unihan (`kVietnamese`, qua gói `unicode-vietnamese-readings`), SenseVoice (FunAudioLLM, qua sherpa-onnx).
- Video, phụ đề và âm thanh bạn xem thuộc bản quyền chủ sở hữu. Khi tải hoặc đăng lại nội dung đã lồng tiếng,
  tuân theo chính sách của chủ video và nền tảng.
