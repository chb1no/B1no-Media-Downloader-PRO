from dataclasses import dataclass, field
from enum import Enum
import uuid
from datetime import datetime


class DownloadStatus(str, Enum):
    PENDING = "PENDING"
    QUEUED = "QUEUED"
    ANALYZING = "ANALYZING"
    DOWNLOADING = "DOWNLOADING"
    MERGING = "MERGING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class DownloadTask:
    url: str
    format_code: str = "BEST"
    save_dir: str = ""
    task_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    title: str = "Analyzing..."
    platform: str = "Unknown"
    duration: str = "—"
    resolution: str = "—"
    fps: str = "—"
    thumbnail_url: str = ""
    file_path: str = ""
    status: DownloadStatus = DownloadStatus.QUEUED
    progress: float = 0.0
    speed_bps: float = 0.0
    speed_text: str = "—"
    eta_text: str = "—"
    total_bytes: int = 0
    downloaded_bytes: int = 0
    error_message: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    referer: str = ""
    origin: str = ""
    user_agent: str = ""
    cookies: str = ""
    detected_by: str = ""
    page_title: str = ""
    output_filename: str = ""
    premiere_h264: bool = False
    time_range: str = ""
    video_codec: str = "auto"
    audio_codec: str = "auto"
    video_format_id: str = ""
    audio_format_id: str = ""
    actual_vcodec: str = ""
    codec_badge: str = ""
    bitrate_text: str = ""