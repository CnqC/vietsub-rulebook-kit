[CmdletBinding()]
param(
    [string]$KitHome = $(if ($env:VIETSUB_KIT_HOME) { $env:VIETSUB_KIT_HOME } else { Join-Path $HOME ".vietsub-kit" }),
    [string]$TargetHome = $HOME
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Definition
$KitHome = [System.IO.Path]::GetFullPath($KitHome)
$KitBin = Join-Path $KitHome "bin"
$VenvDir = Join-Path $KitHome ".venv"

Write-Host ""
Write-Host "🎲 Đang cài đặt VietSub-Rulebook-Kit vào: $KitHome" -ForegroundColor Cyan

# 1. Tạo cấu trúc thư mục chuẩn tại ~/.vietsub-kit
foreach ($sub in @("", "bin", "workspaces", "user_glossaries")) {
    $dirPath = if ($sub) { Join-Path $KitHome $sub } else { $KitHome }
    if (-not (Test-Path -LiteralPath $dirPath)) {
        New-Item -ItemType Directory -Path $dirPath -Force | Out-Null
    }
}

# 2. Tìm hoặc tự động tải standalone `uv` (không cần máy có sẵn Python hay Git!)
function Resolve-UvBinary {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path -LiteralPath $cmd.Source)) {
        return $cmd.Source
    }
    $candidates = @(
        (Join-Path $KitBin "uv.exe"),
        (Join-Path $HOME ".local\bin\uv.exe"),
        (Join-Path $HOME ".cargo\bin\uv.exe")
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }
    return $null
}

$UvExe = Resolve-UvBinary
if (-not $UvExe) {
    Write-Host "📥 Máy chưa có môi trường Python độc lập — đang tải trình quản lý uv chính thức..." -ForegroundColor Yellow
    $env:UV_INSTALL_DIR = $KitBin
    $env:UV_NO_MODIFY_PATH = "1"
    Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" | Invoke-Expression
    $UvExe = Resolve-UvBinary
    if (-not $UvExe) {
        throw "Không thể tải tự động công cụ uv. Vui lòng kiểm tra kết nối Internet và thử lại."
    }
}
Write-Host "✔ Đã sẵn sàng uv tại: $UvExe" -ForegroundColor Green

# 3. Khởi tạo môi trường Python 3.11 riêng biệt tại ~/.vietsub-kit/.venv
Write-Host "🐍 Đang chuẩn bị môi trường Python riêng (không đụng chạm hệ thống)..." -ForegroundColor Cyan
try {
    & $UvExe venv $VenvDir --python 3.11 --allow-existing
    if ($LASTEXITCODE -ne 0) { throw "Fallback Python >=3.10" }
} catch {
    & $UvExe venv $VenvDir --python ">=3.10" --allow-existing
    if ($LASTEXITCODE -ne 0) {
        throw "Không thể khởi tạo môi trường Python ảo tại $VenvDir."
    }
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$VenvVietsub = Join-Path $VenvDir "Scripts\vietsub.exe"

# 4. Sao chép fonts/, glossaries/, examples/, adapters/ vào ~/.vietsub-kit
$RepoFull = [System.IO.Path]::GetFullPath($RepoRoot)
if ($RepoFull.TrimEnd('\') -ne $KitHome.TrimEnd('\')) {
    foreach ($folder in @("fonts", "glossaries", "examples", "adapters")) {
        $srcFolder = Join-Path $RepoFull $folder
        $dstFolder = Join-Path $KitHome $folder
        if (Test-Path -LiteralPath $srcFolder) {
            if (-not (Test-Path -LiteralPath $dstFolder)) {
                New-Item -ItemType Directory -Path $dstFolder -Force | Out-Null
            }
            Copy-Item -Path (Join-Path $srcFolder "*") -Destination $dstFolder -Recurse -Force
        }
    }
}
Write-Host "✔ Đã đồng bộ bộ Font Tiếng Việt OFL, Kho Từ Điển Cộng Đồng & Bộ Kết Nối Agent." -ForegroundColor Green

# 5. Cài đặt gói vietsub-rulebook-kit (ưu tiên kèm OCR cho bản scan)
Write-Host "📦 Đang cài đặt lõi xử lý PDF & dàn trang Tiếng Việt..." -ForegroundColor Cyan
$ocrSpec = "$RepoFull[ocr]"
& $UvExe pip install --python $VenvPython $ocrSpec
if ($LASTEXITCODE -ne 0) {
    Write-Host "ℹ Cài đặt bản tiêu chuẩn (không kèm gói OCR tùy chọn)..." -ForegroundColor Yellow
    & $UvExe pip install --python $VenvPython $RepoFull
    if ($LASTEXITCODE -ne 0) {
        throw "Cài đặt gói vietsub-rulebook-kit thất bại."
    }
}

# 6. Tạo wrapper ~/.vietsub-kit/bin/vietsub.cmd và gắn lệnh /vietsub vào mọi AI Agent
$WrapperCmd = Join-Path $KitBin "vietsub.cmd"
$WrapperContent = "@echo off`r`nset `"VIETSUB_KIT_HOME=%~dp0..`"`r`n`"%~dp0..\.venv\Scripts\vietsub.exe`" %*`r`n"
[System.IO.File]::WriteAllText($WrapperCmd, $WrapperContent, [System.Text.Encoding]::UTF8)

& $VenvPython -m vietsub_kit.installer --kit-home $KitHome --adapters-dir (Join-Path $KitHome "adapters") --target-home $TargetHome
if ($LASTEXITCODE -ne 0) {
    throw "Không thể gắn kỹ năng /vietsub vào thư mục cấu hình Agent."
}

# 7. Thêm ~/.vietsub-kit/bin vào User PATH (không báo lỗi nếu chạy trong Sandbox hạn chế Registry)
try {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    $pathParts = $userPath -split ";" | Where-Object { $_ -ne "" }
    if ($pathParts -notcontains $KitBin) {
        $newPath = if ($userPath) { "$KitBin;$userPath" } else { $KitBin }
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    }
} catch {
    # Bỏ qua an toàn nếu chạy trong môi trường Sandbox khóa Registry
}

Write-Host ""
Write-Host "======================================================================" -ForegroundColor Green
Write-Host "🎉 CÀI ĐẶT HOÀN TẤT! VietSub-Rulebook-Kit đã sẵn sàng trên máy bạn." -ForegroundColor Green
Write-Host "   • Công cụ CLI : $VenvVietsub"
Write-Host "   • Wrapper     : $WrapperCmd"
Write-Host "   • Cách dùng   : Mở Claude Code / Antigravity / Codex / Cursor,"
Write-Host "                   gõ /vietsub rồi kéo thả file PDF vào khung chat!"
Write-Host "======================================================================" -ForegroundColor Green
