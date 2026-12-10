import copy
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from typing import Callable, Optional
import yt_dlp
from core.container_range import (
    RangeHttpAuthError,
    download_segment_to_file,
    probe_remote_segment,
)
from core.engines.base_engine import BaseDownloadEngine
from core.ffmpeg_tools import (
    _no_window_flags,
    find_ffmpeg_exe,
    is_premiere_compatible_codecs,
    parse_progress_line,
    parse_timecode,
    probe_media,
    transcode_to_premiere_h264,
)
from core.models import DownloadTask, DownloadStatus
from core.nexonic_profiles import NexonicProfileManager
from core.paths import build_temp_env, cleanup_task_temp_dir, get_task_temp_dir

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "b1no_debug.log"

logger = logging.getLogger("B1noEngine")
logger.setLevel(logging.DEBUG)
if not logger.handlers and not logging.getLogger().handlers:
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
        if not msg or msg.startswith("[debug]"):
            return
        cleaned = _clean_ansi(str(msg))
        if "[download]" in cleaned and "%" in cleaned and "Destination:" not in cleaned:
            return
        logger.debug(f"[yt-dlp] {cleaned}")

    def warning(self, msg):
        if msg:
            logger.warning(f"[yt-dlp] {_clean_ansi(str(msg))}")

    def error(self, msg):
        if msg:
            logger.error(f"[yt-dlp] {_clean_ansi(str(msg))}")


def _clean_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text or "")


def _clean_stream_stem(raw_name: str) -> str:
    """Strip yt-dlp intermediate fragment/stream suffixes (.part, .f401, .f140)."""
    s = Path(raw_name).name
    while True:
        prev = s
        s = re.sub(r"\.(?:part|ytdl)$", "", s, flags=re.IGNORECASE)
        if s == prev:
            break
    stem = Path(s).stem
    stem = re.sub(r"\.f\d+$", "", stem, flags=re.IGNORECASE).strip()
    return stem


def _is_temp_stream_artifact(path_str: str) -> bool:
    low = (path_str or "").lower()
    if "_b1no_tmp" in low or low.endswith((".part", ".ytdl")):
        return True
    stem = Path(low).stem
    return bool(re.search(r"\.f\d+$", stem))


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


def normalize_input_url(raw_url: str) -> str:
    """Ensure scheme and rewrite telegram.me / t.me/s/ links for yt-dlp extractors."""
    s = (raw_url or "").strip()
    if not s:
        return ""
    if not s.startswith(("http://", "https://")) and "." in s.split("/", 1)[0]:
        s = "https://" + s
    try:
        p = urlparse(s)
        host = (p.netloc or "").lower()
        if host in ("telegram.me", "www.telegram.me", "www.t.me", "t.me"):
            path = p.path or ""
            if path.startswith("/s/"):
                path = "/" + path[3:]
            query = f"?{p.query}" if p.query else ""
            frag = f"#{p.fragment}" if p.fragment else ""
            return f"https://t.me{path}{query}{frag}"
    except Exception:
        pass
    return s


_SUPPORTED_MEDIA_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "vimeo.com",
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "x.com",
    "twitter.com",
    "twitch.tv",
    "dailymotion.com",
    "dai.ly",
    "reddit.com",
    "redd.it",
    "bilibili.com",
    "b23.tv",
    "kick.com",
    "soundcloud.com",
    "rumble.com",
    "rutube.ru",
    "vk.com",
    "vkvideo.ru",
    "ok.ru",
    "streamable.com",
    "threads.net",
    "loom.com",
)
_MEDIA_EXT_RE = re.compile(r"\.(?:m3u8|mpd|mp4|webm|mkv|mov|m4a|mp3)(?:\?|#|$)", re.IGNORECASE)


def is_supported_media_url(raw_text: str) -> Optional[str]:
    """Return normalized URL if *raw_text* is a single YouTube or supported media link, else None."""
    txt = (raw_text or "").strip()
    if not txt or len(txt) > 1024:
        return None
    non_empty_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    if len(non_empty_lines) != 1:
        return None
    candidate = non_empty_lines[0]
    if any(ch.isspace() for ch in candidate):
        return None

    low = candidate.lower()
    if not (low.startswith(("http://", "https://")) or any(low.startswith(d) or f".{d}" in low.split("/", 1)[0] for d in _SUPPORTED_MEDIA_DOMAINS)):
        return None

    normalized = normalize_input_url(candidate)
    try:
        parsed = urlparse(normalized)
    except Exception:
        return None
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.netloc or "").split("@")[-1].split(":")[0].lower()
    if not host or "." not in host:
        return None
    path_and_q = f"{parsed.path or ''}?{parsed.query or ''}"
    is_domain_match = any(host == d or host.endswith(f".{d}") for d in _SUPPORTED_MEDIA_DOMAINS)
    if not (is_domain_match or _MEDIA_EXT_RE.search(path_and_q)):
        return None
    return normalized


def _parse_download_range(time_range: str) -> Optional[tuple[float, float]]:
    """Parse 'HH:MM:SS-HH:MM:SS' or 'HH:MM:SS-inf' into (start_sec, end_sec)."""
    raw = (time_range or "").strip()
    if not raw or "-" not in raw:
        return None
    left, right = raw.split("-", 1)
    start_sec = parse_timecode(left) if left.strip() else 0.0
    if start_sec is None:
        return None
    r_txt = right.strip().lower()
    if not r_txt or r_txt == "inf":
        end_sec = float("inf")
    else:
        parsed_end = parse_timecode(r_txt)
        if parsed_end is None:
            return None
        end_sec = parsed_end
    if end_sec <= start_sec:
        return None
    return (start_sec, end_sec)


def _normalize_stream_url(url: str, detected_by: str = "") -> tuple[str, dict]:
    clean_url = normalize_input_url(url)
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


def _sec_to_range_part(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if total >= 3600:
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}h{m:02d}m{s:02d}s"
    m, s = divmod(total, 60)
    return f"{m:02d}m{s:02d}s"


def _format_range_tag(
    start_sec: float,
    end_sec: float,
    total_duration: Optional[float] = None,
) -> str:
    start_part = _sec_to_range_part(start_sec)
    if end_sec == float("inf"):
        end_part = _sec_to_range_part(total_duration) if (total_duration and total_duration > start_sec) else "end"
    else:
        end_part = _sec_to_range_part(end_sec)
    return f"[{start_part}-{end_part}]"


def _build_unique_outtmpl(
    save_dir: Path,
    raw_title: str,
    format_code: str,
    page_title: str = "",
    output_filename: str = "",
    time_range_tag: str = "",
) -> tuple[str, Optional[str]]:
    explicit_stem = Path(output_filename).stem if output_filename else ""
    preferred_name = sanitize_page_title(explicit_stem) or sanitize_page_title(page_title)
    range_suffix = f" {time_range_tag}" if time_range_tag else ""
    if preferred_name:
        max_len = max(40, 110 - len(range_suffix))
        base_name = f"{preferred_name[:max_len]}{range_suffix}"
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
        base_name = f"Movie_{stamp}{range_suffix}"
        return str(save_dir / f"{base_name} [{format_code}].%(ext)s"), base_name

    max_len = max(40, 110 - len(range_suffix))
    base_name = f"{clean_title[:max_len]}{range_suffix}"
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
        self._extract_cache: dict[tuple[str, bool], tuple[float, dict]] = {}
        self._extract_cache_lock = threading.Lock()

    @staticmethod
    def _strip_requested_format(info: dict) -> dict:
        cleaned = copy.deepcopy(info)
        if cleaned.get("formats"):
            cleaned.pop("requested_formats", None)
            cleaned.pop("format_id", None)
        return cleaned

    @staticmethod
    def _compute_cache_expiry(info: dict) -> float:
        now = time.monotonic()
        wall_now = time.time()
        ttl = 180.0
        urls = [str(info.get("url") or "")]
        urls.extend(str(f.get("url") or "") for f in (info.get("formats") or []))
        for u in urls:
            if "expire=" not in u:
                continue
            try:
                vals = parse_qs(urlparse(u).query).get("expire", [])
                if vals and vals[0].isdigit():
                    rem = float(int(vals[0])) - wall_now - 60.0
                    if rem <= 15.0:
                        return now - 1.0
                    ttl = min(ttl, rem)
            except Exception:
                continue
        return now + max(30.0, ttl)

    def _store_extract_cache(self, target_url: str, use_cookie: bool, info: dict) -> None:
        if not target_url or not isinstance(info, dict):
            return
        expires_at = self._compute_cache_expiry(info)
        now = time.monotonic()
        if expires_at <= now:
            return
        cleaned = self._strip_requested_format(info)
        key = (target_url, bool(use_cookie))
        with self._extract_cache_lock:
            expired = [k for k, (exp, _) in self._extract_cache.items() if exp <= now]
            for k in expired:
                self._extract_cache.pop(k, None)
            if len(self._extract_cache) >= 32 and key not in self._extract_cache:
                oldest_key = min(self._extract_cache, key=lambda k: self._extract_cache[k][0])
                self._extract_cache.pop(oldest_key, None)
            self._extract_cache[key] = (expires_at, cleaned)

    def _get_cached_extract_info(self, target_url: str, use_cookie: bool) -> Optional[dict]:
        key = (target_url, bool(use_cookie))
        now = time.monotonic()
        with self._extract_cache_lock:
            entry = self._extract_cache.get(key)
            if not entry:
                return None
            expires_at, cached = entry
            if expires_at <= now:
                self._extract_cache.pop(key, None)
                return None
            return copy.deepcopy(cached)

    def _invalidate_extract_cache(self, target_url: str) -> None:
        with self._extract_cache_lock:
            keys = [k for k in self._extract_cache if k[0] == target_url]
            for k in keys:
                self._extract_cache.pop(k, None)

    def _extract_or_cache_info(
        self,
        target_url: str,
        probe_opts: dict,
        use_cookie: bool,
        bypass_cache: bool = False,
    ) -> tuple[Optional[dict], bool]:
        """Resolve yt-dlp info, reusing valid analyze cache offline before hitting network."""
        if not bypass_cache:
            cached = self._get_cached_extract_info(target_url, use_cookie)
            if cached is not None:
                try:
                    eval_opts = dict(probe_opts)
                    eval_opts["skip_download"] = True
                    with yt_dlp.YoutubeDL(eval_opts) as ydl:
                        selected = ydl.process_video_result(self._strip_requested_format(cached), download=False)
                    if selected:
                        logger.debug("Reused cached extract_info offline for %s", target_url)
                        return selected, True
                except Exception as cache_eval_exc:
                    logger.debug("Offline cache selection miss (%s); refreshing from network", cache_eval_exc)

        with yt_dlp.YoutubeDL(probe_opts) as ydl:
            info = ydl.extract_info(target_url, download=False)
        if info:
            self._store_extract_cache(target_url, use_cookie, info)
        return info, False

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

    @staticmethod
    def _normalize_video_codec(video_codec: Optional[str]) -> str:
        vc = str(video_codec or "auto").strip().lower()
        return vc if vc in ("auto", "av1", "vp9", "h264") else "auto"

    @staticmethod
    def _normalize_audio_codec(audio_codec: Optional[str]) -> str:
        ac = str(audio_codec or "auto").strip().lower()
        return ac if ac in ("auto", "aac", "opus", "skip") else "auto"

    _STANDARD_HEIGHT_TIERS = (2160, 1440, 1080, 720, 480, 360)

    @staticmethod
    def _tier_exact_filter(format_code: str) -> str:
        prev_bounds = {
            "2160p": 1440,
            "1440p": 1080,
            "1080p": 720,
            "720p": 480,
            "480p": 360,
        }
        if format_code in prev_bounds:
            return f"[height<={format_code[:-1]}][height>{prev_bounds[format_code]}]"
        if format_code == "360p":
            return "[height<=360]"
        return ""

    @staticmethod
    def _classify_format_tier(fmt: dict) -> Optional[int]:
        h = fmt.get("height")
        w = fmt.get("width")
        if not h and not w:
            return None
        dims = [d for d in (h, w) if isinstance(d, (int, float)) and d > 0]
        if h in YtDlpEngine._STANDARD_HEIGHT_TIERS:
            return int(h)
        if dims and min(dims) in YtDlpEngine._STANDARD_HEIGHT_TIERS:
            return int(min(dims))
        if w and h:
            for tier, req_w in ((2160, 3800), (1440, 2500), (1080, 1900), (720, 1260), (480, 840), (360, 620)):
                if h >= tier or w >= req_w:
                    return tier
        return None

    @staticmethod
    def _classify_vcodec_family(vcodec: Optional[str]) -> Optional[str]:
        vc = str(vcodec or "").strip().lower()
        if not vc or vc == "none":
            return None
        if vc.startswith(("av01", "av1")):
            return "av1"
        if vc.startswith(("vp09", "vp9")):
            return "vp9"
        if vc.startswith(("avc1", "h264", "avc")):
            return "h264"
        return None

    @staticmethod
    def _video_codec_filters(video_codec: str) -> list[str]:
        vc = YtDlpEngine._normalize_video_codec(video_codec)
        if vc == "av1":
            return ["[vcodec^=av01]"]
        if vc == "vp9":
            return ["[vcodec^=vp09]", "[vcodec^=vp9]"]
        if vc == "h264":
            return ["[vcodec^=avc1]"]
        return []

    def _build_format_string(
        self,
        format_code: str,
        premiere_h264: bool = False,
        prefer_seekable: bool = False,
        video_codec: str = "auto",
        audio_codec: str = "auto",
        video_format_id: str = "",
        audio_format_id: str = "",
    ) -> str:
        vc = self._normalize_video_codec(video_codec)
        ac = self._normalize_audio_codec(audio_codec)
        vid_id = str(video_format_id or "").strip()
        aud_id = str(audio_format_id or "").strip()

        def _with_explicit_ids(base_selector: str, vfilters: list[str], h_scopes: list[str]) -> str:
            if not vid_id and not aud_id:
                return base_selector
            if format_code in ("MP3", "MP3 HQ"):
                return f"{aud_id}/{base_selector}" if aud_id else base_selector
            prefix: list[str] = []
            if ac == "skip":
                if vid_id:
                    prefix.append(vid_id)
                return "/".join(dict.fromkeys(prefix + [base_selector])) if prefix else base_selector
            if vid_id and aud_id:
                prefix.extend([
                    f"{vid_id}+{aud_id}",
                    f"{vid_id}+ba[acodec^=mp4a]",
                    f"{vid_id}+ba[ext=m4a]",
                    f"{vid_id}+ba",
                    vid_id,
                ])
            elif vid_id:
                if ac == "opus":
                    prefix.extend([
                        f"{vid_id}+ba[acodec=opus]",
                        f"{vid_id}+ba[acodec^=opus]",
                        f"{vid_id}+ba[ext=webm]",
                        f"{vid_id}+ba",
                        vid_id,
                    ])
                else:
                    prefix.extend([
                        f"{vid_id}+ba[acodec^=mp4a]",
                        f"{vid_id}+ba[ext=m4a]",
                        f"{vid_id}+ba",
                        vid_id,
                    ])
            elif aud_id:
                for scope in h_scopes:
                    for vf in vfilters:
                        prefix.append(f"bv*{scope}{vf}+{aud_id}")
                    prefix.append(f"bv*{scope}+{aud_id}")
                prefix.append(f"bv*+{aud_id}")
            return "/".join(dict.fromkeys(prefix + [base_selector]))

        if not self.has_ffmpeg:
            if format_code in ("MP3", "MP3 HQ"):
                return _with_explicit_ids("ba[ext=m4a]/ba/b", [], [""])
            if premiere_h264 or vc == "h264":
                base = "b[vcodec^=avc1]/b[ext=mp4]/b"
            elif vc == "av1":
                base = "b[vcodec^=av01]/b[ext=mp4]/b"
            elif vc == "vp9":
                base = "b[vcodec^=vp09]/b[vcodec^=vp9]/b[ext=mp4]/b"
            else:
                base = "b[ext=mp4]/b"
            return f"{vid_id}/{base}" if vid_id else base

        if format_code in ("MP3", "MP3 HQ"):
            if ac == "opus":
                base_a = "ba[acodec=opus]/ba[acodec^=opus]/ba[ext=webm]/ba/b"
            elif prefer_seekable:
                base_a = "ba[protocol^=http][ext=m4a]/ba[protocol^=http]/ba[protocol^=m3u8]/ba[ext=m4a]/ba/b"
            else:
                base_a = "ba[ext=m4a]/ba/b"
            return _with_explicit_ids(base_a, [], [""])

        height_cap = ""
        if format_code in ("2160p", "1440p", "1080p", "720p", "480p", "360p"):
            height_cap = f"[height<={format_code[:-1]}]"
        tier_exact = self._tier_exact_filter(format_code)
        vfilters = self._video_codec_filters(vc)
        if not vfilters and premiere_h264 and not prefer_seekable:
            vfilters = ["[vcodec^=avc1]"]
        h_scopes: list[str] = [tier_exact, height_cap] if tier_exact else [height_cap]

        # Preserve exact proven defaults when no explicit codec override is requested
        if vc == "auto" and ac in ("auto", "aac"):
            if prefer_seekable:
                base = (
                    f"bv*{height_cap}[protocol^=http]+ba[protocol^=http][acodec^=mp4a]/"
                    f"bv*{height_cap}[protocol^=http]+ba[protocol^=http][ext=m4a]/"
                    f"bv*{height_cap}[protocol^=http]+ba[protocol^=http]/"
                    f"bv*{height_cap}[protocol^=m3u8]+ba[protocol^=m3u8]/"
                    f"b{height_cap}[protocol^=m3u8]/b{height_cap}[protocol^=http]/"
                    f"bv*{height_cap}+ba[ext=m4a]/bv*{height_cap}+ba/b{height_cap}/bv*+ba/b"
                )
            elif premiere_h264:
                base = (
                    f"bv*{height_cap}[vcodec^=avc1]+ba[acodec^=mp4a]/"
                    f"bv*{height_cap}[vcodec^=avc1]+ba[ext=m4a]/"
                    f"b{height_cap}[vcodec^=avc1]/"
                    f"bv*{height_cap}+ba[acodec^=mp4a]/"
                    f"bv*{height_cap}+ba[ext=m4a]/"
                    f"bv*{height_cap}+ba/b{height_cap}/bv*+ba/b"
                )
            else:
                base = (
                    f"bv*{height_cap}+ba[acodec^=mp4a]/"
                    f"bv*{height_cap}+ba[ext=m4a]/"
                    f"bv*{height_cap}+ba/b{height_cap}/bv*+ba/b"
                )
            return _with_explicit_ids(base, vfilters, h_scopes)

        # When a specific resolution tier (e.g. 2160p/1440p) is chosen, try requested codec at that exact tier first,
        # then preserve the chosen resolution with any available codec before falling back to lower resolutions.
        if ac == "skip":
            parts: list[str] = []
            protos = ("[protocol^=http]", "[protocol^=m3u8]", "") if prefer_seekable else ("",)
            if tier_exact and vfilters:
                for pfilt in protos:
                    for vf in vfilters:
                        parts.append(f"bv*{tier_exact}{vf}{pfilt}")
                for pfilt in protos:
                    parts.append(f"bv*{tier_exact}{pfilt}")
            for pfilt in protos:
                for vf in vfilters:
                    parts.append(f"bv*{height_cap}{vf}{pfilt}")
            if prefer_seekable:
                parts.extend([f"bv*{height_cap}[protocol^=http]", f"bv*{height_cap}[protocol^=m3u8]"])
            parts.extend([f"bv*{height_cap}", f"b{height_cap}", "bv*", "b"])
            return _with_explicit_ids("/".join(dict.fromkeys(parts)), vfilters, h_scopes)

        if ac == "opus":
            aselects = ("[acodec=opus]", "[acodec^=opus]", "[ext=webm]", "")
        else:
            aselects = ("[acodec^=mp4a]", "[ext=m4a]", "")

        parts = []
        if prefer_seekable:
            for scope in h_scopes:
                if vfilters:
                    for pfilt in ("[protocol^=http]", "[protocol^=m3u8]"):
                        for vf in vfilters:
                            for af in aselects:
                                parts.append(f"bv*{scope}{vf}{pfilt}+ba{pfilt}{af}")
                if scope == tier_exact or not vfilters:
                    for pfilt in ("[protocol^=http]", "[protocol^=m3u8]"):
                        for af in aselects:
                            parts.append(f"bv*{scope}{pfilt}+ba{pfilt}{af}")
            for vf in vfilters:
                for scope in h_scopes:
                    parts.append(f"b{scope}{vf}[protocol^=http]")
                    parts.append(f"b{scope}{vf}[protocol^=m3u8]")
        for scope in h_scopes:
            for vf in vfilters:
                for af in aselects:
                    parts.append(f"bv*{scope}{vf}+ba{af}")
                if vc == "h264":
                    parts.append(f"b{scope}{vf}")
            if scope == tier_exact or not vfilters:
                for af in aselects:
                    parts.append(f"bv*{scope}+ba{af}")
        parts.extend([f"b{height_cap}", "bv*+ba", "b"])
        return _with_explicit_ids("/".join(dict.fromkeys(parts)), vfilters, h_scopes)

    @staticmethod
    def _extract_available_heights(formats: list, fallback_height: Optional[int] = None) -> list[int]:
        detected: set[int] = set()
        for f in formats or []:
            if f.get("vcodec") == "none":
                continue
            tier = YtDlpEngine._classify_format_tier(f)
            if tier is not None:
                detected.add(tier)
        if not detected and fallback_height:
            for tier in YtDlpEngine._STANDARD_HEIGHT_TIERS:
                if fallback_height >= tier:
                    detected.add(tier)
        return sorted(detected, reverse=True)

    @staticmethod
    def _extract_height_vcodecs(formats: list, fallback_vcodec: Optional[str] = None, fallback_height: Optional[int] = None) -> dict[str, list[str]]:
        order = ("av1", "vp9", "h264")
        per_tier: dict[str, set[str]] = {}
        all_codecs: set[str] = set()
        for f in formats or []:
            fam = YtDlpEngine._classify_vcodec_family(f.get("vcodec"))
            if not fam:
                continue
            all_codecs.add(fam)
            tier = YtDlpEngine._classify_format_tier(f)
            if tier is not None:
                per_tier.setdefault(str(tier), set()).add(fam)
        if not all_codecs and fallback_vcodec:
            fam = YtDlpEngine._classify_vcodec_family(fallback_vcodec)
            if fam:
                all_codecs.add(fam)
                if fallback_height:
                    t = YtDlpEngine._classify_format_tier({"height": fallback_height})
                    if t is not None:
                        per_tier.setdefault(str(t), set()).add(fam)
        result: dict[str, list[str]] = {
            tier: [c for c in order if c in fams]
            for tier, fams in per_tier.items()
        }
        result["all"] = [c for c in order if c in all_codecs]
        return result

    @staticmethod
    def _extract_audio_info(formats: list, info: dict) -> dict:
        """Inspect available audio stream families and bitrates for UI display & codec filtering."""
        order = ("aac", "opus", "mp3", "vorbis", "flac")
        labels = {"aac": "AAC", "opus": "Opus", "mp3": "MP3", "vorbis": "Vorbis", "flac": "FLAC"}
        abr_map: dict[str, int] = {}
        has_hls_audio = False
        has_any_audio = False

        entries = list(formats or [])
        if not entries and info:
            entries = [info]
        for f in entries:
            ac = str(f.get("acodec") or "").strip().lower()
            vc = str(f.get("vcodec") or "").strip().lower()
            proto = str(f.get("protocol") or "").lower()
            ext = str(f.get("ext") or "").lower()
            is_hls_a = "m3u8" in proto and vc == "none"
            if ac in ("", "none"):
                if is_hls_a:
                    has_hls_audio = True
                    has_any_audio = True
                continue
            has_any_audio = True
            fam = None
            if ac.startswith(("mp4a", "aac")) or (ext == "m4a" and "opus" not in ac):
                fam = "aac"
            elif "opus" in ac:
                fam = "opus"
            elif "mp3" in ac or ext == "mp3":
                fam = "mp3"
            elif "vorbis" in ac:
                fam = "vorbis"
            elif "flac" in ac:
                fam = "flac"
            if fam:
                abr = int(round(float(f.get("abr") or f.get("tbr") or 0)))
                abr_map[fam] = max(abr_map.get(fam, 0), abr)

        if not has_any_audio and info:
            top_ac = str(info.get("acodec") or "").strip().lower()
            if top_ac not in ("", "none"):
                has_any_audio = True
                if top_ac.startswith(("mp4a", "aac")):
                    abr_map["aac"] = int(round(float(info.get("abr") or 0)))
                elif "opus" in top_ac:
                    abr_map["opus"] = int(round(float(info.get("abr") or 0)))

        acodecs = [k for k in order if k in abr_map]
        parts = []
        for k in acodecs:
            kbps = abr_map.get(k, 0)
            parts.append(f"{labels[k]} {kbps}k" if kbps > 0 else labels[k])
        if not parts and has_hls_audio:
            parts.append("HLS Audio (AAC)")
            acodecs = ["aac"]
        elif not parts and has_any_audio:
            parts.append("Аудио урсгалтай")

        summary = " • ".join(parts) if parts else "Аудио урсгалгүй (Video only)"
        return {
            "has_audio": has_any_audio,
            "acodecs": acodecs,
            "abr_map": abr_map,
            "summary": summary,
        }

    @staticmethod
    def _extract_video_stream_choices(formats: list, fallback_info: Optional[dict] = None) -> list[dict]:
        """Build deduplicated detailed video stream entries ordered by height, fps, hdr, codec, bitrate."""
        entries = [
            f for f in (formats or [])
            if str(f.get("format_note") or "").lower() != "storyboard"
            and str(f.get("vcodec") or "").lower() not in ("", "none")
            and (int(f.get("height") or 0) > 0 or int(f.get("width") or 0) > 0)
            and str(f.get("format_id") or "").strip()
        ]
        if not entries and fallback_info and str(fallback_info.get("format_id") or "").strip():
            if int(fallback_info.get("height") or 0) > 0 or int(fallback_info.get("width") or 0) > 0:
                entries = [fallback_info]

        video_only = [f for f in entries if str(f.get("acodec") or "none").lower() == "none"]
        candidates = video_only if video_only else entries

        def _hdr_rank(f: dict) -> int:
            dr = str(f.get("dynamic_range") or "SDR").upper()
            if dr == "DV" or dr.startswith(("DV ", "DOLBY")):
                return 0
            if dr == "SDR":
                return 1
            return 2

        codec_rank_map = {"av1": 4, "vp9": 3, "h265": 2, "h264": 1}
        codec_names = {"av1": "AV1", "vp9": "VP9", "h264": "H.264"}
        best: dict[tuple[int, int, str], dict] = {}
        for f in candidates:
            h = int(f.get("height") or 0)
            w = int(f.get("width") or 0)
            tier = YtDlpEngine._classify_format_tier(f)
            dim_key = tier if tier else (h or w)
            fam = YtDlpEngine._classify_vcodec_family(f.get("vcodec")) or str(f.get("vcodec") or "other").split(".")[0].lower()
            key = (dim_key, _hdr_rank(f), fam)
            score = (float(f.get("fps") or 0), float(f.get("vbr") or f.get("tbr") or 0))
            prev = best.get(key)
            if prev is None or score > (float(prev.get("fps") or 0), float(prev.get("vbr") or prev.get("tbr") or 0)):
                best[key] = f

        ordered = sorted(
            best.values(),
            key=lambda f: (
                int(YtDlpEngine._classify_format_tier(f) or f.get("height") or 0),
                float(f.get("fps") or 0),
                _hdr_rank(f),
                codec_rank_map.get(YtDlpEngine._classify_vcodec_family(f.get("vcodec")) or "", 0),
                float(f.get("vbr") or f.get("tbr") or 0),
            ),
            reverse=True,
        )

        result: list[dict] = []
        for f in ordered:
            h = int(f.get("height") or 0)
            w = int(f.get("width") or 0)
            tier = YtDlpEngine._classify_format_tier(f)
            disp_h = tier if tier else (h or w)
            fps = float(f.get("fps") or 0)
            fps_tag = f"{int(round(fps))}fps" if fps > 0 else ""
            dr = str(f.get("dynamic_range") or "SDR").upper()
            hdr_tag = " DV" if (dr == "DV" or dr.startswith(("DV ", "DOLBY"))) else (" HDR" if dr != "SDR" else "")
            fam = YtDlpEngine._classify_vcodec_family(f.get("vcodec")) or str(f.get("vcodec") or "").split(".")[0].upper()
            cname = codec_names.get(fam, fam)
            br = float(f.get("vbr") or f.get("tbr") or 0)
            br_tag = f"{br / 1000:.1f}Mbps" if br >= 1000 else (f"{int(round(br))}Kbps" if br > 0 else "")
            fsize = int(f.get("filesize") or f.get("filesize_approx") or 0)
            sz_tag = _format_bytes(fsize) if fsize > 0 else ""

            meta_parts = [p for p in (cname, fps_tag, br_tag, f"~{sz_tag}" if sz_tag else "") if p]
            fps_inline = str(int(round(fps))) if fps > 30 else ""
            prefix = f"{disp_h}p{fps_inline}{hdr_tag}"
            label = f"{prefix} ({', '.join(meta_parts)})" if meta_parts else prefix
            result.append({
                "format_id": str(f.get("format_id")),
                "tier": tier or 0,
                "height": h,
                "width": w,
                "vcodec": fam if fam in codec_names else "other",
                "fps": int(round(fps)) if fps > 0 else 0,
                "tbr_kbps": round(br, 1) if br > 0 else 0.0,
                "filesize": fsize,
                "ext": str(f.get("ext") or "").lower(),
                "dynamic_range": dr,
                "is_progressive": str(f.get("acodec") or "none").lower() != "none",
                "label": label,
            })
        return result

    @staticmethod
    def _extract_audio_stream_choices(formats: list, fallback_info: Optional[dict] = None) -> list[dict]:
        """Build deduplicated detailed audio stream choices ordered by bitrate and codec."""
        entries = list(formats or [])
        if not entries and fallback_info:
            entries = [fallback_info]
        audio_only = [
            f for f in entries
            if str(f.get("format_note") or "").lower() != "storyboard"
            and str(f.get("vcodec") or "none").lower() == "none"
            and (
                str(f.get("acodec") or "").lower() not in ("", "none")
                or "m3u8" in str(f.get("protocol") or "").lower()
            )
            and str(f.get("format_id") or "").strip()
        ]
        if not audio_only:
            audio_only = [
                f for f in entries
                if str(f.get("format_note") or "").lower() != "storyboard"
                and str(f.get("acodec") or "").lower() not in ("", "none")
                and str(f.get("format_id") or "").strip()
            ]

        labels = {"aac": "AAC", "opus": "Opus", "mp3": "MP3", "vorbis": "Vorbis", "flac": "FLAC"}

        def _afam(f: dict) -> str:
            ac = str(f.get("acodec") or "").strip().lower()
            ext = str(f.get("ext") or "").lower()
            if ac.startswith(("mp4a", "aac")) or (ext == "m4a" and "opus" not in ac):
                return "aac"
            if "opus" in ac:
                return "opus"
            if "mp3" in ac or ext == "mp3":
                return "mp3"
            if "vorbis" in ac:
                return "vorbis"
            if "flac" in ac:
                return "flac"
            return ac.split(".")[0] or "other"

        best: dict[tuple[int, str, str], dict] = {}
        for f in audio_only:
            abr = float(f.get("abr") or f.get("tbr") or 0)
            fam = _afam(f)
            lang = str(f.get("language") or "")
            key = (int(round(abr / 16) * 16) if abr > 0 else 0, fam, lang)
            prev = best.get(key)
            if prev is None or abr > float(prev.get("abr") or prev.get("tbr") or 0):
                best[key] = f

        codec_order = {"aac": 3, "opus": 2, "flac": 2, "mp3": 1}
        ordered = sorted(
            best.values(),
            key=lambda f: (
                round(float(f.get("abr") or f.get("tbr") or 0) / 32) * 32,
                codec_order.get(_afam(f), 0),
                float(f.get("abr") or f.get("tbr") or 0),
                int(f.get("language_preference") or 0),
            ),
            reverse=True,
        )

        result: list[dict] = []
        for f in ordered:
            abr = float(f.get("abr") or f.get("tbr") or 0)
            fam = _afam(f)
            cname = labels.get(fam, fam.upper())
            abr_i = max(1, int(round(abr))) if abr > 0 else 0
            lang = str(f.get("language") or "").strip()
            fsize = int(f.get("filesize") or f.get("filesize_approx") or 0)
            parts = []
            if abr_i > 0:
                parts.append(f"{abr_i}Kbps ({cname})")
            else:
                parts.append(cname)
            if lang:
                parts.append(f"[{lang}]")
            if fsize > 0:
                parts.append(f"~{_format_bytes(fsize)}")
            result.append({
                "format_id": str(f.get("format_id")),
                "acodec": fam if fam in labels else "other",
                "abr": abr_i,
                "ext": str(f.get("ext") or "").lower(),
                "language": lang,
                "filesize": fsize,
                "label": " ".join(parts),
            })
        return result

    @staticmethod
    def _extract_storyboard_meta(formats: list, total_duration: float = 0.0) -> Optional[dict]:
        """Extract lightweight storyboard sheet metadata for async RangeSlider frame preview."""
        candidates = [
            f for f in (formats or [])
            if str(f.get("format_note") or "").lower() == "storyboard"
            and f.get("columns")
            and f.get("rows")
            and f.get("fragments")
        ]
        if not candidates:
            return None
        best = max(candidates, key=lambda f: int(f.get("width") or 0))
        cols = int(best.get("columns") or 0)
        rows = int(best.get("rows") or 0)
        frags = [
            {
                "url": str(fr.get("url") or fr.get("path") or "").strip(),
                "duration": float(fr.get("duration") or 0.0),
            }
            for fr in (best.get("fragments") or [])
            if (fr.get("url") or fr.get("path"))
        ]
        if cols <= 0 or rows <= 0 or not frags:
            return None

        frames_per_sheet = cols * rows
        first_dur = frags[0]["duration"]
        if first_dur <= 0 and total_duration > 0:
            first_dur = total_duration / max(1, len(frags))
        if first_dur <= 0:
            return None
        interval = first_dur / frames_per_sheet
        if interval <= 0:
            return None

        return {
            "columns": cols,
            "rows": rows,
            "frames_per_sheet": frames_per_sheet,
            "interval": interval,
            "fragments": frags,
            "headers": dict(best.get("http_headers") or {}),
        }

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
                    height_vcodecs = self._extract_height_vcodecs(formats, info.get("vcodec"), info.get("height"))
                    audio_info = self._extract_audio_info(formats, info)
                    video_streams = self._extract_video_stream_choices(formats, info)
                    audio_streams = self._extract_audio_stream_choices(formats, info)

                    title = info.get("title") or "Untitled Video"
                    raw_duration = info.get("duration")
                    duration_sec = int(round(float(raw_duration))) if raw_duration else 0
                    storyboard = self._extract_storyboard_meta(formats, float(raw_duration or 0.0))
                    self._store_extract_cache(target_url, use_cookie, info)
                    logger.info(
                        f"=== ANALYZE OK: title={title!r} heights={available_heights} vcodecs={height_vcodecs} audio={audio_info['acodecs']} v_streams={len(video_streams)} a_streams={len(audio_streams)} sb={bool(storyboard)} ==="
                    )
                    return {
                        "ok": True,
                        "title": title,
                        "platform": (info.get("extractor_key") or "Web").upper(),
                        "duration": _format_duration(raw_duration),
                        "duration_sec": duration_sec,
                        "resolution": f"{max_height}p (Max)" if max_height else "Auto",
                        "available_heights": available_heights,
                        "height_vcodecs": height_vcodecs,
                        "audio_info": audio_info,
                        "video_streams": video_streams,
                        "audio_streams": audio_streams,
                        "storyboard": storyboard,
                        "fps": f"{int(max_fps)} FPS" if max_fps else "—",
                        "thumbnail": info.get("thumbnail") or "",
                        "filesize": _format_bytes(
                            info.get("filesize") or info.get("filesize_approx") or 0
                        ),
                    }
            except Exception as e:
                last_error = _clean_ansi(str(e))
                logger.warning(f"Analyze attempt idx={idx} cookies={use_cookie} failed: {last_error}")
                continue

        logger.error(f"=== ANALYZE FAILED [{target_url}]: {last_error or 'Unknown error'} ===")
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
        save_dir: Optional[Path] = None,
        temp_dir: Optional[Path] = None,
        pp_hook: Optional[Callable[[dict], None]] = None,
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
        parsed_range = _parse_download_range(getattr(task, "time_range", "") or "")
        video_codec = self._normalize_video_codec(getattr(task, "video_codec", "auto"))
        audio_codec = self._normalize_audio_codec(getattr(task, "audio_codec", "auto"))
        video_format_id = str(getattr(task, "video_format_id", "") or "").strip()
        audio_format_id = str(getattr(task, "audio_format_id", "") or "").strip()
        opts["format"] = self._build_format_string(
            task.format_code,
            premiere_h264=False if parsed_range is not None else bool(getattr(task, "premiere_h264", False)),
            prefer_seekable=(parsed_range is not None),
            video_codec=video_codec,
            audio_codec=audio_codec,
            video_format_id=video_format_id,
            audio_format_id=audio_format_id,
        )
        if temp_dir is not None and save_dir is not None:
            opts["paths"] = {"home": str(save_dir), "temp": str(temp_dir)}
            rel_outtmpl = Path(outtmpl_str).name
            opts["outtmpl"] = rel_outtmpl
        else:
            rel_outtmpl = outtmpl_str
            opts["outtmpl"] = outtmpl_str
        opts["progress_hooks"] = [hook]
        if pp_hook is not None:
            opts["postprocessor_hooks"] = [pp_hook]
        opts["continuedl"] = True

        if parsed_range is not None:
            opts["download_ranges"] = yt_dlp.utils.download_range_func(None, [parsed_range])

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
        elif audio_codec == "opus":
            # Opus preserves native codec inside Matroska (.mkv) so .mp4 outputs always remain Movies & TV safe
            opts["merge_output_format"] = "mkv"
            if self.has_ffmpeg and (is_hls or is_dash):
                opts.setdefault("postprocessors", []).append(
                    {"key": "FFmpegVideoRemuxer", "preferedformat": "mkv"}
                )
        else:
            opts["merge_output_format"] = "mp4"
            if is_hls:
                # Ensure .txt and extensionless HLS manifests write as .mp4 rather than .txt
                if rel_outtmpl.endswith(".%(ext)s"):
                    opts["outtmpl"] = rel_outtmpl[:-7] + ".mp4"
                if self.has_ffmpeg:
                    opts.setdefault("postprocessors", []).append(
                        {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}
                    )
            elif is_dash and self.has_ffmpeg:
                opts.setdefault("postprocessors", []).append(
                    {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}
                )
        return opts

    @staticmethod
    def _extract_direct_range_streams(
        info: dict,
        format_code: str,
        base_headers: dict,
        audio_codec: str = "auto",
    ) -> list[dict]:
        """Extract direct video/audio stream metadata, ensuring paired audio when video has no embedded track."""
        if not info:
            return []
        if "entries" in info and info["entries"]:
            info = info["entries"][0] or info

        def _build_item(fmt: dict, force_audio_role: bool = False) -> Optional[dict]:
            s_url = str(fmt.get("url") or "").strip()
            proto = str(fmt.get("protocol") or "").lower()
            if not s_url or "dash" in proto or proto == "ism":
                return None
            merged_headers = dict(base_headers or {})
            if isinstance(fmt.get("http_headers"), dict):
                merged_headers.update(fmt["http_headers"])
            vcodec = str(fmt.get("vcodec") or "").lower()
            acodec = str(fmt.get("acodec") or "").lower()
            has_video = vcodec not in ("", "none")
            has_audio = acodec not in ("", "none")
            # HLS m3u8 audio-only formats (e.g. YouTube 233/234) often report vcodec='none' and acodec=None
            if force_audio_role or (not has_video and not acodec):
                has_audio = True
            # Progressive formats where yt-dlp omitted vcodec/acodec should still be treated safely
            if not vcodec and not acodec and format_code not in ("MP3", "MP3 HQ"):
                has_video = True
                has_audio = True
            return {
                "url": s_url,
                "headers": merged_headers,
                "ext": str(fmt.get("ext") or "").lower(),
                "protocol": proto,
                "filesize": int(fmt.get("filesize") or fmt.get("filesize_approx") or 0),
                "vcodec": vcodec,
                "acodec": acodec,
                "has_video": has_video,
                "has_audio": has_audio,
            }

        raw_fmts = info.get("requested_formats")
        if raw_fmts:
            candidates = list(raw_fmts)
        elif info.get("url"):
            candidates = [info]
        else:
            return []

        if format_code in ("MP3", "MP3 HQ"):
            audio_only = [
                f for f in candidates
                if f.get("vcodec") == "none" or (f.get("acodec") not in (None, "none") and len(candidates) == 1)
            ]
            chosen = audio_only[:1] if audio_only else candidates[-1:]
            item = _build_item(chosen[0], force_audio_role=True) if chosen else None
            return [item] if item else []

        items: list[dict] = []
        for c_idx, fmt in enumerate(candidates):
            is_paired_audio = len(candidates) >= 2 and c_idx == 1 and str(fmt.get("vcodec") or "none").lower() == "none"
            item = _build_item(fmt, force_audio_role=is_paired_audio)
            if item is None:
                logger.warning(
                    "Direct range stream rejected (format_id=%s, proto=%s, has_url=%s)",
                    fmt.get("format_id"),
                    fmt.get("protocol"),
                    bool(fmt.get("url")),
                )
                return []
            items.append(item)

        has_video = any(it["has_video"] for it in items)
        has_audio = any(it["has_audio"] for it in items)
        ac_mode = YtDlpEngine._normalize_audio_codec(audio_codec)

        if has_video and ac_mode == "skip":
            video_only = [it for it in items if it["has_video"]]
            if video_only:
                first_v = dict(video_only[0])
                first_v["has_audio"] = False
                return [first_v]

        if has_video and not has_audio:
            # Recover an explicit audio stream from info["formats"] so video is never silently muted
            all_formats = list(info.get("formats") or [])
            video_is_hls = any("m3u8" in (it.get("protocol") or "") for it in items)
            audio_candidates: list[tuple[tuple, dict]] = []
            for af in all_formats:
                avc = str(af.get("vcodec") or "").lower()
                aac = str(af.get("acodec") or "").lower()
                proto_a = str(af.get("protocol") or "").lower()
                is_hls_a = "m3u8" in proto_a
                if avc not in ("", "none"):
                    continue
                if aac in ("", "none") and not is_hls_a:
                    continue
                built = _build_item(af, force_audio_role=is_hls_a)
                if built is None:
                    continue
                same_proto = 1 if (is_hls_a == video_is_hls) else 0
                is_http = 1 if not is_hls_a else 0
                if ac_mode == "opus":
                    codec_pref = 1 if ("opus" in aac or built["ext"] == "webm") else 0
                else:
                    codec_pref = 1 if (built["ext"] in ("m4a", "mp4") or "mp4a" in aac) else 0
                bitrate = float(af.get("abr") or af.get("tbr") or 0.0)
                audio_candidates.append(((same_proto, is_http, codec_pref, bitrate), built))

            if audio_candidates:
                audio_candidates.sort(key=lambda pair: pair[0], reverse=True)
                best_audio = audio_candidates[0][1]
                items.append(best_audio)
                has_audio = True
                logger.info(
                    "Recovered direct range audio stream (ext=%s, acodec=%s, proto=%s)",
                    best_audio["ext"],
                    best_audio["acodec"],
                    best_audio["protocol"],
                )
            else:
                source_has_audio = any(
                    (
                        str(f.get("acodec") or "").lower() not in ("", "none")
                        or ("m3u8" in str(f.get("protocol") or "").lower() and str(f.get("vcodec") or "").lower() == "none")
                    )
                    for f in ([info] + all_formats)
                )
                if source_has_audio:
                    logger.warning(
                        "Direct range skipped: source has audio formats (%d total) but no seekable non-DASH audio stream could be resolved; falling back to yt-dlp",
                        len(all_formats),
                    )
                    return []
                logger.info("Source video has no audio track; proceeding with video stream only.")

        # Ensure video stream is always index 0 and separate audio stream is index 1
        video_items = [it for it in items if it["has_video"]]
        audio_items = [it for it in items if (not it["has_video"]) and it["has_audio"]]
        if video_items and audio_items:
            return [video_items[0], audio_items[0]]
        return video_items[:1] if video_items else items[:1]

    @staticmethod
    def _is_valid_audio_codec(acodec: Optional[str]) -> bool:
        ac = str(acodec or "").strip().lower()
        return bool(ac and ac not in ("—", "-", "none", "unknown"))

    @staticmethod
    def _build_range_merge_profiles(
        final_out_path: Path,
        is_audio: bool,
        format_code: str,
        expect_audio: bool,
        stream_items: list[dict],
        audio_codec: str = "auto",
    ) -> list[tuple[Path, list[str], str]]:
        """Build ordered FFmpeg mux/audio-compat profiles (always keeping video untouched via -c:v copy)."""
        if is_audio:
            bitrate = "320k" if format_code == "MP3 HQ" else "192k"
            return [
                (final_out_path, ["-vn", "-c:a", "libmp3lame", "-b:a", bitrate], "mp3"),
            ]

        ac_mode = YtDlpEngine._normalize_audio_codec(audio_codec)
        if ac_mode == "skip":
            return [
                (final_out_path, ["-c:v", "copy", "-an", "-avoid_negative_ts", "make_zero"], "mp4-vcopy-mute"),
            ]

        has_non_mp4_audio = any(
            it.get("has_audio")
            and (
                any(k in str(it.get("acodec") or "").lower() for k in ("opus", "vorbis", "flac"))
                or (not it.get("acodec") and it.get("ext") == "webm")
            )
            for it in stream_items
        )

        if ac_mode == "opus":
            mkv_path = final_out_path.with_suffix(".mkv")
            return [
                (mkv_path, ["-c", "copy", "-avoid_negative_ts", "make_zero"], "mkv-opus-copy"),
            ]

        profiles: list[tuple[Path, list[str], str]] = []
        if expect_audio and has_non_mp4_audio and final_out_path.suffix.lower() == ".mp4":
            # Opus/Vorbis inside .mp4 often plays mute in Windows Media Player / Premiere / mobile;
            # keep original video stream (-c:v copy) and convert only audio cleanly to universal AAC.
            profiles.append(
                (final_out_path, ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-avoid_negative_ts", "make_zero"], "mp4-vcopy-aac")
            )
        else:
            profiles.append(
                (final_out_path, ["-c", "copy", "-strict", "unofficial", "-avoid_negative_ts", "make_zero"], "mp4-copy")
            )
            if expect_audio:
                profiles.append(
                    (final_out_path, ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-avoid_negative_ts", "make_zero"], "mp4-vcopy-aac")
                )

        if final_out_path.suffix.lower() != ".mkv":
            profiles.append(
                (final_out_path.with_suffix(".mkv"), ["-c", "copy", "-strict", "unofficial", "-avoid_negative_ts", "make_zero"], "mkv-copy")
            )
        return profiles

    @staticmethod
    def _split_ffmpeg_headers(headers: dict) -> tuple[str, str]:
        ua = ""
        lines: list[str] = []
        for k, v in (headers or {}).items():
            if not v:
                continue
            if str(k).lower() == "user-agent":
                ua = str(v)
            else:
                lines.append(f"{k}: {v}")
        raw_hdrs = ("\r\n".join(lines) + "\r\n") if lines else ""
        return ua, raw_hdrs

    def _download_range_via_byte_segments(
        self,
        task: DownloadTask,
        stream_items: list[dict],
        final_out_path: Path,
        start_sec: float,
        end_sec: float,
        progress_cb: Callable[[DownloadTask], None],
        get_control_state: Callable[[], str],
        ffmpeg: str,
        proxy: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Ghost-Downloader style HTTP Range header+segment fetch, followed by instant local -c copy."""
        # Skip HTTP container probing on HLS playlists or non-HTTP URLs
        for item in stream_items:
            proto = item.get("protocol", "")
            s_url = item.get("url", "")
            if "m3u8" in proto or ".m3u8" in s_url.lower() or not s_url.lower().startswith(("http://", "https://")):
                return False, ""

        task.status = DownloadStatus.DOWNLOADING
        task.progress = 0.0
        task.speed_text = "Индекс шалгаж байна..."
        task.eta_text = "—"
        progress_cb(task)

        probed_items: list[tuple[dict, object, int]] = []
        if len(stream_items) > 1:
            with ThreadPoolExecutor(max_workers=len(stream_items)) as pool:
                futures = [
                    pool.submit(
                        probe_remote_segment,
                        item["url"],
                        item["headers"],
                        start_sec=start_sec,
                        end_sec=end_sec,
                        known_size=int(item.get("filesize") or 0),
                        timeout=20.0,
                        proxy=proxy,
                    )
                    for item in stream_items
                ]
                for item, fut in zip(stream_items, futures):
                    res = fut.result()
                    if res is None:
                        return False, ""
                    seg_range, total_size = res
                    probed_items.append((item, seg_range, total_size))
        else:
            for item in stream_items:
                res = probe_remote_segment(
                    item["url"],
                    item["headers"],
                    start_sec=start_sec,
                    end_sec=end_sec,
                    known_size=int(item.get("filesize") or 0),
                    timeout=20.0,
                    proxy=proxy,
                )
                if res is None:
                    return False, ""
                seg_range, total_size = res
                probed_items.append((item, seg_range, total_size))

        total_bytes = sum(max(0, seg.seg_end - seg.seg_start) for _, seg, _ in probed_items)
        task.total_bytes = total_bytes

        part_paths: list[tuple[Path, object]] = []
        is_audio = task.format_code in ("MP3", "MP3 HQ")

        def _is_cancelled() -> bool:
            return get_control_state() == "CANCEL"

        def _is_paused() -> bool:
            return get_control_state() == "PAUSE"

        written_by_idx: dict[int, int] = {i: 0 for i in range(len(probed_items))}
        prog_lock = threading.Lock()
        last_ui_emit = [0.0]
        dl_start = time.monotonic()

        def _make_progress_cb(stream_idx: int):
            def _on_chunk_progress(written: int, _seg_total: int, _speed_bps: float) -> None:
                now = time.monotonic()
                with prog_lock:
                    written_by_idx[stream_idx] = written
                    overall = sum(written_by_idx.values())
                    if now - last_ui_emit[0] < 0.15 and overall < total_bytes:
                        return
                    last_ui_emit[0] = now
                    elapsed = max(0.05, now - dl_start)
                    agg_speed = overall / elapsed
                task.downloaded_bytes = overall
                task.speed_bps = agg_speed
                task.speed_text = f"{_format_bytes(agg_speed)}/s"
                if total_bytes > 0:
                    task.progress = min(92.0, round((overall / total_bytes) * 92.0, 1))
                    rem = max(0, total_bytes - overall)
                    task.eta_text = _format_duration(rem / agg_speed) if agg_speed > 0 else "—"
                progress_cb(task)
            return _on_chunk_progress

        try:
            for idx, (item, seg_range, _) in enumerate(probed_items):
                ext = item.get("ext") or ""
                part_ext = ".webm" if ("webm" in ext or seg_range.patched_header[:4] == b"\x1a\x45\xdf\xa3") else ".mp4"
                part_path = final_out_path.with_name(f"{final_out_path.stem}.seg{idx}{part_ext}")
                part_path.unlink(missing_ok=True)
                part_paths.append((part_path, seg_range))

            # Fetch video and audio byte-range parts concurrently
            if len(probed_items) > 1:
                with ThreadPoolExecutor(max_workers=len(probed_items)) as pool:
                    dl_futs = [
                        pool.submit(
                            download_segment_to_file,
                            url=item["url"],
                            headers=item["headers"],
                            seg_range=seg_range,
                            out_path=part_paths[idx][0],
                            on_progress=_make_progress_cb(idx),
                            is_cancelled=_is_cancelled,
                            is_paused=_is_paused,
                            timeout=20.0,
                            proxy=proxy,
                        )
                        for idx, (item, seg_range, _) in enumerate(probed_items)
                    ]
                    try:
                        for fut in as_completed(dl_futs):
                            if not fut.result():
                                return False, "HTTP Range хэсгийг бүрэн татаж чадсангүй."
                    except InterruptedError:
                        ctrl = get_control_state()
                        if ctrl == "PAUSE":
                            raise _DownloadPausedException("User paused")
                        raise yt_dlp.utils.DownloadCancelled("User cancelled")
            else:
                item, seg_range, _ = probed_items[0]
                try:
                    ok = download_segment_to_file(
                        url=item["url"],
                        headers=item["headers"],
                        seg_range=seg_range,
                        out_path=part_paths[0][0],
                        on_progress=_make_progress_cb(0),
                        is_cancelled=_is_cancelled,
                        is_paused=_is_paused,
                        timeout=20.0,
                        proxy=proxy,
                    )
                except InterruptedError:
                    ctrl = get_control_state()
                    if ctrl == "PAUSE":
                        raise _DownloadPausedException("User paused")
                    raise yt_dlp.utils.DownloadCancelled("User cancelled")
                if not ok:
                    return False, "HTTP Range хэсгийг бүрэн татаж чадсангүй."

            # Instant local -c copy merge + exact trim (zero video re-encoding)
            task.progress = 94.0
            task.speed_text = "Хэсгийг нэгтгэж байна..."
            task.eta_text = "00:01"
            progress_cb(task)

            audio_codec = self._normalize_audio_codec(getattr(task, "audio_codec", "auto"))
            has_sep_audio = (not is_audio) and len(part_paths) >= 2 and audio_codec != "skip"
            expect_audio = is_audio or (
                audio_codec != "skip" and (has_sep_audio or any(item.get("has_audio") for item in stream_items))
            )
            merge_profiles = self._build_range_merge_profiles(
                final_out_path=final_out_path,
                is_audio=is_audio,
                format_code=task.format_code,
                expect_audio=expect_audio,
                stream_items=stream_items,
                audio_codec=audio_codec,
            )

            last_err = ""
            for out_candidate, codec_args, profile_label in merge_profiles:
                temp_out = out_candidate.with_name(f"{out_candidate.stem}.range_part{out_candidate.suffix}")
                temp_out.unlink(missing_ok=True)
                cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
                for p_path, seg_range in part_paths:
                    rel_ss = max(0.0, start_sec - seg_range.seg_start_time)
                    cmd.extend(["-ss", f"{rel_ss:.3f}", "-i", str(p_path)])

                if has_sep_audio:
                    cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
                if end_sec < float("inf"):
                    clip_dur = max(0.1, end_sec - start_sec)
                    cmd.extend(["-t", f"{clip_dur:.3f}"])

                cmd.extend(codec_args)
                cmd.append(str(temp_out))

                proc = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_no_window_flags(),
                )
                if proc.returncode == 0 and temp_out.exists() and temp_out.stat().st_size > 0:
                    out_meta = probe_media(str(temp_out))
                    if expect_audio and not self._is_valid_audio_codec(out_meta.get("acodec")):
                        last_err = (
                            f"Гаралтын файлд ({profile_label}) аудио урсгал орсонгүй "
                            f"(vcodec={out_meta.get('vcodec')}, acodec={out_meta.get('acodec')})."
                        )
                        logger.warning("%s stderr=%s", last_err, (proc.stderr or "").strip())
                        temp_out.unlink(missing_ok=True)
                        continue
                    os.replace(temp_out, out_candidate)
                    task.file_path = str(out_candidate)
                    task.title = out_candidate.stem
                    final_sz = out_candidate.stat().st_size
                    task.total_bytes = final_sz
                    task.downloaded_bytes = final_sz
                    logger.info(
                        "Range byte-segment merge succeeded [%s]: file=%s vcodec=%s acodec=%s",
                        profile_label,
                        out_candidate.name,
                        out_meta.get("vcodec"),
                        out_meta.get("acodec"),
                    )
                    return True, ""

                temp_out.unlink(missing_ok=True)
                last_err = (proc.stderr or "").strip() or f"FFmpeg local merge exit code {proc.returncode}"
                logger.warning("Local range merge failed (%s / %s): %s", profile_label, out_candidate.suffix, last_err)

            return False, last_err
        finally:
            for p_path, _ in part_paths:
                try:
                    p_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _download_range_with_ffmpeg(
        self,
        task: DownloadTask,
        stream_items: list[dict],
        final_out_path: Path,
        start_sec: float,
        end_sec: float,
        total_duration: Optional[float],
        progress_cb: Callable[[DownloadTask], None],
        get_control_state: Callable[[], str],
        proxy: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Fast byte-range or input-seek -c copy time-range download (zero video re-encoding)."""
        ffmpeg = find_ffmpeg_exe()
        if not ffmpeg or not stream_items:
            return False, "FFmpeg эсвэл шууд урсгалын URL олдсонгүй."

        byte_ok, byte_err = self._download_range_via_byte_segments(
            task=task,
            stream_items=stream_items,
            final_out_path=final_out_path,
            start_sec=start_sec,
            end_sec=end_sec,
            progress_cb=progress_cb,
            get_control_state=get_control_state,
            ffmpeg=ffmpeg,
            proxy=proxy,
        )
        if byte_ok:
            return True, ""
        if byte_err:
            logger.info("Byte-range fast path returned (%s); trying direct ffmpeg seek -c copy", byte_err)

        is_audio = task.format_code in ("MP3", "MP3 HQ")
        audio_codec = self._normalize_audio_codec(getattr(task, "audio_codec", "auto"))
        has_sep_audio = (not is_audio) and len(stream_items) >= 2 and audio_codec != "skip"
        expect_audio = is_audio or (
            audio_codec != "skip" and (has_sep_audio or any(item.get("has_audio") for item in stream_items))
        )
        if end_sec == float("inf"):
            clip_duration = (float(total_duration) - start_sec) if (total_duration and float(total_duration) > start_sec) else 0.0
        else:
            clip_duration = max(0.1, end_sec - start_sec)

        direct_profiles = self._build_range_merge_profiles(
            final_out_path=final_out_path,
            is_audio=is_audio,
            format_code=task.format_code,
            expect_audio=expect_audio,
            stream_items=stream_items,
            audio_codec=audio_codec,
        )

        last_err = byte_err or ""
        hybrid_local_parts: list[Path] = []
        # If mixed (e.g. one m3u8 stream + one https fMP4/WebM stream), pre-fetch the HTTP stream by byte-range
        # so FFmpeg never stalls draining dozens of MB over HTTP while seeking the m3u8 stream.
        resolved_inputs: list[tuple[Optional[Path], float, dict]] = []
        try:
            for h_idx, item in enumerate(stream_items):
                s_url = item["url"]
                proto = item.get("protocol", "")
                is_hls_item = "m3u8" in proto or ".m3u8" in s_url.lower()
                local_p: Optional[Path] = None
                local_ss = start_sec
                if (not is_hls_item) and s_url.lower().startswith(("http://", "https://")):
                    probed = probe_remote_segment(
                        s_url,
                        item["headers"],
                        start_sec=start_sec,
                        end_sec=end_sec,
                        known_size=int(item.get("filesize") or 0),
                        timeout=15.0,
                        proxy=proxy,
                    )
                    if probed is not None:
                        seg_r, _ = probed
                        p_ext = ".webm" if ("webm" in (item.get("ext") or "") or seg_r.patched_header[:4] == b"\x1a\x45\xdf\xa3") else ".mp4"
                        cand_p = final_out_path.with_name(f"{final_out_path.stem}.hseg{h_idx}{p_ext}")
                        cand_p.unlink(missing_ok=True)
                        try:
                            if download_segment_to_file(
                                url=s_url,
                                headers=item["headers"],
                                seg_range=seg_r,
                                out_path=cand_p,
                                is_cancelled=lambda: get_control_state() == "CANCEL",
                                is_paused=lambda: get_control_state() == "PAUSE",
                                timeout=20.0,
                                proxy=proxy,
                            ):
                                local_p = cand_p
                                local_ss = max(0.0, start_sec - seg_r.seg_start_time)
                                hybrid_local_parts.append(cand_p)
                        except InterruptedError:
                            ctrl = get_control_state()
                            if ctrl == "PAUSE":
                                raise _DownloadPausedException("User paused")
                            raise yt_dlp.utils.DownloadCancelled("User cancelled")
                        except RangeHttpAuthError:
                            cand_p.unlink(missing_ok=True)
                            raise
                        except Exception as h_exc:
                            cand_p.unlink(missing_ok=True)
                            logger.debug("Hybrid pre-fetch skipped for stream %d (%s)", h_idx, h_exc)
                resolved_inputs.append((local_p, local_ss, item))

            for attempt_idx, (out_candidate, codec_args, profile_label) in enumerate(direct_profiles):
                temp_path = out_candidate.with_name(f"{out_candidate.stem}.range_part{out_candidate.suffix}")

                temp_path.unlink(missing_ok=True)
                cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-progress", "pipe:1", "-nostats"]
                for local_p, local_ss, item in resolved_inputs:
                    if local_p is not None:
                        cmd.extend(["-ss", f"{local_ss:.3f}", "-i", str(local_p)])
                    else:
                        s_url = item["url"]
                        s_hdrs = item["headers"]
                        if s_url.startswith(("http://", "https://")):
                            cmd.extend(["-rw_timeout", "15000000"])
                        ua, raw_hdrs = self._split_ffmpeg_headers(s_hdrs)
                        if ua:
                            cmd.extend(["-user_agent", ua])
                        if raw_hdrs:
                            cmd.extend(["-headers", raw_hdrs])
                        cmd.extend(["-ss", f"{start_sec:.3f}", "-i", s_url])

                if has_sep_audio:
                    cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
                if clip_duration > 0 and end_sec < float("inf"):
                    cmd.extend(["-t", f"{clip_duration:.3f}"])
                cmd.extend(codec_args)
                cmd.append(str(temp_path))

                task.status = DownloadStatus.DOWNLOADING
                task.progress = 0.0
                task.speed_text = "Урсгал бэлтгэж байна..."
                task.eta_text = "—"
                progress_cb(task)

                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_no_window_flags(),
                )
                assert proc.stdout is not None

                first_frame_event = threading.Event()
                stall_triggered = [False]

                def _stall_watchdog():
                    # Guard against unseekable HTTP servers draining dozens of MB before emitting frames
                    if not first_frame_event.wait(timeout=25.0):
                        if proc.poll() is None:
                            stall_triggered[0] = True
                            try:
                                proc.terminate()
                            except Exception:
                                pass

                wd_thread = threading.Thread(target=_stall_watchdog, daemon=True)
                wd_thread.start()

                last_emit = 0.0
                last_size = 0
                last_speed_t = time.monotonic()
                current_elapsed = 0.0
                current_size = 0
                current_speed_str = ""
                current_bps = 0.0
                last_lines: list[str] = []

                for line in proc.stdout:
                    ctrl = get_control_state()
                    if ctrl == "CANCEL":
                        first_frame_event.set()
                        proc.terminate()
                        proc.wait(timeout=3)
                        temp_path.unlink(missing_ok=True)
                        raise yt_dlp.utils.DownloadCancelled("User cancelled")
                    if ctrl == "PAUSE":
                        first_frame_event.set()
                        proc.terminate()
                        proc.wait(timeout=3)
                        temp_path.unlink(missing_ok=True)
                        raise _DownloadPausedException("User paused")

                    s = line.strip()
                    if s:
                        last_lines.append(s)
                        if len(last_lines) > 15:
                            last_lines.pop(0)

                    if s.startswith("out_time_us="):
                        val = s.split("=", 1)[1].strip()
                        if val.lstrip("-").isdigit():
                            current_elapsed = max(0.0, int(val) / 1_000_000.0)
                            if current_elapsed > 0:
                                first_frame_event.set()
                    elif s.startswith("out_time="):
                        tc = parse_timecode(s.split("=", 1)[1].strip())
                        if tc is not None:
                            current_elapsed = max(0.0, tc)
                            if current_elapsed > 0:
                                first_frame_event.set()
                    elif "time=" in s and not s.startswith("out_time"):
                        m_t = re.search(r"time=(\d+:\d+:\d+(?:\.\d+)?)", s)
                        if m_t:
                            tc = parse_timecode(m_t.group(1))
                            if tc is not None:
                                current_elapsed = max(0.0, tc)
                                if current_elapsed > 0:
                                    first_frame_event.set()
                    elif s.startswith("total_size="):
                        val = s.split("=", 1)[1].strip()
                        if val.isdigit():
                            current_size = int(val)
                            if current_size > 0:
                                first_frame_event.set()
                    elif s.startswith("speed="):
                        current_speed_str = s.split("=", 1)[1].strip()

                    now = time.monotonic()
                    if s.startswith("progress=") and (now - last_emit >= 0.20 or s == "progress=end"):
                        first_frame_event.set()
                        dt = max(0.05, now - last_speed_t)
                        if current_size > last_size:
                            current_bps = (current_size - last_size) / dt
                            last_size = current_size
                            last_speed_t = now

                        if clip_duration > 0:
                            pct = min(99.5, round((current_elapsed / clip_duration) * 100.0, 1))
                            task.progress = pct
                            if current_elapsed > 0.2:
                                speed_x = 1.0
                                m_x = re.search(r"([\d.]+)x", current_speed_str or "")
                                if m_x:
                                    try:
                                        speed_x = max(0.1, float(m_x.group(1)))
                                    except ValueError:
                                        speed_x = 1.0
                                rem_media = max(0.0, clip_duration - current_elapsed)
                                task.eta_text = _format_duration(rem_media / speed_x)

                        task.downloaded_bytes = current_size
                        if current_bps > 0:
                            task.speed_bps = current_bps
                            spd_label = f"{_format_bytes(current_bps)}/s"
                            if current_speed_str and current_speed_str != "N/A":
                                spd_label = f"{spd_label} ({current_speed_str})"
                            task.speed_text = spd_label
                        elif current_speed_str and current_speed_str != "N/A":
                            task.speed_text = f"Татаж байна ({current_speed_str})"
                        else:
                            task.speed_text = "Хэсэг татаж байна..."

                        last_emit = now
                        progress_cb(task)

                first_frame_event.set()
                rc = proc.wait()
                if rc == 0 and temp_path.exists() and temp_path.stat().st_size > 0:
                    out_meta = probe_media(str(temp_path))
                    if expect_audio and not self._is_valid_audio_codec(out_meta.get("acodec")):
                        last_err = (
                            f"FFmpeg direct seek ({profile_label}) гаралтын файлд аудио урсгал оруулсангүй "
                            f"(vcodec={out_meta.get('vcodec')}, acodec={out_meta.get('acodec')})."
                        )
                        logger.warning("%s", last_err)
                        temp_path.unlink(missing_ok=True)
                        if attempt_idx + 1 < len(direct_profiles):
                            continue
                        return False, last_err

                    os.replace(temp_path, out_candidate)
                    task.file_path = str(out_candidate)
                    task.title = out_candidate.stem
                    if current_size > 0:
                        task.total_bytes = current_size
                        task.downloaded_bytes = current_size
                    return True, ""

                temp_path.unlink(missing_ok=True)
                if stall_triggered[0]:
                    last_err = "FFmpeg seek хугацаа хэтэрсэн тул fallback зам руу шилжлээ."
                    return False, last_err
                else:
                    last_err = " | ".join(last_lines[-4:]) or f"FFmpeg exit code {rc}"
                logger.warning("FFmpeg direct range attempt #%d (%s) failed rc=%s: %s", attempt_idx, profile_label, rc, last_err)
                if attempt_idx + 1 < len(direct_profiles):
                    continue
                return False, last_err

            return False, last_err
        finally:
            for hp in hybrid_local_parts:
                try:
                    hp.unlink(missing_ok=True)
                except OSError:
                    pass

    _MP4_SAFE_ACODECS = frozenset({"aac", "mp3", "ac3", "eac3", "alac"})

    def _ensure_mp4_compatible_audio(
        self,
        file_path: Path,
        progress_cb: Optional[Callable[[DownloadTask], None]] = None,
        task: Optional[DownloadTask] = None,
        get_control_state: Optional[Callable[[], str]] = None,
    ) -> bool:
        """Convert non-MP4-standard audio inside .mp4 to AAC cleanly (-c:v copy) without blocking pause/cancel."""
        if not self.has_ffmpeg or not file_path.exists() or file_path.suffix.lower() != ".mp4":
            return False
        meta = probe_media(str(file_path))
        acodec = str(meta.get("acodec") or "").strip().lower()
        if not self._is_valid_audio_codec(acodec):
            return False
        if acodec in self._MP4_SAFE_ACODECS or acodec.startswith("mp4a"):
            return False

        ffmpeg_exe = find_ffmpeg_exe()
        if not ffmpeg_exe:
            return False

        dur_sec = float(meta.get("duration_sec") or 0.0)
        aac_tmp = file_path.with_name(f"{file_path.stem}.aac_fix.mp4")
        aac_tmp.unlink(missing_ok=True)
        proc = subprocess.Popen(
            [
                ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error", "-progress", "pipe:1", "-nostats",
                "-i", str(file_path),
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart",
                "-avoid_negative_ts", "make_zero",
                str(aac_tmp),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=build_temp_env(get_task_temp_dir(file_path.parent, task.task_id if task else "aac_fix")),
            creationflags=_no_window_flags(),
        )
        assert proc.stdout is not None
        last_emit = 0.0
        for line in proc.stdout:
            if get_control_state:
                ctrl = get_control_state()
                if ctrl == "CANCEL":
                    proc.terminate()
                    proc.wait(timeout=3)
                    aac_tmp.unlink(missing_ok=True)
                    raise yt_dlp.utils.DownloadCancelled("User cancelled during audio fix")
                if ctrl == "PAUSE":
                    proc.terminate()
                    proc.wait(timeout=3)
                    aac_tmp.unlink(missing_ok=True)
                    raise _DownloadPausedException("User paused during audio fix")
            s = line.strip()
            now = time.monotonic()
            if task and progress_cb and s.startswith("out_time_us=") and dur_sec > 0 and (now - last_emit >= 0.25):
                val = s.split("=", 1)[1].strip()
                if val.lstrip("-").isdigit():
                    pct = min(99, max(0, int((max(0.0, int(val) / 1_000_000.0) / dur_sec) * 100)))
                    task.speed_text = f"Аудио нийцүүлж байна (AAC {pct}%)..."
                    task.eta_text = "—"
                    progress_cb(task)
                    last_emit = now

        rc = proc.wait()
        if rc == 0 and aac_tmp.exists() and aac_tmp.stat().st_size > 0:
            os.replace(aac_tmp, file_path)
            logger.info("Upgraded MP4 audio (%s -> aac) with -c:v copy: %s", acodec, file_path.name)
            return True
        aac_tmp.unlink(missing_ok=True)
        return False

    def _strip_audio_stream(self, file_path: Path) -> bool:
        """Drop audio tracks cleanly (-c:v copy -an) when user selected audio_codec='skip'."""
        if not self.has_ffmpeg or not file_path.exists():
            return False
        meta = probe_media(str(file_path))
        if not self._is_valid_audio_codec(meta.get("acodec")):
            return False
        ffmpeg_exe = find_ffmpeg_exe()
        if not ffmpeg_exe:
            return False
        tmp_path = file_path.with_name(f"{file_path.stem}.mute_fix{file_path.suffix}")
        tmp_path.unlink(missing_ok=True)
        cmd = [ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error", "-i", str(file_path), "-c:v", "copy", "-an"]
        if file_path.suffix.lower() == ".mp4":
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(str(tmp_path))
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_no_window_flags(),
        )
        if proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, file_path)
            logger.info("Stripped audio track (-an) for Skip mode: %s", file_path.name)
            return True
        tmp_path.unlink(missing_ok=True)
        return False

    _CODEC_DISPLAY_NAMES = {
        "h264": "H.264",
        "av1": "AV1",
        "vp9": "VP9",
    }

    @classmethod
    def _format_codec_badge(cls, actual_fam: Optional[str], requested_vc: str, raw_vcodec: str = "") -> tuple[str, str]:
        fam = (actual_fam or "").lower()
        label = cls._CODEC_DISPLAY_NAMES.get(fam) or (
            str(raw_vcodec or "").split(".")[0].upper() if str(raw_vcodec or "").lower() not in ("", "none", "—") else ""
        )
        if not label:
            return "", ""
        req = cls._normalize_video_codec(requested_vc)
        if req == "h264":
            badge = "[H.264]" if fam == "h264" else f"[{label} fallback]"
        else:
            badge = f"[{label}]"
        return label, badge

    def _apply_stream_metadata_from_info(self, task: DownloadTask, info_dict: Optional[dict]) -> None:
        if not isinstance(info_dict, dict):
            return
        if task.format_code in ("MP3", "MP3 HQ"):
            task.actual_vcodec = "MP3"
            task.codec_badge = "[MP3]"
            abr = float(info_dict.get("abr") or info_dict.get("tbr") or 0)
            if abr > 0:
                task.bitrate_text = f"{int(round(abr))}Kbps"
            return

        req_fmts = info_dict.get("requested_formats")
        vfmt = None
        if isinstance(req_fmts, (list, tuple)) and req_fmts:
            vfmt = next(
                (f for f in req_fmts if isinstance(f, dict) and str(f.get("vcodec") or "none").lower() not in ("", "none")),
                None,
            )
        if vfmt is None:
            vfmt = info_dict

        raw_vc = str(vfmt.get("vcodec") or "").strip()
        if raw_vc.lower() in ("", "none"):
            return

        fam = self._classify_vcodec_family(raw_vc)
        req_vc = self._normalize_video_codec(getattr(task, "video_codec", "auto"))
        label, badge = self._format_codec_badge(fam, req_vc, raw_vc)
        if label:
            task.actual_vcodec = label
        if badge:
            task.codec_badge = badge

        tier = self._classify_format_tier(vfmt)
        h = int(vfmt.get("height") or 0)
        if tier:
            task.resolution = f"{tier}p"
        elif h > 0:
            task.resolution = f"{h}p"

        fps = float(vfmt.get("fps") or 0)
        if fps > 0:
            task.fps = f"{int(round(fps))}fps"

        br = float(vfmt.get("vbr") or vfmt.get("tbr") or info_dict.get("tbr") or 0)
        if br >= 1000:
            task.bitrate_text = f"{br / 1000:.1f}Mbps"
        elif br > 0:
            task.bitrate_text = f"{int(round(br))}Kbps"

    def _sync_output_resolution_tag(self, task: DownloadTask) -> None:
        """Align filename [XXXp] badge, resolution, and actual codec/bitrate badge with the probed file."""
        if not task.file_path:
            return
        fp = Path(task.file_path)
        if not fp.exists() or not fp.is_file():
            return
        fsize = fp.stat().st_size
        if fsize > 0 and task.total_bytes <= 0:
            task.total_bytes = fsize
        meta = probe_media(fp)
        if task.format_code in ("MP3", "MP3 HQ"):
            task.actual_vcodec = "MP3"
            task.codec_badge = "[MP3]"
            if not task.bitrate_text and meta.get("ok") and float(meta.get("duration_sec") or 0) > 0 and fsize > 0:
                kbps = (fsize * 8.0) / (float(meta["duration_sec"]) * 1000.0)
                task.bitrate_text = f"{int(round(kbps))}Kbps"
            return
        if not meta.get("ok"):
            return

        raw_vc = str(meta.get("vcodec") or "").strip()
        fam = self._classify_vcodec_family(raw_vc)
        req_vc = self._normalize_video_codec(getattr(task, "video_codec", "auto"))
        label, badge = self._format_codec_badge(fam, req_vc, raw_vc)
        if label:
            task.actual_vcodec = label
        if badge:
            task.codec_badge = badge

        if not task.bitrate_text and float(meta.get("duration_sec") or 0) > 0 and fsize > 0:
            kbps = (fsize * 8.0) / (float(meta["duration_sec"]) * 1000.0)
            task.bitrate_text = f"{kbps / 1000.0:.1f}Mbps" if kbps >= 1000 else f"{int(round(kbps))}Kbps"

        w = int(meta.get("width") or 0)
        h = int(meta.get("height") or 0)
        if w <= 0 and h <= 0:
            return
        tier = self._classify_format_tier({"width": w, "height": h})
        actual_tag = f"{tier}p" if tier else f"{min(d for d in (w, h) if d > 0)}p"
        task.resolution = actual_tag

        req_fmt = (task.format_code or "").strip()
        req_token = f" [{req_fmt}]"
        if req_fmt.endswith("p") and actual_tag != req_fmt and req_token in fp.stem:
            new_stem = fp.stem.replace(req_token, f" [{actual_tag}]", 1)
            candidate = fp.with_name(f"{new_stem}{fp.suffix}")
            if candidate.exists() and candidate != fp:
                stamp = datetime.now().strftime("%H%M%S")
                candidate = fp.with_name(f"{new_stem}_{stamp}{fp.suffix}")
            try:
                os.replace(fp, candidate)
                logger.info(
                    "Task [%s] corrected resolution tag in filename: %s -> %s",
                    task.task_id,
                    fp.name,
                    candidate.name,
                )
                task.file_path = str(candidate)
                task.title = candidate.stem
                if getattr(task, "output_filename", ""):
                    task.output_filename = candidate.name
            except OSError as exc:
                logger.warning("Failed to rename mismatched resolution tag (%s): %s", fp.name, exc)

    def download(
        self,
        task: DownloadTask,
        progress_cb: Callable[[DownloadTask], None],
        get_control_state: Callable[[], str],
    ) -> DownloadTask:
        detected_by = getattr(task, "detected_by", "") or ""
        target_url, extra_headers = _normalize_stream_url(task.url, detected_by=detected_by)
        parsed_range = _parse_download_range(getattr(task, "time_range", "") or "")
        video_codec = self._normalize_video_codec(getattr(task, "video_codec", "auto"))
        audio_codec = self._normalize_audio_codec(getattr(task, "audio_codec", "auto"))
        video_format_id = str(getattr(task, "video_format_id", "") or "").strip()
        audio_format_id = str(getattr(task, "audio_format_id", "") or "").strip()
        logger.info(
            f"=== DOWNLOAD START [{task.task_id}] format={task.format_code} vcodec={video_codec} acodec={audio_codec} vfmt={video_format_id or '-'} afmt={audio_format_id or '-'} range={getattr(task, 'time_range', '')} url={target_url} ==="
        )
        save_dir = Path(task.save_dir or (Path.home() / "Downloads"))
        save_dir.mkdir(parents=True, exist_ok=True)
        task_tmp_dir = get_task_temp_dir(save_dir, task.task_id)

        range_tag = _format_range_tag(parsed_range[0], parsed_range[1]) if parsed_range is not None else ""
        page_title = getattr(task, "page_title", "") or ""
        output_filename = getattr(task, "output_filename", "") or ""
        outtmpl_str, resolved_base_name = _build_unique_outtmpl(
            save_dir,
            task.title,
            task.format_code,
            page_title=page_title,
            output_filename=output_filename,
            time_range_tag=range_tag,
        )
        has_explicit_filename = bool(sanitize_page_title(Path(output_filename).stem if output_filename else "") or sanitize_page_title(page_title))
        if resolved_base_name:
            task.title = resolved_base_name
            if has_explicit_filename:
                ext_suffix = (
                    ".mp3"
                    if (self.has_ffmpeg and task.format_code in ("MP3", "MP3 HQ"))
                    else (".mkv" if audio_codec == "opus" else ".mp4")
                )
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

                pct_val: Optional[float] = None
                if total > 0:
                    pct_val = round((downloaded / total) * 100, 1)
                else:
                    pct_str = _clean_ansi(str(d.get("_percent_str") or "")).strip()
                    m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", pct_str)
                    if m_pct:
                        pct_val = min(99.9, max(0.0, float(m_pct.group(1))))

                spd_str = _clean_ansi(str(d.get("_speed_str") or "")).strip()
                if speed:
                    speed_disp = f"{_format_bytes(speed)}/s"
                elif spd_str and spd_str.lower() not in ("n/a", "unknown", "~"):
                    speed_disp = spd_str
                else:
                    speed_disp = "—"

                eta_str = _clean_ansi(str(d.get("_eta_str") or "")).strip()
                if eta is not None:
                    eta_disp = _format_duration(eta)
                elif eta_str and eta_str.lower() not in ("n/a", "unknown", "unknown eta"):
                    eta_disp = eta_str
                else:
                    eta_disp = "—"

                task.status = DownloadStatus.DOWNLOADING
                task.total_bytes = int(total)
                task.downloaded_bytes = int(downloaded)
                task.speed_bps = float(speed)
                task.speed_text = speed_disp
                task.eta_text = eta_disp
                if pct_val is not None:
                    task.progress = pct_val
                if not task.actual_vcodec and d.get("info_dict"):
                    self._apply_stream_metadata_from_info(task, d.get("info_dict"))
                if d.get("filename"):
                    fname = str(d["filename"])
                    if not _is_temp_stream_artifact(fname):
                        task.file_path = fname
                    clean_stem = _clean_stream_stem(fname)
                    cur_t = (task.title or "").strip()
                    if clean_stem and not clean_stem.lower().startswith("master"):
                        if not cur_t or cur_t.startswith("http") or cur_t.lower() in _GENERIC_TITLES:
                            task.title = clean_stem
                progress_cb(task)

            elif status == "finished":
                last_emit_time[0] = 0.0
                task.progress = 99.0
                task.speed_text = "Merge хийж байна..."
                task.eta_text = "00:00"
                if d.get("filename"):
                    fname = str(d["filename"])
                    if not _is_temp_stream_artifact(fname):
                        task.file_path = fname
                progress_cb(task)

        def pp_hook(d: dict):
            ctrl = get_control_state()
            if ctrl == "CANCEL":
                raise yt_dlp.utils.DownloadCancelled("User cancelled")
            if ctrl == "PAUSE":
                raise _DownloadPausedException("User paused")
            if d.get("status") == "started":
                task.status = DownloadStatus.MERGING
                task.progress = max(float(task.progress or 0.0), 99.0)
                task.speed_text = "Merge хийж байна..."
                task.eta_text = "00:00"
                progress_cb(task)
            elif d.get("status") == "finished":
                info_dict = d.get("info_dict") or {}
                self._apply_stream_metadata_from_info(task, info_dict)
                fp = str(info_dict.get("filepath") or "").strip()
                if fp and not _is_temp_stream_artifact(fp):
                    task.file_path = fp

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
                save_dir=save_dir,
                temp_dir=task_tmp_dir,
                pp_hook=pp_hook,
            )

            try:
                task.status = DownloadStatus.DOWNLOADING
                if parsed_range is not None:
                    task.speed_text = "Урсгал бэлтгэж байна..."
                    task.eta_text = "—"
                progress_cb(task)

                if parsed_range is not None and self.has_ffmpeg:
                    try:
                        probe_opts = {
                            k: v for k, v in opts.items()
                            if k not in (
                                "download_ranges",
                                "force_keyframes_at_cuts",
                                "postprocessors",
                                "progress_hooks",
                                "postprocessor_hooks",
                            )
                        }
                        proxy_url = opts.get("proxy")
                        for retry_round in range(2):
                            bypass_cache = retry_round > 0
                            probe_info, used_cache = self._extract_or_cache_info(
                                target_url,
                                probe_opts,
                                use_cookie=use_cookie,
                                bypass_cache=bypass_cache,
                            )
                            stream_items = self._extract_direct_range_streams(
                                probe_info,
                                task.format_code,
                                opts.get("http_headers") or {},
                                audio_codec=audio_codec,
                            )
                            if not stream_items:
                                break
                            total_dur = probe_info.get("duration") if isinstance(probe_info, dict) else None
                            exact_tag = _format_range_tag(parsed_range[0], parsed_range[1], total_dur)
                            ext_out = (
                                ".mp3"
                                if task.format_code in ("MP3", "MP3 HQ")
                                else (".mkv" if audio_codec == "opus" else ".mp4")
                            )
                            extracted_title = (
                                (probe_info.get("title") or "").strip()
                                if isinstance(probe_info, dict) and not has_explicit_filename
                                else ""
                            )
                            title_for_out = (
                                extracted_title
                                if extracted_title and extracted_title.lower() not in ("master", "index", "playlist")
                                else task.title
                            )
                            # Rebuild collision-free output path using resolved title + exact range tag
                            clean_tmplt, _ = _build_unique_outtmpl(
                                save_dir,
                                title_for_out,
                                task.format_code,
                                page_title=page_title,
                                output_filename=output_filename,
                                time_range_tag=exact_tag if exact_tag not in title_for_out else "",
                            )
                            direct_out = Path(clean_tmplt.replace(".%(ext)s", ext_out))
                            try:
                                range_ok, range_err = self._download_range_with_ffmpeg(
                                    task=task,
                                    stream_items=stream_items,
                                    final_out_path=direct_out,
                                    start_sec=parsed_range[0],
                                    end_sec=parsed_range[1],
                                    total_duration=total_dur,
                                    progress_cb=progress_cb,
                                    get_control_state=get_control_state,
                                    proxy=proxy_url,
                                )
                            except RangeHttpAuthError as auth_exc:
                                range_ok, range_err = False, str(auth_exc)
                                if used_cache and retry_round == 0:
                                    logger.warning(
                                        "Task [%s] cached URL rejected (%s); invalidating cache and re-extracting fresh URLs",
                                        task.task_id,
                                        auth_exc,
                                    )
                                    self._invalidate_extract_cache(target_url)
                                    continue
                            if range_ok:
                                self._sync_output_resolution_tag(task)
                                cleanup_task_temp_dir(save_dir, task.task_id)
                                task.status = DownloadStatus.COMPLETED
                                task.progress = 100.0
                                task.speed_bps = 0.0
                                task.speed_text = "Completed"
                                task.eta_text = "00:00"
                                task.error_message = ""
                                progress_cb(task)
                                return task
                            if (
                                used_cache
                                and retry_round == 0
                                and any(tok in (range_err or "").lower() for tok in ("403", "401", "410", "forbidden", "expired"))
                            ):
                                logger.warning(
                                    "Task [%s] cached range seek failed (%s); refreshing extract cache",
                                    task.task_id,
                                    range_err,
                                )
                                self._invalidate_extract_cache(target_url)
                                continue
                            if range_err:
                                last_error = range_err
                            logger.info(
                                "Task [%s] direct ffmpeg seek unavailable/failed (%s); falling back to yt-dlp download_ranges",
                                task.task_id,
                                range_err,
                            )
                            break
                    except (_DownloadPausedException, yt_dlp.utils.DownloadCancelled):
                        raise
                    except Exception as direct_exc:
                        last_error = _clean_ansi(str(direct_exc))
                        logger.warning(
                            "Task [%s] direct range probe/seek failed (%s); falling back to yt-dlp download_ranges",
                            task.task_id,
                            direct_exc,
                        )

                if parsed_range is not None and task.format_code not in ("MP3", "MP3 HQ"):
                    if video_format_id or audio_format_id or video_codec != "auto" or audio_codec not in ("auto", "aac"):
                        opts["format"] = self._build_format_string(
                            task.format_code,
                            premiere_h264=False,
                            prefer_seekable=True,
                            video_codec=video_codec,
                            audio_codec=audio_codec,
                            video_format_id=video_format_id,
                            audio_format_id=audio_format_id,
                        )
                    else:
                        hcap = (
                            f"[height<={task.format_code[:-1]}]"
                            if task.format_code in ("2160p", "1440p", "1080p", "720p", "480p", "360p")
                            else ""
                        )
                        opts["format"] = (
                            f"bv*{hcap}[protocol^=m3u8]+ba[protocol^=m3u8]/"
                            f"bv*{hcap}[protocol^=m3u8]+ba[ext=m4a]/"
                            f"b{hcap}[protocol^=m3u8]/"
                            f"bv*{hcap}+ba[acodec^=mp4a]/bv*{hcap}+ba[ext=m4a]/"
                            f"bv*{hcap}+ba/b{hcap}/bv*+ba/b"
                        )

                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(target_url, download=True)
                    if info:
                        self._apply_stream_metadata_from_info(task, info)
                        if not has_explicit_filename:
                            extracted = (info.get("title") or "").strip()
                            if extracted and extracted.lower() not in ("master", "index", "playlist"):
                                task.title = extracted
                        final_path = ydl.prepare_filename(info)
                        if self.has_ffmpeg and task.format_code in ("MP3", "MP3 HQ"):
                            final_path = str(Path(final_path).with_suffix(".mp3"))
                        elif audio_codec == "opus" and Path(final_path).with_suffix(".mkv").exists():
                            final_path = str(Path(final_path).with_suffix(".mkv"))
                        elif Path(final_path).with_suffix(".mp4").exists():
                            final_path = str(Path(final_path).with_suffix(".mp4"))
                        elif not Path(final_path).exists():
                            for cand_ext in (".mkv", ".webm", ".mov"):
                                cand = Path(final_path).with_suffix(cand_ext)
                                if cand.exists():
                                    final_path = str(cand)
                                    break
                        outtmpl_val = opts.get("outtmpl")
                        if isinstance(outtmpl_val, dict):
                            outtmpl_val = outtmpl_val.get("default", "")
                        if task.format_code not in ("MP3", "MP3 HQ") and not Path(final_path).exists() and str(outtmpl_val or "").endswith(".mp4"):
                            cand_out = Path(str(outtmpl_val))
                            final_path = str(cand_out if cand_out.is_absolute() else (save_dir / cand_out))
                        task.file_path = final_path
                        clean_final_stem = _clean_stream_stem(final_path)
                        if clean_final_stem:
                            task.title = clean_final_stem
                        if parsed_range is not None and Path(final_path).exists() and task.format_code not in ("MP3", "MP3 HQ"):
                            fb_meta = probe_media(final_path)
                            logger.info(
                                "Task [%s] yt-dlp fallback range output: file=%s vcodec=%s acodec=%s",
                                task.task_id,
                                Path(final_path).name,
                                fb_meta.get("vcodec"),
                                fb_meta.get("acodec"),
                            )
                            source_has_audio = any(
                                str(f.get("acodec") or "").lower() not in ("", "none")
                                or ("m3u8" in str(f.get("protocol") or "").lower() and str(f.get("vcodec") or "").lower() == "none")
                                for f in ([info] + list(info.get("formats") or []))
                            )
                            if audio_codec == "skip":
                                self._strip_audio_stream(Path(final_path))
                            else:
                                if source_has_audio and not self._is_valid_audio_codec(fb_meta.get("acodec")):
                                    raise RuntimeError(
                                        f"Хэсэгчилсэн таталтын гаралтын файлд аудио урсгал орсонгүй (vcodec={fb_meta.get('vcodec')}, acodec={fb_meta.get('acodec')})."
                                    )
                                self._ensure_mp4_compatible_audio(
                                    Path(final_path),
                                    progress_cb=progress_cb,
                                    task=task,
                                    get_control_state=get_control_state,
                                )

                need_h264_compat = (
                    bool(getattr(task, "premiere_h264", False))
                    and parsed_range is None
                    and task.format_code not in ("MP3", "MP3 HQ")
                    and task.file_path
                    and Path(task.file_path).exists()
                    and self.has_ffmpeg
                )
                if need_h264_compat:
                    probe = probe_media(task.file_path)
                    vcodec = probe.get("vcodec", "")
                    acodec = probe.get("acodec", "")
                    if probe.get("ok") and not is_premiere_compatible_codecs(vcodec, acodec):
                        logger.info(
                            "Task [%s] codecs (%s / %s) are not standard H.264/AAC; transcoding...",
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
                elif (
                    parsed_range is None
                    and task.format_code not in ("MP3", "MP3 HQ")
                    and task.file_path
                    and Path(task.file_path).exists()
                    and self.has_ffmpeg
                ):
                    if audio_codec == "skip":
                        self._strip_audio_stream(Path(task.file_path))
                    else:
                        self._ensure_mp4_compatible_audio(
                            Path(task.file_path),
                            progress_cb=progress_cb,
                            task=task,
                            get_control_state=get_control_state,
                        )

                self._sync_output_resolution_tag(task)
                cleanup_task_temp_dir(save_dir, task.task_id)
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
                cleanup_task_temp_dir(save_dir, task.task_id)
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

        cleanup_task_temp_dir(save_dir, task.task_id)
        task.status = DownloadStatus.FAILED
        task.speed_bps = 0.0
        task.speed_text = "Failed"
        task.eta_text = "—"
        task.error_message = last_error or "Таталт амжилтгүй боллоо."
        progress_cb(task)
        return task

    @staticmethod
    def _flatten_playlist_entries(entries: list, depth: int = 0, stats: Optional[dict] = None) -> list[dict]:
        """Collect flat video entries across playlists and YouTube channel tabs."""
        if stats is None:
            stats = {"raw_leaf_count": 0, "skipped_none": 0, "skipped_tab": 0}
        items: list[dict] = []
        for e in entries or []:
            if not isinstance(e, dict):
                stats["raw_leaf_count"] += 1
                stats["skipped_none"] += 1
                continue
            nested = e.get("entries")
            if nested is not None and not isinstance(nested, (str, bytes, dict)) and depth < 2:
                nested_list = list(nested)
                if nested_list:
                    items.extend(YtDlpEngine._flatten_playlist_entries(nested_list, depth + 1, stats=stats))
                    continue
            entry_type = str(e.get("_type") or "").lower()
            ie_key = str(e.get("ie_key") or "").lower()
            e_url = str(e.get("url") or e.get("webpage_url") or "")
            if entry_type == "playlist" or ie_key == "youtubetab":
                stats["skipped_tab"] += 1
                continue
            if entry_type == "url" and re.search(
                r"/(videos|shorts|streams|live|playlists|featured|community|about)(?:\?|#|$)",
                e_url,
                re.IGNORECASE,
            ):
                stats["skipped_tab"] += 1
                continue
            stats["raw_leaf_count"] += 1
            items.append(e)
        return items

    @staticmethod
    def _is_unavailable_playlist_entry(e: dict) -> bool:
        title = str(e.get("title") or "").strip().lower()
        availability = str(e.get("availability") or "").strip().lower()
        if title in (
            "[private video]",
            "[deleted video]",
            "[unavailable video]",
            "private video",
            "deleted video",
        ):
            return True
        if availability in ("private", "premium_only", "subscriber_only", "needs_auth"):
            return True
        return False

    @staticmethod
    def _detect_mix_radio(url: str, info: Optional[dict] = None) -> bool:
        if re.search(r"[?&]list=RD", url or "", re.IGNORECASE) or "start_radio=1" in (url or "").lower():
            return True
        if isinstance(info, dict):
            pl_id = str(info.get("id") or "").upper()
            if pl_id.startswith("RD"):
                return True
        return False

    @staticmethod
    def _find_channel_videos_tab(entries: list, original_url: str) -> Optional[str]:
        for e in entries or []:
            if not isinstance(e, dict):
                continue
            u = str(e.get("url") or e.get("webpage_url") or "")
            if "/videos" in u.lower():
                return u
        try:
            p = urlparse(original_url)
            host = (p.netloc or "").lower()
            path = (p.path or "").rstrip("/")
            if ("youtube.com" in host or "youtu.be" in host) and "list=" not in (p.query or ""):
                if re.match(r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)$", path, re.IGNORECASE):
                    return f"{p.scheme}://{p.netloc}{path}/videos"
        except Exception:
            pass
        return None

    def extract_playlist(self, url: str) -> dict:
        target_url = normalize_input_url(url)
        playlist_limit = 300
        is_mix_radio = self._detect_mix_radio(target_url, None)
        logger.info("=== PLAYLIST EXTRACT START: %s (mix_radio=%s, limit=%d) ===", target_url, is_mix_radio, playlist_limit)
        opts = self._base_opts(strategy_idx=0, use_cookies=bool(self.browser_for_cookies), url=target_url)
        opts["extract_flat"] = "in_playlist"
        opts["noplaylist"] = False
        opts["ignoreerrors"] = True
        opts["playlistend"] = playlist_limit
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target_url, download=False)
                if not info:
                    logger.warning("=== PLAYLIST EXTRACT EMPTY: %s ===", target_url)
                    return {"ok": False, "error": "Жагсаалт эсвэл сувгийн мэдээлэл олдсонгүй."}

                flat_stats = {"raw_leaf_count": 0, "skipped_none": 0, "skipped_tab": 0}
                raw_entries = list(info.get("entries") or [])
                flat_entries = self._flatten_playlist_entries(raw_entries, stats=flat_stats)
                if not flat_entries and raw_entries:
                    tab_url = self._find_channel_videos_tab(raw_entries, target_url)
                    if tab_url and tab_url != target_url:
                        logger.info(f"Channel root redirected to videos tab: {tab_url}")
                        sub_info = ydl.extract_info(tab_url, download=False)
                        if sub_info:
                            info = sub_info
                            flat_stats = {"raw_leaf_count": 0, "skipped_none": 0, "skipped_tab": 0}
                            raw_entries = list(sub_info.get("entries") or [])
                            flat_entries = self._flatten_playlist_entries(raw_entries, stats=flat_stats)

                is_mix_radio = self._detect_mix_radio(target_url, info)
                raw_reported = info.get("playlist_count")
                try:
                    reported_total = int(raw_reported) if raw_reported is not None else None
                except Exception:
                    reported_total = None

                platform_name = (info.get("extractor_key") or "YOUTUBE").upper().replace("TAB", "") or "YOUTUBE"
                videos = []
                seen_keys: set[str] = set()
                skipped_unavailable = 0
                skipped_no_url = 0
                skipped_duplicate = 0

                for idx, e in enumerate(flat_entries, 1):
                    if self._is_unavailable_playlist_entry(e):
                        skipped_unavailable += 1
                        continue
                    vid_url = str(e.get("webpage_url") or e.get("url") or "").strip()
                    vid_id = str(e.get("id") or "").strip()
                    if vid_id and not vid_url.startswith("http"):
                        vid_url = f"https://www.youtube.com/watch?v={vid_id}"
                    if not vid_url:
                        skipped_no_url += 1
                        continue
                    dedup_key = f"id:{vid_id}" if vid_id else f"url:{vid_url}"
                    if dedup_key in seen_keys:
                        skipped_duplicate += 1
                        continue
                    seen_keys.add(dedup_key)

                    title = str(e.get("title") or "").strip()
                    videos.append({
                        "index": len(videos) + 1,
                        "id": vid_id,
                        "title": title or f"Video #{idx}",
                        "duration": _format_duration(e.get("duration")),
                        "url": vid_url,
                        "platform": platform_name,
                    })

                active_count = len(videos)
                raw_count = max(flat_stats["raw_leaf_count"], len(flat_entries))
                skipped_unavail_total = flat_stats["skipped_none"] + skipped_unavailable
                effective_expected = reported_total if (reported_total is not None and reported_total > raw_count) else raw_count
                unreturned_count = max(0, (reported_total - raw_count) if reported_total is not None else 0)
                capped_by_limit = bool(
                    len(raw_entries) >= playlist_limit
                    or (reported_total is not None and reported_total > playlist_limit)
                )

                stats = {
                    "active_count": active_count,
                    "raw_count": raw_count,
                    "reported_total": reported_total,
                    "expected_total": effective_expected,
                    "skipped_unavailable": skipped_unavail_total,
                    "skipped_no_url": skipped_no_url,
                    "skipped_duplicate": skipped_duplicate,
                    "skipped_tab": flat_stats["skipped_tab"],
                    "unreturned_count": unreturned_count,
                    "is_mix_radio": is_mix_radio,
                    "capped_by_limit": capped_by_limit,
                    "playlist_limit": playlist_limit,
                }
                pl_title = info.get("title") or info.get("channel") or "Playlist"
                logger.info(
                    "=== PLAYLIST EXTRACT SUMMARY: title=%r raw_entries=%d raw_leaf=%d reported_total=%s -> "
                    "kept=%d | filtered: unavail_or_deleted=%d no_url=%d duplicate=%d tab_or_sub=%d "
                    "unreturned=%d limit_capped=%s(limit=%d) mix_radio=%s ===",
                    pl_title,
                    len(raw_entries),
                    raw_count,
                    reported_total,
                    active_count,
                    skipped_unavail_total,
                    skipped_no_url,
                    skipped_duplicate,
                    flat_stats["skipped_tab"],
                    unreturned_count,
                    capped_by_limit,
                    playlist_limit,
                    is_mix_radio,
                )
                return {
                    "ok": True,
                    "playlist_title": pl_title,
                    "platform": platform_name,
                    "videos": videos,
                    "stats": stats,
                }
        except Exception as e:
            err = _clean_ansi(str(e))
            logger.error(f"Playlist extract error: {err}")
            return {"ok": False, "error": err}