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

### Bước 2 — Lập Từ Điển & Cổng Xác Nhận 1 Lần (`lock-glossary`)
- Chỉnh sửa `<workspace_dir>/03_Terminology_Glossary.json` đảm bảo `"physical_card_lock": true` và `"policy"` thuộc đúng `{"KEEP_ORIGINAL", "BILINGUAL_ANCHOR", "TRANSLATE_VI"}`:
  - Khóa cứng `"KEEP_ORIGINAL"` cho mọi Tên riêng Lá Bài vật lý (VD: `White-backed Woodpecker`), Tên Ô Bản Đồ, Nhân Vật và cột tra cứu A–Z.
  - Dùng `"BILINGUAL_ANCHOR"` cho từ khóa kích hoạt in trên thẻ (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`).
- Trình bày tên file dự kiến **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** kèm bảng thuật ngữ tóm tắt cho người dùng gõ **`OK`** (bỏ qua nếu `--auto`), sau đó chạy `~/.vietsub-kit/bin/vietsub lock-glossary --workspace "<workspace_dir>"`.

### Bước 3 — Dịch Lô TSV Bằng `invoke_subagent` Song Song (`batches/batch_XXX.vi.tsv`)
- Các lô văn bản nằm tại `<workspace_dir>/batches/batch_XXX.tsv`. Bản dịch ghi vào `batch_XXX.vi.tsv` theo đúng 2 cột `STR_ID\tTARGET_VI` (bảo toàn 100% mã `[ICON_XX]`, số học và từ khóa `KEEP_ORIGINAL`).
- Nếu có nhiều lô batch, gọi `invoke_subagent` (`TypeName: "self"`) phân chia từng nhóm `batch_XXX.tsv` không trùng lặp để dịch song song tốc độ cao; khi hoàn tất chạy `~/.vietsub-kit/bin/vietsub merge-batch --workspace "<workspace_dir>"`.

### Bước 4 — Cổng QA Toán Học `0-Token` & Kiểm Định Ngữ Nghĩa Luật (`verify-text`)
- Chạy `~/.vietsub-kit/bin/vietsub verify-text --workspace "<workspace_dir>"`.
- Đối chiếu độc lập ngữ nghĩa luật trên `critical_rule_ids` (hoặc toàn bộ câu nếu `<= 30` trang) để triệt tiêu lỗi dịch sai điều kiện (`nếu`, `khi`, `tối đa`, `thay vì`). Sửa sạch mọi lỗi nếu có rồi chạy lại `merge-batch` + `verify-text`.

### Bước 5 — Dàn Trang, Soi Ảnh Ngoại Lệ Bằng `read_file` & Xuất PDF (`render` -> `export`)
- Chạy `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>"`.
- **Chỉ dùng `read_file` mở xem ảnh WebP của các trang bị cắm cờ trong `flagged_visual_pages`** (`<workspace_dir>/comparisons/flagged_page_XXX.webp`) — không đọc ảnh các trang đã sạch để tiết kiệm tối đa Quota! Tinh chỉnh `<workspace_dir>/layout_overrides.json` nếu cần và chạy lại `render --pages <N>`.
- Chạy `~/.vietsub-kit/bin/vietsub export --workspace "<workspace_dir>"` và gửi link click mở trực tiếp file **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** cho người dùng!
