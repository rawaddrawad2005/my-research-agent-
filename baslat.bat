@echo off
setlocal
title Otonom Web Arastirma Ajani + Mission Control
set "PATH=%SystemRoot%\System32;%SystemRoot%;%PATH%"

set "APP_DIR="
if exist "%~dp0run_web.py" set "APP_DIR=%~dp0"
if not defined APP_DIR if exist "%USERPROFILE%\.gemini\antigravity\scratch\web-research-agent\run_web.py" set "APP_DIR=%USERPROFILE%\.gemini\antigravity\scratch\web-research-agent"

if not defined APP_DIR (
    echo [HATA] Proje klasoru (run_web.py) bulunamadi!
    echo Aranan konum: %USERPROFILE%\.gemini\antigravity\scratch\web-research-agent\run_web.py
    pause
    exit /b 1
)

cd /d "%APP_DIR%"

set "PY_EXE="
if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY_EXE set "PY_EXE=python"

"%PY_EXE%" --version >nul 2>nul
if errorlevel 1 (
    echo [HATA] Python bulunamadi!
    echo Aranan konum: %LOCALAPPDATA%\Programs\Python\Python314\python.exe
    pause
    exit /b 1
)

"%PY_EXE%" -c "import socket, sys; s=socket.socket(); s.settimeout(0.6); r=s.connect_ex(('127.0.0.1', 8000)); s.close(); sys.exit(0 if r==0 else 1)"
if not errorlevel 1 (
    echo [BILGI] Sunucu zaten 127.0.0.1:8000 uzerinde calisiyor.
    echo [BILGI] Ajan Arayuzu ve Mission Control tarayicida aciliyor...
    "%PY_EXE%" -c "import webbrowser; webbrowser.open('http://127.0.0.1:8000'); webbrowser.open_new_tab('http://127.0.0.1:8000/mission-control')"
    exit /b 0
)

echo ============================================================
echo   Otonom Web Arastirma Ajani baslatiliyor...
echo   Klasor: %APP_DIR%
echo   Python: %PY_EXE%
echo   Sunucu hazir olunca tarayicida iki sekme otomatik acilacak:
echo     - Ajan Arayuzu    : http://127.0.0.1:8000
echo     - Mission Control : http://127.0.0.1:8000/mission-control
echo   NOT: Kullanirken bu siyah pencereyi KAPATMAYIN (asagi kucultebilirsiniz).
echo ============================================================
echo.

"%PY_EXE%" run_web.py --open-browser

if errorlevel 1 (
    echo.
    echo [HATA] Sunucu durdu veya baslatilamadi. Yukaridaki hatayi kontrol edin.
    pause
    exit /b 1
)
