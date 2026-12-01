import sqlite3
from pathlib import Path
from typing import List, Optional
from core.models import DownloadTask, DownloadStatus

DB_PATH = Path.home() / "b1no_media_downloader_pro.db"


class DatabaseManager:
    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self.init_db()

    def _connect(self):
        con = sqlite3.connect(self.path, check_same_thread=False)
        con.row_factory = sqlite3.Row
        return con

    def init_db(self):
        with self._connect() as con:
            cur = con.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS download_tasks (
                    task_id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    title TEXT,
                    platform TEXT,
                    format_code TEXT,
                    save_dir TEXT,
                    file_path TEXT,
                    status TEXT,
                    progress REAL DEFAULT 0,
                    total_bytes INTEGER DEFAULT 0,
                    downloaded_bytes INTEGER DEFAULT 0,
                    duration TEXT,
                    resolution TEXT,
                    error_message TEXT,
                    created_at TEXT,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS saved_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT UNIQUE,
                    title TEXT,
                    platform TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            con.commit()

    def upsert_task(self, task: DownloadTask):
        with self._connect() as con:
            con.execute("""
                INSERT INTO download_tasks (
                    task_id, url, title, platform, format_code, save_dir,
                    file_path, status, progress, total_bytes, downloaded_bytes,
                    duration, resolution, error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    platform=excluded.platform,
                    format_code=excluded.format_code,
                    file_path=excluded.file_path,
                    status=excluded.status,
                    progress=excluded.progress,
                    total_bytes=excluded.total_bytes,
                    downloaded_bytes=excluded.downloaded_bytes,
                    duration=excluded.duration,
                    resolution=excluded.resolution,
                    error_message=excluded.error_message,
                    updated_at=CURRENT_TIMESTAMP
            """, (
                task.task_id, task.url, task.title, task.platform, task.format_code,
                task.save_dir, task.file_path, task.status.value, task.progress,
                task.total_bytes, task.downloaded_bytes, task.duration,
                task.resolution, task.error_message, task.created_at
            ))
            con.commit()

    def get_recent_tasks(self, limit: int = 10) -> List[dict]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM download_tasks ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def get_tasks_by_status(self, statuses: Optional[List[str]] = None) -> List[dict]:
        with self._connect() as con:
            if not statuses:
                rows = con.execute("SELECT * FROM download_tasks ORDER BY updated_at DESC").fetchall()
            else:
                placeholders = ",".join("?" for _ in statuses)
                rows = con.execute(
                    f"SELECT * FROM download_tasks WHERE status IN ({placeholders}) ORDER BY updated_at DESC",
                    statuses
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_task(self, task_id: str):
        with self._connect() as con:
            con.execute("DELETE FROM download_tasks WHERE task_id = ?", (task_id,))
            con.commit()
import sqlite3
import threading
from pathlib import Path
from typing import Optional
from core.models import DownloadTask


class DatabaseManager:
    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            base_dir = Path(__file__).resolve().parents[1]
            data_dir = base_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = str(data_dir / "b1no_pro.db")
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
                    created_at TEXT
                )
            """)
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

    # --- TASKS ---
    def upsert_task(self, task: DownloadTask):
        with self._lock, self._connect() as conn:
            conn.execute("""
                INSERT INTO tasks (
                    task_id, url, title, platform, format_code, save_dir, file_path,
                    duration, resolution, status, progress, total_bytes, downloaded_bytes,
                    error_message, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    error_message=excluded.error_message
            """, (
                task.task_id, task.url, task.title, task.platform, task.format_code,
                task.save_dir, task.file_path, task.duration, task.resolution,
                task.status.value, task.progress, task.total_bytes, task.downloaded_bytes,
                task.error_message, task.created_at
            ))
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

    def get_all_settings(self) -> dict:
        defaults = {
            "save_dir": str(Path.home() / "Downloads"),
            "max_concurrent": "3",
            "speed_limit_kbps": "0",
            "default_format": "BEST",
            "cookie_browser": "Auto (No Cookie)",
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

    def get_saved_links(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            cur = conn.execute("SELECT * FROM saved_links ORDER BY id DESC")
            return [dict(r) for r in cur.fetchall()]

    def delete_saved_link(self, link_id: int):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM saved_links WHERE id = ?", (link_id,))
            conn.commit()            