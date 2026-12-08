from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFileDialog
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
)
from ui.theme import CYAN, FONT_UI
from widgets.neon_widgets import NeonCard
from core.engines.ytdlp_engine import normalize_input_url
from core.models import DownloadTask
from app.task_manager import TaskManager


class PlaylistPage(QWidget):
    def __init__(self, task_manager: TaskManager):
        super().__init__()
        self.task_manager = task_manager
        self.save_dir = self.task_manager.db.get_setting("save_dir", str(Path.home() / "Downloads"))
        self.checkboxes: list[tuple[CheckBox, dict]] = []
        self.playlist_title = "Playlist"
        self.playlist_platform = "YOUTUBE"

        self._build()
        self.task_manager.playlist_loaded.connect(self._on_playlist_loaded)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        top = NeonCard(12, glow=True)
        tl = QVBoxLayout(top)
        tl.setContentsMargins(20, 16, 20, 16)
        tl.setSpacing(12)

        hdr = CaptionLabel("PLAYLIST DOWNLOADER")
        hdr.setStyleSheet(
            f"color:{CYAN};font-family:'{FONT_UI}';font-size:11px;font-weight:700;"
            f"letter-spacing:1.2px;background:transparent;"
        )
        tl.addWidget(hdr)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.url_input = LineEdit()
        self.url_input.setPlaceholderText(
            "YouTube Playlist, Channel (@handle, /videos, /streams) эсвэл жагсаалтын URL оруулна уу..."
        )
        self.url_input.setClearButtonEnabled(True)
        self.url_input.setFixedHeight(40)

        self.btn_paste = PushButton(FIF.PASTE, "PASTE")
        self.btn_paste.setCursor(Qt.PointingHandCursor)
        self.btn_paste.setFixedHeight(40)

        self.btn_load = PrimaryPushButton(FIF.SYNC, "LOAD PLAYLIST")
        self.btn_load.setCursor(Qt.PointingHandCursor)
        self.btn_load.setFixedHeight(40)

        row1.addWidget(self.url_input, 1)
        row1.addWidget(self.btn_paste)
        row1.addWidget(self.btn_load)
        tl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)

        self.btn_all = PushButton(FIF.ACCEPT, "Select All")
        self.btn_none = PushButton(FIF.CANCEL, "Deselect All")
        self.btn_folder = PushButton(FIF.FOLDER, self.save_dir)
        for b in (self.btn_all, self.btn_none, self.btn_folder):
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(34)

        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["BEST", "2160p", "1440p", "1080p", "720p", "480p", "360p", "MP3 HQ", "MP3"])
        self.fmt_combo.setFixedHeight(34)
        self.fmt_combo.setMinimumWidth(115)

        self.status_lbl = CaptionLabel("Бэлэн")
        self.status_lbl.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")

        row2.addWidget(self.btn_all)
        row2.addWidget(self.btn_none)
        row2.addWidget(self.fmt_combo)
        row2.addWidget(self.btn_folder)
        row2.addStretch()
        row2.addWidget(self.status_lbl)
        tl.addLayout(row2)
        root.addWidget(top)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        self.list_container = QWidget()
        self.list_container.setStyleSheet("background:transparent;")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 6, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch()
        scroll.setWidget(self.list_container)
        root.addWidget(scroll, 1)

        self.btn_download = PrimaryPushButton(FIF.DOWNLOAD, "DOWNLOAD SELECTED VIDEOS")
        self.btn_download.setFixedHeight(48)
        self.btn_download.setCursor(Qt.PointingHandCursor)
        root.addWidget(self.btn_download)

        self.btn_paste.clicked.connect(self._on_paste)
        self.btn_load.clicked.connect(self._on_load)
        self.btn_all.clicked.connect(lambda: self._toggle_all(True))
        self.btn_none.clicked.connect(lambda: self._toggle_all(False))
        self.btn_folder.clicked.connect(self._on_browse)
        self.btn_download.clicked.connect(self._on_download_selected)

    def _on_paste(self):
        t = QGuiApplication.clipboard().text().strip()
        if t:
            self.url_input.setText(t)

    def _on_browse(self):
        f = QFileDialog.getExistingDirectory(self, "Save Folder", self.save_dir)
        if f:
            self.save_dir = f
            self.btn_folder.setText(self.save_dir)

    def _on_load(self):
        url = normalize_input_url(self.url_input.text())
        if not url:
            self.status_lbl.setText("Playlist эсвэл сувгийн URL оруулна уу!")
            return
        self.url_input.setText(url)
        self.btn_load.setEnabled(False)
        self.btn_load.setText("LOADING...")
        self.status_lbl.setText("Жагсаалтыг татаж байна...")
        self.task_manager.load_playlist(url)

    def _on_playlist_loaded(self, res: dict):
        self.btn_load.setEnabled(True)
        self.btn_load.setText("LOAD PLAYLIST")

        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.checkboxes.clear()

        if not res.get("ok"):
            self.status_lbl.setText(f"Алдаа: {res.get('error', '')[:60]}")
            return

        self.playlist_title = res.get("playlist_title") or "Playlist"
        self.playlist_platform = res.get("platform") or "YOUTUBE"
        videos = res.get("videos") or []
        self.status_lbl.setText(f"{self.playlist_title} — Нийт {len(videos)} видео")

        for idx, v in enumerate(videos):
            card = CardWidget()
            card.setBorderRadius(8)
            card.setClickEnabled(False)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(14, 10, 14, 10)

            cb = CheckBox(f"#{v['index']:02d}   {v['title'][:75]}")
            cb.setToolTip(f"{v['title']}\n{v['url']}")
            cb.setChecked(True)
            dur = CaptionLabel(v["duration"])
            dur.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:700;background:transparent;")

            cl.addWidget(cb, 1)
            cl.addWidget(dur)
            self.list_layout.insertWidget(idx, card)
            self.checkboxes.append((cb, v))

    def _toggle_all(self, state: bool):
        for cb, _ in self.checkboxes:
            cb.setChecked(state)

    def _on_download_selected(self):
        selected = [v for cb, v in self.checkboxes if cb.isChecked()]
        if not selected:
            self.status_lbl.setText("Татах видео сонгоно уу!")
            return

        fmt = self.fmt_combo.currentText()
        for v in selected:
            task = DownloadTask(
                url=v["url"],
                format_code=fmt,
                save_dir=self.save_dir,
                title=v["title"],
                platform=v.get("platform") or self.playlist_platform or "YOUTUBE",
                duration=v["duration"],
                resolution=fmt,
            )
            self.task_manager.start_download(task)

        self.status_lbl.setText(f"{len(selected)} видеог татах дараалалд нэмлээ ('Татаж байгаа' цэснээс харна уу)")
