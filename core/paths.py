import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

APP_DISPLAY_NAME = "b1no Media"
DB_FILENAME = "b1no_media.db"

logger = logging.getLogger("B1noApp")


def is_compiled_app() -> bool:
    return bool(getattr(sys, "frozen", False) or ("__compiled__" in globals()))


def get_project_root() -> Path:
    """Return application base directory across source, Nuitka, PyInstaller, and macOS .app bundles."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    if is_compiled_app():
        exe_dir = Path(os.path.abspath(sys.argv[0])).resolve().parent
        # macOS .app/Contents/MacOS -> check Contents/Resources if present
        resources_dir = exe_dir.parent / "Resources"
        if exe_dir.name == "MacOS" and resources_dir.exists():
            return resources_dir
        return exe_dir
    return Path(__file__).resolve().parents[1]


def get_bin_dir() -> Path:
    """Locate bundled bin/ directory across source, Windows Nuitka, and macOS .app bundles."""
    candidates = [
        get_project_root() / "bin",
        Path(__file__).resolve().parents[1] / "bin",
        Path(sys.executable).resolve().parent / "bin",
        Path(os.path.abspath(sys.argv[0])).resolve().parent / "bin",
        Path.cwd() / "bin",
    ]
    for path in candidates:
        if path.exists() and path.is_dir():
            return path
    return candidates[0]


def tool_filename(base_name: str, platform: Optional[str] = None) -> str:
    """Return executable filename for target platform (.exe on Windows, plain binary on macOS/Linux)."""
    plat = platform or sys.platform
    stem = base_name[:-4] if base_name.lower().endswith(".exe") else base_name
    return f"{stem}.exe" if plat == "win32" else stem


def find_tool(base_name: str, platform: Optional[str] = None) -> Optional[str]:
    """Locate a bundled bin/ tool (ffmpeg, ffprobe, yt-dlp, deno) or fall back to PATH."""
    plat = platform or sys.platform
    exe_name = tool_filename(base_name, platform=plat)
    candidates = [
        get_project_root() / "bin" / exe_name,
        Path(__file__).resolve().parents[1] / "bin" / exe_name,
        Path(sys.executable).resolve().parent / "bin" / exe_name,
        Path(os.path.abspath(sys.argv[0])).resolve().parent / "bin" / exe_name,
        Path.cwd() / "bin" / exe_name,
    ]
    for path in candidates:
        if path.exists() and path.is_file():
            return str(path)

    stem = base_name[:-4] if base_name.lower().endswith(".exe") else base_name
    return shutil.which(exe_name) or shutil.which(stem)


def find_ffmpeg() -> Optional[str]:
    return find_tool("ffmpeg")


def find_ffprobe() -> Optional[str]:
    return find_tool("ffprobe")


def find_ytdlp() -> Optional[str]:
    return find_tool("yt-dlp")


def find_deno() -> Optional[str]:
    return find_tool("deno")


def get_app_data_dir(platform: Optional[str] = None) -> Path:
    """Return OS-standard user data directory (%APPDATA%\\b1no Media or ~/Library/Application Support/b1no Media)."""
    plat = platform or sys.platform
    if plat == "win32":
        root = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    elif plat == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    app_dir = root / APP_DISPLAY_NAME
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir


def get_ytdlp_override_dir(platform: Optional[str] = None) -> Path:
    """Return writable user directory holding updated yt_dlp/ package overrides."""
    return get_app_data_dir(platform=platform) / "yt_dlp_override"


def apply_ytdlp_override_path(platform: Optional[str] = None) -> Optional[Path]:
    """Prepend yt_dlp_override to sys.path when an updated yt_dlp package is present."""
    override_dir = get_ytdlp_override_dir(platform=platform)
    if (override_dir / "yt_dlp" / "__init__.py").exists():
        s = str(override_dir)
        if s in sys.path:
            sys.path.remove(s)
        sys.path.insert(0, s)
        return override_dir
    return None


def get_database_path(
    platform: Optional[str] = None,
    legacy_paths: Optional[list[Path]] = None,
) -> Path:
    """Return SQLite database path inside AppData/Application Support, migrating legacy DB if found."""
    app_dir = get_app_data_dir(platform=platform)
    target_db = app_dir / DB_FILENAME
    if target_db.exists():
        return target_db

    candidates = legacy_paths if legacy_paths is not None else [
        Path.home() / "b1no_media_downloader_pro.db",
        Path(__file__).resolve().parents[1] / "data" / "b1no_pro.db",
        get_project_root() / "data" / "b1no_pro.db",
    ]
    for old_path in candidates:
        try:
            if old_path.exists() and old_path.is_file() and old_path.stat().st_size > 0:
                shutil.copy2(old_path, target_db)
                logger.info("Migrated legacy database from %s to %s", old_path, target_db)
                break
        except Exception as exc:
            logger.warning("Failed to migrate database from %s: %s", old_path, exc)
    return target_db


def _reveal_windows_shell(target: Path) -> bool:
    """Select *target* inside Windows Explorer via SHOpenFolderAndSelectItems."""
    try:
        import ctypes
        from ctypes import wintypes

        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        try:
            pidl = ctypes.c_void_p()
            sfgao = wintypes.ULONG()
            hr = shell32.SHParseDisplayName(
                os.path.normpath(str(target)), None, ctypes.byref(pidl), 0, ctypes.byref(sfgao)
            )
            if hr != 0 or not pidl:
                return False
            try:
                hr_sel = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
                return hr_sel == 0
            finally:
                ole32.CoTaskMemFree(pidl)
        finally:
            ole32.CoUninitialize()
    except Exception:
        return False


def build_reveal_command(target_path: Path | str, platform: Optional[str] = None) -> tuple[list[str], bool]:
    """Build OS file-manager command to reveal *target_path*, returning (argv, is_file_select)."""
    plat = platform or sys.platform
    p = Path(target_path).expanduser()
    is_file = p.is_file() if p.exists() else False
    existing_target = p if p.exists() else (p.parent if p.parent.exists() else None)
    if existing_target is None:
        return [], False

    norm = os.path.normpath(str(existing_target))
    if plat == "win32":
        if is_file:
            return ["explorer.exe", "/select,", norm], True
        folder = norm if existing_target.is_dir() else os.path.normpath(str(existing_target.parent))
        return ["explorer.exe", folder], False
    if plat == "darwin":
        if is_file:
            return ["open", "-R", norm], True
        folder = norm if existing_target.is_dir() else os.path.normpath(str(existing_target.parent))
        return ["open", folder], False

    folder = norm if existing_target.is_dir() else os.path.normpath(str(existing_target.parent))
    return ["xdg-open", folder], False


def reveal_in_folder(target_path: Path | str) -> bool:
    """Open the system file manager and highlight *target_path* when it is a file."""
    if not target_path:
        return False
    p = Path(target_path).expanduser()
    if not p.exists():
        if p.parent.exists():
            p = p.parent
        else:
            return False

    if sys.platform == "win32" and p.is_file() and _reveal_windows_shell(p):
        return True

    cmd, _ = build_reveal_command(p)
    if not cmd:
        return False
    try:
        subprocess.Popen(cmd)
        return True
    except Exception as exc:
        logger.warning("Failed to reveal %s in folder (%s): %s", p, cmd, exc)
        return False


def get_task_temp_dir(save_dir: Path | str, task_id: str) -> Path:
    """Create and return per-task temp directory `<save_dir>/_b1no_tmp/<task_id>` off C: Temp."""
    base = Path(save_dir) if save_dir else (Path.home() / "Downloads")
    safe_id = "".join(c for c in str(task_id or "tmp") if c.isalnum() or c in ("-", "_")) or "tmp"
    task_dir = base / "_b1no_tmp" / safe_id
    task_dir.mkdir(parents=True, exist_ok=True)
    return task_dir


def cleanup_task_temp_dir(save_dir: Path | str, task_id: str) -> None:
    """Remove per-task `_b1no_tmp/<task_id>` and prune `_b1no_tmp` when empty."""
    if not save_dir:
        return
    base = Path(save_dir)
    tmp_root = base / "_b1no_tmp"
    safe_id = "".join(c for c in str(task_id or "tmp") if c.isalnum() or c in ("-", "_")) or "tmp"
    task_dir = tmp_root / safe_id
    try:
        if task_dir.exists():
            shutil.rmtree(task_dir, ignore_errors=True)
        if tmp_root.exists() and tmp_root.is_dir() and not any(tmp_root.iterdir()):
            tmp_root.rmdir()
    except Exception:
        pass


def build_temp_env(temp_dir: Optional[Path | str]) -> Optional[dict[str, str]]:
    """Return environment dict pointing TMP/TEMP/TMPDIR to *temp_dir* for child processes."""
    if not temp_dir:
        return None
    env = os.environ.copy()
    t = str(temp_dir)
    env["TMP"] = t
    env["TEMP"] = t
    env["TMPDIR"] = t
    return env


def get_free_disk_gb(target_path: Path | str) -> Optional[float]:
    """Return free disk space in GiB for the drive containing *target_path*."""
    try:
        probe = Path(target_path).expanduser().resolve(strict=False)
    except Exception:
        probe = Path(target_path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if not probe.exists():
        return None
    try:
        usage = shutil.disk_usage(probe)
        return usage.free / (1024 ** 3)
    except Exception:
        return None


def check_low_disk_space(target_dir: Path | str, min_gb: float = 5.0) -> list[str]:
    """Check target drive and C: drive (Windows) for < *min_gb* free space and return warning messages."""
    warnings: list[str] = []
    seen_drives: set[str] = set()

    candidates: list[tuple[str, Path]] = []
    tgt = Path(target_dir) if target_dir else (Path.home() / "Downloads")
    tgt_drive = (tgt.drive or str(tgt)).upper()
    candidates.append((tgt_drive or "Зорилтот", tgt))

    if sys.platform == "win32" and Path("C:/").exists():
        candidates.append(("C:", Path("C:/")))

    for label, path_obj in candidates:
        drive_key = (path_obj.drive or path_obj.anchor or str(path_obj)).rstrip("\\/").upper()
        if drive_key in seen_drives:
            continue
        seen_drives.add(drive_key)
        free_gb = get_free_disk_gb(path_obj)
        if free_gb is not None and free_gb < min_gb:
            disp = drive_key or label
            warnings.append(
                f"{disp} диск дээр ердөө {free_gb:.1f} GB сул зай үлдсэн байна ({min_gb:.0f} GB-аас бага)!"
            )
    return warnings
