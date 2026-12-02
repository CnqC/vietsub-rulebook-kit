# Hướng Dẫn Điều Phối Đơn Luồng Cho Grok CLI, Cline, Roo Code & OpenCode (`GROK_AND_CHAT.md`)

Tài liệu này giúp các **Local AI Agent đơn luồng** (*Grok CLI, Cline, Roo Code, Continue, Aider, OpenCode* — những Agent chạy trực tiếp trên máy tính nhưng không dùng cơ chế tách nhiều Subagent song song) thực thi quy trình **`VietSub-Rulebook-Kit`** mượt mà, an toàn tuyệt đối với sách dày 100–200 trang và tiết kiệm 85–90% Quota.

> **Lưu ý quan trọng**: Công cụ này cần chạy qua **Local AI Agent cài trên máy tính** (có quyền gọi Terminal & đọc/ghi file ổ cứng). Các trang web chat trên trình duyệt thuần túy (`grok.com`, `claude.ai`, `chatgpt.com`) không có quyền đọc/vẽ lại file PDF trên ổ cứng của người dùng.

---

## 1. Tìm Đường Dẫn Lệnh `vietsub` Trên Máy
Trước khi bắt đầu, kiểm tra file thực thi theo thứ tự:
1. Windows: `~/.vietsub-kit/.venv/Scripts/vietsub.exe` (hoặc `~/.vietsub-kit/bin/vietsub.cmd`)
2. macOS / Linux: `~/.vietsub-kit/.venv/bin/vietsub` (hoặc `~/.vietsub-kit/bin/vietsub`)
3. Nếu chưa cài đặt (hoặc người dùng nhắn *"Cài đặt công cụ này vào máy giúp tôi"*): chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux), tiếp theo chạy `vietsub doctor`.

---

## 2. Phản Hồi Giao Tiếp Cho Người Dùng 0 Biết Kỹ Thuật

- **Khi người dùng chỉ gõ `/vietsub` (chưa đưa file)**:
  Không tự bật cửa sổ GUI (`--gui`) để tránh bị chìm dưới cửa sổ VS Code / Terminal. Hỏi trực tiếp:
  > *"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*
- **Khi người dùng gõ `/vietsub help` hoặc hỏi cách dùng**:
  Giải thích thân thiện 3 bước kéo-thả và mời chạy thử `/vietsub demo` (dùng file mẫu `~/.vietsub-kit/examples/demo_mini_rulebook.pdf`).
- **Khi người dùng gõ `/vietsub resume`**:
  Chạy `vietsub status` đọc `progress.json` mới nhất, xem các lô nào đã có trong `completed_batches`, và dịch tiếp ngay lô kế tiếp!
- **Khi người dùng muốn sửa nhanh từ vựng / căn lề hậu kỳ (`0 Token`)**:
  - Đổi thuật ngữ toàn cục trong 3 giây: `vietsub replace --old "từ cũ" --new "từ mới"`
  - Mở giao diện chỉnh sửa trên trình duyệt: `vietsub studio`

---

## 3. Quy Trình 5 Bước Tuần Tự Chống Tràn Ngữ Cảnh (`Sequential Checkpoint Workflow`)

### Bước 1: Khởi tạo & Bảo vệ Sách Dày (`init`)
```bash
~/.vietsub-kit/bin/vietsub init --input "<pdf_path>" [--out-dir "<out_dir>"] [--preview 3]
```
- Nếu `total_pages > 25` và người dùng chưa chọn chế độ (không có `--auto` / `--preview`), dừng lại hỏi người dùng chọn:
  - **(1) Dịch thử 3 trang đầu (`--preview 3`)**: Xuất nhanh bản mẫu `_Preview_3Trang.pdf` trong 1–2 phút để kiểm tra trước.
  - **(2) Dịch toàn bộ cuốn sách**.

### Bước 2: Hồ Sơ Ngữ Cảnh Trò Chơi, Từ Điển Hướng A & Cổng Xác Nhận 1 Lần (`lock-glossary`)
- Hoàn thiện `<workspace_dir>/02_Game_Context_Profile.json` (chủ đề, bối cảnh, mục tiêu, giọng văn) và mở `<workspace_dir>/03_Terminology_Glossary.json`, đảm bảo `"physical_card_lock": true` và mỗi mục dùng `"policy"` thuộc `{"KEEP_ORIGINAL", "COMPONENT_LABEL", "BILINGUAL_ANCHOR", "CONTEXTUAL_VI", "TRANSLATE_VI"}`:
  - **`KEEP_ORIGINAL`**: Giữ nguyên tiếng gốc cho mọi Tên riêng Lá Bài vật lý (VD: `White-backed Woodpecker`), Tên Ô Bản Đồ, Nhân Vật, cột tra cứu A–Z.
  - **`COMPONENT_LABEL`** *(Hướng A)*: Vật phẩm/token có in chữ tiếng Anh trực tiếp trên mặt (VD: `Education (token)`).
  - **`BILINGUAL_ANCHOR`**: Từ khóa kích hoạt in trên thẻ (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`).
  - **`CONTEXTUAL_VI`** *(tương thích `TRANSLATE_VI`)*: Biểu tượng không chữ & thuật ngữ cơ chế/cốt truyện Việt hóa giàu bản sắc đúng bối cảnh.
- Hiển thị tên file đầu ra dự kiến **`<Tên game>_VietSub_<Loại tài liệu>.pdf`**, tóm tắt bối cảnh và bảng thuật ngữ để người dùng xác nhận **`OK`** (bỏ qua nếu `--auto`), rồi khóa từ điển:
```bash
~/.vietsub-kit/bin/vietsub lock-glossary --workspace "<workspace_dir>"
```

### Bước 3: Vòng Lặp Dịch Từng Lô Có `section_path` & Lưu Checkpoint Tức Thì (`Batch-by-Batch Loop`)
Vì Agent chạy đơn luồng, **không đọc hết tất cả các file batch cùng một lúc** nếu sách dày! Hãy xử lý cuốn chiếu từng lô một:
1. Đọc 1 file `<workspace_dir>/batches/batch_XXX.tsv` (gồm 4 cột có `section_path`) kết hợp `02_Game_Context_Profile.json` + `03_Terminology_Glossary.json`.
2. Dịch chuẩn xác, giàu bối cảnh sang `<workspace_dir>/batches/batch_XXX.vi.tsv` theo đúng định dạng 2 cột phân tách bằng Tab:
   `STR_ID	TARGET_VI`
   *(Bảo toàn 100% mã `[ICON_XX]`, mọi con số toán học, `KEEP_ORIGINAL` và tên gốc trong `COMPONENT_LABEL`)*.
3. Ngay sau khi ghi xong mỗi file `.vi.tsv`, chạy ngay lệnh lưu tiến độ:
```bash
~/.vietsub-kit/bin/vietsub merge-batch --workspace "<workspace_dir>"
```
Nhờ vậy, dù hết hạn mức giữa chừng ở trang 80/150, người dùng gõ `/vietsub resume` sẽ tiếp tục từ trang 81 mà không mất 1 dòng nào!

### Bước 4: Kiểm Định Toán Học `0-Token` & Tự Phản Biện Luật (`verify-text`)
1. Chạy cổng kiểm tra tự động:
```bash
~/.vietsub-kit/bin/vietsub verify-text --workspace "<workspace_dir>"
```
2. Đọc danh sách `critical_rule_ids` (hoặc toàn bộ câu nếu `<= 30` trang) và tự kiểm tra chéo với câu gốc ở chế độ *Người Kiểm Luật Khắt Khe*: chú ý các từ khóa điều kiện (`if / when / may / must / up to / at least / instead / except / per`), công thức điểm và số lượng thành phần.
3. Nếu có bất kỳ cảnh báo nào, sửa file `batch_XXX.vi.tsv` tương ứng rồi chạy lại `merge-batch` và `verify-text` cho đến khi sạch 100% lỗi.

### Bước 5: Dàn Trang, Cổng QA Bố Cục (`verify-layout`) & Xuất PDF (`render` -> `verify-layout` -> `export`)
1. Chạy dàn trang tự động rồi chạy ngay cổng kiểm định bố cục `0-Token`:
```bash
~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>"
~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"
```
2. Đọc `<workspace_dir>/06_Visual_QA_Report.json` và xác nhận đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí bắt buộc:
   - **`TEXT_ON_GRAPHIC_COLLISION`**: Không đè chữ Tiếng Việt lên hình ảnh, biểu tượng, mũi tên hay ký tự nền (kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`).
   - **`TOC_STRUCTURE_BROKEN`**: Mục lục / Index / Dot-leader giữ đúng 1 mục = 1 dòng, không rớt dòng vỡ cột, dấu chấm dẫn gọn và cột số trang căn thẳng hàng.
   - **`OCCLUDED_TEXT_LEAK`**: Không để lộ chữ ẩn từ Master Page (header/footer bị che trắng trên trang bìa gốc).
   - **`BORDER_OR_MARGIN_BREACH`**: Không tràn chữ xuyên qua đường kẻ ô bảng, khung callout hoặc sát mép trang.
   - **`TEXT_BLOCK_COLLISION`**: Không đè chữ hoặc dấu thanh Tiếng Việt (`Á`, `Ậ`, `Ệ`...) lên dòng/khối kế cận.
3. **Tự Soi Trực Quan Trước Bàn Giao**:
   - Mở xem trực tiếp ảnh `<workspace_dir>/comparisons/flagged_page_XXX.webp` của mọi trang trong `flagged_visual_pages` (nếu model hỗ trợ Vision; nếu không có Vision thì đọc kỹ chi tiết báo cáo lỗi trong `06_Visual_QA_Report.json`), đồng thời soi **Trang Mục lục / Bìa** (nếu tài liệu có Mục lục / Index) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận 100% không lệch mục lục, không chữ đè hình/ký tự (vẫn không mở tràn lan các trang sạch khác để tiết kiệm Quota).
   - **CẤM bàn giao (`export`)** khi `verify-layout` còn lỗi `ERROR` hoặc ảnh soi trực quan còn chữ đè hình/mục lục vỡ! Nếu phát hiện lỗi: cô đọng bản dịch hoặc chỉnh `<workspace_dir>/layout_overrides.json` (`font_scale`, `dx_pt`, `dy_pt`, `width_pt`) -> chạy lại `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` cho đến khi sạch `0 ERROR`.
4. Khi đã sạch `0 ERROR` và pass kiểm tra trực quan, xuất bản PDF hoàn chỉnh:
```bash
~/.vietsub-kit/bin/vietsub export --workspace "<workspace_dir>"
```
5. Gửi đường dẫn file **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** cho người dùng và hướng dẫn thêm lệnh `/vietsub studio` nếu họ muốn tự tinh chỉnh hậu kỳ không tốn Token!
