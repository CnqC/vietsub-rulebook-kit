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
   - **Bước 2 (`lock-glossary`)**: Hoàn thiện `<workspace_dir>/03_Terminology_Glossary.json` với `physical_card_lock: true`, khóa cứng `KEEP_ORIGINAL` cho tên thẻ bài vật lý / ô bản đồ / cột tra cứu A–Z (tuyệt đối không dịch tên thẻ chim/nhân vật sang tiếng Việt in hoa!), dùng `BILINGUAL_ANCHOR` cho từ khóa kích hoạt in trên thẻ. Hiển thị bảng tóm tắt + tên file `<Tên game>_VietSub_<Loại tài liệu>.pdf` để người dùng gõ **`OK`** (bỏ qua nếu `--auto`), sau đó chạy `vietsub lock-glossary`.
   - **Bước 3 (Dịch song song bằng `Task` Subagents)**:
     - Với sách có từ `>= 2` lô `batches/batch_XXX.tsv`, hãy dùng công cụ `Task` cử các Subagent dịch song song (mỗi Subagent nhận đường dẫn `03_Terminology_Glossary.json` + các lô `batch_XXX.tsv` riêng biệt, xuất đúng định dạng 2 cột `STR_ID\tTARGET_VI` ra `batch_XXX.vi.tsv`, giữ nguyên 100% mã `[ICON_XX]` và số liệu).
     - Sau khi các Subagent hoàn tất, chạy `vietsub merge-batch`.
   - **Bước 4 (`verify-text` + Kiểm định Luật độc lập)**:
     - Chạy `vietsub verify-text` kiểm tra `0-Token` (ID, con số, `[ICON_XX]`, Glossary, khóa tên thẻ).
     - Dùng 1 lượt kiểm tra độc lập rà soát `critical_rule_ids` (câu điều kiện, công thức tính điểm, thiết lập) đối chiếu bản gốc để đảm bảo không sai lệch luật chơi. Sửa sạch mọi cảnh báo nếu có.
   - **Bước 5 (`render` + Soi `flagged_visual_pages` + `export`)**:
     - Chạy `vietsub render`.
     - **Chỉ dùng công cụ `Read` xem các file ảnh trong `flagged_visual_pages` (`comparisons/flagged_page_XXX.webp`)**; không đọc ảnh các trang đã đạt chuẩn để tiết kiệm tối đa hạn mức Claude! Tinh chỉnh `layout_overrides.json` nếu cần và chạy lại `vietsub render --pages <N>`.
     - Chạy `vietsub export` và gửi đường dẫn file `<Tên game>_VietSub_<Loại tài liệu>.pdf` hoàn chỉnh cho người dùng.
