import os
import sys
from pathlib import Path
from PySide6.QtCore import Qt, QRectF, QByteArray
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from qfluentwidgets import Theme, setTheme, setThemeColor


# Windows 11 Fluent 2 Dark Theme Tokens
# Preserves all legacy symbol names imported across pages/ and widgets/
BG_DARK = "#17191E"
BG_ALT = "#1C1F26"
PANEL = "#20232B"
CARD = "#242832"
CARD_SOFT = "#2C313D"
BORDER = "#333947"
BORDER_GLOW = "#4CC2FF"

CYAN = "#4CC2FF"
BLUE = "#0078D4"
PURPLE = "#818CF8"
PINK = "#60CDFF"
GREEN = "#34D399"
ORANGE = "#FBBF24"
RED = "#F87171"

TEXT = "#F5F7FA"
MUTED = "#9CA3AF"

FONT_DISPLAY = "Segoe UI"
FONT_UI = "Segoe UI"

# Fluent 2 shell tokens
FLUENT_ACCENT = "#0078D4"
FLUENT_ACCENT_LIGHT = "#4CC2FF"
MICA_DARK_BG = "#1C1E24"
MICA_LIGHT_BG = "#F3F3F3"
ACRYLIC_DARK_TINT = "1C1E24CC"


APP_LOGO_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">
  <defs>
    <linearGradient id="b1noBg" x1="6" y1="6" x2="58" y2="58" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0078D4"/>
      <stop offset="100%" stop-color="#4CC2FF"/>
    </linearGradient>
    <linearGradient id="b1noGloss" x1="32" y1="6" x2="32" y2="38" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.24"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="56" height="56" rx="14" fill="url(#b1noBg)"/>
  <rect x="4" y="4" width="56" height="56" rx="14" fill="url(#b1noGloss)"/>
  <path d="M32 16V39M32 39L22.5 29.5M32 39L41.5 29.5" stroke="#FFFFFF" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M19 46.5H45" stroke="#FFFFFF" stroke-width="4.5" stroke-linecap="round"/>
</svg>
""".strip()


PRO_BADGE_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">
  <path d="M12 2.5L19.5 5.8V11.6C19.5 16.4 16.3 20.4 12 21.8C7.7 20.4 4.5 16.4 4.5 11.6V5.8L12 2.5Z"
        stroke="#4CC2FF" stroke-width="1.8" stroke-linejoin="round" fill="#0078D4" fill-opacity="0.22"/>
  <path d="M9.2 12.2L11.1 14.1L15 10.1" stroke="#F5F7FA" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>
</svg>
""".strip()


def create_svg_icon(svg_markup: str, sizes: tuple[int, ...] = (16, 20, 24, 32, 48, 64)) -> QIcon:
    """Render inline SVG markup into a multi-resolution QIcon."""
    icon = QIcon()
    data = QByteArray(svg_markup.encode("utf-8"))
    renderer = QSvgRenderer(data)
    for size in sizes:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def resolve_asset_path(rel_path: str) -> Path:
    """Resolve asset path across source runs, PyInstaller (_MEIPASS), and Nuitka builds."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel_path)
    candidates.append(Path(__file__).resolve().parents[1] / rel_path)
    if getattr(sys, "frozen", False) or ("__compiled__" in globals()):
        candidates.append(Path(os.path.abspath(sys.argv[0])).parent / rel_path)
        candidates.append(Path(sys.executable).resolve().parent / rel_path)

    for p in candidates:
        if p.exists():
            return p
    return candidates[0]


def create_app_icon() -> QIcon:
    """Return the vector Fluent 2 application icon."""
    return create_svg_icon(APP_LOGO_SVG)


def load_app_icon() -> QIcon:
    """Load assets/app_icon.ico if present, falling back to vector SVG icon."""
    ico_path = resolve_asset_path(os.path.join("assets", "app_icon.ico"))
    if ico_path.exists():
        icon = QIcon(str(ico_path))
        if not icon.isNull():
            return icon
    return create_app_icon()


def create_pro_badge_icon() -> QIcon:
    """Return the vector PRO edition badge icon."""
    return create_svg_icon(PRO_BADGE_SVG, sizes=(16, 20, 24, 32))


def apply_fluent_theme() -> None:
    """Configure QFluentWidgets global dark theme and Windows 11 accent color."""
    setTheme(Theme.DARK)
    setThemeColor(FLUENT_ACCENT)


def apply_window_backdrop(window) -> None:
    """Apply Windows 11 Mica or Windows 10 Acrylic/Fluent backdrop to a FluentWindow."""
    window.setCustomBackgroundColor(QColor(MICA_LIGHT_BG), QColor(MICA_DARK_BG))

    if hasattr(window, "navigationInterface") and window.navigationInterface is not None:
        window.navigationInterface.setAcrylicEnabled(True)

    if sys.platform != "win32":
        return

    build = sys.getwindowsversion().build
    if build >= 22000:
        # Windows 11: native DWM Mica backdrop
        window.setMicaEffectEnabled(True)
    elif build >= 17763:
        # Windows 10: fall back cleanly from Mica and keep NavigationInterface Acrylic + dark canvas
        window.setMicaEffectEnabled(False)
        try:
            window.windowEffect.setBorderAccentColor(window.winId(), QColor(BORDER))
        except Exception:
            pass
