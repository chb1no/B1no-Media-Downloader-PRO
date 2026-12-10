import os
import re
import weakref
from pathlib import Path
import shiboken6
from PySide6.QtCore import Qt, QRunnable, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSizePolicy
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


def _is_qt_valid(obj) -> bool:
    try:
        return obj is not None and shiboken6.isValid(obj)
    except Exception:
        return False


def _fmt_size(size_bytes: int) -> str:
    if not size_bytes or size_bytes <= 0:
        return ""
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


def _clean_display_title(raw: str) -> str:
    s = re.sub(r"\.(?:part|ytdl)$", "", (raw or "").strip(), flags=re.IGNORECASE)
    return re.sub(r"\.f\d+$", "", s, flags=re.IGNORECASE).strip() or (raw or "")


class _DbFetchWorker(QRunnable):
    def __init__(self, db: DatabaseManager, statuses: list[str] | None, generation: int, on_loaded):
        super().__init__()
        self.db = db
        self.statuses = statuses
        self.generation = generation
        self.on_loaded = on_loaded

    def run(self):
        try:
            rows = self.db.get_tasks_by_status(self.statuses)
        except Exception:
            rows = []
        try:
            self.on_loaded(self.generation, rows)
        except RuntimeError:
            pass


class TaskRowWidget(CardWidget):
    def __init__(self, task: DownloadTask, task_manager: TaskManager, mode: str = "ALL"):
        super().__init__()
        self.task = task
        self.task_manager = task_manager
        self.mode = mode
        self._disposed = False
        self._last_visual_state: tuple | None = None
        self._last_status_style: DownloadStatus | None = None
        self.setBorderRadius(10)
        self.setClickEnabled(False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(66)
        self._build()
        self.update_from_task(task)

    def _build(self):
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(3)
        self.lbl_title = StrongBodyLabel()
        self.lbl_title.setWordWrap(False)
        self.lbl_title.setMinimumWidth(0)
        self.lbl_title.setStyleSheet(
            f"color:{TEXT};font-family:'{FONT_UI}';font-size:14px;font-weight:600;background:transparent;"
        )
        self.lbl_meta = CaptionLabel()
        self.lbl_meta.setWordWrap(False)
        self.lbl_meta.setMinimumWidth(0)
        self.lbl_meta.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
        left.addWidget(self.lbl_title)
        left.addWidget(self.lbl_meta)
        lay.addLayout(left, 3)

        mid = QVBoxLayout()
        mid.setSpacing(5)
        self.lbl_status = CaptionLabel()
        self.lbl_status.setWordWrap(False)
        self.lbl_status.setMinimumWidth(140)
        self.lbl_status.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")
        self.bar = ProgressBar()
        self.bar.setRange(0, 100)
        mid.addWidget(self.lbl_status)
        mid.addWidget(self.bar)
        lay.addLayout(mid, 2)

        btns = QHBoxLayout()
        btns.setSpacing(6)

        self.btn_pause = self._mk_tool_btn(FIF.PAUSE, "Түр зогсоох")
        self.btn_resume = self._mk_tool_btn(
            FIF.PLAY, "Дахин татах" if self.mode == "ALL" else "Үргэлжлүүлэх"
        )

        self.btn_open = PushButton(FIF.PLAY, "Тоглуулах")
        self.btn_open.setToolTip("Файл нээх")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.setFixedHeight(32)

        self.btn_folder = self._mk_tool_btn(FIF.FOLDER, "Хавтас нээх")
        self.btn_cancel = self._mk_tool_btn(FIF.DELETE, "Цуцлах / Устгах")

        self.btn_pause.clicked.connect(self._on_pause_clicked)
        self.btn_resume.clicked.connect(self._on_resume_clicked)
        self.btn_open.clicked.connect(self._open_file)
        self.btn_folder.clicked.connect(self._open_folder)
        self.btn_cancel.clicked.connect(self._cancel_or_remove)

        for b in (self.btn_pause, self.btn_resume, self.btn_open, self.btn_folder, self.btn_cancel):
            btns.addWidget(b)
        lay.addLayout(btns)

    def _on_pause_clicked(self):
        if not self._disposed:
            self.task_manager.pause_task(self.task.task_id)

    def _on_resume_clicked(self):
        if not self._disposed:
            self.task_manager.resume_task(self.task.task_id, self.task)

    def _mk_tool_btn(self, icon: FIF, tip: str) -> ToolButton:
        b = ToolButton(icon, self)
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.setFixedSize(32, 32)
        return b

    def update_from_task(self, task: DownloadTask):
        if self._disposed or not _is_qt_valid(self):
            return
        try:
            self.task = task
            clean_title = _clean_display_title(task.title)
            st = task.status
            state_sig = (
                clean_title,
                st,
                round(float(task.progress or 0.0), 1),
                task.speed_text,
                task.eta_text,
                task.error_message,
                task.total_bytes,
                task.format_code,
            )
            if state_sig == self._last_visual_state:
                return
            self._last_visual_state = state_sig

            short_title = clean_title if len(clean_title) <= 68 else clean_title[:65] + "..."
            self.lbl_title.setText(short_title)

            size_txt = _fmt_size(task.total_bytes)
            meta_parts = [task.platform, task.format_code]
            if self.mode == "COMPLETED" and size_txt:
                meta_parts.append(size_txt)
            meta_parts.append(task.created_at)
            self.lbl_meta.setText("  •  ".join(p for p in meta_parts if p))

            show_bar = st in (
                DownloadStatus.DOWNLOADING,
                DownloadStatus.MERGING,
                DownloadStatus.QUEUED,
                DownloadStatus.PAUSED,
            )
            self.bar.setVisible(show_bar)

            style_changed = st != self._last_status_style
            if st == DownloadStatus.COMPLETED:
                self.bar.setValue(100)
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")
                self.lbl_status.setText("Дууссан ✓" if self.mode == "COMPLETED" else "Амжилттай дууссан (100%)")
            elif st == DownloadStatus.DOWNLOADING:
                self.bar.setValue(int(task.progress))
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")
                self.lbl_status.setText(
                    f"Татаж байна: {task.progress:.1f}%   |   {task.speed_text}   |   Үлдсэн: {task.eta_text}"
                )
            elif st == DownloadStatus.MERGING:
                self.bar.setValue(99)
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{ORANGE};font-size:12px;font-weight:600;background:transparent;")
                self.lbl_status.setText("Merge хийж байна...")
            elif st == DownloadStatus.QUEUED:
                self.bar.setValue(int(task.progress))
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
                self.lbl_status.setText("Дараалалд хүлээж байна...")
            elif st == DownloadStatus.PAUSED:
                self.bar.setValue(int(task.progress))
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{ORANGE};font-size:12px;font-weight:600;background:transparent;")
                self.lbl_status.setText(f"Түр зогссон ({task.progress:.1f}%)")
            elif st == DownloadStatus.FAILED:
                self.bar.setValue(int(task.progress))
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{RED};font-size:12px;font-weight:600;background:transparent;")
                err = (task.error_message or "Алдаа гарлаа")[:55]
                self.lbl_status.setText(f"Алдаа: {err}")
            elif st == DownloadStatus.CANCELLED:
                self.bar.setValue(int(task.progress))
                if style_changed:
                    self.lbl_status.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
                self.lbl_status.setText("Цуцлагдсан")
            self._last_status_style = st

            self.btn_pause.setVisible(st == DownloadStatus.DOWNLOADING)
            self.btn_resume.setVisible(st in (DownloadStatus.PAUSED, DownloadStatus.FAILED, DownloadStatus.CANCELLED))
            self.btn_open.setVisible(st == DownloadStatus.COMPLETED)
        except RuntimeError:
            self._disposed = True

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
        if self.task.status in (DownloadStatus.DOWNLOADING, DownloadStatus.MERGING, DownloadStatus.QUEUED):
            self.task_manager.cancel_task(self.task.task_id)
        else:
            self.task_manager.remove_task(self.task.task_id)


class TaskListPage(QWidget):
    CHUNK_SIZE = 25
    _db_rows_ready = Signal(int, list)

    def __init__(self, title: str, subtitle: str, task_manager: TaskManager, db: DatabaseManager, mode: str = "ALL"):
        super().__init__()
        self.page_title = title
        self.page_subtitle = subtitle
        self.task_manager = task_manager
        self.db = db
        self.mode = mode
        self._alive = True

        self._rows: dict[str, TaskRowWidget] = {}
        self._empty_label: QLabel | None = None
        self._cached_db_tasks: dict[str, DownloadTask] = {}
        self._db_loaded: bool = False
        self._dirty: bool = True
        self._fetch_gen: int = 0
        self._pending_tasks: list[DownloadTask] = []
        self._render_offset: int = 0
        self._rendered_order: list[str] = []

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._perform_refresh)

        self._chunk_timer = QTimer(self)
        self._chunk_timer.setSingleShot(True)
        self._chunk_timer.timeout.connect(self._render_next_chunk)

        self._build()

        self._db_rows_ready.connect(self._on_db_rows_ready)
        self.task_manager.task_updated.connect(self._on_task_updated)
        self.task_manager.tasks_changed.connect(self._on_tasks_changed)
        self.task_manager.task_removed.connect(self._on_task_removed)
        self.task_manager.tasks_cleared.connect(self._on_tasks_cleared)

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
        self.search_box.textChanged.connect(self._on_search_changed)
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

        self.scroll_area = SmoothScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet("QScrollArea{background:transparent;border:none;}")

        self.container = QWidget()
        self.container.setStyleSheet("background:transparent;")
        self.list_layout = QVBoxLayout(self.container)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch()

        self.scroll_area.setWidget(self.container)
        root.addWidget(self.scroll_area, 1)

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_alive", False) and _is_qt_valid(self) and not self._dirty:
            self._sync_layout_paint()

    def hideEvent(self, event):
        self._debounce_timer.stop()
        self._chunk_timer.stop()
        if self._render_offset < len(self._pending_tasks):
            self._dirty = True
        super().hideEvent(event)

    def closeEvent(self, event):
        self._alive = False
        self._debounce_timer.stop()
        self._chunk_timer.stop()
        super().closeEvent(event)

    def _sync_layout_paint(self):
        if not _is_qt_valid(self):
            return
        try:
            self.list_layout.activate()
            self.container.updateGeometry()
            self.container.update()
            self.scroll_area.viewport().update()
        except RuntimeError:
            pass

    def _teardown_row(self, row: TaskRowWidget | None):
        if not _is_qt_valid(row):
            return
        try:
            focused = QApplication.focusWidget()
            if focused is not None and (focused is row or row.isAncestorOf(focused)):
                focused.clearFocus()
            row._disposed = True
            row.blockSignals(True)
            row.hide()
            self.list_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        except RuntimeError:
            pass

    def _clear_empty_label(self):
        if _is_qt_valid(self._empty_label):
            try:
                self._empty_label.hide()
                self.list_layout.removeWidget(self._empty_label)
                self._empty_label.setParent(None)
                self._empty_label.deleteLater()
            except RuntimeError:
                pass
        self._empty_label = None

    def _show_empty_label(self):
        self._clear_empty_label()
        msg = (
            "Одоогоор дууссан файл алга."
            if self.mode == "COMPLETED"
            else "Одоогоор жагсаалт хоосон байна."
        )
        empty = QLabel(msg)
        empty.setAlignment(Qt.AlignCenter)
        empty.setStyleSheet(f"color:{MUTED};font-size:14px;padding:50px;background:transparent;")
        self._empty_label = empty
        self.list_layout.insertWidget(0, empty)

    @staticmethod
    def _row_to_task(r: dict) -> DownloadTask:
        st_str = r.get("status") or "QUEUED"
        try:
            st = DownloadStatus(st_str)
        except ValueError:
            st = DownloadStatus.QUEUED
        prog = 100.0 if st == DownloadStatus.COMPLETED else float(r.get("progress") or 0.0)
        return DownloadTask(
            task_id=r["task_id"],
            url=r["url"],
            format_code=r.get("format_code") or "BEST",
            save_dir=r.get("save_dir") or "",
            title=_clean_display_title(r.get("title") or r["url"]),
            platform=r.get("platform") or "Web",
            duration=r.get("duration") or "—",
            resolution=r.get("resolution") or "—",
            file_path=r.get("file_path") or "",
            status=st,
            progress=prog,
            total_bytes=int(r.get("total_bytes") or 0),
            downloaded_bytes=int(r.get("downloaded_bytes") or 0),
            speed_text="Completed" if st == DownloadStatus.COMPLETED else "Paused",
            error_message=r.get("error_message") or "",
            created_at=r.get("created_at") or "",
        )

    def _matches_filter(self, task: DownloadTask) -> bool:
        if self.mode == "ACTIVE" and task.status not in (
            DownloadStatus.DOWNLOADING,
            DownloadStatus.MERGING,
            DownloadStatus.QUEUED,
            DownloadStatus.PAUSED,
        ):
            return False
        if self.mode == "COMPLETED" and task.status != DownloadStatus.COMPLETED:
            return False
        q = self.search_box.text().strip().lower()
        if q:
            return q in task.title.lower() or q in task.platform.lower() or q in task.format_code.lower()
        return True

    def _request_async_db_reload(self):
        if not self._alive or self.mode not in ("ALL", "COMPLETED"):
            self._db_loaded = True
            return
        self._fetch_gen += 1
        gen = self._fetch_gen
        statuses = ["COMPLETED"] if self.mode == "COMPLETED" else None
        page_ref = weakref.ref(self)

        def _emit_to_page(g, rows):
            pg = page_ref()
            if pg is not None and getattr(pg, "_alive", False) and _is_qt_valid(pg):
                pg._db_rows_ready.emit(g, rows)

        worker = _DbFetchWorker(self.db, statuses, gen, _emit_to_page)
        QThreadPool.globalInstance().start(worker)

    def _on_db_rows_ready(self, generation: int, rows: list):
        if not getattr(self, "_alive", False) or not _is_qt_valid(self) or generation != self._fetch_gen:
            return
        self._cached_db_tasks = {r["task_id"]: self._row_to_task(r) for r in rows}
        self._db_loaded = True
        self._dirty = True
        if self.isVisible():
            self._perform_refresh()

    def _build_filtered_tasks(self) -> list[DownloadTask]:
        tasks_map: dict[str, DownloadTask] = {}
        if self.mode in ("ALL", "COMPLETED"):
            tasks_map.update(self._cached_db_tasks)

        for tid, active_t in self.task_manager.active_tasks.items():
            tasks_map[tid] = active_t

        result = [t for t in tasks_map.values() if self._matches_filter(t)]
        result.sort(key=lambda x: x.created_at, reverse=True)
        return result

    def _on_search_changed(self):
        self._dirty = True
        if self.isVisible():
            self._debounce_timer.start(80)

    def _on_task_removed(self, task_id: str):
        if not _is_qt_valid(self):
            return
        self._cached_db_tasks.pop(task_id, None)
        self._pending_tasks = [t for t in self._pending_tasks if t.task_id != task_id]
        row = self._rows.pop(task_id, None)
        if row is not None:
            self._teardown_row(row)
            if task_id in self._rendered_order:
                self._rendered_order.remove(task_id)
            self._render_offset = min(self._render_offset, len(self._pending_tasks))
            total_cnt = max(len(self._rows), len(self._pending_tasks))
            self.count_badge.setText(str(total_cnt))
            if total_cnt == 0:
                self._show_empty_label()
        else:
            self._dirty = True

    def _on_tasks_cleared(self):
        if not _is_qt_valid(self):
            return
        self._debounce_timer.stop()
        self._chunk_timer.stop()
        self._fetch_gen += 1
        self._cached_db_tasks.clear()
        self._pending_tasks.clear()
        self._rendered_order.clear()
        self._render_offset = 0
        for row in list(self._rows.values()):
            self._teardown_row(row)
        self._rows.clear()
        self._db_loaded = True
        self._dirty = False
        self.count_badge.setText("0")
        self._show_empty_label()

    def _on_tasks_changed(self):
        if not _is_qt_valid(self):
            return
        if self.mode in ("ALL", "COMPLETED"):
            for tid, t in self.task_manager.active_tasks.items():
                self._cached_db_tasks[tid] = t
        self._dirty = True
        if self.isVisible():
            self._debounce_timer.start(100)

    def refresh(self, force: bool = False):
        """Fast tab-switch entry: instant no-op when clean; triggers async DB + chunked UI when dirty."""
        if not getattr(self, "_alive", False) or not _is_qt_valid(self):
            return
        try:
            if not self._db_loaded and self.mode in ("ALL", "COMPLETED"):
                self._request_async_db_reload()
                if any(self._matches_filter(t) for t in self.task_manager.active_tasks.values()):
                    self._perform_refresh()
                return
            if not force and not self._dirty:
                if self.isVisible():
                    self.container.setUpdatesEnabled(False)
                    try:
                        for tid, row in list(self._rows.items()):
                            latest = self.task_manager.active_tasks.get(tid) or self._cached_db_tasks.get(tid)
                            if latest is not None and _is_qt_valid(row):
                                row.update_from_task(latest)
                    finally:
                        self.container.setUpdatesEnabled(True)
                return
            self._perform_refresh()
        except RuntimeError:
            pass

    def _perform_refresh(self):
        if not getattr(self, "_alive", False) or not _is_qt_valid(self):
            return
        self._chunk_timer.stop()
        self._dirty = False

        tasks = self._build_filtered_tasks()
        self.count_badge.setText(str(len(tasks)))
        self._clear_empty_label()

        target_ids = {t.task_id for t in tasks}
        stale_ids = [tid for tid in self._rows if tid not in target_ids]
        for tid in stale_ids:
            row = self._rows.pop(tid)
            self._teardown_row(row)
            if tid in self._rendered_order:
                self._rendered_order.remove(tid)

        if not tasks:
            self._show_empty_label()
            self._pending_tasks = []
            self._rendered_order = []
            return

        new_order = [t.task_id for t in tasks]
        # Fast path: existing widgets already match exact order -> update in-place without layout mutations
        if self._rendered_order == new_order and all(tid in self._rows for tid in new_order):
            self.container.setUpdatesEnabled(False)
            try:
                for t in tasks:
                    row = self._rows.get(t.task_id)
                    if _is_qt_valid(row):
                        row.update_from_task(t)
                        row.show()
            finally:
                self.container.setUpdatesEnabled(True)
            self._pending_tasks = tasks
            self._render_offset = len(tasks)
            self._sync_layout_paint()
            return

        # Rebuilding ordered layout cleanly: hide detached rows immediately so they NEVER ghost-paint over new rows
        if self._rendered_order != new_order[: len(self._rendered_order)]:
            self.container.setUpdatesEnabled(False)
            try:
                for tid in list(self._rows.keys()):
                    row = self._rows.get(tid)
                    if _is_qt_valid(row):
                        try:
                            row.hide()
                            self.list_layout.removeWidget(row)
                        except RuntimeError:
                            pass
            finally:
                self.container.setUpdatesEnabled(True)
            self._rendered_order = []

        self._pending_tasks = tasks
        self._render_offset = 0
        self._render_next_chunk()

    def _render_next_chunk(self):
        if not getattr(self, "_alive", False) or not _is_qt_valid(self) or (not self.isVisible() and self._render_offset > 0):
            if self._render_offset < len(self._pending_tasks):
                self._dirty = True
            return
        if self._render_offset >= len(self._pending_tasks):
            return

        end = min(len(self._pending_tasks), self._render_offset + self.CHUNK_SIZE)
        self.container.setUpdatesEnabled(False)
        try:
            for idx in range(self._render_offset, end):
                t = self._pending_tasks[idx]
                row = self._rows.get(t.task_id)
                insert_pos = min(idx, max(0, self.list_layout.count() - 1))
                if not _is_qt_valid(row):
                    row = TaskRowWidget(t, self.task_manager, mode=self.mode)
                    self._rows[t.task_id] = row
                    self.list_layout.insertWidget(insert_pos, row)
                    row.show()
                else:
                    row.update_from_task(t)
                    try:
                        if self.list_layout.indexOf(row) != insert_pos:
                            self.list_layout.insertWidget(insert_pos, row)
                    except RuntimeError:
                        pass
                    row.show()
                if idx < len(self._rendered_order):
                    self._rendered_order[idx] = t.task_id
                else:
                    self._rendered_order.append(t.task_id)
        finally:
            self.container.setUpdatesEnabled(True)

        self._render_offset = end
        self._sync_layout_paint()
        if self._render_offset < len(self._pending_tasks):
            self._chunk_timer.start(10)

    def _on_task_updated(self, task: DownloadTask):
        if not getattr(self, "_alive", False) or not _is_qt_valid(self):
            return
        if self.mode in ("ALL", "COMPLETED"):
            self._cached_db_tasks[task.task_id] = task

        row = self._rows.get(task.task_id)
        if _is_qt_valid(row):
            if self.mode == "ACTIVE" and not self._matches_filter(task):
                self._rows.pop(task.task_id, None)
                self._teardown_row(row)
                if task.task_id in self._rendered_order:
                    self._rendered_order.remove(task.task_id)
                self._pending_tasks = [t for t in self._pending_tasks if t.task_id != task.task_id]
                self._render_offset = min(self._render_offset, len(self._pending_tasks))
                total_cnt = max(len(self._rows), len(self._pending_tasks))
                self.count_badge.setText(str(total_cnt))
                if total_cnt == 0:
                    self._show_empty_label()
            elif self.isVisible():
                row.update_from_task(task)
            else:
                row.task = task
                self._dirty = True
            return

        # Task is not yet in self._rows
        if not self._matches_filter(task):
            return

        if not self.isVisible():
            self._dirty = True
            return

        # If chunked rendering is still populating _pending_tasks, don't reset/restart whole list
        if self._render_offset < len(self._pending_tasks):
            for i, pending in enumerate(self._pending_tasks):
                if pending.task_id == task.task_id:
                    self._pending_tasks[i] = task
                    return
            return

        # Insert just this single new row at the top in O(1) without rebuilding 100+ history widgets
        self.container.setUpdatesEnabled(False)
        try:
            self._clear_empty_label()
            new_row = TaskRowWidget(task, self.task_manager, mode=self.mode)
            self._rows[task.task_id] = new_row
            self._rendered_order.insert(0, task.task_id)
            self._pending_tasks.insert(0, task)
            self._render_offset += 1
            self.list_layout.insertWidget(0, new_row)
            new_row.show()
            self.count_badge.setText(str(max(len(self._rows), len(self._pending_tasks))))
        finally:
            self.container.setUpdatesEnabled(True)
        self._sync_layout_paint()

    def _clear_history(self):
        self.task_manager.clear_all_tasks()
