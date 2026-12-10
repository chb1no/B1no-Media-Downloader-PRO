import faulthandler
import gc
import logging
import os
import sys
import threading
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

_debug_log = os.path.join(base_dir, "logs", "b1no_debug.log")
_faulthandler_fp = open(_debug_log, "a", encoding="utf-8", buffering=1)
try:
    faulthandler.enable(file=_faulthandler_fp, all_threads=True)
except Exception:
    pass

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


def _handle_thread_exception(args):
    app_logger.critical(
        "Uncaught thread exception in %s",
        getattr(args.thread, "name", "unknown"),
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


sys.excepthook = _handle_uncaught_exception
threading.excepthook = _handle_thread_exception

# Програм хаанаас ч ажилласан хажуу дахь bin/ хавтсыг (ffmpeg, deno, yt-dlp) таниулах
from core.paths import apply_ytdlp_override_path, get_bin_dir, get_project_root

APP_DIR = get_project_root()
BIN_DIR = get_bin_dir()
if BIN_DIR.exists():
    os.environ["PATH"] = str(BIN_DIR) + os.pathsep + os.environ.get("PATH", "")
apply_ytdlp_override_path()

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase, QFont
from ui.splash_screen import SpinnerSplashScreen
from ui.theme import FONT_UI, load_app_icon, resolve_asset_path

if __name__ == "__main__":
    app_logger.info(
        "Starting b1no Media (compiled=%s, base_dir=%s)",
        IS_COMPILED,
        base_dir,
    )
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("b1no.Media.1.3")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("b1no Media")
    app.setWindowIcon(load_app_icon())

    splash = SpinnerSplashScreen()
    splash.show()
    app.processEvents()

    # Prevent Python cyclic GC from collecting PySide6 GUI wrappers on background QThreadPool worker threads
    gc.disable()
    _gc_ticks = [0]

    def _run_main_thread_gc():
        _gc_ticks[0] += 1
        try:
            if _gc_ticks[0] % 6 == 0:
                gc.collect()
            else:
                gc.collect(1)
        except Exception:
            pass

    _gc_timer = QTimer(app)
    _gc_timer.setInterval(5000)
    _gc_timer.timeout.connect(_run_main_thread_gc)
    _gc_timer.start()

    splash.set_status("Фонт болон интерфэйс ачаалж байна...")
    fonts_dir = resolve_asset_path(os.path.join("assets", "fonts"))
    for font_file in ["Inter_24pt-Regular.ttf", "Rajdhani-Bold.ttf", "Orbitron-Bold.ttf"]:
        p = fonts_dir / font_file
        if p.exists():
            QFontDatabase.addApplicationFont(str(p))

    app.setFont(QFont(FONT_UI, 10))
    splash.set_status("Цонх болон модулиудыг бэлдэж байна...")
    from ui.main_window import MainWindow

    app.processEvents()
    win = MainWindow()
    splash.set_status("Бэлэн боллоо...")
    win.show()
    app.processEvents()
    splash.finish(win)

    try:
        sys.exit(app.exec())
    finally:
        _gc_timer.stop()
        gc.enable()
        gc.collect()
