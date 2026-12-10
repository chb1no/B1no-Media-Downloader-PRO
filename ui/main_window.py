import weakref
import shiboken6
from PySide6.QtCore import Qt, QRect, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QPushButton
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    NavigationItemPosition,
    NavigationWidget,
)

from app.clipboard_monitor import ClipboardMonitor
from app.task_manager import TaskManager
from core.updater import APP_VERSION, UpdateCheckerThread
from database.db_manager import DatabaseManager
from pages.browser_page import BrowserPage
from pages.converter_page import ConverterPage
from pages.download_page import DownloadPage
from pages.playlist_page import PlaylistPage
from pages.settings_saved_pages import SavedLinksPage, SettingsPage
from pages.simple_pages import AboutPage, prompt_and_install_update
from pages.task_pages import TaskListPage
from ui.theme import (
    FLUENT_ACCENT_LIGHT,
    FONT_UI,
    MUTED,
    TEXT,
    apply_fluent_theme,
    apply_window_backdrop,
    create_pro_badge_icon,
    load_app_icon,
)


class EditionFooterWidget(NavigationWidget):
    """Fluent 2 navigation footer card displaying edition and version with vector icon."""

    def __init__(self, parent=None):
        super().__init__(isSelectable=False, parent=parent)
        self._icon = create_pro_badge_icon()
        self.setFixedSize(40, 36)
        self.setCursor(Qt.PointingHandCursor)

    def setCompacted(self, isCompacted: bool):
        if isCompacted == self.isCompacted:
            return
        self.isCompacted = isCompacted
        if isCompacted:
            self.setFixedSize(40, 36)
        else:
            self.setFixedSize(self.EXPAND_WIDTH, 46)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        if self.isCompacted:
            if self.isPressed:
                bg = QColor(255, 255, 255, 16)
            elif self.isEnter:
                bg = QColor(255, 255, 255, 22)
            else:
                bg = QColor(0, 0, 0, 0)

            if bg.alpha() > 0:
                painter.setPen(Qt.NoPen)
                painter.setBrush(bg)
                painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 6, 6)

            pixmap = self._icon.pixmap(18, 18)
            x = (self.width() - 18) // 2
            y = (self.height() - 18) // 2
            painter.drawPixmap(x, y, pixmap)
            return

        card_rect = self.rect().adjusted(4, 2, -4, -2)
        if self.isPressed:
            fill = QColor(255, 255, 255, 18)
        elif self.isEnter:
            fill = QColor(255, 255, 255, 15)
        else:
            fill = QColor(255, 255, 255, 9)

        painter.setPen(QPen(QColor(255, 255, 255, 22), 1))
        painter.setBrush(fill)
        painter.drawRoundedRect(card_rect, 8, 8)

        pixmap = self._icon.pixmap(20, 20)
        painter.drawPixmap(card_rect.left() + 10, card_rect.top() + (card_rect.height() - 20) // 2, pixmap)

        text_x = card_rect.left() + 38
        text_w = card_rect.width() - 46

        painter.setPen(QColor(TEXT))
        painter.setFont(QFont(FONT_UI, 9, QFont.DemiBold))
        painter.drawText(
            QRect(text_x, card_rect.top() + 5, text_w, 16),
            Qt.AlignLeft | Qt.AlignVCenter,
            "b1no Media",
        )

        painter.setPen(QColor(MUTED))
        painter.setFont(QFont(FONT_UI, 8))
        painter.drawText(
            QRect(text_x, card_rect.top() + 21, text_w, 15),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"v{APP_VERSION}",
        )


class MainWindow(FluentWindow):
    def __init__(self):
        apply_fluent_theme()
        super().__init__()
        self._alive = True

        self.setWindowTitle("b1no Media")
        self.setWindowIcon(load_app_icon())
        self._apply_centered_screen_geometry()

        self.db = DatabaseManager()
        self.task_manager = TaskManager(self.db, max_concurrent=1)
        self._auto_updater = None

        self._init_title_bar()
        self._init_navigation()
        self._init_pages()
        self._init_clipboard_monitor()
        apply_window_backdrop(self)
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setSingleShot(True)
        self._update_check_timer.timeout.connect(self._start_auto_update_check)
        self._update_check_timer.start(3000)

    def _apply_centered_screen_geometry(self):
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = max(900, min(1240, avail.width() - 48))
            target_h = max(620, min(860, avail.height() - 48))
            self.setMinimumSize(min(1000, target_w), min(680, target_h))
            self.resize(target_w, target_h)
            self.move(avail.center() - self.rect().center())
        else:
            self.setMinimumSize(1000, 680)
            self.resize(1240, 860)

    def _init_title_bar(self):
        self._pending_update_info = None
        pro_tag = QLabel(f"v{APP_VERSION}", self.titleBar)
        pro_tag.setAlignment(Qt.AlignCenter)
        pro_tag.setFixedHeight(20)
        pro_tag.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        pro_tag.setStyleSheet(
            f"background: rgba(76, 194, 255, 26);"
            f"color: {FLUENT_ACCENT_LIGHT};"
            f"border: 1px solid rgba(76, 194, 255, 85);"
            f"border-radius: 5px;"
            f"padding: 0 7px;"
            f"font-family: '{FONT_UI}';"
            f"font-size: 10px;"
            f"font-weight: 700;"
        )
        # Insert directly after FluentTitleBar's titleLabel and before the trailing stretch
        self.titleBar.hBoxLayout.insertSpacing(2, 6)
        self.titleBar.hBoxLayout.insertWidget(3, pro_tag, 0, Qt.AlignLeft | Qt.AlignVCenter)

        # Soft update notification banner on the right side of the title bar (never forces download)
        self._update_banner = QFrame(self.titleBar)
        self._update_banner.setObjectName("softUpdateBanner")
        self._update_banner.setFixedHeight(26)
        self._update_banner.setStyleSheet(
            "#softUpdateBanner{"
            "background: rgba(76, 194, 255, 22);"
            "border: 1px solid rgba(76, 194, 255, 95);"
            "border-radius: 7px;"
            "}"
        )
        ubl = QHBoxLayout(self._update_banner)
        ubl.setContentsMargins(10, 2, 6, 2)
        ubl.setSpacing(8)

        self._update_banner_lbl = QLabel("", self._update_banner)
        self._update_banner_lbl.setStyleSheet(
            f"color:{FLUENT_ACCENT_LIGHT};font-family:'{FONT_UI}';font-size:11px;font-weight:600;background:transparent;"
        )
        self._btn_banner_download = QPushButton("Татах", self._update_banner)
        self._btn_banner_download.setCursor(Qt.PointingHandCursor)
        self._btn_banner_download.setFixedHeight(20)
        self._btn_banner_download.setStyleSheet(
            f"QPushButton{{background:#0078D4;color:#FFFFFF;border:none;border-radius:5px;"
            f"padding:0 10px;font-family:'{FONT_UI}';font-size:11px;font-weight:600;}}"
            f"QPushButton:hover{{background:#1988DF;}}"
        )
        self._btn_banner_download.clicked.connect(self._on_banner_download_clicked)

        self._btn_banner_close = QPushButton("✕", self._update_banner)
        self._btn_banner_close.setCursor(Qt.PointingHandCursor)
        self._btn_banner_close.setFixedSize(18, 18)
        self._btn_banner_close.setStyleSheet(
            f"QPushButton{{background:transparent;color:{MUTED};border:none;font-size:11px;font-weight:700;}}"
            f"QPushButton:hover{{color:{TEXT};}}"
        )
        self._btn_banner_close.clicked.connect(lambda: self._update_banner.setVisible(False))

        ubl.addWidget(self._update_banner_lbl)
        ubl.addWidget(self._btn_banner_download)
        ubl.addWidget(self._btn_banner_close)
        self._update_banner.setVisible(False)

        insert_idx = max(0, self.titleBar.hBoxLayout.count() - 1)
        self.titleBar.hBoxLayout.insertWidget(insert_idx, self._update_banner, 0, Qt.AlignRight | Qt.AlignVCenter)
        self.titleBar.hBoxLayout.insertSpacing(insert_idx + 1, 8)

    def _init_navigation(self):
        self.navigationInterface.setExpandWidth(232)
        self.navigationInterface.setMinimumExpandWidth(1080)
        self.navigationInterface.setReturnButtonVisible(False)
        self.navigationInterface.setAcrylicEnabled(True)

    def _init_pages(self):
        self.download_page = DownloadPage(self.task_manager, self.db)
        self.browser_page = BrowserPage(self.task_manager, self.db)
        self.history_page = TaskListPage(
            "Таталтын түүх",
            "Бүх таталтын түүх, шүүлтүүр болон дахин татах удирдлага.",
            self.task_manager,
            self.db,
            mode="ALL",
        )
        self.active_page = TaskListPage(
            "Татаж байгаа",
            "Одоо татагдаж буй болон түр зогсоосон таталтууд.",
            self.task_manager,
            self.db,
            mode="ACTIVE",
        )
        self.completed_page = TaskListPage(
            "Дууссан файлууд",
            "Амжилттай татагдсан файлууд — шууд тоглуулах болон хавтас нээх.",
            self.task_manager,
            self.db,
            mode="COMPLETED",
        )
        self.converter_page = ConverterPage()
        self.playlist_page = PlaylistPage(self.task_manager)
        self.saved_links_page = SavedLinksPage(self.db, self.task_manager)
        self.settings_page = SettingsPage(self.db, self.task_manager)
        self.about_page = AboutPage(on_before_exit=self._cleanup_before_exit)

        self.pages = [
            self.download_page,
            self.browser_page,
            self.playlist_page,
            self.converter_page,
            self.saved_links_page,
            self.history_page,
            self.active_page,
            self.completed_page,
            self.settings_page,
            self.about_page,
        ]

        route_names = [
            "downloadPage",
            "browserPage",
            "playlistPage",
            "converterPage",
            "savedLinksPage",
            "historyPage",
            "activePage",
            "completedPage",
            "settingsPage",
            "aboutPage",
        ]
        for page, name in zip(self.pages, route_names):
            page.setObjectName(name)

        # Disable PopUpAniStackedWidget slide animation so rapid/live page switches never tear frames
        self.stackedWidget.setAnimationEnabled(False)
        # Preserve inner workspace padding expected by pages inside StackedWidget
        self.stackedWidget.hBoxLayout.setContentsMargins(18, 12, 18, 12)

        # Primary capture & playlists
        self.addSubInterface(self.download_page, FIF.DOWNLOAD, "Татах", isTransparent=True)
        self.addSubInterface(self.browser_page, FIF.GLOBE, "Вэб хөтөч", isTransparent=True)
        self.addSubInterface(self.playlist_page, FIF.LIBRARY, "Playlist татах", isTransparent=True)
        self.addSubInterface(self.converter_page, FIF.CUT, "Хөрвүүлэгч", isTransparent=True)
        self.addSubInterface(self.saved_links_page, FIF.LINK, "Хадгалсан линкүүд", isTransparent=True)

        self.navigationInterface.addSeparator(NavigationItemPosition.TOP)

        # Queue & history
        self.addSubInterface(self.active_page, FIF.CLOUD_DOWNLOAD, "Татаж байгаа", isTransparent=True)
        self.addSubInterface(self.completed_page, FIF.COMPLETED, "Дууссан файлууд", isTransparent=True)
        self.addSubInterface(self.history_page, FIF.HISTORY, "Таталтын түүх", isTransparent=True)

        # Bottom system navigation
        self.navigationInterface.addSeparator(NavigationItemPosition.BOTTOM)
        self.addSubInterface(
            self.settings_page,
            FIF.SETTING,
            "Тохиргоо",
            position=NavigationItemPosition.BOTTOM,
            isTransparent=True,
        )
        self.addSubInterface(
            self.about_page,
            FIF.INFO,
            "Бидний тухай",
            position=NavigationItemPosition.BOTTOM,
            isTransparent=True,
        )

        self.edition_footer = EditionFooterWidget(self.navigationInterface)
        self.navigationInterface.addWidget(
            routeKey="editionFooter",
            widget=self.edition_footer,
            onClick=lambda: self.switchTo(self.about_page),
            position=NavigationItemPosition.BOTTOM,
            tooltip=f"b1no Media • v{APP_VERSION}",
        )

        self.stackedWidget.currentChanged.connect(self._on_page_changed)
        self.settings_page.settings_saved.connect(self._on_settings_saved)
        self.switch_page(0)

    def _init_clipboard_monitor(self):
        cfg = self.db.get_all_settings()
        enabled = str(cfg.get("clipboard_monitor", "1")) != "0"
        self.clipboard_monitor = ClipboardMonitor(
            enabled=enabled,
            should_ignore=self._should_ignore_clipboard_url,
            parent=self,
        )
        self.clipboard_monitor.url_detected.connect(self._on_clipboard_url)

    def _should_ignore_clipboard_url(self, url: str) -> bool:
        if hasattr(self, "download_page"):
            cur = self.download_page.url_input.text().strip()
            if cur == url and (not self.download_page.btn_analyze.isEnabled() or bool(self.download_page.analyzed_meta)):
                return True
        return False

    def _on_clipboard_url(self, url: str):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        try:
            self.switchTo(self.download_page)
            if self.isMinimized():
                self.showNormal()
            elif not self.isVisible():
                self.show()
            self.raise_()
            self.activateWindow()
            self.download_page.accept_clipboard_url(url)
        except RuntimeError:
            pass

    def _on_settings_saved(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        cfg = self.db.get_all_settings()
        if hasattr(self, "clipboard_monitor"):
            self.clipboard_monitor.set_enabled(str(cfg.get("clipboard_monitor", "1")) != "0")

    def _start_auto_update_check(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        if self._auto_updater is not None and self._auto_updater.isRunning():
            return
        self._auto_updater = UpdateCheckerThread(manual=False, parent=self)
        self._auto_updater.update_available.connect(self._on_auto_update_available)
        self._auto_updater.start()

    def _show_soft_update_banner(self, info: dict):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self) or not isinstance(info, dict):
            return
        self._pending_update_info = dict(info)
        latest = str(info.get("latest_version") or "").strip()
        ver_tag = f"v{latest}" if latest else ""
        self._update_banner_lbl.setText(f"Шинэ хувилбар бэлэн: {ver_tag}")
        self._update_banner.setVisible(True)
        if hasattr(self, "about_page") and shiboken6.isValid(self.about_page):
            self.about_page.show_update_banner(info)

    def _on_banner_download_clicked(self):
        if not self._pending_update_info:
            return
        prompt_and_install_update(self, self._pending_update_info, on_before_exit=self._cleanup_before_exit)

    def _on_auto_update_available(self, info: dict):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        self._show_soft_update_banner(info)

    def _cleanup_before_exit(self):
        self._alive = False
        if hasattr(self, "_update_check_timer"):
            self._update_check_timer.stop()
        if hasattr(self, "clipboard_monitor"):
            self.clipboard_monitor.set_enabled(False)
        if hasattr(self, "browser_page") and hasattr(self.browser_page, "bridge"):
            self.browser_page.bridge.stop()
        if hasattr(self, "converter_page"):
            self.converter_page.shutdown()
        self.close()

    def closeEvent(self, event):
        self._alive = False
        if hasattr(self, "_update_check_timer"):
            self._update_check_timer.stop()
        if hasattr(self, "clipboard_monitor"):
            self.clipboard_monitor.set_enabled(False)
        if hasattr(self, "browser_page") and hasattr(self.browser_page, "bridge"):
            self.browser_page.bridge.stop()
        if hasattr(self, "converter_page"):
            self.converter_page.shutdown()
        if self._auto_updater is not None and self._auto_updater.isRunning():
            self._auto_updater.wait(1500)
        if hasattr(self, "about_page") and getattr(self.about_page, "_checker", None) is not None:
            if self.about_page._checker.isRunning():
                self.about_page._checker.wait(1500)
        if hasattr(self, "about_page") and getattr(self.about_page, "_ytdlp_updater", None) is not None:
            if self.about_page._ytdlp_updater.isRunning():
                self.about_page._ytdlp_updater.wait(1500)
        super().closeEvent(event)

    def _on_page_changed(self, _index: int):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        page = self.stackedWidget.currentWidget()
        if page is not None and hasattr(page, "refresh"):
            page_ref = weakref.ref(page)
            self_ref = weakref.ref(self)
            QTimer.singleShot(0, lambda sr=self_ref, pr=page_ref: MainWindow._safe_refresh_page(sr, pr))

    @staticmethod
    def _safe_refresh_page(self_ref: weakref.ref, page_ref: weakref.ref):
        try:
            win = self_ref()
            page = page_ref()
            if win is None or page is None or not getattr(win, "_alive", False):
                return
            if shiboken6.isValid(win) and shiboken6.isValid(page):
                if win.stackedWidget.currentWidget() is page and hasattr(page, "refresh"):
                    page.refresh()
        except RuntimeError:
            pass

    def switch_page(self, idx: int):
        if 0 <= idx < len(self.pages):
            page = self.pages[idx]
            if self.stackedWidget.currentWidget() is page:
                if hasattr(page, "refresh"):
                    page.refresh()
                return
            self.switchTo(page)
