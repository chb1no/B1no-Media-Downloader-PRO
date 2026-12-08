import logging
import urllib.request
from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool
from core.models import DownloadTask, DownloadStatus
from core.engines.ytdlp_engine import YtDlpEngine
from database.db_manager import DatabaseManager

logger = logging.getLogger("B1noApp")


class _AnalyzeWorker(QRunnable):
    def __init__(self, engine: YtDlpEngine, url: str, callback):
        super().__init__()
        self.engine = engine
        self.url = url
        self.callback = callback

    def run(self):
        try:
            result = self.engine.analyze(self.url)
        except Exception as exc:
            logger.exception("Analyze worker crashed for %s: %s", self.url, exc)
            result = {"ok": False, "error": str(exc) or "URL шинжлэх үед алдаа гарлаа."}
        thumb_url = result.get("thumbnail")
        if result.get("ok") and thumb_url:
            try:
                req = urllib.request.Request(thumb_url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    result["thumbnail_bytes"] = resp.read()
            except Exception:
                result["thumbnail_bytes"] = b""
        self.callback(result)


class _DownloadWorker(QRunnable):
    def __init__(self, engine: YtDlpEngine, task: DownloadTask, on_update, get_ctrl):
        super().__init__()
        self.engine = engine
        self.task = task
        self.on_update = on_update
        self.get_ctrl = get_ctrl

    def run(self):
        try:
            self.engine.download(self.task, self.on_update, self.get_ctrl)
        except Exception as exc:
            logger.exception("Download worker crashed [%s]: %s", self.task.task_id, exc)
            self.task.status = DownloadStatus.FAILED
            self.task.error_message = str(exc) or "Таталтын үед алдаа гарлаа."
            self.task.speed_text = "Error"
            self.on_update(self.task)


class TaskManager(QObject):
    analyze_finished = Signal(dict)
    task_updated = Signal(object)
    playlist_loaded = Signal(dict)
    tasks_changed = Signal()

    def __init__(self, db: DatabaseManager, max_concurrent: int = 3):
        super().__init__()
        self.db = db
        self.pool = QThreadPool.globalInstance()
        self.engine = YtDlpEngine(browser_for_cookies=None)
        self._control_states: dict[str, str] = {}
        self.active_tasks: dict[str, DownloadTask] = {}

        self.apply_settings()
        self._restore_incomplete_tasks()

    def apply_settings(self):
        cfg = self.db.get_all_settings()
        try:
            conc = max(1, min(8, int(cfg.get("max_concurrent", 3))))
        except ValueError:
            conc = 3
        self.pool.setMaxThreadCount(conc + 2)

        browser_map = {"Chrome": "chrome", "Edge": "edge", "Firefox": "firefox"}
        self.engine.browser_for_cookies = browser_map.get(cfg.get("cookie_browser", ""))

        try:
            limit_kb = int(cfg.get("speed_limit_kbps", 0))
        except ValueError:
            limit_kb = 0
        self.engine.rate_limit_bytes = limit_kb * 1024 if limit_kb > 0 else None

    def _restore_incomplete_tasks(self):
        rows = self.db.get_tasks_by_status(["DOWNLOADING", "QUEUED", "PAUSED"])
        for r in rows:
            t = DownloadTask(
                task_id=r["task_id"],
                url=r["url"],
                format_code=r["format_code"] or "BEST",
                save_dir=r["save_dir"] or "",
                title=r["title"] or r["url"],
                platform=r["platform"] or "Web",
                duration=r["duration"] or "—",
                resolution=r["resolution"] or "—",
                file_path=r["file_path"] or "",
                status=DownloadStatus.PAUSED,
                progress=float(r["progress"] or 0.0),
                total_bytes=int(r["total_bytes"] or 0),
                downloaded_bytes=int(r["downloaded_bytes"] or 0),
                speed_text="Paused",
                created_at=r["created_at"] or "",
                time_range=(r["time_range"] if "time_range" in r.keys() else "") or "",
            )
            self.active_tasks[t.task_id] = t
            self.db.upsert_task(t)

    def set_browser_cookies(self, browser_name: str | None):
        self.engine.browser_for_cookies = browser_name

    def analyze_url(self, url: str):
        worker = _AnalyzeWorker(
            self.engine,
            url,
            lambda res: self.analyze_finished.emit(res),
        )
        self.pool.start(worker)

    def start_download(self, task: DownloadTask):
        self._control_states[task.task_id] = "RUN"
        task.status = DownloadStatus.QUEUED
        task.error_message = ""
        self.active_tasks[task.task_id] = task
        self.db.upsert_task(task)
        self.task_updated.emit(task)
        self.tasks_changed.emit()

        def on_progress(updated_task: DownloadTask):
            try:
                if updated_task.status in (
                    DownloadStatus.PAUSED,
                    DownloadStatus.COMPLETED,
                    DownloadStatus.FAILED,
                    DownloadStatus.CANCELLED,
                ):
                    self.db.upsert_task(updated_task)
                    self.tasks_changed.emit()
                self.task_updated.emit(updated_task)
            except RuntimeError:
                pass

        worker = _DownloadWorker(
            self.engine,
            task,
            on_progress,
            lambda: self._control_states.get(task.task_id, "RUN"),
        )
        self.pool.start(worker)

    def pause_task(self, task_id: str):
        self._control_states[task_id] = "PAUSE"

    def resume_task(self, task_id: str):
        task = self.active_tasks.get(task_id)
        if task:
            self.start_download(task)

    def cancel_task(self, task_id: str):
        self._control_states[task_id] = "CANCEL"
        task = self.active_tasks.get(task_id)
        if task and task.status in (DownloadStatus.PAUSED, DownloadStatus.QUEUED, DownloadStatus.FAILED):
            task.status = DownloadStatus.CANCELLED
            task.speed_text = "Cancelled"
            self.db.upsert_task(task)
            self.task_updated.emit(task)
            self.tasks_changed.emit()

    def remove_task(self, task_id: str):
        self._control_states[task_id] = "CANCEL"
        self.active_tasks.pop(task_id, None)
        self.db.delete_task(task_id)
        self.tasks_changed.emit()

    def load_playlist(self, url: str):
        class _PlaylistWorker(QRunnable):
            def __init__(self, engine, target_url, cb):
                super().__init__()
                self.engine = engine
                self.target_url = target_url
                self.cb = cb

            def run(self):
                self.cb(self.engine.extract_playlist(self.target_url))

        worker = _PlaylistWorker(self.engine, url, lambda res: self.playlist_loaded.emit(res))
        self.pool.start(worker)