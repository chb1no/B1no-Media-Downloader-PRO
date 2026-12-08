import os
from pathlib import Path
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    ProgressBar,
    PushButton,
    SearchLineEdit,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    ToolButton,
)
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, ORANGE, RED, TEXT
from widgets.neon_widgets import NeonCard
from core.paths import reveal_in_folder
from core.models import DownloadTask, DownloadStatus
from app.task_manager import TaskManager
from database.db_manager import DatabaseManager


class TaskRowWidget(CardWidget):
    def __init__(self, task: DownloadTask, task_manager: TaskManager):
        super().__init__()
        self.task = task
        self.task_manager = task_manager
        self.setBorderRadius(10)
        self.setClickEnabled(False)
        self._build()
        self.update_from_task(task)

    def _build(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(4)
        self.lbl_title = StrongBodyLabel()
        self.lbl_title.setStyleSheet(f"color:{TEXT};font-family:'{FONT_UI}';font-size:14px;font-weight:600;background:transparent;")
        self.lbl_meta = CaptionLabel()
        self.lbl_meta.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
        left.addWidget(self.lbl_title)
        left.addWidget(self.lbl_meta)
        lay.addLayout(left, 3)

        mid = QVBoxLayout()
        mid.setSpacing(6)
        self.lbl_status = CaptionLabel()
        self.lbl_status.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")
        self.bar = ProgressBar()
        self.bar.setRange(0, 100)
        mid.addWidget(self.lbl_status)
        mid.addWidget(self.bar)
        lay.addLayout(mid, 2)

        btns = QHBoxLayout()
        btns.setSpacing(6)

        self.btn_pause = self._mk_tool_btn(FIF.PAUSE, "Түр зогсоох")
        self.btn_resume = self._mk_tool_btn(FIF.PLAY, "Үргэлжлүүлэх")

        self.btn_open = PushButton(FIF.PLAY, "Тоглуулах")
        self.btn_open.setToolTip("Файл нээх")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.setFixedHeight(32)

        self.btn_folder = self._mk_tool_btn(FIF.FOLDER, "Хавтас нээх")
        self.btn_cancel = self._mk_tool_btn(FIF.DELETE, "Цуцлах / Устгах")

        self.btn_pause.clicked.connect(lambda: self.task_manager.pause_task(self.task.task_id))
        self.btn_resume.clicked.connect(lambda: self.task_manager.resume_task(self.task.task_id))
        self.btn_open.clicked.connect(self._open_file)
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_cancel.clicked.connect(self._cancel_or_remove)

        for b in (self.btn_pause, self.btn_resume, self.btn_open, self.btn_folder, self.btn_cancel):
            btns.addWidget(b)
        lay.addLayout(btns)

    def _mk_tool_btn(self, icon: FIF, tip: str) -> ToolButton:
        b = ToolButton(icon, self)
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedSize(32, 32)
        return b

    def update_from_task(self, task: DownloadTask):
        self.task = task
        short_title = task.title if len(task.title) <= 68 else task.title[:65] + "..."
        self.lbl_title.setText(short_title)
        self.lbl_meta.setText(f"{task.platform}  •  {task.format_code}  •  {task.created_at}")
        self.bar.setValue(int(task.progress))

        st = task.status
        if st == DownloadStatus.DOWNLOADING:
            self.lbl_status.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")
            self.lbl_status.setText(f"Татаж байна: {task.progress:.1f}%   |   {task.speed_text}   |   Үлдсэн: {task.eta_text}")
        elif st == DownloadStatus.QUEUED:
            self.lbl_status.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
            self.lbl_status.setText("Дараалалд хүлээж байна...")
        elif st == DownloadStatus.PAUSED:
            self.lbl_status.setStyleSheet(f"color:{ORANGE};font-size:12px;font-weight:600;background:transparent;")
            self.lbl_status.setText(f"Түр зогссон ({task.progress:.1f}%)")
        elif st == DownloadStatus.COMPLETED:
            self.lbl_status.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
            self.lbl_status.setText("Амжилттай дууссан (100%)")
        elif st == DownloadStatus.FAILED:
            self.lbl_status.setStyleSheet(f"color:{RED};font-size:12px;font-weight:600;background:transparent;")
            err = (task.error_message or "Алдаа гарлаа")[:55]
            self.lbl_status.setText(f"Алдаа: {err}")
        elif st == DownloadStatus.CANCELLED:
            self.lbl_status.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
            self.lbl_status.setText("Цуцлагдсан")

        self.btn_pause.setVisible(st == DownloadStatus.DOWNLOADING)
        self.btn_resume.setVisible(st in (DownloadStatus.PAUSED, DownloadStatus.FAILED, DownloadStatus.CANCELLED))
        self.btn_open.setVisible(st == DownloadStatus.COMPLETED)

    def _open_file(self):
        if self.task.file_path and Path(self.task.file_path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.task.file_path))
        else:
            self._open_folder()

    def _open_folder(self):
        if self.task.file_path and Path(self.task.file_path).exists():
            reveal_in_folder(self.task.file_path)
            return
        target = self.task.save_dir or str(Path.home() / "Downloads")
        if os.path.exists(target):
            reveal_in_folder(target)

    def _cancel_or_remove(self):
        if self.task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED):
            self.task_manager.cancel_task(self.task.task_id)
        else:
            self.task_manager.remove_task(self.task.task_id)


class TaskListPage(QWidget):
    def __init__(self, title: str, subtitle: str, task_manager: TaskManager, db: DatabaseManager, mode: str = "ALL"):
        super().__init__()
        self.page_title = title
        self.page_subtitle = subtitle
        self.task_manager = task_manager
        self.db = db
        self.mode = mode
        self._rows: dict[str, TaskRowWidget] = {}
        self._build()

        self.task_manager.task_updated.connect(self._on_task_updated)
        self.task_manager.tasks_changed.connect(self.refresh)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        head = NeonCard(12, glow=False)
        hl = QVBoxLayout(head)
        hl.setContentsMargins(20, 16, 20, 16)
        hl.setSpacing(8)

        top_row = QHBoxLayout()
        t = SubtitleLabel(self.page_title)
        self.count_badge = QLabel("0")
        self.count_badge.setStyleSheet(
            f"color:{CYAN};background:rgba(76, 194, 255, 24);border:1px solid rgba(76, 194, 255, 80);"
            "border-radius:10px;padding:2px 10px;font-weight:700;font-size:12px;"
        )
        top_row.addWidget(t)
        top_row.addSpacing(8)
        top_row.addWidget(self.count_badge)
        top_row.addStretch()

        self.search_box = SearchLineEdit()
        self.search_box.setPlaceholderText("Хайх...")
        self.search_box.setFixedSize(250, 34)
        self.search_box.textChanged.connect(self.refresh)
        top_row.addWidget(self.search_box)

        if self.mode == "ALL":
            btn_clear = PushButton(FIF.DELETE, "Түүх цэвэрлэх")
            btn_clear.setCursor(Qt.PointingHandCursor)
            btn_clear.setFixedHeight(34)
            btn_clear.clicked.connect(self._clear_history)
            top_row.addWidget(btn_clear)

        sub = CaptionLabel(self.page_subtitle)
        sub.setStyleSheet(f"color:{MUTED};font-size:13px;background:transparent;")

        hl.addLayout(top_row)
        hl.addWidget(sub)
        root.addWidget(head)

        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")

        self.container = QWidget()
        self.container.setStyleSheet("background:transparent;")
        self.list_layout = QVBoxLayout(self.container)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch()

        scroll.setWidget(self.container)
        root.addWidget(scroll, 1)

    def _load_tasks(self) -> list[DownloadTask]:
        tasks_map: dict[str, DownloadTask] = {}

        if self.mode in ("ALL", "COMPLETED"):
            for r in self.db.get_tasks_by_status(None):
                st_str = r.get("status") or "QUEUED"
                try:
                    st = DownloadStatus(st_str)
                except ValueError:
                    st = DownloadStatus.QUEUED
                tasks_map[r["task_id"]] = DownloadTask(
                    task_id=r["task_id"],
                    url=r["url"],
                    format_code=r.get("format_code") or "BEST",
                    save_dir=r.get("save_dir") or "",
                    title=r.get("title") or r["url"],
                    platform=r.get("platform") or "Web",
                    duration=r.get("duration") or "—",
                    resolution=r.get("resolution") or "—",
                    file_path=r.get("file_path") or "",
                    status=st,
                    progress=float(r.get("progress") or 0.0),
                    total_bytes=int(r.get("total_bytes") or 0),
                    downloaded_bytes=int(r.get("downloaded_bytes") or 0),
                    speed_text="Completed" if st == DownloadStatus.COMPLETED else "Paused",
                    created_at=r.get("created_at") or "",
                )

        for tid, active_t in self.task_manager.active_tasks.items():
            tasks_map[tid] = active_t

        result = list(tasks_map.values())
        if self.mode == "ACTIVE":
            result = [t for t in result if t.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED, DownloadStatus.PAUSED)]
        elif self.mode == "COMPLETED":
            result = [t for t in result if t.status == DownloadStatus.COMPLETED]

        q = self.search_box.text().strip().lower()
        if q:
            result = [t for t in result if q in t.title.lower() or q in t.platform.lower() or q in t.format_code.lower()]

        result.sort(key=lambda x: x.created_at, reverse=True)
        return result

    def refresh(self):
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows.clear()

        tasks = self._load_tasks()
        self.count_badge.setText(str(len(tasks)))

        if not tasks:
            empty = QLabel("Одоогоор жагсаалт хоосон байна.")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet(f"color:{MUTED};font-size:14px;padding:50px;background:transparent;")
            self.list_layout.insertWidget(0, empty)
            return

        for idx, t in enumerate(tasks):
            row = TaskRowWidget(t, self.task_manager)
            self._rows[t.task_id] = row
            self.list_layout.insertWidget(idx, row)

    def _on_task_updated(self, task: DownloadTask):
        row = self._rows.get(task.task_id)
        if row:
            row.update_from_task(task)
        elif self.mode == "ACTIVE" and task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.QUEUED):
            self.refresh()

    def _clear_history(self):
        for r in self.db.get_tasks_by_status(["COMPLETED", "FAILED", "CANCELLED"]):
            self.db.delete_task(r["task_id"])
            self.task_manager.active_tasks.pop(r["task_id"], None)
        self.refresh()
