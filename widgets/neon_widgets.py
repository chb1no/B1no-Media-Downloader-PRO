import math
from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QFont, QPainterPath, QBrush
from PySide6.QtWidgets import QPushButton, QWidget
from qfluentwidgets import CardWidget, PrimaryPushButton, SmoothScrollArea, isDarkTheme
from ui.theme import (
    BG_ALT,
    BG_DARK,
    BLUE,
    CYAN,
    FONT_UI,
    GREEN,
    MUTED,
    TEXT,
)


class NeonBackground(QWidget):
    """Legacy canvas background retained for compatibility."""

    def paintEvent(self, event):
        p = QPainter(self)
        g = QLinearGradient(0, 0, 0, self.height())
        g.setColorAt(0.0, QColor(BG_DARK))
        g.setColorAt(1.0, QColor(BG_ALT))
        p.fillRect(self.rect(), g)


class NeonCard(CardWidget):
    """Fluent 2 surface card preserving NeonCard(radius, glow) constructor compatibility."""

    def __init__(self, radius=12, glow=False, parent=None):
        self.radius = min(int(radius), 14)
        self.glow = glow
        super().__init__(parent)
        self.setBorderRadius(self.radius)
        self.setClickEnabled(False)

    def _normalBackgroundColor(self):
        if isDarkTheme():
            return QColor(255, 255, 255, 15 if self.glow else 11)
        return QColor(255, 255, 255, 190 if self.glow else 170)

    def _hoverBackgroundColor(self):
        if self.isClickEnabled():
            return QColor(255, 255, 255, 22 if isDarkTheme() else 210)
        return self._normalBackgroundColor()

    def _pressedBackgroundColor(self):
        if self.isClickEnabled():
            return QColor(255, 255, 255, 9 if isDarkTheme() else 140)
        return self._normalBackgroundColor()


class NeonButton(PrimaryPushButton):
    """Fluent 2 primary action button preserving NeonButton(text, h) compatibility."""

    def __init__(self, text="", h=44, icon=None, parent=None):
        if icon is not None:
            super().__init__(icon, text, parent)
        else:
            super().__init__(text, parent)
        self.setFixedHeight(h)
        self.setCursor(Qt.PointingHandCursor)


class TitleButton(QPushButton):
    """Legacy titlebar button retained for compatibility."""

    def __init__(self, text, is_close=False):
        super().__init__(text)
        self.setFixedSize(36, 30)
        self.setCursor(Qt.PointingHandCursor)
        hover = "#C42B1C" if is_close else "rgba(255, 255, 255, 18)"
        self.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {MUTED};
                border: none;
                border-radius: 6px;
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: {hover};
                color: #FFFFFF;
            }}
        """)


class SidebarButton(QPushButton):
    """Legacy sidebar button retained for compatibility."""

    def __init__(self, icon_txt, label_txt):
        super().__init__(f"  {icon_txt}    {label_txt}")
        self.setCheckable(True)
        self.setFixedHeight(40)
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {MUTED};
                border: none;
                border-radius: 6px;
                text-align: left;
                padding-left: 12px;
                font-family: '{FONT_UI}';
                font-size: 13px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: rgba(255, 255, 255, 14);
                color: {TEXT};
            }}
            QPushButton:checked {{
                background: rgba(255, 255, 255, 20);
                color: #FFFFFF;
            }}
        """)


class ProgressRing(QWidget):
    """Fluent 2 semi-circular progress gauge (0% - 100%)."""

    def __init__(self, value=0):
        super().__init__()
        self.value = value
        self.setFixedSize(196, 124)

    def setValue(self, v):
        self.value = max(0, min(100, int(v)))
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        cx = self.width() / 2.0
        cy = self.height() - 26.0
        radius = 74.0
        rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)

        # Subtle Fluent 2 track arc
        track_col = QColor(255, 255, 255, 24) if isDarkTheme() else QColor(0, 0, 0, 20)
        p.setPen(QPen(track_col, 12, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 180 * 16, -180 * 16)

        # Active Fluent gradient arc
        grad = QLinearGradient(cx - radius, cy, cx + radius, cy)
        grad.setColorAt(0.0, QColor(BLUE))
        grad.setColorAt(0.55, QColor(CYAN))
        grad.setColorAt(1.0, QColor(GREEN))

        if self.value > 0:
            span = -int((self.value / 100.0) * 180 * 16)
            p.setPen(QPen(QBrush(grad), 12, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(rect, 180 * 16, span)

        # Tick marks
        tick_col = QColor(255, 255, 255, 65) if isDarkTheme() else QColor(0, 0, 0, 60)
        for step in range(11):
            ang = math.radians(180 - step * 18)
            tx = cx + (radius - 16) * math.cos(ang)
            ty = cy - (radius - 16) * math.sin(ang)
            p.setPen(Qt.NoPen)
            p.setBrush(tick_col)
            p.drawEllipse(QPointF(tx, ty), 1.6, 1.6)

        # Indicator needle
        needle_ang = math.radians(180 - (self.value / 100.0) * 180)
        nx = cx + (radius - 19) * math.cos(needle_ang)
        ny = cy - (radius - 19) * math.sin(needle_ang)
        p.setPen(QPen(QColor(CYAN), 2.8, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx, cy), QPointF(nx, ny))

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TEXT))
        p.drawEllipse(QPointF(cx, cy), 4.5, 4.5)

        # Labels
        p.setPen(QColor(MUTED))
        p.setFont(QFont(FONT_UI, 8, QFont.DemiBold))
        p.drawText(QRectF(cx - radius - 26, cy - 12, 24, 16), Qt.AlignRight, "0%")
        p.drawText(QRectF(cx + radius + 4, cy - 12, 34, 16), Qt.AlignLeft, "100%")

        p.setPen(QColor(TEXT))
        p.setFont(QFont(FONT_UI, 12, QFont.Bold))
        p.drawText(QRectF(cx - 40, cy + 4, 80, 20), Qt.AlignCenter, f"{self.value}%")


class GraphWidget(QWidget):
    """Fluent 2 smooth wave speed area graph."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(78)
        self.values = [0.0] * 24

    def reset(self):
        self.values = [0.0] * 24
        self.update()

    def push_speed(self, mbps: float):
        self.values = self.values[1:] + [max(0.0, float(mbps))]
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        pad_top = 10.0
        pad_bot = 8.0
        usable_h = h - pad_top - pad_bot

        # Subtle vertical grid lines
        p.setPen(QPen(QColor(255, 255, 255, 14), 1))
        cols = 12
        for c in range(1, cols):
            gx = (w / cols) * c
            p.drawLine(QPointF(gx, 4), QPointF(gx, h - 4))

        max_val = max(max(self.values), 5.0)
        n = len(self.values)
        step_x = w / (n - 1)

        pts = []
        for i, v in enumerate(self.values):
            x = i * step_x
            ratio = min(1.0, v / max_val)
            y = (h - pad_bot) - (ratio * usable_h)
            pts.append(QPointF(x, y))

        if len(pts) < 2:
            return

        curve = QPainterPath()
        curve.moveTo(pts[0])
        for i in range(len(pts) - 1):
            mid_x = (pts[i].x() + pts[i + 1].x()) / 2.0
            c1 = QPointF(mid_x, pts[i].y())
            c2 = QPointF(mid_x, pts[i + 1].y())
            curve.cubicTo(c1, c2, pts[i + 1])

        area = QPainterPath(curve)
        area.lineTo(pts[-1].x(), h - pad_bot)
        area.lineTo(pts[0].x(), h - pad_bot)
        area.closeSubpath()

        fill_grad = QLinearGradient(0, pad_top, 0, h)
        fill_grad.setColorAt(0.0, QColor(76, 194, 255, 76))
        fill_grad.setColorAt(1.0, QColor(0, 120, 212, 4))
        p.fillPath(area, fill_grad)

        p.setPen(QPen(QColor(CYAN), 2.2, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(curve)

        last = pts[-1]
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TEXT))
        p.drawEllipse(last, 3.0, 3.0)


class FastScrollArea(SmoothScrollArea):
    """SmoothScrollArea with physical-pixel scroll alignment and fast bit-blit scrolling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewportMargins(0, 0, 12, 0)
        delegate = getattr(self, "delegate", None)
        bar = getattr(delegate, "vScrollBar", None) if delegate is not None else None
        if bar is not None:
            try:
                bar.valueChanged.disconnect(self.verticalScrollBar().setValue)
                bar.valueChanged.connect(self._on_scroll_value_changed)
            except (RuntimeError, TypeError):
                pass

    def scrollContentsBy(self, dx: int, dy: int):
        widget = self.widget()
        can_opaque = bool(
            widget is not None
            and widget.autoFillBackground()
            and widget.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        )
        if can_opaque:
            widget.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        try:
            super().scrollContentsBy(dx, dy)
        finally:
            if can_opaque and widget is not None:
                widget.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        if widget is not None and dy > 0:
            widget.update(0, dy - widget.y(), widget.width(), 1)

    def _on_scroll_value_changed(self, value: int):
        bar = self.verticalScrollBar()
        if value < bar.maximum():
            ratio = self.devicePixelRatioF()
            step = next((n for n in (1, 2, 4) if (n * ratio).is_integer()), 1)
            value -= value % step
        bar.setValue(value)


WaveformWidget = GraphWidget
