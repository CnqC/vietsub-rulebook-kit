---
name: vietsub
description: Dịch sách luật Board Game (Rulebook, Appendix, Scenario Book, Player Aid) từ PDF mọi ngôn ngữ sang Tiếng Việt giữ nguyên thiết kế gốc 1:1 thông qua CLI vietsub. Dùng khi người dùng gọi $vietsub, /vietsub, hoặc yêu cầu dịch PDF luật board game, chạy demo, resume hay mở studio hậu kỳ.
---

# Kỹ Năng Dịch Sách Luật Board Game Chuẩn 1:1 Trên OpenAI Codex (`vietsub`)

## 1. Đường Dẫn Công Cụ Cố Định
- **CLI thực thi**: `~/.vietsub-kit/bin/vietsub`
- **Thư mục cấu hình & từ điển cá nhân**: `~/.vietsub-kit`
- **Phong cách phản hồi**: Giao tiếp bằng **Tiếng Việt rõ ràng, thân thiện cho người không rành kỹ thuật**, không bắt người dùng tự chạy lệnh thủ công.

---

## 2. Xử Lý Ý Định & Các Chế Độ Tiện Ích

1. **Yêu cầu cài đặt (`"Cài đặt công cụ này vào máy giúp tôi"`)**:
   - Chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux), sau đó kiểm tra bằng `~/.vietsub-kit/bin/vietsub doctor`.
2. **Gọi `/vietsub` hoặc `$vietsub` không kèm đường dẫn file**:
   - Không mở hộp thoại GUI trừ khi người dùng ghi rõ `chon` / `--gui`. Hãy nhắn ngay:
     *"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*
3. **Gọi `/vietsub help` hoặc hỏi cách sử dụng**:
   - Giải thích 3 bước kéo-thả đơn giản bằng tiếng Việt và đề xuất chạy thử `/vietsub demo`.
4. **Gọi `/vietsub demo`**:
   - Chạy tự động (`--auto`) trên file `~/.vietsub-kit/examples/demo_mini_rulebook.pdf` và báo đường dẫn file PDF Tiếng Việt vừa xuất.
5. **Gọi `/vietsub resume`**:
   - Chạy `~/.vietsub-kit/bin/vietsub status` đọc `progress.json` gần nhất (kể cả phiên làm dở từ Agent khác như Claude Code / Antigravity) và tiếp tục ngay từ batch đang dở.
6. **Gọi `/vietsub studio` hoặc `/vietsub replace "cũ" "mới"`**:
   - Chạy `~/.vietsub-kit/bin/vietsub studio` hoặc `~/.vietsub-kit/bin/vietsub replace --old "cũ" --new "mới"` để sửa hậu kỳ tức thì (`0 Token`).

---

## 3. Quy Trình 5 Bước Dịch PDF Chuẩn Siêu Tiết Kiệm Quota

### Bước 1: Khởi tạo Workspace (`init`)
```bash
~/.vietsub-kit/bin/vietsub init --input "<pdf_path>" [--out-dir "<out_dir>"] [--preview 3]
```
- Nếu `total_pages > 25` và chưa có lựa chọn từ người dùng (không truyền `--auto` / `--preview`), hỏi người dùng chọn **(1) Dịch thử 3 trang đầu (`--preview 3`)** hay **(2) Dịch toàn bộ**.

### Bước 2: Hồ Sơ Ngữ Cảnh, Từ Điển Hướng A & Duyệt 1 Lần (`lock-glossary`)
- Hoàn thiện `<workspace_dir>/02_Game_Context_Profile.json` (chủ đề, bối cảnh, mục tiêu, giọng văn) và cập nhật `<workspace_dir>/03_Terminology_Glossary.json` với `"physical_card_lock": true`:
  - `"KEEP_ORIGINAL"`: Mọi Tên riêng Lá Bài vật lý (VD: `White-backed Woodpecker`), Tên Ô Bản Đồ, Nhân Vật, cột tra cứu A–Z. Tuyệt đối không dịch tên thẻ bài vật lý sang tiếng Việt in hoa!
  - `"COMPONENT_LABEL"` *(Hướng A)*: Token/thẻ có in chữ tiếng Anh trên mặt vật phẩm (VD: `Education (token)`).
  - `"BILINGUAL_ANCHOR"`: Các từ khóa kích hoạt in trên thẻ (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`).
  - `"CONTEXTUAL_VI"` *(tương thích `"TRANSLATE_VI"`)*: Biểu tượng không chữ và thuật ngữ cơ chế/cốt truyện Việt hóa có hồn theo bối cảnh game.
- Hiển thị tên file dự kiến **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** + tóm tắt bối cảnh & bảng thuật ngữ, chờ người dùng xác nhận **`OK`** (bỏ qua nếu `--auto`), rồi chạy:
```bash
~/.vietsub-kit/bin/vietsub lock-glossary --workspace "<workspace_dir>"
```

### Bước 3: Dịch Lô TSV Có `section_path` (`batches/batch_XXX.vi.tsv`)
- Đọc `<workspace_dir>/batches/batch_XXX.tsv` (4 cột có `section_path`) cùng `02_Game_Context_Profile.json` + `03_Terminology_Glossary.json` và xuất `<workspace_dir>/batches/batch_XXX.vi.tsv` theo đúng định dạng `STR_ID\tTARGET_VI`.
- Bảo toàn tuyệt đối mọi token `[ICON_XX]`, con số toán học, `KEEP_ORIGINAL` và tên gốc trong `COMPONENT_LABEL`.
- Phân phối song song cho các Subagent nếu môi trường bật multi-agent, hoặc dịch tuần tự từng lô kèm lệnh lưu checkpoint:
```bash
~/.vietsub-kit/bin/vietsub merge-batch --workspace "<workspace_dir>"
```

### Bước 4: Kiểm Định Kép (`verify-text` + Audit Ngữ Nghĩa Luật)
```bash
~/.vietsub-kit/bin/vietsub verify-text --workspace "<workspace_dir>"
```
- Kiểm tra độc lập ngữ nghĩa của các câu `critical_rule_ids` (hoặc toàn bộ câu nếu `<= 30` trang) để đảm bảo chính xác tuyệt đối về luật chơi. Sửa và chạy lại `merge-batch` + `verify-text` nếu có cảnh báo.

### Bước 5: Dàn Trang, Cổng QA Bố Cục (`verify-layout` + `Maker != Checker`) & Xuất PDF (`render` -> `verify-layout` -> `export`)
```bash
~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>"
~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"
```
- **Cổng QA Bố Cục 0-Token**: Đọc `<workspace_dir>/06_Visual_QA_Report.json`, bắt buộc đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí:
  1. **`TEXT_ON_GRAPHIC_COLLISION`**: Không đè chữ Tiếng Việt lên hình ảnh, biểu tượng, mũi tên hay ký tự nền (kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`).
  2. **`TOC_STRUCTURE_BROKEN`**: Mục lục / Index / Dot-leader giữ đúng 1 mục = 1 dòng, không rớt dòng vỡ cột, dấu chấm dẫn gọn và cột số trang căn thẳng hàng.
  3. **`OCCLUDED_TEXT_LEAK`**: Không để lộ chữ ẩn từ Master Page (header/footer bị che trắng trên trang bìa gốc).
  4. **`BORDER_OR_MARGIN_BREACH`**: Không tràn chữ xuyên đường kẻ ô bảng, khung callout hoặc sát mép trang.
  5. **`TEXT_BLOCK_COLLISION`**: Không đè chữ hoặc dấu thanh Tiếng Việt (`Á`, `Ậ`, `Ệ`...) lên dòng/khối kế cận.
- **QA Sub-agent Độc Lập (`Maker != Checker`)**: Cử 1 **QA Sub-agent độc lập** (chỉ kiểm định, không tự sửa code/bản dịch gốc) đối chiếu `verify-text` + `verify-layout` và **bắt buộc mở soi trực tiếp bằng mắt** ảnh của: mọi trang trong `flagged_visual_pages` (`<workspace_dir>/comparisons/flagged_page_XXX.webp`), **Trang Mục lục / Bìa** (nếu tài liệu có Mục lục / Index) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận 100% không lệch mục lục, không chữ đè hình/ký tự (không đọc các trang sạch khác để tiết kiệm Quota).
- **CẤM bàn giao (`export`)** khi `verify-layout` còn `ERROR` hoặc ảnh soi trực quan còn chữ đè hình/mục lục vỡ! Nếu có lỗi: chỉnh bản dịch / `layout_overrides.json` -> chạy lại `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` đến khi sạch `0 ERROR`.
- Chỉ khi sạch `0 ERROR` và pass kiểm tra trực quan mới xuất file PDF cuối cùng (có sẵn khiên `Sandbox Safe-Save` ra `./VietSub_Output/` nếu thư mục ngoài bị khóa quyền ghi):
```bash
~/.vietsub-kit/bin/vietsub export --workspace "<workspace_dir>"
```
