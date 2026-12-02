---
name: vietsub
description: Dịch sách luật Board Game (Rulebook, Appendix, Scenario Book, Player Aid) từ PDF mọi ngôn ngữ sang Tiếng Việt giữ nguyên đồ họa 1:1 qua công cụ CLI vietsub siêu tiết kiệm Quota. Dùng khi người dùng gõ /vietsub, nhờ dịch sách luật PDF, chạy /vietsub demo, /vietsub resume hoặc /vietsub studio.
---

# Kỹ Năng Dịch Sách Luật Board Game Chuẩn 1:1 Trên Antigravity (`vietsub`)

## 1. Cấu Hình Thực Thi Cố Định Trên Máy
- **Đường dẫn CLI `vietsub`**: `~/.vietsub-kit/bin/vietsub`
- **Thư mục gốc `kit_home`**: `~/.vietsub-kit`
- **Quy tắc hiển thị đường dẫn trên Antigravity**: Luôn đính kèm liên kết click được dạng `[TênFile.pdf](file:///C:/đường/dẫn/tới/file.pdf)` (dùng dấu gạch chéo xuôi `/` trên Windows) và trả lời bằng **Tiếng Việt thân thiện, dễ hiểu cho người không biết code**.

---

## 2. Xử Lý Các Lệnh Nhanh Cho Người Mới

- **`"Cài đặt công cụ này vào máy giúp tôi"`**:
  Chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux) bằng `run_command`, sau đó chạy `~/.vietsub-kit/bin/vietsub doctor`.
- **`/vietsub` (chưa kèm đường dẫn PDF)**:
  **Không** tự gọi `--gui`. Nhắn thân thiện trong khung chat:
  *"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*
- **`/vietsub help`** *(hoặc người dùng hỏi cách dùng)*:
  Hướng dẫn ngắn gọn 3 bước kéo-thả bằng tiếng Việt bình dân và mời chạy thử **`/vietsub demo`**.
- **`/vietsub demo`**:
  Chạy trọn gói tự động (`--auto`) với file mẫu `~/.vietsub-kit/examples/demo_mini_rulebook.pdf` và gửi link mở file PDF kết quả ngay.
- **`/vietsub resume`**:
  Chạy `~/.vietsub-kit/bin/vietsub status` để đọc `progress.json` và chạy tiếp bước đang dở.
- **`/vietsub studio` / `/vietsub replace "cũ" "mới"`**:
  Sửa hậu kỳ tức thì **0 Token** bằng `~/.vietsub-kit/bin/vietsub studio` hoặc `~/.vietsub-kit/bin/vietsub replace --old "cũ" --new "mới"`.

---

## 3. Quy Trình 5 Bước Dịch `/vietsub <pdf_path>` Trên Antigravity

### Bước 1 — Khởi tạo & Bảo vệ Sách Dày (`init`)
- Chạy `~/.vietsub-kit/bin/vietsub init --input "<pdf_path>" [--out-dir "<dir>"] [--preview 3]`.
- Nếu `total_pages > 25` và người dùng chưa chọn chế độ (không có `--auto` hay `--preview`), đưa ra 2 lựa chọn rõ ràng:
  1. **Dịch thử 3 trang đầu (`--preview 3`)** (nhận ngay bản xem trước trong 1–2 phút, ưng ý mới gõ `/vietsub resume` dịch tiếp).
  2. **Dịch toàn bộ cuốn sách**.

### Bước 2 — Hồ Sơ Ngữ Cảnh, Từ Điển Hướng A & Cổng Xác Nhận 1 Lần (`lock-glossary`)
- Hoàn thiện ngắn gọn `<workspace_dir>/02_Game_Context_Profile.json` (chủ đề, bối cảnh/cốt truyện, vai trò người chơi, giọng văn phù hợp thế giới game, danh sách thành phần).
- Chỉnh sửa `<workspace_dir>/03_Terminology_Glossary.json` đảm bảo `"physical_card_lock": true` và `"policy"` thuộc `{"KEEP_ORIGINAL", "COMPONENT_LABEL", "BILINGUAL_ANCHOR", "CONTEXTUAL_VI", "TRANSLATE_VI"}`:
  - Khóa cứng `"KEEP_ORIGINAL"` cho mọi Tên riêng Lá Bài vật lý (VD: `White-backed Woodpecker`), Tên Ô Bản Đồ, Nhân Vật và cột tra cứu A–Z.
  - Dùng `"COMPONENT_LABEL"` *(Hướng A)* cho token/vật phẩm **có in chữ tiếng Anh trên mặt** (VD: `Education (token)`) để người chơi đối chiếu bản vật lý tức thì.
  - Dùng `"BILINGUAL_ANCHOR"` cho từ khóa kích hoạt in trên thẻ (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`).
  - Dùng `"CONTEXTUAL_VI"` để Việt hóa giàu bản sắc, có hồn đúng bối cảnh game cho vật phẩm chỉ mang hình vẽ không chữ (*sách / tri thức*, *Thuộc Hạ*, *Sắc Chỉ*) và thuật ngữ cơ chế.
- Trình bày tên file dự kiến **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** kèm tóm tắt bối cảnh & bảng thuật ngữ cho người dùng gõ **`OK`** (bỏ qua nếu `--auto`), sau đó chạy `~/.vietsub-kit/bin/vietsub lock-glossary --workspace "<workspace_dir>"`.

### Bước 3 — Dịch Lô TSV Có Ngữ Cảnh Mục Bằng `invoke_subagent` Song Song (`batches/batch_XXX.vi.tsv`)
- Các lô văn bản nằm tại `<workspace_dir>/batches/batch_XXX.tsv` (4 cột: `str_id`, `category`, `section_path`, `source_text`). Bản dịch ghi vào `batch_XXX.vi.tsv` theo đúng 2 cột `STR_ID\tTARGET_VI` (bảo toàn 100% mã `[ICON_XX]`, số học, `KEEP_ORIGINAL` và tên gốc trong `COMPONENT_LABEL`).
- Nếu có nhiều lô batch, gọi `invoke_subagent` (`TypeName: "self"`) truyền kèm `02_Game_Context_Profile.json` + `03_Terminology_Glossary.json` và phân chia từng nhóm `batch_XXX.tsv` không trùng lặp để dịch song song tốc độ cao, tự nhiên theo đúng `section_path`; khi hoàn tất chạy `~/.vietsub-kit/bin/vietsub merge-batch --workspace "<workspace_dir>"`.

### Bước 4 — Cổng QA Toán Học `0-Token` & Kiểm Định Ngữ Nghĩa Luật (`verify-text`)
- Chạy `~/.vietsub-kit/bin/vietsub verify-text --workspace "<workspace_dir>"`.
- Đối chiếu độc lập ngữ nghĩa luật trên `critical_rule_ids` (hoặc toàn bộ câu nếu `<= 30` trang) để triệt tiêu lỗi dịch sai điều kiện (`nếu`, `khi`, `tối đa`, `thay vì`). Sửa sạch mọi lỗi nếu có rồi chạy lại `merge-batch` + `verify-text`.

### Bước 5 — Dàn Trang, Cổng QA Bố Cục (`verify-layout` + `Maker != Checker`) & Xuất PDF (`render` -> `verify-layout` -> `export`)
1. Chạy `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>"`.
2. **Cổng QA Bố Cục 0-Token (`verify-layout`)**: Chạy `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` và đọc `<workspace_dir>/06_Visual_QA_Report.json`. Bắt buộc đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí:
   - **`TEXT_ON_GRAPHIC_COLLISION`**: Không đè chữ Tiếng Việt lên hình ảnh, biểu tượng, mũi tên hay ký tự nền (kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`).
   - **`TOC_STRUCTURE_BROKEN`**: Mục lục / Index / Dot-leader giữ đúng 1 mục = 1 dòng, không rớt dòng vỡ cột, dấu chấm dẫn gọn và cột số trang căn thẳng hàng.
   - **`OCCLUDED_TEXT_LEAK`**: Không để lộ chữ ẩn từ Master Page (header/footer bị che trắng trên trang bìa gốc).
   - **`BORDER_OR_MARGIN_BREACH`**: Không tràn chữ xuyên qua đường kẻ ô bảng, khung callout hoặc sát mép trang.
   - **`TEXT_BLOCK_COLLISION`**: Không đè chữ hoặc dấu thanh Tiếng Việt (`Á`, `Ậ`, `Ệ`...) lên dòng/khối kế cận.
3. **QA Sub-agent Độc Lập (`Maker != Checker`)**: Gọi `invoke_subagent` (`TypeName: "self"`, chỉ kiểm định — không tự sửa code/bản dịch gốc) đối chiếu `verify-text` + `verify-layout` và **bắt buộc dùng `read_file` mở xem trực tiếp bằng mắt** ảnh của:
   - Mọi trang trong `flagged_visual_pages` (`<workspace_dir>/comparisons/flagged_page_XXX.webp`).
   - **Trang Mục lục / Bìa** (nếu tài liệu có Mục lục / Index) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận trực quan 100% không lệch mục lục, không chữ đè hình/ký tự (không mở tràn lan các trang đã xanh sạch khác để tiết kiệm Quota).
4. **CẤM bàn giao (`export`)** khi `verify-layout` còn lỗi `ERROR` hoặc ảnh soi trực quan còn chữ đè hình/mục lục vỡ! Nếu phát hiện lỗi: chỉnh bản dịch / `<workspace_dir>/layout_overrides.json` -> chạy lại `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` đến khi sạch `0 ERROR`.
5. Khi đã sạch `0 ERROR` và pass kiểm tra trực quan, chạy `~/.vietsub-kit/bin/vietsub export --workspace "<workspace_dir>"` và gửi link click mở trực tiếp file **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** cho người dùng!
