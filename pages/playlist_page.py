import logging
from pathlib import Path
from typing import Optional
import weakref
import shiboken6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QFileDialog
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    ToolButton,
)
from ui.theme import CYAN, FONT_UI, GREEN, MUTED, ORANGE, RED
from widgets.neon_widgets import FastScrollArea, NeonCard
from core.engines.ytdlp_engine import normalize_input_url
from core.models import DownloadStatus, DownloadTask
from core.paths import check_low_disk_space
from app.task_manager import TaskManager

logger = logging.getLogger("B1noApp")


_CODEC_LABELS = {
    "auto": "Auto",
    "h264": "H.264",
    "vp9": "VP9",
    "av1": "AV1",
}


class _PlaylistRow:
    __slots__ = ("card", "checkbox", "btn_probe", "spec_lbl", "status_lbl", "dur_lbl", "video", "task_id")

    def __init__(
        self,
        card: CardWidget,
        checkbox: CheckBox,
        btn_probe: ToolButton,
        spec_lbl: CaptionLabel,
        status_lbl: CaptionLabel,
        dur_lbl: CaptionLabel,
        video: dict,
    ):
        self.card = card
        self.checkbox = checkbox
        self.btn_probe = btn_probe
        self.spec_lbl = spec_lbl
        self.status_lbl = status_lbl
        self.dur_lbl = dur_lbl
        self.video = video
        self.task_id: str | None = None


class PlaylistPage(QWidget):
    CHUNK_SIZE = 25

    def __init__(self, task_manager: TaskManager):
        super().__init__()
        self.task_manager = task_manager
        self.save_dir = self.task_manager.db.get_setting("save_dir", str(Path.home() / "Downloads"))
        self._alive = True
        self._syncing_combos = False
        self._suppress_selection_signal = False
        self._batch_ui_dirty = False
        self._sample_streams: list[dict] = []
        self._all_videos: list[dict] = []
        self._selected_indices: set[int] = set()
        self.rows: list[_PlaylistRow] = []
        self._row_by_key: dict[str, _PlaylistRow] = {}
        self._row_by_index: dict[int, _PlaylistRow] = {}
        self._task_row_map: dict[str, _PlaylistRow] = {}
        self._task_video_map: dict[str, dict] = {}
        self._batch_tasks: dict[str, DownloadTask] = {}
        self._batch_statuses: dict[str, DownloadStatus] = {}
        self._active_progress_map: dict[str, tuple[int, str, float, str]] = {}
        self._render_queue: list[dict] = []
        self._render_gen: int = 0
        self.playlist_title = "Playlist"
        self.playlist_platform = "YOUTUBE"

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_next_chunk)

        self._build()
        self.task_manager.playlist_loaded.connect(self._on_playlist_loaded)
        self.task_manager.playlist_probe_finished.connect(self._on_playlist_probe_finished)
        self.task_manager.task_updated.connect(self._on_task_updated)

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        top = NeonCard(12, glow=True)
        tl = QVBoxLayout(top)
        tl.setContentsMargins(18, 14, 18, 14)
        tl.setSpacing(9)

        hdr = CaptionLabel("PLAYLIST DOWNLOADER")
        hdr.setStyleSheet(
            f"color:{CYAN};font-family:'{FONT_UI}';font-size:11px;font-weight:700;"
            f"letter-spacing:1.2px;background:transparent;"
        )
        tl.addWidget(hdr)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        self.url_input = LineEdit()
        self.url_input.setPlaceholderText(
            "YouTube Playlist, Channel (@handle, /videos, /streams) эсвэл жагсаалтын URL оруулна уу..."
        )
        self.url_input.setClearButtonEnabled(True)
        self.url_input.setFixedHeight(38)

        self.btn_paste = PushButton(FIF.PASTE, "PASTE")
        self.btn_paste.setCursor(Qt.PointingHandCursor)
        self.btn_paste.setFixedHeight(38)

        self.btn_load = PrimaryPushButton(FIF.SYNC, "LOAD PLAYLIST")
        self.btn_load.setCursor(Qt.PointingHandCursor)
        self.btn_load.setFixedHeight(38)

        row1.addWidget(self.url_input, 1)
        row1.addWidget(self.btn_paste)
        row1.addWidget(self.btn_load)
        tl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)

        self.btn_all = PushButton(FIF.ACCEPT, "Select All")
        self.btn_none = PushButton(FIF.CANCEL, "Deselect All")
        self.btn_folder = PushButton(FIF.FOLDER, self.save_dir)
        self.btn_stop = PushButton(FIF.CLOSE, "Зогсоох")
        self.btn_stop.setVisible(False)
        for b in (self.btn_all, self.btn_none, self.btn_folder, self.btn_stop):
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(34)

        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["BEST", "2160p", "1440p", "1080p", "720p", "480p", "360p", "MP3 HQ", "MP3"])
        self.fmt_combo.setFixedHeight(34)
        self.fmt_combo.setMinimumWidth(98)

        self.codec_combo = ComboBox()
        self.codec_combo.addItem("Кодек: Auto", userData="auto")
        self.codec_combo.addItem("Кодек: H.264", userData="h264")
        self.codec_combo.addItem("Кодек: VP9", userData="vp9")
        self.codec_combo.addItem("Кодек: AV1", userData="av1")
        self.codec_combo.setFixedHeight(34)
        self.codec_combo.setMinimumWidth(142)
        self.codec_combo.setToolTip(
            "H.264: Бэлэн H.264 (avc1) урсгалыг re-encode хийлгүй шууд татна; байхгүй бол AV1/VP9 руу шилжиж хурдаа хадгална."
        )

        self.conc_combo = ComboBox()
        self.conc_combo.addItems(["1 зэрэг", "2 зэрэг"])
        self.conc_combo.setFixedHeight(34)
        self.conc_combo.setMinimumWidth(98)
        self.conc_combo.setToolTip("Playlist дарааллаас нэг дор татах тоо (гацахаас сэргийлж анхдагчаар 1)")
        saved_conc = str(self.task_manager.db.get_setting("max_concurrent", "1") or "1").strip()
        self.conc_combo.setCurrentIndex(1 if saved_conc == "2" else 0)
        self.conc_combo.currentIndexChanged.connect(self._on_conc_changed)

        row2.addWidget(self.btn_all)
        row2.addWidget(self.btn_none)
        row2.addWidget(self.fmt_combo)
        row2.addWidget(self.codec_combo)
        row2.addWidget(self.conc_combo)
        row2.addWidget(self.btn_folder)
        row2.addStretch()
        row2.addWidget(self.btn_stop)
        tl.addLayout(row2)

        row_streams = QHBoxLayout()
        row_streams.setSpacing(8)
        stream_lbl = CaptionLabel("Урсгал:")
        stream_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        self.stream_preview_combo = ComboBox()
        self.stream_preview_combo.setFixedHeight(32)
        self.stream_preview_combo.setMinimumWidth(300)
        self.stream_preview_combo.addItem("Жагсаалт ачаалсны дараа урсгал харагдана", userData=None)
        self.stream_preview_combo.setEnabled(False)
        self.stream_preview_combo.currentIndexChanged.connect(self._on_stream_preview_picked)

        row_streams.addWidget(stream_lbl)
        row_streams.addWidget(self.stream_preview_combo, 1)
        tl.addLayout(row_streams)

        row3 = QHBoxLayout()
        row3.setSpacing(10)
        self.status_lbl = CaptionLabel("Бэлэн")
        self.status_lbl.setWordWrap(False)
        self.status_lbl.setFixedHeight(20)
        self.status_lbl.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:600;background:transparent;")

        self.selected_badge = CaptionLabel("")
        self.selected_badge.setAlignment(Qt.AlignCenter)
        self.selected_badge.setStyleSheet(
            f"background: rgba(76, 194, 255, 22);color:{CYAN};"
            f"border: 1px solid rgba(76, 194, 255, 85);border-radius: 6px;"
            f"padding: 3px 10px;font-size: 11px;font-weight: 700;"
        )
        self.selected_badge.setVisible(False)

        self.batch_bar = ProgressBar()
        self.batch_bar.setRange(0, 100)
        self.batch_bar.setValue(0)
        self.batch_bar.setFixedWidth(220)
        self.batch_bar.setVisible(False)

        row3.addWidget(self.status_lbl, 1)
        row3.addWidget(self.selected_badge)
        row3.addWidget(self.batch_bar)
        tl.addLayout(row3)
        root.addWidget(top)

        self.scroll_area = FastScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        self.list_container = QWidget()
        self.list_container.setStyleSheet("background:transparent;")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 6, 0)
        self.list_layout.setSpacing(6)
        self.list_layout.addStretch()
        self.scroll_area.setWidget(self.list_container)
        root.addWidget(self.scroll_area, 1)

        self.btn_download = PrimaryPushButton(FIF.DOWNLOAD, "DOWNLOAD SELECTED VIDEOS (0)")
        self.btn_download.setFixedHeight(44)
        self.btn_download.setCursor(Qt.PointingHandCursor)
        self.btn_download.setEnabled(False)
        root.addWidget(self.btn_download)

        self.btn_paste.clicked.connect(self._on_paste)
        self.btn_load.clicked.connect(self._on_load)
        self.btn_all.clicked.connect(lambda: self._toggle_all(True))
        self.btn_none.clicked.connect(lambda: self._toggle_all(False))
        self.btn_folder.clicked.connect(self._on_browse)
        self.btn_stop.clicked.connect(self._on_stop_batch)
        self.btn_download.clicked.connect(self._on_download_selected)
        self.fmt_combo.currentIndexChanged.connect(self._on_format_or_codec_changed)
        self.codec_combo.currentIndexChanged.connect(self._on_format_or_codec_changed)

    def hideEvent(self, event):
        self._render_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_alive", False):
            return
        if self._batch_ui_dirty:
            self._batch_ui_dirty = False
            self._sync_visible_batch_rows()
        if self._render_queue and not self._render_timer.isActive():
            self._render_timer.start(16)

    def closeEvent(self, event):
        self._alive = False
        self._render_timer.stop()
        self._clear_rows()
        for sig, slot in (
            (self.task_manager.playlist_loaded, self._on_playlist_loaded),
            (self.task_manager.playlist_probe_finished, self._on_playlist_probe_finished),
            (self.task_manager.task_updated, self._on_task_updated),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        super().closeEvent(event)

    def _selected_video_codec(self) -> str:
        if self.fmt_combo.currentText() in ("MP3", "MP3 HQ"):
            return "auto"
        return str(self.codec_combo.currentData() or "auto").strip().lower()

    def _on_format_or_codec_changed(self, _index: int = 0):
        fmt = self.fmt_combo.currentText()
        is_audio = fmt in ("MP3", "MP3 HQ")
        self.codec_combo.setEnabled(not is_audio)
        if not self._syncing_combos:
            self._refresh_stream_preview_combo()
        self._refresh_unstarted_row_specs()

    def _on_stream_preview_picked(self, _index: int = 0):
        if self._syncing_combos:
            return
        st = self.stream_preview_combo.currentData()
        if not isinstance(st, dict):
            return
        self._syncing_combos = True
        try:
            tier = int(st.get("tier") or 0)
            if tier > 0:
                target_fmt = f"{tier}p"
                if self.fmt_combo.findText(target_fmt) >= 0:
                    self.fmt_combo.setCurrentText(target_fmt)
            fam = str(st.get("vcodec") or "").lower()
            idx = self.codec_combo.findData(fam if fam in ("h264", "vp9", "av1") else "auto")
            if idx >= 0:
                self.codec_combo.setCurrentIndex(idx)
            self.codec_combo.setEnabled(self.fmt_combo.currentText() not in ("MP3", "MP3 HQ"))
        finally:
            self._syncing_combos = False
        self._refresh_unstarted_row_specs()

    @staticmethod
    def _compact_stream_label(st: dict) -> str:
        tier = int(st.get("tier") or 0)
        height = int(st.get("height") or 0)
        res_s = f"{tier}p" if tier > 0 else (f"{height}p" if height > 0 else "")
        fam = str(st.get("vcodec") or "").lower()
        vc_s = _CODEC_LABELS.get(fam, fam.upper() if fam else "")
        fps = int(st.get("fps") or 0)
        fps_s = f"{fps}fps" if fps > 0 else ""
        br = float(st.get("tbr_kbps") or 0.0)
        br_s = f"{br / 1000:.1f}Mbps" if br >= 1000 else (f"{int(round(br))}Kbps" if br > 0 else "")
        parts = [p for p in (res_s, vc_s, fps_s, br_s) if p]
        return " · ".join(parts) if parts else str(st.get("label") or "")

    def _refresh_stream_preview_combo(self):
        self._syncing_combos = True
        try:
            self.stream_preview_combo.clear()
            fmt = self.fmt_combo.currentText()
            vc = self._selected_video_codec()
            if fmt in ("MP3", "MP3 HQ"):
                self.stream_preview_combo.addItem(f"Аудио: {fmt}", userData=None)
                self.stream_preview_combo.setEnabled(False)
                return

            if not self._sample_streams:
                self.stream_preview_combo.addItem(
                    f"{fmt} · {_CODEC_LABELS.get(vc, 'Auto')} (шалгаж байна...)",
                    userData=None,
                )
                self.stream_preview_combo.setEnabled(False)
                return

            filtered = list(self._sample_streams)
            if fmt.endswith("p"):
                try:
                    target_h = int(fmt[:-1])
                except ValueError:
                    target_h = 0
                if target_h > 0:
                    same_tier = [s for s in filtered if int(s.get("tier") or 0) == target_h]
                    if same_tier:
                        filtered = same_tier
            if vc in ("h264", "vp9", "av1"):
                same_vc = [s for s in filtered if str(s.get("vcodec") or "").lower() == vc]
                if same_vc:
                    filtered = same_vc

            deduped_items: list[tuple[str, dict]] = []
            seen_labels: set[str] = set()
            for s in filtered:
                lbl = self._compact_stream_label(s)
                if not lbl or lbl in seen_labels:
                    continue
                seen_labels.add(lbl)
                deduped_items.append((lbl, s))

            summary_lbl = f"{fmt} · {_CODEC_LABELS.get(vc, 'Auto')} ({len(deduped_items)})"
            self.stream_preview_combo.addItem(summary_lbl, userData=None)
            for lbl, s in deduped_items[:20]:
                self.stream_preview_combo.addItem(lbl, userData=s)
            self.stream_preview_combo.setEnabled(True)
        finally:
            self._syncing_combos = False

    def _format_row_spec_text(self, row: _PlaylistRow) -> tuple[str, str]:
        fmt = self.fmt_combo.currentText()
        vc = self._selected_video_codec()
        if fmt in ("MP3", "MP3 HQ"):
            return fmt, f"Аудио формат: {fmt}"

        probed = row.video.get("probed_streams")
        streams = (
            probed
            if isinstance(probed, list) and probed
            else (self._sample_streams if int(row.video.get("index") or 0) == 1 and self._sample_streams else None)
        )
        if streams is not None:
            matched = self._match_best_stream(streams, fmt, vc)
            if matched is not None:
                m_tier = f"{matched['tier']}p" if matched.get("tier") else fmt
                m_vc = _CODEC_LABELS.get(str(matched.get("vcodec") or "").lower(), str(matched.get("vcodec") or "").upper())
                m_fps = f"{matched['fps']}fps" if matched.get("fps") else ""
                m_br = (
                    f"{matched['tbr_kbps'] / 1000:.1f}Mbps"
                    if float(matched.get("tbr_kbps") or 0) >= 1000
                    else (f"{int(round(matched['tbr_kbps']))}Kbps" if float(matched.get("tbr_kbps") or 0) > 0 else "")
                )
                fallback_note = " (fallback)" if (vc == "h264" and matched.get("vcodec") != "h264") else ""
                parts = [p for p in (m_tier, f"{m_vc}{fallback_note}", m_fps, m_br) if p]
                tip_lines = [self._compact_stream_label(s) for s in streams[:8]]
                return " · ".join(parts), "\n".join(p for p in tip_lines if p)

        return f"{fmt} · {_CODEC_LABELS.get(vc, 'Auto')}", "Энэ видеоны урсгал/bitrate-ийг шалгах бол 🔍 дарна уу"

    @staticmethod
    def _match_best_stream(streams: list[dict], fmt: str, vc: str) -> dict | None:
        if not streams:
            return None
        candidates = list(streams)
        if fmt.endswith("p"):
            try:
                th = int(fmt[:-1])
            except ValueError:
                th = 0
            if th > 0:
                exact = [s for s in candidates if int(s.get("tier") or 0) == th]
                if exact:
                    candidates = exact
                else:
                    le = [s for s in candidates if int(s.get("height") or 0) <= th]
                    if le:
                        candidates = le
        if vc in ("h264", "vp9", "av1"):
            vc_match = [s for s in candidates if str(s.get("vcodec") or "").lower() == vc]
            if vc_match:
                return vc_match[0]
        return candidates[0]

    def _refresh_unstarted_row_specs(self):
        for row in self.rows:
            if row.task_id is None and shiboken6.isValid(row.spec_lbl):
                txt, tip = self._format_row_spec_text(row)
                row.spec_lbl.setText(txt)
                row.spec_lbl.setToolTip(tip)

    def _on_conc_changed(self, index: int):
        conc = 2 if index == 1 else 1
        self.task_manager.db.set_setting("max_concurrent", str(conc))
        self.task_manager.set_max_concurrent(conc)

    def _on_paste(self):
        t = QGuiApplication.clipboard().text().strip()
        if t:
            self.url_input.setText(t)

    def _on_browse(self):
        f = QFileDialog.getExistingDirectory(self, "Save Folder", self.save_dir)
        if f:
            self.save_dir = f
            self.btn_folder.setText(self.save_dir)

    def _on_load(self):
        url = normalize_input_url(self.url_input.text())
        if not url:
            self.status_lbl.setText("Playlist эсвэл сувгийн URL оруулна уу!")
            return
        self.url_input.setText(url)
        self.btn_load.setEnabled(False)
        self.btn_load.setText("LOADING...")
        self.status_lbl.setText("Жагсаалтыг татаж байна...")
        self.task_manager.load_playlist(url)

    @staticmethod
    def _clear_focus_if_inside(widget: QWidget | None):
        if widget is None or not shiboken6.isValid(widget):
            return
        focused = QApplication.focusWidget()
        if focused is not None and (focused is widget or widget.isAncestorOf(focused)):
            focused.clearFocus()

    def _clear_rows(self):
        self._render_timer.stop()
        self._render_gen += 1
        self._render_queue.clear()
        self._all_videos.clear()
        self._selected_indices.clear()
        self._sample_streams.clear()
        self.rows.clear()
        self._row_by_key.clear()
        self._row_by_index.clear()
        self._task_row_map.clear()
        self._task_video_map.clear()
        self._batch_tasks.clear()
        self._batch_statuses.clear()
        self._active_progress_map.clear()
        self.batch_bar.setVisible(False)
        self.btn_stop.setVisible(False)
        self._refresh_stream_preview_combo()
        self._update_selected_counter()

        self._clear_focus_if_inside(self.list_container)
        self.list_container.setUpdatesEnabled(False)
        try:
            while self.list_layout.count() > 1:
                item = self.list_layout.takeAt(0)
                w = item.widget()
                if w and shiboken6.isValid(w):
                    try:
                        self._clear_focus_if_inside(w)
                        w.blockSignals(True)
                        w.hide()
                        w.setParent(None)
                        w.deleteLater()
                    except RuntimeError:
                        pass
            self.list_layout.activate()
        finally:
            self.list_container.setUpdatesEnabled(True)
        try:
            self.scroll_area.verticalScrollBar().setValue(0)
        except RuntimeError:
            pass

    def _create_playlist_row(self, v: dict) -> _PlaylistRow:
        card = CardWidget()
        card.setBorderRadius(8)
        card.setClickEnabled(False)
        card.setFixedHeight(44)
        cl = QHBoxLayout(card)
        cl.setContentsMargins(14, 7, 14, 7)
        cl.setSpacing(10)

        v_idx = int(v.get("index") or 0)
        raw_t = str(v.get("title") or "").strip()
        short_t = raw_t if len(raw_t) <= 58 else raw_t[:55] + "..."
        cb = CheckBox(f"#{v_idx:02d}  {short_t}")
        cb.setToolTip(f"{raw_t}\n{v['url']}")
        is_checked = v_idx in self._selected_indices if self._all_videos else bool(v.get("_checked", True))
        cb.setChecked(is_checked)

        btn_probe = ToolButton(FIF.SEARCH, card)
        btn_probe.setFixedSize(26, 26)
        btn_probe.setCursor(Qt.PointingHandCursor)
        btn_probe.setToolTip("Энэ видеоны боломжит нягтаршил, кодек (H.264/VP9/AV1), fps, bitrate шалгах")

        spec_lbl = CaptionLabel("")
        spec_lbl.setStyleSheet(f"color:{MUTED};font-size:11px;font-weight:600;background:transparent;")
        spec_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        spec_lbl.setMinimumWidth(145)

        status_lbl = CaptionLabel("")
        status_lbl.setStyleSheet(f"color:{MUTED};font-size:12px;font-weight:600;background:transparent;")
        status_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        status_lbl.setVisible(False)

        dur = CaptionLabel(v["duration"])
        dur.setStyleSheet(f"color:{CYAN};font-size:12px;font-weight:700;background:transparent;")
        dur.setMinimumWidth(46)
        dur.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        cl.addWidget(cb, 1)
        cl.addWidget(btn_probe)
        cl.addWidget(spec_lbl)
        cl.addWidget(status_lbl)
        cl.addWidget(dur)

        row = _PlaylistRow(
            card=card,
            checkbox=cb,
            btn_probe=btn_probe,
            spec_lbl=spec_lbl,
            status_lbl=status_lbl,
            dur_lbl=dur,
            video=v,
        )
        row_key = f"row:{self._render_gen}:{v_idx}"
        self._row_by_key[row_key] = row
        self._row_by_index[v_idx] = row
        self_ref = weakref.ref(self)
        target_url = str(v.get("url") or "")
        btn_probe.clicked.connect(lambda _=False, sr=self_ref, rk=row_key, u=target_url: PlaylistPage._trigger_row_probe(sr, rk, u))
        cb.stateChanged.connect(lambda state=0, sr=self_ref, idx=v_idx: PlaylistPage._on_row_checkbox_changed(sr, idx, state))

        spec_txt, spec_tip = self._format_row_spec_text(row)
        spec_lbl.setText(spec_txt)
        spec_lbl.setToolTip(spec_tip)

        tid = str(v.get("_task_id") or "")
        if tid:
            row.task_id = tid
            self._task_row_map[tid] = row
            cached_task = self._batch_tasks.get(tid)
            if cached_task is not None:
                self._sync_row_from_task(row, cached_task)

        self.rows.append(row)
        insert_pos = max(0, self.list_layout.count() - 1)
        self.list_layout.insertWidget(insert_pos, card)
        return row

    @staticmethod
    def _trigger_row_probe(self_ref: weakref.ref, row_key: str, url: str):
        page = self_ref()
        if page is None or not getattr(page, "_alive", False) or not shiboken6.isValid(page):
            return
        row = page._row_by_key.get(row_key)
        if row is not None and shiboken6.isValid(row.spec_lbl):
            row.spec_lbl.setText("Шалгаж байна...")
        page.task_manager.probe_playlist_video(url, row_key)

    @staticmethod
    def _format_playlist_load_summary(title: str, active_count: int, stats: Optional[dict]) -> tuple[str, str, bool]:
        st = stats if isinstance(stats, dict) else {}
        raw_t = str(title or "Playlist").strip()
        short_title = raw_t if len(raw_t) <= 42 else raw_t[:39] + "..."
        base_total = int(
            st.get("expected_total")
            or st.get("reported_total")
            or st.get("raw_count")
            or active_count
        )
        unavail = int(st.get("skipped_unavailable") or 0)
        no_url = int(st.get("skipped_no_url") or 0)
        dup = int(st.get("skipped_duplicate") or 0)
        unret = int(st.get("unreturned_count") or 0)
        is_mix = bool(st.get("is_mix_radio"))
        capped = bool(st.get("capped_by_limit"))
        limit_val = int(st.get("playlist_limit") or 300)

        reasons: list[str] = []
        if unavail > 0:
            reasons.append(f"{unavail} боломжгүй/устгагдсан")
        if no_url > 0:
            reasons.append(f"{no_url} URL-гүй")
        if dup > 0:
            reasons.append(f"{dup} давхардсан")
        if unret > 0:
            reasons.append(f"{unret} хязгаарлагдсан/ирээгүй")
        if capped:
            reasons.append(f"хязгаар {limit_val}")
        if is_mix:
            reasons.append("Mix/Radio")

        filtered_total = unavail + no_url + dup + unret
        has_reduction = base_total > active_count or filtered_total > 0 or capped
        if (base_total > active_count or filtered_total > 0) and reasons:
            reason_str = ", ".join(reasons)
            status_text = f"{short_title} — {base_total}-аас {active_count} үлдлээ ({reason_str})"
            notice_text = f"{base_total} бичлэгээс {active_count} идэвхтэй үлдлээ ({reason_str})."
            return status_text, notice_text, True
        if reasons:
            reason_str = ", ".join(reasons)
            status_text = f"{short_title} — {active_count} видео ({reason_str})"
            notice_text = f"Нийт {active_count} видео ачааллаа ({reason_str})."
            return status_text, notice_text, has_reduction
        return f"{short_title} — {active_count} видео", "", False

    def _on_playlist_loaded(self, res: dict):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        try:
            self.btn_load.setEnabled(True)
            self.btn_load.setText("LOAD PLAYLIST")
            self._clear_rows()

            if not res.get("ok"):
                self.status_lbl.setText(f"Алдаа: {res.get('error', '')[:80]}")
                return

            self.playlist_title = res.get("playlist_title") or "Playlist"
            self.playlist_platform = res.get("platform") or "YOUTUBE"
            videos = res.get("videos") or []
            stats = res.get("stats") or {}
            status_text, notice_text, is_warning = self._format_playlist_load_summary(
                self.playlist_title, len(videos), stats
            )
            self.status_lbl.setText(status_text)
            self.status_lbl.setToolTip(status_text)
            logger.info("Playlist UI loaded: %s | stats=%s", status_text, stats)

            if notice_text and self.isVisible():
                bar_fn = InfoBar.warning if is_warning else InfoBar.info
                bar_fn(
                    title="Жагсаалтын мэдээлэл",
                    content=notice_text,
                    orient=Qt.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=7000,
                    parent=self,
                )

            self._all_videos = list(videos)
            self._selected_indices = {
                int(v.get("index") or 0)
                for v in self._all_videos
                if bool(v.get("_checked", True))
            }
            self._render_queue = list(self._all_videos)
            self._update_selected_counter()
            self._render_next_chunk()

            if videos and videos[0].get("url"):
                sample_key = f"sample:{self._render_gen}"
                self.task_manager.probe_playlist_video(videos[0]["url"], sample_key)
        except RuntimeError:
            pass

    def _on_playlist_probe_finished(self, target_key: str, res: dict):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        try:
            parts = target_key.split(":")
            if len(parts) < 2 or int(parts[1]) != self._render_gen:
                return
            if not res.get("ok"):
                row = self._row_by_key.get(target_key)
                if row is not None and shiboken6.isValid(row.spec_lbl):
                    row.spec_lbl.setText("Шалгаж чадсангүй")
                return

            v_streams = list(res.get("video_streams") or [])
            if target_key.startswith("sample:"):
                self._sample_streams = v_streams
                self._refresh_stream_preview_combo()
                self._refresh_unstarted_row_specs()
                return

            row = self._row_by_key.get(target_key)
            if row is not None and shiboken6.isValid(row.spec_lbl):
                row.video["probed_streams"] = v_streams
                txt, tip = self._format_row_spec_text(row)
                row.spec_lbl.setText(txt)
                row.spec_lbl.setToolTip(tip)
        except RuntimeError:
            pass

    def _render_next_chunk(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self) or not self._render_queue or not self.isVisible():
            return
        try:
            chunk = self._render_queue[: self.CHUNK_SIZE]
            del self._render_queue[: self.CHUNK_SIZE]
            self.list_container.setUpdatesEnabled(False)
            self._suppress_selection_signal = True
            try:
                for v in chunk:
                    self._create_playlist_row(v)
                self.list_layout.activate()
                self.list_container.updateGeometry()
            finally:
                self._suppress_selection_signal = False
                self.list_container.setUpdatesEnabled(True)
            self.list_container.update()
            self.scroll_area.viewport().update()
            if self._render_queue and self.isVisible():
                self._render_timer.start(16)
        except RuntimeError:
            pass

    @staticmethod
    def _on_row_checkbox_changed(self_ref: weakref.ref, video_idx: int, state: int = 0):
        page = self_ref()
        if page is None or not getattr(page, "_alive", False) or not shiboken6.isValid(page):
            return
        if getattr(page, "_suppress_selection_signal", False):
            return
        checked = Qt.CheckState(state) == Qt.CheckState.Checked
        if checked:
            page._selected_indices.add(video_idx)
        else:
            page._selected_indices.discard(video_idx)
        row = page._row_by_index.get(video_idx)
        if row is not None:
            row.video["_checked"] = checked
        page._update_selected_counter()

    def _update_selected_counter(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        try:
            if self._all_videos:
                total_count = len(self._all_videos)
                selected_count = len(self._selected_indices)
            else:
                total_count = len(self.rows) + len(self._render_queue)
                selected_count = sum(
                    1 for r in self.rows if shiboken6.isValid(r.checkbox) and r.checkbox.isChecked()
                ) + sum(1 for v in self._render_queue if bool(v.get("_checked", True)))

            if total_count > 0:
                self.selected_badge.setText(f"Сонгогдсон: {selected_count} / {total_count}")
                self.selected_badge.setVisible(True)
            else:
                self.selected_badge.setVisible(False)

            self.btn_download.setText(f"DOWNLOAD SELECTED VIDEOS ({selected_count})")
            self.btn_download.setEnabled(selected_count > 0)
        except RuntimeError:
            pass

    def _toggle_all(self, state: bool):
        if self._all_videos:
            if state:
                self._selected_indices = {int(v.get("index") or 0) for v in self._all_videos}
            else:
                self._selected_indices.clear()
            for v in self._all_videos:
                v["_checked"] = state

        self._suppress_selection_signal = True
        try:
            for row in self.rows:
                if shiboken6.isValid(row.checkbox):
                    row.checkbox.setChecked(state)
            for v in self._render_queue:
                v["_checked"] = state
        finally:
            self._suppress_selection_signal = False
        self._update_selected_counter()

    def _on_download_selected(self):
        if self._all_videos:
            selected_videos = [
                v for v in self._all_videos if int(v.get("index") or 0) in self._selected_indices
            ]
        else:
            selected_videos = [
                r.video for r in self.rows if shiboken6.isValid(r.checkbox) and r.checkbox.isChecked()
            ] + [v for v in self._render_queue if bool(v.get("_checked", True))]

        if not selected_videos:
            self.status_lbl.setText("Татах видео сонгоно уу!")
            return

        disk_warnings = check_low_disk_space(self.save_dir, min_gb=5.0)
        if disk_warnings:
            warn_msg = " ".join(disk_warnings)
            logger.warning("Low disk space warning before playlist batch: %s", warn_msg)
            if self.isVisible():
                InfoBar.warning(
                    title="Дискний зай бага байна",
                    content=warn_msg,
                    orient=Qt.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=6500,
                    parent=self,
                )

        self._task_row_map.clear()
        self._task_video_map.clear()
        self._batch_tasks.clear()
        self._batch_statuses.clear()
        self._active_progress_map.clear()

        conc = 2 if self.conc_combo.currentIndex() == 1 else 1
        self.task_manager.set_max_concurrent(conc)

        fmt = self.fmt_combo.currentText()
        req_vcodec = self._selected_video_codec()
        tasks_to_queue: list[DownloadTask] = []
        for v in selected_videos:
            task = DownloadTask(
                url=v["url"],
                format_code=fmt,
                save_dir=self.save_dir,
                title=v["title"],
                platform=v.get("platform") or self.playlist_platform or "YOUTUBE",
                duration=v["duration"],
                resolution=fmt,
                premiere_h264=False,  # Playlist H.264 uses ready avc1 or instant VP9/AV1 fallback, never slow re-encode
                video_codec=req_vcodec,
            )
            tasks_to_queue.append(task)

        existing_ids = set(self.task_manager.active_tasks.keys())
        canonical = self.task_manager.enqueue_batch(tasks_to_queue)
        unique_queued_ids: set[str] = set()
        reused_active = 0
        for v, task in zip(selected_videos, canonical):
            v["_task_id"] = task.task_id
            self._task_video_map[task.task_id] = v
            self._batch_tasks[task.task_id] = task
            self._batch_statuses[task.task_id] = task.status
            v_idx = int(v.get("index") or 0)
            row = self._row_by_index.get(v_idx)
            if row is not None and shiboken6.isValid(row.card):
                row.task_id = task.task_id
                self._task_row_map[task.task_id] = row
                self._sync_row_from_task(row, task)
            if task.task_id in existing_ids:
                reused_active += 1
            unique_queued_ids.add(task.task_id)

        newly_queued = len(unique_queued_ids - existing_ids)
        batch_dups = max(0, len(tasks_to_queue) - len(unique_queued_ids))
        logger.info(
            "Playlist batch queued: title=%r total_videos=%d rendered_rows=%d selected=%d unique_batch=%d new=%d reused_active=%d batch_dups=%d fmt=%s codec=%s conc=%d",
            self.playlist_title,
            len(self._all_videos) or len(self.rows),
            len(self.rows),
            len(selected_videos),
            len(unique_queued_ids),
            newly_queued,
            reused_active,
            batch_dups,
            fmt,
            req_vcodec,
            conc,
        )

        self.batch_bar.setRange(0, max(1, len(unique_queued_ids)))
        self.batch_bar.setValue(0)
        self.batch_bar.setVisible(True)
        self.btn_stop.setVisible(True)
        self.btn_stop.setEnabled(True)
        self._update_batch_summary()

    def _on_stop_batch(self):
        target_ids = list(self._task_video_map.keys() or self._task_row_map.keys())
        if not target_ids:
            return
        logger.info("Playlist batch stop requested: active_tasks=%d", len(target_ids))
        self.btn_stop.setEnabled(False)
        self.task_manager.cancel_batch(target_ids)

    @staticmethod
    def _set_row_badge(row: _PlaylistRow, text: str, color: str, tip: str = ""):
        try:
            if not shiboken6.isValid(row.status_lbl):
                return
            row.status_lbl.setVisible(True)
            row.status_lbl.setStyleSheet(f"color:{color};font-size:12px;font-weight:700;background:transparent;")
            row.status_lbl.setText(text)
            if tip:
                row.status_lbl.setToolTip(tip)
        except RuntimeError:
            pass

    @staticmethod
    def _update_row_live_spec(row: _PlaylistRow, task: DownloadTask):
        try:
            if not shiboken6.isValid(row.spec_lbl):
                return
            parts = [
                p for p in (
                    task.resolution if task.resolution and task.resolution != "—" else "",
                    task.actual_vcodec,
                    task.fps if task.fps and task.fps != "—" else "",
                    task.bitrate_text,
                )
                if p
            ]
            if parts:
                row.spec_lbl.setText(" · ".join(parts))
        except RuntimeError:
            pass

    def _sync_row_from_task(self, row: _PlaylistRow, task: DownloadTask):
        if not shiboken6.isValid(row.card):
            return
        self._update_row_live_spec(row, task)
        st = task.status
        if st == DownloadStatus.QUEUED:
            self._set_row_badge(row, "Дараалалд", MUTED)
        elif st == DownloadStatus.DOWNLOADING:
            pct = float(task.progress or 0.0)
            spd = task.speed_text or "—"
            self._set_row_badge(row, f"Татаж байна {pct:.0f}%", CYAN, tip=f"{spd} • {task.eta_text}")
        elif st == DownloadStatus.MERGING:
            self._set_row_badge(row, "Merge хийж байна", ORANGE)
        elif st == DownloadStatus.PAUSED:
            self._set_row_badge(row, f"Түр зогссон {task.progress:.0f}%", ORANGE)
        elif st == DownloadStatus.COMPLETED:
            badge = f" {task.codec_badge}".rstrip() if task.codec_badge else ""
            is_fallback = "fallback" in badge.lower()
            color = ORANGE if is_fallback else GREEN
            self._set_row_badge(row, f"Дууссан ✓{badge}", color)
        elif st == DownloadStatus.FAILED:
            err_tip = (task.error_message or "Алдаа гарлаа")[:240]
            self._set_row_badge(row, "Алдаа", RED, tip=err_tip)
        elif st == DownloadStatus.CANCELLED:
            self._set_row_badge(row, "Цуцлагдсан", MUTED)

    def _sync_visible_batch_rows(self):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        try:
            self.list_container.setUpdatesEnabled(False)
            try:
                for tid, row in list(self._task_row_map.items()):
                    task = self._batch_tasks.get(tid)
                    if task is not None and shiboken6.isValid(row.card):
                        self._sync_row_from_task(row, task)
            finally:
                self.list_container.setUpdatesEnabled(True)
            self._update_batch_summary()
        except RuntimeError:
            pass

    def _on_task_updated(self, task: DownloadTask):
        if not getattr(self, "_alive", False) or not shiboken6.isValid(self):
            return
        video_meta = self._task_video_map.get(task.task_id)
        row = self._task_row_map.get(task.task_id)
        if video_meta is None and (row is None or not shiboken6.isValid(row.card)):
            return
        try:
            st = task.status
            self._batch_tasks[task.task_id] = task
            self._batch_statuses[task.task_id] = st
            v_info = video_meta if video_meta is not None else row.video
            v_idx = int(v_info.get("index") or 0)

            if st in (DownloadStatus.QUEUED, DownloadStatus.PAUSED, DownloadStatus.COMPLETED, DownloadStatus.FAILED, DownloadStatus.CANCELLED):
                self._active_progress_map.pop(task.task_id, None)
            elif st == DownloadStatus.DOWNLOADING:
                pct = float(task.progress or 0.0)
                spd = task.speed_text or "—"
                self._active_progress_map[task.task_id] = (v_idx, v_info.get("title", ""), pct, spd)
            elif st == DownloadStatus.MERGING:
                self._active_progress_map[task.task_id] = (v_idx, v_info.get("title", ""), 99.0, "Merge хийж байна...")

            if not self.isVisible():
                self._batch_ui_dirty = True
                return

            if row is not None and shiboken6.isValid(row.card):
                self._sync_row_from_task(row, task)

            self._update_batch_summary()
        except RuntimeError:
            pass

    def _update_batch_summary(self):
        total = len(self._batch_statuses)
        if total == 0:
            return
        completed = sum(1 for s in self._batch_statuses.values() if s == DownloadStatus.COMPLETED)
        failed = sum(1 for s in self._batch_statuses.values() if s == DownloadStatus.FAILED)
        cancelled = sum(1 for s in self._batch_statuses.values() if s == DownloadStatus.CANCELLED)
        pending_or_active = sum(
            1 for s in self._batch_statuses.values()
            if s in (DownloadStatus.QUEUED, DownloadStatus.DOWNLOADING, DownloadStatus.MERGING, DownloadStatus.PAUSED)
        )

        self.batch_bar.setValue(completed + failed + cancelled)

        if self._active_progress_map:
            _, cur_info = next(iter(self._active_progress_map.items()))
            idx, title, pct, spd = cur_info
            short_t = title if len(title) <= 28 else title[:25] + "..."
            msg = f"{completed} / {total} дууссан • Одоо: #{idx:02d} {short_t} {pct:.0f}% • {spd}"
            if failed > 0:
                msg += f" • {failed} алдаа"
            self.status_lbl.setText(msg)
        elif pending_or_active > 0:
            msg = f"{completed} / {total} дууссан • {pending_or_active} дараалалд"
            if failed > 0:
                msg += f" • {failed} алдаа"
            self.status_lbl.setText(msg)
        else:
            self.btn_stop.setVisible(False)
            msg = f"Дууссан: {completed} / {total}"
            if failed > 0:
                msg += f" • {failed} алдаа"
            if cancelled > 0:
                msg += f" • {cancelled} цуцлагдсан"
            self.status_lbl.setText(msg)
