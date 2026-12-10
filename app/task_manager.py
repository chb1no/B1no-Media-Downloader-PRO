from collections import deque
import copy
import logging
import urllib.request
from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool
from core.models import DownloadTask, DownloadStatus
from core.engines.ytdlp_engine import YtDlpEngine, _clean_ansi
from core.paths import cleanup_task_temp_dir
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
            result = {"ok": False, "error": _clean_ansi(str(exc)) or "URL шинжлэх үед алдаа гарлаа."}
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
    def __init__(self, engine: YtDlpEngine, task: DownloadTask, on_update, get_ctrl, on_done):
        super().__init__()
        self.engine = engine
        self.task = task
        self.on_update = on_update
        self.get_ctrl = get_ctrl
        self.on_done = on_done

    def run(self):
        try:
            self.engine.download(self.task, self.on_update, self.get_ctrl)
        except Exception as exc:
            err_msg = _clean_ansi(str(exc)) or "Таталтын үед алдаа гарлаа."
            logger.exception("Download worker crashed [%s]: %s", self.task.task_id, err_msg)
            self.task.status = DownloadStatus.FAILED
            self.task.error_message = err_msg
            self.task.speed_text = "Failed"
            self.task.eta_text = "—"
            self.on_update(self.task)
        finally:
            self.on_done(self.task.task_id)


class TaskManager(QObject):
    analyze_finished = Signal(dict)
    playlist_probe_finished = Signal(str, dict)
    task_updated = Signal(object)
    playlist_loaded = Signal(dict)
    tasks_changed = Signal()
    task_removed = Signal(str)
    tasks_cleared = Signal()

    _worker_progress = Signal(object)
    _worker_done = Signal(str)

    def __init__(self, db: DatabaseManager, max_concurrent: int = 1):
        super().__init__()
        self.db = db
        self.pool = QThreadPool.globalInstance()
        self.engine = YtDlpEngine(browser_for_cookies=None)
        self._control_states: dict[str, str] = {}
        self.active_tasks: dict[str, DownloadTask] = {}

        self._max_concurrent = max(1, min(2, int(max_concurrent)))
        self._pending_queue: deque[str] = deque()
        self._running_ids: set[str] = set()
        self._cleared_ids: set[str] = set()

        self._worker_progress.connect(self._on_worker_progress_ui)
        self._worker_done.connect(self._on_worker_done_ui)

        self.apply_settings()
        cleaned = self.db.cleanup_stale_and_duplicate_tasks()
        if cleaned:
            logger.info("Cleaned %d stale/duplicate task rows on startup", cleaned)
        self._restore_incomplete_tasks()

    def apply_settings(self):
        cfg = self.db.get_all_settings()
        try:
            conc = max(1, min(2, int(cfg.get("max_concurrent", 1))))
        except (TypeError, ValueError):
            conc = 1
        self._max_concurrent = conc
        self.pool.setMaxThreadCount(max(4, conc + 3))

        browser_map = {"Chrome": "chrome", "Edge": "edge", "Firefox": "firefox"}
        self.engine.browser_for_cookies = browser_map.get(cfg.get("cookie_browser", ""))

        try:
            limit_kb = int(cfg.get("speed_limit_kbps", 0))
        except (TypeError, ValueError):
            limit_kb = 0
        self.engine.rate_limit_bytes = limit_kb * 1024 if limit_kb > 0 else None

    def set_max_concurrent(self, conc: int):
        self._max_concurrent = max(1, min(2, int(conc)))
        self._pump_queue()

    def _restore_incomplete_tasks(self):
        # Interrupted/queued/paused items from previous closed sessions must NOT bloat "Татаж байгаа"
        closed = self.db.close_stale_session_tasks()
        if closed:
            logger.info("Closed %d leftover tasks from previous session as CANCELLED", closed)

    def set_browser_cookies(self, browser_name: str | None):
        self.engine.browser_for_cookies = browser_name

    def analyze_url(self, url: str):
        worker = _AnalyzeWorker(
            self.engine,
            url,
            lambda res: self.analyze_finished.emit(res),
        )
        self.pool.start(worker)

    def probe_playlist_video(self, url: str, target_key: str):
        """Probe video formats/codecs/fps/bitrate in background without colliding with DownloadPage."""
        class _PlaylistProbeWorker(QRunnable):
            def __init__(self, engine: YtDlpEngine, target_url: str, key: str, cb):
                super().__init__()
                self.engine = engine
                self.target_url = target_url
                self.key = key
                self.cb = cb

            def run(self):
                try:
                    res = self.engine.analyze(self.target_url)
                except Exception as exc:
                    res = {"ok": False, "error": _clean_ansi(str(exc)) or "Формат шалгахад алдаа гарлаа."}
                try:
                    self.cb(self.key, res)
                except RuntimeError:
                    pass

        worker = _PlaylistProbeWorker(
            self.engine,
            url,
            target_key,
            lambda k, r: self.playlist_probe_finished.emit(k, r),
        )
        self.pool.start(worker)

    def start_download(self, task: DownloadTask):
        self.enqueue_batch([task])

    def enqueue_batch(self, tasks: list[DownloadTask]) -> list[DownloadTask]:
        if not tasks:
            return []
        # Deduplicate against already queued/active tasks with same (url, format_code, time_range)
        existing_incomplete: dict[tuple[str, str, str], DownloadTask] = {}
        for t in self.active_tasks.values():
            if t.status in (
                DownloadStatus.QUEUED,
                DownloadStatus.DOWNLOADING,
                DownloadStatus.MERGING,
                DownloadStatus.PAUSED,
                DownloadStatus.PENDING,
            ):
                k = (t.url.strip(), t.format_code.strip(), (getattr(t, "time_range", "") or "").strip())
                existing_incomplete[k] = t

        canonical_tasks: list[DownloadTask] = []
        queued_now: list[DownloadTask] = []
        for incoming in tasks:
            key = (
                incoming.url.strip(),
                incoming.format_code.strip(),
                (getattr(incoming, "time_range", "") or "").strip(),
            )
            existing = existing_incomplete.get(key)
            if existing is not None:
                if existing.status in (DownloadStatus.QUEUED, DownloadStatus.DOWNLOADING, DownloadStatus.MERGING):
                    canonical_tasks.append(existing)
                    continue
                # Reuse PAUSED task_id so DB/history stays 1 clean row per video
                existing.save_dir = incoming.save_dir or existing.save_dir
                existing.title = incoming.title or existing.title
                existing.video_codec = incoming.video_codec
                existing.premiere_h264 = incoming.premiere_h264
                target_task = existing
            else:
                target_task = incoming
                existing_incomplete[key] = target_task

            self._control_states[target_task.task_id] = "RUN"
            target_task.status = DownloadStatus.QUEUED
            target_task.error_message = ""
            target_task.speed_text = "Дараалалд"
            target_task.eta_text = "—"
            self.active_tasks[target_task.task_id] = target_task
            if target_task.task_id not in self._running_ids and target_task.task_id not in self._pending_queue:
                self._pending_queue.append(target_task.task_id)
            queued_now.append(target_task)
            canonical_tasks.append(target_task)

        if queued_now:
            self.db.upsert_tasks_batch(queued_now)
            for t in queued_now:
                self.task_updated.emit(copy.copy(t))
            self.tasks_changed.emit()
            self._pump_queue()
        return canonical_tasks

    def _pump_queue(self):
        while len(self._running_ids) < self._max_concurrent and self._pending_queue:
            next_id = self._pending_queue.popleft()
            task = self.active_tasks.get(next_id)
            if task is None:
                continue
            if self._control_states.get(next_id, "RUN") == "CANCEL":
                task.status = DownloadStatus.CANCELLED
                task.speed_text = "Cancelled"
                self.db.upsert_task(task)
                self.task_updated.emit(task)
                self.tasks_changed.emit()
                continue
            if self._control_states.get(next_id, "RUN") == "PAUSE":
                task.status = DownloadStatus.PAUSED
                task.speed_text = "Paused"
                self.db.upsert_task(task)
                self.task_updated.emit(task)
                self.tasks_changed.emit()
                continue

            self._running_ids.add(next_id)
            task.status = DownloadStatus.DOWNLOADING
            task.speed_text = "Эхэлж байна..."
            self.task_updated.emit(task)

            def _emit_progress(updated_task: DownloadTask):
                try:
                    self._worker_progress.emit(copy.copy(updated_task))
                except RuntimeError:
                    pass

            def _emit_done(done_id: str):
                try:
                    self._worker_done.emit(done_id)
                except RuntimeError:
                    pass

            worker = _DownloadWorker(
                self.engine,
                task,
                _emit_progress,
                lambda tid=next_id: self._control_states.get(tid, "RUN"),
                _emit_done,
            )
            self.pool.start(worker)

    def _on_worker_progress_ui(self, updated_task: DownloadTask):
        if updated_task.task_id in self._cleared_ids:
            return
        self.task_updated.emit(updated_task)

    def _on_worker_done_ui(self, task_id: str):
        self._running_ids.discard(task_id)
        if task_id in self._cleared_ids:
            self._cleared_ids.discard(task_id)
            self._pump_queue()
            return
        task = self.active_tasks.get(task_id)
        if task is not None:
            if task.status == DownloadStatus.COMPLETED:
                task.progress = 100.0
                task.speed_text = "Completed"
                task.eta_text = "00:00"
                task.error_message = ""
            if task.status in (
                DownloadStatus.COMPLETED,
                DownloadStatus.FAILED,
                DownloadStatus.CANCELLED,
                DownloadStatus.PAUSED,
            ):
                self.db.upsert_task(task)
            self.task_updated.emit(copy.copy(task))
        self._pump_queue()

    def pause_task(self, task_id: str):
        self._control_states[task_id] = "PAUSE"
        task = self.active_tasks.get(task_id)
        if task and task.status == DownloadStatus.QUEUED and task_id not in self._running_ids:
            try:
                self._pending_queue.remove(task_id)
            except ValueError:
                pass
            task.status = DownloadStatus.PAUSED
            task.speed_text = "Paused"
            self.db.upsert_task(task)
            self.task_updated.emit(task)
            self.tasks_changed.emit()

    def resume_task(self, task_id: str, fallback_task: DownloadTask | None = None):
        task = self.active_tasks.get(task_id) or fallback_task
        if task is not None:
            self._cleared_ids.discard(task_id)
            self.start_download(task)

    def clear_all_tasks(self):
        """Completely wipe all queued, paused, active, and history task records from memory and SQLite."""
        self._pending_queue.clear()
        for tid in list(self._running_ids):
            self._control_states[tid] = "CANCEL"
            self._cleared_ids.add(tid)
        for tid, task in list(self.active_tasks.items()):
            self._control_states[tid] = "CANCEL"
            if tid not in self._running_ids:
                cleanup_task_temp_dir(task.save_dir, task.task_id)
        self.active_tasks.clear()
        self.db.clear_all_tasks()
        self.tasks_cleared.emit()
        self.tasks_changed.emit()

    def cancel_task(self, task_id: str):
        self._control_states[task_id] = "CANCEL"
        task = self.active_tasks.get(task_id)
        if task and task_id not in self._running_ids:
            try:
                self._pending_queue.remove(task_id)
            except ValueError:
                pass
            if task.status in (DownloadStatus.PAUSED, DownloadStatus.QUEUED, DownloadStatus.FAILED, DownloadStatus.PENDING):
                cleanup_task_temp_dir(task.save_dir, task.task_id)
                task.status = DownloadStatus.CANCELLED
                task.speed_text = "Cancelled"
                self.db.upsert_task(task)
                self.task_updated.emit(task)
                self.tasks_changed.emit()

    def cancel_batch(self, task_ids: list[str]):
        """Cancel multiple queued/running tasks in a single batch without UI stutter."""
        if not task_ids:
            return
        id_set = set(task_ids)
        if self._pending_queue:
            self._pending_queue = deque(tid for tid in self._pending_queue if tid not in id_set)

        cancelled_now: list[DownloadTask] = []
        for tid in task_ids:
            self._control_states[tid] = "CANCEL"
            task = self.active_tasks.get(tid)
            if not task or tid in self._running_ids:
                continue
            if task.status in (DownloadStatus.QUEUED, DownloadStatus.PAUSED, DownloadStatus.PENDING):
                cleanup_task_temp_dir(task.save_dir, task.task_id)
                task.status = DownloadStatus.CANCELLED
                task.speed_text = "Cancelled"
                cancelled_now.append(task)

        if cancelled_now:
            self.db.upsert_tasks_batch(cancelled_now)
            for t in cancelled_now:
                self.task_updated.emit(t)
            self.tasks_changed.emit()

    def remove_task(self, task_id: str):
        self._control_states[task_id] = "CANCEL"
        try:
            self._pending_queue.remove(task_id)
        except ValueError:
            pass
        task = self.active_tasks.pop(task_id, None)
        if task is not None:
            cleanup_task_temp_dir(task.save_dir, task.task_id)
        self.db.delete_task(task_id)
        self.task_removed.emit(task_id)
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
