import re
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from core.models import DownloadTask
from core.paths import get_database_path


class DatabaseManager:
    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            db_path = str(get_database_path())
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._lock, self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    title TEXT,
                    platform TEXT,
                    format_code TEXT,
                    save_dir TEXT,
                    file_path TEXT,
                    duration TEXT,
                    resolution TEXT,
                    status TEXT,
                    progress REAL DEFAULT 0,
                    total_bytes INTEGER DEFAULT 0,
                    downloaded_bytes INTEGER DEFAULT 0,
                    error_message TEXT,
                    created_at TEXT,
                    time_range TEXT DEFAULT ''
                )
            """)
            try:
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
                if "time_range" not in cols:
                    conn.execute("ALTER TABLE tasks ADD COLUMN time_range TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass
            conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS saved_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT,
                    url TEXT NOT NULL,
                    note TEXT,
                    format_code TEXT DEFAULT 'BEST',
                    created_at TEXT DEFAULT (datetime('now', 'localtime'))
                )
            """)
            conn.commit()

    def upsert_tasks_batch(self, tasks: list[DownloadTask]):
        """Persist multiple DownloadTask rows in a single SQLite transaction."""
        if not tasks:
            return
        rows = [
            (
                t.task_id, t.url, t.title, t.platform, t.format_code,
                t.save_dir, t.file_path, t.duration, t.resolution,
                t.status.value, t.progress, t.total_bytes, t.downloaded_bytes,
                t.error_message, t.created_at, getattr(t, "time_range", "") or ""
            )
            for t in tasks
        ]
        with self._lock, self._connect() as conn:
            conn.executemany("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, rows)
            conn.commit()

    # --- TASKS ---
    def upsert_task(self, task: DownloadTask):
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, (
                task.task_id, task.url, task.title, task.platform, task.format_code,
                task.save_dir, task.file_path, task.duration, task.resolution,
                task.status.value, task.progress, task.total_bytes, task.downloaded_bytes,
                task.error_message, task.created_at, getattr(task, "time_range", "") or ""
            ))
            conn.commit()

    def upsert_tasks_batch(self, tasks: list[DownloadTask]):
        """Persist multiple DownloadTask rows in a single SQLite transaction."""
        if not tasks:
            return
        rows = [
            (
                t.task_id, t.url, t.title, t.platform, t.format_code,
                t.save_dir, t.file_path, t.duration, t.resolution,
                t.status.value, t.progress, t.total_bytes, t.downloaded_bytes,
                t.error_message, t.created_at, getattr(t, "time_range", "") or ""
            )
            for t in tasks
        ]
        with self._lock, self._connect() as conn:
            conn.executemany("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, rows)
            conn.commit()

    def get_tasks_by_status(self, statuses: Optional[list[str]] = None) -> list[dict]:
        with self._lock, self._connect() as conn:
            if not statuses:
                cur = conn.execute("SELECT * FROM tasks ORDER BY rowid DESC")
            else:
                placeholders = ",".join("?" for _ in statuses)
                cur = conn.execute(
                    f"SELECT * FROM tasks WHERE status IN ({placeholders}) ORDER BY rowid DESC",
                    statuses,
                )
            return [dict(r) for r in cur.fetchall()]

    def get_recent_tasks(self, limit: int = 5) -> list[dict]:
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT * FROM tasks ORDER BY rowid DESC LIMIT ?", (limit,))
            return [dict(r) for r in cur.fetchall()]

    def delete_task(self, task_id: str):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
            conn.commit()

    def clear_all_tasks(self) -> int:
        """Delete every task record (including PAUSED, QUEUED, COMPLETED, FAILED, CANCELLED) from SQLite."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks")
            conn.commit()
            return cur.rowcount or 0

    def close_stale_session_tasks(self) -> int:
        """Mark leftover unfinished tasks from previous closed sessions as CANCELLED so ACTIVE starts clean."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("""
                UPDATE tasks
                SET status = 'CANCELLED',
                    error_message = CASE
                        WHEN error_message IS NULL OR TRIM(error_message) = '' THEN 'Өмнөх сесс хаагдсан'
                        ELSE error_message
                    END
                WHERE status IN ('DOWNLOADING', 'MERGING', 'QUEUED', 'PAUSED', 'PENDING')
            """)
            conn.commit()
            return cur.rowcount or 0

    def cleanup_stale_and_duplicate_tasks(self) -> int:
        """Sanitize intermediate stream suffixes (.f401/.part) and collapse duplicate incomplete rows."""
        incomplete = {"QUEUED", "PAUSED", "DOWNLOADING", "MERGING", "PENDING"}
        removed_count = 0
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY rowid DESC").fetchall()
            seen_incomplete: set[tuple[str, str]] = set()
            seen_completed: set[tuple[str, str]] = {
                (str(r["url"] or "").strip(), str(r["format_code"] or "BEST").strip())
                for r in rows
                if str(r["status"] or "").strip() == "COMPLETED"
            }
            to_delete: list[str] = []
            to_fix: list[tuple[str, str, str]] = []

            for r in rows:
                tid = r["task_id"]
                url = str(r["url"] or "").strip()
                fmt = str(r["format_code"] or "BEST").strip()
                st = str(r["status"] or "QUEUED").strip()
                title = str(r["title"] or "")
                fp = str(r["file_path"] or "")
                prog = float(r["progress"] or 0.0)
                key = (url, fmt)

                # Clean intermediate .f401 / .part tags if stuck in title or file_path
                clean_title = re.sub(r"\.f\d+$", "", re.sub(r"\.(?:part|ytdl)$", "", title, flags=re.I), flags=re.I).strip()
                clean_fp = fp
                low_fp = fp.lower()
                if "_b1no_tmp" in low_fp or low_fp.endswith((".part", ".ytdl")) or re.search(r"\.f\d+$", Path(low_fp).stem):
                    if st != "COMPLETED":
                        clean_fp = ""

                if st in incomplete:
                    if key in seen_incomplete or (key in seen_completed and prog <= 0.0 and not clean_fp):
                        to_delete.append(tid)
                        removed_count += 1
                        continue
                    seen_incomplete.add(key)

                if clean_title != title or clean_fp != fp:
                    to_fix.append((clean_title or title, clean_fp, tid))

            if to_delete:
                conn.executemany("DELETE FROM tasks WHERE task_id = ?", [(tid,) for tid in to_delete])
            if to_fix:
                conn.executemany("UPDATE tasks SET title = ?, file_path = ? WHERE task_id = ?", to_fix)
            if to_delete or to_fix:
                conn.commit()
        return removed_count

    def upsert_tasks_batch(self, tasks: list[DownloadTask]):
        """Persist multiple DownloadTask rows in a single SQLite transaction."""
        if not tasks:
            return
        rows = [
            (
                t.task_id, t.url, t.title, t.platform, t.format_code,
                t.save_dir, t.file_path, t.duration, t.resolution,
                t.status.value, t.progress, t.total_bytes, t.downloaded_bytes,
                t.error_message, t.created_at, getattr(t, "time_range", "") or ""
            )
            for t in tasks
        ]
        with self._lock, self._connect() as conn:
            conn.executemany("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, rows)
            conn.commit()

    # --- SETTINGS ---
    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
            row = cur.fetchone()
            return row["value"] if row and row["value"] is not None else default

    def set_setting(self, key: str, value: str):
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """, (key, str(value)))
            conn.commit()

    def upsert_tasks_batch(self, tasks: list[DownloadTask]):
        """Persist multiple DownloadTask rows in a single SQLite transaction."""
        if not tasks:
            return
        rows = [
            (
                t.task_id, t.url, t.title, t.platform, t.format_code,
                t.save_dir, t.file_path, t.duration, t.resolution,
                t.status.value, t.progress, t.total_bytes, t.downloaded_bytes,
                t.error_message, t.created_at, getattr(t, "time_range", "") or ""
            )
            for t in tasks
        ]
        with self._lock, self._connect() as conn:
            conn.executemany("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, rows)
            conn.commit()

    def get_all_settings(self) -> dict:
        defaults = {
            "save_dir": str(Path.home() / "Downloads"),
            "max_concurrent": "1",
            "speed_limit_kbps": "0",
            "default_format": "BEST",
            "cookie_browser": "Auto (No Cookie)",
            "clipboard_monitor": "1",
        }
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT key, value FROM settings")
            for r in cur.fetchall():
                defaults[r["key"]] = r["value"]
        return defaults

    # --- SAVED LINKS ---
    def add_saved_link(self, title: str, url: str, note: str = "", format_code: str = "BEST"):
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO saved_links (title, url, note, format_code) VALUES (?, ?, ?, ?)",
                (title.strip() or url.strip(), url.strip(), note.strip(), format_code),
            )
            conn.commit()

    def upsert_tasks_batch(self, tasks: list[DownloadTask]):
        """Persist multiple DownloadTask rows in a single SQLite transaction."""
        if not tasks:
            return
        rows = [
            (
                t.task_id, t.url, t.title, t.platform, t.format_code,
                t.save_dir, t.file_path, t.duration, t.resolution,
                t.status.value, t.progress, t.total_bytes, t.downloaded_bytes,
                t.error_message, t.created_at, getattr(t, "time_range", "") or ""
            )
            for t in tasks
        ]
        with self._lock, self._connect() as conn:
            conn.executemany("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, rows)
            conn.commit()

    def get_saved_links(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT * FROM saved_links ORDER BY id DESC")
            return [dict(r) for r in cur.fetchall()]

    def delete_saved_link(self, link_id: int):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM saved_links WHERE id = ?", (link_id,))
            conn.commit()

    def upsert_tasks_batch(self, tasks: list[DownloadTask]):
        """Persist multiple DownloadTask rows in a single SQLite transaction."""
        if not tasks:
            return
        rows = [
            (
                t.task_id, t.url, t.title, t.platform, t.format_code,
                t.save_dir, t.file_path, t.duration, t.resolution,
                t.status.value, t.progress, t.total_bytes, t.downloaded_bytes,
                t.error_message, t.created_at, getattr(t, "time_range", "") or ""
            )
            for t in tasks
        ]
        with self._lock, self._connect() as conn:
            conn.executemany("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at, time_range
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    save_dir=excluded.save_dir,
                    file_path=excluded.file_path,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    error_message=excluded.error_message,
                    time_range=excluded.time_range
            """, rows)
            conn.commit()
