@echo off
rem Build bản thử Tauri trên Windows. Bấm đúp hoặc chạy trong thư mục desktop.
rem Cần: Rust (cargo) và Node.js 20+. Lần đầu mất khoảng 5-10 phút.
setlocal
cd /d "%~dp0"

where cargo >nul 2>nul || (echo [!] Chua co Rust. Cai tu https://rustup.rs roi chay lai. & pause & exit /b 1)
where npm >nul 2>nul || (echo [!] Chua co Node.js. Cai ban LTS tu https://nodejs.org roi chay lai. & pause & exit /b 1)

echo === Kiem tra loi dub-audio ===
cargo test -p dub-audio || (pause & exit /b 1)

echo === Cai cong cu Tauri ===
call npm ci || (pause & exit /b 1)

echo === Build bo cai ===
call npx tauri build --bundles nsis || (pause & exit /b 1)

echo.
echo Xong. Bo cai nam trong thu muc:
echo   %~dp0..\target\release\bundle\nsis
echo Chay thu khong can cai:
echo   %~dp0..\target\release\ta-livedub-desktop.exe
explorer "%~dp0..\target\release\bundle\nsis"
pause
