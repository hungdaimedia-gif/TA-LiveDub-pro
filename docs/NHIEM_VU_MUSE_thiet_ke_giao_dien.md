# Nhiệm vụ cho Muse: thiết kế lại HDS-Play

Bạn là nhà thiết kế sản phẩm. Vòng này chỉ làm HÌNH THIẾT KẾ, không viết code ứng dụng.

## 1. Sản phẩm

HDS-Play lồng tiếng Việt trực tiếp cho video nước ngoài trên Chrome (YouTube, Facebook, Bilibili, RedNote).
Có hai phần chạy cùng nhau:
- Ứng dụng Windows: dịch, tạo giọng đọc, cài đặt.
- Extension Chrome: nút bấm trên trang video và cửa sổ nhỏ khi bấm icon.

Câu mô tả: "Mở video nước ngoài, nghe tiếng Việt."

## 2. Người dùng

Thiết kế phải dùng được cho cả ba người:
- Học sinh 14 tuổi xem Reel, quen điện thoại.
- Người đi làm 35 tuổi xem bài học, bài giảng.
- Người 65 tuổi xem phim, mắt kém, không biết "model", "API", "SRT" là gì.

Bài kiểm tra: người 65 tuổi mở lần đầu, tự lồng tiếng được một video trong 1 phút, không cần ai chỉ.

## 3. Vấn đề của giao diện hiện tại

- Nền đen, chữ nhỏ, nét mảnh, chữ xám nhạt: khó đọc.
- Thẻ kính và viền phát sáng: rối, giống phần mềm kỹ thuật.
- Màn hình chính có quá nhiều nút ngang hàng nhau.
- Mục cài đặt lộ hết phần kỹ thuật cho người mới.
- Ứng dụng, cửa sổ extension và nút trên video có ba kiểu khác nhau.

## 4. Nguyên tắc bắt buộc

1. Mỗi màn hình có đúng một nút chính.
2. Chữ thường từ 15 px trong ứng dụng, 14 px trong extension. Không dùng nét mảnh (300 trở xuống).
3. Tương phản chữ và nền đạt WCAG AA (4.5:1).
4. Vùng bấm tối thiểu 40 px. Icon quan trọng luôn có chữ đi kèm.
5. Trạng thái không chỉ dựa vào màu: thêm chữ hoặc hình (Đang bật / Đang tắt).
6. Dùng từ thường ngày: "Giọng đọc", "Phụ đề", "Tự động". Phần kỹ thuật nằm trong "Nâng cao".
7. Có giao diện sáng và tối, cùng một bố cục.
8. Phông chữ miễn phí, hiển thị đủ dấu tiếng Việt (thử với: "Lồng tiếng Việt, Ẩn phụ đề, Nghỉ, Dừng").
9. Dựng được bằng PySide6 (ứng dụng) và HTML/CSS (extension). Không dựa vào hiệu ứng 3D hay làm mờ nền nặng.

Tránh: neon, kính mờ, viền phát sáng, chuyển màu tím-xanh kiểu "AI", hình robot, não, tia lấp lánh.
Cảm giác cần có: thân thiện, sáng sủa, tin cậy.

## 5. Logo

- Ý cần nói: tiếng nước ngoài biến thành tiếng Việt khi xem video.
- Gợi ý chất liệu: nút phát, bong bóng thoại, sóng âm, dấu thanh tiếng Việt. Chọn tối đa HAI, đừng ghép hết.
- Phải nhận ra được ở 16×16 px. Icon không chứa chữ "HDS" hay "HDS-Play".
- Đẹp khi chỉ có một màu, trên cả nền trắng và nền đen.
- Không giống logo YouTube, Google Dịch, Facebook hay ứng dụng có sẵn. Không dùng quốc kỳ.

Giao cho MỖI hướng: icon vuông; icon kèm chữ HDS-Play; bản một màu; ảnh thử ở 16, 32, 48, 128 px.

## 6. Màn hình cần thiết kế

### A. Extension
- A1. Tab nhỏ ở mép phải trang video, rộng khoảng 40 px: Đang bật, Đang tắt, Đang lồng tiếng.
- A2. Bảng mở ra từ tab, rộng khoảng 280 px: nút "Lồng tiếng Việt", thanh tiến độ, công tắc Phụ đề, công tắc Tự động.
- A3. Cửa sổ khi bấm icon trên Chrome, rộng 330 px: trạng thái kết nối, video đang mở, nút chính, chọn giọng, âm lượng gốc, tự động.
- A4. Cửa sổ A3 khi chưa mở ứng dụng và khi lỗi: nói rõ phải làm gì, có một nút để sửa.
- A5. Phụ đề hiện trên video: nền đen, chữ trắng, tối đa 2 dòng.

### B. Ứng dụng Windows (thiết kế ở 1240×820, thu nhỏ nhất 980×640)
- B1. Lần đầu mở: 3 bước (cài extension, chọn giọng và nghe thử, mở video thử).
- B2. Màn hình chính khi chưa có video: ô dán link và hướng dẫn một câu.
- B3. Màn hình chính khi đang lồng tiếng: tên video, danh sách câu (gốc và tiếng Việt), câu đang đọc nổi bật, phát/dừng, tiến độ. "Tải video", "Xuất phụ đề", "Dịch lại" gom vào nhóm phụ.
- B4. Cài đặt: Giọng đọc, Phụ đề, Tự động, Giao diện. Mục "Nâng cao" thu gọn, chứa model dịch, máy chủ mạng LAN, API, bộ nhớ đệm.

### C. Tài khoản (chỉ là bản nháp cho tương lai)
- C1. Đăng nhập: "Tiếp tục với Google", hoặc email nhận mã. KHÔNG có ô mật khẩu. Luôn có nút "Dùng không cần tài khoản".
- C2. Tài khoản của tôi: tên, email, gói, ngày hết hạn, thiết bị đang dùng, đăng xuất.
- C3. Ảnh đại diện nhỏ trong A3 và B3: chưa đăng nhập và đã đăng nhập.
- C4. Trang web quản trị: danh sách người đăng ký, tìm kiếm, gói, trạng thái, khoá/mở. Dữ liệu mẫu phải ghi rõ là mẫu.
- Không tự nghĩ ra giá tiền. Ghi "[giá]" ở chỗ cần giá.

### D. Điện thoại (bản nháp cho tương lai, khung 390×844)
Hiện HDS-Play chưa chạy trên điện thoại. Vẽ để logo, màu và kiểu nút dùng chung được về sau.
- D1. Trang chủ: ô dán link, video xem gần đây.
- D2. Xem video có lồng tiếng: video, phụ đề, phát/dừng, chọn giọng, công tắc Phụ đề. Nút chính nằm trong tầm ngón cái.
- D3. Đăng nhập và Tài khoản: cùng nội dung C1 và C2. Đây là trang web, cần bản điện thoại và bản máy tính.
- Vùng bấm trên điện thoại tối thiểu 48 px, chữ thường từ 16 px.

## 7. Làm theo hai vòng

VÒNG 1, làm xong thì DỪNG để tôi chọn:
- 3 hướng khác nhau thật sự (không chỉ đổi màu).
- Mỗi hướng gồm: logo, bảng màu, phông chữ, màn hình A2 (extension), B3 (ứng dụng Windows), D2 (điện thoại).
- Mỗi hướng kèm 2 câu: vì sao hợp với mọi lứa tuổi, điểm yếu là gì.
- Cả 3 hướng dùng cùng nội dung mẫu để dễ so sánh.

VÒNG 2, sau khi tôi chọn một hướng:
- Toàn bộ màn hình ở mục 6, có bản sáng và tối.
- Các trạng thái: bình thường, rê chuột, đang tải, lỗi, bị khoá.
- Bảng thông số: mã màu hex, cỡ chữ, khoảng cách, độ bo góc, chiều cao nút.

## 8. File bàn giao

- Logo: SVG vector thật (không nhúng ảnh PNG vào SVG) và PNG 16, 32, 48, 128, 512 nền trong suốt.
- Màn hình: PNG đúng kích thước, tên theo mã (A2_huong1_toi.png).
- `thong_so.md`: bảng thông số.
- Ghi nguồn và giấy phép của phông chữ, icon đã dùng.

## 9. Tự kiểm trước khi giao

- [ ] Icon 16 px vẫn nhận ra.
- [ ] Mỗi màn hình chỉ có một nút chính.
- [ ] Không có chữ dưới 14 px, trừ nhãn ON/OFF trên tab A1.
- [ ] Chữ tiếng Việt trong hình đúng dấu, không méo chữ.
- [ ] A2, B3 và D2 nhìn ra cùng một sản phẩm.
