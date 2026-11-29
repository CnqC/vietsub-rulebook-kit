#!/usr/bin/env sh
set -eu

REPO_ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
KIT_HOME="${VIETSUB_KIT_HOME:-$HOME/.vietsub-kit}"
TARGET_HOME="${VIETSUB_TARGET_HOME:-$HOME}"
KIT_BIN="$KIT_HOME/bin"
VENV_DIR="$KIT_HOME/.venv"

echo ""
echo "🎲 Đang cài đặt VietSub-Rulebook-Kit vào: $KIT_HOME"

# 1. Tạo cấu trúc thư mục chuẩn
mkdir -p "$KIT_HOME" "$KIT_BIN" "$KIT_HOME/workspaces" "$KIT_HOME/user_glossaries"

# 2. Tìm hoặc tự động tải standalone `uv` (không cần cài sẵn Python hay Git!)
resolve_uv() {
    if command -v uv >/dev/null 2>&1; then
        command -v uv
        return 0
    fi
    for candidate in "$KIT_BIN/uv" "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv"; do
        if [ -x "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

if ! UV_BIN="$(resolve_uv)"; then
    echo "📥 Máy chưa có môi trường Python độc lập — đang tải trình quản lý uv chính thức..."
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$KIT_BIN" UV_NO_MODIFY_PATH=1 sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$KIT_BIN" UV_NO_MODIFY_PATH=1 sh
    else
        echo "❌ Không tìm thấy curl hoặc wget để tải tự động uv. Vui lòng kiểm tra kết nối mạng." >&2
        exit 1
    fi
    UV_BIN="$(resolve_uv)"
fi
echo "✔ Đã sẵn sàng uv tại: $UV_BIN"

# 3. Khởi tạo môi trường Python 3.11 riêng biệt tại ~/.vietsub-kit/.venv
echo "🐍 Đang chuẩn bị môi trường Python riêng (không đụng chạm hệ thống)..."
if ! "$UV_BIN" venv "$VENV_DIR" --python 3.11 --allow-existing; then
    "$UV_BIN" venv "$VENV_DIR" --python ">=3.10" --allow-existing
fi

VENV_PYTHON="$VENV_DIR/bin/python"
VENV_VIETSUB="$VENV_DIR/bin/vietsub"

# 4. Sao chép fonts/, glossaries/, examples/, adapters/ vào ~/.vietsub-kit
if [ "$REPO_ROOT" != "$KIT_HOME" ]; then
    for folder in fonts glossaries examples adapters; do
        if [ -d "$REPO_ROOT/$folder" ]; then
            mkdir -p "$KIT_HOME/$folder"
            cp -R "$REPO_ROOT/$folder/." "$KIT_HOME/$folder/"
        fi
    done
fi
echo "✔ Đã đồng bộ bộ Font Tiếng Việt OFL, Kho Từ Điển Cộng Đồng & Bộ Kết Nối Agent."

# 5. Cài đặt gói vietsub-rulebook-kit vào ~/.vietsub-kit/.venv
echo "📦 Đang cài đặt lõi xử lý PDF & dàn trang Tiếng Việt..."
if ! "$UV_BIN" pip install --python "$VENV_PYTHON" "${REPO_ROOT}[ocr]"; then
    echo "ℹ Cài đặt bản tiêu chuẩn (không kèm gói OCR tùy chọn)..."
    "$UV_BIN" pip install --python "$VENV_PYTHON" "$REPO_ROOT"
fi

# 6. Tạo wrapper ~/.vietsub-kit/bin/vietsub và gắn kỹ năng /vietsub toàn cục
cat > "$KIT_BIN/vietsub" <<'EOF'
#!/usr/bin/env sh
KIT_HOME="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
export VIETSUB_KIT_HOME="${VIETSUB_KIT_HOME:-$KIT_HOME}"
exec "$KIT_HOME/.venv/bin/vietsub" "$@"
EOF
chmod +x "$KIT_BIN/vietsub"

"$VENV_PYTHON" -m vietsub_kit.installer \
    --kit-home "$KIT_HOME" \
    --adapters-dir "$KIT_HOME/adapters" \
    --target-home "$TARGET_HOME"

echo ""
echo "======================================================================"
echo "🎉 CÀI ĐẶT HOÀN TẤT! VietSub-Rulebook-Kit đã sẵn sàng trên máy bạn."
echo "   • Công cụ CLI : $VENV_VIETSUB"
echo "   • Wrapper     : $KIT_BIN/vietsub"
echo "   • Cách dùng   : Mở Claude Code / Antigravity / Codex / Cursor,"
echo "                   gõ /vietsub rồi kéo thả file PDF vào khung chat!"
echo "======================================================================"
