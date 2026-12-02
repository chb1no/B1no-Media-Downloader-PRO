@echo off
setlocal EnableExtensions

cd /d "%~dp0"

echo ========================================================
echo   B1no Media Downloader PRO v1.1.0 - Release Builder
echo ========================================================

for /f "delims=" %%I in ('python -c "import sys; print(sys.base_prefix)"') do set "PY_BASE=%%I"
for /f "delims=" %%P in ('python -c "import yt_dlp, os; print(os.path.dirname(yt_dlp.__file__))"') do set "YTDLP_DIR=%%P"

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
    --output-filename=B1no_Media_Downloader_PRO.exe ^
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
    --nofollow-import-to=yt_dlp ^
    --no-deployment-flag=excluded-module-usage ^
    main.py
if errorlevel 1 exit /b 1

echo [3/4] Copying Python standard library, DLLs, and yt_dlp...
robocopy "%PY_BASE%\Lib" "dist\main.dist" /E /XD __pycache__ site-packages test idlelib tkinter ensurepip venv /NFL /NDL /NJH /NJS /NC /NS
xcopy /Y /Q "%PY_BASE%\DLLs\*.dll" "dist\main.dist\" >nul
xcopy /Y /Q "%PY_BASE%\DLLs\*.pyd" "dist\main.dist\" >nul
robocopy "%YTDLP_DIR%" "dist\main.dist\yt_dlp" /E /XD __pycache__ /NFL /NDL /NJH /NJS /NC /NS

echo [4/4] Packaging Windows Installer with Inno Setup...
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" "B1no_Setup.iss"
if errorlevel 1 exit /b 1

echo BUILD COMPLETE!
endlocal


