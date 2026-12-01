import faulthandler
import logging
import os
import sys
from pathlib import Path

IS_COMPILED = getattr(sys, "frozen", False) or ("__compiled__" in globals())

if IS_COMPILED:
    real_exe_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    base_dir = real_exe_dir
else:
    base_dir = os.path.dirname(os.path.abspath(__file__))

logs_dir = os.path.join(base_dir, "logs")
os.makedirs(logs_dir, exist_ok=True)

_webengine_proc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "QtWebEngineProcess.exe")
if os.path.exists(_webengine_proc):
    os.environ["QTWEBENGINEPROCESS_PATH"] = _webengine_proc

_chromium_log = os.path.join(base_dir, "logs", "chromium_engine.log")
_chromium_flags = (
    "--no-sandbox --disable-gpu-sandbox --disable-gpu --disable-software-rasterizer "
    "--disable-dev-shm-usage --no-zygote "
    "--disable-features=RendererCodeIntegrity,IsolateOrigins,site-per-process "
    "--js-flags=--jitless "
    "--enable-logging --log-file=" + _chromium_log
)
_runtime_log_fp = None

if IS_COMPILED:
    _exe_runtime_log = os.path.join(base_dir, "logs", "exe_runtime.log")
    _runtime_log_fp = open(_exe_runtime_log, "a", encoding="utf-8", buffering=1)
    sys.stderr = _runtime_log_fp
    faulthandler.enable(file=_runtime_log_fp, all_threads=True)

os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = _chromium_flags

_debug_log = os.path.join(base_dir, "logs", "b1no_debug.log")
_log_handlers: list[logging.Handler] = [
    logging.FileHandler(_debug_log, encoding="utf-8"),
]
if sys.stderr is not None:
    _log_handlers.append(logging.StreamHandler(sys.stderr))

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=_log_handlers,
    force=True,
)
app_logger = logging.getLogger("B1noApp")


def _handle_uncaught_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    app_logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_traceback))


sys.excepthook = _handle_uncaught_exception

_web_profile_dir = os.path.join(base_dir, "data", "web_profile")
os.makedirs(_web_profile_dir, exist_ok=True)
sys.argv.extend([
    "--no-sandbox",
    f"--user-data-dir={_web_profile_dir}",
    "--ignore-certificate-errors",
])

# Програм хаанаас ч ажилласан хажуу дахь bin/ хавтсыг (ffmpeg.exe, deno.exe) таниулах
APP_DIR = Path(base_dir)
BIN_DIR = APP_DIR / "bin"
if BIN_DIR.exists():
    os.environ["PATH"] = str(BIN_DIR) + os.pathsep + os.environ.get("PATH", "")

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase, QFont

QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)

from ui.main_window import MainWindow

if __name__ == "__main__":
    app_logger.info(
        "Starting B1no Media Downloader PRO (compiled=%s, base_dir=%s, flags=%s)",
        IS_COMPILED,
        base_dir,
        os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"),
    )
    app = QApplication(sys.argv)

    fonts_dir = APP_DIR / "assets" / "fonts"
    for font_file in ["Inter_24pt-Regular.ttf", "Rajdhani-Bold.ttf", "Orbitron-Bold.ttf"]:
        p = fonts_dir / font_file
        if p.exists():
            QFontDatabase.addApplicationFont(str(p))

    app.setFont(QFont("Segoe UI", 10))

    win = MainWindow()
    win.show()

    sys.exit(app.exec())
