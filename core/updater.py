import json
import logging
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from PySide6.QtCore import QMetaObject, QThread, Qt, Signal
from PySide6.QtWidgets import QApplication

APP_VERSION = "1.1.1"
VERSIONS_URL = "https://raw.githubusercontent.com/chb1no/B1no-Media-Downloader-PRO/main/versions.json"

logger = logging.getLogger("B1noApp")


def parse_version(version_str: str) -> tuple[int, ...]:
    """Parse a semantic version string (e.g. 'v1.2.0') into an integer tuple."""
    raw = str(version_str or "").strip().lstrip("vV")
    if not raw:
        return (0,)
    parts: list[int] = []
    for segment in raw.split("."):
        match = re.match(r"(\d+)", segment.strip())
        parts.append(int(match.group(1)) if match else 0)
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    """Return True when latest semantic version is strictly greater than current."""
    l_parts = list(parse_version(latest))
    c_parts = list(parse_version(current))
    width = max(len(l_parts), len(c_parts))
    l_parts.extend([0] * (width - len(l_parts)))
    c_parts.extend([0] * (width - len(c_parts)))
    return tuple(l_parts) > tuple(c_parts)


def _with_cache_bust(url: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}t={int(time.time() * 1000)}"


def launch_installer_and_quit(
    installer_path: str,
    on_before_exit: Optional[Callable[[], None]] = None,
) -> None:
    """Start the downloaded Setup.exe via os.startfile and quit the application cleanly."""
    path_str = str(Path(installer_path))
    logger.info("Launching update installer: %s", path_str)
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(path_str)
    else:
        subprocess.Popen([path_str], close_fds=True)

    if on_before_exit is not None:
        try:
            on_before_exit()
        except Exception:
            logger.exception("Error during pre-exit cleanup before launching updater")

    app = QApplication.instance()
    if app is not None:
        QMetaObject.invokeMethod(app, "quit", Qt.QueuedConnection)


class UpdateCheckerThread(QThread):
    """Checks remote versions.json against APP_VERSION without blocking UI."""

    update_available = Signal(dict)
    up_to_date = Signal(str)
    check_failed = Signal(str)

    def __init__(
        self,
        manual: bool = False,
        url: Optional[str] = None,
        current_version: str = APP_VERSION,
        timeout: int = 6,
        parent=None,
    ):
        super().__init__(parent)
        self.manual = manual
        self.url = url or VERSIONS_URL
        self.current_version = current_version
        self.timeout = timeout

    def run(self):
        try:
            req_url = _with_cache_bust(self.url)
            req = urllib.request.Request(
                req_url,
                headers={
                    "User-Agent": f"B1no-Media-Downloader-PRO/{self.current_version}",
                    "Cache-Control": "no-cache",
                    "Pragma": "no-cache",
                },
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")

            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("Invalid versions.json format")

            latest_version = str(data.get("latest_version") or "").strip()
            if latest_version and is_newer_version(latest_version, self.current_version):
                info = {
                    "current_version": self.current_version,
                    "latest_version": latest_version,
                    "release_date": str(data.get("release_date") or "").strip(),
                    "download_url": str(data.get("download_url") or "").strip(),
                    "release_notes": str(data.get("release_notes") or "").strip(),
                }
                logger.info(
                    "Update available: current=%s latest=%s",
                    self.current_version,
                    latest_version,
                )
                self.update_available.emit(info)
            else:
                logger.debug("App is up to date (current=%s, remote=%s)", self.current_version, latest_version)
                if self.manual:
                    self.up_to_date.emit(self.current_version)
        except Exception as exc:
            logger.debug("Update check skipped/failed (manual=%s): %s", self.manual, exc)
            if self.manual:
                self.check_failed.emit(str(exc))


class UpdateDownloaderThread(QThread):
    """Downloads the Setup.exe into user's Downloads folder with progress reporting."""

    progress = Signal(int)
    bytes_progress = Signal(int, int)
    download_finished = Signal(str)
    download_failed = Signal(str)

    def __init__(
        self,
        download_url: str,
        save_dir: Optional[Path] = None,
        filename: str = "",
        auto_launch: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.download_url = (download_url or "").strip()
        self.save_dir = Path(save_dir) if save_dir else (Path.home() / "Downloads")
        self.filename = (filename or "").strip()
        self.auto_launch = auto_launch
        self._cancelled = False

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()

    def _resolve_target_path(self) -> Path:
        name = self.filename
        if not name:
            parsed_name = Path(urlparse(self.download_url).path).name
            name = parsed_name or "B1no_Media_Downloader_PRO_Setup.exe"
        safe_name = re.sub(r'[\\/:*?"<>|]', "", name).strip() or "B1no_Media_Downloader_PRO_Setup.exe"
        return self.save_dir / safe_name

    def run(self):
        part_path: Optional[Path] = None
        try:
            if not self.download_url:
                raise ValueError("Download URL хоосон байна.")

            self.save_dir.mkdir(parents=True, exist_ok=True)
            target_path = self._resolve_target_path()
            part_path = target_path.with_suffix(target_path.suffix + ".part")

            req = urllib.request.Request(
                self.download_url,
                headers={"User-Agent": f"B1no-Media-Downloader-PRO/{APP_VERSION}"},
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                total_header = resp.headers.get("Content-Length")
                total_bytes = int(total_header) if total_header and total_header.isdigit() else 0
                downloaded = 0

                with open(part_path, "wb") as fp:
                    while True:
                        if self._cancelled or self.isInterruptionRequested():
                            raise InterruptedError("Таталт цуцлагдлаа.")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        fp.write(chunk)
                        downloaded += len(chunk)
                        self.bytes_progress.emit(downloaded, total_bytes)
                        if total_bytes > 0:
                            pct = min(100, int(downloaded * 100 / total_bytes))
                            self.progress.emit(pct)
                        else:
                            self.progress.emit(-1)

            if self._cancelled or self.isInterruptionRequested():
                raise InterruptedError("Таталт цуцлагдлаа.")

            if part_path.exists():
                os.replace(part_path, target_path)
            part_path = None

            self.progress.emit(100)
            logger.info("Update installer downloaded to %s", target_path)
            self.download_finished.emit(str(target_path))

            if self.auto_launch:
                launch_installer_and_quit(str(target_path))
        except Exception as exc:
            if part_path is not None and part_path.exists():
                try:
                    part_path.unlink()
                except Exception:
                    pass
            logger.warning("Update download failed/cancelled: %s", exc)
            self.download_failed.emit(str(exc))
