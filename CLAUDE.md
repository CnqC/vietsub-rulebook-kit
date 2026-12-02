# Claude Code Instructions — `VietSub-Rulebook-Kit` (`CLAUDE.md`)

Chào mừng Claude Code! Đây là kho công cụ **`VietSub-Rulebook-Kit`** giúp người chơi Board Game dịch sách luật (*Rulebook*, *Appendix*, *Scenario Book*, *Player Aid*) từ mọi ngôn ngữ sang **Tiếng Việt** giữ nguyên đồ họa gốc 1:1 với chi phí Token thấp nhất.

Hãy đọc và tuân thủ toàn bộ quy trình tại `@AGENTS.md`. Dưới đây là các quy tắc tối ưu riêng cho **Claude Code**:

## 1. Khởi Động Nhanh & Cài Đặt Cho Người Mới
- Luôn giao tiếp bằng **Tiếng Việt thân thiện, dễ hiểu cho người không biết lập trình**.
- Đường dẫn CLI ưu tiên:
  - Windows: `~/.vietsub-kit/.venv/Scripts/vietsub.exe` (hoặc `.venv/Scripts/vietsub.exe`)
  - macOS / Linux: `~/.vietsub-kit/.venv/bin/vietsub` (hoặc `.venv/bin/vietsub`)
- Nếu người dùng nói **"Cài đặt công cụ này vào máy giúp tôi"** hoặc máy chưa có `~/.vietsub-kit`:
  1. Trên Windows chạy `./install.bat`; trên macOS/Linux chạy `sh ./install.sh`.
  2. Chạy `vietsub doctor` xác nhận trạng thái xanh tất cả các mục.
  3. Thông báo người dùng đã có thể dùng lệnh `/vietsub` ở bất kỳ thư mục nào trên máy!

## 2. Xử Lý Lệnh `/vietsub` Chống Treo & Tối Ưu Subagents Trên Claude Code
1. **Gõ `/vietsub` không kèm đường dẫn**:
   - Không tự bật cửa sổ GUI (`--gui`). Trả lời ngay:
     *"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*
2. **Gõ `/vietsub help` hoặc hỏi cách dùng**:
   - Hướng dẫn 3 bước ngắn gọn bằng tiếng Việt và gợi ý chạy thử `/vietsub demo`.
3. **Gõ `/vietsub <đường_dẫn_pdf>`**:
   - **Bước 1 (`init`)**: Chạy `vietsub init --input "<pdf>" [--out-dir "<dir>"] [--preview 3]`. Nếu `total_pages > 25` và chưa chọn chế độ, mời người dùng chọn giữa **(1) Dịch thử 3 trang đầu (`--preview 3`)** hoặc **(2) Dịch toàn bộ**.
   - **Bước 2 (`lock-glossary`)**: Hoàn thiện `<workspace_dir>/02_Game_Context_Profile.json` (chủ đề, bối cảnh, mục tiêu, giọng văn, phân loại vật phẩm in chữ vs chỉ có biểu tượng) và `<workspace_dir>/03_Terminology_Glossary.json` với `physical_card_lock: true`: khóa cứng `KEEP_ORIGINAL` cho tên thẻ bài vật lý / ô bản đồ / cột tra cứu A–Z, dùng `COMPONENT_LABEL` (Hướng A, VD: `Education (token)`) cho token/vật phẩm có in chữ tiếng Anh trên mặt, dùng `BILINGUAL_ANCHOR` cho từ khóa kích hoạt in trên thẻ, và `CONTEXTUAL_VI` để Việt hóa giàu bản sắc cho biểu tượng không chữ & thuật ngữ bối cảnh. Hiển thị bảng tóm tắt + tên file `<Tên game>_VietSub_<Loại tài liệu>.pdf` để người dùng gõ **`OK`** (bỏ qua nếu `--auto`), sau đó chạy `vietsub lock-glossary`.
   - **Bước 3 (Dịch song song bằng `Task` Subagents)**:
     - Với sách có từ `>= 2` lô `batches/batch_XXX.tsv` (gồm 4 cột `str_id`, `category`, `section_path`, `source_text`), hãy dùng công cụ `Task` cử các Subagent dịch song song (mỗi Subagent nhận `02_Game_Context_Profile.json` + `03_Terminology_Glossary.json` + các lô `batch_XXX.tsv` riêng biệt, đọc cột `section_path` để dịch đúng hồn bối cảnh, xuất đúng định dạng 2 cột `STR_ID\tTARGET_VI` ra `batch_XXX.vi.tsv`, giữ nguyên 100% mã `[ICON_XX]`, số liệu, `KEEP_ORIGINAL` và `COMPONENT_LABEL`).
     - Sau khi các Subagent hoàn tất, chạy `vietsub merge-batch`.
   - **Bước 4 (`verify-text` + Kiểm định Luật độc lập)**:
     - Chạy `vietsub verify-text` kiểm tra `0-Token` (ID, con số, `[ICON_XX]`, Glossary, khóa tên thẻ).
     - Dùng 1 lượt kiểm tra độc lập rà soát `critical_rule_ids` (câu điều kiện, công thức tính điểm, thiết lập) đối chiếu bản gốc để đảm bảo không sai lệch luật chơi. Sửa sạch mọi cảnh báo nếu có.
   - **Bước 5 (`render` + Cổng QA `verify-layout` & `Maker != Checker` + `export`)**:
     - Chạy `vietsub render --workspace "<workspace_dir>"`, sau đó chạy ngay lệnh 0-Token `vietsub verify-layout --workspace "<workspace_dir>"` và đọc `<workspace_dir>/06_Visual_QA_Report.json`. Bắt buộc đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí: `TEXT_ON_GRAPHIC_COLLISION` (không đè chữ lên hình/icon/mũi tên/ký tự nền qua kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`), `TOC_STRUCTURE_BROKEN` (Mục lục/Index/Dot-leader 1 mục = 1 dòng, không rớt dòng vỡ cột, cột số trang thẳng hàng), `OCCLUDED_TEXT_LEAK` (không lộ chữ ẩn Master Page trên trang bìa gốc), `BORDER_OR_MARGIN_BREACH` (không tràn qua đường kẻ bảng/khung callout/mép trang), và `TEXT_BLOCK_COLLISION` (không đè chữ hay dấu thanh Tiếng Việt `Á`, `Ậ`, `Ệ`... lên dòng/khối kế cận).
     - **QA Sub-agent độc lập (`Maker != Checker`)**: Dùng `Task` cử 1 **QA Sub-agent độc lập** (không tự sửa code/bản dịch gốc) kiểm tra kết quả `verify-text` + `verify-layout` và **bắt buộc dùng `Read` xem trực tiếp bằng mắt** ảnh của: mọi trang trong `flagged_visual_pages` (`comparisons/flagged_page_XXX.webp`), **Trang Mục lục / Bìa** (nếu có) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận 100% không lệch mục lục, không chữ đè hình/ký tự (không đọc tràn lan các trang sạch khác để tiết kiệm hạn mức Claude).
     - **CẤM bàn giao (`export`)** khi `verify-layout` còn `ERROR` hoặc ảnh soi trực quan còn chữ đè hình/mục lục vỡ! Nếu phát hiện lỗi: chỉnh bản dịch / `layout_overrides.json` -> chạy lại `vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `vietsub verify-layout --workspace "<workspace_dir>"` tới khi sạch `0 ERROR`.
     - Chỉ sau khi sạch `0 ERROR` và pass kiểm tra trực quan mới chạy `vietsub export --workspace "<workspace_dir>"` và gửi đường dẫn file `<Tên game>_VietSub_<Loại tài liệu>.pdf` hoàn chỉnh cho người dùng.
