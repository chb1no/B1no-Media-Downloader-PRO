@echo off
setlocal EnableExtensions

cd /d "%~dp0"

for /f "delims=" %%V in ('python -c "from core.updater import APP_VERSION; print(APP_VERSION)"') do set "APP_VER=%%V"
if not defined APP_VER (
    echo [ERROR] Could not read APP_VERSION from core\updater.py
    exit /b 1
)

echo ========================================================
echo   b1no Media v%APP_VER% - Release Builder
echo ========================================================

for /f "delims=" %%I in ('python -c "import sys; print(sys.base_prefix)"') do set "PY_BASE=%%I"
for /f "delims=" %%P in ('python -c "import yt_dlp, os; print(os.path.dirname(yt_dlp.__file__))"') do set "YTDLP_DIR=%%P"
set "YTDLP_EJS_DIR="
for /f "delims=" %%E in ('python -c "import importlib.util; s=importlib.util.find_spec('yt_dlp_ejs'); print(list(s.submodule_search_locations)[0] if s and s.submodule_search_locations else '')"') do set "YTDLP_EJS_DIR=%%E"
set "CERTIFI_DIR="
for /f "delims=" %%C in ('python -c "import certifi, os; print(os.path.dirname(certifi.__file__))"') do set "CERTIFI_DIR=%%C"

if not defined PY_BASE exit /b 1
if not defined YTDLP_DIR exit /b 1
if not defined CERTIFI_DIR (
    echo [ERROR] Could not locate certifi package! Run: pip install certifi
    exit /b 1
)

echo [1/4] Cleaning previous dist\main.dist and dist\main.build...
if exist "dist\main.dist" rmdir /s /q "dist\main.dist"
if exist "dist\main.build" rmdir /s /q "dist\main.build"
if not exist "dist" mkdir "dist"

echo [2/4] Building standalone executable with Nuitka...
python -m nuitka ^
    --standalone ^
    --assume-yes-for-downloads ^
    --windows-console-mode=disable ^
    --enable-plugin=pyside6 ^
    --windows-icon-from-ico=assets\app_icon.ico ^
    --output-dir=dist ^
    --output-filename=b1no_Media.exe ^
    --include-data-dir=assets=assets ^
    --include-data-dir=browser_extension=browser_extension ^
    --include-data-files=bin\*.*=bin/ ^
    --nofollow-import-to=PySide6.QtWebEngineCore ^
    --nofollow-import-to=PySide6.QtWebEngineWidgets ^
    --include-package=http ^
    --include-package=urllib ^
    --include-package=email ^
    --include-package=xml ^
    --include-package=sqlite3 ^
    --include-package=html ^
    --include-package=certifi ^
    --include-package-data=certifi ^
    --nofollow-import-to=yt_dlp ^
    --nofollow-import-to=yt_dlp_ejs ^
    --no-deployment-flag=excluded-module-usage ^
    main.py
if errorlevel 1 exit /b 1

echo [3/4] Copying Python standard library, DLLs, yt_dlp, and yt_dlp_ejs...
robocopy "%PY_BASE%\Lib" "dist\main.dist" /E /XD __pycache__ site-packages test idlelib tkinter ensurepip venv /NFL /NDL /NJH /NJS /NC /NS
if errorlevel 8 exit /b 1

xcopy /Y /Q "%PY_BASE%\DLLs\*.dll" "dist\main.dist\" >nul
if errorlevel 1 exit /b 1
xcopy /Y /Q "%PY_BASE%\DLLs\*.pyd" "dist\main.dist\" >nul
if errorlevel 1 exit /b 1

robocopy "%YTDLP_DIR%" "dist\main.dist\yt_dlp" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NC /NS
if errorlevel 8 exit /b 1

if defined YTDLP_EJS_DIR (
    if exist "%YTDLP_EJS_DIR%" (
        robocopy "%YTDLP_EJS_DIR%" "dist\main.dist\yt_dlp_ejs" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NC /NS
        if errorlevel 8 exit /b 1
    )
)

if not exist "dist\main.dist\certifi\cacert.pem" (
    robocopy "%CERTIFI_DIR%" "dist\main.dist\certifi" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NC /NS
    if errorlevel 8 exit /b 1
)
if not exist "dist\main.dist\certifi\cacert.pem" (
    echo [ERROR] Missing dist\main.dist\certifi\cacert.pem after build!
    exit /b 1
)

if exist "dist\main.dist\logs" rmdir /s /q "dist\main.dist\logs"

echo [4/4] Packaging Windows Installer with Inno Setup...
set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC_EXE%" (
    echo [ERROR] Inno Setup 6 ISCC.exe not found at "%ISCC_EXE%"
    exit /b 1
)

"%ISCC_EXE%" /DMyAppVersion=%APP_VER% "B1no_Setup.iss"
if errorlevel 1 exit /b 1

if not exist "dist\b1no_Media_v%APP_VER%_Setup.exe" (
    echo [ERROR] Expected installer dist\b1no_Media_v%APP_VER%_Setup.exe was not created!
    exit /b 1
)

echo ========================================================
echo   BUILD COMPLETE: dist\b1no_Media_v%APP_VER%_Setup.exe
echo ========================================================
endlocal
