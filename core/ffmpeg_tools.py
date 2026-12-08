import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QThread, Signal

from core.paths import find_ffmpeg as _find_ffmpeg_tool
from core.paths import find_ffprobe as _find_ffprobe_tool

logger = logging.getLogger("B1noApp")

PREMIERE_H264_ARGS = [
    "-c:v",
    "libx264",
    "-preset",
    "fast",
    "-crf",
    "18",
    "-pix_fmt",
    "yuv420p",
    "-c:a",
    "aac",
    "-b:a",
    "192k",
    "-movflags",
    "+faststart",
]

NVENC_H264_ARGS = [
    "-c:v",
    "h264_nvenc",
    "-preset",
    "fast",
    "-rc",
    "vbr",
    "-cq",
    "19",
    "-b:v",
    "0",
    "-pix_fmt",
    "yuv420p",
    "-c:a",
    "aac",
    "-b:a",
    "192k",
    "-movflags",
    "+faststart",
]

_NVENC_LOCK = threading.Lock()
_NVENC_CACHE: Optional[bool] = None
_NVENC_ERROR: str = ""

MODE_PREMIERE_H264 = "premiere_h264"
MODE_TRIM_COPY = "trim_copy"
MODE_REMUX_MP4 = "remux_mp4"
MODE_MP3_320 = "mp3_320"


def _no_window_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def find_ffmpeg_exe() -> Optional[str]:
    """Locate bundled bin/ffmpeg(.exe) or system ffmpeg executable."""
    return _find_ffmpeg_tool()


def find_ffprobe_exe() -> Optional[str]:
    """Locate bundled bin/ffprobe(.exe) or system ffprobe executable."""
    return _find_ffprobe_tool()


def get_nvenc_error() -> str:
    """Return the captured stderr from the last failed NVENC probe, if any."""
    with _NVENC_LOCK:
        return _NVENC_ERROR


def is_nvenc_available(force_refresh: bool = False) -> bool:
    """Test whether h264_nvenc works across legacy/modern NVIDIA drivers and cache the result."""
    global _NVENC_CACHE, _NVENC_ERROR
    with _NVENC_LOCK:
        if _NVENC_CACHE is not None and not force_refresh:
            return _NVENC_CACHE
        ffmpeg = find_ffmpeg_exe()
        if not ffmpeg:
            _NVENC_CACHE = False
            _NVENC_ERROR = "bin/ffmpeg.exe олдсонгүй."
            print(f"[B1no NVENC Check Failed] {_NVENC_ERROR}", flush=True)
            return False
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=640x360:d=0.2",
                    "-c:v",
                    "h264_nvenc",
                    "-preset",
                    "fast",
                    "-f",
                    "null",
                    "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                creationflags=_no_window_flags(),
            )
            if proc.returncode == 0:
                _NVENC_CACHE = True
                _NVENC_ERROR = ""
            else:
                err_msg = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
                _NVENC_CACHE = False
                _NVENC_ERROR = err_msg
                print(f"[B1no NVENC Check Failed rc={proc.returncode}]\n{err_msg}", flush=True)
                logger.warning("NVENC probe failed (rc=%s): %s", proc.returncode, err_msg)
        except Exception as exc:
            _NVENC_CACHE = False
            _NVENC_ERROR = str(exc)
            print(f"[B1no NVENC Check Error] {exc}", flush=True)
            logger.debug("NVENC probe failed: %s", exc)
        return _NVENC_CACHE


def format_timecode(seconds: float) -> str:
    """Format seconds as HH:MM:SS."""
    total = max(0, int(round(seconds or 0)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def parse_timecode(text: str) -> Optional[float]:
    """Parse HH:MM:SS(.ms), MM:SS(.ms), or SS(.ms) into seconds, or None if invalid."""
    raw = (text or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    if len(parts) > 3:
        return None
    try:
        vals = [float(p.strip()) for p in parts]
    except ValueError:
        return None
    if any(v < 0 for v in vals):
        return None
    if len(vals) == 1:
        return vals[0]
    if len(vals) == 2:
        m, s = vals
        if s >= 60:
            return None
        return m * 60.0 + s
    h, m, s = vals
    if m >= 60 or s >= 60:
        return None
    return h * 3600.0 + m * 60.0 + s


def is_premiere_compatible_codecs(vcodec: str, acodec: str) -> bool:
    """Return True when video is H.264 (AVC) and audio is AAC or absent."""
    vc = (vcodec or "").strip().lower()
    ac = (acodec or "").strip().lower()
    video_ok = vc.startswith(("h264", "avc1", "avc"))
    audio_ok = (not ac) or ac in ("—", "none") or ac.startswith(("aac", "mp4a"))
    return video_ok and audio_ok


def probe_media(file_path: str | Path) -> dict:
    """Inspect duration, resolution, video codec, and audio codec via ffprobe or ffmpeg."""
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return {"ok": False, "error": f"Файл олдсонгүй: {path}"}

    filesize = path.stat().st_size
    ffprobe = find_ffprobe_exe()
    if ffprobe:
        try:
            proc = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "quiet",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    str(path),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=_no_window_flags(),
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                fmt = data.get("format") or {}
                streams = data.get("streams") or []
                v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
                a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
                dur_sec = float(fmt.get("duration") or (v_stream or {}).get("duration") or 0.0)
                w = int((v_stream or {}).get("width") or 0)
                h = int((v_stream or {}).get("height") or 0)
                vcodec = str((v_stream or {}).get("codec_name") or "—").lower()
                acodec = str((a_stream or {}).get("codec_name") or "—").lower()
                return {
                    "ok": True,
                    "path": str(path),
                    "duration_sec": dur_sec,
                    "duration_text": format_timecode(dur_sec),
                    "width": w,
                    "height": h,
                    "resolution": f"{w}x{h}" if w and h else "—",
                    "vcodec": vcodec,
                    "acodec": acodec,
                    "filesize": filesize,
                    "error": "",
                }
        except Exception as exc:
            logger.debug("ffprobe failed, falling back to ffmpeg -i: %s", exc)

    ffmpeg = find_ffmpeg_exe()
    if not ffmpeg:
        return {"ok": False, "error": "bin/ffmpeg.exe олдсонгүй."}

    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_no_window_flags(),
        )
        stderr = proc.stderr or ""
        dur_sec = 0.0
        dur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
        if dur_m:
            dur_sec = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3))

        vcodec = "—"
        w, h = 0, 0
        v_m = re.search(r"Stream\s+#\d+:\d+[^\n]*?:\s*Video:\s*([^\s(,]+)(?:[^\n]*?,\s*(\d{2,5})x(\d{2,5}))?", stderr)
        if v_m:
            vcodec = v_m.group(1).strip().lower()
            if v_m.group(2) and v_m.group(3):
                w = int(v_m.group(2))
                h = int(v_m.group(3))
        if (w == 0 or h == 0) and v_m:
            line = stderr[v_m.start():stderr.find("\n", v_m.start())]
            res_m = re.search(r"(?:^|[\s,])(\d{2,5})x(\d{2,5})(?=[\s,\[])", line)
            if res_m:
                w, h = int(res_m.group(1)), int(res_m.group(2))

        acodec = "—"
        a_m = re.search(r"Stream\s+#\d+:\d+[^\n]*?:\s*Audio:\s*([^\s(,]+)", stderr)
        if a_m:
            acodec = a_m.group(1).strip().lower()

        if vcodec == "—" and acodec == "—" and dur_sec <= 0:
            return {"ok": False, "error": "Медиа мэдээлэл уншиж чадсангүй."}

        return {
            "ok": True,
            "path": str(path),
            "duration_sec": dur_sec,
            "duration_text": format_timecode(dur_sec),
            "width": w,
            "height": h,
            "resolution": f"{w}x{h}" if w and h else "—",
            "vcodec": vcodec,
            "acodec": acodec,
            "filesize": filesize,
            "error": "",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def extract_preview_frame(
    ffmpeg_exe: str,
    input_path: Path | str,
    timestamp_sec: float,
    width: int = 320,
) -> Optional[bytes]:
    """Extract a single JPEG preview frame via fast input keyframe seek without temporary files."""
    if not ffmpeg_exe:
        return None
    src = Path(input_path)
    if not src.exists() or not src.is_file():
        return None

    target_w = max(64, int(width))
    for ts in (max(0.0, float(timestamp_sec)), max(0.0, float(timestamp_sec) - 0.6)):
        cmd = [
            ffmpeg_exe,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale={target_w}:-1:flags=fast_bilinear",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "-q:v",
            "5",
            "pipe:1",
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=4,
                creationflags=_no_window_flags(),
            )
            if proc.returncode == 0 and proc.stdout:
                return bytes(proc.stdout)
        except Exception as exc:
            logger.debug("Preview frame seek failed at %.2fs (%s): %s", ts, src.name, exc)
            return None
        if float(timestamp_sec) <= 0.6:
            break
    return None


def resolve_unique_output_path(
    input_path: Path,
    tag: str,
    ext: str,
    output_dir: Optional[Path] = None,
) -> Path:
    """Create a collision-free output path inside output_dir (or input_path.parent) without overwriting source."""
    ext = ext if ext.startswith(".") else f".{ext}"
    target_dir = Path(output_dir) if output_dir else input_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    candidate = target_dir / f"{input_path.stem}_{tag}{ext}"
    idx = 1
    while candidate.exists() or candidate.resolve() == input_path.resolve():
        candidate = target_dir / f"{input_path.stem}_{tag}_{idx}{ext}"
        idx += 1
    return candidate


def build_ffmpeg_command(
    ffmpeg_exe: str,
    input_path: Path,
    mode: str,
    trim_enabled: bool = False,
    start_tc: str = "00:00:00",
    end_tc: str = "00:00:00",
    output_path: Optional[Path] = None,
    scale_width: Optional[int] = None,
    scale_height: Optional[int] = None,
    output_dir: Optional[Path] = None,
    use_nvenc: bool = False,
) -> tuple[list[str], Path]:
    """Build an ffmpeg CLI argument list and resolved output Path for ConverterPage."""
    should_scale = bool(scale_width and scale_height and mode != MODE_MP3_320)
    tag_map = {
        MODE_PREMIERE_H264: ("h264", ".mp4"),
        MODE_TRIM_COPY: (
            "trimmed",
            ".mp4" if (should_scale or input_path.suffix.lower() not in (".mp4", ".mkv", ".mov")) else input_path.suffix.lower(),
        ),
        MODE_REMUX_MP4: ("remux", ".mp4"),
        MODE_MP3_320: ("audio_320k", ".mp3"),
    }
    tag, ext = tag_map.get(mode, ("converted", ".mp4"))
    if should_scale:
        tag = f"{tag}_{scale_height}p" if tag != "h264" else f"h264_{scale_height}p"
    out_path = output_path or resolve_unique_output_path(input_path, tag, ext, output_dir=output_dir)

    cmd = [ffmpeg_exe, "-y", "-hide_banner", "-progress", "pipe:1", "-nostats"]

    if trim_enabled:
        cmd.extend(["-ss", start_tc, "-to", end_tc])

    cmd.extend(["-i", str(input_path)])

    h264_args = NVENC_H264_ARGS if use_nvenc else PREMIERE_H264_ARGS

    if should_scale:
        # Ensure even dimensions for yuv420p compatibility
        sw = scale_width if scale_width % 2 == 0 else scale_width + 1
        sh = scale_height if scale_height % 2 == 0 else scale_height + 1
        cmd.extend(["-vf", f"scale={sw}:{sh}:flags=lanczos"])
        cmd.extend(h264_args)
    elif mode == MODE_PREMIERE_H264:
        cmd.extend(h264_args)
    elif mode == MODE_TRIM_COPY:
        cmd.extend(["-c", "copy"])
        if out_path.suffix.lower() == ".mp4":
            cmd.extend(["-movflags", "+faststart"])
    elif mode == MODE_REMUX_MP4:
        cmd.extend(["-c", "copy", "-movflags", "+faststart"])
    elif mode == MODE_MP3_320:
        cmd.extend(["-vn", "-c:a", "libmp3lame", "-b:a", "320k"])
    else:
        cmd.extend(h264_args)

    cmd.append(str(out_path))
    return cmd, out_path


def parse_progress_line(line: str, target_duration_sec: float) -> Optional[int]:
    """Extract 0-100 progress percentage from an ffmpeg -progress pipe:1 line."""
    if target_duration_sec <= 0:
        return None
    s = (line or "").strip()
    if s.startswith("out_time_us="):
        val = s.split("=", 1)[1].strip()
        if val.lstrip("-").isdigit():
            secs = max(0.0, int(val) / 1_000_000.0)
            return min(99, max(0, int((secs / target_duration_sec) * 100)))
    elif s.startswith("out_time="):
        tc = parse_timecode(s.split("=", 1)[1].strip())
        if tc is not None:
            return min(99, max(0, int((tc / target_duration_sec) * 100)))
    elif s == "progress=end":
        return 100
    return None


def _run_ffmpeg_transcode(
    cmd: list[str],
    temp_out: Path,
    dur_sec: float,
    progress_cb: Optional[Callable[[int], None]] = None,
    should_abort: Optional[Callable[[], Optional[str]]] = None,
) -> None:
    """Execute an ffmpeg transcode command synchronously with progress & abort callbacks."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_no_window_flags(),
    )
    last_lines: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        if should_abort is not None:
            ctrl = should_abort()
            if ctrl in ("CANCEL", "PAUSE"):
                proc.terminate()
                proc.wait(timeout=3)
                temp_out.unlink(missing_ok=True)
                raise InterruptedError(ctrl)
        stripped = line.strip()
        if stripped:
            last_lines.append(stripped)
            if len(last_lines) > 15:
                last_lines.pop(0)
        pct = parse_progress_line(stripped, dur_sec)
        if pct is not None and progress_cb is not None:
            progress_cb(pct)
    rc = proc.wait()
    if rc != 0 or not temp_out.exists():
        raise RuntimeError("FFmpeg H.264 хөрвүүлэлт амжилтгүй: " + " | ".join(last_lines[-4:]))


def transcode_to_premiere_h264(
    input_path: Path,
    progress_cb: Optional[Callable[[int], None]] = None,
    should_abort: Optional[Callable[[], Optional[str]]] = None,
    use_nvenc: Optional[bool] = None,
) -> Path:
    """Transcode a non-H.264/non-AAC video into standard H.264 + AAC MP4 (NVENC + CPU fallback)."""
    ffmpeg = find_ffmpeg_exe()
    if not ffmpeg:
        raise RuntimeError("bin/ffmpeg.exe олдсонгүй тул H.264 рүү хөрвүүлж чадсангүй.")

    meta = probe_media(input_path)
    dur_sec = float(meta.get("duration_sec") or 0.0)
    temp_out = input_path.with_name(f"{input_path.stem}.premiere_tmp.mp4")
    final_mp4 = input_path.with_suffix(".mp4")

    try_nvenc = is_nvenc_available() if use_nvenc is None else bool(use_nvenc)
    strategies = [NVENC_H264_ARGS, PREMIERE_H264_ARGS] if try_nvenc else [PREMIERE_H264_ARGS]

    try:
        for idx, codec_args in enumerate(strategies):
            temp_out.unlink(missing_ok=True)
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-progress",
                "pipe:1",
                "-nostats",
                "-i",
                str(input_path),
                *codec_args,
                str(temp_out),
            ]
            try:
                _run_ffmpeg_transcode(cmd, temp_out, dur_sec, progress_cb=progress_cb, should_abort=should_abort)
                break
            except InterruptedError:
                raise
            except RuntimeError as exc:
                if idx == 0 and len(strategies) > 1:
                    logger.warning("NVENC transcode failed (%s), falling back to CPU libx264", exc)
                    if progress_cb is not None:
                        progress_cb(0)
                    continue
                raise

        os.replace(temp_out, final_mp4)
        if input_path.resolve() != final_mp4.resolve() and input_path.exists():
            input_path.unlink(missing_ok=True)
        if progress_cb is not None:
            progress_cb(100)
        return final_mp4
    except Exception:
        if temp_out.exists():
            temp_out.unlink(missing_ok=True)
        raise


class FFmpegWorkerThread(QThread):
    """Background worker executing ffmpeg convert/trim with real-time percentage and CPU fallback."""

    progress = Signal(int)
    status_text = Signal(str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        cmd: list[str],
        output_path: Path,
        target_duration_sec: float,
        fallback_cmd: Optional[list[str]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.cmd = cmd
        self.output_path = Path(output_path)
        self.target_duration_sec = max(0.1, float(target_duration_sec or 0.0))
        self.fallback_cmd = fallback_cmd
        self._cancelled = False
        self._proc: Optional[subprocess.Popen] = None

    def cancel(self):
        self._cancelled = True
        self.requestInterruption()
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass

    def _run_once(self, cmd: list[str], prefix_label: str) -> tuple[int, list[str]]:
        last_lines: list[str] = []
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_no_window_flags(),
        )
        assert self._proc.stdout is not None
        last_pct = -1
        for line in self._proc.stdout:
            if self._cancelled or self.isInterruptionRequested():
                self.cancel()
                break
            stripped = line.strip()
            if stripped:
                last_lines.append(stripped)
                if len(last_lines) > 20:
                    last_lines.pop(0)
            pct = parse_progress_line(stripped, self.target_duration_sec)
            if pct is not None and pct != last_pct:
                last_pct = pct
                self.progress.emit(pct)
                self.status_text.emit(f"{prefix_label} {pct}%")
        rc = self._proc.wait()
        return rc, last_lines

    def run(self):
        try:
            self.status_text.emit("Боловсруулж байна... 0%")
            rc, last_lines = self._run_once(self.cmd, "Боловсруулж байна...")

            if self._cancelled or self.isInterruptionRequested():
                self.output_path.unlink(missing_ok=True)
                self.failed.emit("Хэрэглэгч үйлдлийг цуцаллаа.")
                return

            if (rc != 0 or not self.output_path.exists()) and self.fallback_cmd:
                logger.warning("Primary ffmpeg (NVENC) failed rc=%s, falling back to CPU libx264", rc)
                self.output_path.unlink(missing_ok=True)
                self.progress.emit(0)
                self.status_text.emit("GPU дэмжигдсэнгүй — CPU (libx264) рүү шилжлээ...")
                rc, last_lines = self._run_once(self.fallback_cmd, "CPU-ээр хөрвүүлж байна...")

            if self._cancelled or self.isInterruptionRequested():
                self.output_path.unlink(missing_ok=True)
                self.failed.emit("Хэрэглэгч үйлдлийг цуцаллаа.")
                return

            if rc != 0 or not self.output_path.exists():
                detail = " | ".join(last_lines[-4:]) or f"FFmpeg exit code {rc}"
                self.failed.emit(detail)
                return

            self.progress.emit(100)
            self.status_text.emit(f"Амжилттай дууслаа: {self.output_path.name}")
            self.completed.emit(str(self.output_path))
        except Exception as exc:
            if self.output_path.exists() and self._cancelled:
                self.output_path.unlink(missing_ok=True)
            self.failed.emit(str(exc))
