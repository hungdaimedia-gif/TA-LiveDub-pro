# Nhiệm vụ cho Antigravity: bảng thuật ngữ & tên nhân vật cho model dịch HDS-Play

## Bối cảnh
- Model dịch (Gemma) nhận thêm bảng `G:\hdsplay\Hds-Player\data\thuat_ngu.txt`. Mỗi dòng `nguồn = bản dịch`.
  Dòng nào xuất hiện trong lô câu đang dịch thì model BẮT BUỘC dùng đúng bản dịch đó (code: `talivedub/guide.py`).
- Câu tiếng Trung đã có sẵn gợi ý âm Hán-Việt từng chữ; bảng này dùng để chốt tên cho đúng và thống nhất.

## Việc cần làm — CHỈ ghi vào `data\thuat_ngu.txt` (giữ các dòng đang có)
1. **Tên nhân vật / địa danh / môn phái** trong phim, truyện Trung Quốc hay gặp (Kim Dung, Cổ Long, Tam Quốc, Tây Du,
   Thủy Hử, Phong Thần, phim cung đấu, tiên hiệp, Tần Quỳnh / Tùy Đường…). Mỗi tên ghi **2 dòng**: chữ Hán giản thể và pinyin.
   ```
   秦琼 = Tần Quỳnh
   Qin Qiong = Tần Quỳnh
   程咬金 = Trình Giảo Kim
   Cheng Yaojin = Trình Giảo Kim
   ```
   Chữ phồn thể khác giản thể thì thêm dòng phồn thể (秦瓊 = Tần Quỳnh).
2. **Người thật Trung Quốc hay được nhắc** (chính trị, lịch sử, doanh nhân, nghệ sĩ): 习近平 = Tập Cận Bình, 毛泽东 = Mao Trạch Đông,
   马云 = Mã Vân (Jack Ma)… kèm dòng pinyin.
3. **Thuật ngữ công nghệ / AI / làm phim**: quyết định dịch hay giữ nguyên, ví dụ `prompt = câu lệnh (prompt)`,
   `workflow = quy trình`, `render = render`, `checkpoint = checkpoint`, `upscale = phóng to (upscale)`.
4. Mục tiêu: 1.000–3.000 dòng.

## Quy tắc
- Tên Trung Quốc → **Hán-Việt, viết hoa từng âm tiết**, không dùng pinyin, không dịch nghĩa.
- Tên phương Tây viết bằng chữ Hán (肯尼迪, 林登·约翰逊) → tên gốc phương Tây (Kennedy, Lyndon Johnson).
- Không ghi trùng nguồn; không sửa code; không xoá dòng có sẵn.

## Kiểm tra
```
.venv\Scripts\python.exe -c "from talivedub.guide import GLOSSARY, han_viet; from pathlib import Path; GLOSSARY.setup(Path(r'..\data')); print(len(GLOSSARY.items)); print(GLOSSARY.match(['秦琼 和 Cheng Yaojin']))"
```
Gửi lại: số dòng đã thêm + 20 ví dụ.
