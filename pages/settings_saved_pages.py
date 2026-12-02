from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFileDialog
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SmoothScrollArea,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
)
from ui.theme import FONT_UI, GREEN, MUTED, TEXT
from widgets.neon_widgets import NeonCard
from core.models import DownloadTask
from app.task_manager import TaskManager
from database.db_manager import DatabaseManager


class SettingsPage(QWidget):
    settings_saved = Signal()

    def __init__(self, db: DatabaseManager, task_manager: TaskManager):
        super().__init__()
        self.db = db
        self.task_manager = task_manager
        self._build()
        self.load_values()

    def _mk_label(self, text: str) -> BodyLabel:
        lbl = BodyLabel(text)
        lbl.setFixedWidth(340)
        lbl.setStyleSheet(
            f"color:{TEXT};font-family:'{FONT_UI}';font-size:13px;font-weight:600;background:transparent;"
        )
        return lbl

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        header = NeonCard(12, glow=False)
        hl = QVBoxLayout(header)
        hl.setContentsMargins(20, 16, 20, 16)
        hl.setSpacing(4)
        h1 = SubtitleLabel("Програмын тохиргоо")
        h2 = CaptionLabel("Бүх тохиргоо өгөгдлийн санд хадгалагдаж, програм асах бүрд автоматаар уншигдана.")
        h2.setStyleSheet(f"color:{MUTED};font-family:'{FONT_UI}';font-size:13px;background:transparent;")
        hl.addWidget(h1)
        hl.addWidget(h2)
        root.addWidget(header)

        body = NeonCard(12, glow=False)
        bl = QVBoxLayout(body)
        bl.setContentsMargins(22, 20, 22, 20)
        bl.setSpacing(16)

        # 1. Анхдагч хадгалах хавтас
        r1 = QHBoxLayout()
        r1.setSpacing(12)
        self.dir_input = LineEdit()
        self.dir_input.setFixedHeight(38)

        btn_dir = PushButton(FIF.FOLDER, "Сонгох...")
        btn_dir.setCursor(Qt.PointingHandCursor)
        btn_dir.setFixedHeight(38)
        btn_dir.clicked.connect(self._browse_dir)
        r1.addWidget(self._mk_label("Анхдагч хадгалах хавтас:"))
        r1.addWidget(self.dir_input, 1)
        r1.addWidget(btn_dir)
        bl.addLayout(r1)

        # 2. Нэг зэрэг татах урсгал
        r2 = QHBoxLayout()
        r2.setSpacing(12)
        self.conc_spin = SpinBox()
        self.conc_spin.setRange(1, 5)
        self.conc_spin.setFixedSize(220, 38)
        self._style_spin_box(self.conc_spin)
        r2.addWidget(self._mk_label("Нэг зэрэг татах урсгал (1–5):"))
        r2.addWidget(self.conc_spin)
        r2.addStretch()
        bl.addLayout(r2)

        # 3. Хурдны хязгаар
        r3 = QHBoxLayout()
        r3.setSpacing(12)
        self.speed_spin = SpinBox()
        self.speed_spin.setRange(0, 500000)
        self.speed_spin.setSingleStep(500)
        self.speed_spin.setSuffix("  KB/s")
        self.speed_spin.setFixedSize(220, 38)
        self._style_spin_box(self.speed_spin)
        r3.addWidget(self._mk_label("Хурдны хязгаар (0 = Хязгааргүй):"))
        r3.addWidget(self.speed_spin)
        r3.addStretch()
        bl.addLayout(r3)

        # 4. Анхдагч чанар
        r4 = QHBoxLayout()
        r4.setSpacing(12)
        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["BEST", "1080p", "720p", "480p", "360p", "MP3 HQ", "MP3"])
        self.fmt_combo.setFixedSize(220, 38)
        r4.addWidget(self._mk_label("Анхдагч видео / аудио чанар:"))
        r4.addWidget(self.fmt_combo)
        r4.addStretch()
        bl.addLayout(r4)

        # 5. Cookie хөтөч
        r5 = QHBoxLayout()
        r5.setSpacing(12)
        self.cookie_combo = ComboBox()
        self.cookie_combo.addItems(["Auto (No Cookie)", "Chrome", "Edge", "Firefox"])
        self.cookie_combo.setFixedSize(220, 38)
        r5.addWidget(self._mk_label("Анхдагч Cookie хөтөч (403 хамгаалалт):"))
        r5.addWidget(self.cookie_combo)
        r5.addStretch()
        bl.addLayout(r5)

        bl.addStretch()
        self.status_lbl = CaptionLabel("")
        self.status_lbl.setStyleSheet(f"color:{GREEN};font-family:'{FONT_UI}';font-size:13px;font-weight:600;background:transparent;")
        bl.addWidget(self.status_lbl)

        btn_save = PrimaryPushButton(FIF.SAVE, "Тохиргоог хадгалах")
        btn_save.setFixedHeight(44)
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.clicked.connect(self.save_values)
        bl.addWidget(btn_save)

        root.addWidget(body, 1)

    def _style_spin_box(self, spin: SpinBox):
        """Force crisp high-contrast white text on SpinBox and its inner QLineEdit."""
        spin.setStyleSheet(
            spin.styleSheet()
            + "\nSpinBox, SpinBox QLineEdit { color: #FFFFFF; font-weight: 600; }"
        )
        pal = spin.palette()
        white = QColor("#FFFFFF")
        pal.setColor(QPalette.ColorRole.Text, white)
        pal.setColor(QPalette.ColorRole.WindowText, white)
        pal.setColor(QPalette.ColorRole.ButtonText, white)
        spin.setPalette(pal)
        le = spin.lineEdit()
        if le is not None:
            le_pal = le.palette()
            le_pal.setColor(QPalette.ColorRole.Text, white)
            le.setPalette(le_pal)
            le.setStyleSheet("color: #FFFFFF; font-weight: 600; background: transparent;")

    def _browse_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Хадгалах хавтас сонгох", self.dir_input.text())
        if folder:
            self.dir_input.setText(folder)

    def load_values(self):
        cfg = self.db.get_all_settings()
        self.dir_input.setText(cfg.get("save_dir", str(Path.home() / "Downloads")))
        self.conc_spin.setValue(int(cfg.get("max_concurrent", 3)))
        self.speed_spin.setValue(int(cfg.get("speed_limit_kbps", 0)))
        self.fmt_combo.setCurrentText(cfg.get("default_format", "BEST"))
        self.cookie_combo.setCurrentText(cfg.get("cookie_browser", "Auto (No Cookie)"))

    def save_values(self):
        self.db.set_setting("save_dir", self.dir_input.text().strip())
        self.db.set_setting("max_concurrent", str(self.conc_spin.value()))
        self.db.set_setting("speed_limit_kbps", str(self.speed_spin.value()))
        self.db.set_setting("default_format", self.fmt_combo.currentText())
        self.db.set_setting("cookie_browser", self.cookie_combo.currentText())

        self.task_manager.apply_settings()
        self.settings_saved.emit()
        self.status_lbl.setText("Тохиргоо амжилттай хадгалагдаж, шууд идэвхэжлээ!")
        if self.isVisible():
            InfoBar.success(
                title="Амжилттай",
                content="Тохиргоо хадгалагдлаа.",
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
                parent=self,
            )


class SavedLinksPage(QWidget):
    def __init__(self, db: DatabaseManager, task_manager: TaskManager):
        super().__init__()
        self.db = db
        self.task_manager = task_manager
        self._build()
        self.refresh()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        top = NeonCard(12, glow=False)
        tl = QVBoxLayout(top)
        tl.setContentsMargins(20, 16, 20, 16)
        tl.setSpacing(10)

        hdr = SubtitleLabel("Хадгалсан линкүүд")
        tl.addWidget(hdr)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.url_in = LineEdit()
        self.url_in.setPlaceholderText("Хадгалах URL линкээ оруулна уу...")
        self.url_in.setClearButtonEnabled(True)
        self.url_in.setFixedHeight(38)

        self.title_in = LineEdit()
        self.title_in.setPlaceholderText("Нэр / Тэмдэглэл (заавал биш)...")
        self.title_in.setClearButtonEnabled(True)
        self.title_in.setFixedHeight(38)
        self.title_in.setFixedWidth(250)

        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["BEST", "1080p", "720p", "MP3 HQ", "MP3"])
        self.fmt_combo.setFixedSize(115, 38)

        btn_paste = PushButton(FIF.PASTE, "Хуулж тавих")
        btn_paste.setCursor(Qt.PointingHandCursor)
        btn_paste.setFixedHeight(38)

        btn_add = PrimaryPushButton(FIF.ADD, "Хадгалах")
        btn_add.setCursor(Qt.PointingHandCursor)
        btn_add.setFixedHeight(38)

        btn_paste.clicked.connect(self._paste)
        btn_add.clicked.connect(self._add_link)

        row1.addWidget(self.url_in, 1)
        row1.addWidget(self.title_in)
        row1.addWidget(self.fmt_combo)
        row1.addWidget(btn_paste)
        row1.addWidget(btn_add)
        tl.addLayout(row1)
        root.addWidget(top)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        self.box = QWidget()
        self.box.setStyleSheet("background:transparent;")
        self.cards = QVBoxLayout(self.box)
        self.cards.setContentsMargins(0, 0, 6, 0)
        self.cards.setSpacing(8)
        self.cards.addStretch()
        scroll.setWidget(self.box)
        root.addWidget(scroll, 1)

    def _paste(self):
        t = QGuiApplication.clipboard().text().strip()
        if t:
            self.url_in.setText(t)

    def _add_link(self):
        url = self.url_in.text().strip()
        if not url:
            return
        self.db.add_saved_link(self.title_in.text(), url, "", self.fmt_combo.currentText())
        self.url_in.clear()
        self.title_in.clear()
        self.refresh()

    def refresh(self):
        while self.cards.count() > 1:
            item = self.cards.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        rows = self.db.get_saved_links()
        if not rows:
            lbl = QLabel("Хадгалсан линк одоогоор алга байна.")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setStyleSheet(f"color:{MUTED};font-family:'{FONT_UI}';font-size:14px;padding:40px;background:transparent;")
            self.cards.insertWidget(0, lbl)
            return

        for idx, r in enumerate(rows):
            card = CardWidget()
            card.setBorderRadius(10)
            card.setClickEnabled(False)
            cl = QHBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 12)
            cl.setSpacing(12)

            info = QVBoxLayout()
            info.setSpacing(3)
            t = StrongBodyLabel(f"[{r['format_code']}]  {r['title'][:75]}")
            u = CaptionLabel(r["url"][:95])
            u.setStyleSheet(f"color:{MUTED};font-family:'{FONT_UI}';font-size:12px;background:transparent;")
            info.addWidget(t)
            info.addWidget(u)
            cl.addLayout(info, 1)

            btn_dl = PrimaryPushButton(FIF.DOWNLOAD, "Татах")
            btn_dl.setCursor(Qt.PointingHandCursor)
            btn_dl.setFixedHeight(32)
            btn_dl.clicked.connect(lambda _, item=r: self._download_item(item))

            btn_del = ToolButton(FIF.DELETE, card)
            btn_del.setToolTip("Устгах")
            btn_del.setCursor(Qt.PointingHandCursor)
            btn_del.setFixedSize(32, 32)
            btn_del.clicked.connect(lambda _, lid=r["id"]: self._delete_item(lid))

            cl.addWidget(btn_dl)
            cl.addWidget(btn_del)
            self.cards.insertWidget(idx, card)

    def _download_item(self, item: dict):
        save_dir = self.db.get_setting("save_dir", str(Path.home() / "Downloads"))
        task = DownloadTask(
            url=item["url"],
            format_code=item.get("format_code") or "BEST",
            save_dir=save_dir,
            title=item.get("title") or item["url"],
        )
        self.task_manager.start_download(task)

    def _delete_item(self, link_id: int):
        self.db.delete_saved_link(link_id)
        self.refresh()
