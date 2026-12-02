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

_runtime_log_fp = None
if IS_COMPILED:
    _exe_runtime_log = os.path.join(base_dir, "logs", "exe_runtime.log")
    _runtime_log_fp = open(_exe_runtime_log, "a", encoding="utf-8", buffering=1)
    sys.stderr = _runtime_log_fp
    faulthandler.enable(file=_runtime_log_fp, all_threads=True)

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

# Програм хаанаас ч ажилласан хажуу дахь bin/ хавтсыг (ffmpeg.exe, deno.exe) таниулах
APP_DIR = Path(base_dir)
BIN_DIR = APP_DIR / "bin"
if BIN_DIR.exists():
    os.environ["PATH"] = str(BIN_DIR) + os.pathsep + os.environ.get("PATH", "")

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase, QFont
from ui.main_window import MainWindow
from ui.theme import load_app_icon, resolve_asset_path

if __name__ == "__main__":
    app_logger.info(
        "Starting B1no Media Downloader PRO (compiled=%s, base_dir=%s)",
        IS_COMPILED,
        base_dir,
    )
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("B1no.MediaDownloader.PRO.1.1")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setWindowIcon(load_app_icon())

    fonts_dir = resolve_asset_path(os.path.join("assets", "fonts"))
    for font_file in ["Inter_24pt-Regular.ttf", "Rajdhani-Bold.ttf", "Orbitron-Bold.ttf"]:
        p = fonts_dir / font_file
        if p.exists():
            QFontDatabase.addApplicationFont(str(p))

    app.setFont(QFont("Segoe UI", 10))

    win = MainWindow()
    win.show()

    sys.exit(app.exec())
