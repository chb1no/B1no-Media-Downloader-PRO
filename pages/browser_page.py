import json
import logging
import os
import re
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
)

from app.task_manager import TaskManager
from core.engines.ytdlp_engine import sanitize_page_title
from core.models import DownloadTask
from database.db_manager import DatabaseManager
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, ORANGE, RED, TEXT
from widgets.neon_widgets import NeonCard

logger = logging.getLogger("B1noApp")

BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 17890
SEGMENT_FILTER_RE = re.compile(r"(init-|fragment-)", re.IGNORECASE)
AD_FILTER_RE = re.compile(
    r"(?:promo|bpromo|banner|trailer|(?:^|[\/_\-.?&])ads?(?:[\/_\-.?&=0-9]|$))",
    re.IGNORECASE,
)


def _canonical_stream_key(raw_url: str) -> str:
    """Normalize a stream URL to its base path (preserving IDs on generic endpoints) for deduplication."""
    s = (raw_url or "").strip()
    if not s:
        return ""
    try:
        parsed = urlparse(s)
        path_lower = (parsed.path or "").lower()
        base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if path_lower.endswith(("/videoplayback", ".php")):
            qs = parse_qs(parsed.query)
            kept = [f"{k}={qs[k][0]}" for k in ("id", "v", "file", "data", "itag") if k in qs and qs[k]]
            if kept:
                return f"{base}?{'&'.join(kept)}"
        return base
    except Exception:
        return s.split("?", 1)[0].split("#", 1)[0]


def _playlist_path_key(raw_url: str) -> str:
    """Return normalized URL path to detect duplicate playlists across different CDN tokens/hosts."""
    s = (raw_url or "").strip()
    if not s:
        return ""
    try:
        return (urlparse(s).path or "").lower().rstrip("/")
    except Exception:
        return ""


def _resolve_base_dir() -> Path:
    is_compiled = getattr(sys, "frozen", False) or ("__compiled__" in globals())
    if is_compiled:
        return Path(os.path.abspath(sys.argv[0])).parent
    return Path(__file__).resolve().parents[1]


def _resolve_extension_dir() -> Path:
    base = _resolve_base_dir()
    candidate = base / "browser_extension"
    if candidate.exists():
        return candidate
    fallback = Path(__file__).resolve().parents[1] / "browser_extension"
    return fallback if fallback.exists() else candidate


class _BridgeSignals(QObject):
    captured = Signal(dict)


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"
    daemon_threads = True


def _make_handler(signals: _BridgeSignals):
    class _CaptureRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            logger.debug("[HTTP Bridge] %s - %s", self.address_string(), fmt % args)

        def _send_cors_headers(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send_json(self, code: int, payload: dict):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/api/health", "/api/status"):
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "B1no Media Downloader Bridge",
                        "host": BRIDGE_HOST,
                        "port": BRIDGE_PORT,
                    },
                )
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            if path != "/api/capture":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0

            raw = self.rfile.read(max(0, min(length, 2 * 1024 * 1024)))
            try:
                data = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                self._send_json(400, {"ok": False, "error": "Invalid JSON payload"})
                return

            if not isinstance(data, dict):
                self._send_json(400, {"ok": False, "error": "JSON body must be an object"})
                return

            url = str(data.get("url") or "").strip()
            stream_url = str(data.get("stream_url") or "").strip()
            if not url and not stream_url:
                self._send_json(400, {"ok": False, "error": "Missing url or stream_url"})
                return

            target = stream_url or url
            if SEGMENT_FILTER_RE.search(target):
                logger.debug("[BRIDGE IGNORED SEGMENT] %s", target)
                self._send_json(200, {"ok": True, "status": "ignored_segment"})
                return

            is_drm = bool(data.get("is_drm")) or ("cenc" in target.lower())
            is_ad = bool(data.get("is_ad")) or bool(AD_FILTER_RE.search(target))
            lower_target = target.lower()
            is_master = (not is_ad and not is_drm) and (
                bool(data.get("is_master"))
                or "master.txt" in lower_target
                or "index.m3u8" in lower_target
            )
            try:
                duration_sec = int(data.get("duration_sec") or 0)
            except (TypeError, ValueError):
                duration_sec = 0

            raw_title = str(data.get("title") or "").strip()
            raw_page_title = str(data.get("page_title") or "").strip()
            clean_title = sanitize_page_title(raw_page_title or raw_title)
            output_filename = f"{clean_title}.mp4" if clean_title else ""

            payload = {
                "url": url,
                "stream_url": stream_url,
                "title": clean_title or raw_title,
                "page_title": raw_page_title,
                "output_filename": output_filename,
                "cookies": str(data.get("cookies") or "").strip(),
                "referer": str(data.get("referer") or "").strip(),
                "origin": str(data.get("origin") or "").strip(),
                "user_agent": str(data.get("userAgent") or data.get("user_agent") or "").strip(),
                "detected_by": str(data.get("detected_by") or "").strip(),
                "is_drm": is_drm,
                "is_ad": is_ad,
                "is_master": is_master,
                "quality": str(data.get("quality") or "").strip(),
                "duration_sec": duration_sec,
                "duration_text": str(data.get("duration_text") or "").strip(),
                "captured_at": datetime.now().strftime("%H:%M:%S"),
            }
            logger.info(
                "[BRIDGE CAPTURED] title=%r master=%s quality=%r dur=%r ad=%s drm=%s stream_url=%s",
                payload["title"],
                payload["is_master"],
                payload["quality"],
                payload["duration_text"],
                payload["is_ad"],
                payload["is_drm"],
                payload["stream_url"],
            )
            signals.captured.emit(payload)
            self._send_json(200, {"ok": True, "status": "captured"})

    return _CaptureRequestHandler


class _LocalCaptureBridge:
    """Lightweight ThreadingHTTPServer listening on 127.0.0.1:17890 for extension captures."""

    def __init__(self, host: str = BRIDGE_HOST, port: int = BRIDGE_PORT):
        self.host = host
        self.port = port
        self.signals = _BridgeSignals()
        self._server: _ReusableThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.is_running = False
        self.last_error = ""

    def start(self) -> bool:
        if self.is_running:
            return True
        try:
            handler_cls = _make_handler(self.signals)
            self._server = _ReusableThreadingHTTPServer((self.host, self.port), handler_cls)
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="B1noHttpBridge",
                daemon=True,
            )
            self._thread.start()
            self.is_running = True
            self.last_error = ""
            logger.info("Local HTTP bridge listening on http://%s:%d", self.host, self.port)
            return True
        except Exception as exc:
            self.is_running = False
            self.last_error = str(exc)
            logger.exception("Failed to start local HTTP bridge on %s:%d", self.host, self.port)
            return False

    def stop(self):
        srv = self._server
        self._server = None
        self.is_running = False
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
                logger.info("Local HTTP bridge stopped")
            except Exception:
                logger.exception("Error stopping local HTTP bridge")


class _CapturedItemCard(CardWidget):
    """Fluent 2 feed row for a captured video stream or page link from the browser extension."""

    def __init__(self, item: dict, on_download, on_copy, on_open_page, parent=None):
        super().__init__(parent)
        self.item = item
        self.setBorderRadius(10)
        self.setClickEnabled(False)

        target_url = item.get("stream_url") or item.get("url") or ""
        page_url = item.get("url") or ""
        referer = item.get("referer") or ""
        title = item.get("title") or target_url or "Captured Media"
        captured_at = item.get("captured_at") or ""

        lower = target_url.lower()
        detected_by = (item.get("detected_by") or "").lower()
        is_ad = bool(item.get("is_ad")) or bool(AD_FILTER_RE.search(target_url))
        is_drm = bool(item.get("is_drm")) or ("cenc" in lower)
        is_dash = not is_drm and not is_ad and (
            ".mpd" in lower
            or "manifest.mpd" in lower
            or "mpegdash" in detected_by
            or "dash+xml" in detected_by
        )
        is_hls = not is_drm and not is_ad and not is_dash and (
            ".m3u8" in lower
            or "/hls/" in lower
            or "master.txt" in lower
            or "mpegurl" in detected_by
            or "hls-hook" in detected_by
        )
        is_master = not is_drm and not is_ad and not is_dash and (
            bool(item.get("is_master"))
            or "master.txt" in lower
            or "index.m3u8" in lower
        )
        quality = (item.get("quality") or "").strip()
        duration_text = (item.get("duration_text") or "").strip()

        if is_ad:
            kind, kind_col = "PROMO / AD", MUTED
            badge_bg = "rgba(156, 163, 175, 22)"
            badge_border = "rgba(156, 163, 175, 70)"
        elif is_drm:
            kind, kind_col = "DRM", RED
            badge_bg = "rgba(248, 113, 113, 36)"
            badge_border = "rgba(248, 113, 113, 150)"
        elif is_master:
            parts = ["HLS MASTER"]
            if quality:
                parts.append(quality)
            if duration_text:
                parts.append(duration_text)
            kind, kind_col = " • ".join(parts), GREEN
            badge_bg = "rgba(52, 211, 153, 38)"
            badge_border = "rgba(52, 211, 153, 150)"
        elif is_dash:
            kind, kind_col = "DASH", ORANGE
            badge_bg = "rgba(251, 191, 36, 36)"
            badge_border = "rgba(251, 191, 36, 145)"
        elif is_hls:
            parts = ["HLS"]
            if duration_text:
                parts.append(duration_text)
            kind, kind_col = " • ".join(parts), CYAN
            badge_bg = "rgba(0, 120, 212, 65)"
            badge_border = "rgba(76, 194, 255, 145)"
        elif ".mp4" in lower or "video/mp4" in detected_by:
            kind, kind_col = "MP4", GREEN
            badge_bg = "rgba(52, 211, 153, 24)"
            badge_border = "rgba(52, 211, 153, 95)"
        else:
            kind, kind_col = "PAGE", MUTED
            badge_bg = "rgba(255, 255, 255, 10)"
            badge_border = "rgba(255, 255, 255, 22)"

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)

        badge = QLabel(kind, self)
        badge.setAlignment(Qt.AlignCenter)
        badge.setMinimumWidth(84)
        badge.setFixedHeight(26)
        badge.setStyleSheet(
            f"color:{kind_col};background:{badge_bg};"
            f"border:1px solid {badge_border};border-radius:6px;"
            f"padding:0 10px;font-family:'{FONT_UI}';font-size:11px;font-weight:700;"
        )

        info = QVBoxLayout()
        info.setSpacing(3)
        short_title = title if len(title) <= 78 else title[:75] + "..."
        t_lbl = StrongBodyLabel(short_title, self)
        if is_ad:
            t_lbl.setStyleSheet(f"color:{MUTED};background:transparent;")

        short_target = target_url if len(target_url) <= 105 else target_url[:102] + "..."
        u_lbl = CaptionLabel(short_target, self)
        u_lbl.setStyleSheet(f"color:{MUTED if is_ad else CYAN};font-size:12px;background:transparent;")

        meta_parts = []
        if captured_at:
            meta_parts.append(f"Time: {captured_at}")
        if referer:
            short_ref = referer if len(referer) <= 55 else referer[:52] + "..."
            meta_parts.append(f"Referer: {short_ref}")
        elif page_url and page_url != target_url:
            short_pg = page_url if len(page_url) <= 55 else page_url[:52] + "..."
            meta_parts.append(f"Page: {short_pg}")
        if item.get("detected_by"):
            meta_parts.append(f"Via: {item['detected_by']}")
        if item.get("cookies"):
            meta_parts.append("Cookies: attached")

        m_lbl = CaptionLabel("   •   ".join(meta_parts) if meta_parts else "Source: Browser Extension", self)
        m_lbl.setStyleSheet(f"color:{MUTED};font-size:11px;background:transparent;")

        info.addWidget(t_lbl)
        info.addWidget(u_lbl)
        info.addWidget(m_lbl)

        btn_copy = ToolButton(FIF.COPY, self)
        btn_copy.setToolTip("Линк хуулах")
        btn_copy.setCursor(Qt.PointingHandCursor)
        btn_copy.setFixedSize(32, 32)
        btn_copy.clicked.connect(lambda: on_copy(target_url))

        btn_page = ToolButton(FIF.GLOBE, self)
        btn_page.setToolTip("Хөтөч дээр нээх")
        btn_page.setCursor(Qt.PointingHandCursor)
        btn_page.setFixedSize(32, 32)
        btn_page.clicked.connect(lambda: on_open_page(page_url or target_url))

        btn_dl = PrimaryPushButton(FIF.DOWNLOAD, "DRM хамгаалалттай" if is_drm else "Download", self)
        btn_dl.setFixedHeight(32)
        if is_drm:
            btn_dl.setEnabled(False)
            btn_dl.setToolTip("DRM (CENC / ContentProtection) хамгаалалттай тул татах боломжгүй")
        else:
            btn_dl.setCursor(Qt.PointingHandCursor)
            btn_dl.clicked.connect(lambda: on_download(item))

        lay.addWidget(badge)
        lay.addLayout(info, 1)
        lay.addWidget(btn_copy)
        lay.addWidget(btn_page)
        lay.addWidget(btn_dl)


class BrowserPage(QWidget):
    """Browser Companion & Extension Bridge page powered by ThreadingHTTPServer (127.0.0.1:17890)."""

    DEFAULT_URL = "https://lolokino.buzz"

    def __init__(self, task_manager: TaskManager, db: DatabaseManager):
        super().__init__()
        self.task_manager = task_manager
        self.db = db
        self.captured_items: list[dict] = []
        self._seen_urls: set[str] = set()

        self.bridge = _LocalCaptureBridge(BRIDGE_HOST, BRIDGE_PORT)
        self.bridge.signals.captured.connect(
            self._on_bridge_captured, Qt.ConnectionType.QueuedConnection
        )
        self.bridge.start()
        self.destroyed.connect(self._stop_bridge)

        self._build()
        self._update_bridge_indicator()

    def _stop_bridge(self, *_args):
        self.bridge.stop()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # 1. Local Bridge & Extension Guide Card
        guide_card = NeonCard(12, glow=True)
        gl = QVBoxLayout(guide_card)
        gl.setContentsMargins(20, 16, 20, 16)
        gl.setSpacing(12)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)

        ext_ico = IconWidget(FIF.GLOBE, guide_card)
        ext_ico.setFixedSize(20, 20)
        title_lbl = SubtitleLabel("Browser Companion & Extension Bridge")

        self.bridge_status_lbl = QLabel()
        self.bridge_status_lbl.setAlignment(Qt.AlignCenter)
        self.bridge_status_lbl.setFixedHeight(26)

        self.btn_open_ext = PrimaryPushButton(FIF.FOLDER, "Open browser_extension/ Folder")
        self.btn_open_ext.setCursor(Qt.PointingHandCursor)
        self.btn_open_ext.setFixedHeight(34)
        self.btn_open_ext.clicked.connect(self._open_extension_folder)

        hdr_row.addWidget(ext_ico)
        hdr_row.addWidget(title_lbl)
        hdr_row.addSpacing(8)
        hdr_row.addWidget(self.bridge_status_lbl)
        hdr_row.addStretch()
        hdr_row.addWidget(self.btn_open_ext)
        gl.addLayout(hdr_row)

        guide_box = QWidget(guide_card)
        guide_box.setStyleSheet(
            "background: rgba(255, 255, 255, 7);"
            "border: 1px solid rgba(255, 255, 255, 14);"
            "border-radius: 8px;"
        )
        gbl = QVBoxLayout(guide_box)
        gbl.setContentsMargins(14, 10, 14, 10)
        gbl.setSpacing(4)

        steps_lbl = BodyLabel(
            "1. Chrome / Edge хөтөч дээр chrome://extensions (эсвэл edge://extensions) нээгээд Developer mode-г асаана уу.\n"
            "2. 'Load unpacked' товчийг дарж дээрх товчоор нээгдэх browser_extension/ хавтсыг сонгоно уу.\n"
            "3. Вэб дээр кино эсвэл видео тоглуулахад .m3u8 / .mpd / .mp4 урсгал баригдаж доорх жагсаалтад орж ирнэ."
        )
        steps_lbl.setWordWrap(True)
        steps_lbl.setStyleSheet(f"color:{TEXT};font-size:12px;background:transparent;border:none;")
        gbl.addWidget(steps_lbl)
        gl.addWidget(guide_box)
        root.addWidget(guide_card)

        # 2. Quick-Launch Default System Browser Card
        launch_card = NeonCard(12, glow=False)
        ll = QVBoxLayout(launch_card)
        ll.setContentsMargins(20, 14, 20, 14)
        ll.setSpacing(10)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self.url_bar = LineEdit()
        self.url_bar.setText(self.DEFAULT_URL)
        self.url_bar.setPlaceholderText("Хөтөч дээр нээх URL хаяг оруулна уу...")
        self.url_bar.setClearButtonEnabled(True)
        self.url_bar.setFixedHeight(36)
        self.url_bar.returnPressed.connect(self._open_url_bar)

        self.btn_open_browser = PushButton(FIF.GLOBE, "Хөтөч дээр нээх")
        self.btn_open_browser.setCursor(Qt.PointingHandCursor)
        self.btn_open_browser.setFixedHeight(36)
        self.btn_open_browser.clicked.connect(self._open_url_bar)

        self.btn_direct_dl = PushButton(FIF.DOWNLOAD, "Шууд татах")
        self.btn_direct_dl.setCursor(Qt.PointingHandCursor)
        self.btn_direct_dl.setFixedHeight(36)
        self.btn_direct_dl.clicked.connect(self._grab_page_url)

        url_row.addWidget(self.url_bar, 1)
        url_row.addWidget(self.btn_open_browser)
        url_row.addWidget(self.btn_direct_dl)
        ll.addLayout(url_row)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(8)
        quick_lbl = CaptionLabel("Түргэн нээх:")
        quick_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        quick_row.addWidget(quick_lbl)

        sites = [
            ("YouTube", "https://www.youtube.com"),
            ("TikTok", "https://www.tiktok.com"),
            ("Facebook", "https://www.facebook.com"),
            ("Instagram", "https://www.instagram.com"),
            ("Lolokino", "https://lolokino.buzz"),
            ("WowKino", "https://wowkino.party"),
        ]
        for name, link in sites:
            sb = PushButton(FIF.LINK, name)
            sb.setCursor(Qt.PointingHandCursor)
            sb.setFixedHeight(30)
            sb.clicked.connect(lambda _, u=link: self._open_url(u))
            quick_row.addWidget(sb)

        quick_row.addStretch()
        ll.addLayout(quick_row)
        root.addWidget(launch_card)

        # 3. Live Captured Streams Feed Card
        feed_card = NeonCard(12, glow=False)
        fl = QVBoxLayout(feed_card)
        fl.setContentsMargins(20, 14, 20, 14)
        fl.setSpacing(10)

        feed_hdr = QHBoxLayout()
        feed_hdr.setSpacing(10)

        sniff_ico = IconWidget(FIF.WIFI, feed_card)
        sniff_ico.setFixedSize(16, 16)
        feed_title = StrongBodyLabel("Extension-ээр баригдсан видео урсгалууд")

        self.count_badge = QLabel("0")
        self.count_badge.setStyleSheet(
            f"color:{CYAN};background:rgba(76,194,255,24);"
            f"border:1px solid rgba(76,194,255,80);border-radius:10px;"
            f"padding:2px 10px;font-weight:700;font-size:12px;"
        )

        self.status_lbl = CaptionLabel("")
        self.status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")

        self.chk_hide_ads = CheckBox("Promo/Ad нуух")
        self.chk_hide_ads.setChecked(False)
        self.chk_hide_ads.stateChanged.connect(lambda _: self._refresh_feed())

        fmt_lbl = CaptionLabel("Чанар:")
        fmt_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["BEST", "1080p", "720p", "480p", "MP3 HQ", "MP3"])
        self.fmt_combo.setFixedSize(112, 32)

        self.btn_clear_sniff = PushButton(FIF.BROOM, "Цэвэрлэх")
        self.btn_clear_sniff.setCursor(Qt.PointingHandCursor)
        self.btn_clear_sniff.setFixedHeight(32)
        self.btn_clear_sniff.clicked.connect(self._clear_streams)

        feed_hdr.addWidget(sniff_ico)
        feed_hdr.addWidget(feed_title)
        feed_hdr.addWidget(self.count_badge)
        feed_hdr.addSpacing(8)
        feed_hdr.addWidget(self.status_lbl, 1)
        feed_hdr.addWidget(self.chk_hide_ads)
        feed_hdr.addWidget(fmt_lbl)
        feed_hdr.addWidget(self.fmt_combo)
        feed_hdr.addWidget(self.btn_clear_sniff)
        fl.addLayout(feed_hdr)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")

        self.feed_container = QWidget()
        self.feed_container.setStyleSheet("background:transparent;")
        self.feed_layout = QVBoxLayout(self.feed_container)
        self.feed_layout.setContentsMargins(0, 0, 4, 0)
        self.feed_layout.setSpacing(8)
        self.feed_layout.addStretch()

        scroll.setWidget(self.feed_container)
        fl.addWidget(scroll, 1)
        root.addWidget(feed_card, 1)

        self._refresh_feed()

    def _update_bridge_indicator(self):
        if self.bridge.is_running:
            self.bridge_status_lbl.setText(f"  {BRIDGE_HOST}:{BRIDGE_PORT}  •  Connected / Listening  ")
            self.bridge_status_lbl.setStyleSheet(
                f"color:{GREEN};background:rgba(52,211,153,22);"
                f"border:1px solid rgba(52,211,153,85);border-radius:8px;"
                f"padding:0 10px;font-family:'{FONT_UI}';font-size:12px;font-weight:700;"
            )
        else:
            err = self.bridge.last_error or "Unavailable"
            self.bridge_status_lbl.setText(f"  {BRIDGE_HOST}:{BRIDGE_PORT}  •  Error ({err[:28]})  ")
            self.bridge_status_lbl.setStyleSheet(
                f"color:{RED};background:rgba(248,113,113,22);"
                f"border:1px solid rgba(248,113,113,85);border-radius:8px;"
                f"padding:0 10px;font-family:'{FONT_UI}';font-size:12px;font-weight:700;"
            )

    def _open_extension_folder(self):
        ext_dir = _resolve_extension_dir()
        ext_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(ext_dir)))
        self.status_lbl.setText(f"Хавтас нээгдлээ: {ext_dir}")

    def _open_url(self, url: str):
        self.url_bar.setText(url)
        webbrowser.open(url)
        self.status_lbl.setText(f"Хөтөч дээр нээлээ: {url}")

    def _open_url_bar(self):
        url = self.url_bar.text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
            self.url_bar.setText(url)
        webbrowser.open(url)
        self.status_lbl.setText(f"Хөтөч дээр нээлээ: {url}")

    @staticmethod
    def _item_sort_key(item: dict) -> tuple[int, int]:
        target_url = (item.get("stream_url") or item.get("url") or "").lower()
        is_ad = bool(item.get("is_ad")) or bool(AD_FILTER_RE.search(target_url))
        is_drm = bool(item.get("is_drm")) or ("cenc" in target_url)
        is_master = bool(item.get("is_master")) or ("master.txt" in target_url) or ("index.m3u8" in target_url)
        dur = int(item.get("duration_sec") or 0)
        if is_ad:
            return (4, 0)
        if is_drm:
            return (3, 0)
        if not item.get("stream_url"):
            return (2, 0)
        if is_master:
            return (0, -dur)
        return (1, -dur)

    def _on_bridge_captured(self, payload: dict):
        try:
            target_url = payload.get("stream_url") or payload.get("url") or ""
            if not target_url or SEGMENT_FILTER_RE.search(target_url):
                return

            dedup_key = _canonical_stream_key(target_url)
            path_key = _playlist_path_key(target_url)
            incoming_dur = int(payload.get("duration_sec") or 0)
            incoming_master = bool(payload.get("is_master"))

            existing_idx = None
            for i, it in enumerate(self.captured_items):
                it_url = it.get("stream_url") or it.get("url") or ""
                if _canonical_stream_key(it_url) == dedup_key:
                    existing_idx = i
                    break
                if path_key and _playlist_path_key(it_url) == path_key:
                    same_dur = incoming_dur > 0 and int(it.get("duration_sec") or 0) == incoming_dur
                    both_master = incoming_master and bool(it.get("is_master"))
                    if same_dur or both_master:
                        existing_idx = i
                        break

            if existing_idx is not None:
                prev = self.captured_items.pop(existing_idx)
                merged = dict(prev)
                merged.update({k: v for k, v in payload.items() if v not in ("", None, 0, False)})
                merged["is_master"] = bool(prev.get("is_master")) or bool(payload.get("is_master"))
                merged["is_drm"] = bool(prev.get("is_drm")) or bool(payload.get("is_drm"))
                merged["is_ad"] = bool(prev.get("is_ad")) or bool(payload.get("is_ad"))
                merged["duration_sec"] = max(int(prev.get("duration_sec") or 0), int(payload.get("duration_sec") or 0))
                if not merged.get("duration_text"):
                    merged["duration_text"] = prev.get("duration_text") or payload.get("duration_text") or ""
                if not merged.get("quality"):
                    merged["quality"] = prev.get("quality") or payload.get("quality") or ""
                payload = merged
            else:
                self._seen_urls.add(dedup_key)

            self.captured_items.insert(0, payload)
            self.captured_items.sort(key=self._item_sort_key)
            self._refresh_feed()
            title = payload.get("title") or target_url
            short = title if len(title) <= 42 else title[:39] + "..."
            self.status_lbl.setText(f"Шинэ урсгал ирлээ: {short}")
        except Exception:
            logger.exception("Exception in BrowserPage._on_bridge_captured")

    def _refresh_feed(self):
        while self.feed_layout.count() > 1:
            item = self.feed_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        hide_ads = hasattr(self, "chk_hide_ads") and self.chk_hide_ads.isChecked()
        visible_items = [
            it for it in self.captured_items
            if not (hide_ads and (it.get("is_ad") or AD_FILTER_RE.search(it.get("stream_url") or it.get("url") or "")))
        ]
        self.count_badge.setText(str(len(visible_items)))

        if not visible_items:
            empty = QLabel(
                "Одоогоор Chrome / Edge extension-ээс видео урсгал ирээгүй байна.\n"
                "Дээрх товчоор сайтаа нээж видеог тоглуулаад extension дээр дарна уу."
            )
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet(f"color:{MUTED};font-size:13px;padding:42px;background:transparent;")
            self.feed_layout.insertWidget(0, empty)
            return

        for idx, item in enumerate(visible_items):
            card = _CapturedItemCard(
                item=item,
                on_download=self._download_captured_item,
                on_copy=self._copy_url,
                on_open_page=self._open_url,
                parent=self.feed_container,
            )
            self.feed_layout.insertWidget(idx, card)

    def _copy_url(self, url: str):
        if url:
            QGuiApplication.clipboard().setText(url)
            self.status_lbl.setText("Линк санах ойд хуулагдлаа.")

    def _clear_streams(self):
        self.captured_items.clear()
        self._seen_urls.clear()
        self.status_lbl.setText("")
        self._refresh_feed()

    def _download_captured_item(self, item: dict):
        target_url = (item.get("stream_url") or item.get("url") or "").strip()
        if not target_url:
            return
        if item.get("is_drm") or "cenc" in target_url.lower():
            self.status_lbl.setText("DRM хамгаалалттай урсгалыг татах боломжгүй.")
            return
        save_dir = self.db.get_setting("save_dir", str(Path.home() / "Downloads"))
        fmt = self.fmt_combo.currentText()
        page_title = (item.get("page_title") or "").strip()
        output_filename = (item.get("output_filename") or "").strip()
        if not output_filename:
            clean_name = sanitize_page_title(page_title or item.get("title") or "")
            if clean_name:
                output_filename = f"{clean_name}.mp4"
        title = sanitize_page_title(page_title or item.get("title") or "") or (item.get("title") or "").strip() or target_url

        task = DownloadTask(
            url=target_url,
            format_code=fmt,
            save_dir=save_dir,
            title=title,
            referer=(item.get("referer") or item.get("url") or "").strip(),
            origin=(item.get("origin") or "").strip(),
            user_agent=(item.get("user_agent") or item.get("userAgent") or "").strip(),
            cookies=(item.get("cookies") or "").strip(),
            detected_by=(item.get("detected_by") or "").strip(),
            page_title=page_title,
            output_filename=output_filename,
        )
        self.task_manager.start_download(task)
        self.status_lbl.setText(f"'{title[:40]}' татаж эхэллээ [{fmt}] — 'Татаж байгаа' цэснээс харна уу")

    def _grab_page_url(self):
        url = self.url_bar.text().strip()
        if not url:
            return
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
            self.url_bar.setText(url)
        save_dir = self.db.get_setting("save_dir", str(Path.home() / "Downloads"))
        fmt = self.fmt_combo.currentText()

        task = DownloadTask(
            url=url,
            format_code=fmt,
            save_dir=save_dir,
            title=url,
        )
        self.task_manager.start_download(task)
        self.status_lbl.setText(f"Таталт эхэллээ [{fmt}] — 'Татаж байгаа' цэснээс харна уу")
