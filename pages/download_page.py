import logging
import urllib.request
from pathlib import Path
import shiboken6
from PySide6.QtCore import Qt, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QButtonGroup, QFileDialog, QFrame
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    Theme,
    ToolButton,
)
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, ORANGE, RED, TEXT
from widgets.neon_widgets import NeonCard, NeonButton, ProgressRing, GraphWidget
from widgets.range_slider import RangeSlider
from core.engines.ytdlp_engine import normalize_input_url
from core.ffmpeg_tools import format_timecode, parse_timecode
from core.models import DownloadTask, DownloadStatus
from core.paths import check_low_disk_space, reveal_in_folder
from app.task_manager import TaskManager
from database.db_manager import DatabaseManager

logger = logging.getLogger("B1noApp")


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
        self.setFixedHeight(50)

        l = QVBoxLayout(self)
        l.setContentsMargins(6, 4, 6, 4)
        l.setSpacing(1)
        l.setAlignment(Qt.AlignCenter)

        self.ico = IconWidget(icon, self)
        self.ico.setFixedSize(14, 14)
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
            f"color:{t_color};font-family:'{FONT_UI}';font-size:12px;font-weight:700;background:transparent;border:none;"
        )
        self.s_lbl.setStyleSheet(
            f"color:{s_color};font-family:'{FONT_UI}';font-size:10px;font-weight:600;background:transparent;border:none;"
        )

    def changeEvent(self, event):
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.EnabledChange:
            self.setCursor(Qt.PointingHandCursor if self.isEnabled() else Qt.ArrowCursor)
            self._refresh_text_style()


class _StoryboardSheetWorker(QRunnable):
    """Fetch a single storyboard JPEG sheet asynchronously without blocking the UI thread."""

    def __init__(self, gen_id: int, sheet_idx: int, url: str, headers: dict, callback):
        super().__init__()
        self.gen_id = gen_id
        self.sheet_idx = sheet_idx
        self.url = url
        self.headers = dict(headers or {})
        self.callback = callback

    def run(self):
        raw = b""
        try:
            hdrs = {"User-Agent": "Mozilla/5.0"}
            hdrs.update(self.headers)
            req = urllib.request.Request(self.url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read()
        except Exception as exc:
            logger.debug("Storyboard sheet fetch failed (sheet=%s): %s", self.sheet_idx, exc)
        try:
            self.callback(self.gen_id, self.sheet_idx, raw)
        except Exception:
            pass


class DownloadPage(QWidget):
    _storyboard_sheet_ready = Signal(int, int, bytes)

    def __init__(self, task_manager: TaskManager, db: DatabaseManager):
        super().__init__()
        self.db = db
        self.task_manager = task_manager
        self.save_dir = str(Path.home() / "Downloads")
        self.current_task_id: str | None = None
        self.analyzed_meta: dict = {}
        self._video_duration_sec: int = 0
        self._syncing_range: bool = False
        self._syncing_format_stream: bool = False
        self._storyboard_meta: dict | None = None
        self._storyboard_sheets: dict[int, QPixmap] = {}
        self._storyboard_inflight: set[tuple[int, int]] = set()
        self._storyboard_gen: int = 0
        self._fallback_preview_pm: QPixmap | None = None
        self._last_recent_sig: tuple | None = None

        self._recent_timer = QTimer(self)
        self._recent_timer.setSingleShot(True)
        self._recent_timer.timeout.connect(self._refresh_recent)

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

        # --- ТӨВ ХЭСЭГ (ScrollArea-тай тул ANALYZE дуусахад картууд давхардахгүй) ---
        self.center_scroll = SmoothScrollArea()
        self.center_scroll.setWidgetResizable(True)
        self.center_scroll.setFrameShape(QFrame.NoFrame)
        self.center_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.center_scroll.setStyleSheet(
            "QScrollArea, QWidget#downloadCenterContainer { background: transparent; border: none; }"
        )
        center_host = QWidget()
        center_host.setObjectName("downloadCenterContainer")
        center = QVBoxLayout(center_host)
        center.setContentsMargins(0, 0, 4, 0)
        center.setSpacing(8)
        self.center_scroll.setWidget(center_host)
        root.addWidget(self.center_scroll, 1)

        # 1. URL ОРУУЛАХ КАРТ
        url_card = NeonCard(12, True)
        ul = QVBoxLayout(url_card)
        ul.setContentsMargins(16, 10, 16, 10)
        ul.setSpacing(8)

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
        self.url_input.setPlaceholderText("Paste YouTube, Telegram (t.me/...), or Video URL...")
        self.url_input.setClearButtonEnabled(True)
        self.url_input.setFixedHeight(36)

        self.btn_paste = PushButton(FIF.PASTE, "PASTE")
        self.btn_paste.setFixedHeight(36)
        self.btn_paste.setCursor(Qt.PointingHandCursor)

        self.btn_analyze = PushButton(FIF.SEARCH, "ANALYZE")
        self.btn_analyze.setFixedHeight(36)
        self.btn_analyze.setCursor(Qt.PointingHandCursor)

        url_row.addWidget(self.url_input, 1)
        url_row.addWidget(self.btn_paste)
        url_row.addWidget(self.btn_analyze)
        ul.addLayout(url_row)
        center.addWidget(url_card)

        # 2. VIDEO PREVIEW КАРТ (Thumbnail зурагтай)
        preview = NeonCard(12)
        preview.setMaximumHeight(100)
        pl = QHBoxLayout(preview)
        pl.setContentsMargins(16, 10, 16, 10)
        pl.setSpacing(14)

        self.thumb_lbl = QLabel()
        self.thumb_lbl.setAlignment(Qt.AlignCenter)
        self.thumb_lbl.setFixedSize(164, 76)
        self.thumb_lbl.setPixmap(FIF.VIDEO.icon(Theme.DARK, QColor(CYAN)).pixmap(28, 28))
        self.thumb_lbl.setStyleSheet(
            "background: rgba(255, 255, 255, 8);"
            "border-radius: 10px;"
            "border: 1px solid rgba(255, 255, 255, 18);"
        )

        info = QVBoxLayout()
        info.setSpacing(2)
        self.preview_title = SubtitleLabel("VIDEO PREVIEW")
        self.preview_title.setStyleSheet(f"color:{TEXT};font-family:'{FONT_UI}';font-size:15px;font-weight:700;background:transparent;")
        self.preview_title.setWordWrap(True)
        self.preview_sub = BodyLabel("Линкээ оруулаад ANALYZE эсвэл шууд START DOWNLOAD дарна уу.")
        self.preview_sub.setWordWrap(True)
        self.preview_sub.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")

        self.preview_meta = CaptionLabel("Platform: —   |   Duration: —   |   Quality: —   |   Size: —")
        self.preview_meta.setStyleSheet(f"color:{CYAN};font-size:11px;font-weight:700;background:transparent;")

        info.addStretch()
        info.addWidget(self.preview_title)
        info.addWidget(self.preview_sub)
        info.addSpacing(2)
        info.addWidget(self.preview_meta)
        info.addStretch()

        pl.addWidget(self.thumb_lbl)
        pl.addLayout(info, 1)
        center.addWidget(preview)

        # 3. FORMAT SELECTOR
        fmt = NeonCard(12)
        fl = QVBoxLayout(fmt)
        fl.setContentsMargins(16, 10, 16, 10)
        fl.setSpacing(7)

        fmt_hdr = QHBoxLayout()
        fmt_hdr.addWidget(self.label("FORMAT SELECTOR"))
        fmt_hdr.addStretch()
        self.chk_premiere_h264 = CheckBox("Стандарт H.264 (MP4)")
        self.chk_premiere_h264.setToolTip(
            "AV1/VP9/HEVC биш бүх төхөөрөмжид нийцтэй H.264 + AAC MP4 болгож татах/хөрвүүлнэ (нягтралыг унагахгүй)."
        )
        fmt_hdr.addWidget(self.chk_premiere_h264)
        fl.addLayout(fmt_hdr)

        grid = QGridLayout()
        grid.setSpacing(6)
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

        stream_detail_row = QHBoxLayout()
        stream_detail_row.setSpacing(8)
        lbl_vstream = CaptionLabel("Видео урсгал:")
        lbl_vstream.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        self.video_stream_combo = ComboBox()
        self.video_stream_combo.addItem("Auto (Шилдэг тохирох)", userData="")
        self.video_stream_combo.setCurrentIndex(0)
        self.video_stream_combo.setMinimumWidth(220)
        self.video_stream_combo.setEnabled(False)
        self.video_stream_combo.setToolTip(
            "ANALYZE хийсний дараа сонгосон нягтралд тохирох видео урсгалуудыг кодек, FPS болон битрейтээр харуулна."
        )

        lbl_astream = CaptionLabel("Аудио урсгал:")
        lbl_astream.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        self.audio_stream_combo = ComboBox()
        self.audio_stream_combo.addItem("Auto (AAC)", userData="")
        self.audio_stream_combo.setCurrentIndex(0)
        self.audio_stream_combo.setFixedWidth(210)
        self.audio_stream_combo.setEnabled(False)
        self.audio_stream_combo.setToolTip(
            "Боломжит аудио урсгалаас битрейт, кодек эсвэл Дуугүй (Skip) горимыг сонгоно (.mp4 дээр AAC нийцтэй)."
        )

        stream_detail_row.addWidget(lbl_vstream)
        stream_detail_row.addWidget(self.video_stream_combo, 1)
        stream_detail_row.addSpacing(8)
        stream_detail_row.addWidget(lbl_astream)
        stream_detail_row.addWidget(self.audio_stream_combo)
        fl.addLayout(stream_detail_row)

        range_wrap = QVBoxLayout()
        range_wrap.setSpacing(4)

        range_top = QHBoxLayout()
        range_top.setSpacing(8)
        self.chk_time_range = CheckBox("Хэсэгчлэн татах (Цагийн муж)")
        self.chk_time_range.setChecked(False)
        range_hint = CaptionLabel("Формат: 19:04, 1144 эсвэл 00:19:04 (хоосон = бүтнээр нь)")
        range_hint.setStyleSheet(f"color:{MUTED};font-size:11px;background:transparent;")
        range_top.addWidget(self.chk_time_range)
        range_top.addWidget(range_hint, 1)

        self.range_slider = RangeSlider()
        self.range_slider.setRangeLimit(0, 0)
        self.range_slider.setVisible(False)
        self.range_slider.setEnabled(False)

        range_row = QHBoxLayout()
        range_row.setSpacing(5)
        self.range_start_edit = LineEdit()
        self.range_start_edit.setPlaceholderText("00:00 / сек")
        self.range_start_edit.setFixedSize(92, 30)
        self.range_start_edit.setEnabled(False)
        self.range_dash_lbl = CaptionLabel("—")
        self.range_dash_lbl.setStyleSheet(f"color:{MUTED};font-weight:700;background:transparent;")
        self.range_end_edit = LineEdit()
        self.range_end_edit.setPlaceholderText("19:04 / сек")
        self.range_end_edit.setFixedSize(92, 30)
        self.range_end_edit.setEnabled(False)

        self._range_step_buttons: list[PushButton] = []

        def _make_step_btn(label: str, target_edit: LineEdit, delta: float) -> PushButton:
            b = PushButton(label)
            b.setFixedSize(44, 28)
            b.setEnabled(False)
            b.setStyleSheet(
                f"QPushButton{{font-size:11px;padding:0px 4px;border-radius:6px;color:{TEXT};"
                "background:rgba(255,255,255,0.06);border:1px solid rgba(255,255,255,0.12);}"
                "QPushButton:hover{background:rgba(255,255,255,0.14);}"
                "QPushButton:disabled{color:rgba(255,255,255,0.28);}"
            )
            b.clicked.connect(lambda _=False, ed=target_edit, d=delta: self._adjust_range_input(ed, d))
            self._range_step_buttons.append(b)
            return b

        range_row.addWidget(self.range_start_edit)
        for lbl, delta in (("-10s", -10.0), ("+10s", 10.0), ("+1m", 60.0)):
            range_row.addWidget(_make_step_btn(lbl, self.range_start_edit, delta))
        range_row.addWidget(self.range_dash_lbl)
        range_row.addWidget(self.range_end_edit)
        for lbl, delta in (("-10s", -10.0), ("+10s", 10.0), ("+1m", 60.0)):
            range_row.addWidget(_make_step_btn(lbl, self.range_end_edit, delta))
        range_row.addStretch()

        range_wrap.addLayout(range_top)
        range_wrap.addWidget(self.range_slider)
        range_wrap.addLayout(range_row)
        fl.addLayout(range_wrap)

        center.addWidget(fmt)

        # 4. SAVE FOLDER
        folder = NeonCard(12)
        fo = QHBoxLayout(folder)
        fo.setContentsMargins(16, 8, 16, 8)
        fo.setSpacing(10)

        folder_ico = IconWidget(FIF.FOLDER, folder)
        folder_ico.setFixedSize(16, 16)
        self.folder_lbl = BodyLabel(self.save_dir)
        self.folder_lbl.setStyleSheet(f"color:{TEXT};font-size:12px;font-weight:600;background:transparent;")

        self.btn_browse = PushButton(FIF.FOLDER, "BROWSE")
        self.btn_browse.setFixedHeight(32)
        self.btn_browse.setCursor(Qt.PointingHandCursor)

        fo.addWidget(folder_ico)
        fo.addWidget(self.folder_lbl, 1)
        fo.addWidget(self.btn_browse)
        center.addWidget(folder)

        # 5. START / PAUSE / CANCEL BUTTONS
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)
        self.btn_start = PrimaryPushButton(FIF.DOWNLOAD, "START DOWNLOAD")
        self.btn_start.setFixedHeight(42)
        self.btn_start.setCursor(Qt.PointingHandCursor)

        self.btn_pause = PushButton(FIF.PAUSE, "PAUSE")
        self.btn_pause.setFixedHeight(42)
        self.btn_pause.setCursor(Qt.PointingHandCursor)
        self.btn_pause.setVisible(False)

        self.btn_cancel = PushButton(FIF.CLOSE, "CANCEL")
        self.btn_cancel.setFixedHeight(42)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setVisible(False)

        ctrl_row.addWidget(self.btn_start, 1)
        ctrl_row.addWidget(self.btn_pause)
        ctrl_row.addWidget(self.btn_cancel)
        center.addLayout(ctrl_row)
        center.addStretch()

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

        self.recent_card = NeonCard(12)
        self.recent_card.setFixedWidth(350)
        self.recent_layout = QVBoxLayout(self.recent_card)
        self.recent_layout.setContentsMargins(20, 14, 20, 14)
        self.recent_layout.setSpacing(8)
        self.recent_layout.addWidget(self.label("RECENT FILES", CYAN))
        self.recent_items_box = QVBoxLayout()
        self.recent_items_box.setSpacing(6)
        self.recent_layout.addLayout(self.recent_items_box)
        self.recent_layout.addStretch()
        right.addWidget(self.recent_card, 1)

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
        self.url_input.textChanged.connect(self._on_url_changed)
        self.format_group.buttonClicked.connect(self._on_format_card_clicked)
        self.video_stream_combo.currentIndexChanged.connect(self._on_video_stream_changed)
        self.chk_time_range.stateChanged.connect(self._sync_time_range_inputs)
        self.range_slider.rangeChanged.connect(self._on_range_slider_changed)
        self.range_start_edit.textChanged.connect(self._on_range_text_edited)
        self.range_end_edit.textChanged.connect(self._on_range_text_edited)

        self.task_manager.analyze_finished.connect(self._on_analyze_done)
        self.task_manager.task_updated.connect(self._on_task_updated)
        self.task_manager.tasks_changed.connect(self._on_tasks_changed_recent)
        self.task_manager.tasks_cleared.connect(self._on_tasks_changed_recent)
        self._storyboard_sheet_ready.connect(self._on_storyboard_sheet_ready)
        self._recent_dirty = False
        self._alive = True

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_alive", False) and getattr(self, "_recent_dirty", False):
            self.refresh()

    def hideEvent(self, event):
        self._recent_timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._alive = False
        self._recent_timer.stop()
        self._reset_preview_state()
        for sig, slot in (
            (self.task_manager.analyze_finished, self._on_analyze_done),
            (self.task_manager.task_updated, self._on_task_updated),
            (self.task_manager.tasks_changed, self._on_tasks_changed_recent),
            (self.task_manager.tasks_cleared, self._on_tasks_changed_recent),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        super().closeEvent(event)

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

    def _selected_video_codec(self) -> str:
        vid_id = self._selected_video_format_id()
        if not vid_id:
            return "auto"
        for st in (self.analyzed_meta or {}).get("video_streams") or []:
            if st.get("format_id") == vid_id:
                fam = str(st.get("vcodec") or "").lower()
                return fam if fam in ("av1", "vp9", "h264") else "auto"
        return "auto"

    def _selected_audio_codec(self) -> str:
        if str(self.audio_stream_combo.currentData() or "") == "__skip__":
            return "skip"
        return "auto"

    def _sync_codec_controls(self):
        fmt = self._selected_format()
        is_audio_only = fmt in ("MP3", "MP3 HQ")
        self.chk_premiere_h264.setEnabled(not is_audio_only)
        self._refresh_stream_dropdowns()

    def _on_format_card_clicked(self, btn):
        if self._syncing_format_stream:
            return
        fmt = getattr(btn, "format_key", "") or self._selected_format()
        self._syncing_format_stream = True
        try:
            if fmt not in ("MP3", "MP3 HQ"):
                self.video_stream_combo.blockSignals(True)
                self.video_stream_combo.setCurrentIndex(0)
                self.video_stream_combo.blockSignals(False)
            self._sync_codec_controls()
        finally:
            self._syncing_format_stream = False

    def _on_video_stream_changed(self, _index: int = 0):
        if self._syncing_format_stream:
            return
        if self._selected_format() in ("MP3", "MP3 HQ"):
            return
        vid_id = self._selected_video_format_id()
        if not vid_id:
            return
        matched = next(
            (s for s in ((self.analyzed_meta or {}).get("video_streams") or []) if s.get("format_id") == vid_id),
            None,
        )
        if not matched:
            return
        tier = int(matched.get("tier") or 0)
        if tier <= 0:
            return
        target_btn = self.format_buttons.get(f"{tier}p")
        if target_btn is not None and target_btn.isEnabled() and not target_btn.isChecked():
            self._syncing_format_stream = True
            try:
                target_btn.setChecked(True)
                self._sync_codec_controls()
            finally:
                self._syncing_format_stream = False

    def _selected_video_format_id(self) -> str:
        return str(self.video_stream_combo.currentData() or "").strip()

    def _selected_audio_format_id(self) -> str:
        val = str(self.audio_stream_combo.currentData() or "").strip()
        return "" if val == "__skip__" else val

    def _refresh_stream_dropdowns(self):
        fmt = self._selected_format()
        is_audio_only = fmt in ("MP3", "MP3 HQ")
        meta = self.analyzed_meta or {}
        v_streams = list(meta.get("video_streams") or [])
        a_streams = list(meta.get("audio_streams") or [])

        # 1. Video stream dropdown synced to selected resolution tier (disabled on MP3 / before analyze)
        prev_vid = self._selected_video_format_id()
        self.video_stream_combo.blockSignals(True)
        self.video_stream_combo.clear()
        self.video_stream_combo.addItem("Auto (Шилдэг тохирох)", userData="")
        if is_audio_only or not v_streams:
            self.video_stream_combo.setCurrentIndex(0)
            self.video_stream_combo.setEnabled(False)
        else:
            filtered_v = v_streams
            if fmt.endswith("p"):
                try:
                    target_h = int(fmt[:-1])
                except ValueError:
                    target_h = 0
                if target_h > 0:
                    exact_tier = [s for s in filtered_v if int(s.get("tier") or 0) == target_h]
                    filtered_v = exact_tier if exact_tier else [
                        s for s in filtered_v if int(s.get("height") or 0) <= target_h
                    ]

            reselect_idx = 0
            for idx, st in enumerate(filtered_v, start=1):
                self.video_stream_combo.addItem(st["label"], userData=st["format_id"])
                if prev_vid and st["format_id"] == prev_vid:
                    reselect_idx = idx
            self.video_stream_combo.setCurrentIndex(reselect_idx)
            self.video_stream_combo.setEnabled(True)
        self.video_stream_combo.blockSignals(False)

        # 2. Audio stream dropdown synced to source audio availability & MP3 mode
        prev_aud = str(self.audio_stream_combo.currentData() or "").strip()
        audio_info = meta.get("audio_info") or {}
        has_audio = bool(audio_info.get("has_audio", True)) if audio_info else True

        self.audio_stream_combo.blockSignals(True)
        self.audio_stream_combo.clear()
        if not has_audio:
            self.audio_stream_combo.addItem("Дуугүй (Video only)", userData="__skip__")
            self.audio_stream_combo.setCurrentIndex(0)
            self.audio_stream_combo.setEnabled(False)
        elif not a_streams:
            self.audio_stream_combo.addItem("Auto (MP3)" if is_audio_only else "Auto (AAC)", userData="")
            if not is_audio_only and meta.get("ok"):
                self.audio_stream_combo.addItem("Дуугүй (Skip)", userData="__skip__")
                self.audio_stream_combo.setCurrentIndex(1 if prev_aud == "__skip__" else 0)
                self.audio_stream_combo.setEnabled(True)
            else:
                self.audio_stream_combo.setCurrentIndex(0)
                self.audio_stream_combo.setEnabled(False)
        else:
            self.audio_stream_combo.addItem("Auto (MP3)" if is_audio_only else "Auto (AAC)", userData="")
            reselect_a = 0
            for idx, st in enumerate(a_streams, start=1):
                self.audio_stream_combo.addItem(st["label"], userData=st["format_id"])
                if prev_aud and st["format_id"] == prev_aud:
                    reselect_a = idx
            if not is_audio_only:
                self.audio_stream_combo.addItem("Дуугүй (Skip)", userData="__skip__")
                if prev_aud == "__skip__":
                    reselect_a = self.audio_stream_combo.count() - 1
            self.audio_stream_combo.setCurrentIndex(reselect_a)
            self.audio_stream_combo.setEnabled(True)
        self.audio_stream_combo.blockSignals(False)

    def _reset_preview_state(self):
        self._storyboard_gen += 1
        self._storyboard_meta = None
        self._storyboard_sheets.clear()
        self._storyboard_inflight.clear()
        self._fallback_preview_pm = None
        self.range_slider.setPreviewProvider(None)

    def _setup_range_preview(self, storyboard_meta: dict | None, fallback_pm: QPixmap | None):
        self._storyboard_gen += 1
        self._storyboard_meta = storyboard_meta if (storyboard_meta and storyboard_meta.get("fragments")) else None
        self._storyboard_sheets.clear()
        self._storyboard_inflight.clear()
        self._fallback_preview_pm = fallback_pm if (fallback_pm and not fallback_pm.isNull()) else None
        if self._storyboard_meta is not None or self._fallback_preview_pm is not None:
            self.range_slider.setPreviewProvider(self._provide_range_preview)
        else:
            self.range_slider.setPreviewProvider(None)

    def _fetch_storyboard_sheet_async(self, sheet_idx: int):
        if not self._storyboard_meta:
            return
        frags = self._storyboard_meta.get("fragments") or []
        if not (0 <= sheet_idx < len(frags)):
            return
        key = (self._storyboard_gen, sheet_idx)
        if sheet_idx in self._storyboard_sheets or key in self._storyboard_inflight:
            return
        url = frags[sheet_idx].get("url") or ""
        if not url:
            return
        self._storyboard_inflight.add(key)
        worker = _StoryboardSheetWorker(
            self._storyboard_gen,
            sheet_idx,
            url,
            self._storyboard_meta.get("headers") or {},
            self._storyboard_sheet_ready.emit,
        )
        QThreadPool.globalInstance().start(worker)

    def _on_storyboard_sheet_ready(self, gen_id: int, sheet_idx: int, raw: bytes):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        self._storyboard_inflight.discard((gen_id, sheet_idx))
        if gen_id != self._storyboard_gen or not raw:
            return
        try:
            pm = QPixmap()
            if pm.loadFromData(raw) and not pm.isNull():
                self._storyboard_sheets[sheet_idx] = pm
                if shiboken6.isValid(self.range_slider):
                    self.range_slider.refreshPreview()
        except RuntimeError:
            pass

    def _provide_range_preview(self, sec: int) -> QPixmap | None:
        sb = self._storyboard_meta
        if sb:
            interval = float(sb.get("interval") or 0.0)
            cols = int(sb.get("columns") or 0)
            rows = int(sb.get("rows") or 0)
            fps_sheet = int(sb.get("frames_per_sheet") or (cols * rows))
            frags = sb.get("fragments") or []
            if interval > 0 and cols > 0 and rows > 0 and fps_sheet > 0 and frags:
                frame_idx = max(0, int(sec / interval))
                sheet_idx = min(len(frags) - 1, frame_idx // fps_sheet)
                sheet = self._storyboard_sheets.get(sheet_idx)
                if sheet is not None and not sheet.isNull():
                    local = frame_idx % fps_sheet
                    col = local % cols
                    row = local // cols
                    fw = sheet.width() // cols
                    fh = sheet.height() // rows
                    if fw > 0 and fh > 0:
                        # Pre-warm adjacent sheet in background cache without blocking drag
                        if sheet_idx + 1 < len(frags):
                            self._fetch_storyboard_sheet_async(sheet_idx + 1)
                        return sheet.copy(col * fw, row * fh, fw, fh)
                self._fetch_storyboard_sheet_async(sheet_idx)
        return self._fallback_preview_pm

    def accept_clipboard_url(self, url: str):
        """Paste a monitored clipboard URL and automatically launch ANALYZE."""
        clean = normalize_input_url(url)
        if not clean:
            return
        if self.url_input.text().strip() == clean and (not self.btn_analyze.isEnabled() or bool(self.analyzed_meta)):
            return
        self.url_input.setText(clean)
        self._on_analyze()

    def _on_url_changed(self, _text: str):
        self.analyzed_meta = {}
        self._apply_available_heights(None)
        self._sync_codec_controls()
        self._reset_preview_state()
        self._video_duration_sec = 0
        self.range_slider.setRangeLimit(0, 0)
        self.range_slider.setEnabled(False)
        self.range_slider.setVisible(False)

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

    def _sync_time_range_inputs(self):
        enabled = self.chk_time_range.isChecked()
        self.range_start_edit.setEnabled(enabled)
        self.range_end_edit.setEnabled(enabled)
        for btn in getattr(self, "_range_step_buttons", []):
            btn.setEnabled(enabled)
        if self._video_duration_sec > 0:
            self.range_slider.setEnabled(True)

    def _on_range_slider_changed(self, start_sec: int, end_sec: int):
        if self._syncing_range:
            return
        self._syncing_range = True
        try:
            if not self.chk_time_range.isChecked():
                self.chk_time_range.setChecked(True)
            self.range_start_edit.setText(format_timecode(start_sec))
            self.range_end_edit.setText(format_timecode(end_sec))
        finally:
            self._syncing_range = False

    def _on_range_text_edited(self, _text: str = ""):
        if self._syncing_range or self._video_duration_sec <= 0:
            return
        s_raw = self.range_start_edit.text().strip().replace("：", ":")
        e_raw = self.range_end_edit.text().strip().replace("：", ":")
        start_val = 0.0 if not s_raw else parse_timecode(s_raw)
        end_val = float(self._video_duration_sec) if not e_raw else parse_timecode(e_raw)
        if start_val is None or end_val is None:
            return
        lo = max(0, min(int(round(start_val)), self._video_duration_sec))
        hi = max(lo, min(int(round(end_val)), self._video_duration_sec))
        self._syncing_range = True
        try:
            self.range_slider.setRangeValues(lo, hi, emit=False)
        finally:
            self._syncing_range = False

    def _adjust_range_input(self, line_edit: LineEdit, delta_sec: float):
        raw = line_edit.text().strip()
        cur = parse_timecode(raw) if raw else 0.0
        if cur is None:
            cur = 0.0
        new_sec = max(0.0, cur + delta_sec)
        if self._video_duration_sec > 0:
            new_sec = min(new_sec, float(self._video_duration_sec))
        line_edit.setText(format_timecode(new_sec))

    def _resolve_time_range(self) -> tuple[str, str]:
        """Return (normalized_range, error_message); empty range means full download."""
        if not self.chk_time_range.isChecked():
            return "", ""
        s_raw = self.range_start_edit.text().strip().replace("：", ":")
        e_raw = self.range_end_edit.text().strip().replace("：", ":")
        if not s_raw and not e_raw:
            logger.info("DownloadPage time_range enabled with empty inputs; proceeding with full download.")
            return "", ""
        start_sec = 0.0 if not s_raw else parse_timecode(s_raw)
        if start_sec is None:
            logger.warning("DownloadPage invalid start time_range input: start_raw=%r end_raw=%r", s_raw, e_raw)
            return "", "Эхлэх цагийн формат буруу (жишээ: 19:04, 1144 эсвэл 00:19:04)."
        if not e_raw:
            resolved = f"{format_timecode(start_sec)}-inf"
            logger.info("DownloadPage resolved open-ended time_range=%s (start_raw=%r)", resolved, s_raw)
            return resolved, ""
        end_sec = parse_timecode(e_raw)
        if end_sec is None:
            logger.warning("DownloadPage invalid end time_range input: start_raw=%r end_raw=%r", s_raw, e_raw)
            return "", "Дуусах цагийн формат буруу (жишээ: 19:04, 1144 эсвэл 00:19:04)."
        if end_sec <= start_sec:
            logger.warning(
                "DownloadPage rejected time_range (end <= start): start_raw=%r (%.2fs), end_raw=%r (%.2fs)",
                s_raw,
                start_sec,
                e_raw,
                end_sec,
            )
            return "", "Дуусах цаг нь эхлэх цагаас их байх ёстой."
        resolved = f"{format_timecode(start_sec)}-{format_timecode(end_sec)}"
        logger.info("DownloadPage resolved time_range=%s (start_raw=%r end_raw=%r)", resolved, s_raw, e_raw)
        return resolved, ""

    def _on_analyze(self):
        raw = self.url_input.text()
        url = normalize_input_url(raw)
        if not url:
            logger.warning("DownloadPage analyze blocked: empty or invalid URL (%r)", raw)
            self.status_lbl.setText("ENTER URL FIRST")
            self.preview_sub.setStyleSheet(f"color:{ORANGE};font-size:13px;background:transparent;")
            self.preview_sub.setText("Шинжлэх холбоосоо эхлээд оруулна уу.")
            return
        self.url_input.setText(url)
        self.btn_analyze.setEnabled(False)
        self.btn_analyze.setText("ANALYZING...")
        self.status_lbl.setText("ANALYZING...")
        self.preview_sub.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")
        self.preview_sub.setText("Медиа мэдээлэл болон өнгөц зураг татаж байна...")
        self.task_manager.analyze_url(url)

    def _on_analyze_done(self, res: dict):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        self.btn_analyze.setEnabled(True)
        self.btn_analyze.setText("ANALYZE")
        if res.get("ok"):
            self.analyzed_meta = res
            avail = {int(h) for h in (res.get("available_heights") or [])}
            self._apply_available_heights(avail)
            dur_sec = int(res.get("duration_sec") or 0)
            self._video_duration_sec = max(0, dur_sec)
            if self._video_duration_sec > 0:
                self.range_slider.setRangeLimit(0, self._video_duration_sec)
                self._syncing_range = True
                try:
                    self.range_slider.setRangeValues(0, self._video_duration_sec, emit=False)
                finally:
                    self._syncing_range = False
                self.range_slider.setVisible(True)
                self.range_slider.setEnabled(True)
                self._on_range_text_edited()
            else:
                self.range_slider.setRangeLimit(0, 0)
                self.range_slider.setEnabled(False)
                self.range_slider.setVisible(False)
            self.preview_title.setText(res["title"][:65])
            self.preview_sub.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")
            self.preview_sub.setText("Бэлэн боллоо. Форматаа сонгоод START DOWNLOAD дарна уу.")
            self.preview_meta.setText(
                f"Platform: {res['platform']}   |   Duration: {res['duration']}   |   "
                f"Quality: {res['resolution']} ({res['fps']})   |   Size: {res['filesize']}"
            )
            self.status_lbl.setText("READY TO DOWNLOAD")
            self._sync_codec_controls()

            thumb_pm: QPixmap | None = None
            img_bytes = res.get("thumbnail_bytes")
            if img_bytes:
                pix = QPixmap()
                if pix.loadFromData(img_bytes):
                    thumb_pm = pix
                    scaled = pix.scaled(164, 76, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    self.thumb_lbl.setPixmap(scaled)
                    self.thumb_lbl.setText("")

            self._setup_range_preview(res.get("storyboard"), thumb_pm)
        else:
            err_msg = res.get("error", "Unknown error")
            logger.warning("DownloadPage analyze failed: %s", err_msg)
            self.status_lbl.setText("ANALYZE ERROR")
            self.preview_sub.setStyleSheet(f"color:{RED};font-size:13px;background:transparent;")
            self.preview_sub.setText(f"Алдаа: {err_msg[:180]}")

    def _on_start_clicked(self):
        raw_url = self.url_input.text()
        url = normalize_input_url(raw_url)
        if not url:
            logger.warning("DownloadPage start blocked: empty or invalid URL input (%r)", raw_url)
            self.status_lbl.setText("PASTE URL FIRST")
            self.preview_sub.setStyleSheet(f"color:{ORANGE};font-size:13px;background:transparent;")
            self.preview_sub.setText("Татах холбоосоо эхлээд оруулна уу.")
            return
        self.url_input.setText(url)

        disk_warnings = check_low_disk_space(self.save_dir, min_gb=5.0)
        if disk_warnings:
            warn_msg = " ".join(disk_warnings)
            logger.warning("Low disk space warning before download: %s", warn_msg)
            if self.isVisible():
                InfoBar.warning(
                    title="Дискний зай бага байна",
                    content=warn_msg,
                    orient=Qt.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=6000,
                    parent=self,
                )

        time_range, range_err = self._resolve_time_range()
        if range_err:
            logger.warning("DownloadPage start blocked by invalid time_range: %s", range_err)
            self.status_lbl.setText("INVALID TIME RANGE")
            self.preview_sub.setStyleSheet(f"color:{ORANGE};font-size:13px;background:transparent;")
            self.preview_sub.setText(f"Цагийн муж алдаатай: {range_err}")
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
            time_range=time_range,
            video_codec=self._selected_video_codec(),
            audio_codec=self._selected_audio_codec(),
            video_format_id=self._selected_video_format_id(),
            audio_format_id=self._selected_audio_format_id(),
        )
        logger.info(
            "DownloadPage queuing task [%s]: format=%s vcodec=%s acodec=%s vfmt=%s afmt=%s premiere_h264=%s time_range=%r save_dir=%s url=%s",
            task.task_id,
            task.format_code,
            task.video_codec,
            task.audio_codec,
            task.video_format_id or "-",
            task.audio_format_id or "-",
            task.premiere_h264,
            task.time_range,
            task.save_dir,
            task.url,
        )
        self.current_task_id = task.task_id
        self.graph.reset()
        self.ring.setValue(0)
        self.progress_bar.setValue(0)
        self.preview_sub.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")
        if time_range:
            self.status_lbl.setText("Урсгал бэлтгэж байна...")
            self.lbl_speed.setText("Speed: Урсгал бэлтгэж байна...")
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

    def refresh(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        if getattr(self, "_recent_dirty", False):
            self._recent_dirty = False
            self._refresh_recent()

    def _on_tasks_changed_recent(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        if self.isVisible():
            self._recent_dirty = False
            self._recent_timer.start(180)
        else:
            self._recent_dirty = True

    def _on_task_updated(self, task: DownloadTask):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        if task.task_id != self.current_task_id:
            if task.status in (DownloadStatus.COMPLETED, DownloadStatus.FAILED, DownloadStatus.CANCELLED):
                self._on_tasks_changed_recent()
            return
        try:
            pct = int(task.progress)
            self.ring.setValue(pct)
            self.progress_bar.setValue(pct)
            if task.status == DownloadStatus.DOWNLOADING and pct == 0 and task.speed_text and task.speed_text != "—":
                self.status_lbl.setText(task.speed_text)
            else:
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
                    err_msg = (task.error_message or "Таталт амжилтгүй боллоо.").strip()
                    self.preview_sub.setStyleSheet(f"color:{RED};font-size:13px;font-weight:600;background:transparent;")
                    self.preview_sub.setText(f"Алдаа: {err_msg[:260]}")
                elif task.status == DownloadStatus.COMPLETED:
                    self.preview_sub.setStyleSheet(f"color:{GREEN};font-size:13px;font-weight:600;background:transparent;")
                    self.preview_sub.setText(f"Амжилттай хадгалагдлаа: {task.file_path}")
                else:
                    self.preview_sub.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")
                    self.preview_sub.setText("Таталт цуцлагдлаа.")
                self._on_tasks_changed_recent()
        except RuntimeError:
            pass

    @staticmethod
    def _reveal_recent_target(f_path: str, s_dir: str):
        target = f_path if (f_path and Path(f_path).exists()) else (s_dir if (s_dir and Path(s_dir).exists()) else "")
        if target:
            reveal_in_folder(target)

    def _refresh_recent(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        rows = self.db.get_recent_tasks(limit=4)
        sig = tuple((r["task_id"], r["status"], r["title"]) for r in rows)
        if sig == self._last_recent_sig:
            return
        self._last_recent_sig = sig

        self.recent_card.setUpdatesEnabled(False)
        try:
            while self.recent_items_box.count():
                item = self.recent_items_box.takeAt(0)
                w = item.widget()
                if w and shiboken6.isValid(w):
                    try:
                        w.blockSignals(True)
                        w.hide()
                        w.setParent(None)
                        w.deleteLater()
                    except RuntimeError:
                        pass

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

                f_path = r["file_path"] if "file_path" in r.keys() else ""
                s_dir = r["save_dir"] if "save_dir" in r.keys() else ""
                if f_path or s_dir:
                    btn_rev = ToolButton(FIF.FOLDER)
                    btn_rev.setFixedSize(26, 24)
                    btn_rev.setToolTip("Хавтаст харуулах (файл сонгох)")
                    btn_rev.clicked.connect(lambda _=False, fp=f_path, sd=s_dir: DownloadPage._reveal_recent_target(fp, sd))
                    rl.addWidget(btn_rev)

                self.recent_items_box.addWidget(row_w)
        finally:
            self.recent_card.setUpdatesEnabled(True)
