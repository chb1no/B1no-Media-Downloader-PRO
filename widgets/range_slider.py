from typing import Callable, Optional

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QWidget
from qfluentwidgets import LineEdit, getFont, isDarkTheme, setFont, themeColor

from core.ffmpeg_tools import format_timecode, parse_timecode


class PreviewPopup(QWidget):
    """Floating frameless thumbnail preview shown above the RangeSlider handle."""

    PREVIEW_W = 160
    PREVIEW_H = 90
    BORDER = 2
    RADIUS = 6

    def __init__(self):
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._pixmap = QPixmap()
        self._time_text = ""
        self.setFixedSize(self.PREVIEW_W + self.BORDER * 2, self.PREVIEW_H + self.BORDER * 2)

    def setPreview(self, pixmap: QPixmap, time_text: str = "") -> None:
        self._pixmap = pixmap
        self._time_text = time_text
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        outer = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        inner = QRectF(self.BORDER, self.BORDER, self.PREVIEW_W, self.PREVIEW_H)
        dark = isDarkTheme()

        painter.setBrush(QColor(28, 32, 42, 245) if dark else QColor(248, 250, 252, 245))
        painter.setPen(QPen(QColor(255, 255, 255, 45) if dark else QColor(0, 0, 0, 35), 1))
        painter.drawRoundedRect(outer, self.RADIUS + 1, self.RADIUS + 1)

        clip = QPainterPath()
        clip.addRoundedRect(inner, self.RADIUS - 1, self.RADIUS - 1)
        painter.save()
        painter.setClipPath(clip)
        painter.drawPixmap(inner, self._pixmap, QRectF(self._pixmap.rect()))
        painter.restore()

        if self._time_text:
            painter.setFont(getFont(10))
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(self._time_text) + 10
            th = fm.height() + 4
            pill = QRectF(inner.right() - tw - 5, inner.bottom() - th - 5, tw, th)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, 178))
            painter.drawRoundedRect(pill, 4, 4)
            painter.setPen(QColor(245, 248, 255))
            painter.drawText(pill, Qt.AlignCenter, self._time_text)


class RangeSlider(QWidget):
    """Interactive dual-handle range slider with clickable timestamp bubbles."""

    rangeChanged = Signal(int, int)

    _HANDLE_RADIUS = 8
    _TRACK_HEIGHT = 4
    _BUBBLE_PADDING_X = 6
    _BUBBLE_PADDING_Y = 2
    _BUBBLE_RADIUS = 4
    _BUBBLE_MARGIN_BOTTOM = 6
    _DEFAULT_BUBBLE_HEIGHT = 20

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._minimum = 0
        self._maximum = 100
        self._start = 0
        self._end = 100
        self._active_handle: Optional[str] = None
        self._hovered_handle: Optional[str] = None
        self._formatter: Callable[[int], str] = self._default_formatter
        self._parser: Callable[[str], Optional[float]] = parse_timecode
        self._preview_provider: Optional[Callable[[int], Optional[QPixmap]]] = None
        self._preview_popup: Optional[PreviewPopup] = None
        self._popup_holder: list[Optional[PreviewPopup]] = [None]
        self._preview_last_val: int = -1
        self._preview_anchor: Optional[tuple[int, int]] = None

        self._editing_handle: Optional[str] = None
        self._line_edit = LineEdit(self)
        self._line_edit.setAlignment(Qt.AlignCenter)
        self._line_edit.setFixedHeight(22)
        self._line_edit.hide()
        self._line_edit.editingFinished.connect(self._commit_line_edit)
        self._line_edit.installEventFilter(self)

        self.setMouseTracking(True)
        self._bubble_height = self._DEFAULT_BUBBLE_HEIGHT
        self._sync_metrics()
        holder = self._popup_holder
        self.destroyed.connect(lambda *_args, h=holder: RangeSlider._cleanup_popup_holder(h))

    @staticmethod
    def _cleanup_popup_holder(holder: list[Optional[PreviewPopup]]) -> None:
        pop = holder[0] if holder else None
        if holder:
            holder[0] = None
        if pop is not None:
            try:
                pop.hide()
                pop.close()
                pop.deleteLater()
            except RuntimeError:
                pass

    def _dispose_popup_ref(self) -> None:
        self._preview_popup = None
        RangeSlider._cleanup_popup_holder(self._popup_holder)

    def closeEvent(self, event) -> None:
        self._hide_preview()
        self._dispose_popup_ref()
        super().closeEvent(event)

    @staticmethod
    def _default_formatter(val: int) -> str:
        return format_timecode(max(0, int(val)))

    def minimum(self) -> int:
        return self._minimum

    def maximum(self) -> int:
        return self._maximum

    def start(self) -> int:
        return self._start

    def end(self) -> int:
        return self._end

    def range(self) -> tuple[int, int]:
        return self._start, self._end

    def setFormatter(self, formatter: Optional[Callable[[int], str]]):
        self._formatter = formatter or self._default_formatter
        self._sync_metrics()
        self.update()

    def setPreviewProvider(self, provider: Optional[Callable[[int], Optional[QPixmap]]]) -> None:
        self._preview_provider = provider
        self._preview_last_val = -1
        if provider is None:
            self._hide_preview()
            self._dispose_popup_ref()

    def refreshPreview(self) -> None:
        if self._preview_anchor is not None and self._preview_provider is not None:
            px, val = self._preview_anchor
            self._preview_last_val = -1
            self._update_preview(px, val)

    def _update_preview(self, local_x: int, value: int) -> None:
        if not self._preview_provider or self._maximum <= self._minimum:
            self._hide_preview()
            return
        self._preview_anchor = (int(local_x), int(value))
        if value != self._preview_last_val:
            self._preview_last_val = value
            frame = self._preview_provider(int(value))
            if frame is None or frame.isNull():
                if self._preview_popup is not None:
                    try:
                        self._preview_popup.hide()
                    except RuntimeError:
                        self._preview_popup = None
                return
            if self._preview_popup is None:
                self._preview_popup = PreviewPopup()
                self._popup_holder[0] = self._preview_popup
            try:
                self._preview_popup.setPreview(frame, self._formatter(int(value)))
                self._preview_popup.show()
            except RuntimeError:
                self._preview_popup = PreviewPopup()
                self._popup_holder[0] = self._preview_popup
                self._preview_popup.setPreview(frame, self._formatter(int(value)))
                self._preview_popup.show()

        if self._preview_popup is not None:
            try:
                if not self._preview_popup.isVisible():
                    return
                global_pt = self.mapToGlobal(QPoint(int(local_x), 0))
                pop_w = self._preview_popup.width()
                pop_h = self._preview_popup.height()
                x = global_pt.x() - pop_w // 2
                y = global_pt.y() - pop_h - 6
                screen = self.screen() or QGuiApplication.primaryScreen()
                if screen is not None:
                    avail = screen.availableGeometry()
                    x = max(avail.left() + 4, min(x, avail.right() - pop_w - 4))
                    if y < avail.top() + 4:
                        y = self.mapToGlobal(QPoint(0, self.height())).y() + 6
                self._preview_popup.move(x, y)
            except RuntimeError:
                self._preview_popup = None

    def _hide_preview(self) -> None:
        self._preview_anchor = None
        self._preview_last_val = -1
        if self._preview_popup is not None:
            try:
                self._preview_popup.hide()
            except RuntimeError:
                self._preview_popup = None

    def setRangeLimit(self, minimum: int, maximum: int):
        minimum = max(0, int(minimum))
        maximum = max(minimum, int(maximum))
        self._minimum = minimum
        self._maximum = maximum
        self._start = max(self._minimum, min(self._start, self._maximum))
        self._end = max(self._start, min(self._end, self._maximum))
        self._sync_metrics()
        self.update()

    def setRangeValues(self, start: int, end: int, emit: bool = False):
        lo = max(self._minimum, min(int(start), self._maximum))
        hi = max(lo, min(int(end), self._maximum))
        changed = (lo != self._start) or (hi != self._end)
        self._start = lo
        self._end = hi
        self.update()
        if emit and changed:
            self.rangeChanged.emit(self._start, self._end)

    def setValues(self, start: int, end: int):
        self.setRangeValues(start, end, emit=True)

    def _sync_metrics(self):
        setFont(self, 11)
        fm = self.fontMetrics()
        self._bubble_height = max(self._DEFAULT_BUBBLE_HEIGHT, fm.height() + self._BUBBLE_PADDING_Y * 2)
        self.setFixedHeight(self._bubble_height + self._BUBBLE_MARGIN_BOTTOM + self._HANDLE_RADIUS * 2 + 8)

    def _side_padding(self) -> int:
        fm = self.fontMetrics()
        min_text = self._formatter(self._minimum)
        max_text = self._formatter(self._maximum)
        max_w = max(fm.horizontalAdvance(min_text), fm.horizontalAdvance(max_text))
        return max(self._HANDLE_RADIUS + 4, (max_w + self._BUBBLE_PADDING_X * 2) // 2 + 4)

    def _groove_rect(self) -> QRect:
        pad = self._side_padding()
        y = self._bubble_height + self._BUBBLE_MARGIN_BOTTOM + self._HANDLE_RADIUS - self._TRACK_HEIGHT // 2
        return QRect(pad, y, max(10, self.width() - pad * 2), self._TRACK_HEIGHT)

    def _value_to_x(self, value: int) -> int:
        groove = self._groove_rect()
        span = self._maximum - self._minimum
        if span <= 0:
            return groove.left()
        ratio = (value - self._minimum) / span
        return int(round(groove.left() + ratio * groove.width()))

    def _x_to_value(self, x: int) -> int:
        groove = self._groove_rect()
        if groove.width() <= 0 or self._maximum <= self._minimum:
            return self._minimum
        ratio = max(0.0, min(1.0, (x - groove.left()) / groove.width()))
        return int(round(self._minimum + ratio * (self._maximum - self._minimum)))

    def _handle_center(self, value: int) -> QPoint:
        groove = self._groove_rect()
        return QPoint(self._value_to_x(value), groove.center().y())

    def _bubble_rects(self) -> tuple[QRect, QRect]:
        fm = self.fontMetrics()
        s_text = self._formatter(self._start)
        e_text = self._formatter(self._end)
        s_w = max(36, fm.horizontalAdvance(s_text) + self._BUBBLE_PADDING_X * 2)
        e_w = max(36, fm.horizontalAdvance(e_text) + self._BUBBLE_PADDING_X * 2)

        s_x = self._value_to_x(self._start)
        e_x = self._value_to_x(self._end)
        top = 2
        r1 = QRect(s_x - s_w // 2, top, s_w, self._bubble_height)
        r2 = QRect(e_x - e_w // 2, top, e_w, self._bubble_height)

        # Keep within widget bounds
        r1.moveLeft(max(0, min(r1.left(), max(0, self.width() - s_w))))
        r2.moveLeft(max(0, min(r2.left(), max(0, self.width() - e_w))))

        # Resolve horizontal collision between bubbles cleanly
        gap = 4
        if r1.right() + gap > r2.left():
            mid = (r1.center().x() + r2.center().x()) // 2
            r1.moveRight(mid - gap // 2)
            r2.moveLeft(mid + gap // 2)
            if r1.left() < 0:
                r1.moveLeft(0)
                r2.moveLeft(min(max(0, self.width() - e_w), r1.right() + gap))
            if r2.right() > self.width():
                r2.moveRight(self.width())
                r1.moveRight(max(s_w, r2.left() - gap))
        return r1, r2

    def _pick_handle(self, pos: QPoint) -> Optional[str]:
        if self._maximum <= self._minimum:
            return None
        s_pos = self._handle_center(self._start)
        e_pos = self._handle_center(self._end)
        d_s = (pos - s_pos).manhattanLength()
        d_e = (pos - e_pos).manhattanLength()
        hit = self._HANDLE_RADIUS + 8
        if d_s <= hit and d_e <= hit:
            if pos.x() <= s_pos.x():
                return "start"
            if pos.x() >= e_pos.x():
                return "end"
            return "start" if d_s <= d_e else "end"
        if d_s <= hit:
            return "start"
        if d_e <= hit:
            return "end"
        return None

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton and self.isEnabled():
            pos = event.position().toPoint()
            b1, b2 = self._bubble_rects()
            if b1.contains(pos):
                self._start_inline_edit("start", b1)
                return
            if b2.contains(pos):
                self._start_inline_edit("end", b2)
                return
            handle = self._pick_handle(pos)
            if handle:
                self._active_handle = handle
                cur_val = self._start if handle == "start" else self._end
                self._update_preview(self._value_to_x(cur_val), cur_val)
                self.update()
            elif self._maximum > self._minimum:
                # Clicking on groove snaps the nearest handle
                val = self._x_to_value(pos.x())
                if abs(val - self._start) <= abs(val - self._end):
                    self._active_handle = "start"
                    self.setRangeValues(val, max(val, self._end), emit=True)
                    self._update_preview(self._value_to_x(self._start), self._start)
                else:
                    self._active_handle = "end"
                    self.setRangeValues(min(self._start, val), val, emit=True)
                    self._update_preview(self._value_to_x(self._end), self._end)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        pos = event.position().toPoint()
        if self._active_handle and self.isEnabled():
            val = self._x_to_value(pos.x())
            if self._active_handle == "start":
                new_start = max(self._minimum, min(val, self._end))
                if new_start != self._start:
                    self.setRangeValues(new_start, self._end, emit=True)
                self._update_preview(self._value_to_x(self._start), self._start)
            else:
                new_end = min(self._maximum, max(val, self._start))
                if new_end != self._end:
                    self.setRangeValues(self._start, new_end, emit=True)
                self._update_preview(self._value_to_x(self._end), self._end)
        else:
            hovered = self._pick_handle(pos)
            if hovered != self._hovered_handle:
                self._hovered_handle = hovered
                self.update()
            b1, b2 = self._bubble_rects()
            if hovered or b1.contains(pos) or b2.contains(pos):
                self.setCursor(Qt.PointingHandCursor)
            else:
                self.setCursor(Qt.ArrowCursor)
            if self.isEnabled() and self._maximum > self._minimum and not b1.contains(pos) and not b2.contains(pos):
                hover_val = self._x_to_value(pos.x())
                self._update_preview(pos.x(), hover_val)
            else:
                self._hide_preview()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton and self._active_handle:
            self._active_handle = None
            self.update()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QEvent):
        self._hide_preview()
        super().leaveEvent(event)

    def hideEvent(self, event: QEvent):
        self._hide_preview()
        super().hideEvent(event)

    def _start_inline_edit(self, handle: str, rect: QRect):
        if self._maximum <= self._minimum:
            return
        self._editing_handle = handle
        val = self._start if handle == "start" else self._end
        self._line_edit.setText(self._formatter(val))
        w = max(72, rect.width() + 18)
        x = max(0, min(rect.center().x() - w // 2, self.width() - w))
        self._line_edit.setGeometry(x, 0, w, max(22, rect.height()))
        self._line_edit.show()
        self._line_edit.setFocus()
        self._line_edit.selectAll()

    def _commit_line_edit(self):
        if not self._editing_handle:
            self._line_edit.hide()
            return
        handle = self._editing_handle
        self._editing_handle = None
        raw = self._line_edit.text().strip()
        self._line_edit.hide()
        parsed = self._parser(raw)
        if parsed is None:
            return
        val = max(self._minimum, min(int(round(parsed)), self._maximum))
        if handle == "start":
            self.setRangeValues(min(val, self._end), self._end, emit=True)
        else:
            self.setRangeValues(self._start, max(val, self._start), emit=True)

    def eventFilter(self, obj, event):
        if obj is self._line_edit and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_Escape:
                self._editing_handle = None
                self._line_edit.hide()
                return True
        return super().eventFilter(obj, event)

    def paintEvent(self, event: QPaintEvent):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        dark = isDarkTheme()
        enabled = self.isEnabled() and self._maximum > self._minimum
        accent = themeColor() if enabled else QColor(120, 130, 145)
        groove_bg = QColor(255, 255, 255, 42) if dark else QColor(0, 0, 0, 42)
        bubble_bg = QColor(34, 38, 48, 225) if dark else QColor(248, 250, 252, 235)
        bubble_border = QColor(255, 255, 255, 34) if dark else QColor(0, 0, 0, 32)
        bubble_text = QColor(238, 244, 250) if dark else QColor(24, 28, 36)
        if not enabled:
            bubble_text.setAlpha(135)

        groove = self._groove_rect()
        r = self._TRACK_HEIGHT / 2
        painter.setPen(Qt.NoPen)
        painter.setBrush(groove_bg)
        painter.drawRoundedRect(groove, r, r)

        s_x = self._value_to_x(self._start)
        e_x = self._value_to_x(self._end)
        if e_x > s_x:
            active_rect = QRect(s_x, groove.top(), e_x - s_x, groove.height())
            painter.setBrush(accent)
            painter.drawRoundedRect(active_rect, r, r)

        b1, b2 = self._bubble_rects()
        painter.setFont(getFont(11))
        for handle, rect, val in (("start", b1, self._start), ("end", b2, self._end)):
            if self._editing_handle == handle and self._line_edit.isVisible():
                continue
            painter.setPen(bubble_border)
            painter.setBrush(bubble_bg)
            painter.drawRoundedRect(rect, self._BUBBLE_RADIUS, self._BUBBLE_RADIUS)
            painter.setPen(bubble_text)
            painter.drawText(rect, Qt.AlignCenter, self._formatter(val))

        for handle, val in (("start", self._start), ("end", self._end)):
            center = self._handle_center(val)
            outer_r = self._HANDLE_RADIUS + (1 if self._hovered_handle == handle or self._active_handle == handle else 0)
            painter.setPen(QColor(255, 255, 255, 210) if enabled else QColor(180, 185, 195))
            painter.setBrush(QColor(245, 248, 252) if dark else QColor(255, 255, 255))
            painter.drawEllipse(center, outer_r, outer_r)

            inner_r = max(3, outer_r - 3)
            painter.setPen(Qt.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(center, inner_r, inner_r)
