# 🎲 VietSub-Rulebook-Kit

[![CI](https://github.com/CnqC/vietsub-rulebook-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/CnqC/vietsub-rulebook-kit/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/CnqC/vietsub-rulebook-kit?include_prereleases&label=Release)](https://github.com/CnqC/vietsub-rulebook-kit/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-d97706.svg)](LICENSE)
[![Hướng Dẫn Tương Tác](https://img.shields.io/badge/C%E1%BA%A9m_Nang_60_Gi%C3%A2y-M%E1%BB%9F_Tr%E1%BB%B1c_Ti%E1%BA%BFp-1b6b53)](https://cnqc.github.io/vietsub-rulebook-kit/Huong_Dan_Su_Dung.html)

**Công cụ & Bộ kỹ năng mã nguồn mở giúp mọi người chơi Board Game (kể cả người hoàn toàn không biết lập trình) dịch sách luật (*Rulebook*), phụ lục (*Appendix*), sách kịch bản (*Scenario Book* 100–200 trang) và tờ tham chiếu (*Player Aid*) từ bất kỳ ngôn ngữ nào sang Tiếng Việt giữ nguyên thiết kế đồ họa 1:1.**

> 👉 **Mới sử dụng lần đầu?** Xem ngay **[Cẩm Nang Tương Tác 60 Giây (Trực tuyến)](https://cnqc.github.io/vietsub-rulebook-kit/Huong_Dan_Su_Dung.html)** hoặc bấm đúp mở trực tiếp file **`Huong_Dan_Su_Dung.html`** ngay sau khi tải về (hoạt động 100% Offline, có sẵn nút copy câu lệnh 1-click)!
>
> ⚠️ **Lưu ý quan trọng ngay từ đầu**: Bộ công cụ này chạy thông qua **các phần mềm AI Agent cài trên máy tính** (`Claude Code`, `Antigravity`, `OpenAI Codex`, `Cursor`, `Windsurf`, `Cline / Roo Code + Grok`...) — tận dụng ngay gói thuê bao bạn đang dùng mà **không cần mua thêm API Key lẻ**. Công cụ **không chạy trên tab web chat trình duyệt thông thường** (`claude.ai`, `grok.com`, `chatgpt.com`) do trình duyệt web không có quyền đọc/vẽ lại file PDF trên ổ cứng máy tính.

---

## ✨ Trước & Sau Khi Dùng `VietSub-Rulebook-Kit`

| Thách thức thực tế của sách luật Board Game | Cách dịch thủ công / Web thông thường | Chuẩn 1:1 của `VietSub-Rulebook-Kit` |
| :--- | :--- | :--- |
| **Tên riêng in trên lá bài vật lý** *(VD: `White-backed Woodpecker` trong Wingspan)* | Dịch nhầm sang tiếng Việt in hoa làm người cầm bài gốc mất khả năng dò A–Z và vỡ khung tiêu đề. | **Khóa cứng `KEEP_ORIGINAL`**: Giữ nguyên tên thẻ gốc để tra cứu A–Z chính xác, dịch trọn vẹn hiệu ứng & luật chơi. |
| **Biểu tượng nằm giữa câu văn** *(đồng xu, tia sét, xúc xắc trong Ark Nova, Root...)* | Chữ tiếng Việt dài hơn cán đè che khuất biểu tượng tài nguyên. | **`Inline Icon Flow`**: Tự động tách mảnh `[ICON_XX]` và dàn biểu tượng trôi mềm mại theo đúng vị trí từ trong câu Tiếng Việt. |
| **Hình chụp lá bài mẫu** *(mục Giải phẫu lá bài / Thiết lập bàn chơi)* | OCR cạo nhầm chữ nhỏ bên trong ảnh chụp lá bài làm nát hình minh họa. | **`Component Mockup Protection`**: Bảo vệ nguyên vẹn bên trong ảnh thẻ mẫu, chỉ dịch các hộp chú thích mũi tên bên ngoài. |
| **Chi phí Quota / Token cho sách dày 100–200 trang** | Tốn hàng nghìn bước gọi lệnh, dễ hết lượt giữa chừng và mất trắng tiến độ. | **Tiết kiệm 85–90% Quota**: Python CLI lo phần cơ học `0 Token`; hỗ trợ **Dịch thử 3 trang** và gõ `/vietsub resume` đổi sang Agent khác chạy tiếp! |
| **Muốn tự sửa 1–2 từ theo ý nhóm chơi sau khi xuất PDF** | Phải chạy lại AI tốn thêm thời gian và hạn mức. | **Sửa hậu kỳ `0 Token`**: Gõ `/vietsub studio` mở trình sửa trên trình duyệt hoặc `/vietsub replace "cũ" "mới"` xuất lại PDF trong 3 giây! |

---

## 🚀 3 Bước Dành Cho Người Không Biết Lập Trình (`Zero-Tech`)

Bạn **không cần cài sẵn Python**, **không cần biết Git**, không lo lỗi đỏ PowerShell `ExecutionPolicy`:

1. **Tải về & Cài đặt 1 lần duy nhất (60 giây)**:
   - Bấm nút xanh **`Code -> Download ZIP`** ở góc trên trang này (hoặc tải từ mục [Releases](https://github.com/CnqC/vietsub-rulebook-kit/releases)), giải nén ra máy tính.
   - **Cách nhanh nhất trên Windows**: Bấm đúp vào file **`install.bat`**.
   - **Hoặc nhờ AI làm hộ**: Mở thư mục vừa giải nén trong phần mềm AI Agent bạn đang dùng rồi gõ đúng câu tiếng Việt:
     ```text
     Cài đặt công cụ này vào máy giúp tôi
     ```
2. **Gõ `/vietsub` + Kéo thả file PDF vào khung chat**:
   - Từ nay ở bất kỳ thư mục nào, bạn chỉ cần gõ **`/vietsub`** rồi dùng chuột **kéo thả file PDF cần dịch vào ô chat** (như gửi file qua Zalo).
   - *(Muốn xem làm mẫu trước trong 45 giây? Gõ ngay **`/vietsub demo`**!)*
3. **Ngó bảng từ vựng, gõ `OK` & Mở file đọc ngay**:
   - AI sẽ gợi ý tên file chuẩn đẹp **`<Tên game>_VietSub_<Loại tài liệu>.pdf`** kèm bảng thuật ngữ tóm tắt.
   - Bạn gõ **`OK`** $\rightarrow$ File PDF Tiếng Việt sắc nét 300 DPI sẽ xuất hiện **ngay cạnh file PDF gốc**!

---

## 🧭 Sổ Tay Bỏ Túi: Chỉ 4 Câu Lệnh Duy Nhất Cần Nhớ

| Câu lệnh | Công dụng | Tốn Token AI? |
| :--- | :--- | :---: |
| **`/vietsub`** | Bắt đầu dịch mới (hỏi thân thiện để bạn kéo thả PDF vào khung chat; sách `> 25 trang` tự gợi ý dịch thử 3 trang đầu). | Có (Tối ưu 90%) |
| **`/vietsub resume`** | Tiếp tục dịch ngay từ trang/lô đang dở — dùng được cả khi bạn chuyển từ Claude Code sang Codex, Antigravity hay Grok! | Có (Chỉ phần còn lại) |
| **`/vietsub studio`** | Bật trình chỉnh sửa trực quan Offline trên trình duyệt để tự sửa câu chữ, nhích cỡ chữ/tọa độ và xuất lại PDF trong 3 giây *(hoặc gõ `/vietsub replace "từ cũ" "từ mới"`)*. | **0 Token** |
| **`/vietsub help`** | Gọi trợ lý hướng dẫn viên tiếng Việt 1-kèm-1 hoặc chạy thử **`/vietsub demo`** trên file mẫu 2 trang hợp pháp đi kèm. | Tối thiểu |

---

## 🤖 Bảng Tương Thích Đa Nền Tảng AI Agent

Khi chạy `install.bat` (Windows) hoặc `sh ./install.sh` (macOS/Linux), bộ công cụ tự động gắn kỹ năng `/vietsub` toàn cục vào máy của bạn:

| Phần mềm Local AI Agent | Chế độ điều phối | Nơi tự động gắn kỹ năng toàn cục |
| :--- | :--- | :--- |
| **Claude Code** | Đa Subagent song song + Soi ảnh ngoại lệ WebP | `~/.claude/commands/vietsub.md` & `~/.claude/skills/vietsub/SKILL.md` |
| **Google Antigravity** | Đa Subagent song song + Link mở file trực tiếp | `~/.gemini/config/skills/vietsub/SKILL.md` |
| **OpenAI Codex** | Kỹ năng `$vietsub` / `/vietsub` + Đa luồng | `~/.codex/skills/vietsub/SKILL.md` |
| **Cursor / Windsurf** | Tuần tự lưu Checkpoint an toàn sau mỗi lô | `~/.cursor/rules/vietsub.mdc` + `AGENTS.md` |
| **Cline / Roo Code / Grok CLI** | Tuần tự lưu Checkpoint (`GROK_AND_CHAT.md`) | `AGENTS.md` + `adapters/single_agent/GROK_AND_CHAT.md` |

---

## 📚 Kho Từ Điển Chuẩn Cộng Đồng Đính Kèm Sẵn (`glossaries/`)

Bộ cài đi kèm sẵn 6 bộ từ điển thuật ngữ chuẩn hóa (đã bật khóa bảo vệ tên thẻ vật lý `physical_card_lock: true`) và tự động lưu thêm từ điển riêng của bạn vào `~/.vietsub-kit/user_glossaries/` để đồng bộ 100% khi dịch tiếp các bản *Expansion* hay *Player Aid* cùng dòng game:

- `glossaries/wingspan.json` — **Wingspan & European Expansion** *(Giữ nguyên tên thẻ chim gốc `KEEP_ORIGINAL` + Song ngữ từ khóa kích hoạt `KHI KÍCH HOẠT (WHEN ACTIVATED)`)*
- `glossaries/the-white-castle.json` — **The White Castle & Matcha Expansion**
- `glossaries/castles-of-burgundy.json` — **The Castles of Burgundy (Special Edition)**
- `glossaries/harmonies.json` — **Harmonies (Libellud)**
- `glossaries/grand-austria-hotel.json` — **Grand Austria Hotel & Let's Waltz!**
- `glossaries/splendor-duel.json` — **Splendor Duel & The Counterfeiters**

### Đóng góp thêm từ điển cho cộng đồng (Contributing)
Hoan nghênh mọi đóng góp từ điển thuật ngữ Board Game mới qua Pull Request! Chỉ cần tạo file `glossaries/<ten-game-slug>.json` theo chuẩn `GlossaryDoc` (3 chính sách hợp lệ: `KEEP_ORIGINAL`, `BILINGUAL_ANCHOR`, `TRANSLATE_VI`) — tuyệt đối **không đính kèm file PDF sách luật thương mại có bản quyền** vào Pull Request.

---

## 🛠️ Dành Cho Lập Trình Viên (Architecture & Tests)

```bash
# Cài đặt môi trường phát triển cục bộ
uv sync --extra ocr --extra dev

# Chạy toàn bộ kiểm thử tự động & xác thực kho từ điển
uv run pytest -q
```

- **Giấy phép**: Phát hành miễn phí dưới giấy phép mở [MIT License](LICENSE).
- **Tài liệu tương tác Offline/Online**: [`Huong_Dan_Su_Dung.html`](https://cnqc.github.io/vietsub-rulebook-kit/Huong_Dan_Su_Dung.html)
