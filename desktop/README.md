# TA-LiveDub · bản thử Tauri 2

Bản thử nhỏ để đánh giá hướng đa nền tảng: một cửa sổ Tauri phát file giọng đọc WAV qua lõi Rust
`crates/dub-audio` (tách từ `rust_audio`, không phụ thuộc Python). Chưa có dịch, phụ đề hay extension.

## Tải bản build sẵn

GitHub → tab **Actions** → **Tauri preview** → lần chạy mới nhất → mục **Artifacts**:

- `ta-livedub-tauri-windows`: bộ cài `.exe` (cài cho tài khoản đang dùng, không cần Admin)
- `ta-livedub-tauri-macos-apple-silicon`: `.dmg` (chưa ký, mở bằng **Open Anyway** như bản chính)
- `ta-livedub-tauri-linux`: `.deb` và `.AppImage`

## Build trên Windows bằng một cú bấm

Cần Rust và Node.js LTS. Bấm đúp `desktop\build-windows.cmd`: script chạy test lõi, build rồi mở thư mục chứa bộ cài.

## Chạy từ mã nguồn

Cần Rust (stable) và Node 20+. Trên Linux cài thêm `libwebkit2gtk-4.1-dev libasound2-dev`.

```bash
cd desktop
npm install
npm run dev        # chạy thử
npm run build      # tạo bộ cài cho máy đang dùng
```

Kiểm tra lõi: `cargo test -p dub-audio`. Đo tốc độ: `cargo run -p dub-audio --release --example bench`.

## Thử gì

1. Xem app nhận đúng loa/tai nghe; đổi thiết bị mặc định rồi bấm **Kiểm tra lại loa**.
2. Chọn một file WAV giọng Piper/VieNeu, phát ở 1,0× và 1,3×, nghe có rè hay vỡ tiếng không.
3. Bấm **Dừng (nhỏ dần)** giữa câu: tiếng phải nhỏ dần trong 0,25 giây, không bụp.
4. So kích thước bộ cài với bản Python hiện tại.
