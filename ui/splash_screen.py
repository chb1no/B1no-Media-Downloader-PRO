from PySide6.QtCore import QRect, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from ui.theme import CYAN, FONT_UI, MUTED, TEXT, load_app_icon, resolve_asset_path


class SpinnerSplashScreen(QWidget):
    """Frameless translucent startup splash with centered logo icon and rotating arc spinner."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setFixedSize(296, 256)

        self._angle: int = 90
        self._status_text: str = "b1no Media эхэлж байна..."
        self._logo_pixmap: QPixmap = self._load_center_pixmap(72)

        self._spin_timer = QTimer(self)
        self._spin_timer.setInterval(16)
        self._spin_timer.timeout.connect(self._advance_spinner)
        self._spin_timer.start()

        self._center_on_screen()

    @staticmethod
    def _load_center_pixmap(size: int) -> QPixmap:
        ico_path = resolve_asset_path("assets/app_icon.ico")
        if ico_path.exists():
            pm = QIcon(str(ico_path)).pixmap(size, size)
            if not pm.isNull():
                return pm
        png_path = resolve_asset_path("assets/app_icon.png")
        if png_path.exists():
            pm = QPixmap(str(png_path))
            if not pm.isNull():
                return pm.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return load_app_icon().pixmap(size, size)

    def _center_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.move(
                avail.center().x() - self.width() // 2,
                avail.center().y() - self.height() // 2,
            )

    def _advance_spinner(self):
        # Negative step makes Qt's counter-clockwise degree units spin clockwise
        self._angle = (self._angle - 7) % 360
        self.update()

    def set_status(self, text: str):
        self._status_text = str(text or "").strip() or "Ачаалж байна..."
        self.repaint()
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    def finish(self, main_window=None):
        if self._spin_timer.isActive():
            self._spin_timer.stop()
        if main_window is not None and main_window.isVisible():
            main_window.raise_()
        self.close()

    def closeEvent(self, event):
        if self._spin_timer.isActive():
            self._spin_timer.stop()
        super().closeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        # Floating frosted dark glass surface
        bg_rect = QRectF(8.0, 8.0, self.width() - 16.0, self.height() - 16.0)
        painter.setPen(QPen(QColor(76, 194, 255, 65), 1.2))
        painter.setBrush(QColor(21, 24, 30, 232))
        painter.drawRoundedRect(bg_rect, 22.0, 22.0)

        cx = self.width() / 2.0
        cy = 96.0
        radius = 54.0
        ring_rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)

        # Track ring
        track_pen = QPen(QColor(76, 194, 255, 42), 4.5, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(track_pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(ring_rect)

        # Rotating accent arc
        arc_pen = QPen(QColor(CYAN), 4.5, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(arc_pen)
        painter.drawArc(ring_rect, self._angle * 16, 105 * 16)

        # Subtle secondary opposite arc
        sub_pen = QPen(QColor(76, 194, 255, 115), 2.5, Qt.SolidLine, Qt.RoundCap)
        painter.setPen(sub_pen)
        painter.drawArc(ring_rect, ((self._angle + 180) % 360) * 16, 42 * 16)

        # Centered app icon
        if not self._logo_pixmap.isNull():
            pm_w = self._logo_pixmap.width()
            pm_h = self._logo_pixmap.height()
            painter.drawPixmap(int(round(cx - pm_w / 2.0)), int(round(cy - pm_h / 2.0)), self._logo_pixmap)

        # Title + live loading status below ring
        painter.setPen(QColor(TEXT))
        painter.setFont(QFont(FONT_UI, 12, QFont.DemiBold))
        painter.drawText(
            QRect(20, 168, self.width() - 40, 24),
            Qt.AlignHCenter | Qt.AlignVCenter,
            "b1no Media",
        )

        painter.setPen(QColor(MUTED))
        painter.setFont(QFont(FONT_UI, 9))
        painter.drawText(
            QRect(20, 196, self.width() - 40, 36),
            Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
            self._status_text,
        )
