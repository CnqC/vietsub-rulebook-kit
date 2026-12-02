---
name: vietsub
description: Dịch sách luật Board Game (Rulebook, Appendix, Scenario Book, Player Aid) từ PDF mọi ngôn ngữ sang Tiếng Việt giữ nguyên đồ họa 1:1 bằng công cụ CLI vietsub siêu tiết kiệm Token. Kích hoạt khi người dùng gõ /vietsub hoặc nhờ dịch luật game, dịch PDF board game, sửa hậu kỳ bản dịch.
---

# Kỹ Năng Dịch Thuật & Tái Tạo PDF Board Game Chuẩn 1:1 (`vietsub`)

## Môi Trường Thực Thi Đã Cài Đặt
- **Lệnh CLI cố định**: `~/.vietsub-kit/bin/vietsub`
- **Thư mục gốc của bộ công cụ**: `~/.vietsub-kit`
- **Kho từ điển cá nhân kế thừa tự động**: `~/.vietsub-kit/user_glossaries/`

> **Nguyên tắc vàng**: Không bao giờ tự viết script Python tạm để bóc/vẽ PDF và không bao giờ mở xem ảnh 300 DPI của tất cả các trang! Toàn bộ xử lý PDF, tách biểu tượng `[ICON_XX]`, bảo vệ hình thẻ mẫu (`Component Mockup Zone`), xóa nền và dàn chữ Tiếng Việt đã được đóng gói sẵn trong `~/.vietsub-kit/bin/vietsub` (`0 Token`).

---

## Xử Lý Giao Tiếp Cho Người Dùng Phổ Thông (0 Biết Lập Trình)

1. **Khi người dùng nhờ cài đặt (`"Cài đặt công cụ này vào máy giúp tôi"`)**:
   - Chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux), tiếp theo chạy `~/.vietsub-kit/bin/vietsub doctor`.
2. **Khi người dùng gõ `/vietsub` chưa kèm file**:
   - Không bật cửa sổ GUI trừ khi có từ khóa `chon` / `--gui`. Hỏi thân thiện trên chat:
     *"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*
3. **Khi người dùng gõ `/vietsub help` hoặc bỡ ngỡ lần đầu**:
   - Hướng dẫn 1-kèm-1 bằng tiếng Việt dễ hiểu (chỉ 3 bước kéo-thả) và gợi ý gõ `/vietsub demo` để chạy thử trên `~/.vietsub-kit/examples/demo_mini_rulebook.pdf`.
4. **Khi người dùng gõ `/vietsub resume`**:
   - Chạy `~/.vietsub-kit/bin/vietsub status` đọc `progress.json` và làm tiếp ngay bước đang dở.
5. **Khi người dùng muốn sửa nhanh hậu kỳ (`0 Token`)**:
   - Đổi từ hàng loạt: `~/.vietsub-kit/bin/vietsub replace --old "cũ" --new "mới"`
   - Chỉnh trực quan trên trình duyệt: `~/.vietsub-kit/bin/vietsub studio`

---

## Quy Trình 5 Bước Dịch `/vietsub <pdf_path>`

### Bước 1: Phân tích & Khởi tạo (`init`)
```bash
~/.vietsub-kit/bin/vietsub init --input "<pdf_path>" [--out-dir "<out_dir>"] [--preview 3]
```
- Nếu `total_pages > 25` và người dùng chưa chọn chế độ (không có `--auto` / `--preview`), chủ động đưa ra 2 lựa chọn: **(1) Dịch thử 3 trang đầu (`--preview 3`)** để xem mẫu ngay trong 1–2 phút, hoặc **(2) Dịch toàn bộ**.

### Bước 2: Hồ Sơ Ngữ Cảnh, Từ Điển Hướng A & Bảo Vệ Tên Thẻ Vật Lý (`lock-glossary`)
- Hoàn thiện `<workspace_dir>/02_Game_Context_Profile.json` (chủ đề, bối cảnh, mục tiêu, giọng văn dịch thuật, phân loại vật phẩm in chữ vs chỉ có biểu tượng).
- Biên tập `<workspace_dir>/03_Terminology_Glossary.json` tuân thủ `GlossaryDoc`:
  - `"physical_card_lock": true`
  - `"policy"` nhận 1 trong 4 chính sách Hướng A:
    - `"KEEP_ORIGINAL"`: Tên riêng Lá Bài vật lý (VD: `White-backed Woodpecker`, `Griffon Vulture`), Tên Ô Bản Đồ, Nhân Vật, cột tra cứu A–Z Phụ lục.
    - `"COMPONENT_LABEL"`: Token/thẻ có in chữ tiếng Anh trực tiếp trên mặt vật phẩm (VD: `Education (token)`).
    - `"BILINGUAL_ANCHOR"`: Từ khóa kích hoạt in trên thành phần vật lý (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`).
    - `"CONTEXTUAL_VI"` *(tương thích `"TRANSLATE_VI"`)*: Biểu tượng không chữ và thuật ngữ cơ chế/cốt truyện Việt hóa giàu bản sắc đúng bối cảnh.
- Trình bày tên file đầu ra dự kiến **`<Tên game>_VietSub_<Loại tài liệu>.pdf`**, tóm tắt bối cảnh và bảng thuật ngữ để người dùng duyệt `OK` (bỏ qua bước dừng nếu có `--auto`), sau đó chạy:
```bash
~/.vietsub-kit/bin/vietsub lock-glossary --workspace "<workspace_dir>"
```

### Bước 3: Dịch Lô TSV Có Ngữ Cảnh Mục (`batches/batch_XXX.vi.tsv`) & Lưu Checkpoint
- Đọc `<workspace_dir>/batches/batch_XXX.tsv` (4 cột: `str_id`, `category`, `section_path`, `source_text`) cùng `02_Game_Context_Profile.json` + `03_Terminology_Glossary.json` và ghi sang `<workspace_dir>/batches/batch_XXX.vi.tsv` với cấu trúc 2 cột `STR_ID\tTARGET_VI`.
- Giữ nguyên 100% mã `[ICON_XX]`, con số, phép tính, `KEEP_ORIGINAL` và tên gốc trong `COMPONENT_LABEL`.
- Có thể cử Subagents dịch song song các file batch độc lập, rồi gom checkpoint bằng:
```bash
~/.vietsub-kit/bin/vietsub merge-batch --workspace "<workspace_dir>"
```

### Bước 4: Kiểm Định Toán Học `0-Token` & Ngữ Nghĩa Luật (`verify-text`)
```bash
~/.vietsub-kit/bin/vietsub verify-text --workspace "<workspace_dir>"
```
- Ngoài cổng kiểm tra tự động của CLI, hãy rà soát độc lập ngữ nghĩa luật cho các câu trong `critical_rule_ids` (hoặc toàn bộ câu nếu sách `<= 30` trang) để đảm bảo không sai điều kiện `nếu / khi / tối đa / thay vì`. Nếu sửa file `.vi.tsv`, chạy lại `merge-batch` và `verify-text`.

### Bước 5: Dàn Trang, Cổng QA Bố Cục (`verify-layout` + `Maker != Checker`) & Xuất PDF (`render` -> `verify-layout` -> `export`)
```bash
~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>"
~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"
```
- **Cổng QA Bố Cục 0-Token**: Đọc `<workspace_dir>/06_Visual_QA_Report.json`, bắt buộc đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí:
  1. **`TEXT_ON_GRAPHIC_COLLISION`**: Không đè chữ Tiếng Việt lên hình ảnh, biểu tượng, mũi tên hay ký tự nền (kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`).
  2. **`TOC_STRUCTURE_BROKEN`**: Mục lục / Index / Dot-leader giữ đúng 1 mục = 1 dòng, không rớt dòng vỡ cột, dấu chấm dẫn gọn và cột số trang căn thẳng hàng.
  3. **`OCCLUDED_TEXT_LEAK`**: Không để lộ chữ ẩn từ Master Page (header/footer bị che trắng trên trang bìa gốc).
  4. **`BORDER_OR_MARGIN_BREACH`**: Không tràn chữ xuyên qua đường kẻ ô bảng, khung callout hoặc sát mép trang.
  5. **`TEXT_BLOCK_COLLISION`**: Không đè chữ hoặc dấu thanh Tiếng Việt (`Á`, `Ậ`, `Ệ`...) lên dòng/khối kế cận.
- **QA Sub-agent Độc Lập (`Maker != Checker`)**: Cử 1 **QA Sub-agent độc lập** (không tự sửa code/bản dịch gốc) đối chiếu `verify-text` + `verify-layout` và **bắt buộc dùng `Read` soi trực tiếp bằng mắt** ảnh của: mọi trang trong `flagged_visual_pages` (`<workspace_dir>/comparisons/flagged_page_XXX.webp`), **Trang Mục lục / Bìa** (nếu có) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận 100% không lệch mục lục, không chữ đè hình/ký tự (không mở ảnh các trang sạch khác để tiết kiệm Quota).
- **CẤM bàn giao (`export`)** khi `verify-layout` còn `ERROR` hoặc ảnh soi còn chữ đè hình/mục lục vỡ! Nếu phát hiện lỗi: chỉnh bản dịch / `<workspace_dir>/layout_overrides.json` -> chạy lại `~/.vietsub-kit/bin/vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `~/.vietsub-kit/bin/vietsub verify-layout --workspace "<workspace_dir>"` đến khi sạch `0 ERROR`.
- Chỉ sau khi sạch `0 ERROR` và pass kiểm tra trực quan mới đóng gói PDF hoàn chỉnh:
```bash
~/.vietsub-kit/bin/vietsub export --workspace "<workspace_dir>"
```
- Báo đường dẫn file **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** rõ ràng cho người dùng!
