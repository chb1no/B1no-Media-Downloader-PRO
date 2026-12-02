from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    IconWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
)
from ui.theme import CYAN, GREEN, MUTED, TEXT, create_app_icon
from widgets.neon_widgets import NeonCard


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
    def __init__(self):
        super().__init__()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        hero = NeonCard(12, True)
        hl = QHBoxLayout(hero)
        hl.setContentsMargins(26, 24, 26, 24)
        hl.setSpacing(18)

        logo = IconWidget(create_app_icon(), hero)
        logo.setFixedSize(56, 56)

        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        title = TitleLabel("B1no Media Downloader PRO")
        sub = BodyLabel("Windows 11 Fluent 2 Edition  •  Version 5.5")
        sub.setStyleSheet(f"color:{CYAN};font-size:13px;font-weight:600;background:transparent;")
        desc = CaptionLabel(
            "Олон платформ, HLS/m3u8 урсгал баригч, плейлист бөөнөөр татах, хурд хязгаарлагч болон SQLite түүхийн удирдлага."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")

        text_col.addWidget(title)
        text_col.addWidget(sub)
        text_col.addSpacing(4)
        text_col.addWidget(desc)

        hl.addWidget(logo, 0, Qt.AlignTop)
        hl.addLayout(text_col, 1)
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
