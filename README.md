# HDS-Play

> Bản 3.1.0: lần đầu mở, cài đặt, cache bản dịch và API key của bản trước được chép sang tên mới; thư mục model / giọng đã tải giữ nguyên chỗ.

Lồng tiếng Việt cho video, với **Audio Engine viết bằng Rust (`cpal`)**, **chuẩn hóa phát âm tiếng Anh cho TTS**, **tải & dịch nhanh link Facebook Reel / TikTok / YouTube ngắn**, và hỗ trợ nối trực tiếp **`Qwen4-35B-A3B-TMM5` (`tuminh_server.exe`)**.

## Cập nhật tháng 12/2026 (nhánh `hds-play-3.1`)

**Xem video**
- **Phụ đề tiếng Việt trên video** (YouTube, Facebook, Bilibili, RedNote): câu đang đọc + câu gốc nhỏ, sát đáy video, nền đen.
  Nút **VI** ẩn / hiện phụ đề (nhớ cho mọi trang). Trong app: câu đang đọc tô nền đen + vạch cam, tự cuộn theo.
- **Mở lại video đã dịch → đọc lại từ đầu**; dịch xong lô đầu là tự tua về câu nói đầu và tự phát (cả Facebook / RedNote).
- **Dịch hết video khi rảnh** (công tắc trong app) → bản dịch + file `.srt` tiếng Việt đầy đủ, lưu ở `cache\srt\`.
- **Facebook**: nút **Tự động: Bật/Tắt** riêng (mặc định tắt). Bảng tin không bao giờ tự lồng tiếng; trôi khỏi màn hình thì tự dừng.
- Tiếng video gốc giữ nhỏ giữa các câu liền nhau, trả / hạ tiếng êm (hết cảm giác giật).
- Extension cập nhật xong **tự chèn lại vào các tab đang mở** (không phải F5); tab cũ mất liên lạc tự gỡ nút.

**Tách lời (Facebook / Bilibili / RedNote)**
- **SenseVoice-Small** (sherpa-onnx, `talivedub/asr_worker.py`) thay Whisper cho Trung / Anh / Nhật / Hàn:
  đoạn 12 s đầu tách trong ~0,3 s, có dấu câu; **từ lúc bấm tới khi có tiếng Việt ~1–3 s** (trước 8–10 s).
  Model: `data\models\sensevoice\` (bản `2024-07-17` int8 — bản `2025-09-09` nhận sai ngôn ngữ). Whisper giữ làm dự phòng.
- Bộ tách lời nạp sẵn một lần, dùng lại cho mọi video; lưu dần từng đoạn, mở lại tách tiếp từ chỗ dừng.
- Mỗi khung phụ đề tối đa 2 câu (đỡ phải đọc nhanh ×1,3); Bilibili: thử phụ đề CC / AI có sẵn (cần đăng nhập) trước khi tự nghe.

**Tải video**: nút **Tải video** trong app (yt-dlp đi kèm `tools\YtDlp` + QuickJS), 1080p H.264, gắn sẵn phụ đề tiếng Việt.

**Đọc đúng từ tiếng Anh** (`talivedub/pronounce.py`, tra bảng băm O(1), ~0,03 ms/câu)
1. `data\phat_am.txt` (từ điển người dùng) → 2. `ten_rieng.json` (628 tên AI / công nghệ / game / anime, viết tay)
→ 3. luật cũ (số, đuôi file) → 4. viết tắt / chữ ghép (ReLU, cuDNN, k-means…) → 5. `en_vi_doc.json`
(**123.493 từ**, sinh từ CMUdict bằng `scripts/g2v_tao_tu_dien.py --build`) → 6. từ Gemma tự phiên âm.
Mọi cách đọc đều qua bộ kiểm tra âm tiết tiếng Việt (`talivedub/vn_syllable.py`).

**Dịch chuẩn hơn** (`talivedub/guide.py`)
- Bảng thuật ngữ / tên nhân vật `data\thuat_ngu.txt` (chỉ dòng có trong lô câu mới được gửi cho model).
- Câu tiếng Trung kèm gợi ý **âm Hán-Việt** từng chữ (`han_viet.json`: Unihan + ~600 chữ họ / tên / cổ trang chỉnh tay);
  luật: tên Trung Quốc → Hán-Việt (秦琼 → Tần Quỳnh, Qin Qiong → Tần Quỳnh), tên phương Tây viết bằng chữ Hán → tên gốc.
- Tên video gửi kèm để model hiểu chủ đề.

**Dữ liệu mẫu**: `du_lieu_mau/phat_am.txt` (1.231 mục) và `du_lieu_mau/thuat_ngu.txt` (2.194 mục) — chép vào `data\` của bạn.

**Bản gói gọn**: biến `HDSPLAY_HOME` (xem `Chay HDS-Play.cmd`) → `config\`, `cache\`, `data\` nằm chung một thư mục.

## Những nâng cấp mới trong bản Pro

1. **Rust Audio Engine (`rust_audio/` → `talivedub/talivedub_audio_rs.pyd`):**
   - Thay thế luồng phát `sounddevice` (dễ bị rè/underrun khi CPU bận dịch do Python GIL/GC) bằng **`cpal` native WASAPI** chạy không khóa (tự thích ứng số kênh & sample rate của thiết bị Windows).
   - Thay `np.interp` tuyến tính bằng nội suy bậc 3 **Catmull-Rom** (resample `10s` audio `22kHz → 48kHz` trong `4.18ms` vs `7.86ms` Python, nhanh hơn `1.9×`) và `WSOLA` native trong Rust.
   - Tích hợp **chuẩn hóa âm lượng (`RMS=0.14`)** + **`tanh` soft-limiter** giúp giọng đọc đồng đều và ấm hơn, không bị gắt/vỡ đỉnh sóng.
2. **Tải & dịch nhanh link ngoài YouTube (`talivedub/url_extract.py` + `talivedub/ui_main.py`):**
   - Thêm thanh **Dán link Facebook Reel / TikTok / YouTube ngắn** ngay trên màn hình chính: tự tải audio nhẹ qua `yt-dlp`, chuyển `16 kHz mono` bằng `ffmpeg`, và tách câu `.srt` bằng Whisper local (`$0`) để dịch & đọc ngay trong app.
3. **Chuẩn hóa phát âm tiếng Anh cho TTS (`talivedub/voices.py`):**
   - Tự động phiên âm các từ viết tắt & tên riêng (`OpenAI`, `Anthropic`, `Claude`, `API`, `token`, `MCP`...) qua `_normalize_tts_text()` trước khi gửi vào Piper/VieNeu, trong khi phụ đề `.srt` và giao diện vẫn giữ nguyên tiếng Anh chuẩn.
4. **Kết nối `Qwen4-35B-A3B-TMM5` (`tuminh_server.exe` CUDA):**
   - Đo thực tế `30` câu (`625s` ≈ `10m 25s` video YouTube) trên `RTX 3060 Ti 8 GB`:
     - `Gemma 3 4B` (`llama-server` Vulkan): `61.87s` / lô 5 câu.
     - `Gemma 4 E4B` (`llama-server` Vulkan): `624.55s` cho `30` câu (`1.0×` realtime).
     - **`Qwen4-35B-A3B-TMM5 Q4`** (`tuminh_server.exe` CUDA, `--ctx 16384 --mtp-k 2`): **`119.45s`** cho `30` câu (**`5.23×` realtime** — nhanh hơn `5.23×`).
   - Chọn chế độ **LM Studio** → điền `http://127.0.0.1:8092/v1` (model `qwen4_35b_a3b_q4`) để dùng.

### Build lại Rust Audio Engine (Windows)
```powershell
cd rust_audio
$env:PYO3_PYTHON = "..\.venv\Scripts\python.exe"
cargo build --release
Copy-Item "target\release\talivedub_audio_rs.dll" "..\talivedub\talivedub_audio_rs.pyd" -Force
```

---

## Tính năng gốc

- **Lồng tiếng YouTube trong Chrome**: bấm một nút trên video có phụ đề (phụ đề tay hoặc phụ đề tự sinh).
  Câu bị YouTube cắt ngang khi xuống dòng được ghép lại thành câu trọn vẹn trước khi dịch và đọc.
- **Dịch offline** bằng model trên máy: Gemma 3 4B, Gemma 4 E4B hoặc Qwen3.5 4B. Hoặc dịch bằng **LM Studio** ở máy
  khác trong nhà, hoặc API (Claude, OpenAI, Gemini).
- **Giọng đọc tiếng Việt**: Piper (rất nhanh, 6 giọng) và VieNeu (tự nhiên nhất, 25 giọng), hoặc giọng có sẵn của
  Windows / macOS.
- **Video chờ giọng**: chưa có giọng cho mấy câu đầu thì app giữ video dừng, đủ giọng mới phát. Câu dài được đọc
  nhanh hơn một chút cho vừa khe.
- **Máy ngoài (mới ở 3.0)**: có máy thứ hai trong nhà chạy **TA-LiveSub Server** (của app anh em
  [TA-LiveSub](../../../TA-LiveSub)) thì máy đó dịch và tạo giọng đọc, máy xem video chỉ phát tiếng, nên mát và nhẹ hơn.
- **Lọc từ vi phạm** khi livestream; xuất phụ đề tiếng Việt ra file `.srt`.

## Tải và cài

Vào mục **[Releases](../../releases)** của trang này, phần **Assets** của bản mới nhất.

### Windows
1. Tải **`HDS-Play-Setup-3.1.0.exe`** và chạy. App cài cho riêng tài khoản đang dùng, không cần quyền Admin.
   Nếu Windows SmartScreen cảnh báo, bấm **More info → Run anyway** (app chưa mua chứng chỉ ký số; mã nguồn đầy đủ
   nằm ngay trong kho này).
2. Lần đầu mở, trang **Cài đặt model & giọng** tự hiện → bấm **Tải và cài đặt** (giọng Piper + model dịch, khoảng
   3–5 GB). Máy đã có TA-LiveSub thì giọng đọc dùng chung, không tải lại.

Yêu cầu: Windows 10 (1809) trở lên, 64-bit. Model dịch chạy bằng card đồ hoạ (Vulkan: NVIDIA, AMD, Intel);
card 4–6 GB chọn Gemma 3 4B hoặc Qwen3.5 4B, card từ 8 GB chọn Gemma 4 E4B.

### Mac
1. Tải **`HDS-Play-3.1.0.dmg`**, mở ra, kéo **HDS-Play** vào **Applications**.
2. Mở app lần đầu, macOS sẽ chặn (app chưa đăng ký với Apple): vào **System Settings → Privacy & Security**, kéo
   xuống, bấm **Open Anyway** rồi nhập mật khẩu máy. Từ lần sau mở bình thường.
3. App hỏi quyền (Mạng cục bộ…) thì bấm **Cho phép**. Trang cài đặt model hiện ra → bấm tải như bản Windows.

Yêu cầu: Mac chip Apple (M1 trở lên), macOS 14 trở lên. Mac chip Intel không chạy được.

### Cài extension Chrome (cả hai bản)
1. Trong app bấm **Cách cài extension…** (hoặc **Chép đường dẫn thư mục extension**).
2. Chrome → `chrome://extensions` → bật **Developer mode** → **Load unpacked** → chọn thư mục extension app chỉ.
3. Bấm biểu tượng HDS-Play trên thanh Chrome → **Ghép đôi với app** → app hỏi thì bấm **Cho phép**.
4. Mở video YouTube có phụ đề → bấm **Lồng tiếng video này**.

## Dịch và đọc trên máy ngoài

Trên máy thứ hai (Windows), cài **TA-LiveSub Server** bản 1.2 trở lên (file `TA-LiveSub-Server-Setup-1.3.exe` có sẵn ở
mục Releases của kho này) rồi cài model dịch và giọng đọc ngay trong cửa sổ server. Trong HDS-Play, mục
**Dịch và đọc trên** chọn **Máy ngoài** → **Tìm máy** (hoặc gõ IP máy đó). Hai máy phải cùng mạng nhà; tường lửa
Windows hỏi thì cho phép mạng **Private**. Mất kết nối giữa chừng: app tạm dịch và đọc trên máy này (nếu đã cài) và
tự nối lại. Chọn **Máy này** thì app chạy độc lập như cũ.

## Tự build từ mã nguồn

- **Windows** (thư mục gốc): bấm đúp **`build.bat`**. Lần đầu cần mạng, mất khoảng 5–15 phút; script tự tải Python
  riêng, thư viện, PyInstaller và Inno Setup vào thư mục `tools`, không cài gì vào hệ thống. Kết quả:
  `Output\HDS-Play-Setup-3.1.0.exe`. Chạy thử không đóng gói: `pip install -r requirements.txt` rồi `python run.py`.
- **Mac** (thư mục `mac/`, cần Xcode Command Line Tools): `cd mac && ./build_app.sh` → `build/HDS-Play.app`;
  đóng gói: `tools/make_dmg.sh` → `dist/HDS-Play-<phiên bản>.dmg`. Kiểm tra lõi: `tests/run_core_tests.sh`.

## Cấu trúc mã nguồn

| Thư mục / file | Việc |
|---|---|
| `talivedub/` | App Windows (Python + PySide6): đọc phụ đề, ghép câu, dịch theo lô, giọng đọc, lịch đọc, giao diện |
| `talivedub/remote.py`, `remote_dub.py` | Chế độ Máy ngoài: nói chuyện với TA-LiveSub Server |
| `resources/tts/*.py` | Script giọng đọc (Piper, VieNeu), dùng chung với bản Mac |
| `HDS-Play/` | Extension Chrome **HDS-Play** (dùng chung cho Windows và Mac) |
| `mac/Sources/DubCore` | Lõi bản Mac (Swift): phụ đề, ghép câu, dịch, lịch đọc |
| `mac/Sources/DubMac` | App Mac (SwiftUI), cầu nối extension, giọng đọc, máy ngoài |
| `scripts/collect_licenses.py` | Gom giấy phép các thư viện vào app Windows lúc build |
| `installer.iss`, `installer-license.txt` | File cài Windows (Inno Setup) và trang giấy phép người cài phải đồng ý |

## Giấy phép và ghi công

- Mã nguồn HDS-Play (Windows, Mac, extension): **[MIT](LICENSE)**.
- Thư viện, model và giọng đọc của bên thứ ba giữ giấy phép riêng, ghi công đầy đủ trong
  **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**. File cài Windows hiện trang giấy phép để người dùng đồng ý
  trước khi cài và chép toàn văn giấy phép vào `_internal\licenses`.
- Model **không** nằm trong kho này hay trong file cài: app tải từ trang gốc khi bạn bấm cài. Khi dùng, bạn tuân theo
  giấy phép của từng model, ví dụ Gemma 3 theo [Gemma Terms of Use](https://gemma.ai/resources/terms/) và
  [Prohibited Use Policy](https://gemma.ai/resources/prohibited-use/).
- Video và phụ đề bạn xem thuộc bản quyền của chủ sở hữu. App không tải video về; khi đăng lại nội dung đã lồng tiếng,
  hãy tuân theo chính sách của chủ video và nền tảng.
