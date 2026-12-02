# HANDOFF & THIẾT KẾ NÂNG CẤP `VietSub-Rulebook-Kit` v1.3

- **Ngày lập**: `2026-12-02`
- **Thư mục mã nguồn dự án mở**: `C:\Users\Admin\OneDrive\Desktop\VietSubForCard\vietsub-rulebook-kit`
- **Thư mục cài đặt runtime toàn cục**: `C:\Users\Admin\.vietsub-kit` (Editable install trỏ trực tiếp về repo trên; sau khi sửa nhớ đồng bộ cả `adapters/antigravity/skills/vietsub/SKILL.md` sang `C:\Users\Admin\.gemini\config\skills\vietsub\SKILL.md` hoặc chạy lại `install.bat`).
- **Trạng thái hiện tại**: Đã chốt phương án thiết kế cùng Quang (**Chọn Hướng A** cho xử lý Ngữ cảnh & Vật phẩm Game). Chưa chạm sửa code nguồn — **tối nay mở phiên mới chỉ cần đọc file Handoff này, lập kế hoạch thi công chi tiết (`writing-plans` + TDD `pytest`) và triển khai ngay**.

---

## 1. Mục Tiêu Cốt Lõi (4 Yêu Cầu Của Quang)

1. **Tốc độ toàn trình 10–15 phút / cuốn Rulebook mà chất lượng vẫn sắc nét**: Triệt tiêu vòng lặp mất 30–40 phút viết script vá bố cục/xóa bóng chữ thủ công sau bước `render`.
2. **Dịch có “Hồn”, hiểu sâu bối cảnh & thành phần vật lý của từng tựa game (Đã chốt Hướng A)**:
   - Hiểu rõ đây là game gì, bối cảnh/cốt truyện ở đâu, luật vận hành ra sao trước khi dịch.
   - **Hướng A (Đã chốt)**: Phân biệt rõ vật phẩm **có in chữ tiếng Anh trực tiếp trên mặt thẻ/token** (giữ nguyên kèm định danh loại vật phẩm như `Education (token)` để người chơi cầm bản vật lý đối chiếu ngay, có thể giải thích ý nghĩa bối cảnh ở mục Thành phần) với vật phẩm **chỉ mang hình vẽ biểu tượng không chữ** hoặc khái niệm cơ chế/cốt truyện (Việt hóa giàu bản sắc, đúng tinh thần thế giới game như *sách / tri thức*, *Thuộc Hạ*, *Sắc Chỉ* thay vì dịch sát từng chữ khô cứng).
3. **Đồng bộ duy nhất 1 họ Font chữ xuyên suốt toàn bộ cuốn sách**: Dù tiêu đề lớn, tiêu đề phụ, chữ thường, **In đậm**, **In nghiêng** hay **Đậm-Nghiêng** đều dùng chung **1 họ font duy nhất** (không pha trộn `Oswald` + `Lora` + `BeVietnamPro` trên cùng cuốn sách).
4. **Khoảng cách dòng & khoảng hở giữa các đoạn (`gap`) khớp tự nhiên với sách gốc**: Xóa bỏ hiện tượng chữ dịch xong bị co lệch cỡ giữa các câu hoặc để lộ khoảng trống (gap) bất hợp lý giữa các khối văn bản.

---

## 2. Chẩn Đoán Nguyên Nhân Gốc Trong Code Hiện Tại (`v1.2.0`)

### 2.1. Điểm nghẽn gây chậm (#1) & lỗi hở khoảng cách/gap (#4)
Qua thực chiến trên *Warhammer 40k* (88 trang) và *Gùgōng* (20 trang), 70% thời gian bị tiêu tốn ở khâu sửa lỗi hậu kỳ do 5 nguyên nhân kỹ thuật trong `src/vietsub_kit/`:

1. **Xé vụn đoạn văn & ghép nhầm qua rãnh 2 cột trong `src/vietsub_kit/extractor.py`**:
   - **Dòng `1197–1206`**: Khi 2 cột chữ đứng cạnh nhau có khoảng rãnh hẹp và đầu cột phải có `[ICON_...]`, điều kiện `gap <= 60.0` nối nhầm dòng cột trái xuyên qua rãnh sang cột phải.
   - **Dòng `1268` (`cand_grp["orig_block"] != ln["orig_block"]`) & dòng `1322–1344`**: Một đoạn văn duy nhất trong PDF gốc bị xé thành 2–3 `TextBlockRecord` rời rạc khi: (a) PyMuPDF tách `orig_block`, (b) dòng đầu có `[ICON_...]` cao `20–25pt` làm dòng 2 thụt lề phải, hoặc (c) dòng cuối của đoạn căn giữa ngắn hơn dòng trên. Khi đoạn văn bị xé nhỏ, mỗi mảnh tự co chữ độc lập $\rightarrow$ sinh khoảng hở trắng (gap) vô lý ở giữa đoạn và gây hàng chục lỗi `TEXT_BLOCK_COLLISION` giả!
2. **Chưa hiệu chuẩn bề rộng quang học (`Optical Font Sizing`) & cố định `LINE_HEIGHT_RATIO = 1.24` trong `src/vietsub_kit/typesetter.py`**:
   - **Dòng `35`**: Dùng cứng `LINE_HEIGHT_RATIO = 1.24` cho mọi sách thay vì đo khoảng cách dòng gốc (`orig_line_pitch_pt`) từ PDF.
   - Font gốc của nhiều sách (như `KavaPro 10pt`) có bề rộng ký tự thực tế chỉ bằng `BeVietnamPro 7.8pt`. Do chưa đo tỷ lệ bề rộng quang học ngay từ bước trích xuất, một số câu bị ép co mạnh trong khi câu ngắn bên dưới giữ nguyên cỡ to $\rightarrow$ vừa lệch cỡ chữ vừa hở gap dọc; đồng thời `user_font_scale` trước đây kéo nhỏ luôn cả `icon_scale`.
3. **Vùng bảo vệ `protected_mockup_zones` quá rộng trong `src/vietsub_kit/mockup_zone.py`**:
   - **Dòng `80–120`**: Các ảnh minh họa bàn chơi/thẻ bài xoay nghiêng không hề chứa PDF text con bên trong vẫn được đưa vào `protected_mockup_zones`, khiến `cleaner.py` không xóa được đuôi câu văn nằm chồng lên viền khung chữ nhật của ảnh và không xóa được bóng `[ICON_...]` cũ.
4. **Tách nền biểu tượng nội dòng & xóa bóng icon cũ chưa triệt để (`inline_icons.py` & `cleaner.py`)**:
   - `inline_icons.py` dòng `119–134`: `_clean_alpha_corners` chỉ flood-fill với ngưỡng `loDiff=(8,8,8)` quá hẹp trước nền giấy da/vân cổ điển, đồng thời `clip` nới `1.2pt` dễ ăn dính dấu ngoặc `(` `)` sát huy hiệu tròn và bắt nhầm hoa văn góc khung trang / ký tự dingbat trang trí (`Whirligig*`, `Wingdings*`, `ZapfDingbats*`).
   - `cleaner.py` dòng `342–349`: `_clean_residual_patch_on_vector_page` dùng `_build_stroke_mask` (chỉ bắt nét mảnh) nên bỏ sót các icon đặc `16–22pt` khi vị trí icon dịch chuyển theo dòng Tiếng Việt.
5. **Thực thi tuần tự & kiểm tra lặp**:
   - `clean_pdf_pages` và `verify-layout` đang xử lý tuần tự từng trang; `cmd_render` đã chạy kiểm tra bố cục bên trong nhưng quy trình CLI vẫn gọi lại `verify-layout` toàn bộ từ đầu gây tốn gấp đôi thời gian rasterize.

### 2.2. Nguyên nhân dịch sát chữ, thiếu ngữ cảnh trò chơi (#2)
- `vietsub init` hiện trích thẳng các dòng chữ ra `strings_unique.tsv` và `batches/batch_XXX.tsv` (chỉ có 3 cột `STR_ID`, `CATEGORY`, `SOURCE_TEXT`) mà:
  1. Không có **Hồ sơ Ngữ cảnh Trò chơi (`02_Game_Context_Profile.json`)** mô tả chủ đề, cốt truyện, mục tiêu, danh sách thành phần vật lý.
  2. Không gắn kèm **Tiêu đề mục hiện tại (`SECTION_CONTEXT`)** vào lô dịch nên Subagent dịch từng câu mù ngữ cảnh.
  3. Trong `models.py` / `entity_guard.py` mới chỉ có `KEEP_ORIGINAL`, `BILINGUAL_ANCHOR`, `TRANSLATE_VI` — chưa có chính sách **`COMPONENT_LABEL`** cho vật phẩm in chữ tiếng Anh như `Education (token)`.

### 2.3. Nguyên nhân pha trộn nhiều Font chữ (#3)
- `FontRegistry.select_key` trong `src/vietsub_kit/typesetter.py` (dòng `82–135`) đang rẽ nhánh sang **3 họ font khác nhau**: `Oswald-Bold.ttf` (`display_bold`), `Lora-Regular/Italic.ttf` (`serif_*`), và `BeVietnamPro-*` (`sans_*`), lại thiếu hẳn biến thể **`Bold-Italic`** (`BeVietnamPro-BoldItalic.ttf`).
- Ngoài ra các tiêu đề chữ trắng `#FFFFFF` nằm trên dải băng màu căn trái chưa tự căn tâm dọc trong lòng dải băng màu nên dấu thanh chữ hoa dễ trồi lên nền giấy sáng phía trên.

---

## 3. Kiến Trúc Giải Pháp Thiết Kế `v1.3` (Triển Khai Tối Nay)

### Mảng 1 — Đồng Bộ 1 Họ Font Duy Nhất & Căn Tâm Dải Băng (`Single-Family Font Engine`)
- **Bổ sung `fonts/BeVietnamPro-BoldItalic.ttf`** (OFL) vào `fonts/` của repo và bộ cài `~/.vietsub-kit/fonts/`.
- **Thiết kế lại `FontRegistry` trong `src/vietsub_kit/typesetter.py`**:
  - Mặc định toàn bộ cuốn sách sử dụng **duy nhất họ `Be Vietnam Pro`** cho 100% các khối văn bản:
    - Thường $\rightarrow$ `BeVietnamPro-Regular.ttf`
    - Đậm (kể cả tiêu đề lớn, tiêu đề mục, chữ hoa) $\rightarrow$ `BeVietnamPro-Bold.ttf`
    - Nghiêng $\rightarrow$ `BeVietnamPro-Italic.ttf`
    - Đậm + Nghiêng $\rightarrow$ `BeVietnamPro-BoldItalic.ttf`
  - Không bao giờ tự ý nhảy sang `Oswald-Bold` hay `Lora` giữa chừng trong một cuốn sách (giữ tùy chọn cấu hình `font_family` cấp dự án nếu sau này người dùng chủ động yêu cầu 1 họ Serif duy nhất cho cả cuốn, nhưng mặc định 100% là 1 họ `BeVietnamPro` đồng nhất).
  - **Tự động căn tâm dọc trên dải băng tiêu đề**: Với khối tiêu đề 1 dòng chữ sáng màu (`#FFFFFF`) nằm trên dải băng màu nền tối, tự động lấy tâm dọc của dải băng màu quanh `bbox_pt` để dấu chữ hoa Tiếng Việt (`Ổ, Á, À, Ắ, Ể...`) luôn nằm trọn trong nền màu.

### Mảng 2 — Giữ Chuẩn Khoảng Cách Dòng & Triệt Tiêu Gap Đoạn Văn (`True Paragraph & Optical Rhythm`)
- **Chống ghép xuyên cột & Gộp đoạn văn thông minh trong `src/vietsub_kit/extractor.py`**:
  1. Nhận diện trước trục rãnh cột (`column_gutters`) trên trang 2–3 cột để cấm tuyệt đối việc nối dòng ngang qua rãnh cột.
  2. Gộp liền mạch các dòng thuộc cùng một đoạn văn kể cả khi PyMuPDF ngắt `orig_block`, khi dòng 2 thụt lề bên phải `[ICON_...]` cao ở đầu đoạn (tự động sinh `flow_bands` chuẩn quanh icon), hoặc khi dòng cuối của đoạn văn căn giữa ngắn hơn các dòng trên.
  3. Lưu thêm 2 trường vào `TextBlockRecord` (`models.py`):
     - `line_pitch_pt: float` — khoảng cách baseline thực tế giữa các dòng của đoạn gốc (nếu khối 1 dòng thì suy ra từ tỷ lệ chuẩn của cấp chữ cùng trang).
     - `optical_font_size_pt: float` — cỡ chữ đã hiệu chuẩn theo tỷ lệ bề rộng ký tự thật giữa font gốc trên PDF và `BeVietnamPro` (gom nhóm theo từng cấp style trên trang để mọi đoạn văn cùng cấp có **cùng một cỡ chữ đồng nhất**, không đoạn to đoạn nhỏ!).
- **Tách độc lập `icon_scale` khỏi cỡ chữ và giữ nhịp đoạn trong `src/vietsub_kit/typesetter.py`**:
  - Biểu tượng `[ICON_...]` luôn giữ kích thước gốc `1.0x` (trừ khi tràn chiều cao dòng mới co nhẹ có kiểm soát), không bị co rúm theo tỷ lệ hiệu chuẩn font.
  - Dàn dòng bằng đúng `line_pitch_pt` của đoạn gốc; với chuỗi các đoạn văn xếp chồng liên tiếp trong cùng một cột (`vertical paragraph stack`), nếu đoạn trên ngắn/dài hơn bản gốc 1 dòng có thể giữ khoảng hở đoạn (`inter-paragraph gap`) đều đặn hoặc giữ neo đỉnh chuẩn khi có hình minh họa ngang hàng bên cạnh.

### Mảng 3 — Dịch Thuật Giàu Ngữ Cảnh Trò Chơi Theo Hướng A (`Context & Component-Aware Localization`)
- **Thêm `02_Game_Context_Profile.json` ngay từ bước `init` / `lock-glossary`**:
  - Chứa tóm tắt ngắn gọn: `game_title`, `theme_and_setting` (bối cảnh/thế giới), `player_role_and_goal` (vai trò & mục tiêu thắng), `tone_style` (giọng văn dịch thuật phù hợp bối cảnh), và `component_overview`.
- **Mở rộng chính sách thuật ngữ trong `models.py`, `entity_guard.py`, `verifier.py` và `SKILL.md` theo đúng Hướng A**:
  1. `KEEP_ORIGINAL`: Tên riêng lá bài vật lý, nhân vật, ô bản đồ có chữ riêng (`Sparky`, `Fuel Shortage`).
  2. **`COMPONENT_LABEL` *(Mới — Hướng A)***: Các token / thẻ / điểm đánh dấu **có in chữ tiếng Anh trực tiếp lên mặt vật phẩm** $\rightarrow$ quy chuẩn thành `<Tên gốc> (<loại vật phẩm>)`, ví dụ `Education (token)`, `Food (token)` (hoặc giải thích ý nghĩa bối cảnh 1 lần ở mục Thành phần rồi giữ `Education (token)` trong luật để người chơi tra cứu vật phẩm thật dễ dàng).
  3. `BILINGUAL_ANCHOR`: Từ khóa kích hoạt in trên thẻ hoặc tên khu vực chính cần neo song ngữ.
  4. `CONTEXTUAL_VI` (kế thừa tương thích ngược với `TRANSLATE_VI`): Thành phần chỉ có biểu tượng hình vẽ không in chữ (sách, lúa, người hầu, thuyền...) và thuật ngữ cơ chế/cốt truyện $\rightarrow$ dịch thoát ý theo đúng linh hồn bối cảnh trong `02_Game_Context_Profile.json`.
- **Bổ sung cột ngữ cảnh mục (`SECTION_PATH`) vào file đọc của Subagent**: Giúp mỗi Subagent dịch song song luôn biết câu hiện tại đang nằm ở *Cốt truyện mở đầu*, *Thiết lập thành phần*, *Luật giải quyết hành động*, hay *Ví dụ minh họa* để chọn từ tự nhiên, có hồn.

### Mảng 4 — Tối Ưu Tốc Độ Đạt Đích 10–15 Phút / Cuốn (`Fast Clean + Zero False-Positive Pipeline`)
- **`mockup_zone.py`**: Chỉ tạo `protected_mockup_zones` cho vùng ảnh thực sự chứa chữ thành phần con bên trong (card mockup có text PDF); các ảnh minh họa thuần hình ảnh chỉ đưa vào `graphic_obstacles` để không bao giờ cản trở việc xóa chữ/icon lân cận.
- **`inline_icons.py`**:
  - Loại bỏ ngay từ đầu các ký tự thuộc font trang trí/hoa văn (`Whirligig*`, `Wingdings*`, `ZapfDingbats*`, `Webdings*`) và các mảnh viền góc sát mép trang.
  - Tách nền alpha thông minh từ 4 cạnh với ngưỡng màu giấy thích ứng (`color_dist <= 32`) + mặt nạ tròn cho huy hiệu tròn + tự gọt bỏ dấu ngoặc đơn `(` `)` bị dính ở mép ngoài.
- **`cleaner.py` & `visual_qa.py`**:
  - Xóa trọn hộp `orig_bbox_pt` của mọi `inline_icon` bằng `cv2.inpaint` toàn vùng (kể cả icon đặc) để không bao giờ còn bóng đôi.
  - Bật xử lý đa luồng (`ThreadPoolExecutor` cho các tác vụ PyMuPDF/OpenCV giải phóng GIL) trong `clean_pdf_pages` và `verify_workspace_layout`, đồng thời lưu cache hash trang để `verify-layout` không phải tính lại các trang vừa được `render` kiểm tra xong.
  - Bổ sung kiểm tra va chạm trực tiếp trên mọi cặp `rendered_line_rects` trong `visual_qa.py` (không bỏ sót các khối từng giao nhau ở bản gốc).

---

## 4. Lộ Trình Thực Thi Ngay Khi Quang Quay Lại Tối Nay

1. **Bước 1**: Mở lại cuộc trò chuyện này (hoặc phiên mới và trỏ vào file `docs/HANDOFF-2026-12-02-vietsub-v1.3-upgrade.md`), kích hoạt `writing-plans` lập danh sách tác vụ kiểm thử TDD ngắn gọn.
2. **Bước 2**: Triển khai 4 mảng nâng cấp vào `src/vietsub_kit/` + tải/đóng gói `BeVietnamPro-BoldItalic.ttf` + cập nhật `SKILL.md` / `AGENTS.md` trên toàn bộ các adapter (`antigravity`, `claude`, `codex`, `cursor_windsurf`) và đồng bộ sang `~/.vietsub-kit` + `~/.gemini/config/skills/vietsub/SKILL.md`.
3. **Bước 3**: Chạy pass 100% bộ Unit & E2E Tests hiện có + các test mới cho 4 mảng (`pytest`).
4. **Bước 4**: Bấm giờ chạy thử nghiệm thực tế (Benchmark) ngay trên 1 cuốn Rulebook thực tế để kiểm chứng mục tiêu **10–15 phút**, **1 họ font đồng nhất**, **khoảng cách đoạn chuẩn gốc** và **văn phong dịch có hồn theo Hướng A**.
