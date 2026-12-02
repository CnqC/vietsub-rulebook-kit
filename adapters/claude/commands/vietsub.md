---
description: Dịch sách luật, phụ lục & thẻ tham chiếu Board Game (PDF mọi ngôn ngữ -> Tiếng Việt giữ nguyên đồ họa 1:1)
argument-hint: [kéo-thả-file.pdf | demo | resume | studio | replace "cũ" "mới" | help]
---

Người dùng vừa gọi lệnh `/vietsub` với tham số: `$ARGUMENTS`

Hãy thực thi quy trình **VietSub-Rulebook-Kit** bằng tiếng Việt thân thiện, ngắn gọn cho người chơi Board Game (kể cả người không biết lập trình):

### Công cụ CLI đã cài đặt sẵn trên máy
- Đường dẫn thực thi chính xác: `~/.vietsub-kit/bin/vietsub`
- Thư mục dữ liệu & từ điển cá nhân: `~/.vietsub-kit`

### 1. Phân loại nhanh yêu cầu `$ARGUMENTS`
- **Nếu `$ARGUMENTS` trống**:
  - **KHÔNG** tự ý mở hộp thoại GUI (`--gui`). Hãy trả lời ngay trên khung chat:
    > *"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*
- **Nếu `$ARGUMENTS` là `help` hoặc câu hỏi làm quen**:
  - Giải thích nhẹ nhàng 3 bước sử dụng (1. Gõ `/vietsub` + kéo thả PDF -> 2. Duyệt bảng từ vựng & gõ `OK` -> 3. Mở file `<Tên game>_VietSub_<Loại tài liệu>.pdf` ngay cạnh file gốc) và mời người dùng gõ **`/vietsub demo`** để xem dịch mẫu trong 45 giây.
- **Nếu `$ARGUMENTS` là `demo`**:
  - Chạy quy trình tự động (`--auto`, không dừng hỏi) với file mẫu `~/.vietsub-kit/examples/demo_mini_rulebook.pdf` và gửi đường dẫn PDF kết quả cho người dùng mở xem ngay.
- **Nếu `$ARGUMENTS` là `resume`**:
  - Chạy `~/.vietsub-kit/bin/vietsub status` để đọc `progress.json` mới nhất, sau đó tiếp tục dịch từ đúng lô `batch_XXX.tsv` hoặc bước đang dở.
- **Nếu `$ARGUMENTS` bắt đầu bằng `studio`**:
  - Chạy `~/.vietsub-kit/bin/vietsub studio` để mở giao diện chỉnh sửa hậu kỳ `0-Token` trên trình duyệt.
- **Nếu `$ARGUMENTS` bắt đầu bằng `replace`**:
  - Chạy `~/.vietsub-kit/bin/vietsub replace --old "<từ cũ>" --new "<từ mới>"` rồi xuất lại PDF trong 3 giây (`0-Token`).
- **Nếu `$ARGUMENTS` là `chon` hoặc có `--gui`**:
  - Gọi `~/.vietsub-kit/bin/vietsub init --gui` (hộp thoại TopMost có timeout 30 giây).

### 2. Quy trình 5 Bước Dịch PDF Chuẩn 1:1 (Khi `$ARGUMENTS` có đường dẫn PDF)
1. **Khởi tạo (`init`)**:
   - Chạy `~/.vietsub-kit/bin/vietsub init --input <đường_dẫn_pdf> [--out-dir <thư_mục_đích>] [--preview 3]`.
   - Nếu `total_pages > 25` và người dùng chưa chọn chế độ (không có `--auto` hay `--preview`), hãy hỏi người dùng muốn **(1) Dịch thử 3 trang đầu (`--preview 3`)** hay **(2) Dịch toàn bộ cuốn sách**.
2. **Hồ sơ Ngữ cảnh, Từ điển Hướng A & Duyệt 1 Lần (`lock-glossary`)**:
   - Hoàn thiện `<workspace_dir>/02_Game_Context_Profile.json` (chủ đề, bối cảnh, mục tiêu, giọng văn) và cập nhật `<workspace_dir>/03_Terminology_Glossary.json` với `"physical_card_lock": true`.
   - **Luật bất biến (Hướng A)**: Đặt `"KEEP_ORIGINAL"` cho mọi Tên riêng Lá Bài vật lý / Tên Ô Bản Đồ / Nhân Vật / cột tra cứu A–Z; đặt `"COMPONENT_LABEL"` cho vật phẩm có in chữ tiếng Anh trực tiếp trên mặt (VD: `Education (token)`); đặt `"BILINGUAL_ANCHOR"` cho cụm kích hoạt in trên thẻ (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`); đặt `"CONTEXTUAL_VI"` *(hoặc `"TRANSLATE_VI"`)* cho biểu tượng không chữ và thuật ngữ cơ chế/cốt truyện Việt hóa giàu bản sắc.
   - Trình bày tên file dự kiến **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** + tóm tắt bối cảnh & bảng thuật ngữ để người dùng xác nhận **`OK`** (bỏ qua nếu `--auto`), rồi chạy `~/.vietsub-kit/bin/vietsub lock-glossary --workspace "<workspace_dir>"`.
3. **Dịch các lô TSV có `section_path` (`batches/batch_XXX.tsv` -> `batches/batch_XXX.vi.tsv`)**:
   - Đọc `02_Game_Context_Profile.json`, `03_Terminology_Glossary.json` và cột `section_path` trong `batch_XXX.tsv` để dịch có hồn đúng bối cảnh; xuất 2 cột `STR_ID<TAB>TARGET_VI` (giữ nguyên 100% token `[ICON_XX]`, con số toán học, `KEEP_ORIGINAL` và tên gốc trong `COMPONENT_LABEL`).
   - Cử các `Task` Subagents dịch song song nếu có nhiều lô, sau đó chạy `~/.vietsub-kit/bin/vietsub merge-batch --workspace "<workspace_dir>"`.
4. **Kiểm định Kép (`verify-text` + Rà soát Ngữ nghĩa Luật)**:
   - Chạy `~/.vietsub-kit/bin/vietsub verify-text --workspace "<workspace_dir>"`.
   - Kiểm tra độc lập các câu điều kiện/tính điểm quan trọng (`critical_rule_ids` hoặc toàn bộ câu nếu `<= 30` trang). Sửa sạch mọi sai sót và chạy lại `merge-batch` + `verify-text`.
5. **Dàn trang, Cổng QA Bố Cục (`verify-layout` + `Maker != Checker`) & Xuất PDF (`render` -> `verify-layout` -> `export`)**:
   - Chạy `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>"`, sau đó chạy ngay `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` và đọc `<workspace_dir>/06_Visual_QA_Report.json`.
   - Cổng kiểm định `0-Token` bắt buộc đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí:
     - `TEXT_ON_GRAPHIC_COLLISION` (không đè chữ lên hình ảnh, icon, mũi tên hay ký tự nền — kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`),
     - `TOC_STRUCTURE_BROKEN` (Mục lục / Index / Dot-leader giữ đúng 1 mục = 1 dòng, không rớt dòng vỡ cột, dấu chấm dẫn gọn và cột số trang thẳng hàng),
     - `OCCLUDED_TEXT_LEAK` (không lộ chữ ẩn Master Page trên trang bìa gốc),
     - `BORDER_OR_MARGIN_BREACH` (không tràn chữ xuyên đường kẻ ô bảng, khung callout hoặc sát mép trang),
     - `TEXT_BLOCK_COLLISION` (không đè chữ hoặc dấu thanh Tiếng Việt `Á`, `Ậ`, `Ệ`... lên dòng/khối kế cận).
   - **QA Sub-agent độc lập (`Maker != Checker`)**: Cử 1 `Task` QA Sub-agent độc lập (không tự sửa code/bản dịch gốc) kiểm tra `verify-text` + `verify-layout` và **bắt buộc dùng `Read` soi trực tiếp bằng mắt** ảnh của: mọi trang trong `flagged_visual_pages` (`comparisons/flagged_page_XXX.webp`), **Trang Mục lục / Bìa** (nếu có) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận 100% không lệch mục lục, không chữ đè hình/ký tự (không mở các trang sạch khác để tiết kiệm Quota).
   - **CẤM bàn giao (`export`)** khi `verify-layout` còn `ERROR` hoặc ảnh soi trực quan còn chữ đè hình/mục lục vỡ! Nếu có lỗi: chỉnh bản dịch / `layout_overrides.json` -> chạy lại `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` đến khi sạch `0 ERROR`.
   - Khi đã sạch `0 ERROR` và pass kiểm tra trực quan, chạy `~/.vietsub-kit/bin/vietsub export --workspace "<workspace_dir>"` và trao file **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** hoàn chỉnh cho người dùng!
