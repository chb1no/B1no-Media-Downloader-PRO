from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QButtonGroup, QFileDialog
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    Theme,
)
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, ORANGE, RED, TEXT
from widgets.neon_widgets import NeonCard, NeonButton, ProgressRing, GraphWidget
from core.models import DownloadTask, DownloadStatus
from app.task_manager import TaskManager
from database.db_manager import DatabaseManager


class SoftButton(PushButton):
    """Fluent 2 secondary button preserving SoftButton compatibility."""

    def __init__(self, text, accent=CYAN, icon=None):
        if icon is not None:
            super().__init__(icon, text)
        else:
            super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(38)


class FormatCard(QPushButton):
    """Fluent 2 selectable format tile with vector FluentIcon."""

    def __init__(self, title: str, sub: str, icon: FIF):
        super().__init__()
        self.format_key = title
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(70)

        l = QVBoxLayout(self)
        l.setContentsMargins(8, 6, 8, 6)
        l.setSpacing(2)
        l.setAlignment(Qt.AlignCenter)

        self.ico = IconWidget(icon, self)
        self.ico.setFixedSize(17, 17)
        self.ico.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.t_lbl = QLabel(title, self)
        self.t_lbl.setAlignment(Qt.AlignCenter)
        self.t_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.s_lbl = QLabel(sub, self)
        self.s_lbl.setAlignment(Qt.AlignCenter)
        self.s_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        l.addWidget(self.ico, 0, Qt.AlignCenter)
        l.addWidget(self.t_lbl)
        l.addWidget(self.s_lbl)

        self.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 255, 255, 9);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 10px;
            }}
            QPushButton:hover {{
                background: rgba(255, 255, 255, 16);
                border: 1px solid rgba(255, 255, 255, 34);
            }}
            QPushButton:checked {{
                background: rgba(0, 120, 212, 52);
                border: 1.5px solid {CYAN};
            }}
            QPushButton:disabled {{
                background: rgba(255, 255, 255, 3);
                border: 1px solid rgba(255, 255, 255, 8);
            }}
        """)
        self._refresh_text_style()

    def _refresh_text_style(self):
        enabled = self.isEnabled()
        t_color = TEXT if enabled else "rgba(255, 255, 255, 72)"
        s_color = MUTED if enabled else "rgba(255, 255, 255, 48)"
        self.t_lbl.setStyleSheet(
            f"color:{t_color};font-family:'{FONT_UI}';font-size:13px;font-weight:700;background:transparent;border:none;"
        )
        self.s_lbl.setStyleSheet(
            f"color:{s_color};font-family:'{FONT_UI}';font-size:11px;font-weight:600;background:transparent;border:none;"
        )

    def changeEvent(self, event):
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.EnabledChange:
            self.setCursor(Qt.PointingHandCursor if self.isEnabled() else Qt.ArrowCursor)
            self._refresh_text_style()


class DownloadPage(QWidget):
    def __init__(self, task_manager: TaskManager, db: DatabaseManager):
        super().__init__()
        self.db = db
        self.task_manager = task_manager
        self.save_dir = str(Path.home() / "Downloads")
        self.current_task_id: str | None = None
        self.analyzed_meta: dict = {}

        self._build()
        self._connect_signals()
        self._refresh_recent()

    def label(self, text, color=CYAN):
        q = CaptionLabel(text)
        q.setStyleSheet(
            f"color:{color};font-family:'{FONT_UI}';font-size:11px;font-weight:700;"
            f"letter-spacing:1.2px;background:transparent;border:none;"
        )
        return q

    def _build(self):
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        # --- ТӨВ ХЭСЭГ ---
        center = QVBoxLayout()
        center.setSpacing(14)
        root.addLayout(center, 1)

        # 1. URL ОРУУЛАХ КАРТ
        url_card = NeonCard(12, True)
        ul = QVBoxLayout(url_card)
        ul.setContentsMargins(20, 16, 20, 16)
        ul.setSpacing(12)

        top_hdr = QHBoxLayout()
        top_hdr.addWidget(self.label("DOWNLOAD SOURCE"))
        top_hdr.addStretch()

        cookie_lbl = CaptionLabel("403 Bypass Cookie:")
        cookie_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        self.cookie_combo = ComboBox()
        self.cookie_combo.addItems(["Auto (No Cookie)", "Chrome", "Edge", "Firefox"])
        self.cookie_combo.setFixedWidth(165)
        top_hdr.addWidget(cookie_lbl)
        top_hdr.addSpacing(6)
        top_hdr.addWidget(self.cookie_combo)
        ul.addLayout(top_hdr)

        url_row = QHBoxLayout()
        url_row.setSpacing(10)
        self.url_input = LineEdit()
        self.url_input.setPlaceholderText("Paste YouTube or Video URL...")
        self.url_input.setClearButtonEnabled(True)
        self.url_input.setFixedHeight(40)

        self.btn_paste = PushButton(FIF.PASTE, "PASTE")
        self.btn_paste.setFixedHeight(40)
        self.btn_paste.setCursor(Qt.PointingHandCursor)

        self.btn_analyze = PushButton(FIF.SEARCH, "ANALYZE")
        self.btn_analyze.setFixedHeight(40)
        self.btn_analyze.setCursor(Qt.PointingHandCursor)

        url_row.addWidget(self.url_input, 1)
        url_row.addWidget(self.btn_paste)
        url_row.addWidget(self.btn_analyze)
        ul.addLayout(url_row)
        center.addWidget(url_card)

        # 2. VIDEO PREVIEW КАРТ (Thumbnail зурагтай)
        preview = NeonCard(12)
        pl = QHBoxLayout(preview)
        pl.setContentsMargins(20, 16, 20, 16)
        pl.setSpacing(18)

        self.thumb_lbl = QLabel()
        self.thumb_lbl.setAlignment(Qt.AlignCenter)
        self.thumb_lbl.setFixedSize(214, 122)
        self.thumb_lbl.setPixmap(FIF.VIDEO.icon(Theme.DARK, QColor(CYAN)).pixmap(34, 34))
        self.thumb_lbl.setStyleSheet(
            "background: rgba(255, 255, 255, 8);"
            "border-radius: 10px;"
            "border: 1px solid rgba(255, 255, 255, 18);"
        )

        info = QVBoxLayout()
        info.setSpacing(4)
        self.preview_title = SubtitleLabel("VIDEO PREVIEW")
        self.preview_title.setWordWrap(True)
        self.preview_sub = BodyLabel("Линкээ оруулаад ANALYZE эсвэл шууд START DOWNLOAD дарна уу.")
        self.preview_sub.setWordWrap(True)
        self.preview_sub.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")

        self.preview_meta = CaptionLabel("Platform: —   |   Duration: —   |   Quality: —   |   Size: —")
        self.preview_meta.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:700;background:transparent;")

        info.addStretch()
        info.addWidget(self.preview_title)
        info.addWidget(self.preview_sub)
        info.addSpacing(4)
        info.addWidget(self.preview_meta)
        info.addStretch()

        pl.addWidget(self.thumb_lbl)
        pl.addLayout(info, 1)
        center.addWidget(preview)

        # 3. FORMAT SELECTOR
        fmt = NeonCard(12)
        fl = QVBoxLayout(fmt)
        fl.setContentsMargins(20, 16, 20, 16)
        fl.setSpacing(12)

        fmt_hdr = QHBoxLayout()
        fmt_hdr.addWidget(self.label("FORMAT SELECTOR"))
        fmt_hdr.addStretch()
        self.chk_premiere_h264 = CheckBox("Стандарт H.264 (MP4)")
        self.chk_premiere_h264.setToolTip(
            "AV1/VP9/HEVC биш бүх монтаж болон тоглуулагчид гацахгүй H.264 + AAC MP4 болгож татах/хөрвүүлнэ (нягтралыг унагахгүй)."
        )
        fmt_hdr.addWidget(self.chk_premiere_h264)
        fl.addLayout(fmt_hdr)

        grid = QGridLayout()
        grid.setSpacing(10)
        self.format_group = QButtonGroup(self)
        self.format_group.setExclusive(True)
        self.format_buttons: dict[str, FormatCard] = {}

        formats = [
            ("BEST", "Max MP4", FIF.CERTIFICATE),
            ("2160p", "4K", FIF.VIDEO),
            ("1440p", "2K", FIF.VIDEO),
            ("1080p", "Full HD", FIF.VIDEO),
            ("720p", "HD", FIF.VIDEO),
            ("480p", "SD", FIF.VIDEO),
            ("360p", "Small", FIF.VIDEO),
            ("MP3 HQ", "320 kbps", FIF.MUSIC),
            ("MP3", "192 kbps", FIF.MUSIC),
        ]
        for i, (title, sub, icon) in enumerate(formats):
            fc = FormatCard(title, sub, icon)
            if title == "BEST":
                fc.setChecked(True)
            self.format_buttons[title] = fc
            self.format_group.addButton(fc)
            grid.addWidget(fc, i // 5, i % 5)
        fl.addLayout(grid)
        self._apply_available_heights(None)
        center.addWidget(fmt)

        # 4. SAVE FOLDER
        folder = NeonCard(12)
        fo = QHBoxLayout(folder)
        fo.setContentsMargins(20, 12, 20, 12)
        fo.setSpacing(10)

        folder_ico = IconWidget(FIF.FOLDER, folder)
        folder_ico.setFixedSize(16, 16)
        self.folder_lbl = BodyLabel(self.save_dir)
        self.folder_lbl.setStyleSheet(f"color:{TEXT};font-size:13px;font-weight:600;background:transparent;")

        self.btn_browse = PushButton(FIF.FOLDER, "BROWSE")
        self.btn_browse.setFixedHeight(36)
        self.btn_browse.setCursor(Qt.PointingHandCursor)

        fo.addWidget(folder_ico)
        fo.addWidget(self.folder_lbl, 1)
        fo.addWidget(self.btn_browse)
        center.addWidget(folder)

        # 5. START / PAUSE / CANCEL BUTTONS
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(12)
        self.btn_start = PrimaryPushButton(FIF.DOWNLOAD, "START DOWNLOAD")
        self.btn_start.setFixedHeight(50)
        self.btn_start.setCursor(Qt.PointingHandCursor)

        self.btn_pause = PushButton(FIF.PAUSE, "PAUSE")
        self.btn_pause.setFixedHeight(50)
        self.btn_pause.setCursor(Qt.PointingHandCursor)
        self.btn_pause.setVisible(False)

        self.btn_cancel = PushButton(FIF.CLOSE, "CANCEL")
        self.btn_cancel.setFixedHeight(50)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setVisible(False)

        ctrl_row.addWidget(self.btn_start, 1)
        ctrl_row.addWidget(self.btn_pause)
        ctrl_row.addWidget(self.btn_cancel)
        center.addLayout(ctrl_row)

        # --- БАРУУН ХЭСЭГ ---
        right = QVBoxLayout()
        right.setSpacing(14)
        root.addLayout(right)

        active = NeonCard(12, True)
        active.setFixedWidth(350)
        al = QVBoxLayout(active)
        al.setContentsMargins(20, 16, 20, 16)
        al.setSpacing(10)
        al.addWidget(self.label("ACTIVE DOWNLOAD", CYAN))

        self.ring = ProgressRing(0)
        al.addWidget(self.ring, 0, Qt.AlignCenter)

        self.status_lbl = StrongBodyLabel("READY")
        self.status_lbl.setAlignment(Qt.AlignCenter)
        self.status_lbl.setStyleSheet(f"color:{CYAN};font-size:15px;font-weight:700;background:transparent;")
        al.addWidget(self.status_lbl)

        self.progress_bar = ProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        al.addWidget(self.progress_bar)

        w_speed, self.lbl_speed = self._stat_box(FIF.SPEED_HIGH, "Speed: —")
        w_eta, self.lbl_eta = self._stat_box(FIF.STOP_WATCH, "ETA: —")
        w_size, self.lbl_size = self._stat_box(FIF.DOCUMENT, "File Size: —")
        w_done, self.lbl_done = self._stat_box(FIF.DOWNLOAD, "Downloaded: —")
        for w in (w_speed, w_eta, w_size, w_done):
            al.addWidget(w)
        right.addWidget(active)

        graph_card = NeonCard(12)
        graph_card.setFixedWidth(350)
        gl = QVBoxLayout(graph_card)
        gl.setContentsMargins(20, 14, 20, 14)
        gl.setSpacing(6)
        gl.addWidget(self.label("SPEED GRAPH (MB/s)", CYAN))
        self.graph = GraphWidget()
        gl.addWidget(self.graph)
        right.addWidget(graph_card)

        recent = NeonCard(12)
        recent.setFixedWidth(350)
        self.recent_layout = QVBoxLayout(recent)
        self.recent_layout.setContentsMargins(20, 14, 20, 14)
        self.recent_layout.setSpacing(8)
        self.recent_layout.addWidget(self.label("RECENT FILES", CYAN))
        self.recent_items_box = QVBoxLayout()
        self.recent_items_box.setSpacing(6)
        self.recent_layout.addLayout(self.recent_items_box)
        self.recent_layout.addStretch()
        right.addWidget(recent, 1)

    def _stat_box(self, icon: FIF, text: str) -> tuple[QWidget, QLabel]:
        box = QWidget()
        box.setStyleSheet(
            "background: rgba(255, 255, 255, 7);"
            "border: 1px solid rgba(255, 255, 255, 14);"
            "border-radius: 8px;"
        )
        hl = QHBoxLayout(box)
        hl.setContentsMargins(10, 7, 10, 7)
        hl.setSpacing(8)

        ico = IconWidget(icon, box)
        ico.setFixedSize(14, 14)

        lbl = QLabel(text, box)
        lbl.setStyleSheet(f"color:{TEXT};font-size:12px;font-weight:600;background:transparent;border:none;")

        hl.addWidget(ico)
        hl.addWidget(lbl, 1)
        return box, lbl

    def _connect_signals(self):
        self.btn_paste.clicked.connect(self._on_paste)
        self.btn_analyze.clicked.connect(self._on_analyze)
        self.btn_browse.clicked.connect(self._on_browse)
        self.btn_start.clicked.connect(self._on_start_clicked)
        self.btn_pause.clicked.connect(self._on_pause_resume_clicked)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        self.cookie_combo.currentTextChanged.connect(self._on_cookie_changed)
        self.url_input.textChanged.connect(lambda _t: self._apply_available_heights(None))

        self.task_manager.analyze_finished.connect(self._on_analyze_done)
        self.task_manager.task_updated.connect(self._on_task_updated)
        self.task_manager.tasks_changed.connect(self._refresh_recent)

    def _on_cookie_changed(self, text: str):
        mapping = {"Chrome": "chrome", "Edge": "edge", "Firefox": "firefox"}
        self.task_manager.set_browser_cookies(mapping.get(text))

    def _on_paste(self):
        clip = QGuiApplication.clipboard().text().strip()
        if clip:
            self.url_input.setText(clip)

    def _on_browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Save Folder", self.save_dir)
        if folder:
            self.save_dir = folder
            self.folder_lbl.setText(self.save_dir)

    def _selected_format(self) -> str:
        btn = self.format_group.checkedButton()
        return getattr(btn, "format_key", "BEST")

    def _apply_available_heights(self, available_heights: set[int] | None):
        always_enabled = {"BEST", "MP3 HQ", "MP3"}
        for key, card in self.format_buttons.items():
            if key in always_enabled:
                card.setEnabled(True)
            elif available_heights is None:
                card.setEnabled(False)
            else:
                try:
                    h = int(key.rstrip("p"))
                except ValueError:
                    h = 0
                card.setEnabled(h in available_heights)
        checked = self.format_group.checkedButton()
        if checked is not None and not checked.isEnabled():
            self.format_buttons["BEST"].setChecked(True)

    def _on_analyze(self):
        url = self.url_input.text().strip()
        if not url:
            self.status_lbl.setText("ENTER URL FIRST")
            return
        self.btn_analyze.setEnabled(False)
        self.btn_analyze.setText("ANALYZING...")
        self.status_lbl.setText("ANALYZING...")
        self.preview_sub.setText("Медиа мэдээлэл болон өнгөц зураг татаж байна...")
        self.task_manager.analyze_url(url)

    def _on_analyze_done(self, res: dict):
        self.btn_analyze.setEnabled(True)
        self.btn_analyze.setText("ANALYZE")
        if res.get("ok"):
            self.analyzed_meta = res
            avail = {int(h) for h in (res.get("available_heights") or [])}
            self._apply_available_heights(avail)
            self.preview_title.setText(res["title"][:65])
            self.preview_sub.setText("Бэлэн боллоо. Форматаа сонгоод START DOWNLOAD дарна уу.")
            self.preview_meta.setText(
                f"Platform: {res['platform']}   |   Duration: {res['duration']}   |   "
                f"Quality: {res['resolution']} ({res['fps']})   |   Size: {res['filesize']}"
            )
            self.status_lbl.setText("READY TO DOWNLOAD")

            img_bytes = res.get("thumbnail_bytes")
            if img_bytes:
                pix = QPixmap()
                if pix.loadFromData(img_bytes):
                    scaled = pix.scaled(214, 122, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    self.thumb_lbl.setPixmap(scaled)
                    self.thumb_lbl.setText("")
        else:
            self.status_lbl.setText("ANALYZE ERROR")
            self.preview_sub.setText(f"Алдаа: {res.get('error', 'Unknown error')[:180]}")

    def _on_start_clicked(self):
        url = self.url_input.text().strip()
        if not url:
            self.status_lbl.setText("PASTE URL FIRST")
            return

        task = DownloadTask(
            url=url,
            format_code=self._selected_format(),
            save_dir=self.save_dir,
            title=self.analyzed_meta.get("title") or url,
            platform=self.analyzed_meta.get("platform") or "Web",
            duration=self.analyzed_meta.get("duration") or "—",
            resolution=self.analyzed_meta.get("resolution") or "—",
            premiere_h264=self.chk_premiere_h264.isChecked(),
        )
        self.current_task_id = task.task_id
        self.graph.reset()
        self.ring.setValue(0)
        self.progress_bar.setValue(0)
        self.btn_pause.setIcon(FIF.PAUSE)
        self.btn_pause.setText("PAUSE")
        self.btn_pause.setVisible(True)
        self.btn_cancel.setVisible(True)
        self.task_manager.start_download(task)

    def _on_pause_resume_clicked(self):
        if not self.current_task_id:
            return
        task = self.task_manager.active_tasks.get(self.current_task_id)
        if not task:
            return
        if task.status == DownloadStatus.PAUSED:
            self.btn_pause.setIcon(FIF.PAUSE)
            self.btn_pause.setText("PAUSE")
            self.task_manager.resume_task(self.current_task_id)
        else:
            self.btn_pause.setIcon(FIF.PLAY)
            self.btn_pause.setText("RESUME")
            self.status_lbl.setText("PAUSING...")
            self.task_manager.pause_task(self.current_task_id)

    def _on_cancel_clicked(self):
        if self.current_task_id:
            self.task_manager.cancel_task(self.current_task_id)
            self.status_lbl.setText("CANCELLING...")

    def _on_task_updated(self, task: DownloadTask):
        if task.task_id != self.current_task_id:
            return

        pct = int(task.progress)
        self.ring.setValue(pct)
        self.progress_bar.setValue(pct)
        self.status_lbl.setText(task.status.value)
        self.lbl_speed.setText(f"Speed: {task.speed_text}")
        self.lbl_eta.setText(f"ETA: {task.eta_text}")

        if task.total_bytes > 0:
            self.lbl_size.setText(f"File Size: {task.total_bytes / (1024*1024):.1f} MB")
        if task.downloaded_bytes > 0:
            self.lbl_done.setText(f"Downloaded: {task.downloaded_bytes / (1024*1024):.1f} MB")

        if task.status == DownloadStatus.DOWNLOADING:
            self.btn_pause.setIcon(FIF.PAUSE)
            self.btn_pause.setText("PAUSE")
            self.btn_pause.setVisible(True)
            self.btn_cancel.setVisible(True)
            self.graph.push_speed(task.speed_bps)
            if task.title and task.title != task.url:
                self.preview_title.setText(task.title[:65])

        elif task.status == DownloadStatus.PAUSED:
            self.btn_pause.setIcon(FIF.PLAY)
            self.btn_pause.setText("RESUME")
            self.btn_pause.setVisible(True)
            self.btn_cancel.setVisible(True)

        elif task.status in (DownloadStatus.COMPLETED, DownloadStatus.FAILED, DownloadStatus.CANCELLED):
            self.current_task_id = None
            self.btn_pause.setVisible(False)
            self.btn_cancel.setVisible(False)
            if task.status == DownloadStatus.FAILED:
                self.preview_sub.setText(f"Алдаа: {task.error_message[:220]}")
            elif task.status == DownloadStatus.COMPLETED:
                self.preview_sub.setText(f"Амжилттай хадгалагдлаа: {task.file_path}")
            self._refresh_recent()

    def _refresh_recent(self):
        while self.recent_items_box.count():
            item = self.recent_items_box.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        rows = self.db.get_recent_tasks(limit=4)
        if not rows:
            lbl = CaptionLabel("Одоогоор татсан файл алга")
            lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
            self.recent_items_box.addWidget(lbl)
            return

        for r in rows:
            st = r["status"]
            icon = FIF.COMPLETED if st == "COMPLETED" else (FIF.PAUSE if st == "PAUSED" else FIF.CLOSE)
            col = GREEN if st == "COMPLETED" else (ORANGE if st == "PAUSED" else RED)
            title = (r["title"] or r["url"])[:34]

            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 2, 0, 2)
            rl.setSpacing(8)

            ico = QLabel()
            ico.setFixedSize(14, 14)
            ico.setPixmap(icon.icon(Theme.DARK, QColor(col)).pixmap(13, 13))

            lbl = CaptionLabel(title)
            lbl.setStyleSheet(f"color:{col};font-size:12px;font-weight:600;background:transparent;")

            rl.addWidget(ico)
            rl.addWidget(lbl, 1)
            self.recent_items_box.addWidget(row_w)
