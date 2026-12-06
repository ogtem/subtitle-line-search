@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem 8743 portunu halihazirda kullanan eski bir python surecini temizle (cakismayi onlemek icin)
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8743" ^| findstr "LISTENING" 2^>nul') do (
    taskkill /F /PID %%p >nul 2>&1
)

rem Gercek LAN/Wi-Fi IP'sini bul (varsayilan ag gecidi olan aktif adapter)
set LANIP=
for /f "delims=" %%i in ('powershell -NoProfile -Command "(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null -and $_.NetAdapter.Status -eq 'Up' }).IPv4Address.IPAddress | Select-Object -First 1" 2^>nul') do set LANIP=%%i

echo.
echo ================================================
echo   Altyazi Arama sunucusu baslatiliyor
echo ================================================
echo   Bu bilgisayardan      : http://127.0.0.1:8743/search.html
if defined LANIP (
    echo   Ayni Wi-Fi'deki telefon/bilgisayardan : http://!LANIP!:8743/search.html
) else (
    echo   Ag IP'si bulunamadi. "ipconfig" ile IPv4 adresinizi kontrol edin.
)
echo ================================================
echo   Not: Windows Guvenlik Duvari ilk seferinde izin isteyebilir,
echo        "Ozel aglar" (Private networks) icin izin verin.
echo   Kapatmak icin: bu pencereyi kapatin ya da Ctrl+C.
echo.

python server.py

echo.
echo [Sunucu durdu ya da bir hata olustu - yukaridaki mesaja bakin]
pause
