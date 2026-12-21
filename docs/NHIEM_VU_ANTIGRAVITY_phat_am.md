# Nhiệm vụ cho Antigravity: bổ sung cách đọc từ tiếng Anh cho giọng đọc HDS-Play

## Bối cảnh
- App: `G:\hdsplay\Hds-Player\app` (Python). Giọng đọc Piper / VieNeu chỉ đọc được âm tiết tiếng Việt,
  nên từ tiếng Anh trong câu dịch phải đổi thành "cách đọc kiểu Việt" trước khi đưa vào giọng.
- Code: `talivedub/pronounce.py` (hàm `PRON.normalize(text)`). Chữ trên màn hình / file .srt KHÔNG đổi.
- Thứ tự tra (cái trước thắng):
  1. `G:\hdsplay\Hds-Player\data\phat_am.txt` — từ điển người dùng
  2. `BUILTIN` trong `talivedub/pronounce.py` — ~270 từ chuyên ngành viết tay
  3. `talivedub/tts_rules_base.py` — luật cũ (đuôi file, số, viết tắt)
  4. Viết tắt IN HOA còn lại → đọc từng chữ cái
  5. `talivedub/en_vi_doc.json` — 30.000 từ thông dụng, sinh tự động từ CMUdict (`scripts/g2v_tao_tu_dien.py`)
  6. `cache/phat_am_tu_dong.json` — tên lạ, model Gemma tự phiên âm

## Việc cần làm
**CHỈ ghi vào `G:\hdsplay\Hds-Player\data\phat_am.txt`** (không sửa code). Mỗi dòng:
```
Từ tiếng Anh = cách đọc
```
1. Bổ sung **500–1000 từ** hay gặp trong video AI / công nghệ / làm phim / game / mạng xã hội / tên người nổi tiếng
   mà danh sách hiện có chưa có hoặc đọc chưa hay. Ưu tiên: tên model AI, công cụ, hãng, thuật ngữ dựng phim, ComfyUI node.
2. Rà lại `talivedub/en_vi_doc.json`: lấy ~300 từ hay gặp nhất trong video công nghệ, từ nào đọc nghe lạ thì ghi bản đúng vào `phat_am.txt`.
3. Từ có nhiều chữ (ví dụ `Stable Diffusion`, `After Effects`) ghi nguyên cụm.

## Quy tắc viết cách đọc (bắt buộc)
- Chỉ dùng **âm tiết tiếng Việt hợp lệ có dấu**, cách nhau dấu cách. KHÔNG để cụm chữ Latin lạ:
  không `ck`, `ph` cuối, `s`/`z`/`l`/`r`/`d`/`b`/`f`/`v` ở cuối âm tiết. Phụ âm cuối chỉ được: `c ch m n ng nh p t` hoặc nguyên âm.
  Sai: `đíp síck` (giọng đọc thành "si k"). Đúng: `đíp sích`.
- Âm tiết kết bằng p/t/c/ch thường mang dấu sắc: `ắp lốt`, `đíp sích`, `cờ lích`.
- Phụ âm ghép đầu tách bằng "ờ": `stream` → `xờ trim`, `prompt` → `pờ rom`, `flow` → `phờ lâu`.
- Viết tắt đọc từng chữ cái theo kiểu Việt: A ây, B bi, C xi, D đi, E i, F ép, G gi, H ếch, I ai, J giây, K cây,
  L eo, M em, N en, O ô, P pi, Q kiu, R a, S ét, T ti, U iu, V vi, W đáp bờ liu, X ích, Y oai, Z dét.
- Đọc theo cách người Việt làm nội dung công nghệ hay nói, gần tiếng Anh, không đánh vần cứng.

Ví dụ chuẩn (đã được chủ app duyệt):
```
Seedance = si đen
DeepSeek = đíp sích
Higgsfield = hích phiu
ComfyUI = com phi iu ai
workflow = uốc phờ lâu
Nvidia = en vi đi a
ChatGPT = chát gi pi ti
YouTube = diu túp
```

## Kiểm tra trước khi báo xong
Chạy trong `G:\hdsplay\Hds-Player\app`:
```
.venv\Scripts\python.exe -c "from talivedub.pronounce import PRON; from pathlib import Path; PRON.setup(Path(r'..\data'), Path(r'..\cache')); print(PRON.normalize('Dùng DeepSeek và Seedance trên Higgsfield để render video 4K'))"
```
Kết quả không được còn chữ Latin (trừ số). Gửi lại: số từ đã thêm + 20 ví dụ tiêu biểu.

## Không được làm
- Không sửa file code `.py`, không đổi `en_vi_doc.json`, không xoá dòng sẵn có trong `phat_am.txt` (chỉ thêm / sửa).
