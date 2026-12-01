from abc import ABC, abstractmethod
from typing import Callable
from core.models import DownloadTask


class BaseDownloadEngine(ABC):
    """Бүх таталтын хөдөлгүүрийн үндсэн интерфейс"""

    @abstractmethod
    def analyze(self, url: str) -> dict:
        pass

    @abstractmethod
    def download(
        self,
        task: DownloadTask,
        progress_cb: Callable[[DownloadTask], None],
        is_cancelled: Callable[[], bool],
    ) -> DownloadTask:
        pass