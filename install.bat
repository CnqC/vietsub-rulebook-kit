@echo off
setlocal
chcp 65001 >nul 2>&1

echo ======================================================================
echo   VietSub-Rulebook-Kit - Trinh Cai Dat Tu Dong 1-Click (Windows)
echo ======================================================================

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [!] Co loi xay ra trong qua trinh cai dat ^(Ma loi: %EXIT_CODE%^).
    echo     Vui long kiem tra ket noi mang hoac gui thong bao nay cho AI Agent.
)

:: Neu nguoi dung bam dup tu Windows Explorer (khong chay tu AI Agent), giu cua so 6 giay de doc thong bao
echo %CMDCMDLINE% | find /i "/c" >nul 2>&1
if "%ERRORLEVEL%"=="0" (
    if "%CI%"=="" if "%CLAUDECODE%"=="" if "%CODEX_SANDBOX%"=="" (
        echo.
        timeout /t 6 >nul 2>&1
    )
)

exit /b %EXIT_CODE%
