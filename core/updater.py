import importlib
import json
import logging
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

from PySide6.QtCore import QMetaObject, QThread, Qt, Signal
from PySide6.QtWidgets import QApplication

from core.paths import (
    apply_ytdlp_override_path,
    get_app_data_dir,
    get_project_root,
    get_ytdlp_override_dir,
    is_compiled_app,
)

APP_VERSION = "1.4.1"
VERSIONS_URL = "https://raw.githubusercontent.com/chb1no/B1no-Media-Downloader-PRO/main/versions.json"
YTDLP_RELEASES_API = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"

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


def _resolve_ca_bundle_candidates() -> list[Path]:
    """Return existing CA bundle paths prioritizing certifi, env vars, and compiled dir."""
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(raw_path: Optional[str | Path]):
        if not raw_path:
            return
        try:
            p = Path(raw_path)
            key = str(p).lower()
            if key not in seen and p.is_file():
                seen.add(key)
                candidates.append(p)
        except Exception:
            pass

    try:
        import certifi
        _add(certifi.where())
    except Exception:
        pass

    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        _add(os.environ.get(env_key))

    try:
        exe_dir = Path(sys.executable).resolve().parent
        _add(exe_dir / "certifi" / "cacert.pem")
    except Exception:
        pass

    try:
        _add(get_project_root() / "certifi" / "cacert.pem")
    except Exception:
        pass

    return candidates


def _load_windows_store_certs(ctx: ssl.SSLContext) -> int:
    """Load trusted x509 certificates from Windows ROOT/CA stores into ctx as PEM."""
    if sys.platform != "win32" or not hasattr(ssl, "enum_certificates"):
        return 0

    server_auth_oid = "1.3.6.1.5.5.7.3.1"
    pems: list[str] = []
    seen_der: set[bytes] = set()

    for store_name in ("ROOT", "CA"):
        try:
            entries = ssl.enum_certificates(store_name)
        except Exception:
            continue
        for cert_bytes, encoding, trust in entries:
            if encoding != "x509_asn" or not cert_bytes or cert_bytes in seen_der:
                continue
            if store_name == "ROOT":
                if trust is not True and (not isinstance(trust, (set, frozenset, tuple, list)) or server_auth_oid not in trust):
                    continue
            elif trust is False:
                continue
            try:
                pems.append(ssl.DER_cert_to_PEM_cert(cert_bytes))
                seen_der.add(cert_bytes)
            except Exception:
                continue

    if not pems:
        return 0

    try:
        ctx.load_verify_locations(cadata="\n".join(pems))
        return len(pems)
    except Exception:
        loaded = 0
        for pem in pems:
            try:
                ctx.load_verify_locations(cadata=pem)
                loaded += 1
            except Exception:
                continue
        return loaded


def build_ssl_context() -> ssl.SSLContext:
    """Create a hardened SSLContext using certifi first, plus env CA bundles and Windows CA stores."""
    ca_candidates = _resolve_ca_bundle_candidates()
    primary_ca = ca_candidates[0] if ca_candidates else None

    if primary_ca is not None:
        ctx = ssl.create_default_context(cafile=str(primary_ca))
        for extra_ca in ca_candidates[1:]:
            try:
                ctx.load_verify_locations(cafile=str(extra_ca))
            except Exception:
                pass
    else:
        ctx = ssl.create_default_context()

    win_count = _load_windows_store_certs(ctx)
    logger.debug(
        "Updater SSL context built: primary_ca=%s extra_ca=%d win_certs=%d",
        str(primary_ca) if primary_ca else None,
        max(0, len(ca_candidates) - 1),
        win_count,
    )
    return ctx


def launch_installer_and_quit(
    installer_path: str,
    on_before_exit: Optional[Callable[[], None]] = None,
) -> None:
    """Start the downloaded Setup.exe via os.startfile and quit the application cleanly."""
    path_str = str(Path(installer_path))
    logger.info("Launching update installer: %s", path_str)
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(path_str)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path_str], close_fds=True)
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
            with urllib.request.urlopen(req, timeout=self.timeout, context=build_ssl_context()) as resp:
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
            name = parsed_name or "b1no_Media_Setup.exe"
        safe_name = re.sub(r'[\\/:*?"<>|]', "", name).strip() or "b1no_Media_Setup.exe"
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
            with urllib.request.urlopen(req, timeout=20, context=build_ssl_context()) as resp:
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


def get_ytdlp_version() -> str:
    """Return currently active yt_dlp.__version__ cleanly."""
    try:
        import yt_dlp.version
        return str(yt_dlp.version.__version__)
    except Exception:
        return "Unknown"


def _reload_ytdlp_packages() -> str:
    """Clear cached yt_dlp modules so freshly updated package overrides take effect."""
    for mod_name in list(sys.modules):
        if mod_name == "yt_dlp" or mod_name.startswith("yt_dlp."):
            sys.modules.pop(mod_name, None)
    apply_ytdlp_override_path()
    importlib.invalidate_caches()
    return get_ytdlp_version()


def _install_ytdlp_from_archive(archive_path: Path, override_dir: Path) -> Path:
    """Extract yt_dlp/ package from a GitHub wheel or standalone zip into override_dir."""
    staging = override_dir.parent / "yt_dlp_override_tmp"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            members = [m for m in zf.namelist() if m.startswith("yt_dlp/") and not m.endswith("/")]
            if not members:
                raise RuntimeError("Татагдсан багц дотор yt_dlp/ модуль олдсонгүй.")
            for m in members:
                zf.extract(m, staging)

        extracted_pkg = staging / "yt_dlp"
        if not (extracted_pkg / "__init__.py").exists():
            raise RuntimeError("yt_dlp/__init__.py задлахад алдаа гарлаа.")

        override_dir.mkdir(parents=True, exist_ok=True)
        target_pkg = override_dir / "yt_dlp"
        backup_pkg = override_dir / "yt_dlp_old"
        if backup_pkg.exists():
            shutil.rmtree(backup_pkg, ignore_errors=True)
        if target_pkg.exists():
            os.replace(target_pkg, backup_pkg)
        shutil.move(str(extracted_pkg), str(target_pkg))
        shutil.rmtree(backup_pkg, ignore_errors=True)
        return target_pkg
    finally:
        shutil.rmtree(staging, ignore_errors=True)


class YtDlpUpdaterThread(QThread):
    """Updates yt-dlp via yt_dlp_override (compiled builds) or pip -U (source runs)."""

    progress_message = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        releases_api_url: str = YTDLP_RELEASES_API,
        force_mode: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.releases_api_url = releases_api_url
        self.force_mode = force_mode

    def _use_override_mode(self) -> bool:
        if self.force_mode == "override":
            return True
        if self.force_mode == "pip":
            return False
        return is_compiled_app() or (get_project_root() / "yt_dlp").exists()

    def _fetch_latest_release(self) -> tuple[str, str]:
        req = urllib.request.Request(
            _with_cache_bust(self.releases_api_url),
            headers={
                "User-Agent": f"b1no-Media/{APP_VERSION}",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(req, timeout=10, context=build_ssl_context()) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        tag = str(data.get("tag_name") or "").strip().lstrip("vV")
        assets = data.get("assets") or []
        wheel_url = ""
        zip_url = ""
        for a in assets:
            name = str(a.get("name") or "").lower()
            dl = str(a.get("browser_download_url") or "")
            if not dl:
                continue
            if name.endswith("-py3-none-any.whl"):
                wheel_url = dl
            elif name == "yt-dlp" or name.endswith("yt-dlp.zip"):
                zip_url = dl
        return tag, (wheel_url or zip_url)

    def run(self):
        temp_archive: Optional[Path] = None
        try:
            current_ver = get_ytdlp_version()
            self.progress_message.emit(f"yt-dlp сүүлийн хувилбарыг шалгаж байна (одоо: {current_ver})...")

            latest_tag = ""
            asset_url = ""
            try:
                latest_tag, asset_url = self._fetch_latest_release()
            except Exception as exc:
                if self._use_override_mode():
                    raise RuntimeError(f"GitHub releases холбогдож чадсангүй: {exc}") from exc
                logger.debug("GitHub releases check failed in source mode, continuing with pip: %s", exc)

            if latest_tag and current_ver and latest_tag == current_ver:
                self.finished_ok.emit(f"yt-dlp аль хэдийн хамгийн сүүлийн хувилбар байна ({current_ver})")
                return

            if self._use_override_mode():
                if not asset_url:
                    raise RuntimeError("GitHub releases дээрээс yt-dlp .whl/.zip багц олдсонгүй.")
                self.progress_message.emit(f"yt-dlp {latest_tag or ''} багцыг татаж байна...")
                app_dir = get_app_data_dir()
                temp_archive = app_dir / "yt_dlp_update_pkg.zip"
                req = urllib.request.Request(
                    asset_url,
                    headers={"User-Agent": f"b1no-Media/{APP_VERSION}"},
                )
                with urllib.request.urlopen(req, timeout=30, context=build_ssl_context()) as resp, open(temp_archive, "wb") as fp:
                    shutil.copyfileobj(resp, fp)

                self.progress_message.emit("Шинэ хөдөлгүүрийг задалж суулгаж байна...")
                override_dir = get_ytdlp_override_dir()
                _install_ytdlp_from_archive(temp_archive, override_dir)
                new_ver = _reload_ytdlp_packages()
                logger.info("Updated yt-dlp in override dir %s -> version %s", override_dir, new_ver)
                self.finished_ok.emit(f"yt-dlp амжилттай шинэчлэгдлээ: v{new_ver}")
            else:
                self.progress_message.emit("pip ашиглан yt-dlp шинэчилж байна...")
                flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                proc = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    creationflags=flags,
                )
                if proc.returncode != 0:
                    tail = " | ".join((proc.stdout or "").splitlines()[-4:])
                    raise RuntimeError(tail or f"pip exit code {proc.returncode}")
                new_ver = _reload_ytdlp_packages()
                logger.info("Updated yt-dlp via pip -> version %s", new_ver)
                self.finished_ok.emit(f"yt-dlp амжилттай шинэчлэгдлээ: v{new_ver}")
        except Exception as exc:
            logger.warning("yt-dlp update failed: %s", exc)
            self.failed.emit(str(exc))
        finally:
            if temp_archive is not None and temp_archive.exists():
                try:
                    temp_archive.unlink()
                except Exception:
                    pass
