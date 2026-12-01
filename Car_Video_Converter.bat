@echo off
chcp 65001 >nul
set "FFMPEG=%~dp0bin\ffmpeg.exe"
if not exist "%FFMPEG%" set "FFMPEG=ffmpeg"

mkdir "%~dp1Car_Ready" 2>nul

:loop
if "%~1"=="" goto done
echo Хувиргаж байна (Эх чанараар нь): "%~nx1"
"%FFMPEG%" -y -i "%~1" -c:v libx264 -profile:v high -level 4.1 -pix_fmt yuv420p -crf 20 -c:a copy "%~dp1Car_Ready\%~n1.mp4"
shift
goto loop

:done
echo.
echo Бүх видео эх чанараараа машины хөгжимд бэлэн боллоо! (Car_Ready хавтсанд)
pause