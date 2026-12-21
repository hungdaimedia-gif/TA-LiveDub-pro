# Ghi chú kỹ thuật: Bắt link Media trực tiếp từ Chrome cho HDS-Play (RedNote / Facebook / Bilibili)

## 1. Vấn đề trước đây
- `HDS-Play` gửi URL trang web (Facebook, Bilibili, RedNote...) sang Python để `yt-dlp` tự tải audio.
- Với **RedNote (`rednote.com` / `xiaohongshu.com`)**: `yt-dlp` không có phiên đăng nhập nên bị chuyển hướng sang `/login`.
- Với **Facebook**: khi trang đổi cấu trúc HTML, `yt-dlp` hay báo lỗi `ERROR: The extracted extension ('html') is unusual`.

## 2. Giải pháp (học theo cơ chế `Ghost-Downloader-3` / `cat-catch`)
Thay vì để `yt-dlp` đi cào lại trang web từ đầu, extension Chrome `HDS-Play` tự bắt chính luồng `.mp4` / `.m4a` / `.m3u8` mà trình phát video trên tab đã đăng nhập đang tải:

1. **`HDS-Play/manifest.json`**
   - Thêm quyền `"webRequest"` và `"https://*/*"`.
   - Gắn `fb-content.js` chạy thêm trên `https://www.rednote.com/*` và `https://www.xiaohongshu.com/*`.
2. **`HDS-Play/background.js`**
   - Dùng `chrome.webRequest.onSendHeaders` (`requestHeaders`, `extraHeaders`) để lưu lại `Referer`, `User-Agent`, `Cookie` theo `requestId`.
   - Dùng `chrome.webRequest.onResponseStarted` (`responseHeaders`) để lọc các response là `audio/*`, `video/*`, `.m3u8`, `.mpd`, `.mp4`, `.m4a` (bỏ qua YouTube và các mảnh quá nhỏ `< 40 KB`; nếu URL có `bytestart`/`byteend` thì xóa 2 tham số này để lấy nguyên file).
   - Ưu tiên `audio` hơn `video`, lưu theo `tabId` trong `tabMedia` (tự xóa khi đổi URL hoặc đóng tab).
   - Khi nhận `video_url` từ content script, đính kèm `mediaUrl` + `mediaHeaders` vào payload gửi lên `/v1/video_url`.
3. **`HDS-Play/fb-content.js`**
   - Nhận diện `rednote.com` / `xiaohongshu.com` (`xhs_<id>`) và lấy tiêu đề trang sạch.
4. **`talivedub/bridge.py` & `talivedub/controller.py`**
   - Truyền `mediaUrl` và `mediaHeaders` từ `/v1/video_url` vào `stream_srt_from_url(...)`.
5. **`talivedub/url_extract.py`**
   - Nếu có `media_url` + `media_headers`: **bỏ qua `yt-dlp`**, dùng thẳng `ffmpeg -headers ... -i "<media_url>"` cắt 30s đầu tiên thành WAV 16 kHz -> `faster-whisper` tách lời -> dịch `Gemma 4 E4B` -> đọc `VieNeu-TTS`.
   - Nếu `media_url` hết hạn hoặc chỉ là luồng không có tiếng -> tự động fallback về `yt-dlp`.

## 3. Lưu ý khi sử dụng
- Sau khi sửa extension, vào `chrome://extensions` bấm **Reload (`↻`)** ở **HDS-Play**.
- Khi mở video trên **RedNote / Facebook**, để video chạy khoảng 1–2 giây để Chrome phát sinh request media rồi mới bấm dịch (hoặc bật **Tự động lồng tiếng**).

