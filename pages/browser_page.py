import logging
import os
import re
import json
import sys
import urllib.request
from urllib.parse import urlparse
from pathlib import Path
from PySide6.QtCore import Qt, QUrl, Signal, QThread
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    TabBar,
    TabCloseButtonDisplayMode,
    ToolButton,
)
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, RED
from widgets.neon_widgets import NeonCard
from core.models import DownloadTask
from app.task_manager import TaskManager
from database.db_manager import DatabaseManager

logger = logging.getLogger("B1noApp")

try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWebEngineCore import (
        QWebEngineUrlRequestInterceptor,
        QWebEngineProfile,
        QWebEnginePage,
        QWebEngineSettings,
        QWebEngineScript,
    )
    HAS_WEBENGINE = True
except ImportError:
    HAS_WEBENGINE = False
    logger.exception("PySide6 QtWebEngine import failed")


class _EstreamResolverThread(QThread):
    """estream.top, highstream.top зэрэг player/index.php?data=...&do=getVideo хаягаас жинхэнэ m3u8/master.txt линкийг сугална."""
    resolved = Signal(str)

    def __init__(self, api_url: str, referer: str):
        super().__init__()
        self.api_url = api_url
        self.referer = referer

    def run(self):
        try:
            parsed = urlparse(self.api_url)
            origin = f"{parsed.scheme}://{parsed.netloc}"

            req = urllib.request.Request(
                self.api_url,
                data=b"hash=&r=",
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Referer": self.referer or f"{origin}/",
                    "Origin": origin,
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                data = json.loads(raw)
                video_src = data.get("videoSource") or data.get("securedLink") or ""
                if video_src and video_src.startswith("http"):
                    logger.info("[STREAM API RESOLVED] %s", video_src)
                    self.resolved.emit(video_src)
        except Exception:
            logger.exception("[STREAM API RESOLVE ERR] api_url=%s", self.api_url)


if HAS_WEBENGINE:
    class _SingleTabWebPage(QWebEnginePage):
        """target='_blank' болон popup цонхнуудыг Referer/Cookie алдахгүйгээр дотоод tab дээр нээж, урсгалыг нь чагнана."""
        def __init__(self, profile, web_view: QWebEngineView, create_tab_cb=None, parent=None):
            super().__init__(profile, parent)
            self._web_view = web_view
            self._create_tab_cb = create_tab_cb
            self.certificateError.connect(self._on_cert_error)

        def _on_cert_error(self, error):
            error.acceptCertificate()

        def createWindow(self, _type):
            try:
                if callable(self._create_tab_cb):
                    switch_to = _type != QWebEnginePage.WebWindowType.WebBrowserBackgroundTab
                    return self._create_tab_cb(switch_to=switch_to)
            except Exception:
                logger.exception("Error in _SingleTabWebPage.createWindow")
            return super().createWindow(_type)

    class _StreamSnifferInterceptor(QWebEngineUrlRequestInterceptor):
        stream_detected = Signal(str, str)       # (stream_url, page_url)
        estream_api_detected = Signal(str, str)  # (api_url, referer_url)

        STREAM_PATTERN = re.compile(
            r"(\.m3u8(\?|$)|master\.txt(\?|$)|index\.txt(\?|$)|playlist\.txt(\?|$)|/hls/|/manifest/|/stream/|/playlist/|\.mp4(\?|$)|\.mpd(\?|$)|player\.abyssplayer\.com/[A-Za-z0-9_-]+|videoplayback\?)",
            re.IGNORECASE,
        )
        IGNORE_PATTERN = re.compile(
            r"(\.ts(\?|$)|\.m4s(\?|$)|\.jpg|\.jpeg|\.png|\.gif|\.webp|\.svg|\.woff|\.woff2|\.ttf|\.css(\?|$)|\.js(\?|$)|robots\.txt|ads\.txt|google|doubleclick|facebook\.com/tr|cloudflareinsights|gstatic|googleapis|cdn-cgi)",
            re.IGNORECASE,
        )

        def __init__(self, parent=None):
            super().__init__(parent)
            self._seen: set[str] = set()

        def clear_seen(self):
            self._seen.clear()

        def interceptRequest(self, info):
            try:
                url = info.requestUrl().toString()
                if not url.startswith("http"):
                    return
                if self.IGNORE_PATTERN.search(url):
                    return

                first_party = info.firstPartyUrl().toString()

                # estream.top, highstream.top, streamtunnel.top зэрэг getVideo API баригдвал JSON-оос линкийг нь сугална
                if ("/player/index.php" in url or "/index.php" in url) and "do=getVideo" in url:
                    if url not in self._seen:
                        self._seen.add(url)
                        parsed = urlparse(url)
                        origin = f"{parsed.scheme}://{parsed.netloc}"
                        video_hash = url.split("data=")[1].split("&")[0] if "data=" in url else ""
                        ref = f"{origin}/video/{video_hash}" if video_hash else f"{origin}/"
                        logger.info("[STREAM API CAUGHT] %s", url)
                        self.estream_api_detected.emit(url, ref)
                    return

                if self.STREAM_PATTERN.search(url):
                    if url not in self._seen:
                        self._seen.add(url)
                        logger.info("[SNIFFER DETECTED] %s", url)
                        self.stream_detected.emit(url, first_party)
            except Exception:
                logger.exception("Error in _StreamSnifferInterceptor.interceptRequest")


class BrowserPage(QWidget):
    DEFAULT_URL = "https://lolokino.buzz"

    def __init__(self, task_manager: TaskManager, db: DatabaseManager):
        super().__init__()
        logger.info("Initializing BrowserPage (HAS_WEBENGINE=%s)", HAS_WEBENGINE)
        self.task_manager = task_manager
        self.db = db
        self.detected_streams: list[str] = []
        self._resolvers: list[_EstreamResolverThread] = []
        self._tab_counter = 0
        self._tab_views: dict[str, "QWebEngineView"] = {}
        self.web: "QWebEngineView | None" = None
        self.profile: "QWebEngineProfile | None" = None
        try:
            self._build()
        except Exception:
            logger.exception("Exception during BrowserPage.__init__")

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Дээд удирдлагын самбар
        bar = NeonCard(12, glow=True)
        bl = QVBoxLayout(bar)
        bl.setContentsMargins(16, 12, 16, 12)
        bl.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(8)

        self.btn_back = ToolButton(FIF.LEFT_ARROW, self)
        self.btn_fwd = ToolButton(FIF.RIGHT_ARROW, self)
        self.btn_reload = ToolButton(FIF.SYNC, self)
        for b, tip in (
            (self.btn_back, "Буцах"),
            (self.btn_fwd, "Урагшлах"),
            (self.btn_reload, "Дахин ачаалах"),
        ):
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedSize(36, 36)
            b.setToolTip(tip)

        self.url_bar = LineEdit()
        self.url_bar.setText(self.DEFAULT_URL)
        self.url_bar.setClearButtonEnabled(True)
        self.url_bar.setFixedHeight(36)
        self.url_bar.returnPressed.connect(self._navigate)

        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["BEST", "1080p", "720p", "480p", "MP3 HQ", "MP3"])
        self.fmt_combo.setFixedSize(112, 36)

        self.btn_grab = PrimaryPushButton(FIF.DOWNLOAD, "Хуудсыг татах")
        self.btn_grab.setFixedHeight(36)
        self.btn_grab.setCursor(Qt.PointingHandCursor)
        self.btn_grab.clicked.connect(self._grab_page_url)

        row1.addWidget(self.btn_back)
        row1.addWidget(self.btn_fwd)
        row1.addWidget(self.btn_reload)
        row1.addWidget(self.url_bar, 1)
        row1.addWidget(self.fmt_combo)
        row1.addWidget(self.btn_grab)
        bl.addLayout(row1)

        # Илэрсэн видео урсгал (Stream Sniffer) мөр
        sniffer_row = QHBoxLayout()
        sniffer_row.setSpacing(8)

        sniff_ico = IconWidget(FIF.WIFI, bar)
        sniff_ico.setFixedSize(15, 15)
        sniff_tag = CaptionLabel("ИЛЭРСЭН УРСГАЛ:")
        sniff_tag.setStyleSheet(
            f"color:{CYAN};font-family:'{FONT_UI}';font-size:11px;font-weight:700;"
            f"letter-spacing:0.6px;background:transparent;"
        )

        self.stream_combo = ComboBox()
        self.stream_combo.setFixedHeight(34)
        self.stream_combo.addItem("Киног тоглуулахад урсгалын линк энд автоматаар баригдана...")

        self.btn_clear_sniff = PushButton(FIF.BROOM, "Цэвэрлэх")
        self.btn_clear_sniff.setCursor(Qt.PointingHandCursor)
        self.btn_clear_sniff.setFixedHeight(34)
        self.btn_clear_sniff.clicked.connect(self._clear_streams)

        self.btn_dl_stream = PrimaryPushButton(FIF.CLOUD_DOWNLOAD, "Баригдсан видеог татах")
        self.btn_dl_stream.setFixedHeight(34)
        self.btn_dl_stream.setEnabled(False)
        self.btn_dl_stream.setCursor(Qt.PointingHandCursor)
        self.btn_dl_stream.clicked.connect(self._download_detected_stream)

        sniffer_row.addWidget(sniff_ico)
        sniffer_row.addWidget(sniff_tag)
        sniffer_row.addWidget(self.stream_combo, 1)
        sniffer_row.addWidget(self.btn_clear_sniff)
        sniffer_row.addWidget(self.btn_dl_stream)
        bl.addLayout(sniffer_row)

        # Түргэн холбоосууд
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        sites = [
            ("YouTube", "https://www.youtube.com"),
            ("TikTok", "https://www.tiktok.com"),
            ("Facebook", "https://www.facebook.com"),
            ("Instagram", "https://www.instagram.com"),
            ("Lolokino", "https://lolokino.buzz"),
            ("WowKino", "https://wowkino.party"),
        ]
        for name, link in sites:
            sb = PushButton(name)
            sb.setCursor(Qt.PointingHandCursor)
            sb.setFixedHeight(28)
            sb.clicked.connect(lambda _, u=link: self._open_url(u))
            row2.addWidget(sb)

        self.status_lbl = CaptionLabel("")
        self.status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
        row2.addStretch()
        row2.addWidget(self.status_lbl)
        bl.addLayout(row2)
        root.addWidget(bar)

        # Вэб харагдах хэсэг (дотоод Tab системтэй)
        if HAS_WEBENGINE:
            self.interceptor = _StreamSnifferInterceptor(self)
            self.interceptor.stream_detected.connect(
                self._on_stream_detected, Qt.ConnectionType.QueuedConnection
            )
            self.interceptor.estream_api_detected.connect(
                self._on_estream_api_detected, Qt.ConnectionType.QueuedConnection
            )

            _is_compiled = getattr(sys, "frozen", False) or ("__compiled__" in globals())
            _base_dir = Path(os.path.abspath(sys.argv[0])).parent if _is_compiled else Path(__file__).resolve().parents[1]
            _profile_dir = _base_dir / "data" / "web_profile"
            _cache_dir = _profile_dir / "cache"
            _profile_dir.mkdir(parents=True, exist_ok=True)
            _cache_dir.mkdir(parents=True, exist_ok=True)

            self.profile = QWebEngineProfile("b1no_web_profile", self)
            self.profile.setPersistentStoragePath(str(_profile_dir))
            self.profile.setCachePath(str(_cache_dir))
            self.profile.setPersistentCookiesPolicy(
                QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
            )
            self.profile.setHttpUserAgent(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
            self.profile.setUrlRequestInterceptor(self.interceptor)

            p_settings = self.profile.settings()
            p_settings.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, False)
            p_settings.setAttribute(QWebEngineSettings.WebAttribute.Accelerated2dCanvasEnabled, False)

            logger.info(
                "Configured QWebEngineProfile isOffTheRecord=%s storagePath=%s",
                self.profile.isOffTheRecord(),
                self.profile.persistentStoragePath(),
            )

            # Бүх tab болон iframe-д автоматаар суулгагдах stealth + MediaSource codec spoofing
            if not self.profile.scripts().find("b1no_stealth"):
                stealth = QWebEngineScript()
                stealth.setName("b1no_stealth")
                stealth.setSourceCode("""
                    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                    window.chrome = { runtime: {}, loadTimes: function(){}, csi: function(){}, app: {} };

                    // H.264 / AAC кодек дэмждэг мэтээр хуурч HLS тоглуулагчийг m3u8/master.txt татахад хүргэх
                    if (window.MediaSource && MediaSource.isTypeSupported) {
                        const origIsTypeSupported = MediaSource.isTypeSupported.bind(MediaSource);
                        MediaSource.isTypeSupported = function(mime) {
                            if (mime && (mime.includes('avc1') || mime.includes('mp4a') || mime.includes('mp4'))) {
                                return true;
                            }
                            return origIsTypeSupported(mime);
                        };
                    }
                    const origCanPlayType = HTMLMediaElement.prototype.canPlayType;
                    HTMLMediaElement.prototype.canPlayType = function(type) {
                        if (type && (type.includes('avc1') || type.includes('mp4a') || type.includes('mp4') || type.includes('mpegurl'))) {
                            return 'probably';
                        }
                        return origCanPlayType.call(this, type);
                    };
                """)
                stealth.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
                stealth.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
                stealth.setRunsOnSubFrames(True)
                self.profile.scripts().insert(stealth)

            self.tab_bar = TabBar(self)
            self.tab_bar.setAddButtonVisible(True)
            self.tab_bar.setTabsClosable(True)
            self.tab_bar.setCloseButtonDisplayMode(TabCloseButtonDisplayMode.ALWAYS)
            self.tab_bar.setMovable(True)
            self.tab_bar.setScrollable(True)
            self.tab_bar.setTabShadowEnabled(True)
            self.tab_bar.setTabMaximumWidth(230)
            self.tab_bar.setTabMinimumWidth(115)

            self.tab_bar.tabAddRequested.connect(lambda: self.add_new_tab(self.DEFAULT_URL, switch_to=True))
            self.tab_bar.tabCloseRequested.connect(self._close_tab)
            self.tab_bar.currentChanged.connect(self._on_tab_changed)

            self.web_stack = QStackedWidget(self)

            self.btn_back.clicked.connect(self._go_back)
            self.btn_fwd.clicked.connect(self._go_forward)
            self.btn_reload.clicked.connect(self._reload_tab)

            root.addWidget(self.tab_bar)
            root.addWidget(self.web_stack, 1)

            self.add_new_tab(self.DEFAULT_URL, switch_to=True)
        else:
            fallback = NeonCard(12)
            fl = QVBoxLayout(fallback)
            fl.setAlignment(Qt.AlignCenter)
            fl.setSpacing(14)
            msg = BodyLabel(
                "Суурилуулсан хөтчийн нэмэлт сан (PySide6-WebEngine) суугаагүй байна.\n"
                "Терминал дээр 'pip install PySide6-WebEngine' ажиллуулж суулгана уу."
            )
            msg.setAlignment(Qt.AlignCenter)
            msg.setStyleSheet(f"color:{MUTED};font-size:14px;background:transparent;")
            btn_ext = PrimaryPushButton(FIF.GLOBE, "Үндсэн хөтөч дээр нээх")
            btn_ext.setCursor(Qt.PointingHandCursor)
            btn_ext.setFixedSize(230, 40)
            btn_ext.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.url_bar.text().strip())))
            fl.addWidget(msg)
            fl.addWidget(btn_ext, 0, Qt.AlignCenter)
            root.addWidget(fallback, 1)

    def _create_tab_page(self, switch_to: bool = True):
        """Шинэ дотоод tab үүсгээд QWebEnginePage-ийг нь буцаана (popup болон target='_blank'-д ашиглана)."""
        try:
            self._tab_counter += 1
            route_key = f"browser_tab_{self._tab_counter}"
            logger.info("Creating internal browser tab %s (switch_to=%s)", route_key, switch_to)

            view = QWebEngineView(self.web_stack)
            page = _SingleTabWebPage(self.profile, view, self._create_tab_page, view)
            settings = page.settings()
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
            settings.setAttribute(QWebEngineSettings.WebAttribute.AllowRunningInsecureContent, True)
            settings.setAttribute(QWebEngineSettings.WebAttribute.WebGLEnabled, False)
            settings.setAttribute(QWebEngineSettings.WebAttribute.Accelerated2dCanvasEnabled, False)

            view.setPage(page)
            self._tab_views[route_key] = view
            self.web_stack.addWidget(view)

            self.tab_bar.addTab(routeKey=route_key, text="Шинэ цонх", icon=FIF.GLOBE)

            view.urlChanged.connect(lambda qurl, rk=route_key: self._on_tab_url_changed(rk, qurl))
            view.titleChanged.connect(lambda title, rk=route_key: self._on_tab_title_changed(rk, title))
            view.iconChanged.connect(lambda ico, rk=route_key: self._on_tab_icon_changed(rk, ico))
            view.loadStarted.connect(lambda rk=route_key, v=view: self._on_tab_load_started(rk, v))
            view.loadFinished.connect(lambda ok, rk=route_key, v=view: self._on_tab_load_finished(rk, v, ok))
            view.renderProcessTerminated.connect(
                lambda status, exit_code, rk=route_key: self._on_render_process_terminated(rk, status, exit_code)
            )

            if switch_to:
                self.tab_bar.setCurrentTab(route_key)
                self.web_stack.setCurrentWidget(view)
                self.web = view

            return page
        except Exception:
            logger.exception("Exception in BrowserPage._create_tab_page")
            raise

    def add_new_tab(self, url: str = "", switch_to: bool = True):
        """Open a new internal browser tab and optionally load the given URL."""
        try:
            logger.info("add_new_tab called (url=%s, switch_to=%s)", url, switch_to)
            page = self._create_tab_page(switch_to=switch_to)
            view = page._web_view
            if url:
                view.setUrl(QUrl(url))
            return view
        except Exception:
            logger.exception("Exception in BrowserPage.add_new_tab(url=%s)", url)
            return None

    _add_tab = add_new_tab

    def _on_tab_load_started(self, route_key: str, view: "QWebEngineView"):
        try:
            logger.info("Tab %s loadStarted: %s", route_key, view.url().toString())
        except Exception:
            logger.exception("Exception in _on_tab_load_started")

    def _on_tab_load_finished(self, route_key: str, view: "QWebEngineView", ok: bool):
        try:
            url_str = view.url().toString()
            if ok:
                logger.info("Tab %s loadFinished(ok=%s): %s", route_key, ok, url_str)
            else:
                logger.warning("Tab %s loadFinished(ok=%s): %s", route_key, ok, url_str)
        except Exception:
            logger.exception("Exception in _on_tab_load_finished")

    def _on_render_process_terminated(self, route_key: str, status, exit_code: int):
        try:
            logger.error(
                "Tab %s renderProcessTerminated: terminationStatus=%s, exitCode=%s",
                route_key,
                status,
                exit_code,
            )
            self.status_lbl.setStyleSheet(f"color:{RED};font-size:12px;font-weight:600;background:transparent;")
            self.status_lbl.setText(f"WebEngine render процесс зогслоо (status={status}, code={exit_code})")
        except Exception:
            logger.exception("Exception in _on_render_process_terminated")

    def _close_tab(self, index: int):
        try:
            item = self.tab_bar.tabItem(index)
            if item is None:
                return
            route_key = item.routeKey()
            logger.info("Closing browser tab %s (index=%d)", route_key, index)
            self.tab_bar.removeTab(index)

            view = self._tab_views.pop(route_key, None)
            if view is not None:
                self.web_stack.removeWidget(view)
                page = view.page()
                if page is not None:
                    page.deleteLater()
                view.deleteLater()

            if self.tab_bar.count() == 0:
                self.add_new_tab(self.DEFAULT_URL, switch_to=True)
            else:
                self._on_tab_changed(self.tab_bar.currentIndex())
        except Exception:
            logger.exception("Exception in BrowserPage._close_tab(index=%s)", index)

    def _on_tab_changed(self, index: int):
        try:
            item = self.tab_bar.tabItem(index)
            if item is None:
                return
            view = self._tab_views.get(item.routeKey())
            if view is None:
                return
            self.web = view
            self.web_stack.setCurrentWidget(view)
            current_url = view.url().toString()
            if current_url:
                self.url_bar.setText(current_url)
        except Exception:
            logger.exception("Exception in BrowserPage._on_tab_changed(index=%s)", index)

    def _tab_index_by_key(self, route_key: str) -> int:
        for i in range(self.tab_bar.count()):
            it = self.tab_bar.tabItem(i)
            if it is not None and it.routeKey() == route_key:
                return i
        return -1

    def _on_tab_url_changed(self, route_key: str, qurl: QUrl):
        try:
            current = self.tab_bar.currentTab()
            if current is not None and current.routeKey() == route_key:
                self.url_bar.setText(qurl.toString())
        except Exception:
            logger.exception("Exception in BrowserPage._on_tab_url_changed")

    def _on_tab_title_changed(self, route_key: str, title: str):
        try:
            idx = self._tab_index_by_key(route_key)
            if idx < 0:
                return
            clean = (title or "").strip() or "Шинэ цонх"
            short = clean if len(clean) <= 22 else clean[:20] + "..."
            self.tab_bar.setTabText(idx, short)
            self.tab_bar.setTabToolTip(idx, clean)
        except Exception:
            logger.exception("Exception in BrowserPage._on_tab_title_changed")

    def _on_tab_icon_changed(self, route_key: str, icon):
        try:
            idx = self._tab_index_by_key(route_key)
            if idx < 0:
                return
            self.tab_bar.setTabIcon(idx, FIF.GLOBE if icon.isNull() else icon)
        except Exception:
            logger.exception("Exception in BrowserPage._on_tab_icon_changed")

    def _go_back(self):
        try:
            if HAS_WEBENGINE and self.web is not None:
                self.web.back()
        except Exception:
            logger.exception("Exception in BrowserPage._go_back")

    def _go_forward(self):
        try:
            if HAS_WEBENGINE and self.web is not None:
                self.web.forward()
        except Exception:
            logger.exception("Exception in BrowserPage._go_forward")

    def _reload_tab(self):
        try:
            if HAS_WEBENGINE and self.web is not None:
                self.web.reload()
        except Exception:
            logger.exception("Exception in BrowserPage._reload_tab")

    def _on_url_changed(self, qurl: QUrl):
        self.url_bar.setText(qurl.toString())

    def _on_estream_api_detected(self, api_url: str, referer: str):
        try:
            self.status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
            self.status_lbl.setText("Серверээс видеоны жинхэнэ линк сугалж байна...")
            worker = _EstreamResolverThread(api_url, referer)
            worker.resolved.connect(lambda real_url: self._on_stream_detected(real_url, referer))
            worker.finished.connect(lambda: self._resolvers.remove(worker) if worker in self._resolvers else None)
            self._resolvers.append(worker)
            worker.start()
        except Exception:
            logger.exception("Exception in BrowserPage._on_estream_api_detected")

    def _on_stream_detected(self, stream_url: str, page_url: str):
        try:
            if stream_url in self.detected_streams:
                return
            if not self.detected_streams:
                self.stream_combo.clear()
            self.detected_streams.insert(0, stream_url)
            label = f"[{len(self.detected_streams)}] {stream_url}"
            self.stream_combo.insertItem(0, label, userData=stream_url)
            self.stream_combo.setCurrentIndex(0)
            self.btn_dl_stream.setEnabled(True)
            self.status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
            self.status_lbl.setText(f"Видео урсгал баригдлаа ({len(self.detected_streams)})")
        except Exception:
            logger.exception("Exception in BrowserPage._on_stream_detected")

    def _clear_streams(self):
        try:
            self.detected_streams.clear()
            if HAS_WEBENGINE:
                self.interceptor.clear_seen()
            self.stream_combo.clear()
            self.stream_combo.addItem("Киног тоглуулахад урсгалын линк энд автоматаар баригдана...")
            self.btn_dl_stream.setEnabled(False)
            self.status_lbl.setText("")
        except Exception:
            logger.exception("Exception in BrowserPage._clear_streams")

    def _open_url(self, url: str):
        self.url_bar.setText(url)
        self._navigate()

    def _navigate(self):
        try:
            url = self.url_bar.text().strip()
            if not url:
                return
            if not url.startswith("http"):
                url = "https://" + url
                self.url_bar.setText(url)
            if HAS_WEBENGINE and self.web is not None:
                logger.info("Navigating active tab to: %s", url)
                self.web.setUrl(QUrl(url))
            else:
                QDesktopServices.openUrl(QUrl(url))
        except Exception:
            logger.exception("Exception in BrowserPage._navigate")

    def _clean_page_title(self) -> str:
        try:
            if not HAS_WEBENGINE or self.web is None:
                return ""
            raw = (self.web.title() or "").strip()
            if not raw or raw.startswith("http"):
                return ""
            cleaned = re.sub(r"\s*[-|–]\s*(View|IOIO|MGLGuide|Lolokino|WowKino).*$", "", raw, flags=re.IGNORECASE).strip()
            return cleaned or raw
        except Exception:
            logger.exception("Exception in BrowserPage._clean_page_title")
            return ""

    def _download_detected_stream(self):
        try:
            stream_url = self.stream_combo.currentData()
            if not stream_url:
                return
            save_dir = self.db.get_setting("save_dir", str(Path.home() / "Downloads"))
            fmt = self.fmt_combo.currentText()
            title = self._clean_page_title() or "Stream Video"

            task = DownloadTask(
                url=stream_url,
                format_code=fmt,
                save_dir=save_dir,
                title=title,
            )
            self.task_manager.start_download(task)
            self.status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
            self.status_lbl.setText(f"'{title}' татаж эхэллээ [{fmt}]")
        except Exception:
            logger.exception("Exception in BrowserPage._download_detected_stream")

    def _grab_page_url(self):
        try:
            url = self.url_bar.text().strip()
            if not url:
                return
            save_dir = self.db.get_setting("save_dir", str(Path.home() / "Downloads"))
            fmt = self.fmt_combo.currentText()
            title = self._clean_page_title() or url

            task = DownloadTask(
                url=url,
                format_code=fmt,
                save_dir=save_dir,
                title=title,
            )
            self.task_manager.start_download(task)
            self.status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
            self.status_lbl.setText(f"Таталт эхэллээ [{fmt}] — 'Татаж байгаа' цэснээс харна уу")
        except Exception:
            logger.exception("Exception in BrowserPage._grab_page_url")
