import sys
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
)
from core.updater import (
    APP_VERSION,
    UpdateCheckerThread,
    UpdateDownloaderThread,
    YtDlpUpdaterThread,
    get_ytdlp_version,
    launch_installer_and_quit,
)
from ui.theme import CYAN, GREEN, MUTED, TEXT, create_app_icon, resolve_asset_path
from widgets.neon_widgets import NeonCard


class _UpdateDownloadDialog(MessageBoxBase):
    """Modal Fluent progress dialog while downloading a new Setup.exe release."""

    def __init__(
        self,
        download_url: str,
        latest_version: str,
        parent=None,
        on_before_exit: Optional[Callable[[], None]] = None,
    ):
        super().__init__(parent)
        self._on_before_exit = on_before_exit
        self._cancelled_by_user = False

        self.titleLabel = SubtitleLabel(f"Шинэчлэлт татаж байна (v{latest_version})", self)
        self.statusLabel = BodyLabel("Downloads хавтас руу татахад бэлтгэж байна...", self)
        self.statusLabel.setWordWrap(True)
        self.progressBar = ProgressBar(self)
        self.progressBar.setRange(0, 100)
        self.progressBar.setValue(0)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.statusLabel)
        self.viewLayout.addWidget(self.progressBar)

        self.yesButton.hide()
        self.cancelButton.setText("Цуцлах")
        self.widget.setMinimumWidth(420)

        self.downloader = UpdateDownloaderThread(
            download_url=download_url,
            auto_launch=False,
            parent=self,
        )
        self.downloader.progress.connect(self._on_progress)
        self.downloader.bytes_progress.connect(self._on_bytes_progress)
        self.downloader.download_finished.connect(self._on_finished)
        self.downloader.download_failed.connect(self._on_failed)
        self.downloader.start()

    def _on_progress(self, pct: int):
        if pct < 0:
            self.progressBar.setRange(0, 0)
        else:
            if self.progressBar.maximum() == 0:
                self.progressBar.setRange(0, 100)
            self.progressBar.setValue(pct)

    def _on_bytes_progress(self, downloaded: int, total: int):
        dl_mb = downloaded / (1024 * 1024)
        if total > 0:
            tot_mb = total / (1024 * 1024)
            pct = min(100, int(downloaded * 100 / total))
            self.statusLabel.setText(f"Татаж байна: {dl_mb:.1f} / {tot_mb:.1f} MB ({pct}%)")
        else:
            self.statusLabel.setText(f"Татаж байна: {dl_mb:.1f} MB")

    def _on_finished(self, installer_path: str):
        self.accept()
        launch_installer_and_quit(installer_path, on_before_exit=self._on_before_exit)

    def _on_failed(self, error_msg: str):
        if not self._cancelled_by_user:
            InfoBar.error(
                title="Таталт амжилтгүй боллоо",
                content=error_msg or "Шинэчлэлт татах үед алдаа гарлаа.",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
                parent=self.parent() or self,
            )
        super().reject()

    def reject(self):
        self._cancelled_by_user = True
        if self.downloader.isRunning():
            self.downloader.cancel()
            self.downloader.wait(2000)
        super().reject()


def prompt_and_install_update(
    parent,
    info: dict,
    on_before_exit: Optional[Callable[[], None]] = None,
) -> bool:
    """Show Fluent prompt asking whether to download and install the newer version."""
    latest = str(info.get("latest_version") or "").strip()
    release_date = str(info.get("release_date") or "").strip()
    notes = str(info.get("release_notes") or "").strip()
    download_url = str(info.get("download_url") or "").strip()

    lines = [
        f"Одоогийн хувилбар: v{APP_VERSION}",
        f"Шинэ хувилбар: v{latest}" + (f" ({release_date})" if release_date else ""),
    ]
    if notes:
        lines.append(f"\nӨөрчлөлтүүд:\n{notes}")
    lines.append("\nШууд татаж суулгах уу?")

    box = MessageBox(f"Шинэ хувилбар бэлэн боллоо (v{latest})", "\n".join(lines), parent)
    box.yesButton.setText("Татах ба суулгах")
    box.cancelButton.setText("Дараа")
    if not box.exec():
        return False

    if not download_url:
        InfoBar.warning(
            title="Татах холбоос олдсонгүй",
            content="versions.json дотор download_url хоосон байна.",
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=parent,
        )
        return False

    dlg = _UpdateDownloadDialog(
        download_url=download_url,
        latest_version=latest,
        parent=parent,
        on_before_exit=on_before_exit,
    )
    dlg.exec()
    return True


class SimplePage(QWidget):
    def __init__(self, title, desc, color=CYAN):
        super().__init__()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        card = NeonCard(12, True)
        l = QVBoxLayout(card)
        l.setContentsMargins(28, 28, 28, 28)
        l.setSpacing(10)

        h = TitleLabel(title)
        h.setStyleSheet(f"color:{color};background:transparent;")
        d = BodyLabel(desc)
        d.setWordWrap(True)
        d.setStyleSheet(f"color:{TEXT};font-size:14px;background:transparent;")

        l.addWidget(h)
        l.addWidget(d)
        l.addStretch()
        root.addWidget(card)


class HistoryPage(SimplePage):
    def __init__(self):
        super().__init__('Таталтын түүх', 'SQLite history, search and filters will be connected in V5.3.', CYAN)


class ActivePage(SimplePage):
    def __init__(self):
        super().__init__('Татаж байгаа', 'Queue manager and 3 concurrent downloads will be connected in V5.2.', CYAN)


class CompletedPage(SimplePage):
    def __init__(self):
        super().__init__('Дууссан файлууд', 'Completed downloads with open folder and play actions.', GREEN)


class PlaylistPage(SimplePage):
    def __init__(self):
        super().__init__('Playlist татах', 'Batch playlist downloading will be connected in V5.3.', CYAN)


class BrowserPage(SimplePage):
    def __init__(self):
        super().__init__('Хөтөч', 'Built-in browser / URL helper placeholder.', CYAN)


class SavedLinksPage(SimplePage):
    def __init__(self):
        super().__init__('Хадгалсан линкүүд', 'Saved URLs and quick access list.', CYAN)


class SettingsPage(SimplePage):
    def __init__(self):
        super().__init__('Тохиргоо', 'Theme, folder, concurrent downloads, ffmpeg status.', CYAN)


class AboutPage(QWidget):
    def __init__(self, on_before_exit: Optional[Callable[[], None]] = None):
        super().__init__()
        self._on_before_exit = on_before_exit
        self._checker: Optional[UpdateCheckerThread] = None
        self._ytdlp_updater: Optional[YtDlpUpdaterThread] = None
        self._pending_update_info: Optional[dict] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        hero = NeonCard(12, True)
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(26, 24, 26, 24)
        hl.setSpacing(18)

        png_path = resolve_asset_path("assets/app_icon.png")
        if png_path.exists():
            logo = QLabel(hero)
            logo.setFixedSize(56, 56)
            logo.setStyleSheet("background:transparent;")
            pix = QPixmap(str(png_path)).scaled(56, 56, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            logo.setPixmap(pix)
        else:
            logo = IconWidget(create_app_icon(), hero)
            logo.setFixedSize(56, 56)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        title = TitleLabel("b1no Media")
        platform_label = "macOS" if sys.platform == "darwin" else "Windows 11"
        sub = BodyLabel(f"{platform_label} Fluent 2 Edition  •  v{APP_VERSION}")
        sub.setStyleSheet(f"color:{CYAN};font-size:13px;font-weight:600;background:transparent;")
        desc = CaptionLabel(
            "Олон платформ, HLS/m3u8 урсгал баригч, плейлист бөөнөөр татах, хурд хязгаарлагч болон SQLite түүхийн удирдлага."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")

        update_row = QHBoxLayout()
        update_row.setContentsMargins(0, 6, 0, 0)
        update_row.setSpacing(12)

        self.btn_check_update = PrimaryPushButton(FIF.SYNC, "Шинэчлэл шалгах", hero)
        self.btn_check_update.setCursor(Qt.PointingHandCursor)
        self.btn_check_update.clicked.connect(self.check_for_updates)

        self.update_status_lbl = CaptionLabel(f"Одоогийн хувилбар: v{APP_VERSION}", hero)
        self.update_status_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")

        update_row.addWidget(self.btn_check_update)
        update_row.addWidget(self.update_status_lbl, 1)

        ytdlp_row = QHBoxLayout()
        ytdlp_row.setContentsMargins(0, 4, 0, 0)
        ytdlp_row.setSpacing(12)

        self.btn_update_ytdlp = PushButton(FIF.CLOUD_DOWNLOAD, "yt-dlp хөдөлгүүр шинэчлэх", hero)
        self.btn_update_ytdlp.setCursor(Qt.PointingHandCursor)
        self.btn_update_ytdlp.clicked.connect(self.update_ytdlp_engine)

        self.ytdlp_status_lbl = CaptionLabel(f"yt-dlp хөдөлгүүр: v{get_ytdlp_version()}", hero)
        self.ytdlp_status_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")

        ytdlp_row.addWidget(self.btn_update_ytdlp)
        ytdlp_row.addWidget(self.ytdlp_status_lbl, 1)

        text_col.addWidget(title)
        text_col.addWidget(sub)
        text_col.addSpacing(4)
        text_col.addWidget(desc)
        text_col.addLayout(update_row)
        text_col.addLayout(ytdlp_row)

        self.update_banner = CardWidget(hero)
        self.update_banner.setBorderRadius(10)
        self.update_banner.setClickEnabled(False)
        self.update_banner.setFixedWidth(252)
        self.update_banner.setStyleSheet(
            "CardWidget{background:rgba(76, 194, 255, 18);border:1px solid rgba(76, 194, 255, 95);}"
        )
        ubl = QVBoxLayout(self.update_banner)
        ubl.setContentsMargins(14, 12, 14, 12)
        ubl.setSpacing(6)

        ub_top = QHBoxLayout()
        ub_top.setSpacing(6)
        self.update_banner_title = StrongBodyLabel("Шинэ хувилбар бэлэн", self.update_banner)
        self.update_banner_title.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:700;background:transparent;")
        self.btn_banner_dismiss = PushButton("✕", self.update_banner)
        self.btn_banner_dismiss.setFixedSize(24, 24)
        self.btn_banner_dismiss.setCursor(Qt.PointingHandCursor)
        self.btn_banner_dismiss.clicked.connect(lambda: self.update_banner.setVisible(False))
        ub_top.addWidget(self.update_banner_title, 1)
        ub_top.addWidget(self.btn_banner_dismiss)
        ubl.addLayout(ub_top)

        self.update_banner_sub = CaptionLabel("", self.update_banner)
        self.update_banner_sub.setWordWrap(True)
        self.update_banner_sub.setStyleSheet(f"color:{TEXT};font-size:11px;background:transparent;")
        ubl.addWidget(self.update_banner_sub)

        self.btn_banner_download = PrimaryPushButton(FIF.DOWNLOAD, "Шинэ хувилбар татах", self.update_banner)
        self.btn_banner_download.setFixedHeight(30)
        self.btn_banner_download.setCursor(Qt.PointingHandCursor)
        self.btn_banner_download.clicked.connect(self._on_banner_download_clicked)
        ubl.addWidget(self.btn_banner_download)
        self.update_banner.setVisible(False)

        hl.addWidget(logo, 0, Qt.AlignTop)
        hl.addLayout(text_col, 1)
        hl.addWidget(self.update_banner, 0, Qt.AlignVCenter)
        root.addWidget(hero)

        specs = NeonCard(12, False)
        sl = QVBoxLayout(specs)
        sl.setContentsMargins(24, 20, 24, 20)
        sl.setSpacing(14)

        hdr = SubtitleLabel("Системийн бүтэц")
        sl.addWidget(hdr)

        grid = QGridLayout()
        grid.setSpacing(12)
        items = [
            (FIF.APPLICATION, "UI Framework", "PySide6 + QFluentWidgets (Fluent 2)"),
            (FIF.CLOUD_DOWNLOAD, "Download Engine", "yt-dlp + FFmpeg / Deno Runtime"),
            (FIF.GLOBE, "Browser Companion", "Chrome/Edge Extension + HTTP Bridge (127.0.0.1:17890)"),
            (FIF.HISTORY, "Local Storage", "SQLite Database (History, Queue, Settings)"),
        ]
        for idx, (ico, label, val) in enumerate(items):
            tile = CardWidget()
            tile.setBorderRadius(10)
            tile.setClickEnabled(False)
            tl = QHBoxLayout(tile)
            tl.setContentsMargins(16, 14, 16, 14)
            tl.setSpacing(12)

            w_ico = IconWidget(ico, tile)
            w_ico.setFixedSize(20, 20)

            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(StrongBodyLabel(label))
            v_lbl = CaptionLabel(val)
            v_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
            col.addWidget(v_lbl)

            tl.addWidget(w_ico)
            tl.addLayout(col, 1)
            grid.addWidget(tile, idx // 2, idx % 2)

        sl.addLayout(grid)
        root.addWidget(specs)
        root.addStretch()

    def check_for_updates(self):
        if self._checker is not None and self._checker.isRunning():
            return
        self.btn_check_update.setEnabled(False)
        self.update_status_lbl.setText("Шинэчлэл шалгаж байна...")

        self._checker = UpdateCheckerThread(manual=True, parent=self)
        self._checker.update_available.connect(self._on_manual_update_available)
        self._checker.up_to_date.connect(self._on_manual_up_to_date)
        self._checker.check_failed.connect(self._on_manual_check_failed)
        self._checker.finished.connect(self._on_check_finished)
        self._checker.start()

    def _on_check_finished(self):
        self.btn_check_update.setEnabled(True)

    def show_update_banner(self, info: dict):
        if not isinstance(info, dict):
            return
        self._pending_update_info = dict(info)
        latest = str(info.get("latest_version") or "").strip()
        rel_date = str(info.get("release_date") or "").strip()
        notes = str(info.get("release_notes") or "").strip()
        ver_tag = f"v{latest}" if latest else ""

        self.update_status_lbl.setText(f"Шинэ хувилбар бэлэн: {ver_tag}")
        self.update_status_lbl.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")

        self.update_banner_title.setText(f"Шинэ хувилбар бэлэн: {ver_tag}")
        sub_parts = []
        if rel_date:
            sub_parts.append(f"Огноо: {rel_date}")
        if notes:
            short_notes = notes if len(notes) <= 84 else notes[:81] + "..."
            sub_parts.append(short_notes)
        self.update_banner_sub.setText("\n".join(sub_parts) or "Татах товчийг дарж шинэчилнэ үү.")
        self.update_banner.setVisible(True)

    def _on_banner_download_clicked(self):
        if not self._pending_update_info:
            return
        host = self.window() if self.window() is not None else self
        prompt_and_install_update(host, self._pending_update_info, on_before_exit=self._on_before_exit)

    def _on_manual_update_available(self, info: dict):
        self.show_update_banner(info)
        host = self.window()
        if host is not None and hasattr(host, "_show_soft_update_banner"):
            host._show_soft_update_banner(info)

    def _on_manual_up_to_date(self, current_ver: str):
        self.update_status_lbl.setText(f"Хамгийн сүүлийн хувилбар байна (v{current_ver}).")
        self.update_status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;background:transparent;")
        InfoBar.success(
            title="Шинэчлэл шалгалт",
            content=f"Та хамгийн сүүлийн хувилбарыг (v{current_ver}) ашиглаж байна.",
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
            parent=self.window() or self,
        )

    def _on_manual_check_failed(self, _error_msg: str):
        self.update_status_lbl.setText("Шинэчлэл шалгаж чадсангүй — интернэт холболтоо шалгана уу.")
        self.update_status_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
        InfoBar.warning(
            title="Шалгалт амжилтгүй",
            content="Шинэчлэлийн мэдээлэл татаж чадсангүй. Интернэт холболтоо шалгана уу.",
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=self.window() or self,
        )

    def update_ytdlp_engine(self):
        if self._ytdlp_updater is not None and self._ytdlp_updater.isRunning():
            return
        self.btn_update_ytdlp.setEnabled(False)
        self.ytdlp_status_lbl.setText("yt-dlp хөдөлгүүр шинэчилж байна...")
        self.ytdlp_status_lbl.setStyleSheet(f"color:{CYAN};font-size:12px;background:transparent;")

        self._ytdlp_updater = YtDlpUpdaterThread(parent=self)
        self._ytdlp_updater.progress_message.connect(self.ytdlp_status_lbl.setText)
        self._ytdlp_updater.finished_ok.connect(self._on_ytdlp_update_ok)
        self._ytdlp_updater.failed.connect(self._on_ytdlp_update_failed)
        self._ytdlp_updater.finished.connect(self._on_ytdlp_update_finished)
        self._ytdlp_updater.start()

    def _on_ytdlp_update_finished(self):
        self.btn_update_ytdlp.setEnabled(True)

    def _on_ytdlp_update_ok(self, msg: str):
        self.ytdlp_status_lbl.setText(msg)
        self.ytdlp_status_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;background:transparent;")
        InfoBar.success(
            title="yt-dlp хөдөлгүүр",
            content=msg,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=self.window() or self,
        )

    def _on_ytdlp_update_failed(self, err: str):
        self.ytdlp_status_lbl.setText(f"yt-dlp шинэчлэл амжилтгүй: {err[:90]}")
        self.ytdlp_status_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
        InfoBar.warning(
            title="yt-dlp шинэчлэл амжилтгүй",
            content=err[:200],
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self.window() or self,
        )
