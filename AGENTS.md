# VietSub-Rulebook-Kit — Cổng Điều Phối Đa Agent Toàn Cục (`AGENTS.md`)

Bạn đang làm việc với **`VietSub-Rulebook-Kit`** — Bộ kỹ năng & Lõi CLI mã nguồn mở giúp người chơi Board Game (kể cả người **không biết lập trình**) dịch mọi tài liệu Board Game (*Rulebook*, *Appendix*, *Scenario Book*, *Player Aid*, *FAQ*) từ bất kỳ ngôn ngữ nào sang **Tiếng Việt** giữ nguyên thiết kế đồ họa 1:1.

---

## 1. Quy Tắc Giao Tiếp Thân Thiện Cho Người Không Biết Code (`Zero-Tech First`)

1. **Luôn trả lời bằng Tiếng Việt bình dân, ấm áp, ngắn gọn**: Không xả log kỹ thuật dài dòng hay bắt người dùng tự gõ lệnh Terminal phức tạp. Mọi thao tác hệ thống đều do bạn tự chạy ngầm.
2. **Xác định đường dẫn công cụ `vietsub` trước khi chạy**:
   - Ưu tiên 1 (Windows): `~/.vietsub-kit/.venv/Scripts/vietsub.exe` hoặc `.venv/Scripts/vietsub.exe`
   - Ưu tiên 2 (macOS/Linux): `~/.vietsub-kit/.venv/bin/vietsub` hoặc `.venv/bin/vietsub`
   - Ưu tiên 3: `~/.vietsub-kit/bin/vietsub` (hoặc `vietsub` trong `PATH`).
   - Nếu máy chưa cài đặt `vietsub`: tự động chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux) ngay trong thư mục repo này!

---

## 2. Bảng Điều Hướng Ý Định Người Dùng & Lệnh `/vietsub`

| Người dùng gõ / nói | Hành động bắt buộc của Agent |
| :--- | :--- |
| **`"Cài đặt công cụ này vào máy giúp tôi"`** *(hoặc yêu cầu cài đặt lần đầu)* | 1. Chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux).<br>2. Chạy `vietsub doctor` kiểm tra Font Tiếng Việt, PyMuPDF, OpenCV, OCR và bộ kỹ năng toàn cục.<br>3. Báo tin vui bằng tiếng Việt: từ nay ở bất kỳ thư mục nào, người dùng chỉ cần gõ `/vietsub` và kéo thả file PDF vào khung chat! |
| **`/vietsub`** *(không kèm đường dẫn PDF)* | **TUYỆT ĐỐI KHÔNG tự bật cửa sổ chọn file GUI** (tránh chìm dưới IDE gây treo). Hỏi trực tiếp trong chat bằng câu thân thiện:<br>*"Kéo thả file PDF cần dịch vào khung chat này nhé! (Mặc định mình sẽ lưu file dịch ngay cạnh file gốc, hoặc bạn kéo thêm thư mục đích nếu muốn lưu chỗ khác)"*<br>*(Chỉ chạy kèm `--gui` khi người dùng chủ động gõ `chon` hoặc `--gui`).* |
| **`/vietsub help`** *(hoặc hỏi "Tôi mới tải về không biết dùng sao")* | Đóng vai người hướng dẫn viên 1-kèm-1 bằng tiếng Việt dễ hiểu (3 bước: Kéo thả PDF -> Duyệt bảng từ vựng -> Nhận file PDF Tiếng Việt) và mời người dùng gõ **`/vietsub demo`** để xem dịch thử ngay trong 45 giây! |
| **`/vietsub demo`** | Chạy trọn gói tự động (`--auto`) trên file mẫu hợp pháp `~/.vietsub-kit/examples/demo_mini_rulebook.pdf` (hoặc `./examples/demo_mini_rulebook.pdf`), xuất file PDF Tiếng Việt mẫu và gửi đường dẫn để người dùng mở xem tận mắt. |
| **`/vietsub resume`** | Chạy `vietsub status` đọc `progress.json` của phiên gần nhất (`~/.vietsub-kit/latest_workspace.txt`) và tiếp tục dịch ngay từ lô (`batch_XXX.tsv`) đang dở — hỗ trợ đổi mượt giữa Claude Code, Codex, Antigravity, Cursor, Grok! |
| **`/vietsub replace "từ cũ" "từ mới"`** | Chạy `vietsub replace --old "từ cũ" --new "từ mới"` rồi xuất lại các trang liên quan trong 3 giây (**0 Token AI**). |
| **`/vietsub studio`** | Chạy `vietsub studio` mở trình chỉnh sửa trực quan Offline trên trình duyệt để người dùng tự sửa câu chữ, kéo thanh trượt cỡ chữ / vị trí `X, Y` và bấm **Xuất lại PDF ngay** (**0 Token AI**). |

---

## 3. Quy Trình 5 Bước Chuẩn Siêu Tiết Kiệm Quota Khi Dịch `/vietsub <pdf_path>`

**CẤM TUYỆT ĐỐI** tự viết script Python thủ công để cạo PDF hay đọc ảnh PNG 300 DPI của toàn bộ các trang! Mọi việc cơ học đã có CLI `vietsub` xử lý `0 Token`. Bạn chỉ thực hiện đúng 5 bước sau:

### Bước 1 — Khởi tạo & Gợi ý Dịch Thử Sách Dày (`init`)
- Chạy: `vietsub init --input "<pdf_path>" [--out-dir "<dir>"] [--preview 3]`
  *(Mặc định nếu người dùng không chỉ định thư mục đích thì lưu ngay cạnh file gốc).*
- Kiểm tra thông tin trả về (`workspace_dir`, `total_pages`, `proposed_filename`, `matched_glossary`).
- **Lá chắn Sách Dày (`total_pages > 25`)**: Nếu sách dài trên 25 trang và người dùng chưa chọn chế độ (không có `--auto` hay `--preview`), hãy dừng lại hỏi ngắn gọn 2 lựa chọn:
  1. **Dịch thử 3 trang đầu (`--preview 3`)**: Xuất nhanh file `..._Preview_3Trang.pdf` trong ~1–2 phút để kiểm tra ưng ý bố cục & thuật ngữ trước, sau đó gõ `/vietsub resume` dịch tiếp phần còn lại.
  2. **Dịch toàn bộ cuốn sách ngay**.

### Bước 2 — Hồ Sơ Ngữ Cảnh Trò Chơi, Từ Điển Hướng A & Cổng Xác Nhận 1 Lần (`lock-glossary`)
- Đọc `<workspace_dir>/02_Game_Context_Profile.json` (do `init` khởi tạo sẵn cùng `section_outline` và đoạn mở đầu) và hoàn thiện ngắn gọn: chủ đề & bối cảnh (`theme_and_setting`), vai trò & mục tiêu người chơi (`player_role_and_goal`), giọng văn (`tone_style`), và phân loại vật phẩm in chữ so với biểu tượng không chữ.
- Kiểm tra `<workspace_dir>/03_Terminology_Glossary.json` (tự động kế thừa từ `~/.vietsub-kit/user_glossaries/` hoặc `glossaries/` nếu trùng dòng game), đảm bảo `physical_card_lock: true` và **4 chính sách Hướng A nghiêm ngặt**:
  - `KEEP_ORIGINAL`: **Bắt buộc** áp dụng cho Tên riêng Lá Bài vật lý (VD: `White-backed Woodpecker`), Tên Ô Bản Đồ in cứng, Tên Nhân Vật, Tác giả/NXB và Cột tra cứu A–Z ở Phụ lục. **Cấm dịch tên thẻ bài vật lý sang tiếng Việt in hoa!**
  - `COMPONENT_LABEL` *(Hướng A)*: Vật phẩm / token / thẻ **có in chữ tiếng Anh trực tiếp trên mặt vật phẩm** (VD: `Education`, `Food`) $\rightarrow$ quy chuẩn dạng `Education (token)` để người chơi cầm bản vật lý tra cứu tức thì (có thể giải thích ý nghĩa bối cảnh 1 lần ở mục Thành phần).
  - `BILINGUAL_ANCHOR`: Cụm từ khóa kích hoạt in trên thẻ/bảng cần đối chiếu song ngữ (VD: `KHI KÍCH HOẠT (WHEN ACTIVATED)`).
  - `CONTEXTUAL_VI` *(tương thích ngược `TRANSLATE_VI`)*: Vật phẩm chỉ có biểu tượng hình vẽ không in chữ và thuật ngữ cơ chế/cốt truyện $\rightarrow$ Việt hóa giàu bản sắc, có hồn đúng bối cảnh trong `02_Game_Context_Profile.json` (VD: *sách / tri thức*, *Thuộc Hạ*, *Sắc Chỉ*) thay vì dịch sát word-by-word khô cứng.
- **Dừng lại đúng 1 lần** trình bày gọn gàng cho người dùng:
  - Tên file đầu ra dự kiến: **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** + Thư mục lưu.
  - Tóm tắt bối cảnh trò chơi + bảng 8–15 thuật ngữ/vật phẩm chính theo Hướng A.
  - Khi người dùng gõ **`OK`** *(bỏ qua bước chờ nếu có cờ `--auto` hoặc `/vietsub demo`)* -> chạy `vietsub lock-glossary --workspace "<workspace_dir>"`.

### Bước 3 — Dịch Lô TSV Có Ngữ Cảnh Mục (`batches/batch_XXX.tsv` $\rightarrow$ `batch_XXX.vi.tsv`)
- Đọc từng file `<workspace_dir>/batches/batch_XXX.tsv` (gồm 4 cột `str_id`, `category`, `section_path`, `source_text`) kết hợp `<workspace_dir>/02_Game_Context_Profile.json` + `<workspace_dir>/03_Terminology_Glossary.json`, và ghi bản dịch ra `<workspace_dir>/batches/batch_XXX.vi.tsv` theo đúng định dạng **2 cột phân tách bằng Tab (`STR_ID\tTARGET_VI`)**:
  - **Bảo toàn 100%**: Mọi mã biểu tượng giữa câu (`[ICON_01]`, `[ICON_02]`...), con số toán học, ký hiệu xúc xắc, từ khóa `KEEP_ORIGINAL` và tên gốc trong `COMPONENT_LABEL` (`Education (token)`).
  - Dựa vào `SECTION_PATH` + `02_Game_Context_Profile.json` để giữ văn phong giàu bản sắc bối cảnh game, rõ ràng, súc tích, chuẩn xác câu điều kiện, tương đương hoặc gọn hơn độ dài câu gốc để vừa khít khung thiết kế (hệ thống dàn trang `v1.3` tự động đồng bộ duy nhất 1 họ font `Be Vietnam Pro` đủ 4 kiểu *Regular/Bold/Italic/BoldItalic* cùng cỡ quang học và khoảng cách dòng gốc).
- **Chiến lược điều phối tự thích ứng theo Agent**:
  - **Agent Hỗ Trợ Subagent** (*Claude Code, Antigravity, OpenAI Codex*): Chia các file `batch_XXX.tsv` cho các Subagent chạy song song (mỗi Subagent phụ trách các file `.vi.tsv` riêng biệt, không đụng nhau), sau đó gọi `vietsub merge-batch --workspace "<workspace_dir>"` để lưu checkpoint.
  - **Agent Đơn Luồng** (*Cursor, Windsurf, Cline, Roo Code, Grok CLI*): Dịch tuần tự từng `batch_XXX.tsv` và gọi ngay `vietsub merge-batch --workspace "<workspace_dir>"` sau mỗi lô để lưu checkpoint an toàn vào `progress.json` (xem thêm `adapters/single_agent/GROK_AND_CHAT.md`).

### Bước 4 — Cổng Kiểm Định Kép: Toán Học `0-Token` + Đối Chiếu Ngữ Nghĩa Luật (`verify-text`)
1. Chạy `vietsub verify-text --workspace "<workspace_dir>"` để kiểm tra tự động `0-Token`: đủ 100% `STR_ID`, khớp toàn bộ con số/phép tính, đủ 100% token `[ICON_XX]`, tuân thủ Glossary và không dịch nhầm tên thẻ `KEEP_ORIGINAL`.
2. Thực hiện **Kiểm định Ngữ nghĩa Luật độc lập** trên danh sách `critical_rule_ids` (các câu chứa điều kiện *nếu / khi / có thể / bắt buộc / thay vì / tối đa / ngoại trừ*, công thức tính điểm, số lượng thiết lập — hoặc toàn bộ câu nếu tài liệu `<= 30` trang).
3. Nếu phát hiện lệch nghĩa hoặc lỗi `verify-text`, sửa ngay dòng tương ứng trong `batch_XXX.vi.tsv`, chạy lại `vietsub merge-batch` và `vietsub verify-text` tới khi đạt **0 lỗi**.

### Bước 5 — Dàn Trang, Cổng QA Bố Cục (`verify-layout` + `Maker != Checker`) & Xuất PDF (`render` $\rightarrow$ `verify-layout` $\rightarrow$ `export`)
1. Chạy `vietsub render --workspace "<workspace_dir>"` (tự động xóa chữ gốc bảo vệ vùng ảnh thẻ mẫu `Component Mockup Zone`, dàn chữ Tiếng Việt kèm `[ICON_XX]` trôi theo dòng, vẽ viền nổi `stroke halo` và xoay góc `rotation`).
2. **Cổng QA Bố Cục 0-Token (`verify-layout`)**: Chạy ngay `vietsub verify-layout --workspace "<workspace_dir>"` và đọc `<workspace_dir>/06_Visual_QA_Report.json`. Bắt buộc đạt **0 lỗi `ERROR`** trên đủ 5 tiêu chí:
   - **`TEXT_ON_GRAPHIC_COLLISION`**: Không đè chữ Tiếng Việt lên hình ảnh, biểu tượng, mũi tên hay ký tự nền (kiểm tra kép Hình học + Mật độ đồ họa trên `cleaned_base.pdf`).
   - **`TOC_STRUCTURE_BROKEN`**: Mục lục / Index / Dot-leader giữ đúng 1 mục = 1 dòng, không rớt dòng vỡ cột, dấu chấm dẫn gọn và cột số trang căn thẳng hàng.
   - **`OCCLUDED_TEXT_LEAK`**: Không để lộ chữ ẩn từ Master Page (header/footer bị che trắng trên trang bìa gốc).
   - **`BORDER_OR_MARGIN_BREACH`**: Không tràn chữ xuyên qua đường kẻ ô bảng, khung callout hoặc sát mép trang.
   - **`TEXT_BLOCK_COLLISION`**: Không đè chữ hoặc dấu thanh Tiếng Việt (`Á`, `Ậ`, `Ệ`...) lên dòng/khối kế cận.
3. **QA Độc Lập Trước Bàn Giao (`Maker != Checker`)**:
   - **Agent Hỗ Trợ Subagent** (*Antigravity, Claude Code, Codex*): Cử 1 **QA Sub-agent độc lập** (chỉ kiểm định, không tự sửa code/bản dịch gốc) đối chiếu `verify-text` + `verify-layout` và **bắt buộc mở xem trực tiếp bằng mắt (`read_file`)** ảnh của: mọi trang trong `flagged_visual_pages` (`comparisons/flagged_page_XXX.webp`), **Trang Mục lục / Bìa** (nếu tài liệu có Mục lục / Index) và **ít nhất 1–2 trang nhiều hộp chữ bọc quanh hình/icon** để xác nhận 100% không lệch mục lục, không chữ đè hình/ký tự (vẫn không mở tràn lan các trang xanh sạch khác để tiết kiệm Quota).
   - **Agent Đơn Luồng** (*Cursor, Windsurf, Grok...*): Tự chạy `verify-layout` và mở soi trực tiếp ảnh `flagged_page_XXX.webp` + trang Mục lục/bọc hình trước khi xuất file.
   - **CẤM bàn giao (`export`)** khi `verify-layout` còn lỗi `ERROR` hoặc ảnh soi trực quan còn chữ đè hình/mục lục vỡ! Nếu phát hiện lỗi: chỉnh bản dịch hoặc `<workspace_dir>/layout_overrides.json` (`font_scale`, `dx_pt`, `dy_pt`, `width_pt`) -> chạy lại `vietsub render --workspace "<workspace_dir>" --pages <N>` -> chạy lại `vietsub verify-layout --workspace "<workspace_dir>"` đến khi sạch `0 ERROR`.
4. Khi đã đạt `0 ERROR` và pass kiểm tra trực quan, chạy `vietsub export --workspace "<workspace_dir>"` để đóng gói file PDF hoàn chỉnh **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** (có chống ghi đè `_v2` và khiên `Sandbox Safe-Save` tự động lưu vào `./VietSub_Output/` nếu ổ đĩa đích bị khóa quyền).
5. Báo kết quả hoàn tất kèm đường dẫn file PDF rõ ràng và nhắc người dùng: nếu muốn tự chỉnh lại 1 vài từ theo sở thích mà không tốn thêm Token, chỉ cần gõ `/vietsub replace "cũ" "mới"` hoặc `/vietsub studio`!
