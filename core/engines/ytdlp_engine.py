import logging
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from typing import Callable, Optional
import yt_dlp
from core.engines.base_engine import BaseDownloadEngine
from core.ffmpeg_tools import (
    find_ffmpeg_exe,
    is_premiere_compatible_codecs,
    probe_media,
    transcode_to_premiere_h264,
)
from core.models import DownloadTask, DownloadStatus
from core.nexonic_profiles import NexonicProfileManager

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "b1no_debug.log"

logger = logging.getLogger("B1noEngine")
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)


class _DownloadPausedException(Exception):
    """Хэрэглэгч түр зогсоосон (Pause) үед шидэх тусгай алдаа"""
    pass


class _YtDlpLogAdapter:
    def debug(self, msg):
        if msg and not msg.startswith("[debug]"):
            logger.debug(f"[yt-dlp] {msg}")

    def warning(self, msg):
        if msg:
            logger.warning(f"[yt-dlp] {msg}")

    def error(self, msg):
        if msg:
            logger.error(f"[yt-dlp] {msg}")


def _clean_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text or "")


def _format_bytes(size: float) -> str:
    if not size or size <= 0:
        return "—"
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _format_duration(seconds: Optional[int]) -> str:
    if not seconds:
        return "—"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _find_ffmpeg_path() -> Optional[str]:
    return find_ffmpeg_exe()


def _normalize_stream_url(url: str, detected_by: str = "") -> tuple[str, dict]:
    clean_url = url.strip()
    parsed = urlparse(clean_url)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()

    extra_headers = {}
    if host:
        extra_headers["Referer"] = f"{parsed.scheme or 'https'}://{host}/"
        extra_headers["Origin"] = f"{parsed.scheme or 'https'}://{host}"

    is_dash = NexonicProfileManager.is_dash_stream(clean_url, detected_by)
    if is_dash:
        if ".mpd" not in path and "#ext=" not in clean_url.lower():
            base_part = clean_url.split("#", 1)[0]
            clean_url = f"{base_part}#ext=.mpd"
        return clean_url, extra_headers

    is_hls = NexonicProfileManager.is_hls_stream(clean_url, detected_by)
    if (is_hls or path.endswith(".txt") or "/hls/" in path) and "#ext=" not in clean_url.lower():
        base_part = clean_url.split("#", 1)[0]
        clean_url = f"{base_part}#ext=.m3u8"

    return clean_url, extra_headers


_TITLE_PIPE_SUFFIX_RE = re.compile(r"\s*\|[^|]*$")
_TITLE_DASH_SUFFIX_RE = re.compile(
    r"\s*[-–—]\s*(?:"
    r"watch(?:\s+online)?|view(?:\s+online)?|stream(?:\s+online)?|free(?:\s+online)?|"
    r"full\s+movie|download|online|hd|youtube|vimeo|"
    r"үзэх|шууд|монгол"
    r").*$",
    re.IGNORECASE,
)
_GENERIC_TITLES = {
    "master",
    "stream video",
    "index",
    "playlist",
    "b1no browser - tab",
    "untitled video",
    "untitled",
    "watch",
    "home",
    "video",
}


def sanitize_page_title(raw_title: str) -> str:
    """Clean page title by stripping site suffixes and Windows-forbidden filename chars."""
    text = (raw_title or "").strip()
    if not text:
        return ""
    lower = text.lower()
    if lower.startswith(("http://", "https://")) or lower in _GENERIC_TITLES:
        return ""

    for _ in range(4):
        updated = _TITLE_PIPE_SUFFIX_RE.sub("", text).strip()
        updated = _TITLE_DASH_SUFFIX_RE.sub("", updated).strip()
        if updated == text:
            break
        text = updated

    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text or text.lower() in _GENERIC_TITLES or text.lower().startswith(("http://", "https://")):
        return ""
    return text[:110].strip(" .")


def _build_unique_outtmpl(
    save_dir: Path,
    raw_title: str,
    format_code: str,
    page_title: str = "",
    output_filename: str = "",
) -> tuple[str, Optional[str]]:
    explicit_stem = Path(output_filename).stem if output_filename else ""
    preferred_name = sanitize_page_title(explicit_stem) or sanitize_page_title(page_title)
    if preferred_name:
        base_name = preferred_name[:110]
        existing = any(
            (save_dir / f"{base_name}{ext}").exists()
            for ext in (".mp4", ".mp3", ".mkv", ".webm", ".m4a")
        )
        if existing:
            stamp = datetime.now().strftime("%H%M%S")
            base_name = f"{base_name}_{stamp}"
        return str(save_dir / f"{base_name}.%(ext)s"), base_name

    clean_title = re.sub(r'[\\/*?:"<>|]', "", (raw_title or "").strip()).strip()
    is_generic = (
        not clean_title
        or clean_title.lower() in _GENERIC_TITLES
        or clean_title.startswith("http")
    )

    if is_generic:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base_name = f"Movie_{stamp}"
        return str(save_dir / f"{base_name} [{format_code}].%(ext)s"), base_name

    base_name = clean_title[:110]
    existing = any(
        (save_dir / f"{base_name} [{format_code}]{ext}").exists()
        for ext in (".mp4", ".mp3", ".mkv", ".webm", ".m4a")
    )
    if existing:
        stamp = datetime.now().strftime("%H%M%S")
        base_name = f"{base_name}_{stamp}"

    return str(save_dir / f"{base_name} [{format_code}].%(ext)s"), base_name


class YtDlpEngine(BaseDownloadEngine):
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    CLIENT_STRATEGIES = [
        None,
        {"youtube": {"player_client": ["tv", "web_safari", "mweb"]}},
        {"youtube": {"player_client": ["android", "web"]}},
    ]

    def __init__(self, browser_for_cookies: Optional[str] = None):
        self.browser_for_cookies = browser_for_cookies
        self.rate_limit_bytes: Optional[int] = None
        self.ffmpeg_path = _find_ffmpeg_path()
        self.has_ffmpeg = self.ffmpeg_path is not None

    def _base_opts(
        self,
        strategy_idx: int = 0,
        use_cookies: bool = False,
        extra_headers: Optional[dict] = None,
        url: str = "",
        referer: str = "",
        cookies: str = "",
        detected_by: str = "",
        origin: str = "",
        user_agent: str = "",
    ) -> dict:
        headers = {
            "User-Agent": self.USER_AGENT,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if extra_headers:
            headers.update(extra_headers)

        opts = {
            "quiet": False,
            "no_warnings": False,
            "noplaylist": True,
            "logger": _YtDlpLogAdapter(),
            "remote_components": ["ejs:github"],
            "nocheckcertificate": True,
            "geo_bypass": True,
            "socket_timeout": 20,
            "retries": 10,
            "fragment_retries": 10,
            "concurrent_fragment_downloads": 1,
            "http_headers": headers,
        }
        if url:
            NexonicProfileManager.apply_to_opts(
                opts,
                url=url,
                referer=referer,
                cookies=cookies,
                detected_by=detected_by,
                origin=origin,
                user_agent=user_agent,
            )
        if self.ffmpeg_path:
            opts["ffmpeg_location"] = str(Path(self.ffmpeg_path).parent)
        if self.rate_limit_bytes:
            opts["ratelimit"] = self.rate_limit_bytes
        strategy = self.CLIENT_STRATEGIES[strategy_idx % len(self.CLIENT_STRATEGIES)]
        if strategy:
            opts["extractor_args"] = strategy
        if use_cookies and self.browser_for_cookies:
            opts["cookiesfrombrowser"] = (self.browser_for_cookies,)
        return opts

    def _build_format_string(self, format_code: str, premiere_h264: bool = False) -> str:
        if not self.has_ffmpeg:
            if format_code in ("MP3", "MP3 HQ"):
                return "ba[ext=m4a]/ba/b"
            return "b[ext=mp4]/b"

        mapping = {
            "BEST": "bv*+ba/b",
            "2160p": "bv*[height<=2160]+ba/b[height<=2160]/bv*+ba/b",
            "1440p": "bv*[height<=1440]+ba/b[height<=1440]/bv*+ba/b",
            "1080p": "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
            "720p": "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
            "480p": "bv*[height<=480]+ba/b[height<=480]/bv*+ba/b",
            "360p": "bv*[height<=360]+ba/b[height<=360]/bv*+ba/b",
            "MP3": "ba[ext=m4a]/ba/b",
            "MP3 HQ": "ba[ext=m4a]/ba/b",
        }
        return mapping.get(format_code, "bv*+ba/b")

    @staticmethod
    def _extract_available_heights(formats: list, fallback_height: Optional[int] = None) -> list[int]:
        standard = (2160, 1440, 1080, 720, 480, 360)
        detected: set[int] = set()
        for f in formats or []:
            if f.get("vcodec") == "none":
                continue
            h = f.get("height")
            w = f.get("width")
            if not h and not w:
                continue
            dims = [d for d in (h, w) if isinstance(d, (int, float)) and d > 0]
            if h in standard:
                detected.add(int(h))
            elif dims and min(dims) in standard:
                detected.add(int(min(dims)))
            elif w and h:
                for tier, req_w in ((2160, 3800), (1440, 2500), (1080, 1900), (720, 1260), (480, 840), (360, 620)):
                    if h >= tier or w >= req_w:
                        detected.add(tier)
                        break
        if not detected and fallback_height:
            for tier in standard:
                if fallback_height >= tier:
                    detected.add(tier)
        return sorted(detected, reverse=True)

    def analyze(self, url: str) -> dict:
        target_url, extra_headers = _normalize_stream_url(url)
        logger.info(f"=== ANALYZE START: {target_url} ===")
        last_error = ""
        attempts = [(0, False), (1, False), (0, True)]
        for idx, use_cookie in attempts:
            if use_cookie and not self.browser_for_cookies:
                continue
            opts = self._base_opts(
                strategy_idx=idx,
                use_cookies=use_cookie,
                extra_headers=extra_headers,
                url=target_url,
            )
            opts["skip_download"] = True
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(target_url, download=False)
                    if not info:
                        continue
                    if "entries" in info and info["entries"]:
                        info = info["entries"][0]

                    formats = info.get("formats") or []
                    heights = [f.get("height") for f in formats if f.get("height")]
                    max_height = max(heights) if heights else info.get("height")
                    fps_list = [f.get("fps") for f in formats if f.get("fps")]
                    max_fps = max(fps_list) if fps_list else info.get("fps")
                    available_heights = self._extract_available_heights(formats, info.get("height"))

                    title = info.get("title") or "Untitled Video"
                    return {
                        "ok": True,
                        "title": title,
                        "platform": (info.get("extractor_key") or "Web").upper(),
                        "duration": _format_duration(info.get("duration")),
                        "resolution": f"{max_height}p (Max)" if max_height else "Auto",
                        "available_heights": available_heights,
                        "fps": f"{int(max_fps)} FPS" if max_fps else "—",
                        "thumbnail": info.get("thumbnail") or "",
                        "filesize": _format_bytes(
                            info.get("filesize") or info.get("filesize_approx") or 0
                        ),
                    }
            except Exception as e:
                last_error = _clean_ansi(str(e))
                continue

        return {"ok": False, "error": last_error or "URL шинжлэхэд алдаа гарлаа."}

    def _build_download_opts(
        self,
        task: DownloadTask,
        target_url: str,
        outtmpl_str: str,
        hook: Callable[[dict], None],
        strategy_idx: int,
        use_cookie: bool,
        extra_headers: Optional[dict],
    ) -> dict:
        detected_by = getattr(task, "detected_by", "") or ""
        referer = getattr(task, "referer", "") or ""
        origin = getattr(task, "origin", "") or ""
        user_agent = getattr(task, "user_agent", "") or ""
        cookies = getattr(task, "cookies", "") or ""
        is_dash = NexonicProfileManager.is_dash_stream(target_url, detected_by)
        is_hls = NexonicProfileManager.is_hls_stream(target_url, detected_by)

        opts = self._base_opts(
            strategy_idx=strategy_idx,
            use_cookies=use_cookie,
            extra_headers=extra_headers,
            url=target_url,
            referer=referer,
            cookies=cookies,
            detected_by=detected_by,
            origin=origin,
            user_agent=user_agent,
        )
        opts["format"] = self._build_format_string(
            task.format_code,
            premiere_h264=bool(getattr(task, "premiere_h264", False)),
        )
        opts["outtmpl"] = outtmpl_str
        opts["progress_hooks"] = [hook]
        opts["continuedl"] = True

        if task.format_code in ("MP3", "MP3 HQ"):
            if self.has_ffmpeg:
                bitrate = "320" if task.format_code == "MP3 HQ" else "192"
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": bitrate,
                    }
                ]
        else:
            opts["merge_output_format"] = "mp4"
            if is_hls:
                # Ensure .txt and extensionless HLS manifests write as .mp4 rather than .txt
                if outtmpl_str.endswith(".%(ext)s"):
                    opts["outtmpl"] = outtmpl_str[:-7] + ".mp4"
                if self.has_ffmpeg:
                    opts.setdefault("postprocessors", []).append(
                        {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}
                    )
            elif is_dash and self.has_ffmpeg:
                opts.setdefault("postprocessors", []).append(
                    {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}
                )
        return opts

    def download(
        self,
        task: DownloadTask,
        progress_cb: Callable[[DownloadTask], None],
        get_control_state: Callable[[], str],
    ) -> DownloadTask:
        detected_by = getattr(task, "detected_by", "") or ""
        target_url, extra_headers = _normalize_stream_url(task.url, detected_by=detected_by)
        logger.info(f"=== DOWNLOAD START [{task.task_id}] format={task.format_code} url={target_url} ===")
        save_dir = Path(task.save_dir or (Path.home() / "Downloads"))
        save_dir.mkdir(parents=True, exist_ok=True)

        page_title = getattr(task, "page_title", "") or ""
        output_filename = getattr(task, "output_filename", "") or ""
        outtmpl_str, resolved_base_name = _build_unique_outtmpl(
            save_dir,
            task.title,
            task.format_code,
            page_title=page_title,
            output_filename=output_filename,
        )
        has_explicit_filename = bool(sanitize_page_title(Path(output_filename).stem if output_filename else "") or sanitize_page_title(page_title))
        if resolved_base_name:
            task.title = resolved_base_name
            if has_explicit_filename:
                ext_suffix = ".mp3" if (self.has_ffmpeg and task.format_code in ("MP3", "MP3 HQ")) else ".mp4"
                task.output_filename = f"{resolved_base_name}{ext_suffix}"

        last_emit_time = [0.0]

        def hook(d: dict):
            ctrl = get_control_state()
            if ctrl == "CANCEL":
                raise yt_dlp.utils.DownloadCancelled("User cancelled")
            if ctrl == "PAUSE":
                raise _DownloadPausedException("User paused")

            status = d.get("status")
            if status == "downloading":
                now = time.monotonic()
                if (now - last_emit_time[0]) < 0.20:
                    return
                last_emit_time[0] = now

                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                speed = d.get("speed") or 0.0
                eta = d.get("eta")

                task.status = DownloadStatus.DOWNLOADING
                task.total_bytes = int(total)
                task.downloaded_bytes = int(downloaded)
                task.speed_bps = float(speed)
                task.speed_text = f"{_format_bytes(speed)}/s" if speed else "—"
                task.eta_text = _format_duration(eta) if eta is not None else "—"
                if total > 0:
                    task.progress = round((downloaded / total) * 100, 1)
                if d.get("filename"):
                    task.file_path = d["filename"]
                    stem = Path(d["filename"]).stem
                    if stem and not stem.lower().startswith("master"):
                        task.title = stem
                progress_cb(task)

            elif status == "finished":
                last_emit_time[0] = 0.0
                task.progress = 99.0
                task.speed_text = "Merging..."
                task.eta_text = "00:00"
                if d.get("filename"):
                    task.file_path = d["filename"]
                progress_cb(task)

        attempts = [(0, False), (1, False), (2, False), (0, True)]

        last_error = ""
        for idx, use_cookie in attempts:
            if use_cookie and not self.browser_for_cookies:
                continue

            opts = self._build_download_opts(
                task=task,
                target_url=target_url,
                outtmpl_str=outtmpl_str,
                hook=hook,
                strategy_idx=idx,
                use_cookie=use_cookie,
                extra_headers=extra_headers,
            )

            try:
                task.status = DownloadStatus.DOWNLOADING
                progress_cb(task)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(target_url, download=True)
                    if info:
                        if not has_explicit_filename:
                            extracted = (info.get("title") or "").strip()
                            if extracted and extracted.lower() not in ("master", "index", "playlist"):
                                task.title = extracted
                        final_path = ydl.prepare_filename(info)
                        if self.has_ffmpeg and task.format_code in ("MP3", "MP3 HQ"):
                            final_path = str(Path(final_path).with_suffix(".mp3"))
                        elif Path(final_path).with_suffix(".mp4").exists():
                            final_path = str(Path(final_path).with_suffix(".mp4"))
                        elif not Path(final_path).exists():
                            for cand_ext in (".mkv", ".webm", ".mov"):
                                cand = Path(final_path).with_suffix(cand_ext)
                                if cand.exists():
                                    final_path = str(cand)
                                    break
                        if task.format_code not in ("MP3", "MP3 HQ") and not Path(final_path).exists() and opts.get("outtmpl", "").endswith(".mp4"):
                            final_path = opts["outtmpl"]
                        task.file_path = final_path
                        if Path(final_path).stem:
                            task.title = Path(final_path).stem

                if (
                    getattr(task, "premiere_h264", False)
                    and task.format_code not in ("MP3", "MP3 HQ")
                    and task.file_path
                    and Path(task.file_path).exists()
                    and self.has_ffmpeg
                ):
                    probe = probe_media(task.file_path)
                    vcodec = probe.get("vcodec", "")
                    acodec = probe.get("acodec", "")
                    if probe.get("ok") and not is_premiere_compatible_codecs(vcodec, acodec):
                        logger.info(
                            "Task [%s] codecs (%s / %s) are not Premiere H.264/AAC; transcoding...",
                            task.task_id,
                            vcodec,
                            acodec,
                        )
                        task.speed_text = f"H.264 хөрвүүлж байна ({vcodec})..."
                        task.eta_text = "—"
                        task.progress = 99.0
                        progress_cb(task)

                        def _on_transcode_pct(pct: int):
                            task.speed_text = f"H.264 хөрвүүлж байна ({pct}%)"
                            progress_cb(task)

                        try:
                            converted = transcode_to_premiere_h264(
                                Path(task.file_path),
                                progress_cb=_on_transcode_pct,
                                should_abort=get_control_state,
                            )
                            task.file_path = str(converted)
                            task.title = converted.stem
                        except InterruptedError as sig:
                            if str(sig) == "PAUSE":
                                raise _DownloadPausedException("User paused during transcode")
                            raise yt_dlp.utils.DownloadCancelled("User cancelled during transcode")

                task.status = DownloadStatus.COMPLETED
                task.progress = 100.0
                task.speed_bps = 0.0
                task.speed_text = "Completed"
                task.eta_text = "00:00"
                task.error_message = ""
                progress_cb(task)
                return task

            except _DownloadPausedException:
                logger.info(f"Task [{task.task_id}] PAUSED at {task.progress}%")
                task.status = DownloadStatus.PAUSED
                task.speed_bps = 0.0
                task.speed_text = "Paused"
                task.eta_text = "—"
                progress_cb(task)
                return task

            except yt_dlp.utils.DownloadCancelled:
                logger.info(f"Task [{task.task_id}] CANCELLED")
                task.status = DownloadStatus.CANCELLED
                task.speed_bps = 0.0
                task.speed_text = "Cancelled"
                task.eta_text = "—"
                progress_cb(task)
                return task

            except Exception as e:
                last_error = _clean_ansi(str(e))
                logger.error(f"Task [{task.task_id}] strategy #{idx} error: {last_error}")
                continue

        task.status = DownloadStatus.FAILED
        task.speed_bps = 0.0
        task.speed_text = "Failed"
        task.eta_text = "—"
        task.error_message = last_error or "Таталт амжилтгүй боллоо."
        progress_cb(task)
        return task

    def extract_playlist(self, url: str) -> dict:
        logger.info(f"=== PLAYLIST EXTRACT START: {url} ===")
        opts = self._base_opts(strategy_idx=0, use_cookies=bool(self.browser_for_cookies))
        opts["extract_flat"] = "in_playlist"
        opts["noplaylist"] = False
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if not info:
                    return {"ok": False, "error": "Playlist мэдээлэл олдсонгүй."}
                entries = info.get("entries") or []
                videos = []
                for idx, e in enumerate(entries, 1):
                    if not e:
                        continue
                    vid_url = e.get("url") or e.get("webpage_url") or ""
                    vid_id = e.get("id") or ""
                    if vid_id and not vid_url.startswith("http"):
                        vid_url = f"https://www.youtube.com/watch?v={vid_id}"
                    if not vid_url:
                        continue
                    videos.append({
                        "index": idx,
                        "id": vid_id,
                        "title": e.get("title") or f"Video #{idx}",
                        "duration": _format_duration(e.get("duration")),
                        "url": vid_url,
                    })
                return {
                    "ok": True,
                    "playlist_title": info.get("title") or "YouTube Playlist",
                    "videos": videos,
                }
        except Exception as e:
            err = _clean_ansi(str(e))
            logger.error(f"Playlist extract error: {err}")
            return {"ok": False, "error": err}