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

if sys.platform == "darwin":
    FONT_DISPLAY = "SF Pro Display"
    FONT_UI = "SF Pro Display"
else:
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
    <linearGradient id="b1TileBg" x1="6" y1="4" x2="58" y2="60" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0B2447"/>
      <stop offset="48%" stop-color="#005FB8"/>
      <stop offset="100%" stop-color="#00A8E8"/>
    </linearGradient>
    <linearGradient id="b1Bracket" x1="8" y1="16" x2="56" y2="48" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#7CE0FF"/>
      <stop offset="100%" stop-color="#38BDF8"/>
    </linearGradient>
    <linearGradient id="b1TopGloss" x1="32" y1="4" x2="32" y2="34" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect x="3" y="3" width="58" height="58" rx="15" fill="url(#b1TileBg)"/>
  <rect x="3" y="3" width="58" height="58" rx="15" fill="url(#b1TopGloss)"/>
  <rect x="3.75" y="3.75" width="56.5" height="56.5" rx="14.25" stroke="#7CE0FF" stroke-opacity="0.38" stroke-width="1.5"/>
  <!-- Left & right [b1] brackets -->
  <path d="M16.5 18 H12.5 C11.1 18 10 19.1 10 20.5 V43.5 C10 44.9 11.1 46 12.5 46 H16.5" stroke="url(#b1Bracket)" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M47.5 18 H51.5 C52.9 18 54 19.1 54 20.5 V43.5 C54 44.9 52.9 46 51.5 46 H47.5" stroke="url(#b1Bracket)" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>
  <!-- Bold geometric 'b' -->
  <path d="M21 17.5 V45.5" stroke="#FFFFFF" stroke-width="4.4" stroke-linecap="round"/>
  <path d="M21 31.2 C22.5 28.4 25.1 27.2 28.0 27.2 C32.3 27.2 35.2 30.6 35.2 36.2 C35.2 41.8 32.3 45.2 28.0 45.2 C25.1 45.2 22.5 44.0 21 41.2" stroke="#FFFFFF" stroke-width="4.4" stroke-linecap="round" stroke-linejoin="round"/>
  <!-- Bold geometric '1' -->
  <path d="M39.5 24.5 L44.2 19.5 V45.2" stroke="#FFFFFF" stroke-width="4.4" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="M39.5 45.2 H48.2" stroke="#FFFFFF" stroke-width="4.4" stroke-linecap="round"/>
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
    """Return the application icon loaded from assets/app_icon.png (SVG fallback)."""
    png_path = resolve_asset_path(os.path.join("assets", "app_icon.png"))
    if png_path.exists():
        icon = QIcon(str(png_path))
        if not icon.isNull():
            return icon
    return create_svg_icon(APP_LOGO_SVG)


def load_app_icon() -> QIcon:
    """Load platform app icon (app_icon.icns/.png on macOS, app_icon.ico/.png on Windows)."""
    if sys.platform == "darwin":
        candidates = (
            os.path.join("assets", "app_icon.icns"),
            os.path.join("assets", "app_icon.png"),
            os.path.join("assets", "app_icon.ico"),
        )
    else:
        candidates = (
            os.path.join("assets", "app_icon.ico"),
            os.path.join("assets", "app_icon.png"),
        )
    for rel in candidates:
        p = resolve_asset_path(rel)
        if p.exists():
            icon = QIcon(str(p))
            if not icon.isNull():
                return icon
    return create_app_icon()


def create_pro_badge_icon() -> QIcon:
    """Return the b1no Media footer badge icon from assets/app_icon.png."""
    png_path = resolve_asset_path(os.path.join("assets", "app_icon.png"))
    if png_path.exists():
        icon = QIcon(str(png_path))
        if not icon.isNull():
            return icon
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
