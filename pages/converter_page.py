import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    IconWidget,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
)

from core.ffmpeg_tools import (
    FFmpegWorkerThread,
    MODE_MP3_320,
    MODE_PREMIERE_H264,
    MODE_REMUX_MP4,
    MODE_TRIM_COPY,
    build_ffmpeg_command,
    find_ffmpeg_exe,
    format_timecode,
    get_nvenc_error,
    is_nvenc_available,
    is_premiere_compatible_codecs,
    parse_timecode,
    probe_media,
)
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, ORANGE, RED, TEXT
from widgets.neon_widgets import NeonCard

SUPPORTED_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".ts", ".avi"}

RESOLUTION_PRESETS: list[tuple[str, Optional[tuple[int, int]]]] = [
    ("Эх хувиар нь (Original)", None),
    ("1080p (1920x1080)", (1920, 1080)),
    ("720p (1280x720)", (1280, 720)),
    ("480p (854x480)", (854, 480)),
    ("360p (640x360)", (640, 360)),
    ("Custom (Өргөн x Өндөр)", (-1, -1)),
]


def _get_free_disk_gb(target_dir: Optional[Path]) -> Optional[float]:
    if target_dir is None:
        return None
    probe = Path(target_dir)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if not probe.exists():
        return None
    try:
        usage = shutil.disk_usage(probe)
        return usage.free / (1024 ** 3)
    except Exception:
        return None


class _ModeCard(QPushButton):
    """Fluent 2 selectable mode tile for ConverterPage."""

    def __init__(self, mode_key: str, title: str, subtitle: str, icon: FIF, parent=None):
        super().__init__(parent)
        self.mode_key = mode_key
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(88)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)

        ico = IconWidget(icon, self)
        ico.setFixedSize(22, 22)
        ico.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        col = QVBoxLayout()
        col.setSpacing(3)
        t_lbl = QLabel(title, self)
        t_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        t_lbl.setStyleSheet(
            f"color:{TEXT};font-family:'{FONT_UI}';font-size:13px;font-weight:700;background:transparent;border:none;"
        )
        s_lbl = QLabel(subtitle, self)
        s_lbl.setWordWrap(True)
        s_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        s_lbl.setStyleSheet(
            f"color:{MUTED};font-family:'{FONT_UI}';font-size:11px;font-weight:500;background:transparent;border:none;"
        )
        col.addWidget(t_lbl)
        col.addWidget(s_lbl)

        lay.addWidget(ico)
        lay.addLayout(col, 1)

        self.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 255, 255, 9);
                border: 1px solid rgba(255, 255, 255, 18);
                border-radius: 10px;
                text-align: left;
            }}
            QPushButton:hover {{
                background: rgba(255, 255, 255, 16);
                border: 1px solid rgba(255, 255, 255, 34);
            }}
            QPushButton:checked {{
                background: rgba(0, 120, 212, 52);
                border: 1.5px solid {CYAN};
            }}
        """)


class ConverterPage(QWidget):
    """Media Studio: H.264 converter (NVENC/CPU), lossless trimmer, resolution scaler, MP4 remuxer, MP3 extractor."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.current_file: Optional[Path] = None
        self.output_dir: Optional[Path] = None
        self._custom_output_dir_chosen = False
        self.media_info: dict = {}
        self.last_output_path: Optional[Path] = None
        self._worker: Optional[FFmpegWorkerThread] = None
        self._nvenc_supported = is_nvenc_available()
        self._nvenc_user_pref = self._nvenc_supported

        self._build_ui()
        self._connect_signals()

    def _section_label(self, text: str, color: str = CYAN) -> CaptionLabel:
        lbl = CaptionLabel(text)
        lbl.setStyleSheet(
            f"color:{color};font-family:'{FONT_UI}';font-size:11px;font-weight:700;"
            f"letter-spacing:1.2px;background:transparent;border:none;"
        )
        return lbl

    def _meta_tile(self, icon: FIF, title: str, initial: str = "—") -> tuple[CardWidget, StrongBodyLabel]:
        tile = CardWidget()
        tile.setBorderRadius(10)
        tile.setClickEnabled(False)
        tl = QHBoxLayout(tile)
        tl.setContentsMargins(14, 10, 14, 10)
        tl.setSpacing(10)

        w_ico = IconWidget(icon, tile)
        w_ico.setFixedSize(18, 18)

        col = QVBoxLayout()
        col.setSpacing(1)
        cap = CaptionLabel(title, tile)
        cap.setStyleSheet(f"color:{MUTED};font-size:11px;background:transparent;")
        val = StrongBodyLabel(initial, tile)
        val.setStyleSheet(f"color:{TEXT};font-size:13px;font-weight:700;background:transparent;")
        col.addWidget(cap)
        col.addWidget(val)

        tl.addWidget(w_ico)
        tl.addLayout(col, 1)
        return tile, val

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        outer.addWidget(scroll)

        body = QWidget()
        body.setStyleSheet("background:transparent;")
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 6, 8)
        root.setSpacing(14)
        scroll.setWidget(body)

        # 1. File picker + media metadata card
        file_card = NeonCard(12, True)
        fl = QVBoxLayout(file_card)
        fl.setContentsMargins(20, 16, 20, 16)
        fl.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.addWidget(self._section_label("MEDIA STUDIO • CONVERTER & TRIMMER"))
        hdr.addStretch()
        ffmpeg_found = find_ffmpeg_exe() is not None
        self.ffmpeg_badge = CaptionLabel("bin/ffmpeg.exe бэлэн" if ffmpeg_found else "ffmpeg.exe олдсонгүй")
        self.ffmpeg_badge.setStyleSheet(
            f"color:{GREEN if ffmpeg_found else RED};font-size:11px;font-weight:700;background:transparent;"
        )
        hdr.addWidget(self.ffmpeg_badge)
        fl.addLayout(hdr)

        pick_row = QHBoxLayout()
        pick_row.setSpacing(10)
        self.file_path_edit = LineEdit()
        self.file_path_edit.setReadOnly(True)
        self.file_path_edit.setPlaceholderText(
            "Энд видео файл чирж тавих (.mp4, .mkv, .webm, .mov, .ts, .avi) эсвэл 'Файл сонгох' дарна уу..."
        )
        self.file_path_edit.setFixedHeight(40)

        self.btn_pick_file = PrimaryPushButton(FIF.FOLDER, "Файл сонгох")
        self.btn_pick_file.setFixedHeight(40)
        self.btn_pick_file.setCursor(Qt.PointingHandCursor)

        pick_row.addWidget(self.file_path_edit, 1)
        pick_row.addWidget(self.btn_pick_file)
        fl.addLayout(pick_row)

        meta_grid = QGridLayout()
        meta_grid.setSpacing(10)
        t_dur, self.lbl_duration = self._meta_tile(FIF.STOP_WATCH, "Нийт урт (Duration)")
        t_res, self.lbl_resolution = self._meta_tile(FIF.VIDEO, "Нягтрал (Resolution)")
        t_cod, self.lbl_codecs = self._meta_tile(FIF.MEDIA, "Кодек (Video / Audio)")
        meta_grid.addWidget(t_dur, 0, 0)
        meta_grid.addWidget(t_res, 0, 1)
        meta_grid.addWidget(t_cod, 0, 2)
        fl.addLayout(meta_grid)

        self.codec_hint_lbl = CaptionLabel("Видео файл сонгосноор кодек болон хугацааны мэдээлэл гарч ирнэ.")
        self.codec_hint_lbl.setWordWrap(True)
        self.codec_hint_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
        fl.addWidget(self.codec_hint_lbl)
        root.addWidget(file_card)

        # 2. Trim + Resolution Scaling card
        trim_card = NeonCard(12)
        trl = QVBoxLayout(trim_card)
        trl.setContentsMargins(20, 16, 20, 16)
        trl.setSpacing(12)

        trim_hdr = QHBoxLayout()
        trim_hdr.addWidget(self._section_label("ЦАГААР ТАЙРАХ & НЯГТРАЛ СОНГОХ"))
        trim_hdr.addStretch()
        self.chk_full_video = CheckBox("Бүтнээр нь (Тайрахгүй)")
        self.chk_full_video.setChecked(True)
        trim_hdr.addWidget(self.chk_full_video)
        trl.addLayout(trim_hdr)

        time_row = QHBoxLayout()
        time_row.setSpacing(12)

        start_col = QVBoxLayout()
        start_col.setSpacing(4)
        start_col.addWidget(CaptionLabel("Эхлэх цаг (HH:MM:SS)"))
        self.start_edit = LineEdit()
        self.start_edit.setText("00:00:00")
        self.start_edit.setPlaceholderText("00:00:00")
        self.start_edit.setFixedHeight(36)
        start_col.addWidget(self.start_edit)

        end_col = QVBoxLayout()
        end_col.setSpacing(4)
        end_col.addWidget(CaptionLabel("Дуусах цаг (HH:MM:SS)"))
        self.end_edit = LineEdit()
        self.end_edit.setText("00:00:00")
        self.end_edit.setPlaceholderText("00:00:00")
        self.end_edit.setFixedHeight(36)
        end_col.addWidget(self.end_edit)

        res_col = QVBoxLayout()
        res_col.setSpacing(4)
        res_col.addWidget(CaptionLabel("Нягтрал (Resolution Scaling)"))
        res_row = QHBoxLayout()
        res_row.setSpacing(8)
        self.resolution_combo = ComboBox()
        self.resolution_combo.addItems([label for label, _dims in RESOLUTION_PRESETS])
        self.resolution_combo.setCurrentIndex(0)
        self.resolution_combo.setFixedHeight(36)

        self.custom_width_edit = LineEdit()
        self.custom_width_edit.setPlaceholderText("1280")
        self.custom_width_edit.setFixedSize(78, 36)
        self.custom_x_lbl = CaptionLabel("x")
        self.custom_x_lbl.setStyleSheet(f"color:{MUTED};font-weight:700;background:transparent;")
        self.custom_height_edit = LineEdit()
        self.custom_height_edit.setPlaceholderText("720")
        self.custom_height_edit.setFixedSize(78, 36)

        res_row.addWidget(self.resolution_combo, 1)
        res_row.addWidget(self.custom_width_edit)
        res_row.addWidget(self.custom_x_lbl)
        res_row.addWidget(self.custom_height_edit)
        res_col.addLayout(res_row)

        time_row.addLayout(start_col, 1)
        time_row.addLayout(end_col, 1)
        time_row.addLayout(res_col, 2)
        trl.addLayout(time_row)

        self.scale_hint_lbl = CaptionLabel("")
        self.scale_hint_lbl.setWordWrap(True)
        self.scale_hint_lbl.setStyleSheet(f"color:{CYAN};font-size:11px;background:transparent;")
        self.scale_hint_lbl.setVisible(False)
        trl.addWidget(self.scale_hint_lbl)
        root.addWidget(trim_card)

        # 3. Convert / Remux mode selector + GPU + Output Folder + Progress card
        mode_card = NeonCard(12)
        ml = QVBoxLayout(mode_card)
        ml.setContentsMargins(20, 16, 20, 16)
        ml.setSpacing(12)
        ml.addWidget(self._section_label("ХӨРВҮҮЛЭХ & ХАЙЧЛАХ ГОРИМ"))

        mode_grid = QGridLayout()
        mode_grid.setSpacing(10)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)

        modes = [
            (
                MODE_PREMIERE_H264,
                "Стандарт H.264 (MP4)",
                "AV1 / VP9 / HEVC видеог бүх монтаж програмд гацахгүй H.264 MP4 болгоно",
                FIF.VIDEO,
            ),
            (
                MODE_TRIM_COPY,
                "Хурдан хайчлах (Lossless Copy)",
                "Дахин хөрвүүлэхгүй, чанар алдахгүйгээр 2-3 секундэд шууд тасална",
                FIF.CUT,
            ),
            (
                MODE_REMUX_MP4,
                "Хурдан MP4 руу савлах (Remux)",
                "MKV / WEBM / TS файлыг чанар алдахгүйгээр шууд MP4 болгоно",
                FIF.SYNC,
            ),
            (
                MODE_MP3_320,
                "Зөвхөн дуу салгах (MP3 320kbps)",
                "Видеоноос дүрсийг хасаж зөвхөн цэвэр MP3 дуу болгож хадгална",
                FIF.MUSIC,
            ),
        ]
        for idx, (key, title, sub, ico) in enumerate(modes):
            card = _ModeCard(key, title, sub, ico)
            if key == MODE_PREMIERE_H264:
                card.setChecked(True)
            self.mode_group.addButton(card)
            mode_grid.addWidget(card, idx // 2, idx % 2)
        ml.addLayout(mode_grid)

        # NVIDIA GPU acceleration row
        nvenc_row = QHBoxLayout()
        nvenc_row.setSpacing(10)
        self.chk_nvenc = CheckBox("NVIDIA GPU хурдасгуур (NVENC)")
        self.chk_nvenc.setChecked(self._nvenc_supported)
        self.chk_nvenc.setEnabled(self._nvenc_supported)
        self.nvenc_status_lbl = CaptionLabel(
            "NVIDIA GPU бэлэн (5-10x хурдан)"
            if self._nvenc_supported
            else "NVENC дэмжихгүй (CPU горим)"
        )
        self.nvenc_status_lbl.setStyleSheet(
            f"color:{GREEN if self._nvenc_supported else MUTED};font-size:12px;font-weight:600;background:transparent;"
        )
        nvenc_err = get_nvenc_error()
        if not self._nvenc_supported and nvenc_err:
            self.chk_nvenc.setToolTip(nvenc_err)
            self.nvenc_status_lbl.setToolTip(nvenc_err)
        nvenc_row.addWidget(self.chk_nvenc)
        nvenc_row.addWidget(self.nvenc_status_lbl, 1)
        ml.addLayout(nvenc_row)

        # Output Folder & Disk Space section (above START button)
        out_hdr = QHBoxLayout()
        out_hdr.addWidget(self._section_label("ХАДГАЛАХ ХАВТАС (OUTPUT FOLDER)"))
        out_hdr.addStretch()
        self.disk_space_lbl = CaptionLabel("Сул зай: —")
        self.disk_space_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        out_hdr.addWidget(self.disk_space_lbl)
        ml.addLayout(out_hdr)

        out_row = QHBoxLayout()
        out_row.setSpacing(10)
        self.output_dir_edit = LineEdit()
        self.output_dir_edit.setReadOnly(True)
        self.output_dir_edit.setPlaceholderText("Хадгалах хавтас (анхдагчаар эх файлын хавтсыг авна)...")
        self.output_dir_edit.setFixedHeight(38)

        self.btn_pick_output = PushButton(FIF.FOLDER, "Хавтас сонгох")
        self.btn_pick_output.setFixedHeight(38)
        self.btn_pick_output.setCursor(Qt.PointingHandCursor)

        out_row.addWidget(self.output_dir_edit, 1)
        out_row.addWidget(self.btn_pick_output)
        ml.addLayout(out_row)

        prog_hdr = QHBoxLayout()
        self.status_lbl = BodyLabel("Бэлэн")
        self.status_lbl.setStyleSheet(f"color:{TEXT};font-size:13px;font-weight:600;background:transparent;")
        self.pct_lbl = StrongBodyLabel("0%")
        self.pct_lbl.setStyleSheet(f"color:{CYAN};font-size:13px;font-weight:700;background:transparent;")
        prog_hdr.addWidget(self.status_lbl, 1)
        prog_hdr.addWidget(self.pct_lbl)
        ml.addLayout(prog_hdr)

        self.progress_bar = ProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        ml.addWidget(self.progress_bar)

        act_row = QHBoxLayout()
        act_row.setSpacing(10)
        self.btn_start = PrimaryPushButton(FIF.PLAY, "ЭХЛҮҮЛЭХ")
        self.btn_start.setFixedHeight(44)
        self.btn_start.setCursor(Qt.PointingHandCursor)

        self.btn_cancel = PushButton(FIF.CLOSE, "ЦУЦЛАХ")
        self.btn_cancel.setFixedHeight(44)
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setVisible(False)

        self.btn_open_folder = PushButton(FIF.FOLDER, "Хавтсанд нээх")
        self.btn_open_folder.setFixedHeight(44)
        self.btn_open_folder.setCursor(Qt.PointingHandCursor)
        self.btn_open_folder.setEnabled(False)

        act_row.addWidget(self.btn_start, 1)
        act_row.addWidget(self.btn_cancel)
        act_row.addWidget(self.btn_open_folder)
        ml.addLayout(act_row)

        root.addWidget(mode_card)
        root.addStretch()

        self._sync_trim_inputs()
        self._sync_resolution_inputs()

    def _connect_signals(self):
        self.btn_pick_file.clicked.connect(self._on_pick_file)
        self.btn_pick_output.clicked.connect(self._on_pick_output_folder)
        self.chk_full_video.stateChanged.connect(lambda _s: self._sync_trim_inputs())
        self.chk_nvenc.stateChanged.connect(self._on_nvenc_toggled)
        self.resolution_combo.currentIndexChanged.connect(lambda _i: self._sync_resolution_inputs())
        self.mode_group.buttonClicked.connect(self._on_mode_changed)
        self.btn_start.clicked.connect(self._on_start_clicked)
        self.btn_cancel.clicked.connect(self._on_cancel_clicked)
        self.btn_open_folder.clicked.connect(self._on_open_output_folder)

    def _on_nvenc_toggled(self, _state):
        if self.chk_nvenc.isEnabled():
            self._nvenc_user_pref = self.chk_nvenc.isChecked()

    def _selected_mode(self) -> str:
        btn = self.mode_group.checkedButton()
        return getattr(btn, "mode_key", MODE_PREMIERE_H264)

    def _selected_resolution_dims(self) -> tuple[Optional[int], Optional[int], bool]:
        """Return (width, height, is_custom_invalid) for the active resolution option."""
        idx = self.resolution_combo.currentIndex()
        if idx < 0 or idx >= len(RESOLUTION_PRESETS):
            return None, None, False
        dims = RESOLUTION_PRESETS[idx][1]
        if dims is None:
            return None, None, False
        if dims == (-1, -1):
            try:
                w = int(self.custom_width_edit.text().strip())
                h = int(self.custom_height_edit.text().strip())
                if w < 64 or h < 64 or w > 7680 or h > 4320:
                    return None, None, True
                return w, h, False
            except ValueError:
                return None, None, True
        return dims[0], dims[1], False

    def _sync_trim_inputs(self):
        trim_active = not self.chk_full_video.isChecked()
        self.start_edit.setEnabled(trim_active)
        self.end_edit.setEnabled(trim_active)

    def _sync_resolution_inputs(self):
        mode = self._selected_mode()
        is_audio = mode == MODE_MP3_320
        self.resolution_combo.setEnabled(not is_audio)

        self.chk_nvenc.setEnabled(self._nvenc_supported and not is_audio)
        if self._nvenc_supported:
            self.chk_nvenc.setChecked(False if is_audio else self._nvenc_user_pref)

        idx = self.resolution_combo.currentIndex()
        is_custom = 0 <= idx < len(RESOLUTION_PRESETS) and RESOLUTION_PRESETS[idx][1] == (-1, -1)
        for widget in (self.custom_width_edit, self.custom_x_lbl, self.custom_height_edit):
            widget.setVisible(is_custom)
            widget.setEnabled(is_custom and not is_audio)

        is_scaled = not is_audio and idx > 0
        if is_scaled:
            enc_name = "h264_nvenc (GPU)" if (self.chk_nvenc.isEnabled() and self.chk_nvenc.isChecked()) else "libx264 (CPU)"
            self.scale_hint_lbl.setText(
                f"Сонгосон нягтралаар гаргахын тулд автоматаар {enc_name} болон lanczos масштаб шүүлтүүр ашиглана."
            )
            self.scale_hint_lbl.setVisible(True)
        else:
            self.scale_hint_lbl.setVisible(False)

    def _on_mode_changed(self, btn):
        mode = getattr(btn, "mode_key", MODE_PREMIERE_H264)
        if mode == MODE_TRIM_COPY and self.chk_full_video.isChecked():
            self.chk_full_video.setChecked(False)
        self._sync_resolution_inputs()
        self._update_codec_hint()

    def _refresh_disk_space(self):
        free_gb = _get_free_disk_gb(self.output_dir)
        if free_gb is None:
            self.disk_space_lbl.setText("Сул зай: —")
            self.disk_space_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
            return
        if free_gb < 2.0:
            self.disk_space_lbl.setText(f"Сул зай: {free_gb:.1f} GB (Дискний сул зай бага байна!)")
            self.disk_space_lbl.setStyleSheet(f"color:{RED};font-size:12px;font-weight:700;background:transparent;")
        else:
            self.disk_space_lbl.setText(f"Сул зай: {free_gb:.1f} GB")
            self.disk_space_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;font-weight:600;background:transparent;")

    def _on_pick_output_folder(self):
        start = str(self.output_dir or (self.current_file.parent if self.current_file else Path.home() / "Downloads"))
        folder = QFileDialog.getExistingDirectory(self, "Гаралтын хавтас сонгох", start)
        if folder:
            self.set_output_dir(Path(folder), is_custom=True)

    def set_output_dir(self, folder: Path, is_custom: bool = True):
        self.output_dir = Path(folder)
        if is_custom:
            self._custom_output_dir_chosen = True
        self.output_dir_edit.setText(str(self.output_dir))
        self._refresh_disk_space()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            urls = event.mimeData().urls()
            if any(Path(u.toLocalFile()).suffix.lower() in SUPPORTED_VIDEO_EXTS for u in urls):
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            local = Path(url.toLocalFile())
            if local.exists() and local.suffix.lower() in SUPPORTED_VIDEO_EXTS:
                self.load_media_file(local)
                event.acceptProposedAction()
                return

    def _on_pick_file(self):
        start_dir = str(self.current_file.parent) if self.current_file else str(Path.home() / "Downloads")
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Видео файл сонгох",
            start_dir,
            "Video Files (*.mp4 *.mkv *.webm *.mov *.ts *.avi);;All Files (*.*)",
        )
        if file_path:
            self.load_media_file(Path(file_path))

    def load_media_file(self, path: Path):
        self.current_file = path
        self.file_path_edit.setText(str(path))
        self.last_output_path = None
        self.btn_open_folder.setEnabled(False)
        self.progress_bar.setValue(0)
        self.pct_lbl.setText("0%")

        if not self._custom_output_dir_chosen or self.output_dir is None:
            self.set_output_dir(path.parent, is_custom=False)

        meta = probe_media(path)
        self.media_info = meta
        if meta.get("ok"):
            dur_text = meta.get("duration_text") or "00:00:00"
            self.lbl_duration.setText(dur_text)
            self.lbl_resolution.setText(meta.get("resolution") or "—")
            vcodec = meta.get("vcodec") or "—"
            acodec = meta.get("acodec") or "—"
            self.lbl_codecs.setText(f"{vcodec} / {acodec}")
            self.start_edit.setText("00:00:00")
            self.end_edit.setText(dur_text)
            self.status_lbl.setText(f"Файл ачаалагдлаа: {path.name}")
            self._update_codec_hint()
        else:
            self.lbl_duration.setText("—")
            self.lbl_resolution.setText("—")
            self.lbl_codecs.setText("—")
            err = meta.get("error") or "Мэдээлэл уншиж чадсангүй."
            self.codec_hint_lbl.setText(err)
            self.codec_hint_lbl.setStyleSheet(f"color:{RED};font-size:12px;background:transparent;")
            self.status_lbl.setText(err)

    def _update_codec_hint(self):
        if not self.media_info.get("ok"):
            return
        vcodec = self.media_info.get("vcodec", "")
        acodec = self.media_info.get("acodec", "")
        compat = is_premiere_compatible_codecs(vcodec, acodec)
        mode = self._selected_mode()
        if compat:
            self.codec_hint_lbl.setText(
                f"Кодек: {vcodec}/{acodec} — Бүх монтаж програмд шууд тохиромжтой (Lossless хурдан хайчлалт болон шууд монтаж хийх боломжтой)."
            )
            self.codec_hint_lbl.setStyleSheet(f"color:{GREEN};font-size:12px;background:transparent;")
        else:
            extra = (
                " Анхаар: '-c copy' нь кодекийг хэвээр үлдээнэ; монтаж програмд гацахгүй оруулах бол 'Стандарт H.264 (MP4)' сонгоно уу."
                if mode in (MODE_TRIM_COPY, MODE_REMUX_MP4)
                else " Гацалтгүй монтаж хийхийн тулд 'Стандарт H.264 (MP4)' горимыг ашиглахыг зөвлөж байна."
            )
            self.codec_hint_lbl.setText(f"Кодек: {vcodec}/{acodec} — Стандарт H.264 биш байна.{extra}")
            self.codec_hint_lbl.setStyleSheet(f"color:{ORANGE};font-size:12px;background:transparent;")

    def _show_warn(self, title: str, content: str):
        InfoBar.warning(
            title=title,
            content=content,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=self.window() or self,
        )

    def _on_start_clicked(self):
        if self._worker is not None and self._worker.isRunning():
            return
        if self.current_file is None or not self.current_file.exists():
            self._show_warn("Файл сонгоогүй байна", "Эхлээд видео файлаа сонгоно уу.")
            return

        ffmpeg_exe = find_ffmpeg_exe()
        if not ffmpeg_exe:
            self._show_warn("FFmpeg олдсонгүй", "bin/ffmpeg.exe файлыг шалгана уу.")
            return

        mode = self._selected_mode()
        scale_w, scale_h, bad_custom = self._selected_resolution_dims()
        if mode != MODE_MP3_320 and bad_custom:
            self._show_warn(
                "Нягтрал буруу байна",
                "Custom өргөн ба өндрийг 64–7680 / 64–4320 хоорондох бүхэл тоогоор оруулна уу (ж.нь 1280 x 720).",
            )
            return

        trim_enabled = not self.chk_full_video.isChecked()
        full_dur = float(self.media_info.get("duration_sec") or 0.0)
        start_tc = self.start_edit.text().strip()
        end_tc = self.end_edit.text().strip()

        if trim_enabled:
            start_sec = parse_timecode(start_tc)
            end_sec = parse_timecode(end_tc)
            if start_sec is None or end_sec is None:
                self._show_warn("Цагийн формат буруу", "Цагийг HH:MM:SS (жишээ: 00:01:30) хэлбэрээр оруулна уу.")
                return
            if end_sec <= start_sec:
                self._show_warn("Хугацаа буруу", "Дуусах цаг нь эхлэх цагаас их байх ёстой.")
                return
            if full_dur > 0 and start_sec >= full_dur:
                self._show_warn("Хугацаа хэтэрсэн", "Эхлэх цаг нь видеоны нийт уртаас хэтэрсэн байна.")
                return
            target_dur = end_sec - start_sec
            start_tc = format_timecode(start_sec)
            end_tc = format_timecode(end_sec)
        else:
            target_dur = full_dur if full_dur > 0 else 1.0

        target_out_dir = self.output_dir or self.current_file.parent
        use_nvenc = (
            self._nvenc_supported
            and self.chk_nvenc.isEnabled()
            and self.chk_nvenc.isChecked()
            and mode != MODE_MP3_320
        )
        reencodes = mode == MODE_PREMIERE_H264 or bool(scale_w and scale_h and mode != MODE_MP3_320)

        cmd, out_path = build_ffmpeg_command(
            ffmpeg_exe=ffmpeg_exe,
            input_path=self.current_file,
            mode=mode,
            trim_enabled=trim_enabled,
            start_tc=start_tc,
            end_tc=end_tc,
            scale_width=scale_w if mode != MODE_MP3_320 else None,
            scale_height=scale_h if mode != MODE_MP3_320 else None,
            output_dir=target_out_dir,
            use_nvenc=use_nvenc and reencodes,
        )

        fallback_cmd = None
        if use_nvenc and reencodes:
            fallback_cmd, _ = build_ffmpeg_command(
                ffmpeg_exe=ffmpeg_exe,
                input_path=self.current_file,
                mode=mode,
                trim_enabled=trim_enabled,
                start_tc=start_tc,
                end_tc=end_tc,
                output_path=out_path,
                scale_width=scale_w if mode != MODE_MP3_320 else None,
                scale_height=scale_h if mode != MODE_MP3_320 else None,
                output_dir=target_out_dir,
                use_nvenc=False,
            )

        self.last_output_path = None
        self.btn_open_folder.setEnabled(False)
        self.btn_start.setEnabled(False)
        self.btn_pick_file.setEnabled(False)
        self.btn_pick_output.setEnabled(False)
        self.btn_cancel.setVisible(True)
        self.progress_bar.setValue(0)
        self.pct_lbl.setText("0%")
        self.status_lbl.setText(f"Эхэлж байна: {out_path.name}")

        self._worker = FFmpegWorkerThread(cmd, out_path, target_dur, fallback_cmd=fallback_cmd, parent=self)
        self._worker.progress.connect(self._on_worker_progress)
        self._worker.status_text.connect(self.status_lbl.setText)
        self._worker.completed.connect(self._on_worker_completed)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _on_cancel_clicked(self):
        if self._worker is not None and self._worker.isRunning():
            self.status_lbl.setText("Цуцалж байна...")
            self._worker.cancel()

    def _on_worker_progress(self, pct: int):
        self.progress_bar.setValue(pct)
        self.pct_lbl.setText(f"{pct}%")

    def _on_worker_completed(self, output_str: str):
        self.last_output_path = Path(output_str)
        self.progress_bar.setValue(100)
        self.pct_lbl.setText("100%")
        self.btn_open_folder.setEnabled(True)
        self._refresh_disk_space()
        InfoBar.success(
            title="Амжилттай дууслаа",
            content=f"Хадгалагдсан: {self.last_output_path.name}",
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4500,
            parent=self.window() or self,
        )

    def _on_worker_failed(self, err: str):
        self.status_lbl.setText(f"Алдаа: {err[:120]}")
        InfoBar.error(
            title="Боловсруулалт амжилтгүй",
            content=err[:220],
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=5000,
            parent=self.window() or self,
        )

    def _on_worker_finished(self):
        self.btn_start.setEnabled(True)
        self.btn_pick_file.setEnabled(True)
        self.btn_pick_output.setEnabled(True)
        self.btn_cancel.setVisible(False)

    def _on_open_output_folder(self):
        if self.last_output_path and self.last_output_path.exists():
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", str(self.last_output_path)])
            else:
                subprocess.Popen(["xdg-open", str(self.last_output_path.parent)])
            return
        folder = self.output_dir or (self.current_file.parent if self.current_file else None)
        if folder and folder.exists():
            if sys.platform == "win32":
                subprocess.Popen(["explorer", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])

    def shutdown(self):
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)
