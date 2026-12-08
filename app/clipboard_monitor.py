import logging
import time
from typing import Callable, Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from core.engines.ytdlp_engine import is_supported_media_url

logger = logging.getLogger("B1noApp")


class ClipboardMonitor(QObject):
    """Watch system clipboard for supported video URLs with debounce and duplicate suppression."""

    url_detected = Signal(str)

    def __init__(
        self,
        enabled: bool = True,
        debounce_ms: int = 260,
        should_ignore: Optional[Callable[[str], bool]] = None,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._enabled = False
        self._should_ignore = should_ignore
        self._clipboard = None
        self._pending_url: str = ""
        self._last_triggered_url: str = ""
        self._last_triggered_at: float = 0.0
        self._suppress_once: bool = False

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(80, int(debounce_ms)))
        self._timer.timeout.connect(self._flush_pending)

        self.set_enabled(enabled)

    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._clipboard is None:
            app = QApplication.instance()
            if app is not None:
                self._clipboard = app.clipboard()

        if enabled == self._enabled:
            return
        self._enabled = enabled
        if self._clipboard is None:
            return
        if enabled:
            # Snapshot existing clipboard text so copying prior to enable doesn't immediately trigger
            existing = is_supported_media_url(self._clipboard.text())
            if existing:
                self._last_triggered_url = existing
                self._last_triggered_at = time.monotonic()
            self._clipboard.dataChanged.connect(self._on_data_changed)
        else:
            self._timer.stop()
            self._pending_url = ""
            try:
                self._clipboard.dataChanged.disconnect(self._on_data_changed)
            except (RuntimeError, TypeError):
                pass

    def suppress_next(self) -> None:
        """Ignore the next clipboard change originated from inside b1no Media."""
        self._suppress_once = True

    def _on_data_changed(self) -> None:
        if not self._enabled or self._clipboard is None:
            return
        if self._suppress_once:
            self._suppress_once = False
            return
        self.process_text(self._clipboard.text())

    def process_text(self, raw_text: str) -> None:
        """Validate *raw_text* and schedule a debounced signal emission when supported."""
        if not self._enabled:
            return
        matched = is_supported_media_url(raw_text)
        if not matched:
            return
        now = time.monotonic()
        # Suppress duplicate bursts of the same URL (e.g. Windows clipboard multi-emit)
        if matched == self._last_triggered_url and (now - self._last_triggered_at) < 2.5:
            return
        self._pending_url = matched
        self._timer.start()

    def _flush_pending(self) -> None:
        url = self._pending_url
        self._pending_url = ""
        if not url or not self._enabled:
            return
        now = time.monotonic()
        if url == self._last_triggered_url and (now - self._last_triggered_at) < 2.5:
            return
        if self._should_ignore is not None and self._should_ignore(url):
            self._last_triggered_url = url
            self._last_triggered_at = now
            return
        self._last_triggered_url = url
        self._last_triggered_at = now
        logger.info("ClipboardMonitor detected media URL: %s", url)
        self.url_detected.emit(url)
